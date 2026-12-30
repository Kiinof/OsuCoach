"""Mode simulation réaliste : génère un fichier .osu et rejoue une run osu!lazer complète sans tosu."""

from __future__ import annotations

import asyncio
import math
import random
from typing import Any, Optional

from .models import CursorSample
from .osu_parser import parse_osu_file
from .realtime_engine import RealtimeEngine


def generate_demo_osu(bpm: float = 195.0) -> str:
    """Génère un fichier .osu valide contenant jumps, bursts, streams 195 BPM, sliders et reading."""
    beat_ms = 60000.0 / bpm
    quarter = beat_ms / 4.0
    half = beat_ms / 2.0

    lines = [
        "osu file format v14",
        "",
        "[General]",
        "AudioFilename: demo.mp3",
        "Mode: 0",
        "",
        "[Metadata]",
        "Title:Crimson Horizon (Simulation)",
        "Artist:OsuCoach Lab",
        "Creator:CoachSim",
        "Version:Extra 195BPM",
        "",
        "[Difficulty]",
        "HPDrainRate:6",
        "CircleSize:4.2",
        "OverallDifficulty:8.5",
        "ApproachRate:9.5",
        "SliderMultiplier:1.8",
        "SliderTickRate:1",
        "",
        "[TimingPoints]",
        f"1000,{beat_ms:.4f},4,1,0,100,1,0",
        "",
        "[HitObjects]",
    ]

    t = 1500.0

    # 1) Intro Reading / notes denses (16 notes)
    x, y = 180.0, 190.0
    for i in range(16):
        dx = 34.0 * math.cos(i * 0.55)
        dy = 26.0 * math.sin(i * 0.7)
        x = max(70.0, min(440.0, x + dx))
        y = max(70.0, min(315.0, y + dy))
        lines.append(f"{int(x)},{int(y)},{int(t)},1,0,0:0:0:0:")
        t += half if i % 4 != 3 else beat_ms

    # 2) Section Sliders variés (droits, courbes P et Bézier B + aller-retour)
    for i in range(10):
        sx = 115 + (i % 4) * 85
        sy = 105 + (i % 3) * 80
        ex = min(455, sx + 98)
        ey = max(70, min(320, sy + (48 if i % 2 == 0 else -48)))
        mx = int((sx + ex) / 2)
        my = max(60, min(330, int((sy + ey) / 2 + (36 if i % 2 == 0 else -36))))
        tbits = 6 if i % 4 == 0 else 2
        if i % 3 == 0:
            lines.append(f"{sx},{sy},{int(t)},{tbits},0,P|{mx}:{my}|{ex}:{ey},1,120")
        elif i % 3 == 1:
            lines.append(f"{sx},{sy},{int(t)},{tbits},0,B|{mx}:{my}|{ex}:{ey},2,110")
        else:
            lines.append(f"{sx},{sy},{int(t)},{tbits},0,L|{ex}:{ey},1,115")
        t += beat_ms * 1.45

    # 3) Section Jumps espacés (24 notes en grands angles)
    jump_coords = [
        (110, 95), (395, 290), (140, 305), (410, 90),
        (256, 280), (95, 115), (425, 260), (165, 85),
    ]
    for i in range(24):
        jx, jy = jump_coords[i % len(jump_coords)]
        jx = max(65, min(445, jx + ((i * 13) % 25) - 12))
        jy = max(65, min(320, jy + ((i * 17) % 25) - 12))
        tbits = 5 if i % 6 == 0 else 1
        lines.append(f"{jx},{jy},{int(t)},{tbits},0,0:0:0:0:")
        t += half

    # 4) 4 Bursts rapides de 5 notes (195 BPM en 1/4)
    for b in range(4):
        bx = 140.0 + b * 65.0
        by = 140.0 + (b % 2) * 90.0
        for k in range(5):
            px = max(70.0, min(440.0, bx + k * 28.0))
            py = max(70.0, min(315.0, by + math.sin(k * 0.9) * 24.0))
            lines.append(f"{int(px)},{int(py)},{int(t)},{5 if k == 0 else 1},0,0:0:0:0:")
            t += quarter
        t += beat_ms * 1.25

    # 5) Grand Stream de 20 notes (195 BPM en 1/4 — test de stamina / dérive)
    sx, sy = 110.0, 200.0
    for k in range(20):
        angle = k * 0.34
        sx = max(65.0, min(445.0, sx + 22.0 * math.cos(angle)))
        sy = max(65.0, min(320.0, sy + 24.0 * math.sin(angle)))
        lines.append(f"{int(sx)},{int(sy)},{int(t)},{5 if k == 0 else 1},0,0:0:0:0:")
        t += quarter
    t += beat_ms * 1.5

    # 6) Outro mixte Jumps + Burst final (16 notes)
    for i in range(10):
        jx, jy = jump_coords[(i + 3) % len(jump_coords)]
        lines.append(f"{jx},{jy},{int(t)},1,0,0:0:0:0:")
        t += half
    for k in range(6):
        px = 180 + k * 30
        py = 190 + int(math.sin(k) * 28)
        lines.append(f"{px},{py},{int(t)},1,0,0:0:0:0:")
        t += quarter

    return "\n".join(lines) + "\n"


