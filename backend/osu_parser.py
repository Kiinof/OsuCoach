"""Parseur de fichiers .osu et classificateur géométrique/rythmique de patterns."""

from __future__ import annotations

import math
from typing import Iterable, Optional

from .models import HitObject, ParsedBeatmap, TimingPoint


def _clamp(val: float, low: float, high: float) -> float:
    return max(low, min(high, val))


def compute_effective_stats(
    cs: float,
    ar: float,
    od: float,
    clock_rate: float = 1.0,
    hard_rock: bool = False,
    easy: bool = False,
) -> tuple[float, float, float, float, float, float, float]:
    """Calcule CS, AR, OD effectifs, rayon du cercle (px) et fenêtres de hit (ms)."""
    eff_cs = cs
    eff_ar = ar
    eff_od = od

    if hard_rock:
        eff_cs = min(10.0, cs * 1.3)
        eff_ar = min(10.0, ar * 1.4)
        eff_od = min(10.0, od * 1.4)
    elif easy:
        eff_cs = cs * 0.5
        eff_ar = ar * 0.5
        eff_od = od * 0.5

    # Rayon osu!standard en coordonnées playfield 512x384
    circle_radius = max(8.0, 54.4 - 4.48 * eff_cs)

    # Fenêtres de hit osu!standard (en ms de temps réel après clock_rate)
    rate = max(0.5, clock_rate)
    hw_300 = (80.0 - 6.0 * eff_od) / rate
    hw_100 = (140.0 - 8.0 * eff_od) / rate
    hw_50 = (200.0 - 10.0 * eff_od) / rate

    # AR effectif après clock_rate
    if eff_ar < 5.0:
        preempt = 1200.0 + 600.0 * (5.0 - eff_ar) / 5.0
    elif eff_ar > 5.0:
        preempt = 1200.0 - 750.0 * (eff_ar - 5.0) / 5.0
    else:
        preempt = 1200.0
    preempt_eff = preempt / rate
    if preempt_eff > 1200.0:
        ar_with_rate = 5.0 - (preempt_eff - 1200.0) / 120.0
    else:
        ar_with_rate = 5.0 + (1200.0 - preempt_eff) / 150.0
    ar_with_rate = round(_clamp(ar_with_rate, 0.0, 12.0), 2)

    # OD effectif équivalent après clock_rate
    od_with_rate = round(_clamp((80.0 - hw_300) / 6.0, 0.0, 12.5), 2)

    return eff_cs, ar_with_rate, od_with_rate, circle_radius, hw_300, hw_100, hw_50


def _truncate_polyline(pts: list[tuple[float, float]], target_len: float) -> list[tuple[float, float]]:
    """Tronque une polyligne exactement à target_len pixels."""
    if len(pts) < 2 or target_len <= 0.0:
        return pts[:2] if len(pts) >= 2 else pts
    out = [pts[0]]
    acc = 0.0
    for i in range(1, len(pts)):
        x0, y0 = pts[i - 1]
        x1, y1 = pts[i]
        seg = math.hypot(x1 - x0, y1 - y0)
        if seg <= 1e-6:
            continue
        if acc + seg >= target_len:
            rem = (target_len - acc) / seg
            out.append((x0 + (x1 - x0) * rem, y0 + (y1 - y0) * rem))
            return out
        out.append((x1, y1))
        acc += seg
    return out


def _eval_bezier_segment(ctrl: list[tuple[float, float]], steps: int) -> list[tuple[float, float]]:
    """Évalue un segment de Bézier par De Casteljau."""
    if len(ctrl) <= 2:
        return list(ctrl)
    out: list[tuple[float, float]] = []
    n = max(4, steps)
    for k in range(n + 1):
        t = k / float(n)
        work = list(ctrl)
        while len(work) > 1:
            work = [
                (work[i][0] + (work[i + 1][0] - work[i][0]) * t, work[i][1] + (work[i + 1][1] - work[i][1]) * t)
                for i in range(len(work) - 1)
            ]
        out.append(work[0])
    return out


