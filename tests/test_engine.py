"""Tests unitaires et d'intégration pour OsuCoach."""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi.testclient import TestClient

from backend.analyzer import analyze_run
from backend.database import CoachDatabase
from backend.main import app
from backend.osu_parser import parse_osu_file
from backend.realtime_engine import RealtimeEngine, compute_drift, compute_ur
from backend.simulator import RunSimulator, generate_demo_osu


def test_osu_parser_patterns_and_mods() -> None:
    osu_txt = generate_demo_osu(bpm=195.0)
    bm = parse_osu_file(osu_txt, clock_rate=1.0, mods_list=[])

    assert bm.title == "Crimson Horizon (Simulation)"
    assert len(bm.hit_objects) >= 80
    assert abs(bm.common_bpm - 195.0) < 1.0

    patterns = {o.pattern_type for o in bm.hit_objects}
    assert "jump" in patterns
    assert "burst" in patterns
    assert "stream" in patterns
    assert "slider" in patterns

    stream_segs = {o.stream_segment for o in bm.hit_objects if o.pattern_type in ("burst", "stream")}
    assert {"entry", "middle", "exit"}.issubset(stream_segs)

    # Vérifie l'effet DT (clock_rate=1.5) et HR (inversion Y + CS/AR/OD augmentés)
    bm_hr_dt = parse_osu_file(osu_txt, clock_rate=1.5, mods_list=["HR", "DT"])
    assert bm_hr_dt.effective_cs > bm.effective_cs
    assert bm_hr_dt.effective_ar > bm.effective_ar
    assert bm_hr_dt.hit_window_300 < bm.hit_window_300
    assert abs((bm.hit_objects[0].y + bm_hr_dt.hit_objects[0].y) - 384.0) < 0.01


def test_realtime_ur_and_drift_detection() -> None:
    # UR connu : [-10, 10] -> stdev = 10 -> UR = 100.0
    assert compute_ur([-10.0, 10.0], clock_rate=1.0) == 100.0
    assert compute_ur([-10.0, 10.0], clock_rate=1.5) == round(100.0 / 1.5, 2)

    # Dérive progressive vers le retard (+0 -> +26 ms)
    drifting = [float(i * 1.1) for i in range(24)]
    active, delta, sev, label = compute_drift(drifting, is_fast=True)
    assert active is True
    assert delta > 10.0
    assert sev == "alert"
    assert "DÉRIVE" in label

    # Timing stable autour de 0
    stable = [(-2.0 if i % 2 == 0 else 2.0) for i in range(24)]
    active2, _, sev2, label2 = compute_drift(stable, is_fast=True)
    assert active2 is False
    assert sev2 == "none"
    assert label2 == "STABLE"


def test_simulator_end_to_end_and_analyzer(tmp_path: Path) -> None:
    captured_reports: list[dict] = []

    async def _on_done(session: dict) -> None:
        captured_reports.append(analyze_run(session))

    engine = RealtimeEngine(on_run_completed=_on_done)
    sim = RunSimulator(engine)
    asyncio.run(sim.run_instant(seed=42))

    assert len(captured_reports) == 1
    rep = captured_reports[0]

    # Vérifie les 3 piliers du rapport post-map
    assert rep["summary"]["global_ur"] > 0
    assert set(rep["pattern_breakdown"].keys()) >= {"jump", "burst_stream", "slider", "reading"}
    assert set(rep["stream_segments"].keys()) == {"entry", "middle", "exit"}

    mech = rep["mechanical_diagnosis"]
    assert mech["cursor_telemetry_mode"] == "geometric"
    assert mech["total_misses_analyzed"] >= 1

    plan = rep["action_plan"]
    assert 3 <= len(plan) <= 5
    for item in plan:
        assert item["recommendation"]
        assert item["headline"]

    strengths = rep["strengths"]
    assert 3 <= len(strengths) <= 5
    assert rep["coach_summary"]

    skills = rep["skill_scores"]
    for sk in ("aim", "tapping", "reading", "stamina"):
        assert 0.0 <= skills[sk] <= 100.0

    # Persistance SQLite + Récap de session
    db = CoachDatabase(db_path=tmp_path / "test_coach.db")
    run_id = db.save_run(rep)
    assert run_id == 1

    loaded = db.get_run_by_id(run_id)
    assert loaded is not None
    assert loaded["metadata"]["title"] == rep["metadata"]["title"]

    from backend.session_recap import build_session_recap

    recap = build_session_recap(db.get_full_runs(), session_index=0, include_simulation=True)
    assert recap["empty"] is False
    assert recap["overview"]["run_count"] == 1
    assert len(recap["session_strengths"]) >= 1
    assert len(recap["session_weaknesses"]) >= 1
    assert len(recap["next_session_plan"]) >= 1

    prog = db.get_skill_progression()
    assert prog["count"] == 1
    assert db.delete_run(run_id) is True


def test_fastapi_routes_and_simulation_endpoint() -> None:
    with TestClient(app) as client:
        r_dash = client.get("/")
        assert r_dash.status_code == 200
        assert "OsuCoach" in r_dash.text
        assert "Récap de Session" in r_dash.text

        r_ov = client.get("/overlay")
        assert r_ov.status_code == 200
        assert "UR 30" in r_ov.text

        r_status = client.get("/api/status")
        assert r_status.status_code == 200
        assert "snapshot" in r_status.json()

        r_ai = client.get("/api/settings/ai")
        assert r_ai.status_code == 200
        assert "provider" in r_ai.json()

        r_recap = client.get("/api/session/recap?include_simulation=true")
        assert r_recap.status_code == 200
        assert "empty" in r_recap.json()

        r_maps = client.get("/api/maps")
        assert r_maps.status_code == 200
        assert "maps" in r_maps.json()

        r_sim = client.post("/api/simulate/start?instant=true")
        assert r_sim.status_code == 200
        body = r_sim.json()
        assert body["status"] == "completed"
        rep_id = body["latest_report_id"]
        assert rep_id is not None

        r_rep = client.get(f"/api/runs/{rep_id}")
        assert r_rep.status_code == 200
        report = r_rep.json()["report"]
        assert len(report["action_plan"]) >= 2
        assert len(report["strengths"]) >= 1

        # Nettoyage de la run créée par le test
        r_del = client.delete(f"/api/runs/{rep_id}")
        assert r_del.status_code == 200