class RunSimulator:
    """Pilote une simulation réaliste de partie osu!lazer dans le RealtimeEngine."""

    def __init__(self, engine: RealtimeEngine) -> None:
        self.engine = engine
        self._task: Optional[asyncio.Task[Any]] = None
        self.is_running: bool = False

    async def start(self, duration_sec: float = 14.0, seed: Optional[int] = None) -> None:
        await self.stop()
        self._task = asyncio.create_task(self._run_loop(duration_sec=duration_sec, seed=seed))

    async def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None
        self.is_running = False
        if self.engine.mode == "simulation":
            self.engine.mode = "live"

    async def run_instant(self, seed: Optional[int] = None) -> None:
        """Exécute une simulation complète instantanément (utile pour les tests ou démo rapide)."""
        await self._run_loop(duration_sec=0.0, seed=seed)

    async def _run_loop(self, duration_sec: float = 14.0, seed: Optional[int] = None) -> None:
        rng = random.Random(seed)
        self.is_running = True
        prev_mode = self.engine.mode
        self.engine.mode = "simulation"

        try:
            bpm = rng.choice([188.0, 195.0, 204.0])
            osu_text = generate_demo_osu(bpm=bpm)
            checksum = f"sim-{int(bpm)}-{rng.randint(1000, 9999)}"
            parsed = parse_osu_file(osu_text, clock_rate=1.0, mods_list=[])
            self.engine.set_parsed_beatmap(checksum, parsed)

            objs = parsed.hit_objects
            step_delay = (duration_sec / max(1, len(objs))) if duration_sec > 0 else 0.0

            c300 = c100 = c50 = cmiss = sb = 0
            combo = max_combo = 0
            score = 0
            k1_cnt = k2_cnt = 0
            hit_errors: list[float] = []
            slider_ends_hit = 0
            total_sliders = sum(1 for o in objs if o.is_slider)

            # Frame initiale en play
            await self.engine.process_v2(
                self._make_v2_payload(
                    state_num=2,
                    state_name="play",
                    live_ms=500.0,
                    checksum=checksum,
                    parsed=parsed,
                    bpm=bpm,
                    hits=(0, 0, 0, 0, 0, 0),
                    combo=0,
                    max_combo=0,
                    score=0,
                    acc=100.0,
                    cursor=(256.0, 192.0),
                ),
                source="simulation",
            )

            for i, obj in enumerate(objs):
                prev_obj = objs[i - 1] if i > 0 else None
                # Alternance K1/K2 (légèrement plus K1 sur les singles, alterné sur streams)
                if obj.pattern_type in ("burst", "stream"):
                    use_k2 = (i % 2 == 1)
                else:
                    use_k2 = rng.random() < 0.44

                if use_k2:
                    k2_cnt += 1
                else:
                    k1_cnt += 1

                # Modèle réaliste d'erreurs cohérent pour générer un diagnostic riche
                is_miss = False
                is_sb = False
                offset = rng.gauss(-1.5, 9.5)
                cx, cy = obj.x + rng.gauss(0, 6.0), obj.y + rng.gauss(0, 6.0)

                if obj.pattern_type == "jump":
                    # Quelques under-aim réalistes sur les grands jumps
                    if rng.random() < 0.13 and prev_obj is not None:
                        is_miss = True
                        # Arrête le curseur à ~72% du trajet (under-aim hors du rayon)
                        vx, vy = obj.x - prev_obj.x, obj.y - prev_obj.y
                        cx = prev_obj.x + vx * 0.72 + rng.gauss(0, 4.0)
                        cy = prev_obj.y + vy * 0.72 + rng.gauss(0, 4.0)
                    else:
                        offset = rng.gauss(2.0, 11.5)

                elif obj.pattern_type in ("burst", "stream"):
                    # Fatigue progressive et décrochage de K2 en sortie de burst/stream
                    if obj.stream_segment == "entry":
                        offset = rng.gauss(2.0, 10.0)
                    elif obj.stream_segment == "middle":
                        progress = min(1.0, (i % 20) / 14.0)
                        k2_bias = 11.0 if use_k2 else 4.0
                        offset = rng.gauss(6.0 + progress * 14.0 + k2_bias * 0.4, 11.0)
                    elif obj.stream_segment == "exit":
                        k2_bias = 16.0 if use_k2 else 6.0
                        offset = rng.gauss(16.0 + k2_bias, 12.0)

                elif obj.is_slider:
                    if rng.random() < 0.12:
                        is_sb = True
                    else:
                        slider_ends_hit += 1
                    offset = rng.gauss(1.0, 10.0)

                elif obj.pattern_type == "reading":
                    offset = rng.gauss(8.0, 11.0)

                # Met à jour compteurs selon fenêtres OD 8.5 (300: ~29ms, 100: ~72ms, 50: ~115ms)
                if is_miss:
                    cmiss += 1
                    combo = 0
                else:
                    hit_errors.append(round(offset, 1))
                    if abs(offset) <= parsed.hit_window_300:
                        c300 += 1
                    elif abs(offset) <= parsed.hit_window_100:
                        c100 += 1
                    elif abs(offset) <= parsed.hit_window_50:
                        c50 += 1
                    else:
                        cmiss += 1
                        combo = 0

                    if is_sb:
                        sb += 1
                        combo = 0
                    elif not is_miss:
                        combo += 1
                        max_combo = max(max_combo, combo)

                total_judged = max(1, c300 + c100 + c50 + cmiss)
                acc = ((300 * c300 + 100 * c100 + 50 * c50) / (300.0 * total_judged)) * 100.0
                score += 300 * max(1, combo) if not is_miss else 0
                live_t = obj.time + (offset if not is_miss else 10.0)

                # Synthétise une trajectoire curseur réaliste entre prev_obj et (cx, cy) pour le replay de miss
                if prev_obj is not None:
                    span_ms = max(40.0, min(180.0, obj.time - prev_obj.time))
                    curve_amp = rng.uniform(-14.0, 14.0)
                    vx_p, vy_p = cx - prev_obj.x, cy - prev_obj.y
                    vlen = max(1.0, math.hypot(vx_p, vy_p))
                    nx_p, ny_p = -vy_p / vlen, vx_p / vlen
                    for step_k in range(1, 7):
                        u = step_k / 6.0
                        ease = u * u * (3.0 - 2.0 * u)
                        arch = math.sin(u * math.pi) * curve_amp
                        sx_c = max(0.0, min(512.0, prev_obj.x + vx_p * ease + nx_p * arch))
                        sy_c = max(0.0, min(384.0, prev_obj.y + vy_p * ease + ny_p * arch))
                        st_c = obj.time - span_ms * (1.0 - u)
                        self.engine.cursor_samples.append(
                            CursorSample(time_ms=st_c, x=sx_c, y=sy_c, valid=True)
                        )
                    if is_miss:
                        # Petit prolongement post-clic vers la note ratée (+35ms / +75ms)
                        for post_k, post_dt in enumerate((35.0, 75.0), start=1):
                            pu = post_k * 0.35
                            self.engine.cursor_samples.append(
                                CursorSample(
                                    time_ms=obj.time + post_dt,
                                    x=max(0.0, min(512.0, cx + (obj.x - cx) * pu)),
                                    y=max(0.0, min(384.0, cy + (obj.y - cy) * pu)),
                                    valid=True,
                                )
                            )
                    elif obj.is_slider and obj.curve_points and len(obj.curve_points) >= 2 and obj.end_time > obj.time + 30.0:
                        # Fait suivre la courbe du slider au curseur pour un replay fluide
                        sl_dur = obj.end_time - obj.time
                        pts = obj.curve_points
                        n_steps = min(14, max(4, int(sl_dur / 35.0)))
                        for sk in range(1, n_steps + 1):
                            frac = sk / float(n_steps)
                            slide_pos = frac * obj.slides
                            slide_i = int(slide_pos)
                            local_u = slide_pos - slide_i
                            if slide_i >= obj.slides:
                                local_u = 1.0
                                slide_i = obj.slides - 1
                            if slide_i % 2 == 1:
                                local_u = 1.0 - local_u
                            pidx = min(len(pts) - 1, max(0, int(round(local_u * (len(pts) - 1)))))
                            self.engine.cursor_samples.append(
                                CursorSample(
                                    time_ms=obj.time + sl_dur * frac,
                                    x=pts[pidx][0] + rng.gauss(0, 3.0),
                                    y=pts[pidx][1] + rng.gauss(0, 3.0),
                                    valid=True,
                                )
                            )

                # Envoie précise (touche + hitErrors + cursor) puis v2
                await self.engine.process_precise(
                    {
                        "keys": {
                            "k1": {"isPressed": not use_k2, "count": k1_cnt},
                            "k2": {"isPressed": use_k2, "count": k2_cnt},
                            "m1": {"isPressed": False, "count": 0},
                            "m2": {"isPressed": False, "count": 0},
                        },
                        "hitErrors": list(hit_errors),
                        "cursor": {"position": {"x": cx, "y": cy}},
                    },
                    source="simulation",
                )

                await self.engine.process_v2(
                    self._make_v2_payload(
                        state_num=2,
                        state_name="play",
                        live_ms=live_t,
                        checksum=checksum,
                        parsed=parsed,
                        bpm=bpm,
                        hits=(c300, c100, c50, cmiss, sb, slider_ends_hit),
                        combo=combo,
                        max_combo=max_combo,
                        score=score,
                        acc=acc,
                        cursor=(cx, cy),
                    ),
                    source="simulation",
                )

                if step_delay > 0:
                    await asyncio.sleep(step_delay)

            # Transition automatique vers Results (state=7) -> déclenche l'analyse post-map !
            total_judged = max(1, c300 + c100 + c50 + cmiss)
            final_acc = round(((300 * c300 + 100 * c100 + 50 * c50) / (300.0 * total_judged)) * 100.0, 2)
            rank = "S" if cmiss == 0 and final_acc >= 95.0 else ("A" if final_acc >= 90.0 else "B")
            results_payload = self._make_v2_payload(
                state_num=7,
                state_name="resultScreen",
                live_ms=objs[-1].end_time + 1000.0,
                checksum=checksum,
                parsed=parsed,
                bpm=bpm,
                hits=(c300, c100, c50, cmiss, sb, slider_ends_hit),
                combo=combo,
                max_combo=max_combo,
                score=score,
                acc=final_acc,
                cursor=(256.0, 192.0),
            )
            results_payload["resultsScreen"] = {
                "score": score,
                "accuracy": final_acc,
                "maxCombo": max_combo,
                "rank": rank,
                "hits": {
                    "300": c300,
                    "100": c100,
                    "50": c50,
                    "0": cmiss,
                    "sliderEndHits": slider_ends_hit,
                    "largeTickHits": total_sliders,
                    "smallTickHits": 0,
                },
                "pp": {"current": round(245.0 * (final_acc / 100.0), 1), "fc": 278.4},
            }
            await self.engine.process_v2(results_payload, source="simulation")
        finally:
            self.is_running = False
            self.engine.mode = prev_mode if prev_mode != "simulation" else "live"

    @staticmethod
    def _make_v2_payload(
        state_num: int,
        state_name: str,
        live_ms: float,
        checksum: str,
        parsed: Any,
        bpm: float,
        hits: tuple[int, int, int, int, int, int],
        combo: int,
        max_combo: int,
        score: int,
        acc: float,
        cursor: tuple[float, float],
    ) -> dict[str, Any]:
        c300, c100, c50, cmiss, sb, seh = hits
        return {
            "client": "lazer",
            "game": {"focused": True, "paused": False},
            "state": {"number": state_num, "name": state_name},
            "settings": {"resolution": {"width": 1920, "height": 1080}, "tablet": {"enabled": False}},
            "cursor": {"position": {"x": cursor[0], "y": cursor[1]}},
            "beatmap": {
                "id": 999001,
                "checksum": checksum,
                "title": parsed.title,
                "artist": parsed.artist,
                "version": parsed.version,
                "mapper": parsed.creator,
                "time": {"live": live_ms},
                "stats": {
                    "stars": {"total": 6.24, "aim": 3.15, "speed": 2.92, "reading": 1.45},
                    "ar": {"original": parsed.ar, "converted": parsed.effective_ar},
                    "cs": {"original": parsed.cs, "converted": parsed.effective_cs},
                    "od": {"original": parsed.od, "converted": parsed.effective_od},
                    "bpm": {"common": bpm, "realtime": bpm, "min": bpm, "max": bpm},
                    "objects": {
                        "circles": sum(1 for o in parsed.hit_objects if o.obj_type == "circle"),
                        "sliders": sum(1 for o in parsed.hit_objects if o.is_slider),
                        "spinners": 0,
                        "total": len(parsed.hit_objects),
                    },
                    "hitWindow": {
                        "great": parsed.hit_window_300,
                        "ok": parsed.hit_window_100,
                        "meh": parsed.hit_window_50,
                        "miss": 400.0,
                    },
                },
            },
            "play": {
                "failed": False,
                "score": score,
                "accuracy": round(acc, 2),
                "combo": {"current": combo, "max": max_combo},
                "mods": {"name": "", "rate": 1.0, "array": []},
                "pp": {"current": round(240.0 * (acc / 100.0), 1), "fc": 278.4},
                "hits": {
                    "300": c300,
                    "100": c100,
                    "50": c50,
                    "0": cmiss,
                    "sliderBreaks": sb,
                    "sliderEndHits": seh,
                    "largeTickHits": seh,
                    "smallTickHits": 0,
                },
            },
        }