def _approx_perfect_arc(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    pixel_length: float,
) -> Optional[list[tuple[float, float]]]:
    """Calcule l'arc de cercle parfait passant par 3 points (slider type P)."""
    ax, ay = p0
    bx, by = p1
    cx, cy = p2
    d = 2.0 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if abs(d) < 1e-3:
        return None
    a2 = ax * ax + ay * ay
    b2 = bx * bx + by * by
    c2 = cx * cx + cy * cy
    ux = (a2 * (by - cy) + b2 * (cy - ay) + c2 * (ay - by)) / d
    uy = (a2 * (cx - bx) + b2 * (ax - cx) + c2 * (bx - ax)) / d
    r = math.hypot(ax - ux, ay - uy)
    if r < 2.0 or r > 5000.0:
        return None

    ang0 = math.atan2(ay - uy, ax - ux)
    ang1 = math.atan2(by - uy, bx - ux)
    ang2 = math.atan2(cy - uy, cx - ux)

    def _norm_pos(a: float) -> float:
        while a < 0:
            a += 2.0 * math.pi
        while a >= 2.0 * math.pi:
            a -= 2.0 * math.pi
        return a

    d1 = _norm_pos(ang1 - ang0)
    d2 = _norm_pos(ang2 - ang0)
    # Sens trigonométrique si ang1 est entre ang0 et ang2 dans le sens positif
    ccw = d1 < d2
    total_ang = (pixel_length / r) if pixel_length > 0 else (d2 if ccw else (2.0 * math.pi - d2))
    direction = 1.0 if ccw else -1.0
    steps = max(8, min(28, int(math.ceil(total_ang * r / 12.0))))
    return [
        (ux + r * math.cos(ang0 + direction * total_ang * (i / float(steps))),
         uy + r * math.sin(ang0 + direction * total_ang * (i / float(steps))))
        for i in range(steps + 1)
    ]


def _build_slider_curve(
    start_x: float,
    start_y: float,
    curve_field: str,
    pixel_length: float,
    hard_rock: bool,
) -> list[list[float]]:
    """Construit la polyligne échantillonnée d'un slider osu! (L / P / B / C), max ~26 points."""
    tokens = curve_field.split("|")
    if not tokens:
        return [[round(start_x, 1), round(start_y, 1)]]
    ctype = tokens[0].strip().upper()
    ctrl: list[tuple[float, float]] = [(start_x, start_y)]
    for tok in tokens[1:]:
        if ":" not in tok:
            continue
        sx, sy = tok.split(":", 1)
        try:
            px = float(sx)
            py = float(sy)
        except ValueError:
            continue
        if hard_rock:
            py = 384.0 - py
        ctrl.append((px, py))

    if len(ctrl) < 2:
        return [[round(start_x, 1), round(start_y, 1)]]

    raw_pts: list[tuple[float, float]]
    if ctype == "L":
        raw_pts = ctrl
    elif ctype == "P" and len(ctrl) == 3:
        arc = _approx_perfect_arc(ctrl[0], ctrl[1], ctrl[2], pixel_length)
        raw_pts = arc if arc is not None else _eval_bezier_segment(ctrl, 16)
    else:
        # Bézier multi-segments (découpe sur les points red anchors dupliqués)
        raw_pts = []
        seg: list[tuple[float, float]] = [ctrl[0]]
        for i in range(1, len(ctrl)):
            if abs(ctrl[i][0] - ctrl[i - 1][0]) < 1e-3 and abs(ctrl[i][1] - ctrl[i - 1][1]) < 1e-3:
                ev = _eval_bezier_segment(seg, min(14, max(6, len(seg) * 4)))
                raw_pts.extend(ev if not raw_pts else ev[1:])
                seg = [ctrl[i]]
            else:
                seg.append(ctrl[i])
        if seg:
            ev = _eval_bezier_segment(seg, min(14, max(6, len(seg) * 4)))
            raw_pts.extend(ev if not raw_pts else ev[1:])

    if pixel_length > 0.0:
        raw_pts = _truncate_polyline(raw_pts, pixel_length)

    # Limite proprement à 26 points pour un stockage ultra-compact
    if len(raw_pts) > 26:
        step = (len(raw_pts) - 1) / 25.0
        raw_pts = [raw_pts[int(round(i * step))] for i in range(26)]

    return [[round(p[0], 1), round(p[1], 1)] for p in raw_pts]


