"""Modèles de données pour la télémétrie, le parseur .osu et le rapport post-map."""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Optional


@dataclass
class TimingPoint:
    time: float
    beat_length: float
    meter: int = 4
    uninherited: bool = True

    @property
    def bpm(self) -> float:
        if self.beat_length > 0:
            return 60000.0 / self.beat_length
        return 120.0


@dataclass
class HitObject:
    index: int
    x: float
    y: float
    time: float
    obj_type: str  # "circle" | "slider" | "spinner"
    end_time: float
    slides: int = 1
    pixel_length: float = 0.0
    slider_ticks: int = 0
    bpm: float = 120.0
    # Géométrie replay (courbe slider échantillonnée + numérotation combo)
    curve_points: list[list[float]] = field(default_factory=list)
    combo_index: int = 0
    combo_number: int = 1
    # Caractéristiques calculées après parsing
    dist_from_prev: float = 0.0
    dt_from_prev: float = 0.0
    angle_deg: Optional[float] = None
    spacing_ratio: float = 0.0
    pattern_type: str = "normal"  # "jump" | "burst" | "stream" | "slider" | "reading" | "normal"
    stream_segment: Optional[str] = None  # "entry" | "middle" | "exit" | None
    stream_group_id: Optional[int] = None
    stream_length: int = 0
    stream_bpm: float = 0.0
    is_slider: bool = False


@dataclass
class ParsedBeatmap:
    title: str = "Unknown"
    artist: str = "Unknown"
    version: str = "Normal"
    creator: str = ""
    cs: float = 4.0
    ar: float = 9.0
    od: float = 8.0
    hp: float = 5.0
    slider_multiplier: float = 1.4
    slider_tick_rate: float = 1.0
    timing_points: list[TimingPoint] = field(default_factory=list)
    hit_objects: list[HitObject] = field(default_factory=list)
    common_bpm: float = 120.0
    min_bpm: float = 120.0
    max_bpm: float = 120.0
    # Paramètres effectifs (après mods / clock rate)
    effective_cs: float = 4.0
    effective_ar: float = 9.0
    effective_od: float = 8.0
    circle_radius: float = 36.48
    preempt_ms: float = 600.0
    hit_window_300: float = 31.5
    hit_window_100: float = 75.5
    hit_window_50: float = 119.5
    clock_rate: float = 1.0
    hard_rock: bool = False
    strain_curve: list[list[float]] = field(default_factory=list)


@dataclass
class CursorSample:
    time_ms: float
    x: float
    y: float
    valid: bool = True


@dataclass
class KeyPressEvent:
    time_ms: float
    key: str  # "k1" | "k2" | "m1" | "m2"
    interval_ms: Optional[float] = None
    hold_ms: Optional[float] = None


@dataclass
class RecordedHitEvent:
    seq_index: int
    time_ms: float
    offset_ms: Optional[float]  # None pour un miss pur sans hitError
    judgment: str  # "300" | "100" | "50" | "miss" | "sliderbreak" | "tick_miss"
    key: Optional[str] = None
    cursor_x: Optional[float] = None
    cursor_y: Optional[float] = None
    cursor_valid: bool = False
    matched_obj_idx: Optional[int] = None


@dataclass
class RunMetadata:
    source: str = "live"  # "live" | "simulation"
    client: str = "lazer"
    beatmap_id: int = 0
    beatmap_checksum: str = ""
    audio_path: str = ""
    title: str = "En attente de map..."
    artist: str = ""
    version: str = ""
    mapper: str = ""
    mods: str = ""
    mods_list: list[str] = field(default_factory=list)
    clock_rate: float = 1.0
    stars: float = 0.0
    stars_aim: float = 0.0
    stars_speed: float = 0.0
    stars_reading: float = 0.0
    ar: float = 0.0
    cs: float = 0.0
    od: float = 0.0
    bpm_common: float = 0.0
    bpm_realtime: float = 0.0
    score: int = 0
    accuracy: float = 100.0
    max_combo: int = 0
    current_combo: int = 0
    rank: str = ""
    pp_current: float = 0.0
    pp_fc: float = 0.0
    failed: bool = False
    count_300: int = 0
    count_100: int = 0
    count_50: int = 0
    count_miss: int = 0
    slider_breaks: int = 0
    slider_end_hits: int = 0
    large_tick_hits: int = 0
    small_tick_hits: int = 0
    total_sliders: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RealtimeSnapshot:
    tosu_connected: bool = False
    mode: str = "live"  # "live" | "simulation"
    game_state: str = "menu"
    game_state_number: int = 0
    is_playing: bool = False
    is_paused: bool = False
    live_time_ms: float = 0.0
    # 4 métriques périphériques essentielles
    rolling_ur: float = 0.0
    global_ur: float = 0.0
    mean_offset_ms: float = 0.0
    offset_direction: str = "sync"  # "early" | "late" | "sync"
    offset_label: str = "0 ms SYNC"
    k1_pct: float = 50.0
    k2_pct: float = 50.0
    k1_count: int = 0
    k2_count: int = 0
    k1_pressed: bool = False
    k2_pressed: bool = False
    instant_bpm: float = 0.0
    is_streaming: bool = False
    drift_active: bool = False
    drift_ms: float = 0.0
    drift_severity: str = "none"  # "none" | "watch" | "alert"
    drift_label: str = "STABLE"
    # Infos contextuelles légères (pour le dashboard)
    beatmap: dict[str, Any] = field(default_factory=dict)
    hits: dict[str, int] = field(default_factory=dict)
    accuracy: float = 100.0
    combo: int = 0
    recent_errors: list[float] = field(default_factory=list)
    cursor_tracking: bool = False
    latest_report_id: Optional[int] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