def test_singletap_never_flagged_as_imbalance_and_ai_sanitized() -> None:
    from backend.ai_coach import is_bogus_singletap_advice, sanitize_cached_ai_report
    from backend.analyzer import populate_local_coaching

    # Simule un rapport 99% single-tap avec un ancien conseil IA erroné + champ detail au lieu de recommendation
    report = {
        "metadata": {
            "title": "Test Singletap",
            "version": "Insane",
            "stars": 5.6,
            "ar": 9.3,
            "cs": 4.2,
            "od": 8.8,
            "bpm_common": 205.0,
            "accuracy": 91.5,
            "max_combo": 220,
            "count_300": 350,
            "count_100": 42,
            "count_50": 4,
            "count_miss": 5,
            "slider_breaks": 1,
            "total_sliders": 80,
            "slider_end_hits": 74,
        },
        "summary": {
            "global_ur": 182.0,
            "mean_offset_ms": -6.5,
            "drift_active": False,
            "drift_ms": 2.0,
            "total_events_analyzed": 401,
            "total_errors": 51,
            "hit_window_300_ms": 31.0,
        },
        "pattern_breakdown": {
            "jump": {"label": "Jumps", "total_notes": 220, "errors": 28, "error_share_pct": 55.0, "success_rate_pct": 87.3, "c100": 22, "c50": 2, "miss": 4, "mean_offset_ms": -8.0, "error_mean_offset_ms": -14.0, "ur": 170.0},
            "burst_stream": {"label": "Bursts & Streams", "total_notes": 80, "errors": 14, "error_share_pct": 27.5, "success_rate_pct": 82.5, "c100": 11, "c50": 2, "miss": 1, "mean_offset_ms": 9.0, "error_mean_offset_ms": 18.0, "ur": 210.0, "avg_bpm": 205.0},
            "slider": {"label": "Sliders", "total_notes": 80, "errors": 6, "error_share_pct": 11.8, "success_rate_pct": 92.5, "c100": 5, "c50": 0, "miss": 0, "slider_breaks": 1, "missed_slider_ends": 6, "mean_offset_ms": -3.0, "ur": 140.0},
            "reading": {"label": "Reading / AR élevé", "total_notes": 21, "errors": 3, "error_share_pct": 5.9, "success_rate_pct": 85.7, "c100": 3, "c50": 0, "miss": 0, "mean_offset_ms": 2.0, "ur": 130.0},
        },
        "stream_segments": {
            "entry": {"label": "Entrée", "total": 20, "errors": 2, "share_of_stream_errors_pct": 14.3, "mean_offset_ms": 4.0, "avg_bpm": 205.0, "dominant_key": "K1"},
            "middle": {"label": "Milieu", "total": 40, "errors": 9, "share_of_stream_errors_pct": 64.3, "mean_offset_ms": 18.0, "avg_bpm": 205.0, "dominant_key": "K2"},
            "exit": {"label": "Sortie", "total": 20, "errors": 3, "share_of_stream_errors_pct": 21.4, "mean_offset_ms": 10.0, "avg_bpm": 205.0, "dominant_key": "K1"},
        },
        "mechanical_diagnosis": {
            "cursor_telemetry_mode": "geometric",
            "circle_radius_px": 35.6,
            "aim_misses": 4,
            "under_aim": 3,
            "over_aim": 1,
            "off_axis": 0,
            "tapping_misses": 1,
            "notelock_misses": 0,
            "tapping_early_errors": 32,
            "tapping_late_errors": 14,
            "avg_aim_overshoot_px": 22.0,
        },
        "finger_symmetry": {
            "k1": {"label": "K1", "presses": 391, "press_share_pct": 99.2, "c100": 40, "c50": 4, "miss": 5, "error_share_pct": 95.6, "mean_offset_ms": -4.0, "ur": 175.0, "stream_late_drift_ms": 1.0},
            "k2": {"label": "K2", "presses": 3, "press_share_pct": 0.8, "c100": 2, "c50": 0, "miss": 0, "error_share_pct": 4.4, "mean_offset_ms": 5.0, "ur": 210.0, "stream_late_drift_ms": 2.0},
            "tapping_style": "singletap",
            "imbalance_pct": 98.4,
        },
        "timeline_points": [],
    }

    local_rep = populate_local_coaching(dict(report))
    assert local_rep["finger_symmetry"]["imbalance_pct"] == 0.0
    assert local_rep["finger_symmetry"]["weakest_finger"] is None
    assert 4 <= len(local_rep["strengths"]) <= 5
    assert 4 <= len(local_rep["action_plan"]) <= 5
    for item in local_rep["action_plan"]:
        assert not is_bogus_singletap_advice(item)
        assert item["recommendation"]

    # Vérifie que l'ancien conseil IA "98.4% d'imbalance" est nettoyé et detail -> recommendation normalisé
    ai_rep = dict(local_rep)
    ai_rep["coach_source"] = "ai:gemini"
    ai_rep["action_plan"] = [
        {"priority": 1, "category": "Tapping", "headline": "Corriger le retard sur les jumps", "metric_badge": "20 lates", "detail": "Détail utile sans clé recommendation."},
        {"priority": 2, "category": "Technique", "headline": "Rééquilibrer l'utilisation des touches", "metric_badge": "98.4% d'imbalance", "detail": "Votre style singletap repose à 99.2% sur K1."},
    ]
    cleaned = sanitize_cached_ai_report(ai_rep)
    assert len(cleaned["action_plan"]) >= 4
    assert cleaned["action_plan"][0]["recommendation"] == "Détail utile sans clé recommendation."
    for item in cleaned["action_plan"]:
        assert not is_bogus_singletap_advice(item)
        assert item.get("recommendation")