def parse_osu_file(
    content: str,
    clock_rate: float = 1.0,
    mods_list: Optional[Iterable[str]] = None,
) -> ParsedBeatmap:
    """Parse le contenu texte d'un fichier .osu et classifie tous les HitObjects."""
    mods_set = {m.upper() for m in (mods_list or [])}
    hard_rock = "HR" in mods_set
    easy = "EZ" in mods_set

    bm = ParsedBeatmap(clock_rate=max(0.5, clock_rate), hard_rock=hard_rock)
    section = ""
    raw_lines = content.lstrip("\ufeff").splitlines()

    inherited_sv: list[tuple[float, float]] = []  # (time, sv_multiplier)
    combo_index = 0
    combo_number = 0

    for raw in raw_lines:
        line = raw.strip()
        if not line or line.startswith("//"):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip()
            continue

        if section == "Metadata":
            if ":" in line:
                k, v = line.split(":", 1)
                k = k.strip()
                v = v.strip()
                if k == "Title":
                    bm.title = v
                elif k == "Artist":
                    bm.artist = v
                elif k == "Version":
                    bm.version = v
                elif k == "Creator":
                    bm.creator = v

        elif section == "Difficulty":
            if ":" in line:
                k, v = line.split(":", 1)
                k = k.strip()
                try:
                    fv = float(v.strip())
                except ValueError:
                    continue
                if k == "CircleSize":
                    bm.cs = fv
                elif k == "ApproachRate":
                    bm.ar = fv
                elif k == "OverallDifficulty":
                    bm.od = fv
                elif k == "HPDrainRate":
                    bm.hp = fv
                elif k == "SliderMultiplier":
                    bm.slider_multiplier = max(0.1, fv)
                elif k == "SliderTickRate":
                    bm.slider_tick_rate = max(0.1, fv)

        elif section == "TimingPoints":
            parts = line.split(",")
            if len(parts) < 2:
                continue
            try:
                t = float(parts[0])
                bl = float(parts[1])
                meter = int(parts[2]) if len(parts) > 2 else 4
                uninherited = (int(parts[6]) == 1) if len(parts) > 6 else (bl > 0)
            except ValueError:
                continue
            if uninherited and bl > 0:
                bm.timing_points.append(
                    TimingPoint(time=t, beat_length=bl, meter=meter, uninherited=True)
                )
            elif bl < 0:
                sv = _clamp(-100.0 / bl, 0.1, 10.0)
                inherited_sv.append((t, sv))

        elif section == "HitObjects":
            parts = line.split(",")
            if len(parts) < 4:
                continue
            try:
                x = float(parts[0])
                y = float(parts[1])
                t = float(parts[2])
                type_bits = int(parts[3])
            except ValueError:
                continue

            if hard_rock:
                y = 384.0 - y

            is_circle = bool(type_bits & 1)
            is_slider = bool(type_bits & 2)
            is_new_combo = bool(type_bits & 4)
            is_spinner = bool(type_bits & 8)
            combo_skip = (type_bits >> 4) & 7

            if is_new_combo or len(bm.hit_objects) == 0:
                combo_index = (combo_index + 1 + combo_skip) % 4 if len(bm.hit_objects) > 0 else 0
                combo_number = 1
            else:
                combo_number += 1

            obj_type = "circle"
            end_time = t
            slides = 1
            pixel_length = 0.0
            slider_ticks = 0
            curve_points: list[list[float]] = []

            beat_len = _beat_length_at(bm.timing_points, t)
            sv = _sv_at(inherited_sv, t)
            bpm = (60000.0 / beat_len) * bm.clock_rate if beat_len > 0 else 120.0

            if is_spinner:
                obj_type = "spinner"
                if len(parts) >= 6:
                    try:
                        end_time = float(parts[5])
                    except ValueError:
                        end_time = t
            elif is_slider:
                obj_type = "slider"
                if len(parts) >= 8:
                    try:
                        slides = max(1, int(parts[6]))
                        pixel_length = max(0.0, float(parts[7]))
                    except ValueError:
                        slides = 1
                        pixel_length = 0.0
                if len(parts) >= 6 and "|" in parts[5]:
                    curve_points = _build_slider_curve(x, y, parts[5], pixel_length, hard_rock)
                px_per_beat = bm.slider_multiplier * 100.0 * sv
                beats = pixel_length / max(1.0, px_per_beat)
                duration = beats * beat_len * slides
                end_time = t + duration
                ticks_per_slide = max(0, int(math.floor(beats * bm.slider_tick_rate - 1e-4)))
                slider_ticks = ticks_per_slide * slides + max(0, slides - 1)
            elif is_circle:
                obj_type = "circle"

            bm.hit_objects.append(
                HitObject(
                    index=len(bm.hit_objects),
                    x=x,
                    y=y,
                    time=t,
                    obj_type=obj_type,
                    end_time=end_time,
                    slides=slides,
                    pixel_length=pixel_length,
                    slider_ticks=slider_ticks,
                    bpm=bpm,
                    curve_points=curve_points,
                    combo_index=combo_index,
                    combo_number=combo_number,
                    is_slider=(obj_type == "slider"),
                )
            )

    # Si AR absent (très vieilles maps), AR = OD
    if bm.ar <= 0:
        bm.ar = bm.od

    (
        bm.effective_cs,
        bm.effective_ar,
        bm.effective_od,
        bm.circle_radius,
        bm.hit_window_300,
        bm.hit_window_100,
        bm.hit_window_50,
    ) = compute_effective_stats(
        cs=bm.cs,
        ar=bm.ar,
        od=bm.od,
        clock_rate=bm.clock_rate,
        hard_rock=hard_rock,
        easy=easy,
    )
    # Preempt réel en ms de la beatmap (avant clock_rate, dans le repère time_ms des HitObjects)
    base_ar = min(10.0, bm.ar * 1.4) if hard_rock else (bm.ar * 0.5 if easy else bm.ar)
    if base_ar < 5.0:
        bm.preempt_ms = round(1200.0 + 600.0 * (5.0 - base_ar) / 5.0, 1)
    elif base_ar > 5.0:
        bm.preempt_ms = round(1200.0 - 750.0 * (base_ar - 5.0) / 5.0, 1)
    else:
        bm.preempt_ms = 1200.0

    _compute_bpm_summary(bm)
    classify_patterns(bm)
    return bm


