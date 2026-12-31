"""Application FastAPI + Uvicorn d'OsuCoach (API REST, WebSocket live, Overlay & Dashboard)."""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

from fastapi import Body, FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .ai_coach import (
    ask_coach_about_run,
    ask_coach_about_session,
    enhance_run_with_ai,
    enhance_session_with_ai,
    load_ai_settings,
    public_ai_settings,
    sanitize_cached_ai_report,
    save_ai_settings,
)
from .analyzer import COACHING_VERSION, analyze_run, populate_local_coaching
from .config import APP_HOST, APP_PORT, BUILD_VERSION, FRONTEND_DIR, UI_BROADCAST_HZ
from .database import CoachDatabase
from .profile_analytics import (
    add_custom_goal,
    build_comfort_profile,
    build_recommendations,
    delete_goal,
    evaluate_session_goals,
    generate_smart_goals,
)
from .realtime_engine import RealtimeEngine
from .replay_store import build_replay_payload, calibrate_replay_dict, compress_replay, decompress_replay
from .session_recap import build_session_recap
from .simulator import RunSimulator
from .tosu_client import TosuClient
from .updater import updater

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("osucoach.main")


class ConnectionHub:
    """Diffuse les mises à jour temps réel et les rapports post-map aux clients navigateur."""

    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self._clients.add(ws)

    def disconnect(self, ws: WebSocket) -> None:
        self._clients.discard(ws)

    @property
    def count(self) -> int:
        return len(self._clients)

    async def broadcast(self, message: dict[str, Any]) -> None:
        if not self._clients:
            return
        payload = json.dumps(message, ensure_ascii=False)
        dead: list[WebSocket] = []
        for ws in list(self._clients):
            try:
                await ws.send_text(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._clients.discard(ws)


db = CoachDatabase()
hub = ConnectionHub()


def _ensure_enriched(report: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """Met à jour à la volée les anciens rapports SQLite (nouveau moteur diversifié + nettoyage single-tap)."""
    if not report:
        return None
    if str(report.get("coach_source", "local")).startswith("ai:"):
        return sanitize_cached_ai_report(report)
    if (
        "strengths" not in report
        or "coach_summary" not in report
        or int(report.get("coaching_version") or 0) < COACHING_VERSION
    ):
        src = (report.get("metadata") or {}).get("source", "live")
        baseline = db.get_recent_baseline(limit=8, source=src)
        return populate_local_coaching(report, recent_baseline=baseline)
    return report


async def _handle_run_completed(session: dict[str, Any]) -> None:
    src = session["metadata"].source
    baseline = db.get_recent_baseline(limit=8, source=src)
    report = analyze_run(session, recent_baseline=baseline)

    ai_cfg = load_ai_settings()
    if ai_cfg.get("provider", "local") != "local" and ai_cfg.get("auto_enhance_runs"):
        report, _ = await enhance_run_with_ai(report, recent_baseline=baseline)

    run_id = db.save_run(report)
    engine.latest_report_id = run_id

    # Sauvegarde le replay complet compressé (zlib ~25-40 Ko)
    replay_payload = build_replay_payload(session, report)
    if replay_payload is not None:
        blob = compress_replay(replay_payload)
        r_size = db.save_replay(run_id, blob)
        report["has_replay"] = True
        report["replay_size_kb"] = round(r_size / 1024.0, 1)
        db.update_run_report(run_id, report)
    else:
        report["has_replay"] = False

    logger.info(
        "Rapport Post-Map #%d généré : %s [%s] (Acc %.2f%%, UR %.1f)",
        run_id,
        report["metadata"].get("title"),
        report["metadata"].get("version"),
        report["metadata"].get("accuracy", 0.0),
        report["summary"].get("global_ur", 0.0),
    )
    await hub.broadcast({"type": "report", "data": report})


engine = RealtimeEngine(on_run_completed=_handle_run_completed)
tosu_client = TosuClient(engine)
simulator = RunSimulator(engine)


async def _broadcast_loop(stop_event: asyncio.Event) -> None:
    interval = 1.0 / max(1, UI_BROADCAST_HZ)
    while not stop_event.is_set():
        if hub.count > 0:
            snap = engine.get_snapshot().to_dict()
            snap["simulator_running"] = simulator.is_running
            await hub.broadcast({"type": "live", "data": snap})
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    latest = db.get_latest_run()
    if latest:
        engine.latest_report_id = latest.get("id")

    stop_event = asyncio.Event()
    await tosu_client.start()
    broadcaster = asyncio.create_task(_broadcast_loop(stop_event), name="ui-broadcaster")
    logger.info("OsuCoach démarré sur http://%s:%d", APP_HOST, APP_PORT)
    try:
        yield
    finally:
        stop_event.set()
        broadcaster.cancel()
        await simulator.stop()
        await tosu_client.stop()
        await asyncio.gather(broadcaster, return_exceptions=True)


app = FastAPI(title="OsuCoach", version=BUILD_VERSION, lifespan=lifespan)


@app.middleware("http")
async def disable_static_cache(request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path in ("/", "/overlay") or path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return response


if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.get("/", include_in_schema=False)
async def serve_dashboard() -> FileResponse:
    return FileResponse(FRONTEND_DIR / "index.html")


@app.get("/overlay", include_in_schema=False)
async def serve_overlay() -> FileResponse:
    return FileResponse(FRONTEND_DIR / "overlay.html")


@app.get("/api/status")
async def get_status() -> dict[str, Any]:
    snap = engine.get_snapshot().to_dict()
    return {
        "version": BUILD_VERSION,
        "tosu_connected": engine.tosu_connected,
        "mode": engine.mode,
        "simulator_running": simulator.is_running,
        "game_state": engine.game_state_name,
        "cursor_tracking": engine.cursor_tracker.has_reliable_movement,
        "display_info": engine.cursor_tracker.get_display_info(),
        "ai_provider": load_ai_settings().get("provider", "local"),
        "update": updater.get_status(),
        "snapshot": snap,
    }


@app.get("/api/update/status")
async def get_update_status() -> dict[str, Any]:
    return updater.get_status()


@app.post("/api/update/check")
async def trigger_update_check() -> dict[str, Any]:
    import threading
    threading.Thread(
        target=lambda: updater.check_now(auto_apply=True),
        name="osucoach-api-update",
        daemon=True,
    ).start()
    return updater.get_status()


@app.get("/api/runs")
async def list_runs(limit: int = Query(default=40, ge=1, le=200)) -> dict[str, Any]:
    return {"runs": db.get_recent_runs(limit=limit)}


@app.get("/api/runs/latest")
async def latest_run() -> dict[str, Any]:
    report = _ensure_enriched(db.get_latest_run())
    if report and report.get("id"):
        report["has_replay"] = db.has_replay(int(report["id"]))
    return {"report": report}


@app.get("/api/runs/{run_id}")
async def get_run(run_id: int) -> dict[str, Any]:
    report = _ensure_enriched(db.get_run_by_id(run_id))
    if report is None:
        raise HTTPException(status_code=404, detail="Run introuvable")
    report["has_replay"] = db.has_replay(run_id)
    return {"report": report}


def _detect_audio_mime(path: Path) -> Optional[str]:
    """Détecte le vrai type MIME audio via les magic bytes (indispensable pour les fichiers hashés sans extension d'osu!lazer)."""
    try:
        with path.open("rb") as fh:
            head = fh.read(16)
    except Exception:
        return None
    if not head:
        return None
    if head.startswith(b"OggS"):
        return "audio/ogg"
    if head.startswith(b"RIFF") and head[8:12] == b"WAVE":
        return "audio/wav"
    if head.startswith(b"fLaC"):
        return "audio/flac"
    if head.startswith(b"ID3") or (len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0):
        return "audio/mpeg"
    if len(head) >= 12 and head[4:8] == b"ftyp":
        return "audio/mp4"
    ext = path.suffix.lower()
    if ext == ".mp3":
        return "audio/mpeg"
    if ext == ".ogg":
        return "audio/ogg"
    if ext == ".wav":
        return "audio/wav"
    return None


@app.get("/api/runs/{run_id}/replay")
async def get_run_replay(run_id: int) -> dict[str, Any]:
    row = db.get_replay_blob(run_id)
    if row is None:
        raise HTTPException(
            status_code=404,
            detail="Aucun replay complet enregistré pour cette ancienne run. Joue une nouvelle map (ou lance une simulation) pour l'enregistrer.",
        )
    blob, size_bytes = row
    data = calibrate_replay_dict(decompress_replay(blob))
    data["size_kb"] = round(size_bytes / 1024.0, 1)
    rep = db.get_run_by_id(run_id)
    audio_path_str = str(((rep or {}).get("metadata") or {}).get("audio_path") or "").strip()
    has_audio = bool(audio_path_str and Path(audio_path_str).is_file() and _detect_audio_mime(Path(audio_path_str)))
    if isinstance(data.get("meta"), dict):
        data["meta"]["has_audio"] = has_audio
    return data


@app.get("/api/runs/{run_id}/audio")
async def get_run_audio(run_id: int) -> FileResponse:
    rep = db.get_run_by_id(run_id)
    if rep is None:
        raise HTTPException(status_code=404, detail="Run introuvable")
    audio_path_str = str((rep.get("metadata") or {}).get("audio_path") or "").strip()
    if not audio_path_str:
        raise HTTPException(status_code=404, detail="Aucun fichier audio associé à cette run.")
    p = Path(audio_path_str)
    if not p.is_file():
        raise HTTPException(status_code=404, detail="Fichier audio introuvable sur le disque.")
    mime = _detect_audio_mime(p)
    if not mime:
        raise HTTPException(status_code=415, detail="Format audio non reconnu.")
    return FileResponse(p, media_type=mime)


@app.get("/api/runs/{run_id}/siblings")
async def get_run_siblings(run_id: int) -> dict[str, Any]:
    return {"siblings": db.get_map_replay_siblings(run_id)}


@app.post("/api/runs/{run_id}/ai")
async def ai_enhance_run(run_id: int) -> dict[str, Any]:
    report = _ensure_enriched(db.get_run_by_id(run_id))
    if report is None:
        raise HTTPException(status_code=404, detail="Run introuvable")
    src = (report.get("metadata") or {}).get("source", "live")
    baseline = db.get_recent_baseline(limit=8, source=src, exclude_run_id=run_id)
    enhanced, warning = await enhance_run_with_ai(report, recent_baseline=baseline)
    if not warning:
        db.update_run_report(run_id, enhanced)
    return {"report": enhanced, "warning": warning}


@app.delete("/api/runs/{run_id}")
async def remove_run(run_id: int) -> dict[str, Any]:
    deleted = db.delete_run(run_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Run introuvable")
    return {"deleted": True, "id": run_id}


@app.get("/api/skills/progression")
async def skills_progression(limit: int = Query(default=25, ge=2, le=100)) -> dict[str, Any]:
    return db.get_skill_progression(limit=limit)


@app.get("/api/maps")
async def list_played_maps(include_simulation: bool = Query(default=True)) -> dict[str, Any]:
    return {"maps": db.get_played_maps(include_simulation=include_simulation)}


@app.get("/api/maps/history")
async def map_history(
    title: str = Query(..., min_length=1),
    version: str = Query(default=""),
) -> dict[str, Any]:
    return db.get_map_history(title=title, version=version)


@app.get("/api/session/recap")
async def session_recap(
    session_index: int = Query(default=0, ge=0, le=50),
    include_simulation: bool = Query(default=False),
) -> dict[str, Any]:
    all_runs = db.get_full_runs(limit=150)
    return build_session_recap(
        all_runs=all_runs,
        session_index=session_index,
        include_simulation=include_simulation,
    )


@app.post("/api/session/recap/ai")
async def session_recap_ai(
    session_index: int = Query(default=0, ge=0, le=50),
    include_simulation: bool = Query(default=False),
) -> dict[str, Any]:
    all_runs = db.get_full_runs(limit=150)
    recap = build_session_recap(
        all_runs=all_runs,
        session_index=session_index,
        include_simulation=include_simulation,
    )
    if recap.get("empty"):
        return {"recap": recap, "warning": "Aucune run disponible pour le bilan de session."}
    enhanced, warning = await enhance_session_with_ai(recap)
    return {"recap": enhanced, "warning": warning}


@app.post("/api/runs/{run_id}/ask")
async def ask_run_coach(run_id: int, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    report = _ensure_enriched(db.get_run_by_id(run_id))
    if report is None:
        raise HTTPException(status_code=404, detail="Run introuvable")
    question = str(payload.get("question") or "").strip()
    history = payload.get("history") if isinstance(payload.get("history"), list) else []
    src = (report.get("metadata") or {}).get("source", "live")
    baseline = db.get_recent_baseline(limit=8, source=src, exclude_run_id=run_id)
    answer, source, warning = await ask_coach_about_run(
        report, question, history=history, recent_baseline=baseline
    )
    return {"answer": answer, "coach_source": source, "warning": warning}


@app.post("/api/session/recap/ask")
async def ask_session_coach(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    question = str(payload.get("question") or "").strip()
    session_index = int(payload.get("session_index", 0) or 0)
    include_simulation = bool(payload.get("include_simulation", False))
    history = payload.get("history") if isinstance(payload.get("history"), list) else []
    all_runs = db.get_full_runs(limit=150)
    recap = build_session_recap(
        all_runs=all_runs,
        session_index=session_index,
        include_simulation=include_simulation,
    )
    if recap.get("empty"):
        return {"answer": "", "coach_source": "local", "warning": "Aucune session disponible."}
    answer, source, warning = await ask_coach_about_session(recap, question, history=history)
    return {"answer": answer, "coach_source": source, "warning": warning}


@app.get("/api/analytics/comfort")
async def analytics_comfort(include_simulation: bool = Query(default=False)) -> dict[str, Any]:
    all_runs = db.get_full_runs(limit=200)
    return build_comfort_profile(all_runs, include_simulation=include_simulation)


@app.get("/api/analytics/recommendations")
async def analytics_recommendations(include_simulation: bool = Query(default=False)) -> dict[str, Any]:
    all_runs = db.get_full_runs(limit=200)
    played_maps = db.get_played_maps(include_simulation=include_simulation)
    return build_recommendations(all_runs, played_maps, include_simulation=include_simulation)


@app.get("/api/goals")
async def get_session_goals(
    session_index: int = Query(default=0, ge=0, le=50),
    include_simulation: bool = Query(default=False),
) -> dict[str, Any]:
    all_runs = db.get_full_runs(limit=150)
    return evaluate_session_goals(
        all_runs,
        session_index=session_index,
        include_simulation=include_simulation,
    )


@app.post("/api/goals")
async def create_session_goal(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    goal = add_custom_goal(
        goal_type=str(payload.get("type") or "acc_over"),
        threshold=float(payload.get("threshold", 92.0) or 0.0),
        target_count=int(payload.get("target_count", 1) or 1),
        custom_title=str(payload.get("title") or ""),
    )
    all_runs = db.get_full_runs(limit=150)
    state = evaluate_session_goals(
        all_runs,
        session_index=int(payload.get("session_index", 0) or 0),
        include_simulation=bool(payload.get("include_simulation", False)),
    )
    return {"goal": goal, **state}


@app.post("/api/goals/generate")
async def regenerate_session_goals(
    session_index: int = Query(default=0, ge=0, le=50),
    include_simulation: bool = Query(default=False),
) -> dict[str, Any]:
    all_runs = db.get_full_runs(limit=150)
    generate_smart_goals(all_runs, include_simulation=include_simulation)
    return evaluate_session_goals(
        all_runs,
        session_index=session_index,
        include_simulation=include_simulation,
    )


@app.delete("/api/goals/{goal_id}")
async def remove_session_goal(
    goal_id: str,
    session_index: int = Query(default=0, ge=0, le=50),
    include_simulation: bool = Query(default=False),
) -> dict[str, Any]:
    delete_goal(goal_id)
    all_runs = db.get_full_runs(limit=150)
    return evaluate_session_goals(
        all_runs,
        session_index=session_index,
        include_simulation=include_simulation,
    )


@app.get("/api/settings/ai")
async def get_ai_settings() -> dict[str, Any]:
    return public_ai_settings()


@app.post("/api/settings/ai")
async def update_ai_settings(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    return save_ai_settings(payload)


@app.post("/api/simulate/start")
async def start_simulation(
    duration: float = Query(default=14.0, ge=0.0, le=60.0),
    instant: bool = Query(default=False),
) -> dict[str, Any]:
    if instant or duration <= 0.0:
        await simulator.run_instant()
        return {
            "status": "completed",
            "latest_report_id": engine.latest_report_id,
        }
    await simulator.start(duration_sec=duration)
    return {"status": "started", "duration_sec": duration}


@app.post("/api/simulate/stop")
async def stop_simulation() -> dict[str, Any]:
    await simulator.stop()
    return {"status": "stopped"}


@app.websocket("/ws/live")
async def ws_live(websocket: WebSocket) -> None:
    await hub.connect(websocket)
    try:
        snap = engine.get_snapshot().to_dict()
        snap["simulator_running"] = simulator.is_running
        await websocket.send_text(json.dumps({"type": "live", "data": snap}, ensure_ascii=False))
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        hub.disconnect(websocket)
    except Exception:
        hub.disconnect(websocket)


def run_server() -> None:
    import uvicorn

    uvicorn.run(
        "backend.main:app",
        host=APP_HOST,
        port=APP_PORT,
        reload=False,
        log_level="info",
    )


if __name__ == "__main__":
    run_server()