def test_ai_run_digest_high_signal_and_compact() -> None:
    import json
    from backend.ai_coach import build_ai_run_digest

    # Timeline synthétique avec un hotspot entre 0:50 et 0:56 et des 100 limites vs profonds
    timeline = [{"t": float(i), "off": 1.0 if i % 2 == 0 else -1.5, "j": "300", "p": "jump"} for i in range(1, 50)]
    timeline += [
        {"t": 50.2, "off": -38.0, "j": "100", "p": "burst_stream"},
        {"t": 50.6, "off": -41.0, "j": "100", "p": "burst_stream"},
        {"t": 51.0, "off": -68.0, "j": "100", "p": "burst_stream"},
        {"t": 51.4, "off": -72.0, "j": "100", "p": "burst_stream"},
        {"t": 52.0, "off": None, "j": "miss", "p": "burst_stream"},
        {"t": 52.4, "off": None, "j": "miss", "p": "burst_stream"},
    ]
    report = {
        "metadata": {"title": "Digest Map", "version": "Extra", "stars": 5.8, "ar": 9.3, "cs": 4.0, "od": 9.0, "bpm_common": 185, "accuracy": 91.2, "max_combo": 250, "count_300": 49, "count_100": 4, "count_50": 0, "count_miss": 2, "slider_breaks": 0},
        "summary": {"global_ur": 152.0, "mean_offset_ms": -4.2, "drift_label": "STABLE", "hit_window_300_ms": 31.5},
        "pattern_breakdown": {"burst_stream": {"total_notes": 20, "errors": 6, "error_share_pct": 100.0, "success_rate_pct": 70.0, "c100": 4, "c50": 0, "miss": 2, "mean_offset_ms": -22.0, "error_mean_offset_ms": -54.0, "ur": 195.0}},
        "stream_segments": {"middle": {"total": 10, "errors": 5, "share_of_stream_errors_pct": 83.3, "mean_offset_ms": -35.0}},
        "mechanical_diagnosis": {
            "cursor_telemetry_mode": "geometric",
            "circle_radius_px": 36.5,
            "aim_misses": 2,
            "tapping_misses": 0,
            "notelock_misses": 0,
            "under_aim": 2,
            "over_aim": 0,
            "off_axis": 0,
            "avg_aim_overshoot_px": 28.0,
            "tapping_early_errors": 4,
            "tapping_late_errors": 0,
            "miss_details": [
                {"time_ms": 52000.0, "pattern": "burst_stream", "cause": "aim", "sub_cause": "under_aim", "dist_px": 64.5, "offset_ms": None},
            ],
        },
        "finger_symmetry": {
            "k1": {"label": "K1", "presses": 400, "press_share_pct": 98.0, "ur": 145.0, "mean_offset_ms": -2.0},
            "k2": {"label": "K2", "presses": 8, "press_share_pct": 2.0, "ur": 180.0, "mean_offset_ms": 4.0},
            "tapping_style": "singletap",
            "imbalance_pct": 96.0,
        },
        "skill_scores": {"aim": 74.0, "tapping": 78.0, "reading": 88.0, "stamina": 70.0},
        "timeline_points": timeline,
    }
    baseline = {"count": 6, "avg_acc": 88.5, "avg_ur": 178.0, "avg_stars": 5.3, "avg_misses": 7.5}
    digest = build_ai_run_digest(report, recent_baseline=baseline)
    encoded = json.dumps(digest, ensure_ascii=False, separators=(",", ":"))

    assert "imbalance" not in encoded.lower()
    assert digest["hotspots"] and "0:49" in digest["hotspots"][0]
    assert digest["misses"] and "+28px_bord" in digest["misses"][0]
    assert digest["dist"]["c100_near_300_pct"] == 50
    assert digest["dist"]["c100_deep_pct"] == 50
    assert digest["vs_recent"]["ur"] == 178.0
    assert len(encoded) < 2200


def test_map_history_tracking_and_improvement(tmp_path: Path) -> None:
    db = CoachDatabase(db_path=tmp_path / "test_maps.db")

    def _make_rep(acc: float, ur: float, misses: int, combo: int, rank: str) -> dict:
        return {
            "metadata": {
                "source": "live",
                "title": "Blue Zenith",
                "artist": "xi",
                "version": "FOUR DIMENSIONS",
                "mapper": "Asphyxia",
                "mods": "NM",
                "stars": 7.27,
                "ar": 9.6,
                "cs": 4.0,
                "od": 9.0,
                "bpm_common": 200.0,
                "accuracy": acc,
                "max_combo": combo,
                "rank": rank,
                "count_300": 900,
                "count_100": 50,
                "count_50": 2,
                "count_miss": misses,
                "slider_breaks": 0,
            },
            "summary": {"global_ur": ur, "mean_offset_ms": -2.0},
            "skill_scores": {"aim": 70.0, "tapping": 75.0, "reading": 80.0, "stamina": 72.0},
        }

    db.save_run(_make_rep(89.5, 175.0, 12, 320, "B"))
    db.save_run(_make_rep(93.8, 148.0, 4, 680, "A"))
    db.save_run(_make_rep(96.4, 131.0, 0, 1120, "S"))

    maps = db.get_played_maps()
    assert len(maps) == 1
    assert maps[0]["run_count"] == 3
    assert maps[0]["best_rank"] == "S"
    assert maps[0]["acc_delta"] == 6.9
    assert maps[0]["ur_delta"] == -44.0

    hist = db.get_map_history("Blue Zenith", "FOUR DIMENSIONS")
    assert hist["empty"] is False
    assert hist["records"]["best_accuracy"] == 96.4
    assert hist["records"]["best_ur"] == 131.0
    assert hist["records"]["min_misses"] == 0
    assert hist["progression"]["trend_status"] == "improving"
    assert len(hist["runs"]) == 3
    assert hist["runs"][2]["is_pb_acc"] is True
    assert hist["runs"][2]["acc_diff_prev"] == 2.6


