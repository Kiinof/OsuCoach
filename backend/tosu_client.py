"""Client WebSocket asynchrone vers tosu (/websocket/v2 et /websocket/v2/precise) avec reconnexion auto."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any, Optional

import httpx
import websockets

from .config import TOSU_HTTP_BASE, TOSU_WS_PRECISE, TOSU_WS_V2
from .osu_parser import parse_osu_file
from .realtime_engine import RealtimeEngine

logger = logging.getLogger("osucoach.tosu")


class TosuClient:
    """Consomme les deux flux WebSocket de tosu et récupère les fichiers .osu de la map active."""

    def __init__(self, engine: RealtimeEngine) -> None:
        self.engine = engine
        self._stop_event = asyncio.Event()
        self._tasks: list[asyncio.Task[Any]] = []
        self._osu_cache: dict[str, str] = {}
        self._last_loaded_key: str = ""
        self._fetch_lock = asyncio.Lock()

    async def start(self) -> None:
        self._stop_event.clear()
        self._tasks = [
            asyncio.create_task(self._listen_v2(), name="tosu-ws-v2"),
            asyncio.create_task(self._listen_precise(), name="tosu-ws-precise"),
        ]

    async def stop(self) -> None:
        self._stop_event.set()
        for t in self._tasks:
            t.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

    async def check_health(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=1.5) as client:
                resp = await client.get(f"{TOSU_HTTP_BASE}/json/v2")
                return resp.status_code == 200
        except Exception:
            return False

    async def _listen_v2(self) -> None:
        backoff = 1.0
        while not self._stop_event.is_set():
            try:
                async with websockets.connect(
                    TOSU_WS_V2,
                    ping_interval=15,
                    ping_timeout=10,
                    max_size=16 * 1024 * 1024,
                ) as ws:
                    logger.info("Connecté à tosu (%s)", TOSU_WS_V2)
                    self.engine.tosu_connected = True
                    backoff = 1.0
                    async for raw in ws:
                        if self._stop_event.is_set():
                            break
                        try:
                            payload = json.loads(raw)
                        except json.JSONDecodeError:
                            continue
                        await self._maybe_load_beatmap(payload)
                        await self.engine.process_v2(payload, source="live")
            except asyncio.CancelledError:
                break
            except Exception as exc:
                self.engine.tosu_connected = False
                logger.debug("Reconnexion tosu v2 dans %.1fs (%s)", backoff, exc)
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
                except asyncio.TimeoutError:
                    pass
                backoff = min(5.0, backoff * 1.5)

    async def _listen_precise(self) -> None:
        backoff = 1.0
        while not self._stop_event.is_set():
            try:
                async with websockets.connect(
                    TOSU_WS_PRECISE,
                    ping_interval=15,
                    ping_timeout=10,
                    max_size=8 * 1024 * 1024,
                ) as ws:
                    logger.info("Connecté à tosu precise (%s)", TOSU_WS_PRECISE)
                    backoff = 1.0
                    async for raw in ws:
                        if self._stop_event.is_set():
                            break
                        try:
                            payload = json.loads(raw)
                        except json.JSONDecodeError:
                            continue
                        await self.engine.process_precise(payload, source="live")
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.debug("Reconnexion tosu precise dans %.1fs (%s)", backoff, exc)
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
                except asyncio.TimeoutError:
                    pass
                backoff = min(5.0, backoff * 1.5)

    async def _maybe_load_beatmap(self, payload: dict[str, Any]) -> None:
        bm = payload.get("beatmap") or {}
        checksum = str(bm.get("checksum", "") or "")
        if not checksum:
            return

        play = payload.get("play") or {}
        mods_obj = play.get("mods") or {}
        clock_rate = float(mods_obj.get("rate", 1.0) or 1.0)
        mods_list = [
            str(m.get("acronym", ""))
            for m in (mods_obj.get("array") or [])
            if isinstance(m, dict) and m.get("acronym")
        ]
        cache_key = f"{checksum}:{clock_rate:.3f}:{','.join(sorted(mods_list))}"
        if cache_key == self._last_loaded_key:
            return

        async with self._fetch_lock:
            if cache_key == self._last_loaded_key:
                return
            osu_text = self._osu_cache.get(checksum)
            if osu_text is None:
                osu_text = await self._fetch_osu_content(payload)
                if osu_text:
                    # Limite le cache RAM à 15 maps
                    if len(self._osu_cache) > 15:
                        self._osu_cache.pop(next(iter(self._osu_cache)))
                    self._osu_cache[checksum] = osu_text

            if osu_text:
                try:
                    parsed = parse_osu_file(osu_text, clock_rate=clock_rate, mods_list=mods_list)
                    self.engine.set_parsed_beatmap(checksum, parsed)
                    self._last_loaded_key = cache_key
                    logger.info(
                        "Beatmap parsée : %s [%s] (%d objets)",
                        parsed.title,
                        parsed.version,
                        len(parsed.hit_objects),
                    )
                except Exception as exc:
                    logger.warning("Échec parsing .osu : %s", exc)

    async def _fetch_osu_content(self, payload: dict[str, Any]) -> Optional[str]:
        # 1) Endpoint officiel tosu (fonctionne directement avec osu!lazer et stable)
        try:
            async with httpx.AsyncClient(timeout=2.5) as client:
                resp = await client.get(f"{TOSU_HTTP_BASE}/files/beatmap/file")
                if resp.status_code == 200 and "[HitObjects]" in resp.text:
                    return resp.text
        except Exception as exc:
            logger.debug("Fetch /files/beatmap/file échoué : %s", exc)

        # 2) Fallback lecture directe sur disque (osu!lazer hashed storage ou stable Songs)
        folders = payload.get("folders") or {}
        files = payload.get("files") or {}
        songs_dir = folders.get("songs")
        bm_rel = files.get("beatmap")
        if songs_dir and bm_rel:
            candidate = Path(songs_dir) / bm_rel
            if candidate.is_file():
                try:
                    return candidate.read_text(encoding="utf-8", errors="ignore")
                except Exception:
                    pass
        return None
