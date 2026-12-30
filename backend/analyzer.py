"""Moteur d'analyse Post-Map : points forts, diagnostic patterns, Aim vs Tapping, K1/K2 et plan d'action."""

from __future__ import annotations

from bisect import bisect_left
import math
from datetime import datetime, timezone
from typing import Any, Optional

from .models import CursorSample, HitObject, ParsedBeatmap, RecordedHitEvent, RunMetadata
from .realtime_engine import compute_drift, compute_ur
from .replay_store import calibrate_cursor_samples


def _clamp(val: float, low: float, high: float) -> float:
    return max(low, min(high, val))


def _safe_mean(values: list[float]) -> float:
    return round(sum(values) / len(values), 1) if values else 0.0


def _prepare_cursor_timeline(
    samples: list[CursorSample],
) -> tuple[list[CursorSample], list[float]]:
    """Filtre et trie les échantillons curseur valides pour interpolation O(log N)."""
    valid = [s for s in samples if s.valid]
    if not valid:
        return [], []
    valid.sort(key=lambda s: s.time_ms)
    return valid, [s.time_ms for s in valid]


def _interpolate_cursor_at(
    samples: list[CursorSample],
    times: list[float],
    target_ms: float,
    max_gap_ms: float = 85.0,
) -> Optional[tuple[float, float]]:
    """Interpole linéairement (x, y) du curseur au timestamp exact target_ms."""
    n = len(samples)
    if n == 0:
        return None
    idx = bisect_left(times, target_ms)
    if idx == 0:
        if abs(times[0] - target_ms) <= max_gap_ms:
            return samples[0].x, samples[0].y
        return None
    if idx >= n:
        if abs(target_ms - times[-1]) <= max_gap_ms:
            return samples[-1].x, samples[-1].y
        return None
    s0 = samples[idx - 1]
    s1 = samples[idx]
    span = s1.time_ms - s0.time_ms
    if span <= 0.0:
        return s0.x, s0.y
    if span > max_gap_ms * 2.0:
        # Trop grand trou : utilise le plus proche s'il est dans la tolérance
        if abs(target_ms - s0.time_ms) <= max_gap_ms:
            return s0.x, s0.y
        if abs(s1.time_ms - target_ms) <= max_gap_ms:
            return s1.x, s1.y
        return None
    alpha = (target_ms - s0.time_ms) / span
    return (
        s0.x + (s1.x - s0.x) * alpha,
        s0.y + (s1.y - s0.y) * alpha,
    )


def _extract_cursor_trail(
    samples: list[CursorSample],
    times: list[float],
    target_ms: float,
    pre_ms: float = 160.0,
    post_ms: float = 120.0,
    max_pts: int = 16,
) -> list[list[float]]:
    """Extrait une mini-trajectoire curseur [x, y, dt_ms] autour d'un miss (~150 octets)."""
    if not samples:
        return []
    lo = bisect_left(times, target_ms - pre_ms)
    hi = bisect_left(times, target_ms + post_ms)
    window = samples[lo:hi]
    if not window:
        return []
    if len(window) > max_pts:
        step = (len(window) - 1) / float(max_pts - 1)
        picked = [window[int(round(i * step))] for i in range(max_pts)]
    else:
        picked = window
    return [
        [round(s.x, 1), round(s.y, 1), round(s.time_ms - target_ms, 0)]
        for s in picked
    ]


_PF_ZONE_LABELS = [
    ["Haut-Gauche", "Haut-Centre", "Haut-Droite"],
    ["Milieu-Gauche", "Centre", "Milieu-Droite"],
    ["Bas-Gauche", "Bas-Centre", "Bas-Droite"],
]

_PF_FINE_COLS = 6
_PF_FINE_ROWS = 4
_PF_COL_LETTERS = ("A", "B", "C", "D", "E", "F")
_PF_COL_NAMES = ("Bord G", "Gauche", "Centre-G", "Centre-D", "Droite", "Bord D")
_PF_ROW_NAMES = ("Haut", "Haut-Milieu", "Bas-Milieu", "Bas")


def _playfield_zone_idx(x: float, y: float) -> tuple[int, int]:
    col = 0 if x < 170.7 else (1 if x < 341.3 else 2)
    row = 0 if y < 128.0 else (1 if y < 256.0 else 2)
    return row, col


def _playfield_fine_idx(x: float, y: float) -> tuple[int, int]:
    col = max(0, min(_PF_FINE_COLS - 1, int((x / 512.0) * _PF_FINE_COLS)))
    row = max(0, min(_PF_FINE_ROWS - 1, int((y / 384.0) * _PF_FINE_ROWS)))
    return row, col


def _playfield_micro_idx(x: float, y: float) -> tuple[int, int]:
    """Grille 9x9 (chaque case 3x3 est subdivisée exactement en 3x3 = 9 sous-cases)."""
    col = max(0, min(8, int((x / 512.0) * 9)))
    row = max(0, min(8, int((y / 384.0) * 9)))
    return row, col


def _jump_direction_key(prev_obj: Optional[HitObject], obj: HitObject) -> Optional[str]:
    if prev_obj is None:
        return None
    dx = obj.x - prev_obj.x
    dy = obj.y - prev_obj.y
    if math.hypot(dx, dy) < 65.0:
        return None
    # En coordonnées écran osu!, y augmente vers le bas
    angle = math.degrees(math.atan2(dy, dx))
    if -22.5 <= angle < 22.5:
        return "E"
    if 22.5 <= angle < 67.5:
        return "SE"
    if 67.5 <= angle < 112.5:
        return "S"
    if 112.5 <= angle < 157.5:
        return "SW"
    if angle >= 157.5 or angle < -157.5:
        return "W"
    if -157.5 <= angle < -112.5:
        return "NW"
    if -112.5 <= angle < -67.5:
        return "N"
    return "NE"


def _compute_cursor_shake_metrics(
    samples: list[CursorSample],
) -> tuple[Optional[float], Optional[float], Optional[float]]:
    """Mesure le micro-tremblement du curseur (shake) au début vs fin de map pour détecter les nerfs."""
    if len(samples) < 40:
        return None, None, None
    t0 = samples[0].time_ms
    t1 = samples[-1].time_ms
    span = t1 - t0
    if span < 8000.0:
        return None, None, None

    early_lim = t0 + span * 0.35
    late_lim = t0 + span * 0.65
    early_devs: list[float] = []
    late_devs: list[float] = []

    for i in range(1, len(samples) - 1):
        s0, s1, s2 = samples[i - 1], samples[i], samples[i + 1]
        dt1 = s1.time_ms - s0.time_ms
        dt2 = s2.time_ms - s1.time_ms
        if not (4.0 <= dt1 <= 45.0 and 4.0 <= dt2 <= 45.0):
            continue
        chord_dx = s2.x - s0.x
        chord_dy = s2.y - s0.y
        chord = math.hypot(chord_dx, chord_dy)
        # Filtre les très grands jumps volontaires et l'immobilité complète
        if chord < 2.0 or chord > 65.0:
            continue
        # Déviation perpendiculaire du point central par rapport au segment lisse s0->s2
        cross = abs((s1.x - s0.x) * chord_dy - (s1.y - s0.y) * chord_dx)
        perp_dev = cross / chord
        if s1.time_ms <= early_lim:
            early_devs.append(perp_dev)
        elif s1.time_ms >= late_lim:
            late_devs.append(perp_dev)

    if len(early_devs) < 12 or len(late_devs) < 12:
        return None, None, None

    early_avg = round(sum(early_devs) / len(early_devs), 2)
    late_avg = round(sum(late_devs) / len(late_devs), 2)
    nerve_pct = round(((late_avg - early_avg) / max(0.35, early_avg)) * 100.0, 1)
    return early_avg, late_avg, nerve_pct


def _compute_diffspike_error_share(
    timeline_points: list[dict[str, Any]],
    strain_curve: list[list[float]],
) -> Optional[float]:
    """Calcule le % d'erreurs survenues sur les pics de difficulté (intensité >= 65/100)."""
    if not strain_curve or len(timeline_points) < 10:
        return None
    errs = [p for p in timeline_points if p.get("j") in ("100", "50", "miss", "sliderbreak")]
    if len(errs) < 3:
        return None

    st_times = [pt[0] for pt in strain_curve]
    on_spike = 0
    for p in errs:
        t_s = float(p.get("t", 0.0) or 0.0)
        idx = bisect_left(st_times, t_s)
        if idx >= len(strain_curve):
            idx = len(strain_curve) - 1
        elif idx > 0 and abs(st_times[idx - 1] - t_s) < abs(st_times[idx] - t_s):
            idx = idx - 1
        if strain_curve[idx][1] >= 65.0:
            on_spike += 1
    return round((on_spike / float(len(errs))) * 100.0, 1)


def _estimate_tap_aim_sync_ms(
    samples: list[CursorSample],
    times: list[float],
    obj: HitObject,
    hit_t: float,
    circle_radius: float,
) -> Optional[float]:
    """Estime le délai (ms) entre l'entrée du curseur dans le cercle et le clic (>0 = curseur en place avant clic)."""
    if len(samples) < 4:
        return None
    lo = bisect_left(times, hit_t - 120.0)
    hi = bisect_left(times, hit_t + 60.0)
    if hi - lo < 2:
        return None

    r_lim = circle_radius * 1.05
    # Cherche le dernier instant où le curseur entre dans le cercle avant ou juste après hit_t
    entry_t: Optional[float] = None
    prev_inside = False
    for i in range(lo, hi):
        s = samples[i]
        inside = math.hypot(s.x - obj.x, s.y - obj.y) <= r_lim
        if inside and not prev_inside:
            entry_t = s.time_ms
        prev_inside = inside
    if entry_t is None:
        return None
    delta = hit_t - entry_t
    if -55.0 <= delta <= 115.0:
        return round(delta, 1)
    return None


def _match_events_to_objects(
    events: list[RecordedHitEvent],
    beatmap: Optional[ParsedBeatmap],
) -> dict[int, HitObject]:
    """Aligne chaque événement enregistré sur le HitObject le plus proche temporellement."""
    if not beatmap or not beatmap.hit_objects:
        return {}

    objs = beatmap.hit_objects
    matched: dict[int, HitObject] = {}
    used_indices: set[int] = set()
    cursor_idx = 0
    n_objs = len(objs)

    for ev in events:
        if ev.judgment == "sliderbreak":
            best_slider: Optional[HitObject] = None
            best_dist = 1e9
            for obj in objs:
                if obj.is_slider and (obj.time - 150.0) <= ev.time_ms <= (obj.end_time + 280.0):
                    d = abs(ev.time_ms - obj.time)
                    if d < best_dist:
                        best_dist = d
                        best_slider = obj
            if best_slider is not None:
                ev.matched_obj_idx = best_slider.index
                matched[ev.seq_index] = best_slider
            continue

        # Les miss purs rapportés par tosu arrivent souvent 120–380 ms après obj.time (fin de la fenêtre de miss)
        is_delayed_miss = ev.judgment == "miss" and ev.offset_ms is None
        target_t = ev.time_ms - (ev.offset_ms or 0.0)
        while cursor_idx < n_objs - 1 and objs[cursor_idx].time < target_t - (480.0 if is_delayed_miss else 260.0):
            cursor_idx += 1

        best_obj: Optional[HitObject] = None
        if is_delayed_miss:
            best_score = 1e9
            for j in range(max(0, cursor_idx - 5), min(n_objs, cursor_idx + 14)):
                if j in used_indices:
                    continue
                cand = objs[j]
                if cand.obj_type == "spinner":
                    continue
                lag = ev.time_ms - cand.time
                if -70.0 <= lag <= 460.0:
                    # Privilégie un objet déjà passé (~140 ms avant le rapport de miss)
                    score = abs(lag - 140.0) if lag >= 0 else (abs(lag) + 180.0)
                    if score < best_score:
                        best_score = score
                        best_obj = cand
        else:
            best_dt = 260.0
            for j in range(max(0, cursor_idx - 3), min(n_objs, cursor_idx + 12)):
                if j in used_indices:
                    continue
                cand = objs[j]
                if cand.obj_type == "spinner":
                    continue
                dt = abs(cand.time - target_t)
                if dt < best_dt:
                    best_dt = dt
                    best_obj = cand

        if best_obj is not None:
            used_indices.add(best_obj.index)
            ev.matched_obj_idx = best_obj.index
            matched[ev.seq_index] = best_obj

    return matched


