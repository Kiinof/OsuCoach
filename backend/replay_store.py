"""Encodage et compression ultra-légère (zlib, ~25-40 Ko/run) des replays complets osu!lazer."""

from __future__ import annotations

from bisect import bisect_left
import json
import math
import zlib
from typing import Any, Optional

from .models import CursorSample, HitObject, KeyPressEvent, ParsedBeatmap, RecordedHitEvent, RunMetadata

_KEY_CODE = {"k1": 0, "k2": 1, "m1": 2, "m2": 3}
_JUDG_CODE = {"300": 0, "100": 1, "50": 2, "miss": 3, "sliderbreak": 4}
_TYPE_CODE = {"circle": 0, "slider": 1, "spinner": 2}


def build_replay_payload(
    session: dict[str, Any],
    report: dict[str, Any],
) -> Optional[dict[str, Any]]:
    """Construit le payload replay complet (beatmap + curseur 60Hz + clics + jugements + marqueurs)."""
    meta_obj: Optional[RunMetadata] = session.get("metadata")
    beatmap: Optional[ParsedBeatmap] = session.get("beatmap")
    cursor_raw: list[CursorSample] = list(session.get("cursor_samples") or [])
    key_events: list[KeyPressEvent] = list(session.get("key_events") or [])
    recorded_hits: list[RecordedHitEvent] = list(session.get("recorded_hits") or [])
    cursor_reliable: bool = bool(session.get("cursor_reliable", False))

    if beatmap is None or not beatmap.hit_objects:
        return None

    objs = beatmap.hit_objects
    # 1) Objets de la map (format compact)
    compact_objs: list[list[Any]] = []
    for o in objs:
        tcode = _TYPE_CODE.get(o.obj_type, 0)
        entry: list[Any] = [
            round(o.x, 1),
            round(o.y, 1),
            int(round(o.time)),
            int(round(o.end_time)),
            tcode,
            int(o.slides or 1),
            int(o.combo_number or 1),
            int(o.combo_index or 0),
        ]
        if tcode == 1 and o.curve_points:
            entry.append(o.curve_points)
        compact_objs.append(entry)

    # 2) Curseur ré-échantillonné à max ~60 Hz (min_dt = 15 ms) et delta-encodé (x, y en demi-pixels entiers)
    valid_cursor = [s for s in cursor_raw if s.valid]
    valid_cursor.sort(key=lambda s: s.time_ms)
    sampled_cursor: list[CursorSample] = []
    last_t = -1e9
    for s in valid_cursor:
        if (s.time_ms - last_t) >= 15.0 or not sampled_cursor:
            sampled_cursor.append(s)
            last_t = s.time_ms
    if valid_cursor and sampled_cursor and valid_cursor[-1] is not sampled_cursor[-1]:
        sampled_cursor.append(valid_cursor[-1])

    cursor_deltas: list[int] = []
    if sampled_cursor:
        pt = int(round(sampled_cursor[0].time_ms))
        px = int(round(sampled_cursor[0].x * 2.0))
        py = int(round(sampled_cursor[0].y * 2.0))
        cursor_deltas.extend([pt, px, py])
        for s in sampled_cursor[1:]:
            nt = int(round(s.time_ms))
            nx = int(round(s.x * 2.0))
            ny = int(round(s.y * 2.0))
            cursor_deltas.extend([nt - pt, nx - px, ny - py])
            pt, px, py = nt, nx, ny

    # 3) Frappes K1/K2/M1/M2
    compact_keys: list[list[int]] = []
    for ke in key_events:
        kc = _KEY_CODE.get(str(ke.key or "").lower())
        if kc is None:
            continue
        hold = int(round(ke.hold_ms)) if ke.hold_ms is not None else 45
        compact_keys.append([int(round(ke.time_ms)), kc, max(15, min(600, hold))])
    compact_keys.sort(key=lambda x: x[0])

    # 4) Jugements + marqueurs d'erreurs pour la barre timeline scrollable
    # Associe chaque miss_detail à sa cause pour enrichir les marqueurs timeline
    miss_causes_by_t: list[tuple[float, str]] = []
    for md in (report.get("mechanical_diagnosis") or {}).get("miss_details") or []:
        t_m = float(md.get("time_ms", 0.0) or 0.0)
        sub = str(md.get("sub_cause") or md.get("cause") or "miss")
        miss_causes_by_t.append((t_m, sub))

    def _lookup_miss_cause(t_ms: float) -> str:
        best_c = "miss"
        best_dt = 320.0
        for mt, mc in miss_causes_by_t:
            dt = abs(mt - t_ms)
            if dt < best_dt:
                best_dt = dt
                best_c = mc
        return best_c

    compact_hits: list[list[Any]] = []
    markers: list[dict[str, Any]] = []
    for ev in recorded_hits:
        jcode = _JUDG_CODE.get(ev.judgment)
        if jcode is None:
            continue
        oidx = ev.matched_obj_idx if ev.matched_obj_idx is not None else -1
        # Aligne les miss purs sur l'instant exact de l'objet (pas 200ms après)
        hit_t = ev.time_ms
        if ev.judgment == "miss" and 0 <= oidx < len(objs):
            hit_t = objs[oidx].time
        elif ev.offset_ms is not None and 0 <= oidx < len(objs):
            hit_t = objs[oidx].time + ev.offset_ms
        off_val = round(ev.offset_ms, 1) if ev.offset_ms is not None else None
        compact_hits.append([int(round(hit_t)), oidx, jcode, off_val])

        if ev.judgment in ("miss", "sliderbreak", "50", "100"):
            m_entry: dict[str, Any] = {
                "t": int(round(hit_t)),
                "j": "sb" if ev.judgment == "sliderbreak" else ev.judgment,
                "obj": oidx,
            }
            if off_val is not None:
                m_entry["off"] = off_val
            if ev.judgment == "miss":
                m_entry["cause"] = _lookup_miss_cause(hit_t)
            markers.append(m_entry)

    compact_hits.sort(key=lambda x: x[0])
    markers.sort(key=lambda x: x["t"])

    start_ms = max(0, int(round(objs[0].time - beatmap.preempt_ms - 400.0)))
    end_ms = int(round(objs[-1].end_time + 1200.0))
    rep_meta = report.get("metadata") or {}
    rep_sum = report.get("summary") or {}

    preempt = float(beatmap.preempt_ms or 600.0)
    fade_in = round(preempt * (2.0 / 3.0), 1)

    return {
        "v": 1,
        "meta": {
            "title": rep_meta.get("title") or (meta_obj.title if meta_obj else beatmap.title),
            "artist": rep_meta.get("artist") or (meta_obj.artist if meta_obj else beatmap.artist),
            "version": rep_meta.get("version") or (meta_obj.version if meta_obj else beatmap.version),
            "mods": rep_meta.get("mods") or "NM",
            "clock_rate": round(float(beatmap.clock_rate or 1.0), 3),
            "cs": round(float(beatmap.effective_cs), 2),
            "ar": round(float(beatmap.effective_ar), 2),
            "od": round(float(beatmap.effective_od), 2),
            "stars": round(float(rep_meta.get("stars", 0.0) or 0.0), 2),
            "bpm": round(float(rep_meta.get("bpm_common", beatmap.common_bpm) or 0.0), 1),
            "circle_radius": round(float(beatmap.circle_radius), 2),
            "preempt_ms": round(preempt, 1),
            "fade_in_ms": fade_in,
            "hw_300": round(float(rep_sum.get("hit_window_300_ms", beatmap.hit_window_300) or 35.0), 1),
            "hw_100": round(float(rep_sum.get("hit_window_100_ms", beatmap.hit_window_100) or 80.0), 1),
            "start_ms": start_ms,
            "end_ms": end_ms,
            "duration_ms": max(1000, end_ms - start_ms),
            "cursor_reliable": cursor_reliable,
            "has_audio": bool(rep_meta.get("audio_path") or (meta_obj and meta_obj.audio_path)),
        },
        "objects": compact_objs,
        "cursor_deltas": cursor_deltas,
        "keys": compact_keys,
        "hits": compact_hits,
        "markers": markers,
        "strain_curve": list(beatmap.strain_curve or []),
    }