def test_cursor_interpolation_delayed_miss_and_aim_precision() -> None:
    from backend.models import CursorSample, HitObject, ParsedBeatmap, RecordedHitEvent, RunMetadata

    # 12 objets espacés de 400ms : 10 touches réussies (dont 2 edge-hits) + 1 miss rapporté 220ms tard
    objs = [
        HitObject(index=i, x=100.0 + (i % 2) * 200.0, y=200.0, time=1000.0 + i * 400.0, obj_type="circle", end_time=1000.0 + i * 400.0, pattern_type="jump")
        for i in range(12)
    ]
    bm = ParsedBeatmap(title="Precision Test", version="Insane", cs=4.0, ar=9.0, od=8.0, circle_radius=36.0, hit_objects=objs)

    cursor_samples: list[CursorSample] = []
    events: list[RecordedHitEvent] = []
    for i in range(10):
        t = objs[i].time
        # Curseur arrive dans le cercle 24ms avant le clic, bien centré (10px) sauf i=8,9 en bord (32px = 89%)
        offset_x = 32.0 if i >= 8 else 10.0
        cursor_samples.append(CursorSample(time_ms=t - 60.0, x=objs[i].x - 100.0, y=objs[i].y, valid=True))
        cursor_samples.append(CursorSample(time_ms=t - 24.0, x=objs[i].x + offset_x, y=objs[i].y, valid=True))
        cursor_samples.append(CursorSample(time_ms=t, x=objs[i].x + offset_x, y=objs[i].y, valid=True))
        events.append(RecordedHitEvent(seq_index=len(events), time_ms=t, offset_ms=0.0, judgment="300", key="k1", cursor_x=objs[i].x + offset_x, cursor_y=objs[i].y, cursor_valid=True))

    # Objet 10 (x=100, prev x=300) : miss d'under-aim à x=150 (50px du centre -> 14px hors cercle) au vrai t=5000ms
    # Mais tosu rapporte le miss à t=5220ms quand le curseur est déjà parti à x=300 (200px loin !)
    t_miss = objs[10].time
    cursor_samples.append(CursorSample(time_ms=t_miss - 10.0, x=152.0, y=200.0, valid=True))
    cursor_samples.append(CursorSample(time_ms=t_miss + 10.0, x=148.0, y=200.0, valid=True))
    cursor_samples.append(CursorSample(time_ms=t_miss + 220.0, x=300.0, y=200.0, valid=True))
    events.append(
        RecordedHitEvent(
            seq_index=len(events),
            time_ms=t_miss + 220.0,
            offset_ms=None,
            judgment="miss",
            key="k1",
            cursor_x=300.0,  # Position tardive trompeuse !
            cursor_y=200.0,
            cursor_valid=True,
        )
    )

    meta = RunMetadata(title="Precision Test", version="Insane", stars=5.2, cs=4.0, ar=9.0, od=8.0, bpm_common=180.0, accuracy=90.9, count_300=10, count_miss=1)
    rep = analyze_run(
        {
            "metadata": meta,
            "beatmap": bm,
            "hit_errors": [0.0] * 10,
            "recorded_hits": events,
            "cursor_samples": cursor_samples,
            "key_counts": {"k1": 11, "k2": 0},
            "key_hold_times": {"k1": [44.0, 48.0, 46.0], "k2": []},
            "cursor_reliable": True,
            "hit_windows": {"great": 35.0, "ok": 80.0, "meh": 125.0},
        }
    )

    mech = rep["mechanical_diagnosis"]
    assert mech["cursor_interpolated_misses"] == 1
    assert mech["aim_misses"] == 1
    assert mech["under_aim"] == 1
    # Distance interpolée exacte = 50px (soit 14px hors rayon 36px), et PAS 200px !
    assert 12.0 <= mech["avg_aim_overshoot_px"] <= 16.0
    assert mech["aim_hits_measured"] == 10
    assert mech["edge_hits_count"] == 2
    assert mech["edge_hits_pct"] == 20.0
    assert mech["avg_hit_aim_pct"] is not None and 35.0 <= mech["avg_hit_aim_pct"] <= 46.0
    assert mech["tap_aim_sync_ms"] is not None and 15.0 <= mech["tap_aim_sync_ms"] <= 35.0
    assert rep["finger_symmetry"]["k1"]["avg_hold_ms"] == 46.0

    # Vérifie aussi l'analyse spatiale du playfield et la trajectoire curseur du miss
    pf = rep["playfield_analysis"]
    assert pf["has_spatial_data"] is True
    assert len(pf["grid_3x3"]) == 9
    assert len(pf["grid_6x4"]) == 24
    assert len(pf["grid_9x9"]) == 81
    assert len(pf["error_points"]) == 1
    assert pf["grid_6x4"][0]["code"] == "A1"
    assert len(pf["miss_points"]) == 1
    md0 = mech["miss_details"][0]
    assert md0["obj_x"] == 100.0 and md0["obj_y"] == 200.0
    assert md0["prev_x"] == 300.0
    assert len(md0["trail"]) >= 2