def _classify_aim_direction(
    prev_obj: Optional[HitObject],
    obj: HitObject,
    cx: float,
    cy: float,
) -> tuple[str, float]:
    """Détermine under-aim vs over-aim vs off-axis par projection sur le vecteur prev -> curr."""
    dist_err = math.hypot(cx - obj.x, cy - obj.y)
    if prev_obj is None:
        return "off_axis", round(dist_err, 1)

    vx = obj.x - prev_obj.x
    vy = obj.y - prev_obj.y
    seg_len_sq = vx * vx + vy * vy
    if seg_len_sq < 400.0:
        return "off_axis", round(dist_err, 1)

    wx = cx - prev_obj.x
    wy = cy - prev_obj.y
    proj = (wx * vx + wy * vy) / seg_len_sq
    if proj < 0.92:
        return "under_aim", round(dist_err, 1)
    if proj > 1.08:
        return "over_aim", round(dist_err, 1)
    return "off_axis", round(dist_err, 1)


def _normalize_finger(key: Optional[str], use_m_keys: bool) -> Optional[str]:
    if not key:
        return None
    if use_m_keys:
        if key == "m1":
            return "k1"
        if key == "m2":
            return "k2"
    if key in ("k1", "k2"):
        return key
    if key == "m1":
        return "k1"
    if key == "m2":
        return "k2"
    return None