def _beat_length_at(timing_points: list[TimingPoint], time_ms: float) -> float:
    if not timing_points:
        return 500.0
    chosen = timing_points[0].beat_length
    for tp in timing_points:
        if tp.time <= time_ms + 1.0:
            chosen = tp.beat_length
        else:
            break
    return chosen


def _sv_at(inherited_sv: list[tuple[float, float]], time_ms: float) -> float:
    sv = 1.0
    for t, mult in inherited_sv:
        if t <= time_ms + 1.0:
            sv = mult
        else:
            break
    return sv


def _compute_bpm_summary(bm: ParsedBeatmap) -> None:
    if not bm.timing_points:
        bm.common_bpm = 120.0 * bm.clock_rate
        bm.min_bpm = bm.common_bpm
        bm.max_bpm = bm.common_bpm
        return

    bpms = [tp.bpm * bm.clock_rate for tp in bm.timing_points if tp.beat_length > 0]
    if not bpms:
        return
    bm.min_bpm = round(min(bpms), 1)
    bm.max_bpm = round(max(bpms), 1)

    # BPM pondéré par la durée
    last_time = bm.hit_objects[-1].end_time if bm.hit_objects else (bm.timing_points[-1].time + 1000.0)
    durations: dict[float, float] = {}
    for i, tp in enumerate(bm.timing_points):
        next_t = bm.timing_points[i + 1].time if i + 1 < len(bm.timing_points) else last_time
        dur = max(0.0, next_t - tp.time)
        rounded_bpm = round(tp.bpm * bm.clock_rate, 1)
        durations[rounded_bpm] = durations.get(rounded_bpm, 0.0) + dur

    bm.common_bpm = max(durations.items(), key=lambda kv: kv[1])[0] if durations else round(bpms[0], 1)