def test_comfort_profile_offset_chokes_and_goals(tmp_path: Path, monkeypatch) -> None:
    import backend.profile_analytics as pa

    monkeypatch.setattr(pa, "GOALS_PATH", tmp_path / "goals.json")
    now = "2026-12-29T18:00:00+00:00"
    runs = [
        {
            "id": 1,
            "created_at": now,
            "metadata": {"source": "live", "title": "Easy Jump", "artist": "A", "version": "Hard", "stars": 4.8, "ar": 9.0, "cs": 4.0, "bpm_common": 170, "accuracy": 95.5, "count_300": 300, "count_100": 12, "count_50": 0, "count_miss": 1, "slider_breaks": 0, "max_combo": 220, "rank": "A"},
            "summary": {"global_ur": 132.0, "mean_offset_ms": -12.0, "drift_ms": 1.0},
            "pattern_breakdown": {"jump": {"total_notes": 120, "errors": 6, "success_rate_pct": 95.0}},
            "skill_scores": {"aim": 82.0, "tapping": 79.0, "reading": 88.0, "stamina": 80.0},
        },
        {
            "id": 2,
            "created_at": now,
            "metadata": {"source": "live", "title": "Mid Map", "artist": "B", "version": "Insane", "stars": 5.4, "ar": 9.2, "cs": 4.0, "bpm_common": 172, "accuracy": 94.2, "count_300": 320, "count_100": 18, "count_50": 0, "count_miss": 2, "slider_breaks": 0, "max_combo": 250, "rank": "A"},
            "summary": {"global_ur": 140.0, "mean_offset_ms": -10.5, "drift_ms": 2.0},
            "pattern_breakdown": {"jump": {"total_notes": 150, "errors": 12, "success_rate_pct": 92.0}},
            "skill_scores": {"aim": 74.0, "tapping": 76.0, "reading": 85.0, "stamina": 77.0},
        },
        {
            "id": 3,
            "created_at": now,
            "metadata": {"source": "live", "title": "Fast Wall", "artist": "C", "version": "Extra", "stars": 6.2, "ar": 9.6, "cs": 4.2, "bpm_common": 212, "accuracy": 86.0, "count_300": 260, "count_100": 38, "count_50": 4, "count_miss": 11, "slider_breaks": 1, "max_combo": 95, "rank": "B"},
            "summary": {"global_ur": 198.0, "mean_offset_ms": -13.0, "drift_ms": 9.0},
            "pattern_breakdown": {"jump": {"total_notes": 180, "errors": 34, "success_rate_pct": 81.1}, "burst_stream": {"total_notes": 35, "errors": 14, "success_rate_pct": 60.0}},
            "skill_scores": {"aim": 48.0, "tapping": 52.0, "reading": 76.0, "stamina": 55.0},
        },
        {
            "id": 4,
            "created_at": now,
            "metadata": {"source": "live", "title": "Fast Wall 2", "artist": "D", "version": "Extra", "stars": 6.1, "ar": 9.7, "cs": 4.2, "bpm_common": 215, "accuracy": 85.4, "count_300": 240, "count_100": 42, "count_50": 3, "count_miss": 13, "slider_breaks": 0, "max_combo": 88, "rank": "B"},
            "summary": {"global_ur": 205.0, "mean_offset_ms": -11.5, "drift_ms": 10.0},
            "pattern_breakdown": {"jump": {"total_notes": 170, "errors": 36, "success_rate_pct": 78.8}},
            "skill_scores": {"aim": 45.0, "tapping": 50.0, "reading": 74.0, "stamina": 52.0},
        },
    ]

    comfort = pa.build_comfort_profile(runs, include_simulation=False)
    assert comfort["axes"]["bpm"]["comfort_zone"] == "160–175"
    assert comfort["axes"]["bpm"]["wall_zone"] == "205–220"
    cal = comfort["offset_calibration"]
    assert cal["status"] == "adjust_negative"
    assert -14 <= cal["recommended_delta_ms"] <= -10

    played_maps = [
        {"title": r["metadata"]["title"], "artist": r["metadata"]["artist"], "version": r["metadata"]["version"]}
        for r in runs
    ]
    reco = pa.build_recommendations(runs, played_maps, include_simulation=False)
    assert len(reco["choke_list"]) == 2
    assert reco["choke_list"][0]["title"] == "Easy Jump"
    assert reco["choke_list"][0]["misses"] == 1
    assert len(reco["targeted_drills"]) >= 2

    pa.generate_smart_goals(runs, include_simulation=False)
    custom = pa.add_custom_goal("acc_over", 94.0, 2)
    ev = pa.evaluate_session_goals(runs, session_index=0, include_simulation=False)
    matched = [g for g in ev["goals"] if g["id"] == custom["id"]][0]
    assert matched["progress"] == 2
    assert matched["completed"] is True
    assert pa.delete_goal(custom["id"]) is True