def analyze_run(
    session: dict[str, Any],
    recent_baseline: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Produit le rapport de diagnostic complet Post-Map (points forts + axes d'amélioration)."""
    meta: RunMetadata = session["metadata"]
    beatmap: Optional[ParsedBeatmap] = session.get("beatmap")
    hit_errors: list[float] = list(session.get("hit_errors") or [])
    events: list[RecordedHitEvent] = list(session.get("recorded_hits") or [])
    key_counts: dict[str, int] = dict(session.get("key_counts") or {})
    key_hold_times: dict[str, list[float]] = dict(session.get("key_hold_times") or {})
    cursor_samples_raw: list[CursorSample] = list(session.get("cursor_samples") or [])
    cursor_samples, cursor_times = _prepare_cursor_timeline(cursor_samples_raw)
    cursor_reliable: bool = bool(session.get("cursor_reliable", False))
    hit_windows: dict[str, float] = dict(session.get("hit_windows") or {})

    rate = max(0.5, meta.clock_rate or 1.0)
    hw_300 = float(hit_windows.get("great") or (beatmap.hit_window_300 if beatmap else 35.0))
    hw_100 = float(hit_windows.get("ok") or (beatmap.hit_window_100 if beatmap else 80.0))
    circle_radius = beatmap.circle_radius if beatmap else max(8.0, 54.4 - 4.48 * (meta.cs or 4.0))

    matched_objs = _match_events_to_objects(events, beatmap)
    objs_list = beatmap.hit_objects if beatmap else []

    # Auto-calibre les coordonnées curseur sur les 300 confirmés (corrige tout décalage DPI/multi-écran/scaling osu!lazer)
    if cursor_reliable and cursor_samples_raw and matched_objs:
        calibrated_raw, did_calibrate = calibrate_cursor_samples(
            cursor_samples_raw, events, matched_objs, circle_radius
        )
        if did_calibrate:
            session["cursor_samples"] = calibrated_raw
            cursor_samples, cursor_times = _prepare_cursor_timeline(calibrated_raw)

    global_ur = compute_ur(hit_errors, clock_rate=rate)
    mean_offset = _safe_mean(hit_errors)
    drift_active, drift_ms, drift_sev, drift_label = compute_drift(hit_errors, is_fast=True)

    categories = ("jump", "burst_stream", "slider", "reading", "normal")
    pattern_stats: dict[str, dict[str, Any]] = {
        c: {
            "total_notes": 0,
            "errors": 0,
            "c100": 0,
            "c50": 0,
            "miss": 0,
            "slider_breaks": 0,
            "offsets": [],
            "error_offsets": [],
            "bpms": [],
        }
        for c in categories
    }
    stream_segments: dict[str, dict[str, Any]] = {
        "entry": {"total": 0, "errors": 0, "c100": 0, "c50": 0, "miss": 0, "offsets": [], "bpms": [], "keys": {"k1": 0, "k2": 0}},
        "middle": {"total": 0, "errors": 0, "c100": 0, "c50": 0, "miss": 0, "offsets": [], "bpms": [], "keys": {"k1": 0, "k2": 0}},
        "exit": {"total": 0, "errors": 0, "c100": 0, "c50": 0, "miss": 0, "offsets": [], "bpms": [], "keys": {"k1": 0, "k2": 0}},
    }

    if objs_list:
        for obj in objs_list:
            if obj.obj_type == "spinner":
                continue
            cat = "burst_stream" if obj.pattern_type in ("burst", "stream") else obj.pattern_type
            if cat not in pattern_stats:
                cat = "normal"
            pattern_stats[cat]["total_notes"] += 1
            if cat == "burst_stream" and obj.stream_segment in stream_segments:
                stream_segments[obj.stream_segment]["total"] += 1

    use_m_keys = (key_counts.get("k1", 0) + key_counts.get("k2", 0)) == 0 and (
        key_counts.get("m1", 0) + key_counts.get("m2", 0)
    ) > 0
    k_primary = "m1" if use_m_keys else "k1"
    k_secondary = "m2" if use_m_keys else "k2"

    finger_data: dict[str, dict[str, Any]] = {
        "k1": {
            "label": "M1" if use_m_keys else "K1",
            "presses": int(key_counts.get(k_primary, 0)),
            "c300": 0,
            "c100": 0,
            "c50": 0,
            "miss": 0,
            "offsets": [],
            "stream_offsets": [],
        },
        "k2": {
            "label": "M2" if use_m_keys else "K2",
            "presses": int(key_counts.get(k_secondary, 0)),
            "c300": 0,
            "c100": 0,
            "c50": 0,
            "miss": 0,
            "offsets": [],
            "stream_offsets": [],
        },
    }

    mech = {
        "cursor_telemetry_mode": "geometric" if cursor_reliable else "inferred",
        "aim_misses": 0,
        "under_aim": 0,
        "over_aim": 0,
        "off_axis": 0,
        "tapping_misses": 0,
        "tapping_early_errors": 0,
        "tapping_late_errors": 0,
        "notelock_misses": 0,
        "aim_error_distances": [],
        "hit_aim_ratios": [],
        "snap_hit_aim_ratios": [],
        "flow_hit_aim_ratios": [],
        "snap_aim_misses": 0,
        "flow_aim_misses": 0,
        "edge_hits": 0,
        "tap_aim_syncs": [],
        "interpolated_misses": 0,
        "miss_details": [],
    }

    timeline_points: list[dict[str, Any]] = []
    miss_events_times: list[float] = []

    # Analyse spatiale du playfield 512x384 (grille 3x3 + grille fine 6x4 + directions de jumps)
    pf_grid: list[list[dict[str, Any]]] = [
        [
            {"row": r, "col": c, "label": _PF_ZONE_LABELS[r][c], "notes": 0, "errors": 0, "misses": 0}
            for c in range(3)
        ]
        for r in range(3)
    ]
    pf_grid_fine: list[list[dict[str, Any]]] = [
        [
            {
                "row": r,
                "col": c,
                "code": f"{_PF_COL_LETTERS[c]}{r + 1}",
                "label": f"{_PF_ROW_NAMES[r]} {_PF_COL_NAMES[c]}",
                "notes": 0,
                "errors": 0,
                "misses": 0,
            }
            for c in range(_PF_FINE_COLS)
        ]
        for r in range(_PF_FINE_ROWS)
    ]
    pf_grid_micro: list[list[list[int]]] = [[[0, 0, 0] for _ in range(9)] for _ in range(9)]
    error_points: list[list[int]] = []
    dir_stats: dict[str, dict[str, int]] = {
        k: {"notes": 0, "errors": 0, "misses": 0}
        for k in ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
    }
    miss_points: list[dict[str, Any]] = []

    for idx, ev in enumerate(events):
        obj = matched_objs.get(ev.seq_index)
        is_error = ev.judgment in ("100", "50", "miss", "sliderbreak")

        if ev.judgment == "sliderbreak":
            cat = "slider"
        elif obj is not None:
            if obj.pattern_type in ("burst", "stream"):
                cat = "burst_stream"
            elif obj.is_slider and obj.pattern_type == "slider":
                cat = "slider"
            elif obj.pattern_type in pattern_stats:
                cat = obj.pattern_type
            else:
                cat = "normal"
            if cat == "normal" and (meta.ar >= 9.4) and ev.offset_ms is not None and ev.offset_ms >= 18.0:
                cat = "reading"
        else:
            prev_t = events[idx - 1].time_ms if idx > 0 else -1000.0
            dt = (ev.time_ms - prev_t) / rate
            if 25.0 <= dt <= 125.0:
                cat = "burst_stream"
            elif meta.ar >= 9.5 and (ev.offset_ms or 0.0) >= 18.0:
                cat = "reading"
            else:
                cat = "jump" if is_error else "normal"
            pattern_stats[cat]["total_notes"] += 1

        st = pattern_stats[cat]
        if ev.offset_ms is not None:
            st["offsets"].append(ev.offset_ms)
        if is_error:
            st["errors"] += 1
            if ev.offset_ms is not None:
                st["error_offsets"].append(ev.offset_ms)
            if ev.judgment == "100":
                st["c100"] += 1
            elif ev.judgment == "50":
                st["c50"] += 1
            elif ev.judgment == "miss":
                st["miss"] += 1
            elif ev.judgment == "sliderbreak":
                st["slider_breaks"] += 1

        # Enregistre la zone spatiale 3x3, fine 6x4 et la direction de jump si l'objet est aligné
        if obj is not None and obj.obj_type != "spinner":
            zr, zc = _playfield_zone_idx(obj.x, obj.y)
            cell = pf_grid[zr][zc]
            cell["notes"] += 1
            if is_error:
                cell["errors"] += 1
            if ev.judgment in ("miss", "sliderbreak"):
                cell["misses"] += 1

            fr, fc = _playfield_fine_idx(obj.x, obj.y)
            fcell = pf_grid_fine[fr][fc]
            fcell["notes"] += 1
            if is_error:
                fcell["errors"] += 1
            if ev.judgment in ("miss", "sliderbreak"):
                fcell["misses"] += 1

            mr, mc = _playfield_micro_idx(obj.x, obj.y)
            mcell = pf_grid_micro[mr][mc]
            mcell[0] += 1
            if is_error:
                mcell[1] += 1
                j_code = 3 if ev.judgment in ("miss", "sliderbreak") else (2 if ev.judgment == "50" else 1)
                if len(error_points) < 260:
                    error_points.append([int(round(obj.x)), int(round(obj.y)), j_code])
            if ev.judgment in ("miss", "sliderbreak"):
                mcell[2] += 1
            prev_obj_dir = objs_list[obj.index - 1] if obj.index > 0 else None
            dkey = _jump_direction_key(prev_obj_dir, obj)
            if dkey:
                dir_stats[dkey]["notes"] += 1
                if is_error:
                    dir_stats[dkey]["errors"] += 1
                if ev.judgment in ("miss", "sliderbreak"):
                    dir_stats[dkey]["misses"] += 1

        if obj is not None and cat == "burst_stream":
            bpm_val = obj.stream_bpm or obj.bpm
            if bpm_val > 0:
                st["bpms"].append(bpm_val)
            seg = obj.stream_segment
            if seg in stream_segments:
                sseg = stream_segments[seg]
                if ev.offset_ms is not None:
                    sseg["offsets"].append(ev.offset_ms)
                if is_error:
                    sseg["errors"] += 1
                    if ev.judgment == "100":
                        sseg["c100"] += 1
                    elif ev.judgment == "50":
                        sseg["c50"] += 1
                    elif ev.judgment == "miss":
                        sseg["miss"] += 1
                    if bpm_val > 0:
                        sseg["bpms"].append(bpm_val)
                    fkey_norm = _normalize_finger(ev.key, use_m_keys)
                    if fkey_norm in ("k1", "k2"):
                        sseg["keys"][fkey_norm] += 1

        fkey = _normalize_finger(ev.key, use_m_keys)
        if fkey in finger_data:
            fd = finger_data[fkey]
            if ev.judgment == "300":
                fd["c300"] += 1
            elif ev.judgment == "100":
                fd["c100"] += 1
            elif ev.judgment == "50":
                fd["c50"] += 1
            elif ev.judgment == "miss":
                fd["miss"] += 1
            if ev.offset_ms is not None:
                fd["offsets"].append(ev.offset_ms)
                if cat == "burst_stream":
                    fd["stream_offsets"].append(ev.offset_ms)

        if ev.judgment in ("100", "50") and ev.offset_ms is not None:
            if ev.offset_ms < 0:
                mech["tapping_early_errors"] += 1
            else:
                mech["tapping_late_errors"] += 1

        # Précision d'aim sur TOUTES les notes touchées (300/100/50) + Sync Aim↔Tap
        if cursor_reliable and obj is not None and ev.judgment in ("300", "100", "50"):
            hit_t = obj.time + (ev.offset_ms or 0.0)
            interp_hit = _interpolate_cursor_at(cursor_samples, cursor_times, hit_t) if cursor_samples else None
            if interp_hit is not None:
                hcx, hcy = interp_hit
            elif ev.cursor_valid and ev.cursor_x is not None and ev.cursor_y is not None:
                hcx, hcy = ev.cursor_x, ev.cursor_y
            else:
                hcx, hcy = None, None

            if hcx is not None and hcy is not None:
                hdist = math.hypot(hcx - obj.x, hcy - obj.y)
                if hdist <= circle_radius * 1.45:
                    ratio_pct = min(100.0, (hdist / max(1.0, circle_radius)) * 100.0)
                    mech["hit_aim_ratios"].append(ratio_pct)
                    if cat == "jump":
                        mech["snap_hit_aim_ratios"].append(ratio_pct)
                    elif cat in ("burst_stream", "slider"):
                        mech["flow_hit_aim_ratios"].append(ratio_pct)
                    if ratio_pct >= 80.0:
                        mech["edge_hits"] += 1
                sync_ms = _estimate_tap_aim_sync_ms(cursor_samples, cursor_times, obj, hit_t, circle_radius)
                if sync_ms is not None:
                    mech["tap_aim_syncs"].append(sync_ms)

        if ev.judgment == "miss":
            is_cluster = any(abs(ev.time_ms - mt) <= 240.0 for mt in miss_events_times[-3:])
            miss_events_times.append(ev.time_ms)

            cause = "tapping"
            sub_cause = "timing"
            dist_px: Optional[float] = None

            # Interpole le curseur au VRAI timestamp obj.time (corrige le retard ~150-400ms du compteur miss tosu)
            miss_cx: Optional[float] = None
            miss_cy: Optional[float] = None
            if cursor_reliable and obj is not None:
                interp_pos = _interpolate_cursor_at(cursor_samples, cursor_times, obj.time) if cursor_samples else None
                if interp_pos is not None:
                    miss_cx, miss_cy = interp_pos
                    mech["interpolated_misses"] += 1
                elif ev.cursor_valid and ev.cursor_x is not None and ev.cursor_y is not None:
                    miss_cx, miss_cy = ev.cursor_x, ev.cursor_y

            if miss_cx is not None and miss_cy is not None and obj is not None:
                dist = math.hypot(miss_cx - obj.x, miss_cy - obj.y)
                dist_px = round(dist, 1)
                if dist > circle_radius * 1.03:
                    cause = "aim"
                    prev_obj = objs_list[obj.index - 1] if obj.index > 0 else None
                    sub_cause, _ = _classify_aim_direction(prev_obj, obj, miss_cx, miss_cy)
                    mech["aim_misses"] += 1
                    mech[sub_cause] += 1
                    mech["aim_error_distances"].append(dist - circle_radius)
                    if cat == "jump":
                        mech["snap_aim_misses"] += 1
                    elif cat in ("burst_stream", "slider"):
                        mech["flow_aim_misses"] += 1
                else:
                    if cat == "burst_stream" and is_cluster:
                        cause = "notelock"
                        sub_cause = "notelock"
                        mech["notelock_misses"] += 1
                    else:
                        cause = "tapping"
                        sub_cause = "early" if (ev.offset_ms or 0.0) < 0 else "late"
                        mech["tapping_misses"] += 1
            else:
                if cat == "burst_stream" and is_cluster:
                    cause = "notelock"
                    sub_cause = "notelock"
                    mech["notelock_misses"] += 1
                elif ev.offset_ms is not None and abs(ev.offset_ms) >= hw_100 * 0.9:
                    cause = "tapping"
                    sub_cause = "early" if ev.offset_ms < 0 else "late"
                    mech["tapping_misses"] += 1
                elif cat == "jump":
                    cause = "aim"
                    sub_cause = "inferred_jump_aim"
                    mech["aim_misses"] += 1
                else:
                    cause = "tapping"
                    sub_cause = "inferred_timing"
                    mech["tapping_misses"] += 1

            prev_obj_m = objs_list[obj.index - 1] if (obj is not None and obj.index > 0) else None
            miss_trail = (
                _extract_cursor_trail(cursor_samples, cursor_times, obj.time)
                if (cursor_reliable and obj is not None and cursor_samples)
                else []
            )
            miss_entry: dict[str, Any] = {
                "time_ms": round(obj.time if obj is not None else ev.time_ms, 0),
                "pattern": cat,
                "cause": cause,
                "sub_cause": sub_cause,
                "dist_px": dist_px,
                "offset_ms": ev.offset_ms,
            }
            if obj is not None:
                miss_entry["obj_x"] = round(obj.x, 1)
                miss_entry["obj_y"] = round(obj.y, 1)
                miss_points.append(
                    {
                        "x": round(obj.x, 1),
                        "y": round(obj.y, 1),
                        "cause": cause,
                        "sub_cause": sub_cause,
                        "t": round(obj.time / 1000.0, 2),
                    }
                )
            if prev_obj_m is not None:
                miss_entry["prev_x"] = round(prev_obj_m.x, 1)
                miss_entry["prev_y"] = round(prev_obj_m.y, 1)
            if miss_cx is not None and miss_cy is not None:
                miss_entry["cursor_x"] = round(miss_cx, 1)
                miss_entry["cursor_y"] = round(miss_cy, 1)
            if miss_trail:
                miss_entry["trail"] = miss_trail

            mech["miss_details"].append(miss_entry)

        if ev.offset_ms is not None or ev.judgment in ("miss", "sliderbreak"):
            timeline_points.append(
                {
                    "t": round(ev.time_ms / 1000.0, 2),
                    "off": round(ev.offset_ms, 1) if ev.offset_ms is not None else None,
                    "j": ev.judgment,
                    "p": cat,
                    "k": fkey,
                }
            )

    missed_slider_ends = 0
    if meta.total_sliders > 0 and meta.slider_end_hits > 0:
        missed_slider_ends = max(0, meta.total_sliders - meta.slider_end_hits)
    if meta.slider_breaks > pattern_stats["slider"]["slider_breaks"]:
        extra_sb = meta.slider_breaks - pattern_stats["slider"]["slider_breaks"]
        pattern_stats["slider"]["slider_breaks"] += extra_sb
        pattern_stats["slider"]["errors"] += extra_sb

    total_pattern_errors = sum(st["errors"] for st in pattern_stats.values())
    total_100_50 = sum(st["c100"] + st["c50"] for st in pattern_stats.values())

    formatted_patterns: dict[str, Any] = {}
    labels_fr = {
        "jump": "Jumps",
        "burst_stream": "Bursts & Streams",
        "slider": "Sliders",
        "reading": "Reading / AR élevé",
        "normal": "Notes simples",
    }
    for cat in categories:
        st = pattern_stats[cat]
        total_n = st["total_notes"]
        share = round((st["errors"] / total_pattern_errors) * 100.0, 1) if total_pattern_errors > 0 else 0.0
        success_rate = (
            round(_clamp(((total_n - st["errors"]) / total_n) * 100.0, 0.0, 100.0), 1)
            if total_n > 0
            else 100.0
        )
        formatted_patterns[cat] = {
            "label": labels_fr[cat],
            "total_notes": total_n,
            "errors": st["errors"],
            "error_share_pct": share,
            "success_rate_pct": success_rate,
            "c100": st["c100"],
            "c50": st["c50"],
            "miss": st["miss"],
            "slider_breaks": st["slider_breaks"],
            "mean_offset_ms": _safe_mean(st["offsets"]),
            "error_mean_offset_ms": _safe_mean(st["error_offsets"]),
            "ur": compute_ur(st["offsets"], clock_rate=rate),
            "avg_bpm": round(sum(st["bpms"]) / len(st["bpms"]), 0) if st["bpms"] else round(meta.bpm_common, 0),
        }

    formatted_patterns["slider"]["missed_slider_ends"] = missed_slider_ends

    bs_total_err = sum(s["errors"] for s in stream_segments.values())
    formatted_stream_segments: dict[str, Any] = {}
    seg_labels = {"entry": "Entrée", "middle": "Milieu", "exit": "Sortie"}
    for seg_key, sseg in stream_segments.items():
        formatted_stream_segments[seg_key] = {
            "label": seg_labels[seg_key],
            "total": sseg["total"],
            "errors": sseg["errors"],
            "share_of_stream_errors_pct": round((sseg["errors"] / bs_total_err) * 100.0, 1) if bs_total_err > 0 else 0.0,
            "share_of_all_100_pct": round(((sseg["c100"] + sseg["c50"]) / max(1, total_100_50)) * 100.0, 1) if total_100_50 > 0 else 0.0,
            "c100": sseg["c100"],
            "c50": sseg["c50"],
            "miss": sseg["miss"],
            "mean_offset_ms": _safe_mean(sseg["offsets"]),
            "avg_bpm": round(sum(sseg["bpms"]) / len(sseg["bpms"]), 0) if sseg["bpms"] else 0,
            "dominant_key": "K2" if sseg["keys"]["k2"] > sseg["keys"]["k1"] else ("K1" if sseg["keys"]["k1"] > sseg["keys"]["k2"] else "Équilibré"),
        }

    # Symétrie K1 / K2 (avec détection intelligente Single-tap vs Full-Alt)
    total_k_presses = finger_data["k1"]["presses"] + finger_data["k2"]["presses"]
    total_finger_100 = (finger_data["k1"]["c100"] + finger_data["k1"]["c50"]) + (
        finger_data["k2"]["c100"] + finger_data["k2"]["c50"]
    )
    finger_summary: dict[str, Any] = {}
    for fk in ("k1", "k2"):
        fd = finger_data[fk]
        s_offs = fd["stream_offsets"]
        s_drift = 0.0
        if len(s_offs) >= 6:
            mid = len(s_offs) // 2
            s_drift = round(_safe_mean(s_offs[mid:]) - _safe_mean(s_offs[:mid]), 1)
        f_err = fd["c100"] + fd["c50"]
        raw_holds = key_hold_times.get(k_primary if fk == "k1" else k_secondary) or []
        avg_hold = _safe_mean([float(h) for h in raw_holds]) if raw_holds else 0.0
        finger_summary[fk] = {
            "label": fd["label"],
            "presses": fd["presses"],
            "press_share_pct": round((fd["presses"] / total_k_presses) * 100.0, 1) if total_k_presses > 0 else 50.0,
            "c100": fd["c100"],
            "c50": fd["c50"],
            "miss": fd["miss"],
            "error_share_pct": round((f_err / total_finger_100) * 100.0, 1) if total_finger_100 > 0 else 50.0,
            "mean_offset_ms": _safe_mean(fd["offsets"]),
            "ur": compute_ur(fd["offsets"], clock_rate=rate),
            "stream_mean_offset_ms": _safe_mean(s_offs),
            "stream_late_drift_ms": s_drift,
            "avg_hold_ms": avg_hold,
        }

    tapping_style, weakest_finger = _evaluate_tapping_style(finger_summary, total_finger_100)

    total_mech_misses = mech["aim_misses"] + mech["tapping_misses"] + mech["notelock_misses"]
    aim_miss_pct = round((mech["aim_misses"] / total_mech_misses) * 100.0, 1) if total_mech_misses > 0 else 0.0
    tapping_miss_pct = round(((mech["tapping_misses"] + mech["notelock_misses"]) / total_mech_misses) * 100.0, 1) if total_mech_misses > 0 else 0.0
    aim_tendency = "équilibré"
    if mech["aim_misses"] >= 1:
        if mech["under_aim"] > mech["over_aim"]:
            aim_tendency = "under-aim"
        elif mech["over_aim"] > mech["under_aim"]:
            aim_tendency = "over-aim"
        elif mech["cursor_telemetry_mode"] == "inferred":
            aim_tendency = "jumps espacés"

    aim_hits_n = len(mech["hit_aim_ratios"])
    avg_hit_aim_pct = _safe_mean(mech["hit_aim_ratios"]) if aim_hits_n >= 8 else None
    snap_aim_avg_pct = _safe_mean(mech["snap_hit_aim_ratios"]) if len(mech["snap_hit_aim_ratios"]) >= 5 else None
    flow_aim_avg_pct = _safe_mean(mech["flow_hit_aim_ratios"]) if len(mech["flow_hit_aim_ratios"]) >= 5 else None
    edge_hits_pct = round((mech["edge_hits"] / aim_hits_n) * 100.0, 1) if aim_hits_n >= 8 else None
    tap_aim_sync_ms = _safe_mean(mech["tap_aim_syncs"]) if len(mech["tap_aim_syncs"]) >= 6 else None
    shake_early, shake_late, nerve_spike_pct = _compute_cursor_shake_metrics(cursor_samples) if cursor_reliable else (None, None, None)
    strain_curve = list(beatmap.strain_curve) if beatmap and beatmap.strain_curve else []
    errors_on_diffspikes_pct = _compute_diffspike_error_share(timeline_points, strain_curve)

    mechanical_diagnosis = {
        "cursor_telemetry_mode": mech["cursor_telemetry_mode"],
        "cursor_interpolated_misses": mech["interpolated_misses"],
        "circle_radius_px": round(circle_radius, 1),
        "total_misses_analyzed": total_mech_misses,
        "aim_misses": mech["aim_misses"],
        "aim_miss_pct": aim_miss_pct,
        "tapping_misses": mech["tapping_misses"],
        "notelock_misses": mech["notelock_misses"],
        "tapping_miss_pct": tapping_miss_pct,
        "under_aim": mech["under_aim"],
        "over_aim": mech["over_aim"],
        "off_axis": mech["off_axis"],
        "aim_tendency": aim_tendency,
        "avg_aim_overshoot_px": _safe_mean(mech["aim_error_distances"]),
        "aim_hits_measured": aim_hits_n,
        "avg_hit_aim_pct": avg_hit_aim_pct,
        "snap_aim_avg_pct": snap_aim_avg_pct,
        "flow_aim_avg_pct": flow_aim_avg_pct,
        "snap_aim_misses": mech["snap_aim_misses"],
        "flow_aim_misses": mech["flow_aim_misses"],
        "edge_hits_count": mech["edge_hits"],
        "edge_hits_pct": edge_hits_pct,
        "tap_aim_sync_ms": tap_aim_sync_ms,
        "shake_early": shake_early,
        "shake_late": shake_late,
        "nerve_spike_pct": nerve_spike_pct,
        "errors_on_diffspikes_pct": errors_on_diffspikes_pct,
        "tapping_early_errors": mech["tapping_early_errors"],
        "tapping_late_errors": mech["tapping_late_errors"],
        "miss_details": mech["miss_details"][:30],
    }

    finger_symmetry = {
        "k1": finger_summary["k1"],
        "k2": finger_summary["k2"],
        "tapping_style": tapping_style,
        "weakest_finger": weakest_finger,
        "imbalance_pct": round(abs(finger_summary["k1"]["press_share_pct"] - 50.0) * 2.0, 1) if tapping_style == "alternate" else 0.0,
    }

    skill_scores = _compute_skill_scores(
        meta=meta,
        global_ur=global_ur,
        mean_offset=mean_offset,
        drift_ms=drift_ms,
        patterns=formatted_patterns,
        mech=mechanical_diagnosis,
        finger_sym=finger_symmetry,
    )

    # Conserve 100% des notes jusqu'à 2500 objets (décimation uniquement sur les marathons géants)
    if len(timeline_points) > 2500:
        step = max(1, len(timeline_points) // 2200)
        errors_only = [p for p in timeline_points if p["j"] != "300"]
        sampled = timeline_points[::step]
        merged = {(p["t"], p["j"], p["off"]): p for p in sampled}
        for p in errors_only:
            merged[(p["t"], p["j"], p["off"])] = p
        timeline_points = sorted(merged.values(), key=lambda x: x["t"])

    # Finalise l'analyse spatiale du playfield 512x384 (grilles 3x3 et fine 6x4)
    flat_grid: list[dict[str, Any]] = []
    for r in range(3):
        for c in range(3):
            cell = pf_grid[r][c]
            n_c = cell["notes"]
            err_rate = round((cell["errors"] / n_c) * 100.0, 1) if n_c > 0 else 0.0
            flat_grid.append({**cell, "error_rate_pct": err_rate})

    flat_grid_fine: list[dict[str, Any]] = []
    for r in range(_PF_FINE_ROWS):
        for c in range(_PF_FINE_COLS):
            cell = pf_grid_fine[r][c]
            n_c = cell["notes"]
            err_rate = round((cell["errors"] / n_c) * 100.0, 1) if n_c > 0 else 0.0
            flat_grid_fine.append({**cell, "error_rate_pct": err_rate})

    fine_cands = [z for z in flat_grid_fine if z["notes"] >= 3 and z["errors"] >= 2]
    zone_cands = [z for z in flat_grid if z["notes"] >= 4 and z["errors"] >= 2]
    if fine_cands:
        weakest_zone = max(fine_cands, key=lambda z: (z["error_rate_pct"], z["misses"], z["errors"]))
    elif zone_cands:
        weakest_zone = max(zone_cands, key=lambda z: (z["error_rate_pct"], z["misses"], z["errors"]))
    else:
        weakest_zone = None

    formatted_dirs: dict[str, dict[str, Any]] = {}
    dir_cands: list[tuple[str, dict[str, Any]]] = []
    for dk, dv in dir_stats.items():
        dn = dv["notes"]
        rate_d = round((dv["errors"] / dn) * 100.0, 1) if dn > 0 else 0.0
        entry = {**dv, "error_rate_pct": rate_d}
        formatted_dirs[dk] = entry
        if dn >= 3 and dv["errors"] >= 2:
            dir_cands.append((dk, entry))
    weakest_dir = None
    if dir_cands:
        dk_best, dv_best = max(dir_cands, key=lambda item: (item[1]["error_rate_pct"], item[1]["misses"], item[1]["errors"]))
        weakest_dir = {"dir": dk_best, **dv_best}

    flat_micro_9x9: list[list[int]] = [
        pf_grid_micro[r][c] for r in range(9) for c in range(9)
    ]

    playfield_analysis = {
        "has_spatial_data": any(z["notes"] > 0 for z in flat_grid),
        "circle_radius_px": round(circle_radius, 1),
        "grid_cols": _PF_FINE_COLS,
        "grid_rows": _PF_FINE_ROWS,
        "grid_6x4": flat_grid_fine,
        "grid_3x3": flat_grid,
        "grid_9x9": flat_micro_9x9,
        "error_points": error_points,
        "weakest_zone": weakest_zone,
        "directions": formatted_dirs,
        "weakest_direction": weakest_dir,
        "miss_points": miss_points[:40],
    }

    report = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "metadata": meta.to_dict(),
        "summary": {
            "global_ur": global_ur,
            "mean_offset_ms": mean_offset,
            "drift_active": drift_active,
            "drift_ms": drift_ms,
            "drift_severity": drift_sev,
            "drift_label": drift_label,
            "total_events_analyzed": len(events),
            "total_errors": total_pattern_errors,
            "hit_window_300_ms": round(hw_300, 1),
            "hit_window_100_ms": round(hw_100, 1),
        },
        "pattern_breakdown": formatted_patterns,
        "stream_segments": formatted_stream_segments,
        "mechanical_diagnosis": mechanical_diagnosis,
        "playfield_analysis": playfield_analysis,
        "finger_symmetry": finger_symmetry,
        "skill_scores": skill_scores,
        "timeline_points": timeline_points,
        "strain_curve": strain_curve,
        "coach_source": "local",
    }

    return populate_local_coaching(report, recent_baseline=recent_baseline)


def _evaluate_tapping_style(
    finger_summary: dict[str, Any],
    total_finger_100: int,
) -> tuple[str, Optional[str]]:
    k1 = finger_summary["k1"]
    k2 = finger_summary["k2"]
    k1_share = float(k1.get("press_share_pct", 50.0))
    k2_share = float(k2.get("press_share_pct", 50.0))
    min_share = min(k1_share, k2_share)

    if min_share <= 18.0:
        style = "singletap"
    elif min_share <= 38.0:
        style = "hybrid"
    else:
        style = "alternate"

    # Ne désigne un doigt faible que si le joueur joue réellement en alternance
    weakest: Optional[str] = None
    if style == "alternate" and min_share >= 35.0 and total_finger_100 >= 6:
        k1_late_drift = max(0.0, float(k1.get("stream_late_drift_ms", 0.0)))
        k2_late_drift = max(0.0, float(k2.get("stream_late_drift_ms", 0.0)))
        if (k2["error_share_pct"] >= 62.0 and (k2["c100"] + k2["c50"]) >= 4) or (
            k2_late_drift >= 6.5 and k2_late_drift >= k1_late_drift + 5.0
        ):
            weakest = k2["label"]
        elif (k1["error_share_pct"] >= 62.0 and (k1["c100"] + k1["c50"]) >= 4) or (
            k1_late_drift >= 6.5 and k1_late_drift >= k2_late_drift + 5.0
        ):
            weakest = k1["label"]

    return style, weakest


COACHING_VERSION = 2


def _analyze_timeline_dynamics(timeline_points: list[dict[str, Any]]) -> dict[str, Any]:
    """Extrait les dynamiques temporelles : tiers de map, fin de map, clusters de miss, récupération."""
    if len(timeline_points) < 12:
        return {
            "has_data": False,
            "early_err_rate": 0.0,
            "mid_err_rate": 0.0,
            "late_err_rate": 0.0,
            "early_misses": 0,
            "mid_misses": 0,
            "late_misses": 0,
            "miss_clusters": 0,
            "max_miss_chain": 0,
            "isolated_misses": 0,
            "late_offset_shift": 0.0,
        }

    n = len(timeline_points)
    t1 = max(1, n // 3)
    t2 = max(t1 + 1, (2 * n) // 3)
    thirds = (timeline_points[:t1], timeline_points[t1:t2], timeline_points[t2:])

    err_rates: list[float] = []
    miss_counts: list[int] = []
    mean_offs: list[float] = []
    for seg in thirds:
        errs = sum(1 for p in seg if p.get("j") in ("100", "50", "miss", "sliderbreak"))
        misses = sum(1 for p in seg if p.get("j") in ("miss", "sliderbreak"))
        offs = [float(p["off"]) for p in seg if p.get("off") is not None]
        err_rates.append(round((errs / max(1, len(seg))) * 100.0, 1))
        miss_counts.append(misses)
        mean_offs.append(_safe_mean(offs))

    miss_times = [
        float(p.get("t", 0.0) or 0.0)
        for p in timeline_points
        if p.get("j") in ("miss", "sliderbreak")
    ]
    miss_clusters = 0
    max_chain = 1 if miss_times else 0
    isolated = 0
    if miss_times:
        chain = 1
        for i in range(1, len(miss_times)):
            if (miss_times[i] - miss_times[i - 1]) <= 2.2:
                chain += 1
                max_chain = max(max_chain, chain)
            else:
                if chain >= 2:
                    miss_clusters += 1
                else:
                    isolated += 1
                chain = 1
        if chain >= 2:
            miss_clusters += 1
        else:
            isolated += 1

    return {
        "has_data": True,
        "early_err_rate": err_rates[0],
        "mid_err_rate": err_rates[1],
        "late_err_rate": err_rates[2],
        "early_misses": miss_counts[0],
        "mid_misses": miss_counts[1],
        "late_misses": miss_counts[2],
        "miss_clusters": miss_clusters,
        "max_miss_chain": max_chain,
        "isolated_misses": isolated,
        "late_offset_shift": round(mean_offs[2] - mean_offs[0], 1),
    }


def populate_local_coaching(
    report: dict[str, Any],
    recent_baseline: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Génère (ou recalcule pour les anciennes runs) points forts, axes d'amélioration et verdict."""
    meta = report.get("metadata") or {}
    summary = report.get("summary") or {}
    patterns = report.get("pattern_breakdown") or {}
    stream_segments = report.get("stream_segments") or {}
    mech = report.get("mechanical_diagnosis") or {}
    finger_sym = report.get("finger_symmetry") or {}
    timeline_points = report.get("timeline_points") or []

    # Complète success_rate_pct et tapping_style pour compatibilité avec anciennes runs SQLite
    for p in patterns.values():
        if isinstance(p, dict) and "success_rate_pct" not in p:
            tot = int(p.get("total_notes", 0) or 0)
            err = int(p.get("errors", 0) or 0)
            p["success_rate_pct"] = round(_clamp(((tot - err) / tot) * 100.0, 0.0, 100.0), 1) if tot > 0 else 100.0

    if "k1" in finger_sym and "k2" in finger_sym:
        total_f_err = (finger_sym["k1"].get("c100", 0) + finger_sym["k1"].get("c50", 0)) + (
            finger_sym["k2"].get("c100", 0) + finger_sym["k2"].get("c50", 0)
        )
        style, weakest = _evaluate_tapping_style(finger_sym, total_f_err)
        finger_sym["tapping_style"] = style
        finger_sym["weakest_finger"] = weakest
        if style != "alternate":
            finger_sym["imbalance_pct"] = 0.0

    dynamics = _analyze_timeline_dynamics(timeline_points)
    strengths = _build_strengths(meta, summary, patterns, mech, finger_sym, recent_baseline, dynamics)
    action_plan = _build_action_plan(meta, summary, patterns, stream_segments, mech, finger_sym, recent_baseline, dynamics)
    coach_summary = _build_coach_summary(meta, summary, strengths, action_plan)

    report["strengths"] = strengths
    report["action_plan"] = action_plan
    report["coach_summary"] = coach_summary
    report["coaching_version"] = COACHING_VERSION
    if not report.get("coach_source"):
        report["coach_source"] = "local"
    return report


def _build_strengths(
    meta: dict[str, Any],
    summary: dict[str, Any],
    patterns: dict[str, Any],
    mech: dict[str, Any],
    finger_sym: dict[str, Any],
    recent_baseline: Optional[dict[str, Any]] = None,
    dynamics: Optional[dict[str, Any]] = None,
) -> list[dict[str, Any]]:
    """Identifie 4 à 5 vrais points forts diversifiés et chiffrés sur la run."""
    candidates: list[tuple[float, dict[str, Any]]] = []
    dyn = dynamics or {}

    acc = float(meta.get("accuracy", 0.0) or 0.0)
    ur = float(summary.get("global_ur", 0.0) or 0.0)
    mean_off = float(summary.get("mean_offset_ms", 0.0) or 0.0)
    drift_active = bool(summary.get("drift_active", False))
    stars = float(meta.get("stars", 0.0) or 0.0)
    ar = float(meta.get("ar", 0.0) or 0.0)
    cs = float(meta.get("cs", 0.0) or 0.0)
    od = float(meta.get("od", 0.0) or 0.0)
    bpm = round(float(meta.get("bpm_common", 0.0) or 0.0))
    mods = str(meta.get("mods") or "")
    c300 = int(meta.get("count_300", 0) or 0)
    c100 = int(meta.get("count_100", 0) or 0)
    c50 = int(meta.get("count_50", 0) or 0)
    misses = int(meta.get("count_miss", 0) or 0)
    max_combo = int(meta.get("max_combo", 0) or 0)
    total_notes = max(1, c300 + c100 + c50 + misses)
    sb = int(meta.get("slider_breaks", 0) or 0)
    total_sliders = int(meta.get("total_sliders", 0) or 0)
    slider_ends = int(meta.get("slider_end_hits", 0) or 0)
    events_n = int(summary.get("total_events_analyzed", 0) or 0)

    # 1) Progression UR / Acc par rapport à la moyenne récente
    if recent_baseline and recent_baseline.get("count", 0) >= 2:
        avg_ur = float(recent_baseline.get("avg_ur", 0.0) or 0.0)
        avg_acc = float(recent_baseline.get("avg_acc", 0.0) or 0.0)
        if ur > 0 and avg_ur > 0 and (avg_ur - ur) >= 8.0:
            gain = round(avg_ur - ur, 1)
            candidates.append(
                (
                    23.0 + gain * 0.28,
                    {
                        "category": "Progression UR",
                        "headline": f"Régularité en hausse (-{gain:.0f} UR)",
                        "metric_badge": f"UR {ur:.0f} vs moy. {avg_ur:.0f}",
                        "detail": (
                            f"Ton Unstable Rate ({ur:.1f}) bat ta moyenne récente ({avg_ur:.1f}) de {gain:.0f} points : "
                            f"ton contrôle rythmique gagne clairement en propreté."
                        ),
                    },
                )
            )
        if (acc - avg_acc) >= 1.5 and acc >= 86.0:
            gain_acc = round(acc - avg_acc, 2)
            candidates.append(
                (
                    21.0 + gain_acc * 1.8,
                    {
                        "category": "Progression Acc",
                        "headline": f"Précision au-dessus de ta moyenne (+{gain_acc:.1f}%)",
                        "metric_badge": f"{acc:.2f}% vs moy. {avg_acc:.1f}%",
                        "detail": (
                            f"Avec {acc:.2f} % sur cette map ({stars:.2f}★), tu dépasses ta moyenne habituelle "
                            f"de +{gain_acc:.1f} points."
                        ),
                    },
                )
            )

    # 2) Zéro miss / Très peu de miss
    if misses <= 3 and events_n >= 35:
        if misses == 0:
            headline = "Aucun miss sur toute la map"
            detail = f"Exécution propre sans aucun miss (combo max {max_combo}x sur {total_notes} objets) : ta constance tient du début à la fin."
        else:
            headline = f"Très peu de miss ({misses} sur {total_notes} notes)"
            detail = f"Seulement {misses} miss sur toute la map ({stars:.2f}★) : ta lecture et ton aim restent fiables même sur les passages tendus."
        candidates.append(
            (
                22.0 - misses * 2.5,
                {
                    "category": "Constance & Aim",
                    "headline": headline,
                    "metric_badge": f"{misses} miss · {max_combo}x",
                    "detail": detail,
                },
            )
        )

    # 3) Maîtrise des 50 (propreté rythmique sans décrochage brutal)
    if c50 == 0 and total_notes >= 50:
        candidates.append(
            (
                16.5,
                {
                    "category": "Propreté rythmique",
                    "headline": "Zéro 50 sur toute la map",
                    "metric_badge": f"0×50 · {c300}×300",
                    "detail": (
                        f"Aucun jugement 50 sur {total_notes} objets (OD {od:.1f}) : même quand tu dévies légèrement, "
                        f"tu restes dans la fenêtre 100 sans fingerlock ni décrochage brutal."
                    ),
                },
            )
        )
    elif (c50 / total_notes) <= 0.01 and total_notes >= 120:
        candidates.append(
            (
                13.0,
                {
                    "category": "Propreté rythmique",
                    "headline": f"Très peu de 50 ({c50} sur {total_notes} notes)",
                    "metric_badge": f"{c50}×50 · OD {od:.1f}",
                    "detail": f"Moins de 1 % de 50 sur l'ensemble de la map : tu évites les décrochages majeurs de rythme.",
                },
            )
        )

    # 4) Tenue de sliders (0 SB ou taux de fins élevé)
    if total_sliders >= 12 and sb == 0:
        end_ratio = (slider_ends / total_sliders) * 100.0 if slider_ends > 0 else 100.0
        if end_ratio >= 88.0:
            candidates.append(
                (
                    17.5 + (end_ratio - 88.0) * 0.35,
                    {
                        "category": "Sliders",
                        "headline": f"Zéro sliderbreak sur {total_sliders} sliders",
                        "metric_badge": f"0 SB · {end_ratio:.0f}% fins tenues",
                        "detail": (
                            f"Suivi de sliders très propre : aucun sliderbreak et {end_ratio:.0f} % des fins maintenues "
                            f"jusqu'au dernier tick."
                        ),
                    },
                )
            )

    # 5) Points forts par pattern (Jumps, Bursts & Streams, Reading, Notes simples) — autorise jusqu'à 2 patterns forts distincts
    pat_strengths: list[tuple[float, dict[str, Any]]] = []
    for key in ("jump", "burst_stream", "reading", "normal"):
        p = patterns.get(key)
        if not isinstance(p, dict):
            continue
        tot = int(p.get("total_notes", 0) or 0)
        err = int(p.get("errors", 0) or 0)
        sr = float(p.get("success_rate_pct", 0.0) or 0.0)
        min_tot = 10 if key in ("reading", "normal") else 15
        min_sr = 88.0 if key != "normal" else 94.0
        if tot >= min_tot and sr >= min_sr:
            p_ur = float(p.get("ur", 0.0) or 0.0)
            extra = "sans la moindre erreur" if err == 0 else f"avec seulement {err} erreur(s)"
            ur_note = f" (UR {p_ur:.0f})" if p_ur > 0 else ""
            pat_strengths.append(
                (
                    15.5 + (sr - 88.0) * 0.8 + min(4.0, tot * 0.03),
                    {
                        "category": f"Pattern · {p['label']}",
                        "headline": f"{p['label']} très solides ({sr:.0f}%)",
                        "metric_badge": f"{tot - err}/{tot} notes{(' · UR ' + str(int(round(p_ur)))) if p_ur > 0 else ''}",
                        "detail": (
                            f"Belle maîtrise sur les {p['label'].lower()} : {sr:.1f} % de réussite sur {tot} notes{ur_note}, {extra}."
                        ),
                    },
                )
            )
    pat_strengths.sort(key=lambda x: x[0], reverse=True)
    candidates.extend(pat_strengths[:2])

    # 6) Timing bien centré (faible biais moyen)
    if abs(mean_off) <= 5.0 and events_n >= 25:
        sign = "+" if mean_off >= 0 else ""
        candidates.append(
            (
                15.5 + (5.0 - abs(mean_off)) * 0.8,
                {
                    "category": "Calage audio",
                    "headline": f"Timing parfaitement centré ({sign}{mean_off:.1f} ms)",
                    "metric_badge": f"Offset {sign}{mean_off:.1f} ms",
                    "detail": (
                        f"Ton offset moyen ({sign}{mean_off:.1f} ms) reste collé au tempo musical : "
                        f"aucun biais structurel vers l'avance ou le retard."
                    ),
                },
            )
        )

    # 7) Maîtrise Single-Tap valorisée (au lieu d'être critiquée !)
    style = finger_sym.get("tapping_style", "alternate")
    k1 = finger_sym.get("k1") or {}
    k2 = finger_sym.get("k2") or {}
    if style == "singletap":
        dom = k1 if float(k1.get("press_share_pct", 50.0)) >= 50.0 else k2
        dom_ur = float(dom.get("ur", 0.0) or 0.0)
        dom_off = float(dom.get("mean_offset_ms", 0.0) or 0.0)
        if int(dom.get("presses", 0) or 0) >= 60 and (bpm >= 170 or (dom_ur > 0 and dom_ur <= 185.0) or abs(dom_off) <= 5.0):
            candidates.append(
                (
                    15.0 + (2.5 if bpm >= 190 else 0.0) + (2.0 if 0 < dom_ur <= 150 else 0.0),
                    {
                        "category": "Single-tap",
                        "headline": f"Single-tap {dom.get('label', 'K1')} solide à {bpm} BPM",
                        "metric_badge": f"{dom.get('presses', 0)} frappes · {dom_off:+.1f} ms",
                        "detail": (
                            f"Ton doigt principal ({dom.get('label', 'K1')}) tient la cadence en single-tap à {bpm} BPM "
                            f"avec un offset moyen de {dom_off:+.1f} ms"
                            f"{f' et un UR de {dom_ur:.0f}' if dom_ur > 0 else ''}."
                        ),
                    },
                )
            )
    elif style == "alternate" and finger_sym.get("weakest_finger") is None:
        if (int(k1.get("presses", 0) or 0) + int(k2.get("presses", 0) or 0)) >= 40:
            candidates.append(
                (
                    14.0,
                    {
                        "category": "Symétrie K1 / K2",
                        "headline": "Alternance K1 / K2 très homogène",
                        "metric_badge": f"{k1.get('press_share_pct', 50):.0f}% / {k2.get('press_share_pct', 50):.0f}%",
                        "detail": (
                            f"Tes deux doigts maintiennent un niveau très proche ({k1.get('label', 'K1')} UR {k1.get('ur', 0):.0f} "
                            f"vs {k2.get('label', 'K2')} UR {k2.get('ur', 0):.0f}) sans déséquilibre."
                        ),
                    },
                )
            )

    # 8) Stamina / Tenue sur la durée (pas de dérive sur map rapide)
    bs = patterns.get("burst_stream") or {}
    if not drift_active and int(bs.get("total_notes", 0) or 0) >= 20:
        candidates.append(
            (
                14.5,
                {
                    "category": "Stamina",
                    "headline": f"Endurance stable sur {bpm} BPM",
                    "metric_badge": f"Dérive nulle · {bs.get('total_notes', 0)} notes rapides",
                    "detail": (
                        f"Ton timing ne glisse pas vers le retard malgré {bs.get('total_notes', 0)} notes de bursts/streams "
                        f"à {bpm} BPM : bonne gestion de l'effort."
                    ),
                },
            )
        )

    # 9) Fin de map maîtrisée (pas de chute sur le dernier tiers / montée en puissance)
    if dyn.get("has_data"):
        early_er = float(dyn.get("early_err_rate", 0.0))
        late_er = float(dyn.get("late_err_rate", 0.0))
        late_m = int(dyn.get("late_misses", 0))
        if late_m == 0 and late_er <= max(10.0, early_er) and events_n >= 60:
            candidates.append(
                (
                    16.0,
                    {
                        "category": "Fin de map & Nerfs",
                        "headline": "Dernier tiers très propre (0 miss final)",
                        "metric_badge": f"{late_er:.0f}% err fin vs {early_er:.0f}% début",
                        "detail": (
                            f"Tu gardes ton sang-froid sur la fin de map sans aucun miss dans le dernier tiers "
                            f"({late_er:.0f} % d'erreurs contre {early_er:.0f} % au début)."
                        ),
                    },
                )
            )
        elif (early_er - late_er) >= 6.0 and events_n >= 60:
            candidates.append(
                (
                    14.8,
                    {
                        "category": "Adaptation en cours de map",
                        "headline": "Montée en précision après le début",
                        "metric_badge": f"{early_er:.0f}% → {late_er:.0f}% d'erreurs",
                        "detail": (
                            f"Tu t'es calé au fil du morceau : ton taux d'erreur passe de {early_er:.0f} % "
                            f"sur le premier tiers à {late_er:.0f} % sur le dernier."
                        ),
                    },
                )
            )

    # 10) Résilience mentale / Pas de miss en chaîne (miss isolés)
    if dyn.get("has_data") and misses >= 2 and int(dyn.get("miss_clusters", 0)) == 0:
        candidates.append(
            (
                14.2,
                {
                    "category": "Récupération mentale",
                    "headline": "Excellente reprise après chaque miss",
                    "metric_badge": f"0 chaîne de miss · {misses} isolé(s)",
                    "detail": (
                        f"Tes {misses} miss restent isolés sans jamais déclencher de série de ratés : "
                        f"tu te remets tout de suite dans le rythme sans paniquer."
                    ),
                },
            )
        )

    # 11) Maîtrise Aim pur (zéro ou très peu de miss d'aim malgré une map exigeante)
    aim_misses = int(mech.get("aim_misses", 0) or 0)
    tap_misses = int(mech.get("tapping_misses", 0) or 0) + int(mech.get("notelock_misses", 0) or 0)
    if aim_misses <= 1 and stars >= 4.5 and events_n >= 50:
        candidates.append(
            (
                15.2,
                {
                    "category": "Précision Curseur",
                    "headline": f"Aim très fiable ({aim_misses} miss d'aim à {stars:.2f}★)",
                    "metric_badge": f"CS {cs:.1f} · CR {mech.get('circle_radius_px', 36)} px",
                    "detail": (
                        f"Avec seulement {aim_misses} miss attribué à l'aim sur une map {stars:.2f}★ (CS {cs:.1f}), "
                        f"ton placement curseur est bien calé sur la taille des cercles."
                    ),
                },
            )
        )
    elif tap_misses == 0 and misses >= 2 and events_n >= 50:
        candidates.append(
            (
                13.8,
                {
                    "category": "Zéro miss de tapping",
                    "headline": "Aucun miss lié au tapping ou au notelock",
                    "metric_badge": "0 miss tap / 0 notelock",
                    "detail": (
                        f"Tes {misses} miss viennent de l'aim et non de blocages de doigts : "
                        f"tes frappes restent fluides sans notelock."
                    ),
                },
            )
        )

    # 11b) Centrage curseur exceptionnel sur toutes les notes touchées
    avg_hit_aim = mech.get("avg_hit_aim_pct")
    if avg_hit_aim is not None and float(avg_hit_aim) <= 44.0 and int(mech.get("aim_hits_measured", 0) or 0) >= 25:
        candidates.append(
            (
                16.2,
                {
                    "category": "Centrage Aim",
                    "headline": f"Clics bien centrés ({float(avg_hit_aim):.0f}% du rayon)",
                    "metric_badge": f"Centre {float(avg_hit_aim):.0f}% · {mech.get('edge_hits_count', 0)} bords",
                    "detail": (
                        f"Sur {mech.get('aim_hits_measured', 0)} notes mesurées, ton curseur clique en moyenne "
                        f"à {float(avg_hit_aim):.0f} % du rayon du cercle : une marge confortable loin des bords."
                    ),
                },
            )
        )

    # 12) Lecture AR élevé / Mod challenge
    if ar >= 9.3 and acc >= 88.0:
        mod_txt = f" ({mods})" if mods and mods != "NM" else ""
        candidates.append(
            (
                13.4,
                {
                    "category": "Lecture AR",
                    "headline": f"Bonne aisance en AR {ar:.1f}{mod_txt}",
                    "metric_badge": f"AR {ar:.1f} · {acc:.1f}%",
                    "detail": (
                        f"Tu tiens {acc:.1f} % d'accuracy à AR {ar:.1f}{mod_txt} : ta vitesse de lecture suit "
                        f"la densité visuelle de la map."
                    ),
                },
            )
        )

    # 13) Grosse tenue de combo
    combo_ratio = (max_combo / total_notes) * 100.0
    if combo_ratio >= 55.0 and max_combo >= 120:
        candidates.append(
            (
                14.0 + min(4.0, (combo_ratio - 55.0) * 0.08),
                {
                    "category": "Tenue de Combo",
                    "headline": f"Longue séquence sans faute ({max_combo}x)",
                    "metric_badge": f"{combo_ratio:.0f}% de la map en combo",
                    "detail": (
                        f"Tu as enchaîné {max_combo}x de combo ({combo_ratio:.0f} % des objets de la map) : "
                        f"tu as la capacité de tenir le FC sur ce niveau."
                    ),
                },
            )
        )

    # 14) Ratio 300 élevé (si pas déjà couvert)
    ratio_300 = (c300 / total_notes) * 100.0
    if ratio_300 >= 84.0:
        candidates.append(
            (
                11.8 + max(0.0, (ratio_300 - 84.0) * 0.3),
                {
                    "category": "Volume de 300",
                    "headline": f"{ratio_300:.0f}% des notes validées en 300",
                    "metric_badge": f"{c300}/{total_notes} ×300",
                    "detail": (
                        f"Plus de {ratio_300:.0f} % de tes frappes tombent dans la fenêtre 300 "
                        f"(±{summary.get('hit_window_300_ms', 35):.0f} ms) sur cette map {stars:.2f}★."
                    ),
                },
            )
        )

    # Fallback positif pour garantir au moins 3-4 points forts
    if len(candidates) < 4:
        candidates.append(
            (
                9.5,
                {
                    "category": "Engagement & Push",
                    "headline": f"Map {stars:.2f}★ complétée à {bpm} BPM",
                    "metric_badge": f"Combo {max_combo}x · {c300}×300",
                    "detail": (
                        f"Tu es allé au bout d'une map {stars:.2f}★ ({bpm} BPM) avec {c300}×300 et un combo max de {max_combo}x : "
                        f"bonne exposition pour repousser ta zone de confort."
                    ),
                },
            )
        )

    candidates.sort(key=lambda x: x[0], reverse=True)
    selected: list[dict[str, Any]] = []
    seen: set[str] = set()
    for _, item in candidates:
        if item["category"] in seen:
            continue
        seen.add(item["category"])
        selected.append(item)
        if len(selected) >= 5:
            break
    return selected


def _build_action_plan(
    meta: dict[str, Any],
    summary: dict[str, Any],
    patterns: dict[str, Any],
    stream_segments: dict[str, Any],
    mech: dict[str, Any],
    finger_sym: dict[str, Any],
    recent_baseline: Optional[dict[str, Any]] = None,
    dynamics: Optional[dict[str, Any]] = None,
) -> list[dict[str, Any]]:
    """Génère 4 à 5 recommandations variées, concrètes et respectueuses du style de jeu (single-tap inclus)."""
    candidates: list[tuple[float, dict[str, Any]]] = []
    dyn = dynamics or {}

    acc = float(meta.get("accuracy", 0.0) or 0.0)
    ur = float(summary.get("global_ur", 0.0) or 0.0)
    mean_off = float(summary.get("mean_offset_ms", 0.0) or 0.0)
    drift_active = bool(summary.get("drift_active", False))
    drift_ms = float(summary.get("drift_ms", 0.0) or 0.0)
    hw_300 = float(summary.get("hit_window_300_ms", 35.0) or 35.0)
    early_err = int(mech.get("tapping_early_errors", 0) or 0)
    late_err = int(mech.get("tapping_late_errors", 0) or 0)
    tot_tap_err = early_err + late_err
    bpm_map = round(float(meta.get("bpm_common", 0.0) or 0.0))
    stars = float(meta.get("stars", 0.0) or 0.0)
    od = float(meta.get("od", 8.0) or 8.0)
    ar = float(meta.get("ar", 9.0) or 9.0)
    cs = float(meta.get("cs", 4.0) or 4.0)
    c300 = int(meta.get("count_300", 0) or 0)
    c100 = int(meta.get("count_100", 0) or 0)
    c50 = int(meta.get("count_50", 0) or 0)
    misses = int(meta.get("count_miss", 0) or 0)
    total_notes = max(1, c300 + c100 + c50 + misses)

    # 1) Diagnostic Rythme Fin : Calibration Offset vs Rushing vs Retard vs Dispersion UR symétrique
    if abs(mean_off) >= 10.0 and 0 < ur <= 145.0:
        dir_txt = "en avance" if mean_off < 0 else "en retard"
        sugg = f"{-round(mean_off):+d} ms"
        candidates.append(
            (
                20.0 + abs(mean_off) * 0.4,
                {
                    "category": "Calibration Offset",
                    "headline": f"Biais constant ({mean_off:+.1f} ms) malgré un bon UR ({ur:.0f})",
                    "metric_badge": f"Offset {mean_off:+.1f} ms · UR {ur:.0f}",
                    "recommendation": (
                        f"Tu es régulier (UR {ur:.0f}) mais systématiquement {dir_txt} de {mean_off:+.1f} ms : "
                        f"teste un ajustement d'offset audio (environ {sugg}) ou recale ton écoute sur les hitsounds."
                    ),
                },
            )
        )
    elif tot_tap_err >= 6:
        early_ratio = (early_err / tot_tap_err) * 100.0
        late_ratio = (late_err / tot_tap_err) * 100.0

        if early_ratio >= 64.0:
            candidates.append(
                (
                    18.5 + (early_ratio - 62.0) * 0.35 + abs(mean_off) * 0.4,
                    {
                        "category": "Rushing / Anticipation",
                        "headline": f"Clics trop tôt ({early_ratio:.0f}% des 100/50)",
                        "metric_badge": f"{early_err} tôt vs {late_err} tard · {mean_off:+.0f} ms",
                        "recommendation": (
                            f"{early_ratio:.0f} % de tes 100/50 arrivent en avance ({early_err} tôt contre {late_err} tard, "
                            f"offset {mean_off:+.1f} ms) : tu lis plus vite que la musique et précipites le clic. "
                            f"Monte légèrement les hitsounds et attends la fermeture du cercle sur le temps."
                        ),
                    },
                )
            )
        elif late_ratio >= 64.0:
            candidates.append(
                (
                    18.5 + (late_ratio - 62.0) * 0.35 + abs(mean_off) * 0.4,
                    {
                        "category": "Retard de déclenchement",
                        "headline": f"Clics en retard ({late_ratio:.0f}% des 100/50)",
                        "metric_badge": f"{late_err} tard vs {early_err} tôt · {mean_off:+.0f} ms",
                        "recommendation": (
                            f"{late_ratio:.0f} % de tes 100/50 tombent en retard ({late_err} tard, offset moyen "
                            f"{mean_off:+.1f} ms) : déclenche ton tap plus franchement dès que le curseur arrive sur la cible "
                            f"(et vérifie que ton offset audio n'est pas décalé)."
                        ),
                    },
                )
            )
        elif ur >= 150.0:
            target_ur = max(100, int(round(ur * 0.82 / 5.0) * 5))
            candidates.append(
                (
                    17.5 + (ur - 145.0) * 0.14,
                    {
                        "category": "Contrôle rythmique (UR)",
                        "headline": f"Dispersion élevée (UR {ur:.0f}) des deux côtés",
                        "metric_badge": f"UR {ur:.0f} · {early_err} tôt / {late_err} tard",
                        "recommendation": (
                            f"Ton offset moyen est centré ({mean_off:+.1f} ms), mais tes 100 partent autant tôt ({early_err}) "
                            f"que tard ({late_err}) à OD {od:.1f}. Enchaîne 2–3 maps à BPM régulier "
                            f"({max(150, bpm_map - 15)}–{max(165, bpm_map - 5)} BPM) en visant un UR sous {target_ur}."
                        ),
                    },
                )
            )

    # 2) Bursts & Streams — Entrée vs Milieu vs Sortie + Sur-tap vs Manque de vitesse
    bs = patterns.get("burst_stream") or {}
    if int(bs.get("errors", 0) or 0) >= 3 and stream_segments:
        worst_seg_key = max(stream_segments.keys(), key=lambda k: stream_segments[k].get("errors", 0))
        worst_seg = stream_segments[worst_seg_key]
        seg_name = {"entry": "entrées", "middle": "milieux", "exit": "sorties"}[worst_seg_key]
        seg_share = float(worst_seg.get("share_of_stream_errors_pct", 0.0) or 0.0)
        seg_off = float(worst_seg.get("mean_offset_ms", 0.0) or 0.0)
        err_off = float(bs.get("error_mean_offset_ms", seg_off) or seg_off)
        ref_off = err_off if abs(err_off) > abs(seg_off) else seg_off
        bpm_txt = int(worst_seg.get("avg_bpm") or bs.get("avg_bpm") or bpm_map or 180)
        sign = "+" if ref_off >= 0 else ""

        if worst_seg_key == "entry":
            headline = f"Attaque de bursts imprécise ({bpm_txt} BPM)"
            cue = (
                f"tes erreurs démarrent dès la 1ère note du burst ({sign}{ref_off:.0f} ms) : "
                f"anticipe la transition jump → burst en posant proprement le premier clic sur le temps avant d'accélérer."
            )
        elif ref_off <= -10.0:
            headline = f"Sur-tapping sur les {seg_name} de bursts ({bpm_txt} BPM)"
            cue = (
                f"tu sur-tapes trop vite sur les {seg_name} ({sign}{ref_off:.0f} ms) : "
                f"freine consciemment tes doigts et garde un espacement régulier au lieu de précipiter le pattern."
            )
        elif ref_off >= 12.0:
            headline = f"Perte de vitesse sur les {seg_name} ({bpm_txt} BPM)"
            cue = (
                f"tes frappes décrochent vers le retard ({sign}{ref_off:.0f} ms) : "
                f"travaille des bursts courts de 5–9 notes à {max(160, bpm_txt - 12)}–{bpm_txt} BPM en gardant les doigts détendus."
            )
        else:
            headline = f"Irrégularité sur les {seg_name} de bursts ({bpm_txt} BPM)"
            cue = (
                f"ton UR grimpe à {bs.get('ur', 0):.0f} sur les bursts ({bs.get('errors', 0)} erreurs) : "
                f"entraîne-toi sur des triples/quintuples propres pour verrouiller l'espacement entre tes notes."
            )

        candidates.append(
            (
                17.0 + int(bs.get("errors", 0)) * 0.75 + max(0.0, drift_ms * 0.4),
                {
                    "category": "Bursts & Streams",
                    "headline": headline,
                    "metric_badge": f"{bs.get('errors', 0)} err · {seg_share:.0f}% en {seg_name} · {sign}{ref_off:.0f} ms",
                    "recommendation": (
                        f"{bs.get('error_share_pct', 0):.0f} % de tes erreurs proviennent des bursts/streams autour de "
                        f"{bpm_txt} BPM (surtout en {seg_name}, {seg_share:.0f} %) — {cue}"
                    ),
                },
            )
        )

    # 3) Aim & Jumps — distingue Under-aim, Over-aim, Latéral (off-axis), et Sync Aim/Tap
    aim_misses = int(mech.get("aim_misses", 0) or 0)
    jump_p = patterns.get("jump") or {}
    jump_err = int(jump_p.get("errors", 0) or 0)
    jump_sr = float(jump_p.get("success_rate_pct", 100.0) or 100.0)
    under = int(mech.get("under_aim", 0) or 0)
    over = int(mech.get("over_aim", 0) or 0)
    off_axis = int(mech.get("off_axis", 0) or 0)
    avg_dist = float(mech.get("avg_aim_overshoot_px", 0.0) or 0.0)
    px_hint = f" (~{avg_dist:.0f} px hors cercle)" if avg_dist >= 3.0 else ""

    if aim_misses >= 2 or (jump_err >= 6 and jump_sr < 94.0):
        if under >= max(over + 2, 2):
            headline = f"Under-aim sur les jumps ({under} miss trop courts)"
            detail = (
                f"{under} de tes {aim_misses} miss d'aim sont trop courts{px_hint} : "
                f"tu déclenches le clic avant que le curseur n'atteigne le centre du cercle. "
                f"Pousse ton snap 10 % plus loin sur les grands angles."
            )
            badge = f"{under} under-aim · {aim_misses} miss"
        elif over >= max(under + 2, 2):
            headline = f"Over-aim sur les snaps rapides ({over} dépassements)"
            detail = (
                f"{over} de tes {aim_misses} miss d'aim dépassent la cible{px_hint} : "
                f"stabilise ton arrêt curseur en fin de trajectoire et vérifie que ta zone tablette / sensibilité reste maîtrisable."
            )
            badge = f"{over} over-aim · {aim_misses} miss"
        elif off_axis >= max(under + 1, over + 1, 2):
            headline = f"Déviation latérale d'aim ({off_axis} miss hors axe)"
            detail = (
                f"{off_axis} de tes {aim_misses} miss d'aim passent à côté de l'axe du jump{px_hint} : "
                f"travaille des maps de jumps en triangles et étoiles pour corriger la trajectoire de tes changements d'angle."
            )
            badge = f"{off_axis} latéraux · {aim_misses} miss"
        elif aim_misses >= 2:
            headline = f"Précision de snap sur les jumps ({aim_misses} miss)"
            detail = (
                f"Tu cumules {aim_misses} miss d'aim ({under} court, {over} long, {off_axis} latéral) et {jump_err} erreurs sur les jumps "
                f"({jump_sr:.0f} % OK) : lis chaque cercle jusqu'au bout au lieu de regarder déjà le suivant."
            )
            badge = f"{aim_misses} miss aim · {jump_sr:.0f}% jumps"
        else:
            j_off = float(jump_p.get("error_mean_offset_ms", 0.0) or 0.0)
            j_hint = "en avance (tu cliques avant l'arrêt curseur)" if j_off <= -8 else ("en retard" if j_off >= 8 else "avec un UR dispersé")
            headline = f"Synchronisation Aim / Tap sur les jumps ({jump_err} err)"
            detail = (
                f"Les jumps concentrent {jump_p.get('error_share_pct', 0):.0f} % de tes erreurs ({jump_err} notes, {j_hint}) : "
                f"cale exactement le clic sur l'instant où ton curseur se pose sur le cercle."
            )
            badge = f"{jump_p.get('error_share_pct', 0):.0f}% err · {j_off:+.0f} ms"

        candidates.append(
            (
                16.5 + aim_misses * 1.9 + (100.0 - jump_sr) * 0.45,
                {
                    "category": "Aim & Jumps",
                    "headline": headline,
                    "metric_badge": badge,
                    "recommendation": detail,
                },
            )
        )

    # 4) Miss en chaîne / Notelock / Panique après miss (depuis timeline_points)
    notelock = int(mech.get("notelock_misses", 0) or 0)
    clusters = int(dyn.get("miss_clusters", 0) or 0)
    max_chain = int(dyn.get("max_miss_chain", 0) or 0)
    if notelock >= 2 or clusters >= 1:
        if notelock >= 2:
            headline = f"Notelock en série ({notelock} miss bloqués)"
            rec = (
                f"{notelock} miss proviennent de notelocks consécutifs : dès que tu sens un décrochage sur un burst, "
                f"fais une micro-pause de 1 temps et saute directement à la note suivante au lieu de continuer à marteler en décalé."
            )
            badge = f"{notelock} notelock"
        else:
            headline = f"Séries de miss rapprochés (jusqu'à {max_chain} d'affilée)"
            rec = (
                f"{clusters} séquence(s) de miss enchaînés (pic de {max_chain} miss en moins de 2s) : "
                f"après un premier raté, évite de sur-corriger ton curseur et reprends la lecture 1 note plus loin."
            )
            badge = f"{clusters} cluster(s) · max {max_chain}"
        candidates.append(
            (
                15.5 + notelock * 2.2 + clusters * 2.5,
                {
                    "category": "Reprise & Notelock",
                    "headline": headline,
                    "metric_badge": badge,
                    "recommendation": rec,
                },
            )
        )

    # 5) Gestion des 50 (erreurs de timing sévères / fingerlock)
    if c50 >= 3:
        candidates.append(
            (
                14.2 + c50 * 0.9,
                {
                    "category": "Erreurs 50 / Fingerlock",
                    "headline": f"Réduire les 50 ({c50} frappes très décalées)",
                    "metric_badge": f"{c50}×50 · OD {od:.1f}",
                    "recommendation": (
                        f"Tu encaisses {c50} jugements 50 qui pèsent lourd sur l'accuracy : ils arrivent souvent sur des doubles "
                        f"ou changements de rythme mal lus. Repasse les passages clés en mode Practice à 0.85×–0.9×."
                    ),
                },
            )
        )

    # 6) Dynamique de map : Fin de map (choke/nerfs) ou Départ à froid
    if dyn.get("has_data"):
        early_er = float(dyn.get("early_err_rate", 0.0))
        late_er = float(dyn.get("late_err_rate", 0.0))
        late_m = int(dyn.get("late_misses", 0))
        early_m = int(dyn.get("early_misses", 0))

        if (late_er >= early_er + 7.0 and late_er >= 15.0) or (late_m >= 3 and late_m >= early_m + 2):
            candidates.append(
                (
                    15.0 + (late_er - early_er) * 0.35 + late_m * 0.8,
                    {
                        "category": "Fin de map & Nerfs",
                        "headline": f"Chute de précision en fin de map ({late_er:.0f}% err)",
                        "metric_badge": f"Fin {late_er:.0f}% vs Début {early_er:.0f}% · {late_m} miss",
                        "recommendation": (
                            f"Tes erreurs montent nettement sur le dernier tiers ({late_er:.0f} % et {late_m} miss contre "
                            f"{early_er:.0f} % au début) : respire pendant les breaks, détends ta prise de stylo/souris "
                            f"et joue des maps plus longues (2m30+) pour habituer ta concentration à la fin."
                        ),
                    },
                )
            )
        elif (early_er >= late_er + 8.0 and early_er >= 16.0) or (early_m >= 3 and early_m >= late_m + 2):
            candidates.append(
                (
                    13.5 + (early_er - late_er) * 0.3,
                    {
                        "category": "Mise en route",
                        "headline": f"Erreurs concentrées en début de map ({early_er:.0f}%)",
                        "metric_badge": f"Début {early_er:.0f}% vs Fin {late_er:.0f}%",
                        "recommendation": (
                            f"Tu perds la majorité de ta précision dans le premier tiers ({early_er:.0f} % d'erreurs, {early_m} miss) "
                            f"avant de te stabiliser ({late_er:.0f} % en fin de map) : écoute le tempo dès l'intro pour rentrer calé dès les 20 premières notes."
                        ),
                    },
                )
            )

    # 7) Sliders (sliderbreaks, fins lâchées, ou timing de tête de slider)
    sl = patterns.get("slider") or {}
    sb = int(sl.get("slider_breaks", 0) or 0)
    missed_ends = int(sl.get("missed_slider_ends", 0) or 0)
    sl_err = int(sl.get("errors", 0) or 0)
    sl_off = float(sl.get("mean_offset_ms", 0.0) or 0.0)
    total_sliders = int(meta.get("total_sliders", 0) or 0)
    if sb >= 1 or (total_sliders >= 15 and missed_ends >= max(5, int(total_sliders * 0.1))) or (sl_err >= 8 and abs(sl_off) >= 8.0):
        if sb >= 1:
            headline = f"Éliminer les sliderbreaks ({sb} SB)"
            badge = f"{sb} SB" + (f" · {missed_ends} fins" if missed_ends else "")
            rec = (
                f"{sb} sliderbreak(s) coûtent directement ton combo : accompagne le sliderball jusqu'au bout "
                f"avant d'amorcer ton snap vers la cible suivante."
            )
        elif missed_ends >= 5:
            headline = f"Fins de sliders lâchées trop tôt ({missed_ends})"
            badge = f"{missed_ends}/{total_sliders} fins ratées"
            rec = (
                f"Tu lâches {missed_ends} fins de sliders sur {total_sliders} : maintiens la touche une fraction de seconde "
                f"de plus jusqu'au dernier tick pour éviter les 100 gratuits."
            )
        else:
            side = "trop tôt" if sl_off < 0 else "trop tard"
            headline = f"Timing des têtes de sliders ({sl_off:+.0f} ms)"
            badge = f"{sl_err} err · {sl_off:+.0f} ms"
            rec = (
                f"Tu frappes les têtes de sliders {side} ({sl_off:+.0f} ms en moyenne sur {sl_err} erreurs) : "
                f"traite la tête du slider exactement comme un cercle normal pour verrouiller le 300."
            )
        candidates.append(
            (
                14.5 + sb * 3.2 + missed_ends * 0.35,
                {
                    "category": "Sliders",
                    "headline": headline,
                    "metric_badge": badge,
                    "recommendation": rec,
                },
            )
        )

    # 8) Reading / AR élevé / Densité
    rd = patterns.get("reading") or {}
    rd_err = int(rd.get("errors", 0) or 0)
    rd_sr = float(rd.get("success_rate_pct", 100.0) or 100.0)
    if rd_err >= 3 and rd_sr < 92.0:
        candidates.append(
            (
                14.2 + rd_err * 0.9,
                {
                    "category": "Reading & Densité",
                    "headline": f"Lecture sur les passages denses (AR {ar:.1f})",
                    "metric_badge": f"{rd_err} err · {rd_sr:.0f}% OK · AR {ar:.1f}",
                    "recommendation": (
                        f"{rd.get('error_share_pct', 0):.0f} % de tes erreurs tombent sur les changements de rythme / motifs serrés "
                        f"({rd_err} erreurs, offset {rd.get('mean_offset_ms', 0):+.0f} ms) : intègre 2 maps techniques à AR {max(8.5, ar - 0.3):.1f}–{ar:.1f} "
                        f"pour muscler la lecture."
                    ),
                },
            )
        )

    # 9) Petits cercles (CS >= 4.4 avec miss d'aim)
    if cs >= 4.4 and aim_misses >= 2:
        candidates.append(
            (
                13.4 + aim_misses * 0.9,
                {
                    "category": "Précision CS élevé",
                    "headline": f"Adaptation aux petits cercles (CS {cs:.1f})",
                    "metric_badge": f"CS {cs:.1f} · CR {mech.get('circle_radius_px', 34)} px",
                    "recommendation": (
                        f"Sur CS {cs:.1f} (rayon {mech.get('circle_radius_px', 34)} px), la marge d'erreur est réduite : "
                        f"ajoute des maps CS 4.5–5.0 à difficulté légèrement plus basse ({max(3.5, stars - 0.5):.1f}★) pour affûter ton micro-aim."
                    ),
                },
            )
        )

    # 9b) Edge-hits élevés (beaucoup de clics sur les 20% extérieurs du cercle -> risque de miss)
    edge_pct = mech.get("edge_hits_pct")
    if edge_pct is not None and float(edge_pct) >= 24.0 and int(mech.get("edge_hits_count", 0) or 0) >= 12:
        candidates.append(
            (
                14.4 + (float(edge_pct) - 22.0) * 0.25,
                {
                    "category": "Marge d'Aim (Bords)",
                    "headline": f"{float(edge_pct):.0f}% de clics sur le bord du cercle",
                    "metric_badge": f"{mech.get('edge_hits_count', 0)} edge-hits · moy. {mech.get('avg_hit_aim_pct', 0):.0f}%",
                    "recommendation": (
                        f"Même sur tes notes validées, {float(edge_pct):.0f} % tombent dans les 20 % extérieurs du cercle "
                        f"(à quelques pixels du miss) : vise consciemment le centre du chiffre sur les jumps pour sécuriser tes FC."
                    ),
                },
            )
        )

    # 9c) Temps d'appui excessif (crispation doigts)
    dom_hold = max(
        float((finger_sym.get("k1") or {}).get("avg_hold_ms", 0.0) or 0.0),
        float((finger_sym.get("k2") or {}).get("avg_hold_ms", 0.0) or 0.0),
    )
    if dom_hold >= 95.0 and bpm_map >= 175:
        candidates.append(
            (
                12.8,
                {
                    "category": "Relâchement des doigts",
                    "headline": f"Temps d'appui élevé ({dom_hold:.0f} ms en moyenne)",
                    "metric_badge": f"Hold {dom_hold:.0f} ms · {bpm_map} BPM",
                    "recommendation": (
                        f"Tu maintiens ta touche en moyenne {dom_hold:.0f} ms sur des cercles à {bpm_map} BPM : "
                        f"allège la pression sur les switches pour rebondir plus vite et économiser ta stamina."
                    ),
                },
            )
        )

    # 10) Précision sur OD exigeant (OD >= 8.8 avec beaucoup de 100 malgré peu de miss)
    if od >= 8.8 and c100 >= max(14, int(total_notes * 0.08)) and misses <= 5:
        candidates.append(
            (
                13.8 + min(5.0, (c100 / total_notes) * 30.0),
                {
                    "category": "Précision OD élevé",
                    "headline": f"Affiner la fenêtre 300 sur OD {od:.1f} (±{hw_300:.0f} ms)",
                    "metric_badge": f"{c100}×100 · OD {od:.1f}",
                    "recommendation": (
                        f"Tes {c100}×100 montrent que tu passes la map facilement ({misses} miss) mais la fenêtre 300 "
                        f"de ±{hw_300:.0f} ms te punit : vise des maps OD 9+ à tempo modéré avec pour seul but 97 %+ d'accuracy."
                    ),
                },
            )
        )

    # 11) Dérive de stamina explicite
    if drift_active and drift_ms >= 8.0:
        candidates.append(
            (
                15.0 + drift_ms * 0.5,
                {
                    "category": "Stamina",
                    "headline": f"Fatigue progressive (+{drift_ms:.0f} ms de dérive)",
                    "metric_badge": f"Dérive +{drift_ms:.0f} ms",
                    "recommendation": (
                        f"Ton timing glisse progressivement de +{drift_ms:.0f} ms vers le retard en cours de map : "
                        f"relâche la crispation dans le poignet et l'avant-bras pendant les sliders longs et les pauses."
                    ),
                },
            )
        )

    # 12) Symétrie K1/K2 — UNIQUEMENT si le joueur joue réellement en alternance (jamais en single-tap !)
    style = finger_sym.get("tapping_style", "alternate")
    weak_f = finger_sym.get("weakest_finger")
    if style == "alternate" and weak_f:
        k1 = finger_sym["k1"]
        k2 = finger_sym["k2"]
        wf = k2 if weak_f == k2["label"] else k1
        sf = k1 if wf is k2 else k2
        candidates.append(
            (
                14.5 + max(0.0, wf["error_share_pct"] - 58.0) * 0.45,
                {
                    "category": "Symétrie K1 / K2",
                    "headline": f"Écart de régularité sur {wf['label']}",
                    "metric_badge": f"{wf['label']} : {wf['error_share_pct']:.0f}% des 100/50",
                    "recommendation": (
                        f"En alternance, {wf['label']} génère {wf['error_share_pct']:.0f} % de tes 100/50 (UR {wf['ur']:.0f} contre "
                        f"{sf['ur']:.0f} sur {sf['label']}) : démarre volontairement tes patterns sur {wf['label']} pendant 5 min d'échauffement."
                    ),
                },
            )
        )

    # 13) Proche du FC (1–3 miss) -> conversion en FC
    if 1 <= misses <= 3 and acc >= 90.0:
        candidates.append(
            (
                12.5,
                {
                    "category": "Conversion FC",
                    "headline": f"FC à portée de main ({misses} miss seulement)",
                    "metric_badge": f"{misses} miss · {acc:.1f}%",
                    "recommendation": (
                        f"Il ne te manque que {misses} note(s) pour le FC sur cette map {stars:.2f}★ : "
                        f"isole la section où tu as raté 2–3 fois dans l'éditeur/practice avant de retenter un run complet."
                    ),
                },
            )
        )

    # 14) Fallbacks variés si la run est très propre (pour toujours offrir 3–4 pistes pertinentes)
    if len(candidates) < 4:
        candidates.append(
            (
                9.5,
                {
                    "category": "Montée en palier",
                    "headline": f"Prêt à tester +{0.3:.1f}★ ou +10 BPM",
                    "metric_badge": f"UR {ur:.0f} · {stars:.2f}★",
                    "recommendation": (
                        f"Run solide à {acc:.1f} % (fenêtre 300 ±{hw_300:.0f} ms) : monte progressivement autour de "
                        f"{stars + 0.3:.2f}★ ou {bpm_map + 10} BPM pour continuer à challenger ton aim et ta vitesse."
                    ),
                },
            )
        )
    if len(candidates) < 4 and c100 >= 5:
        candidates.append(
            (
                8.5,
                {
                    "category": "Finition Accuracy",
                    "headline": f"Convertir les {c100}×100 restants en 300",
                    "metric_badge": f"{c100}×100 · ±{hw_300:.0f} ms",
                    "recommendation": (
                        f"Travaille la propreté sur les transitions (jumps ↔ sliders ↔ bursts) en gardant "
                        f"une écoute active du rythme pour gratter tes {c100}×100."
                    ),
                },
            )
        )
    if len(candidates) < 4:
        candidates.append(
            (
                7.5,
                {
                    "category": "Variété de skillsets",
                    "headline": "Mixer les styles de maps à ce niveau",
                    "metric_badge": f"{stars:.2f}★ · {bpm_map} BPM",
                    "recommendation": (
                        f"À ce palier ({stars:.2f}★), alterne entre maps jumps, maps bursts courts et maps techniques/sliders "
                        f"pour faire progresser tes 4 scores en parallèle."
                    ),
                },
            )
        )

    candidates.sort(key=lambda item: item[0], reverse=True)
    selected: list[dict[str, Any]] = []
    seen_cats: set[str] = set()
    for _, rec in candidates:
        if rec["category"] in seen_cats:
            continue
        seen_cats.add(rec["category"])
        rec["priority"] = len(selected) + 1
        selected.append(rec)
        if len(selected) >= 5:
            break
    return selected


def _lower_first(s: str) -> str:
    return (s[0].lower() + s[1:]) if s else s


def _build_coach_summary(
    meta: dict[str, Any],
    summary: dict[str, Any],
    strengths: list[dict[str, Any]],
    action_plan: list[dict[str, Any]],
) -> str:
    acc = float(meta.get("accuracy", 0.0) or 0.0)
    ur = float(summary.get("global_ur", 0.0) or 0.0)
    top_plus = _lower_first(strengths[0]["headline"]) if strengths else f"accuracy {acc:.1f}%"
    top_focus = _lower_first(action_plan[0]["headline"]) if action_plan else "maintien de la régularité"
    return (
        f"Point fort principal : {top_plus}. "
        f"Priorité suivante : {top_focus} (Acc {acc:.2f} %, UR {ur:.0f})."
    )


def _compute_skill_scores(
    meta: RunMetadata,
    global_ur: float,
    mean_offset: float,
    drift_ms: float,
    patterns: dict[str, Any],
    mech: dict[str, Any],
    finger_sym: dict[str, Any],
) -> dict[str, float]:
    total_notes = max(1, meta.count_300 + meta.count_100 + meta.count_50 + meta.count_miss)

    jump_err = patterns["jump"]["errors"]
    jump_total = max(1, patterns["jump"]["total_notes"])
    aim_penalty = (mech["aim_misses"] * 8.5) + (jump_err / jump_total) * 42.0
    aim = _clamp(100.0 - aim_penalty, 15.0, 100.0)

    ur_penalty = max(0.0, (global_ur - 70.0) * 0.38) if global_ur > 0 else 15.0
    off_penalty = max(0.0, abs(mean_offset) - 4.0) * 1.0
    tap_miss_penalty = (mech["tapping_misses"] + mech["notelock_misses"]) * 8.5
    acc_factor = max(0.0, (100.0 - meta.accuracy) * 2.0)
    tapping = _clamp(100.0 - ur_penalty - off_penalty - tap_miss_penalty - acc_factor * 0.45, 15.0, 100.0)

    read_err = patterns["reading"]["errors"]
    read_total = max(1, patterns["reading"]["total_notes"])
    sb_penalty = patterns["slider"]["slider_breaks"] * 7.0 + patterns["slider"].get("missed_slider_ends", 0) * 0.9
    read_penalty = (read_err / read_total) * 52.0 + sb_penalty + (meta.count_miss / total_notes) * 32.0
    reading = _clamp(100.0 - read_penalty, 15.0, 100.0)

    bs_err = patterns["burst_stream"]["errors"]
    bs_total = max(1, patterns["burst_stream"]["total_notes"])
    drift_pen = max(0.0, drift_ms - 4.0) * 1.8
    finger_drift = max(
        0.0,
        finger_sym["k1"]["stream_late_drift_ms"],
        finger_sym["k2"]["stream_late_drift_ms"],
    )
    stamina_pen = (bs_err / bs_total) * 48.0 + drift_pen + max(0.0, finger_drift - 4.0) * 1.2 + mech["notelock_misses"] * 8.0
    stamina = _clamp(100.0 - stamina_pen, 15.0, 100.0)

    return {
        "aim": round(aim, 1),
        "tapping": round(tapping, 1),
        "reading": round(reading, 1),
        "stamina": round(stamina, 1),
    }