def _angle_between(p0: tuple[float, float], p1: tuple[float, float], p2: tuple[float, float]) -> Optional[float]:
    v1x, v1y = p0[0] - p1[0], p0[1] - p1[1]
    v2x, v2y = p2[0] - p1[0], p2[1] - p1[1]
    n1 = math.hypot(v1x, v1y)
    n2 = math.hypot(v2x, v2y)
    if n1 < 1e-3 or n2 < 1e-3:
        return None
    cos_a = _clamp((v1x * v2x + v1y * v2y) / (n1 * n2), -1.0, 1.0)
    return math.degrees(math.acos(cos_a))


def classify_patterns(bm: ParsedBeatmap) -> None:
    """Classifie chaque HitObject : jump, burst, stream (entry/middle/exit), slider, reading."""
    objs = bm.hit_objects
    if not objs:
        return

    rate = max(0.5, bm.clock_rate)
    diameter = max(16.0, 2.0 * bm.circle_radius)

    # 1) Métriques géométriques et temporelles de base
    for i, obj in enumerate(objs):
        if i == 0:
            obj.dist_from_prev = 0.0
            obj.dt_from_prev = 1000.0
            obj.spacing_ratio = 0.0
            continue
        prev = objs[i - 1]
        obj.dist_from_prev = math.hypot(obj.x - prev.x, obj.y - prev.y)
        obj.dt_from_prev = max(1.0, (obj.time - prev.time) / rate)
        obj.spacing_ratio = obj.dist_from_prev / diameter
        if i >= 2:
            p0 = (objs[i - 2].x, objs[i - 2].y)
            p1 = (prev.x, prev.y)
            p2 = (obj.x, obj.y)
            obj.angle_deg = _angle_between(p0, p1, p2)

    # 2) Détection des Bursts (3-8 notes) et Streams (>=9 notes) à rythme rapide (1/4 beat ou <=125ms)
    # On identifie les enchaînements où dt_eff <= 125 ms (soit >= 120 BPM en 1/4) et distance non téléportée
    group_id = 0
    i = 1
    n = len(objs)
    while i < n:
        obj = objs[i]
        prev = objs[i - 1]
        beat_len_eff = (60000.0 / max(40.0, obj.bpm))
        quarter_beat = beat_len_eff / 4.0
        fast_threshold = min(132.0, max(105.0, quarter_beat * 1.28))

        if (
            obj.obj_type != "spinner"
            and prev.obj_type != "spinner"
            and obj.dt_from_prev <= fast_threshold
            and obj.spacing_ratio <= 2.4
        ):
            # Étend la séquence rapide
            start = i - 1
            dts = [obj.dt_from_prev]
            j = i + 1
            while j < n:
                nxt = objs[j]
                if nxt.obj_type == "spinner":
                    break
                ref_dt = sum(dts[-4:]) / len(dts[-4:])
                if nxt.dt_from_prev <= max(fast_threshold, ref_dt * 1.32) and nxt.spacing_ratio <= 2.5:
                    dts.append(nxt.dt_from_prev)
                    j += 1
                else:
                    break
            end = j - 1  # inclusif
            seq_len = end - start + 1
            if seq_len >= 3:
                group_id += 1
                avg_dt = sum(dts) / max(1, len(dts))
                stream_bpm = round(60000.0 / max(1.0, 4.0 * avg_dt), 1)
                kind = "stream" if seq_len >= 9 else "burst"

                entry_count = 1 if seq_len <= 5 else 2
                exit_count = 1 if seq_len <= 4 else 2

                for idx in range(start, end + 1):
                    pos = idx - start
                    o = objs[idx]
                    o.pattern_type = kind
                    o.stream_group_id = group_id
                    o.stream_length = seq_len
                    o.stream_bpm = stream_bpm
                    if pos < entry_count:
                        o.stream_segment = "entry"
                    elif pos >= seq_len - exit_count:
                        o.stream_segment = "exit"
                    else:
                        o.stream_segment = "middle"
            i = j
        else:
            i += 1

    # 3) Classification des autres objets : Jumps, Sliders, Reading / AR élevé
    for i, obj in enumerate(objs):
        if obj.pattern_type in ("burst", "stream"):
            continue
        if obj.obj_type == "spinner":
            obj.pattern_type = "normal"
            continue

        velocity = obj.dist_from_prev / max(1.0, obj.dt_from_prev)
        sharp_angle = obj.angle_deg is not None and obj.angle_deg <= 130.0
        is_jump = (
            obj.spacing_ratio >= 2.15
            or (obj.spacing_ratio >= 1.65 and velocity >= 0.65)
            or (obj.dist_from_prev >= 125.0 and sharp_angle and obj.dt_from_prev <= 320.0)
        )

        if obj.is_slider and not is_jump:
            obj.pattern_type = "slider"
        elif is_jump:
            obj.pattern_type = "jump"
        else:
            # Reading / AR élevé : AR >= 9.4 ou forte densité / overlap / changement de rythme brusque
            prev_dt = objs[i - 1].dt_from_prev if i > 0 else obj.dt_from_prev
            rhythm_change = prev_dt > 0 and (
                obj.dt_from_prev / prev_dt < 0.62 or obj.dt_from_prev / prev_dt > 1.65
            )
            dense_overlap = obj.spacing_ratio < 0.85 and obj.dt_from_prev <= 260.0
            if bm.effective_ar >= 9.4 or dense_overlap or rhythm_change:
                obj.pattern_type = "reading"
            else:
                obj.pattern_type = "normal"

    bm.strain_curve = compute_strain_curve(bm)