def test_ai_jargon_cleaner_profile_and_new_endpoints(tmp_path: Path, monkeypatch) -> None:
    from fastapi.testclient import TestClient
    import backend.ai_coach as ai_mod
    import backend.profile_analytics as pa
    import backend.main as main_mod

    monkeypatch.setattr(ai_mod, "SETTINGS_PATH", tmp_path / "coach_settings.json")
    monkeypatch.setattr(pa, "GOALS_PATH", tmp_path / "goals.json")

    cleaned = ai_mod._clean_ai_jargon(
        "Ton center_aim_pct est bon et vs_recent progresse ; utilise Maperfect sur cette map."
    )
    assert "center_aim_pct" not in cleaned
    assert "vs_recent" not in cleaned
    assert "Maperfect" not in cleaned
    assert "osu!lazer" in cleaned

    saved = ai_mod.save_ai_settings(
        {
            "provider": "local",
            "player_profile": {"tapping_style": "singletap_k1", "input_device": "mouse", "main_goal": "fc"},
        }
    )
    assert saved["player_profile"]["tapping_style"] == "singletap_k1"
    assert saved["player_profile"]["input_device"] == "mouse"

    test_db = CoachDatabase(db_path=tmp_path / "api_v2.db")
    monkeypatch.setattr(main_mod, "db", test_db)

    with TestClient(main_mod.app) as client:
        sim = client.post("/api/simulate/start?instant=true")
        assert sim.status_code == 200
        rid = sim.json()["latest_report_id"]

        assert client.get("/api/analytics/comfort?include_simulation=true").status_code == 200
        assert client.get("/api/analytics/recommendations?include_simulation=true").status_code == 200
        g_res = client.get("/api/goals?include_simulation=true")
        assert g_res.status_code == 200
        assert len(g_res.json()["goals"]) >= 3

        ask_res = client.post(f"/api/runs/{rid}/ask", json={"question": "Que travailler ici ?"})
        assert ask_res.status_code == 200
        assert ask_res.json()["answer"]


