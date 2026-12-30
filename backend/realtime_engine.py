"""Moteur temps réel : calcule les 4 métriques périphériques et enregistre la session pour le diagnostic."""

from __future__ import annotations

import math
import time
from collections import deque
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

from .config import (
    DRIFT_MIN_SAMPLES,
    DRIFT_SLOPE_THRESHOLD,
    DRIFT_THRESHOLD_MS,
    DRIFT_WINDOW_SIZE,
    ROLLING_UR_WINDOW,
)
from .cursor_tracker import CursorTracker
from .models import (
    CursorSample,
    KeyPressEvent,
    ParsedBeatmap,
    RealtimeSnapshot,
    RecordedHitEvent,
    RunMetadata,
)


def compute_ur(errors: list[float], clock_rate: float = 1.0) -> float:
    """Calcule l'Unstable Rate standard osu! (10 * écart-type / clock_rate)."""
    n = len(errors)
    if n < 2:
        return 0.0
    mean = sum(errors) / n
    var = sum((e - mean) ** 2 for e in errors) / n
    rate = max(0.5, clock_rate)
    return round((math.sqrt(var) * 10.0) / rate, 2)


def compute_drift(errors: list[float], is_fast: bool = False) -> tuple[bool, float, str, str]:
    """Détecte une dérive progressive vers le retard (fatigue / stamina)."""
    if len(errors) < DRIFT_MIN_SAMPLES:
        return False, 0.0, "none", "STABLE"

    window = errors[-DRIFT_WINDOW_SIZE:]
    n = len(window)
    mid = n // 2
    first_half = window[:mid]
    second_half = window[mid:]
    delta = (sum(second_half) / len(second_half)) - (sum(first_half) / len(first_half))

    # Pente par régression linéaire (ms par note)
    mean_x = (n - 1) / 2.0
    mean_y = sum(window) / n
    num = sum((i - mean_x) * (y - mean_y) for i, y in enumerate(window))
    den = sum((i - mean_x) ** 2 for i in range(n))
    slope = num / den if den > 0 else 0.0

    recent_mean = sum(second_half) / len(second_half)

    # Dérive tardive marquée (fatigue)
    if (delta >= DRIFT_THRESHOLD_MS + 2.5 and slope >= DRIFT_SLOPE_THRESHOLD) or (
        is_fast and delta >= DRIFT_THRESHOLD_MS and recent_mean >= 9.0
    ):
        return True, round(delta, 1), "alert", f"DÉRIVE TARDIVE +{delta:.0f} ms"

    if delta >= DRIFT_THRESHOLD_MS - 1.5 and slope >= DRIFT_SLOPE_THRESHOLD * 0.65 and recent_mean >= 4.0:
        return True, round(delta, 1), "watch", f"FATIGUE +{delta:.0f} ms"

    return False, round(delta, 1), "none", "STABLE"


def _normalize_state(state_obj: Any) -> tuple[int, str]:
    if isinstance(state_obj, dict):
        num = int(state_obj.get("number", state_obj.get("id", 0)) or 0)
        name = str(state_obj.get("name", "menu") or "menu")
        return num, name
    if isinstance(state_obj, str):
        low = state_obj.lower()
        mapping = {"menu": 0, "edit": 1, "play": 2, "playing": 2, "results": 7, "resultscreen": 7}
        return mapping.get(low, 0), state_obj
    return 0, "menu"


def _is_play_state(num: int, name: str) -> bool:
    return num == 2 or name.lower() in ("play", "playing")


def _is_results_state(num: int, name: str) -> bool:
    return num == 7 or name.lower() in ("resultscreen", "results", "ranking")