def compute_strain_curve(bm: ParsedBeatmap, bucket_sec: float = 2.0) -> list[list[float]]:
    """Calcule une courbe d'intensité / diffspikes normalisée (0-100) par tranche de 2s."""
    objs = [o for o in bm.hit_objects if o.obj_type != "spinner"]
    if len(objs) < 4:
        return []

    t_min = objs[0].time
    t_max = max(o.end_time for o in objs)
    span_ms = max(2000.0, t_max - t_min)
    bucket_ms = max(1000.0, bucket_sec * 1000.0)
    n_buckets = max(2, min(240, int(math.ceil(span_ms / bucket_ms))))
    if span_ms / n_buckets > bucket_ms:
        bucket_ms = span_ms / n_buckets

    raw = [0.0] * n_buckets
    for i, obj in enumerate(objs):
        b = max(0, min(n_buckets - 1, int((obj.time - t_min) / bucket_ms)))
        dt = max(35.0, float(obj.dt_from_prev or 250.0))
        dist = float(obj.dist_from_prev or 0.0)
        # Combine vitesse de frappe (densité) + vitesse spatiale (aim)
        tap_strain = 120.0 / dt
        aim_strain = (dist / dt) * 1.45
        sharp_bonus = 0.25 if (obj.angle_deg is not None and obj.angle_deg <= 95.0 and dist >= 90.0) else 0.0
        raw[b] += tap_strain + aim_strain + sharp_bonus

    # Lissage léger [0.2, 0.6, 0.2] pour une silhouette de diffspikes lisible
    smoothed: list[float] = []
    for i in range(n_buckets):
        prev_v = raw[i - 1] if i > 0 else raw[i]
        next_v = raw[i + 1] if i + 1 < n_buckets else raw[i]
        smoothed.append(prev_v * 0.2 + raw[i] * 0.6 + next_v * 0.2)

    peak = max(smoothed) if smoothed else 1.0
    if peak <= 1e-6:
        return []

    out: list[list[float]] = []
    for i, val in enumerate(smoothed):
        t_sec = round((t_min + (i + 0.5) * bucket_ms) / 1000.0, 1)
        intensity = round(min(100.0, (val / peak) * 100.0), 1)
        out.append([t_sec, intensity])
    return out