def _fit_affine_1d(src: list[float], dst: list[float]) -> tuple[float, float]:
    n = len(src)
    if n < 2:
        return 1.0, 0.0
    ms = sum(src) / n
    md = sum(dst) / n
    num = sum((a - ms) * (b - md) for a, b in zip(src, dst))
    den = sum((a - ms) ** 2 for a in src)
    if den < 400.0:
        return 1.0, md - ms
    a = num / den
    if not (0.55 <= a <= 1.85):
        return 1.0, md - ms
    return a, md - a * ms


def _compute_cursor_calibration(
    pairs: list[tuple[float, float, float, float]],
    circle_radius: float,
) -> Optional[tuple[float, float, float, float]]:
    """Calcule (ax, bx, ay, by) depuis les 300 confirmés si un décalage écran/DPI/scaling existe."""
    if len(pairs) < 10:
        return None

    # pairs = [(obj_x, obj_y, cur_x, cur_y)]
    before_dists = sorted(math.hypot(cx - ox, cy - oy) for ox, oy, cx, cy in pairs)
    before_med = before_dists[len(before_dists) // 2]
    before_inside = sum(1 for d in before_dists if d <= circle_radius * 1.15) / float(len(before_dists))
    dxs = sorted(ox - cx for ox, _, cx, _ in pairs)
    dys = sorted(oy - cy for _, oy, _, cy in pairs)
    mdx = dxs[len(dxs) // 2]
    mdy = dys[len(dys) // 2]

    # Déjà bien aligné (la majorité des 300 sont dans le cercle) : ne touche pas
    if before_inside >= 0.78 and before_med <= circle_radius * 0.85:
        return None

    # Passe 1 : inliers autour du décalage médian (tolérance large pour gérer aussi un léger scaling)
    inliers = [
        p for p in pairs
        if math.hypot((p[2] + mdx) - p[0], (p[3] + mdy) - p[1]) <= max(55.0, circle_radius * 2.2)
    ]
    if len(inliers) < max(8, int(len(pairs) * 0.55)):
        # Si un fort scaling DPI (ex 1.25x) déplace les bords, tente un fit direct sur tous les points
        inliers = list(pairs)

    ax, bx = _fit_affine_1d([p[2] for p in inliers], [p[0] for p in inliers])
    ay, by = _fit_affine_1d([p[3] for p in inliers], [p[1] for p in inliers])

    # Affine sur les inliers finaux
    refined = [
        p for p in pairs
        if math.hypot((ax * p[2] + bx) - p[0], (ay * p[3] + by) - p[1]) <= max(44.0, circle_radius * 1.4)
    ]
    if len(refined) >= max(8, int(len(pairs) * 0.65)):
        ax, bx = _fit_affine_1d([p[2] for p in refined], [p[0] for p in refined])
        ay, by = _fit_affine_1d([p[3] for p in refined], [p[1] for p in refined])

    after_dists = sorted(
        math.hypot((ax * cx + bx) - ox, (ay * cy + by) - oy)
        for ox, oy, cx, cy in pairs
    )
    after_med = after_dists[len(after_dists) // 2]
    inside_ratio = sum(1 for d in after_dists if d <= circle_radius * 1.18) / float(len(after_dists))

    # Applique uniquement si l'amélioration est nette et cohérente
    if after_med < before_med * 0.68 and inside_ratio >= 0.72:
        return ax, bx, ay, by
    return None


def _eval_piecewise_drift(
    anchors: list[tuple[float, float, float]],
    t_ms: float,
) -> tuple[float, float]:
    """Interpole linéairement le drift (dx, dy) entre ancres temporelles lissées."""
    if not anchors:
        return 0.0, 0.0
    if t_ms <= anchors[0][0]:
        return anchors[0][1], anchors[0][2]
    if t_ms >= anchors[-1][0]:
        return anchors[-1][1], anchors[-1][2]
    lo, hi = 0, len(anchors) - 1
    while lo + 1 < hi:
        mid = (lo + hi) >> 1
        if anchors[mid][0] <= t_ms:
            lo = mid
        else:
            hi = mid
    t0, dx0, dy0 = anchors[lo]
    t1, dx1, dy1 = anchors[hi]
    span = t1 - t0
    if span <= 0:
        return dx0, dy0
    u = (t_ms - t0) / span
    return dx0 + (dx1 - dx0) * u, dy0 + (dy1 - dy0) * u


def _build_piecewise_drift_anchors(
    hit_pairs: list[tuple[float, float, float, float, float]],
    circle_radius: float,
) -> Optional[list[tuple[float, float, float]]]:
    """Construit une courbe de dérive lissée (t, dx, dy) sur fenêtres glissantes de 300 (validée en LOO)."""
    if len(hit_pairs) < 12:
        return None

    # hit_pairs = [(t_ms, obj_x, obj_y, cur_x, cur_y)] trié par t_ms
    ordered = sorted(hit_pairs, key=lambda p: p[0])
    before_dists = sorted(math.hypot(p[3] - p[1], p[4] - p[2]) for p in ordered)
    before_med = before_dists[len(before_dists) // 2]

    # Validation Leave-One-Out (chaque note est corrigée uniquement par ses 5 plus proches voisines)
    loo_dists: list[float] = []
    for k, (ht, ox, oy, cx, cy) in enumerate(ordered):
        nbrs = [p for j, p in enumerate(ordered) if j != k and abs(p[0] - ht) <= 1800.0]
        if len(nbrs) < 4:
            nbrs = sorted((p for j, p in enumerate(ordered) if j != k), key=lambda p: abs(p[0] - ht))[:5]
        elif len(nbrs) > 9:
            nbrs = sorted(nbrs, key=lambda p: abs(p[0] - ht))[:7]
        dxs = sorted(p[1] - p[3] for p in nbrs)
        dys = sorted(p[2] - p[4] for p in nbrs)
        adx = dxs[len(dxs) // 2]
        ady = dys[len(dys) // 2]
        loo_dists.append(math.hypot((cx + adx) - ox, (cy + ady) - oy))

    loo_dists.sort()
    loo_med = loo_dists[len(loo_dists) // 2]
    loo_inside = sum(1 for d in loo_dists if d <= circle_radius * 1.18) / float(len(loo_dists))

    if not (loo_med < before_med * 0.72 and loo_inside >= 0.68):
        return None

    # Échantillonne une ancre toutes les ~1200 ms sur les 5-7 voisins les plus proches
    t_start = ordered[0][0]
    t_end = ordered[-1][0]
    step_ms = 1200.0
    anchors: list[tuple[float, float, float]] = []
    cur_t = t_start
    while cur_t <= t_end + 1.0:
        nbrs = [p for p in ordered if abs(p[0] - cur_t) <= 1800.0]
        if len(nbrs) < 4:
            nbrs = sorted(ordered, key=lambda p: abs(p[0] - cur_t))[:5]
        elif len(nbrs) > 9:
            nbrs = sorted(nbrs, key=lambda p: abs(p[0] - cur_t))[:7]
        dxs = sorted(p[1] - p[3] for p in nbrs)
        dys = sorted(p[2] - p[4] for p in nbrs)
        anchors.append((cur_t, dxs[len(dxs) // 2], dys[len(dys) // 2]))
        if cur_t >= t_end:
            break
        cur_t = min(t_end, cur_t + step_ms)
    return anchors


def _find_best_time_shift(
    hits_300: list[tuple[float, float, float]],
    interp_fn,
) -> float:
    """Trouve le petit décalage temporel optimal (-45..+30 ms) entre horloge tosu et curseur OS."""
    if len(hits_300) < 12:
        return 0.0
    sample_hits = hits_300[:80]
    best_dt = 0.0
    best_med = float("inf")
    base_med = float("inf")

    for dt in (-40.0, -25.0, -15.0, 0.0, 15.0, 25.0):
        pairs: list[tuple[float, float, float, float]] = []
        for ht, ox, oy in sample_hits:
            pos = interp_fn(ht + dt)
            if pos is not None:
                pairs.append((ox, oy, pos[0], pos[1]))
        if len(pairs) < 10:
            continue
        # Mesure la dispersion autour du décalage médian (indépendant d'un éventuel shift spatial constant)
        dxs = sorted(ox - cx for ox, _, cx, _ in pairs)
        dys = sorted(oy - cy for _, oy, _, cy in pairs)
        mdx = dxs[len(dxs) // 2]
        mdy = dys[len(dys) // 2]
        dists = sorted(math.hypot((cx + mdx) - ox, (cy + mdy) - oy) for ox, oy, cx, cy in pairs)
        med = dists[len(dists) // 2]
        if dt == 0.0:
            base_med = med
        if med < best_med:
            best_med = med
            best_dt = dt

    # N'applique un décalage temporel que s'il réduit nettement la dispersion (> 1.5 px)
    return best_dt if (best_med + 1.5 < base_med) else 0.0


def calibrate_cursor_samples(
    samples: list[CursorSample],
    events: list[RecordedHitEvent],
    matched_objs: dict[int, HitObject],
    circle_radius: float,
) -> tuple[list[CursorSample], bool]:
    """Auto-calibre les coordonnées curseur sur les 300 confirmés (temps + affine global + dérive lissée)."""
    valid = sorted((s for s in samples if s.valid), key=lambda s: s.time_ms)
    if len(valid) < 15 or not matched_objs:
        return samples, False
    times = [s.time_ms for s in valid]

    def _interp(t_ms: float) -> Optional[tuple[float, float]]:
        idx = bisect_left(times, t_ms)
        if idx <= 0:
            return (valid[0].x, valid[0].y) if abs(times[0] - t_ms) <= 85.0 else None
        if idx >= len(valid):
            return (valid[-1].x, valid[-1].y) if abs(t_ms - times[-1]) <= 85.0 else None
        s0, s1 = valid[idx - 1], valid[idx]
        span = s1.time_ms - s0.time_ms
        if span <= 0:
            return s0.x, s0.y
        if span > 170.0:
            if abs(t_ms - s0.time_ms) <= 85.0:
                return s0.x, s0.y
            if abs(s1.time_ms - t_ms) <= 85.0:
                return s1.x, s1.y
            return None
        u = (t_ms - s0.time_ms) / span
        return s0.x + (s1.x - s0.x) * u, s0.y + (s1.y - s0.y) * u

    hits_300: list[tuple[float, float, float]] = []
    for ev in events:
        if ev.judgment != "300":
            continue
        obj = matched_objs.get(ev.seq_index)
        if obj is None or obj.obj_type == "spinner":
            continue
        hits_300.append((obj.time + (ev.offset_ms or 0.0), obj.x, obj.y))

    if len(hits_300) < 10:
        return samples, False

    dt_shift = _find_best_time_shift(hits_300, _interp)

    pairs: list[tuple[float, float, float, float]] = []
    timed_pairs: list[tuple[float, float, float, float, float]] = []
    for ht, ox, oy in hits_300:
        pos = _interp(ht + dt_shift)
        if pos is not None:
            pairs.append((ox, oy, pos[0], pos[1]))
            timed_pairs.append((ht, ox, oy, pos[0], pos[1]))

    if len(pairs) < 10:
        return samples, False

    cal = _compute_cursor_calibration(pairs, circle_radius)
    anchors: Optional[list[tuple[float, float, float]]] = None

    if cal is None:
        # Vérifie si une dérive progressive en cours de map existe (ex: bord d'écran en Raw Input)
        raw_dists = sorted(math.hypot(cx - ox, cy - oy) for ox, oy, cx, cy in pairs)
        raw_inside = sum(1 for d in raw_dists if d <= circle_radius * 1.15) / float(len(raw_dists))
        if raw_inside < 0.78 or raw_dists[len(raw_dists) // 2] > circle_radius * 0.85:
            anchors = _build_piecewise_drift_anchors(timed_pairs, circle_radius)

    if cal is None and anchors is None and dt_shift == 0.0:
        return samples, False

    calibrated: list[CursorSample] = []
    for s in samples:
        if not s.valid:
            calibrated.append(s)
            continue
        nt = s.time_ms - dt_shift
        nx, ny = s.x, s.y
        if cal is not None:
            ax, bx, ay, by = cal
            nx = ax * nx + bx
            ny = ay * ny + by
        elif anchors is not None:
            adx, ady = _eval_piecewise_drift(anchors, nt)
            nx += adx
            ny += ady
        calibrated.append(CursorSample(time_ms=nt, x=round(nx, 2), y=round(ny, 2), valid=True))
    return calibrated, True


def calibrate_replay_dict(data: dict[str, Any]) -> dict[str, Any]:
    """Corrige aussi à la volée les replays déjà enregistrés (temps + affine global + dérive lissée)."""
    objs = data.get("objects") or []
    hits = data.get("hits") or []
    deltas = data.get("cursor_deltas") or []
    meta = data.get("meta") or {}
    cr = float(meta.get("circle_radius", 36.5) or 36.5)

    n = len(deltas) // 3
    if n < 15 or not objs or not hits:
        return data

    ct: list[int] = []
    cx: list[float] = []
    cy: list[float] = []
    at = ax_i = ay_i = 0
    for i in range(n):
        at += int(deltas[i * 3])
        ax_i += int(deltas[i * 3 + 1])
        ay_i += int(deltas[i * 3 + 2])
        ct.append(at)
        cx.append(ax_i * 0.5)
        cy.append(ay_i * 0.5)

    def _interp(t_ms: float) -> Optional[tuple[float, float]]:
        idx = bisect_left(ct, t_ms)
        if idx <= 0:
            return (cx[0], cy[0]) if abs(ct[0] - t_ms) <= 85.0 else None
        if idx >= n:
            return (cx[-1], cy[-1]) if abs(t_ms - ct[-1]) <= 85.0 else None
        span = ct[idx] - ct[idx - 1]
        if span <= 0:
            return cx[idx], cy[idx]
        if span > 170.0:
            if abs(t_ms - ct[idx - 1]) <= 85.0:
                return cx[idx - 1], cy[idx - 1]
            if abs(ct[idx] - t_ms) <= 85.0:
                return cx[idx], cy[idx]
            return None
        u = (t_ms - ct[idx - 1]) / span
        return cx[idx - 1] + (cx[idx] - cx[idx - 1]) * u, cy[idx - 1] + (cy[idx] - cy[idx - 1]) * u

    hits_300: list[tuple[float, float, float]] = []
    for h in hits:
        if len(h) < 3 or h[2] != 0:
            continue
        oidx = int(h[1])
        if 0 <= oidx < len(objs):
            o = objs[oidx]
            if o[4] == 2:
                continue
            hits_300.append((float(h[0]), float(o[0]), float(o[1])))

    if len(hits_300) < 10:
        return data

    dt_shift = _find_best_time_shift(hits_300, _interp)
    pairs: list[tuple[float, float, float, float]] = []
    timed_pairs: list[tuple[float, float, float, float, float]] = []
    for ht, ox, oy in hits_300:
        pos = _interp(ht + dt_shift)
        if pos is not None:
            pairs.append((ox, oy, pos[0], pos[1]))
            timed_pairs.append((ht, ox, oy, pos[0], pos[1]))

    if len(pairs) < 10:
        return data

    cal = _compute_cursor_calibration(pairs, cr)
    anchors: Optional[list[tuple[float, float, float]]] = None
    if cal is None:
        raw_dists = sorted(math.hypot(x - ox, y - oy) for ox, oy, x, y in pairs)
        raw_inside = sum(1 for d in raw_dists if d <= cr * 1.15) / float(len(raw_dists))
        if raw_inside < 0.78 or raw_dists[len(raw_dists) // 2] > cr * 0.85:
            anchors = _build_piecewise_drift_anchors(timed_pairs, cr)

    if cal is None and anchors is None and dt_shift == 0.0:
        return data

    new_deltas: list[int] = []
    pt = int(round(ct[0] - dt_shift))
    x0, y0 = cx[0], cy[0]
    if cal is not None:
        x0, y0 = cal[0] * x0 + cal[1], cal[2] * y0 + cal[3]
    elif anchors is not None:
        adx, ady = _eval_piecewise_drift(anchors, pt)
        x0, y0 = x0 + adx, y0 + ady
    px = int(round(x0 * 2.0))
    py = int(round(y0 * 2.0))
    new_deltas.extend([pt, px, py])

    for i in range(1, n):
        nt = int(round(ct[i] - dt_shift))
        xi, yi = cx[i], cy[i]
        if cal is not None:
            xi, yi = cal[0] * xi + cal[1], cal[2] * yi + cal[3]
        elif anchors is not None:
            adx, ady = _eval_piecewise_drift(anchors, nt)
            xi, yi = xi + adx, yi + ady
        nx = int(round(xi * 2.0))
        ny = int(round(yi * 2.0))
        new_deltas.extend([nt - pt, nx - px, ny - py])
        pt, px, py = nt, nx, ny

    data["cursor_deltas"] = new_deltas
    return data


def compress_replay(payload: dict[str, Any]) -> bytes:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return zlib.compress(raw, level=6)


def decompress_replay(blob: bytes) -> dict[str, Any]:
    raw = zlib.decompress(blob).decode("utf-8")
    return json.loads(raw)