def test_gemini_error_sanitization_and_503_fallback(monkeypatch) -> None:
    import httpx
    import backend.ai_coach as ai_mod

    secret = "SUPER_SECRET_TEST_KEY_999"
    req = httpx.Request("POST", f"https://generativelanguage.googleapis.com/v1beta/models/x:generateContent?key={secret}")
    resp_503 = httpx.Response(503, request=req)
    msg = ai_mod._format_llm_error(httpx.HTTPStatusError("503", request=req, response=resp_503), "gemini")
    assert secret not in msg
    assert "503" in msg

    calls: list[tuple[str, dict]] = []

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, headers=None, json=None):
            calls.append((url, dict(headers or {})))
            r = httpx.Request("POST", url)
            if "gemini-3.5-flash-lite" in url:
                return httpx.Response(503, request=r)
            return httpx.Response(
                200,
                request=r,
                json={"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "OK fallback"}]}}]},
            )

    async def _fast_sleep(_s: float) -> None:
        return None

    monkeypatch.setattr(ai_mod.httpx, "AsyncClient", _FakeClient)
    monkeypatch.setattr(ai_mod.asyncio, "sleep", _fast_sleep)

    out = asyncio.run(
        ai_mod._call_llm(
            "test",
            {"provider": "gemini", "model": "gemini-3.5-flash-lite", "api_key": secret},
            expect_json=False,
        )
    )
    assert out == "OK fallback"
    # La clé est dans le header x-goog-api-key et JAMAIS dans l'URL
    assert all(secret not in u for u, _ in calls)
    assert all(h.get("x-goog-api-key") == secret for _, h in calls)
    # 2 essais sur 3.5-flash-lite (503) puis bascule réussie sur 2.5-flash-lite
    assert len(calls) == 3
    assert "gemini-2.5-flash-lite" in calls[-1][0]


def test_full_replay_slider_curves_compression_and_api(tmp_path: Path, monkeypatch) -> None:
    from fastapi.testclient import TestClient
    import backend.main as main_mod
    from backend.osu_parser import parse_osu_file
    from backend.simulator import generate_demo_osu

    # 1) Parsing courbes sliders L / P / B et combos
    bm = parse_osu_file(generate_demo_osu(195.0))
    sliders = [o for o in bm.hit_objects if o.is_slider]
    assert len(sliders) == 10
    assert all(len(s.curve_points) >= 2 for s in sliders)
    assert any(len(s.curve_points) >= 6 for s in sliders)  # courbes P / B échantillonnées
    assert bm.preempt_ms == 525.0  # AR 9.5

    # 2) End-to-end simulation -> sauvegarde replay compressé -> GET /api/runs/{id}/replay
    test_db = CoachDatabase(db_path=tmp_path / "replay_test.db")
    monkeypatch.setattr(main_mod, "db", test_db)

    with TestClient(main_mod.app) as client:
        sim = client.post("/api/simulate/start?instant=true")
        assert sim.status_code == 200
        rid = sim.json()["latest_report_id"]

        run_res = client.get(f"/api/runs/{rid}")
        assert run_res.status_code == 200
        assert run_res.json()["report"]["has_replay"] is True

        rp_res = client.get(f"/api/runs/{rid}/replay")
        assert rp_res.status_code == 200
        rp = rp_res.json()
        assert rp["size_kb"] < 25.0
        assert len(rp["objects"]) == len(bm.hit_objects)
        assert len(rp["cursor_deltas"]) >= 30
        assert len(rp["hits"]) >= 30
        assert rp["meta"]["duration_ms"] > 1000
        assert isinstance(rp["markers"], list)

        # Suppression run -> supprime aussi le replay en cascade
        del_res = client.delete(f"/api/runs/{rid}")
        assert del_res.status_code == 200
        assert client.get(f"/api/runs/{rid}/replay").status_code == 404


def test_cursor_auto_calibration_fixes_dpi_shift() -> None:
    import math
    from backend.models import CursorSample, HitObject, RecordedHitEvent
    from backend.replay_store import calibrate_cursor_samples

    # 20 notes réparties sur tout le playfield, curseur décalé de (-108, -14) comme sous Windows DPI 125%
    objs = {
        i: HitObject(
            index=i,
            x=float(40 + (i * 73) % 430),
            y=float(40 + (i * 61) % 300),
            time=float(1000 + i * 300),
            obj_type="circle",
            end_time=float(1000 + i * 300),
        )
        for i in range(20)
    }
    events = [
        RecordedHitEvent(seq_index=i, time_ms=objs[i].time, offset_ms=0.0, judgment="300")
        for i in range(20)
    ]
    samples = [
        CursorSample(
            time_ms=objs[i].time,
            x=objs[i].x - 108.0 + ((i % 3) - 1) * 3.0,
            y=objs[i].y - 14.0 + ((i % 2) * 2 - 1) * 2.0,
            valid=True,
        )
        for i in range(20)
    ]

    cal_samples, did_cal = calibrate_cursor_samples(samples, events, objs, circle_radius=36.5)
    assert did_cal is True
    dists = [math.hypot(cal_samples[i].x - objs[i].x, cal_samples[i].y - objs[i].y) for i in range(20)]
    assert max(dists) < 8.0


def test_cursor_projection_all_resolutions_and_aspect_ratios() -> None:
    from backend.cursor_tracker import compute_playfield_projection, project_screen_to_osu

    # Teste 16:9 (1080p, 1440p, 4K), 21:9 ultrawide, 16:10, 4:3, 5:4, fenêtré décalé et multi-écran X négatif
    setups = [
        (0, 0, 1920, 1080),       # 1080p 16:9
        (0, 0, 2560, 1440),       # 1440p 16:9 (DPI 125% physique)
        (-2560, 0, 2560, 1440),   # Multi-écran moniteur gauche (X négatif)
        (0, 0, 3840, 2160),       # 4K 16:9
        (0, 0, 3440, 1440),       # 21:9 Ultrawide
        (0, 0, 1920, 1200),       # 16:10
        (0, 0, 1024, 768),        # 4:3
        (0, 0, 1280, 1024),       # 5:4 (contraint en largeur !)
        (320, 140, 900, 1000),    # Fenêtré étroit vertical décalé
    ]
    for left, top, w, h in setups:
        scale, pf_w, pf_h, off_x, off_y = compute_playfield_projection(w, h)
        # Le playfield 512x384 ne dépasse jamais 80% de la largeur ni 80% de la hauteur
        assert pf_w <= w * 0.8 + 1e-6
        assert pf_h <= h * 0.8 + 1e-6
        assert abs((pf_w / pf_h) - (4.0 / 3.0)) < 1e-6

        # Centre du playfield (256, 192) -> point projeté exact
        cx = left + off_x + 256.0 * scale
        cy = top + off_y + 192.0 * scale
        ox, oy = project_screen_to_osu(cx, cy, left, top, w, h)
        assert abs(ox - 256.0) < 1e-4
        assert abs(oy - 192.0) < 1e-4

        # Coin bas-droite (512, 384)
        bx = left + off_x + 512.0 * scale
        by = top + off_y + 384.0 * scale
        ox2, oy2 = project_screen_to_osu(bx, by, left, top, w, h)
        assert abs(ox2 - 512.0) < 1e-4
        assert abs(oy2 - 384.0) < 1e-4


def test_strain_curve_snap_flow_shake_audio_and_ghost_siblings(tmp_path: Path, monkeypatch) -> None:
    from fastapi.testclient import TestClient
    import backend.main as main_mod
    from backend.osu_parser import parse_osu_file
    from backend.simulator import generate_demo_osu

    # 1) Courbe Diffspikes (strain_curve)
    bm = parse_osu_file(generate_demo_osu(195.0))
    assert len(bm.strain_curve) >= 5
    assert max(p[1] for p in bm.strain_curve) == 100.0

    # 2) Audio magic bytes sans extension (comme le store hashé d'osu!lazer)
    fake_mp3 = tmp_path / "9363778210c4ae4780121297f9319457c68bce8901405688cb0b5084d545d83d"
    fake_mp3.write_bytes(b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\x00" * 64)
    assert main_mod._detect_audio_mime(fake_mp3) == "audio/mpeg"

    fake_ogg = tmp_path / "aabbccddeeff"
    fake_ogg.write_bytes(b"OggS\x00\x02" + b"\x00" * 64)
    assert main_mod._detect_audio_mime(fake_ogg) == "audio/ogg"

    # 3) Deux runs simulées sur la même map -> siblings Ghost + strain_curve + audio endpoint
    test_db = CoachDatabase(db_path=tmp_path / "ghost_test.db")
    monkeypatch.setattr(main_mod, "db", test_db)

    with TestClient(main_mod.app) as client:
        r1 = client.post("/api/simulate/start?instant=true").json()["latest_report_id"]
        r2 = client.post("/api/simulate/start?instant=true").json()["latest_report_id"]

        rep2 = client.get(f"/api/runs/{r2}").json()["report"]
        assert len(rep2.get("strain_curve") or []) >= 5
        mech = rep2["mechanical_diagnosis"]
        assert mech["snap_aim_avg_pct"] is not None
        assert mech["flow_aim_avg_pct"] is not None

        # Associe un audio hashé osu!lazer à r2 et vérifie l'endpoint /audio + has_audio
        rep2["metadata"]["audio_path"] = str(fake_mp3)
        test_db.update_run_report(r2, rep2)
        rp2 = client.get(f"/api/runs/{r2}/replay").json()
        assert rp2["meta"]["has_audio"] is True
        assert len(rp2.get("strain_curve") or []) >= 5

        aud_res = client.get(f"/api/runs/{r2}/audio")
        assert aud_res.status_code == 200
        assert aud_res.headers["content-type"].startswith("audio/mpeg")

        # Siblings Ghost pour r2 doit retourner r1 !
        sibs = client.get(f"/api/runs/{r2}/siblings").json()["siblings"]
        assert len(sibs) == 1
        assert sibs[0]["id"] == r1

        # get_map_history inclut has_replay=True
        hist = client.get("/api/maps/history?title=Crimson%20Horizon%20(Simulation)&version=Extra%20195BPM").json()
        assert len(hist["runs"]) == 2
        assert all(x["has_replay"] is True for x in hist["runs"])


def test_piecewise_drift_calibration_fixes_raw_input_desync() -> None:
    import math
    from backend.models import CursorSample, HitObject, RecordedHitEvent
    from backend.replay_store import calibrate_cursor_samples

    # 30 notes sur 9 secondes : dérive qui varie fortement en cours de map (+45px -> -70px, impossible en affine global)
    objs = {
        i: HitObject(
            index=i,
            x=float(60 + (i * 89) % 390),
            y=float(50 + (i * 71) % 280),
            time=float(1000 + i * 300),
            obj_type="circle",
            end_time=float(1000 + i * 300),
        )
        for i in range(30)
    }
    events = [
        RecordedHitEvent(seq_index=i, time_ms=objs[i].time, offset_ms=0.0, judgment="300")
        for i in range(30)
    ]
    samples = []
    for i in range(30):
        # Dérive non constante : +50px au début, -75px au milieu, +30px à la fin
        drift_x = 50.0 if i < 10 else (-75.0 if i < 20 else 30.0)
        drift_y = -60.0 if i < 15 else 25.0
        samples.append(
            CursorSample(
                time_ms=objs[i].time,
                x=objs[i].x + drift_x,
                y=objs[i].y + drift_y,
                valid=True,
            )
        )

    cal_samples, did_cal = calibrate_cursor_samples(samples, events, objs, circle_radius=36.0)
    assert did_cal is True
    dists = [math.hypot(cal_samples[i].x - objs[i].x, cal_samples[i].y - objs[i].y) for i in range(30)]
    inside = sum(1 for d in dists if d <= 36.0)
    assert inside >= 24  # >= 80% des 300 ramenés dans le cercle malgré la dérive variable !


def test_launcher_disables_tosu_dashboard_and_creates_tray_icon(tmp_path: Path) -> None:
    import ctypes
    import sys
    from backend.launcher import _create_osu_tray_icon, ensure_tosu_no_auto_browser

    env_file = tmp_path / "tosu.env"
    env_file.write_text("DEBUG_LOG=false\nOPEN_DASHBOARD_ON_STARTUP=true\nSERVER_PORT=24050\n", encoding="utf-8")
    assert ensure_tosu_no_auto_browser(tmp_path) is True
    content = env_file.read_text(encoding="utf-8")
    assert "OPEN_DASHBOARD_ON_STARTUP=false" in content
    assert "OPEN_DASHBOARD_ON_STARTUP=true" not in content

    # Vérifie que la création d'icône GDI 64-bit fonctionne sans erreur sous Windows
    if sys.platform == "win32":
        hicon = _create_osu_tray_icon()
        assert hicon != 0
        ctypes.windll.user32.DestroyIcon.argtypes = [ctypes.c_void_p]
        ctypes.windll.user32.DestroyIcon(ctypes.c_void_p(hicon))


def test_launcher_auto_download_tosu_and_resolve(tmp_path: Path, monkeypatch) -> None:
    import io
    import sys
    import zipfile
    import backend.launcher as lm

    # 1) Résolution prioritaire : si default_dir contient tosu.exe, il est choisi sans téléchargement
    def_dir = tmp_path / "docs_tosu"
    loc_dir = tmp_path / "local_tosu"
    def_dir.mkdir()
    (def_dir / "tosu.exe").write_bytes(b"MZ")
    monkeypatch.delenv("OSUCOACH_TOSU_DIR", raising=False)
    assert lm.resolve_tosu_dir(default_dir=def_dir, local_dir=loc_dir) == def_dir

    # 2) Sélection de l'asset Windows officiel (ignore linux et overlay)
    picked = lm._select_windows_tosu_asset(
        {
            "assets": [
                {"name": "tosu-linux-v4.27.0.zip", "browser_download_url": "https://example/linux.zip"},
                {"name": "tosu-overlay-v4.27.0.zip", "browser_download_url": "https://example/overlay.zip"},
                {"name": "tosu-windows-v4.27.0.zip", "browser_download_url": "https://example/win.zip"},
            ]
        }
    )
    assert picked == ("tosu-windows-v4.27.0.zip", "https://example/win.zip")

    # 3) Test complet download_latest_tosu avec zip en mémoire (zéro réseau)
    if sys.platform == "win32":
        zbuf = io.BytesIO()
        with zipfile.ZipFile(zbuf, "w") as zf:
            zf.writestr("tosu.exe", b"MZ_FAKE_TOSU")
        zip_bytes = zbuf.getvalue()

        class _FakeStream:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def raise_for_status(self):
                return None

            def iter_bytes(self, chunk_size=131072):
                yield zip_bytes

        class _FakeResp:
            def raise_for_status(self):
                return None

            def json(self):
                return {
                    "assets": [
                        {"name": "tosu-windows-v4.27.0.zip", "browser_download_url": "https://example/win.zip"}
                    ]
                }

        class _FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get(self, url):
                return _FakeResp()

            def stream(self, method, url, timeout=None):
                return _FakeStream()

        monkeypatch.setattr(lm.httpx, "Client", _FakeClient)
        out_dir = lm.download_latest_tosu(loc_dir)
        assert out_dir == loc_dir
        assert (loc_dir / "tosu.exe").is_file()
        assert "OPEN_DASHBOARD_ON_STARTUP=false" in (loc_dir / "tosu.env").read_text(encoding="utf-8")