class RealtimeEngine:
    """Consomme les flux tosu v2 + precise et pilote le coaching temps réel et l'enregistrement de run."""

    def __init__(
        self,
        on_run_completed: Optional[Callable[[dict[str, Any]], Awaitable[None]]] = None,
    ) -> None:
        self.on_run_completed = on_run_completed
        self.cursor_tracker = CursorTracker()

        self.tosu_connected: bool = False
        self.mode: str = "live"  # "live" | "simulation"
        self.game_state_number: int = 0
        self.game_state_name: str = "menu"
        self.is_paused: bool = False
        self.game_focused: bool = True
        self.res_width: int = 1920
        self.res_height: int = 1080
        self.res_fullscreen: bool = False
        self.res_fullscreen_w: int = 0
        self.res_fullscreen_h: int = 0
        self.mouse_raw_input: bool = False
        self.mouse_sensitivity: float = 1.0
        self.tablet_driver_enabled: bool = False

        # Beatmap active
        self.current_checksum: str = ""
        self.parsed_beatmap: Optional[ParsedBeatmap] = None
        self.meta: RunMetadata = RunMetadata()
        self.hit_windows: dict[str, float] = {
            "great": 35.0,
            "ok": 80.0,
            "meh": 125.0,
            "miss": 400.0,
        }

        # État de la run en cours
        self.live_time_ms: float = 0.0
        self._last_live_time_ms: float = 0.0
        self._was_playing: bool = False
        self._run_active: bool = False
        self._run_finalized: bool = False
        self.latest_report_id: Optional[int] = None

        # Télémétrie enregistrée pendant la run
        self.hit_errors: list[float] = []
        self.recorded_hits: list[RecordedHitEvent] = []
        self.key_events: list[KeyPressEvent] = []
        self.cursor_samples: list[CursorSample] = []

        # Suivi précis des deltas
        self._prev_hits: dict[str, int] = {
            "300": 0,
            "100": 0,
            "50": 0,
            "0": 0,
            "sliderBreaks": 0,
            "largeTickHits": 0,
            "sliderEndHits": 0,
        }
        self._prev_key_state: dict[str, bool] = {"k1": False, "k2": False, "m1": False, "m2": False}
        self._prev_key_count: dict[str, int] = {"k1": 0, "k2": 0, "m1": 0, "m2": 0}
        self._run_key_counts: dict[str, int] = {"k1": 0, "k2": 0, "m1": 0, "m2": 0}
        self._key_down_time: dict[str, Optional[float]] = {"k1": None, "k2": None, "m1": None, "m2": None}
        self._run_key_hold_times: dict[str, list[float]] = {"k1": [], "k2": [], "m1": [], "m2": []}
        self._recent_tap_times: deque[float] = deque(maxlen=12)
        self._recent_tap_wall: float = 0.0
        self._last_active_key: Optional[str] = None
        self._last_active_key_time: float = -10000.0
        self._tosu_ur: float = 0.0
        self._last_cursor_sample_wall: float = 0.0
        # Ancre horloge haute précision pour extrapoler live_time_ms entre deux trames v2 (~10 Hz -> ±2 ms)
        self._v2_clock_anchor_ms: float = 0.0
        self._v2_clock_anchor_wall: float = 0.0

    def set_parsed_beatmap(self, checksum: str, bm: ParsedBeatmap) -> None:
        self.current_checksum = checksum
        self.parsed_beatmap = bm

    def start_new_run(self, source: str = "live") -> None:
        """Réinitialise tous les buffers de télémétrie pour une nouvelle tentative."""
        self.mode = source
        self.meta.source = source
        self._run_active = True
        self._run_finalized = False
        self.hit_errors.clear()
        self.recorded_hits.clear()
        self.key_events.clear()
        self.cursor_samples.clear()
        self._recent_tap_times.clear()
        self._prev_hits = {
            "300": 0,
            "100": 0,
            "50": 0,
            "0": 0,
            "sliderBreaks": 0,
            "largeTickHits": 0,
            "sliderEndHits": 0,
        }
        self._run_key_counts = {"k1": 0, "k2": 0, "m1": 0, "m2": 0}
        self._key_down_time = {"k1": None, "k2": None, "m1": None, "m2": None}
        self._run_key_hold_times = {"k1": [], "k2": [], "m1": [], "m2": []}
        self._last_active_key = None
        self._last_active_key_time = -10000.0
        self._tosu_ur = 0.0
        self._v2_clock_anchor_ms = 0.0
        self._v2_clock_anchor_wall = 0.0
        self.cursor_tracker.reset()

    def _estimated_live_time_ms(self) -> float:
        """Extrapole le timestamp beatmap à ±2 ms entre deux trames tosu v2 (~10 Hz)."""
        if self.mode != "live" or self.is_paused or self._v2_clock_anchor_wall <= 0.0:
            return self.live_time_ms
        elapsed_ms = (time.monotonic() - self._v2_clock_anchor_wall) * 1000.0
        if elapsed_ms < 0.0:
            return self._v2_clock_anchor_ms
        clamped_ms = min(180.0, elapsed_ms)
        return self._v2_clock_anchor_ms + clamped_ms * max(0.5, self.meta.clock_rate or 1.0)

    def _record_cursor_sample_if_due(self, min_interval_s: float = 0.008) -> tuple[Optional[float], Optional[float], bool]:
        """Échantillonne le curseur jusqu'à ~125 Hz sans doublonner inutilement."""
        now_wall = time.monotonic()
        if (now_wall - self._last_cursor_sample_wall) < min_interval_s and self.cursor_samples:
            last = self.cursor_samples[-1]
            return last.x, last.y, last.valid
        self._last_cursor_sample_wall = now_wall
        cx, cy, valid = self._sample_cursor_now()
        if cx is not None and cy is not None:
            self.cursor_samples.append(
                CursorSample(time_ms=self._estimated_live_time_ms(), x=cx, y=cy, valid=valid)
            )
        return cx, cy, valid

    def _infer_judgment(self, offset_ms: float) -> str:
        abs_off = abs(offset_ms)
        if abs_off <= self.hit_windows.get("great", 35.0) + 1.5:
            return "300"
        if abs_off <= self.hit_windows.get("ok", 80.0) + 1.5:
            return "100"
        if abs_off <= self.hit_windows.get("meh", 125.0) + 1.5:
            return "50"
        return "miss"

    def _sample_cursor_now(self) -> tuple[Optional[float], Optional[float], bool]:
        return self.cursor_tracker.sample(
            res_width=self.res_width,
            res_height=self.res_height,
            game_focused=self.game_focused,
            tablet_driver_enabled=self.tablet_driver_enabled,
            is_fullscreen=self.res_fullscreen,
            fullscreen_w=self.res_fullscreen_w,
            fullscreen_h=self.res_fullscreen_h,
            raw_input=self.mouse_raw_input,
            mouse_sensitivity=self.mouse_sensitivity,
        )

    async def process_v2(self, data: dict[str, Any], source: str = "live") -> None:
        """Traite un message du WebSocket /websocket/v2."""
        if source == "live" and self.mode == "simulation":
            return

        if source == "live":
            self.tosu_connected = True

        game = data.get("game") or {}
        self.game_focused = bool(game.get("focused", True))
        self.is_paused = bool(game.get("paused", False))

        settings = data.get("settings") or {}
        res = settings.get("resolution") or {}
        if res.get("width"):
            self.res_width = int(res["width"])
        if res.get("height"):
            self.res_height = int(res["height"])
        self.res_fullscreen = bool(res.get("fullscreen", False))
        if res.get("widthFullscreen"):
            self.res_fullscreen_w = int(res["widthFullscreen"])
        if res.get("heightFullscreen"):
            self.res_fullscreen_h = int(res["heightFullscreen"])
        mouse_cfg = settings.get("mouse") or {}
        self.mouse_raw_input = bool(mouse_cfg.get("rawInput", False))
        try:
            sens = float(mouse_cfg.get("sensitivity", 1.0) or 1.0)
            if 0.1 <= sens <= 10.0:
                self.mouse_sensitivity = sens
        except (TypeError, ValueError):
            self.mouse_sensitivity = 1.0
        tablet = settings.get("tablet") or {}
        self.tablet_driver_enabled = bool(tablet.get("enabled", False))

        # Si cursor.position est fourni dans le flux (simu ou build custom tosu)
        cursor_obj = data.get("cursor")
        if isinstance(cursor_obj, dict):
            pos = cursor_obj.get("position") or cursor_obj
            if "x" in pos and "y" in pos:
                self.cursor_tracker.inject_position(float(pos["x"]), float(pos["y"]))

        state_num, state_name = _normalize_state(data.get("state"))
        self.game_state_number = state_num
        self.game_state_name = state_name
        playing_now = _is_play_state(state_num, state_name)
        results_now = _is_results_state(state_num, state_name)

        # Mise à jour métadonnées beatmap
        bm = data.get("beatmap") or {}
        bm_time = bm.get("time") or {}
        live_t = float(bm_time.get("live", self.live_time_ms) or 0.0)
        stats = bm.get("stats") or {}
        stars = stats.get("stars") or {}
        bpm_obj = stats.get("bpm") or {}
        objs = stats.get("objects") or {}
        hw = stats.get("hitWindow") or {}
        if hw:
            self.hit_windows = {
                "great": float(hw.get("great", 35.0) or 35.0),
                "ok": float(hw.get("ok", 80.0) or 80.0),
                "meh": float(hw.get("meh", 125.0) or 125.0),
                "miss": float(hw.get("miss", 400.0) or 400.0),
            }

        play = data.get("play") or {}
        mods_obj = play.get("mods") or {}
        mods_rate = float(mods_obj.get("rate", 1.0) or 1.0)
        mods_name = str(mods_obj.get("name", "") or "")
        mods_array = [
            str(m.get("acronym", ""))
            for m in (mods_obj.get("array") or [])
            if isinstance(m, dict) and m.get("acronym")
        ]

        # Détecte début de partie ou retry rapide
        play_hits = play.get("hits") or {}
        total_now = (
            int(play_hits.get("300", 0) or 0)
            + int(play_hits.get("100", 0) or 0)
            + int(play_hits.get("50", 0) or 0)
            + int(play_hits.get("0", 0) or 0)
        )
        total_prev = (
            self._prev_hits["300"]
            + self._prev_hits["100"]
            + self._prev_hits["50"]
            + self._prev_hits["0"]
        )

        if playing_now:
            restarted = (
                not self._was_playing
                or (total_now < total_prev)
                or (live_t + 1500.0 < self._last_live_time_ms and total_now <= 2)
            )
            if restarted:
                self.start_new_run(source=source)

        self.live_time_ms = live_t
        self._last_live_time_ms = live_t
        if source == "live" and playing_now and not self.is_paused:
            self._v2_clock_anchor_ms = live_t
            self._v2_clock_anchor_wall = time.monotonic()

        # Met à jour RunMetadata
        self.meta.source = source
        self.meta.client = str(data.get("client", "lazer") or "lazer")
        self.meta.beatmap_id = int(bm.get("id", 0) or 0)
        self.meta.beatmap_checksum = str(bm.get("checksum", "") or "")
        # Capture le chemin local exact du fichier audio (osu!lazer hashed store ou stable Songs)
        folders = data.get("folders") or {}
        files = data.get("files") or {}
        songs_dir = str(folders.get("songs") or "").strip()
        audio_rel = str(files.get("audio") or "").strip()
        if songs_dir and audio_rel:
            try:
                cand_audio = Path(songs_dir) / audio_rel
                if cand_audio.is_file():
                    self.meta.audio_path = str(cand_audio.resolve())
            except Exception:
                pass
        self.meta.title = str(bm.get("title", self.meta.title) or self.meta.title)
        self.meta.artist = str(bm.get("artist", "") or "")
        self.meta.version = str(bm.get("version", "") or "")
        self.meta.mapper = str(bm.get("mapper", "") or "")
        self.meta.mods = mods_name
        self.meta.mods_list = mods_array
        self.meta.clock_rate = mods_rate
        self.meta.stars = float(stars.get("total", 0.0) or 0.0)
        self.meta.stars_aim = float(stars.get("aim", 0.0) or 0.0)
        self.meta.stars_speed = float(stars.get("speed", 0.0) or 0.0)
        self.meta.stars_reading = float(stars.get("reading", 0.0) or 0.0)
        self.meta.ar = float((stats.get("ar") or {}).get("converted", 0.0) or 0.0)
        self.meta.cs = float((stats.get("cs") or {}).get("converted", 0.0) or 0.0)
        self.meta.od = float((stats.get("od") or {}).get("converted", 0.0) or 0.0)
        self.meta.bpm_common = float(bpm_obj.get("common", 0.0) or 0.0)
        self.meta.bpm_realtime = float(bpm_obj.get("realtime", 0.0) or 0.0)
        self.meta.total_sliders = int(objs.get("sliders", 0) or 0)

        if playing_now and self._run_active:
            self._ingest_play_deltas(play)
            if not self.is_paused:
                self._record_cursor_sample_if_due(min_interval_s=0.008)

            # Fallback hitErrorArray si precise n'a pas encore poussé les erreurs
            v2_errs = play.get("hitErrorArray")
            if isinstance(v2_errs, list) and len(v2_errs) > len(self.hit_errors):
                self._ingest_new_hit_errors(v2_errs)

        # Transition vers l'écran Results -> Diagnostic Post-Map automatique !
        if results_now and self._run_active and not self._run_finalized:
            self._apply_results_screen(data.get("resultsScreen") or {})
            self._run_finalized = True
            self._run_active = False
            await self._trigger_post_map_analysis()

        self._was_playing = playing_now

    def _ingest_play_deltas(self, play: dict[str, Any]) -> None:
        hits = play.get("hits") or {}
        c300 = int(hits.get("300", 0) or 0)
        c100 = int(hits.get("100", 0) or 0)
        c50 = int(hits.get("50", 0) or 0)
        cmiss = int(hits.get("0", 0) or 0)
        sb = int(hits.get("sliderBreaks", 0) or 0)
        lth = int(hits.get("largeTickHits", 0) or 0)
        seh = int(hits.get("sliderEndHits", 0) or 0)
        sth = int(hits.get("smallTickHits", 0) or 0)

        self.meta.score = int(play.get("score", 0) or 0)
        self.meta.accuracy = float(play.get("accuracy", 100.0) or 100.0)
        combo = play.get("combo") or {}
        self.meta.current_combo = int(combo.get("current", 0) or 0)
        self.meta.max_combo = int(combo.get("max", 0) or 0)
        pp = play.get("pp") or {}
        self.meta.pp_current = float(pp.get("current", 0.0) or 0.0)
        self.meta.pp_fc = float(pp.get("fc", 0.0) or 0.0)
        self.meta.failed = bool(play.get("failed", False))
        self.meta.count_300 = c300
        self.meta.count_100 = c100
        self.meta.count_50 = c50
        self.meta.count_miss = cmiss
        self.meta.slider_breaks = sb
        self.meta.slider_end_hits = seh
        self.meta.large_tick_hits = lth
        self.meta.small_tick_hits = sth
        self._tosu_ur = float(play.get("unstableRate", 0.0) or 0.0)

        # Enregistre les miss purs (qui n'apparaissent pas toujours dans hitErrors)
        now_t = self._estimated_live_time_ms()
        d_miss = max(0, cmiss - self._prev_hits["0"])
        if d_miss > 0:
            cx, cy, valid = self._sample_cursor_now()
            key = self._recent_key_if_fresh()
            for _ in range(d_miss):
                self.recorded_hits.append(
                    RecordedHitEvent(
                        seq_index=len(self.recorded_hits),
                        time_ms=now_t,
                        offset_ms=None,
                        judgment="miss",
                        key=key,
                        cursor_x=cx,
                        cursor_y=cy,
                        cursor_valid=valid,
                    )
                )

        # Enregistre les sliderbreaks explicites (lazer)
        d_sb = max(0, sb - self._prev_hits["sliderBreaks"])
        if d_sb > 0:
            cx, cy, valid = self._sample_cursor_now()
            for _ in range(d_sb):
                self.recorded_hits.append(
                    RecordedHitEvent(
                        seq_index=len(self.recorded_hits),
                        time_ms=now_t,
                        offset_ms=None,
                        judgment="sliderbreak",
                        key=self._recent_key_if_fresh(),
                        cursor_x=cx,
                        cursor_y=cy,
                        cursor_valid=valid,
                    )
                )

        # Affinage du jugement des derniers hitErrors si 100/50 incrémenté
        d_100 = max(0, c100 - self._prev_hits["100"])
        d_50 = max(0, c50 - self._prev_hits["50"])
        if d_100 > 0 or d_50 > 0:
            self._reconcile_recent_judgments(d_100, d_50)

        self._prev_hits["300"] = c300
        self._prev_hits["100"] = c100
        self._prev_hits["50"] = c50
        self._prev_hits["0"] = cmiss
        self._prev_hits["sliderBreaks"] = sb
        self._prev_hits["largeTickHits"] = lth
        self._prev_hits["sliderEndHits"] = seh

    def _reconcile_recent_judgments(self, d_100: int, d_50: int) -> None:
        """Aligne les jugements 100/50 récents sur les derniers événements hitError."""
        recent = [e for e in self.recorded_hits[-6:] if e.offset_ms is not None]
        if not recent:
            return
        recent_sorted = sorted(recent, key=lambda e: abs(e.offset_ms or 0.0), reverse=True)
        idx = 0
        for _ in range(d_50):
            if idx < len(recent_sorted):
                recent_sorted[idx].judgment = "50"
                idx += 1
        for _ in range(d_100):
            if idx < len(recent_sorted):
                if recent_sorted[idx].judgment == "300":
                    recent_sorted[idx].judgment = "100"
                idx += 1

    def _recent_key_if_fresh(self) -> Optional[str]:
        if self._last_active_key and (self._estimated_live_time_ms() - self._last_active_key_time) <= 95.0:
            return self._last_active_key
        return None

    async def process_precise(self, data: dict[str, Any], source: str = "live") -> None:
        """Traite un message haute fréquence du WebSocket /websocket/v2/precise (~100 Hz)."""
        if source == "live" and self.mode == "simulation":
            return

        if source == "live":
            self.tosu_connected = True

        # Si cursor est injecté dans precise
        cursor_obj = data.get("cursor")
        if isinstance(cursor_obj, dict):
            pos = cursor_obj.get("position") or cursor_obj
            if "x" in pos and "y" in pos:
                self.cursor_tracker.inject_position(float(pos["x"]), float(pos["y"]))

        keys = data.get("keys") or {}
        if self._run_active and not self.is_paused:
            # Capture curseur haute fréquence (~125 Hz) alignée sur l'horloge extrapolée
            self._record_cursor_sample_if_due(min_interval_s=0.008)
            now_t = self._estimated_live_time_ms()

            for kname in ("k1", "k2", "m1", "m2"):
                kobj = keys.get(kname) or {}
                pressed = bool(kobj.get("isPressed", False))
                count = int(kobj.get("count", 0) or 0)

                prev_pressed = self._prev_key_state.get(kname, False)
                prev_count = self._prev_key_count.get(kname, 0)

                delta_count = max(0, count - prev_count) if count >= prev_count else 0
                rising_edge = pressed and not prev_pressed
                falling_edge = (not pressed) and prev_pressed

                if falling_edge and self._key_down_time.get(kname) is not None:
                    hold_ms = (now_t - float(self._key_down_time[kname])) / max(0.5, self.meta.clock_rate or 1.0)
                    if 4.0 <= hold_ms <= 600.0:
                        self._run_key_hold_times[kname].append(round(hold_ms, 1))
                        # Renseigne aussi le dernier KeyPressEvent de cette touche
                        for kev in reversed(self.key_events[-6:]):
                            if kev.key == kname and kev.hold_ms is None:
                                kev.hold_ms = round(hold_ms, 1)
                                break
                    self._key_down_time[kname] = None

                presses = delta_count if delta_count > 0 else (1 if rising_edge else 0)
                if presses > 0:
                    self._run_key_counts[kname] += presses
                    self._register_key_press(kname)
                    if pressed:
                        self._key_down_time[kname] = now_t
                elif rising_edge:
                    self._key_down_time[kname] = now_t

                self._prev_key_state[kname] = pressed
                self._prev_key_count[kname] = count
        else:
            # Synchronise l'état des compteurs hors jeu
            for kname in ("k1", "k2", "m1", "m2"):
                kobj = keys.get(kname) or {}
                self._prev_key_state[kname] = bool(kobj.get("isPressed", False))
                self._prev_key_count[kname] = int(kobj.get("count", 0) or 0)

        # Traitement du tableau hitErrors (liste plate de nombres en ms)
        raw_errors = data.get("hitErrors")
        if isinstance(raw_errors, dict) and isinstance(raw_errors.get("list"), list):
            raw_errors = [
                float(item.get("offset", 0.0)) if isinstance(item, dict) else float(item)
                for item in raw_errors["list"]
            ]

        if isinstance(raw_errors, list) and self._run_active:
            if len(raw_errors) < len(self.hit_errors) and len(raw_errors) <= 2:
                # Reset interne de map
                self.hit_errors.clear()
                self.recorded_hits.clear()
            if len(raw_errors) > len(self.hit_errors):
                self._ingest_new_hit_errors(raw_errors)

    def _register_key_press(self, key: str) -> None:
        now_t = self._estimated_live_time_ms()
        interval: Optional[float] = None
        if self._recent_tap_times:
            dt = (now_t - self._recent_tap_times[-1]) / max(0.5, self.meta.clock_rate)
            if 20.0 <= dt <= 600.0:
                interval = dt
        self._recent_tap_times.append(now_t)
        self._recent_tap_wall = time.monotonic()
        self._last_active_key = key
        self._last_active_key_time = now_t
        self.key_events.append(KeyPressEvent(time_ms=now_t, key=key, interval_ms=interval))

    def _ingest_new_hit_errors(self, raw_errors: list[Any]) -> None:
        start_idx = len(self.hit_errors)
        now_t = self._estimated_live_time_ms()
        cx, cy, valid = self._sample_cursor_now()
        key = self._recent_key_if_fresh()

        for val in raw_errors[start_idx:]:
            try:
                off = float(val)
            except (TypeError, ValueError):
                continue
            self.hit_errors.append(off)
            judgment = self._infer_judgment(off)
            self.recorded_hits.append(
                RecordedHitEvent(
                    seq_index=len(self.recorded_hits),
                    time_ms=now_t,
                    offset_ms=off,
                    judgment=judgment,
                    key=key,
                    cursor_x=cx,
                    cursor_y=cy,
                    cursor_valid=valid,
                )
            )

    def _apply_results_screen(self, res: dict[str, Any]) -> None:
        if not res:
            return
        hits = res.get("hits") or {}
        if res.get("score"):
            self.meta.score = int(res["score"])
        if res.get("accuracy") is not None and float(res.get("accuracy") or 0) > 0:
            self.meta.accuracy = float(res["accuracy"])
        if res.get("maxCombo"):
            self.meta.max_combo = int(res["maxCombo"])
        if res.get("rank"):
            self.meta.rank = str(res["rank"])
        if hits:
            total = sum(int(hits.get(k, 0) or 0) for k in ("300", "100", "50", "0"))
            if total > 0:
                self.meta.count_300 = int(hits.get("300", 0) or 0)
                self.meta.count_100 = int(hits.get("100", 0) or 0)
                self.meta.count_50 = int(hits.get("50", 0) or 0)
                self.meta.count_miss = int(hits.get("0", 0) or 0)
                self.meta.slider_end_hits = int(hits.get("sliderEndHits", self.meta.slider_end_hits) or 0)
                self.meta.large_tick_hits = int(hits.get("largeTickHits", self.meta.large_tick_hits) or 0)
                self.meta.small_tick_hits = int(hits.get("smallTickHits", self.meta.small_tick_hits) or 0)
        pp = res.get("pp") or {}
        if pp.get("current"):
            self.meta.pp_current = float(pp["current"])
        if pp.get("fc"):
            self.meta.pp_fc = float(pp["fc"])

    def build_session_payload(self) -> dict[str, Any]:
        """Empaquette toutes les données brutes de la run pour l'analyseur post-map."""
        return {
            "metadata": self.meta,
            "beatmap": self.parsed_beatmap,
            "hit_errors": list(self.hit_errors),
            "recorded_hits": list(self.recorded_hits),
            "key_events": list(self.key_events),
            "cursor_samples": list(self.cursor_samples),
            "key_counts": dict(self._run_key_counts),
            "key_hold_times": {k: list(v) for k, v in self._run_key_hold_times.items()},
            "cursor_reliable": self.cursor_tracker.has_reliable_movement,
            "hit_windows": dict(self.hit_windows),
        }

    async def _trigger_post_map_analysis(self) -> None:
        if self.on_run_completed is not None and (
            len(self.hit_errors) >= 3 or (self.meta.count_300 + self.meta.count_100 + self.meta.count_50 + self.meta.count_miss) >= 3
        ):
            await self.on_run_completed(self.build_session_payload())

    def _compute_instant_bpm(self) -> tuple[float, bool]:
        """Calcule le BPM instantané réel sur les enchaînements rapides (1/4 stream)."""
        if len(self._recent_tap_times) < 3:
            return 0.0, False
        if (time.monotonic() - self._recent_tap_wall) > 0.55 and self.mode == "live":
            return 0.0, False

        times = list(self._recent_tap_times)[-8:]
        rate = max(0.5, self.meta.clock_rate)
        intervals = [
            (times[i] - times[i - 1]) / rate
            for i in range(1, len(times))
            if 28.0 <= (times[i] - times[i - 1]) / rate <= 210.0
        ]
        if len(intervals) < 2:
            return 0.0, False

        intervals.sort()
        median_dt = intervals[len(intervals) // 2]
        bpm = round(60000.0 / (4.0 * median_dt), 1)
        is_streaming = len(intervals) >= 3 and median_dt <= 135.0
        return bpm, is_streaming

    def get_snapshot(self) -> RealtimeSnapshot:
        """Retourne l'état instantané pour l'overlay 4 métriques et le dashboard."""
        rate = max(0.5, self.meta.clock_rate)
        recent = self.hit_errors[-ROLLING_UR_WINDOW:]
        rolling_ur = compute_ur(recent, clock_rate=rate)
        global_ur = compute_ur(self.hit_errors, clock_rate=rate)
        if global_ur <= 0.0 and self._tosu_ur > 0.0:
            global_ur = round(self._tosu_ur, 2)

        if recent:
            mean_off = round(sum(recent) / len(recent), 1)
        else:
            mean_off = 0.0

        if mean_off <= -3.5:
            off_dir = "early"
            off_label = f"{mean_off:.0f} ms TÔT"
        elif mean_off >= 3.5:
            off_dir = "late"
            off_label = f"+{mean_off:.0f} ms TARD"
        else:
            off_dir = "sync"
            off_label = f"{mean_off:+.1f} ms SYNC"

        # Équilibre K1 / K2 (fallback M1/M2 si le joueur clique à la souris)
        k1 = self._run_key_counts["k1"]
        k2 = self._run_key_counts["k2"]
        if (k1 + k2) == 0 and (self._run_key_counts["m1"] + self._run_key_counts["m2"]) > 0:
            k1 = self._run_key_counts["m1"]
            k2 = self._run_key_counts["m2"]
        total_k = k1 + k2
        if total_k > 0:
            k1_pct = round((k1 / total_k) * 100.0, 1)
            k2_pct = round(100.0 - k1_pct, 1)
        else:
            k1_pct = 50.0
            k2_pct = 50.0

        instant_bpm, is_streaming = self._compute_instant_bpm()
        drift_active, drift_ms, drift_severity, drift_label = compute_drift(
            self.hit_errors, is_fast=is_streaming
        )

        return RealtimeSnapshot(
            tosu_connected=self.tosu_connected,
            mode=self.mode,
            game_state=self.game_state_name,
            game_state_number=self.game_state_number,
            is_playing=_is_play_state(self.game_state_number, self.game_state_name),
            is_paused=self.is_paused,
            live_time_ms=round(self.live_time_ms, 1),
            rolling_ur=rolling_ur,
            global_ur=global_ur,
            mean_offset_ms=mean_off,
            offset_direction=off_dir,
            offset_label=off_label,
            k1_pct=k1_pct,
            k2_pct=k2_pct,
            k1_count=k1,
            k2_count=k2,
            k1_pressed=self._prev_key_state["k1"] or self._prev_key_state["m1"],
            k2_pressed=self._prev_key_state["k2"] or self._prev_key_state["m2"],
            instant_bpm=instant_bpm,
            is_streaming=is_streaming,
            drift_active=drift_active,
            drift_ms=drift_ms,
            drift_severity=drift_severity,
            drift_label=drift_label,
            beatmap={
                "title": self.meta.title,
                "artist": self.meta.artist,
                "version": self.meta.version,
                "stars": round(self.meta.stars, 2),
                "ar": round(self.meta.ar, 2),
                "cs": round(self.meta.cs, 2),
                "od": round(self.meta.od, 2),
                "bpm": round(self.meta.bpm_common, 1),
                "mods": self.meta.mods,
                "clock_rate": self.meta.clock_rate,
                "parsed_objects": len(self.parsed_beatmap.hit_objects) if self.parsed_beatmap else 0,
            },
            hits={
                "300": self.meta.count_300,
                "100": self.meta.count_100,
                "50": self.meta.count_50,
                "miss": self.meta.count_miss,
                "sliderBreaks": self.meta.slider_breaks,
            },
            accuracy=round(self.meta.accuracy, 2),
            combo=self.meta.current_combo,
            recent_errors=self.hit_errors[-40:],
            cursor_tracking=self.cursor_tracker.has_reliable_movement,
            latest_report_id=self.latest_report_id,
        )
