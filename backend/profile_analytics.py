"""Analyses avancées du profil joueur : Zones de confort (BPM/AR/CS/★), calibrage Universal Offset,
Choke List, exercices tirés de l'historique et objectifs de session suivis en direct."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from .config import DATA_DIR
from .session_recap import group_runs_into_sessions

GOALS_PATH = DATA_DIR / "session_goals.json"


def _median(vals: list[float]) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    n = len(s)
    mid = n // 2
    if n % 2 == 1:
        return s[mid]
    return (s[mid - 1] + s[mid]) / 2.0


def _quantile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    pos = max(0.0, min(len(sorted_vals) - 1, q * (len(sorted_vals) - 1)))
    lo = int(pos)
    hi = min(len(sorted_vals) - 1, lo + 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def _filter_runs(runs: list[dict[str, Any]], include_simulation: bool) -> list[dict[str, Any]]:
    filtered = [
        r for r in runs
        if include_simulation or str((r.get("metadata") or {}).get("source", "live")) != "simulation"
    ]
    return filtered if filtered else list(runs)


# ==========================================================================
# 1. ZONES DE CONFORT & PLAFONDS (BPM / AR / CS / ★) + UNIVERSAL OFFSET
# ==========================================================================

_AXES_SPEC: dict[str, tuple[str, list[tuple[str, float, float]]]] = {
    "bpm": (
        "BPM",
        [
            ("< 160", 0.0, 160.0),
            ("160–175", 160.0, 175.0),
            ("175–190", 175.0, 190.0),
            ("190–205", 190.0, 205.0),
            ("205–220", 205.0, 220.0),
            ("220+", 220.0, 9999.0),
        ],
    ),
    "ar": (
        "AR",
        [
            ("< 8.5", 0.0, 8.5),
            ("8.5–9.0", 8.5, 9.0),
            ("9.0–9.4", 9.0, 9.4),
            ("9.4–9.8", 9.4, 9.8),
            ("9.8+", 9.8, 99.0),
        ],
    ),
    "cs": (
        "CS",
        [
            ("< 3.6", 0.0, 3.6),
            ("3.6–4.0", 3.6, 4.0),
            ("4.0–4.4", 4.0, 4.4),
            ("4.4–4.8", 4.4, 4.8),
            ("4.8+", 4.8, 99.0),
        ],
    ),
    "stars": (
        "Étoiles ★",
        [
            ("< 4.5★", 0.0, 4.5),
            ("4.5–5.2★", 4.5, 5.2),
            ("5.2–5.8★", 5.2, 5.8),
            ("5.8–6.4★", 5.8, 6.4),
            ("6.4★+", 6.4, 99.0),
        ],
    ),
}


def _extract_axis_value(run: dict[str, Any], axis: str) -> float:
    meta = run.get("metadata") or {}
    if axis == "bpm":
        return float(meta.get("bpm_common", 0.0) or 0.0)
    if axis == "ar":
        return float(meta.get("ar", 0.0) or 0.0)
    if axis == "cs":
        return float(meta.get("cs", 0.0) or 0.0)
    if axis == "stars":
        return float(meta.get("stars", 0.0) or 0.0)
    return 0.0


def _build_axis_buckets(runs: list[dict[str, Any]], axis: str) -> dict[str, Any]:
    axis_label, ranges = _AXES_SPEC[axis]
    raw_buckets: list[dict[str, Any]] = []

    for label, lo, hi in ranges:
        grp: list[dict[str, Any]] = []
        for r in runs:
            val = _extract_axis_value(r, axis)
            if val <= 0.0:
                continue
            if lo <= val < hi:
                grp.append(r)
        if not grp:
            continue

        accs = [float((r.get("metadata") or {}).get("accuracy", 0.0) or 0.0) for r in grp]
        urs = [
            float((r.get("summary") or {}).get("global_ur", 0.0) or 0.0)
            for r in grp
            if float((r.get("summary") or {}).get("global_ur", 0.0) or 0.0) > 0
        ]
        misses = [int((r.get("metadata") or {}).get("count_miss", 0) or 0) for r in grp]
        offs = [
            float((r.get("summary") or {}).get("mean_offset_ms", 0.0) or 0.0)
            for r in grp
            if float((r.get("summary") or {}).get("global_ur", 0.0) or 0.0) > 0
        ]
        avg_acc = round(sum(accs) / len(accs), 2)
        avg_ur = round(sum(urs) / len(urs), 1) if urs else 0.0
        avg_miss = round(sum(misses) / len(misses), 1)
        avg_off = round(sum(offs) / len(offs), 1) if offs else 0.0

        # Score composite (plus haut = plus à l'aise)
        comfort_score = avg_acc - (avg_ur * 0.04 if avg_ur > 0 else 0.0) - min(12.0, avg_miss * 0.7)
        raw_buckets.append(
            {
                "label": label,
                "runs": len(grp),
                "avg_acc": avg_acc,
                "avg_ur": avg_ur,
                "avg_misses": avg_miss,
                "avg_offset": avg_off,
                "comfort_score": round(comfort_score, 1),
                "status": "push",
            }
        )

    if not raw_buckets:
        return {
            "axis": axis,
            "label": axis_label,
            "buckets": [],
            "comfort_zone": None,
            "wall_zone": None,
            "insight": f"Pas encore assez de données pour analyser {axis_label}.",
        }

    # Identifie la zone de confort et le plafond (mur)
    multi = [b for b in raw_buckets if b["runs"] >= 2]
    pool = multi if len(multi) >= 2 else raw_buckets
    best = max(pool, key=lambda b: b["comfort_score"])
    worst = min(pool, key=lambda b: b["comfort_score"])

    for b in raw_buckets:
        acc_gap = best["avg_acc"] - b["avg_acc"]
        ur_gap = (b["avg_ur"] - best["avg_ur"]) if (b["avg_ur"] > 0 and best["avg_ur"] > 0) else 0.0
        if b["label"] == best["label"] or (acc_gap <= 1.8 and ur_gap <= 14.0):
            b["status"] = "comfort"
        elif acc_gap >= 4.0 or ur_gap >= 30.0 or b["avg_acc"] < 88.0:
            b["status"] = "wall"
        else:
            b["status"] = "push"

    wall_zone = worst if (worst["label"] != best["label"] and worst["status"] == "wall") else None
    if wall_zone:
        insight = (
            f"Zone de confort : {best['label']} ({best['avg_acc']:.1f}% Acc, {best['avg_ur']:.0f} UR). "
            f"Décrochage net sur {wall_zone['label']} ({wall_zone['avg_acc']:.1f}% Acc, {wall_zone['avg_ur']:.0f} UR) : "
            f"c'est ton plafond actuel à pousser progressivement."
        )
    elif len(raw_buckets) >= 2:
        insight = (
            f"Meilleure aisance sur {best['label']} ({best['avg_acc']:.1f}% Acc, {best['avg_ur']:.0f} UR). "
            f"Tes performances restent homogènes sur les tranches jouées."
        )
    else:
        insight = (
            f"Toutes tes runs actuelles sont concentrées sur {best['label']} "
            f"({best['avg_acc']:.1f}% Acc, {best['avg_ur']:.0f} UR)."
        )

    return {
        "axis": axis,
        "label": axis_label,
        "buckets": raw_buckets,
        "comfort_zone": best["label"],
        "wall_zone": wall_zone["label"] if wall_zone else None,
        "insight": insight,
    }


def _compute_offset_calibration(runs: list[dict[str, Any]]) -> dict[str, Any]:
    """Calcule le décalage audio constant sur les 20 dernières runs pour calibrer osu!lazer."""
    valid_offsets: list[float] = []
    for r in runs[:25]:
        summ = r.get("summary") or {}
        ur = float(summ.get("global_ur", 0.0) or 0.0)
        off = float(summ.get("mean_offset_ms", 0.0) or 0.0)
        if ur <= 0.0:
            continue
        # Ignore les valeurs aberrantes extrêmes (> ±65 ms)
        if abs(off) <= 65.0:
            valid_offsets.append(off)
        if len(valid_offsets) >= 20:
            break

    n = len(valid_offsets)
    if n < 3:
        return {
            "status": "insufficient",
            "sample_size": n,
            "median_offset_ms": 0.0,
            "mean_offset_ms": 0.0,
            "iqr_ms": 0.0,
            "consistency_pct": 0,
            "recommended_delta_ms": 0,
            "headline": "Pas assez de runs pour calibrer l'offset",
            "instruction": "Joue au moins 3 maps complètes sur osu!lazer pour estimer ton décalage audio constant.",
        }

    sorted_offs = sorted(valid_offsets)
    med = round(_median(sorted_offs), 1)
    mean = round(sum(sorted_offs) / n, 1)
    q25 = _quantile(sorted_offs, 0.25)
    q75 = _quantile(sorted_offs, 0.75)
    iqr = round(q75 - q25, 1)

    early_cnt = sum(1 for o in valid_offsets if o <= -2.5)
    late_cnt = sum(1 for o in valid_offsets if o >= 2.5)
    same_side = early_cnt if med < 0 else late_cnt
    consistency_pct = int(round((same_side / n) * 100.0))

    if abs(med) < 5.0:
        return {
            "status": "calibrated",
            "sample_size": n,
            "median_offset_ms": med,
            "mean_offset_ms": mean,
            "iqr_ms": iqr,
            "consistency_pct": consistency_pct,
            "recommended_delta_ms": 0,
            "headline": f"Offset déjà bien calibré ({med:+.1f} ms)",
            "instruction": (
                f"Sur tes {n} dernières runs, ton décalage médian est de {med:+.1f} ms (dispersion {iqr:.1f} ms). "
                "Ne touche pas à l'Audio Offset global d'osu!lazer."
            ),
        }

    if consistency_pct < 65 or iqr > 18.0:
        return {
            "status": "inconsistent",
            "sample_size": n,
            "median_offset_ms": med,
            "mean_offset_ms": mean,
            "iqr_ms": iqr,
            "consistency_pct": consistency_pct,
            "recommended_delta_ms": 0,
            "headline": f"Décalage variable selon les maps ({med:+.1f} ms)",
            "instruction": (
                f"Ton offset varie beaucoup d'une map à l'autre (écart interquartile {iqr:.1f} ms, consistance {consistency_pct}%). "
                "Le biais vient plutôt du BPM/AR que d'un délai audio fixe : ajuste plutôt l'offset local par map dans osu!lazer."
            ),
        }

    delta = int(round(med))
    if delta < 0:
        return {
            "status": "adjust_negative",
            "sample_size": n,
            "median_offset_ms": med,
            "mean_offset_ms": mean,
            "iqr_ms": iqr,
            "consistency_pct": consistency_pct,
            "recommended_delta_ms": delta,
            "headline": f"Biais constant en avance ({med:+.1f} ms)",
            "instruction": (
                f"Tu cliques systématiquement trop tôt sur {consistency_pct}% de tes {n} dernières maps. "
                f"Dans osu!lazer → Paramètres → Audio → Audio Offset, décale de {delta} ms (ex. {delta} ms si tu es à 0) puis reteste sur 2–3 maps."
            ),
        }

    return {
        "status": "adjust_positive",
        "sample_size": n,
        "median_offset_ms": med,
        "mean_offset_ms": mean,
        "iqr_ms": iqr,
        "consistency_pct": consistency_pct,
        "recommended_delta_ms": delta,
        "headline": f"Biais constant en retard ({med:+.1f} ms)",
        "instruction": (
            f"Tu cliques systématiquement en retard sur {consistency_pct}% de tes {n} dernières maps. "
            f"Dans osu!lazer → Paramètres → Audio → Audio Offset, ajoute +{delta} ms (ex. +{delta} ms si tu es à 0) puis reteste sur 2–3 maps."
        ),
    }


def build_comfort_profile(
    all_runs: list[dict[str, Any]],
    include_simulation: bool = False,
) -> dict[str, Any]:
    """Construit le profil complet Zones de Confort (BPM/AR/CS/★) + Calibrage Offset."""
    runs = _filter_runs(all_runs, include_simulation=include_simulation)
    axes = {
        axis: _build_axis_buckets(runs, axis)
        for axis in ("bpm", "ar", "cs", "stars")
    }
    offset_cal = _compute_offset_calibration(runs)
    return {
        "run_count": len(runs),
        "axes": axes,
        "offset_calibration": offset_cal,
    }


# ==========================================================================
# 2. CHOKE LIST (« PRESQUE FC ») & EXERCICES TIRÉS DE TON HISTORIQUE
# ==========================================================================

def build_recommendations(
    all_runs: list[dict[str, Any]],
    played_maps: list[dict[str, Any]],
    include_simulation: bool = False,
) -> dict[str, Any]:
    """Identifie les maps Presque-FC (Choke List) et propose des maps déjà jouées ciblant les faiblesses."""
    runs = _filter_runs(all_runs, include_simulation=include_simulation)
    maps_pool = [
        m for m in played_maps
        if include_simulation or not str(m.get("title") or "").endswith("(Simulation)")
    ]
    if not maps_pool:
        maps_pool = list(played_maps)

    # --- Choke List : maps avec 1 à 4 misses (ou SB) sur le meilleur essai ---
    choke_candidates: list[dict[str, Any]] = []
    # Map (title, version) -> best run details (min miss+sb)
    by_map_runs: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for r in runs:
        meta = r.get("metadata") or {}
        key = (str(meta.get("title") or ""), str(meta.get("version") or ""))
        by_map_runs.setdefault(key, []).append(r)

    for m in maps_pool:
        key = (str(m.get("title") or ""), str(m.get("version") or ""))
        m_runs = by_map_runs.get(key) or []
        if not m_runs:
            continue
        # Meilleure tentative en termes de proximité FC (miss + sb)
        best_fc_run = min(
            m_runs,
            key=lambda r: (
                int((r.get("metadata") or {}).get("count_miss", 0) or 0)
                + int((r.get("metadata") or {}).get("slider_breaks", 0) or 0),
                -float((r.get("metadata") or {}).get("accuracy", 0.0) or 0.0),
            ),
        )
        bm = best_fc_run.get("metadata") or {}
        bs = best_fc_run.get("summary") or {}
        miss = int(bm.get("count_miss", 0) or 0)
        sb = int(bm.get("slider_breaks", 0) or 0)
        total_breaks = miss + sb
        acc = float(bm.get("accuracy", 0.0) or 0.0)

        if 1 <= total_breaks <= 4 and acc >= 84.0:
            choke_candidates.append(
                {
                    "title": m.get("title"),
                    "artist": m.get("artist"),
                    "version": m.get("version"),
                    "stars": round(float(bm.get("stars", 0.0) or 0.0), 2),
                    "bpm": round(float(bm.get("bpm_common", 0.0) or 0.0)),
                    "best_acc": round(acc, 2),
                    "best_ur": round(float(bs.get("global_ur", 0.0) or 0.0), 1),
                    "misses": miss,
                    "slider_breaks": sb,
                    "total_breaks": total_breaks,
                    "max_combo": int(bm.get("max_combo", 0) or 0),
                    "run_count": len(m_runs),
                    "best_run_id": best_fc_run.get("id"),
                    "rank": str(bm.get("rank") or ""),
                    "badge": f"{miss}m" + (f" · {sb}sb" if sb else ""),
                }
            )

    choke_candidates.sort(key=lambda c: (c["total_breaks"], -c["best_acc"], c["best_ur"]))
    choke_list = choke_candidates[:8]

    # --- Faiblesses récentes (10 dernières runs) -> Exercices sur TES maps ---
    recent = runs[:10]
    targeted_drills: list[dict[str, Any]] = []
    weaknesses_summary: list[str] = []

    if recent:
        avg_skills = {
            sk: round(
                sum(float((r.get("skill_scores") or {}).get(sk, 0.0) or 0.0) for r in recent) / len(recent),
                1,
            )
            for sk in ("aim", "tapping", "reading", "stamina")
        }
        sorted_skills = sorted(avg_skills.items(), key=lambda kv: kv[1])
        weak_order = [sk for sk, _ in sorted_skills[:3]]

        used_keys: set[tuple[str, str]] = set()
        # Index des runs les plus récentes par map pour évaluer patterns
        map_latest: list[tuple[tuple[str, str], dict[str, Any]]] = []
        for k, m_runs in by_map_runs.items():
            # Prend la run la plus récente de chaque map
            m_runs_sorted = sorted(m_runs, key=lambda r: int(r.get("id", 0) or 0), reverse=True)
            map_latest.append((k, m_runs_sorted[0]))

        for sk in weak_order:
            best_pick: Optional[tuple[float, tuple[str, str], dict[str, Any], str, str]] = None
            for k, r in map_latest:
                if k in used_keys:
                    continue
                meta = r.get("metadata") or {}
                summ = r.get("summary") or {}
                pats = r.get("pattern_breakdown") or {}
                acc = float(meta.get("accuracy", 0.0) or 0.0)
                ur = float(summ.get("global_ur", 0.0) or 0.0)
                sr = float(meta.get("stars", 0.0) or 0.0)
                bpm = round(float(meta.get("bpm_common", 0.0) or 0.0))
                ar = float(meta.get("ar", 0.0) or 0.0)

                if sk == "aim":
                    jp = pats.get("jump") or {}
                    jn = int(jp.get("total_notes", 0) or 0)
                    jrate = float(jp.get("success_rate_pct", 100.0) or 100.0)
                    if jn >= 20 and jrate < 96.0:
                        score = (100.0 - jrate) + min(20.0, jn * 0.06)
                        reason = f"Jumps à {jrate:.0f}% ({jn} notes) sur ton dernier essai — vise un snap propre au centre."
                        goal = f"Passer > {min(96, int(jrate + 5))}% sur les jumps"
                        if best_pick is None or score > best_pick[0]:
                            best_pick = (score, k, r, reason, goal)

                elif sk == "tapping":
                    bp = pats.get("burst_stream") or {}
                    bn = int(bp.get("total_notes", 0) or 0)
                    brate = float(bp.get("success_rate_pct", 100.0) or 100.0)
                    if ur > 0 and (bn >= 10 or ur >= 135.0):
                        score = (ur / 6.0) + (max(0.0, 95.0 - brate) * 0.8 if bn >= 10 else 0.0)
                        reason = (
                            f"UR {ur:.0f} ({bpm} BPM"
                            + (f", bursts {brate:.0f}%" if bn >= 10 else "")
                            + ") — idéale en mod HT 0.90x puis 1.0x sur osu!lazer pour stabiliser ton rythme."
                        )
                        goal = f"Descendre sous {max(105, int(ur - 18))} UR"
                        if best_pick is None or score > best_pick[0]:
                            best_pick = (score, k, r, reason, goal)

                elif sk == "reading":
                    rp = pats.get("reading") or {}
                    rn = int(rp.get("total_notes", 0) or 0)
                    rrate = float(rp.get("success_rate_pct", 100.0) or 100.0)
                    if ar >= 9.0 or rn >= 10:
                        score = (ar * 4.0) + max(0.0, 95.0 - rrate) + max(0.0, 95.0 - acc)
                        reason = f"AR {ar:.1f} ({sr:.2f}★, {acc:.1f}% Acc) — parfaite pour habituer ton œil sans forcer la vitesse."
                        goal = f"Viser > {min(97.0, acc + 2.5):.1f}% Acc en lisant calmement"
                        if best_pick is None or score > best_pick[0]:
                            best_pick = (score, k, r, reason, goal)

                elif sk == "stamina":
                    drift = float(summ.get("drift_ms", 0.0) or 0.0)
                    notes = int(meta.get("count_300", 0) or 0) + int(meta.get("count_100", 0) or 0) + int(meta.get("count_50", 0) or 0) + int(meta.get("count_miss", 0) or 0)
                    if notes >= 180 or drift >= 4.0:
                        score = (notes / 30.0) + max(0.0, drift) * 2.0 + (bpm / 35.0)
                        reason = f"{notes} notes à {bpm} BPM (dérive {drift:+.0f} ms) — bon test d'endurance pour tenir le dernier tiers."
                        goal = "Tenir un offset stable sur le dernier tiers"
                        if best_pick is None or score > best_pick[0]:
                            best_pick = (score, k, r, reason, goal)

            if best_pick:
                _, k_pick, r_pick, reason, goal_txt = best_pick
                used_keys.add(k_pick)
                meta = r_pick.get("metadata") or {}
                summ = r_pick.get("summary") or {}
                sk_labels = {"aim": "Aim / Jumps", "tapping": "Tapping / UR", "reading": "Reading / AR", "stamina": "Stamina"}
                weaknesses_summary.append(f"{sk_labels[sk]} ({avg_skills[sk]:.0f}/100)")
                targeted_drills.append(
                    {
                        "skill": sk,
                        "skill_label": sk_labels[sk],
                        "skill_avg": avg_skills[sk],
                        "title": meta.get("title"),
                        "artist": meta.get("artist"),
                        "version": meta.get("version"),
                        "stars": round(float(meta.get("stars", 0.0) or 0.0), 2),
                        "bpm": round(float(meta.get("bpm_common", 0.0) or 0.0)),
                        "last_acc": round(float(meta.get("accuracy", 0.0) or 0.0), 2),
                        "last_ur": round(float(summ.get("global_ur", 0.0) or 0.0), 1),
                        "run_id": r_pick.get("id"),
                        "reason": reason,
                        "target_hint": goal_txt,
                    }
                )

    return {
        "choke_list": choke_list,
        "targeted_drills": targeted_drills,
        "weaknesses_summary": weaknesses_summary,
    }


# ==========================================================================
# 3. OBJECTIFS DE SESSION SUIVIS EN DIRECT
# ==========================================================================

def _load_raw_goals() -> list[dict[str, Any]]:
    if not GOALS_PATH.is_file():
        return []
    try:
        data = json.loads(GOALS_PATH.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [g for g in data if isinstance(g, dict)]
    except Exception:
        pass
    return []


def _save_raw_goals(goals: list[dict[str, Any]]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    GOALS_PATH.write_text(json.dumps(goals, ensure_ascii=False, indent=2), encoding="utf-8")


def generate_smart_goals(
    all_runs: list[dict[str, Any]],
    include_simulation: bool = False,
) -> list[dict[str, Any]]:
    """Génère 3 objectifs réalistes et motivants calibrés sur tes runs récentes."""
    runs = _filter_runs(all_runs, include_simulation=include_simulation)
    recent = runs[:12]

    urs = [
        float((r.get("summary") or {}).get("global_ur", 0.0) or 0.0)
        for r in recent
        if float((r.get("summary") or {}).get("global_ur", 0.0) or 0.0) > 0
    ]
    accs = [float((r.get("metadata") or {}).get("accuracy", 0.0) or 0.0) for r in recent]
    misses = [int((r.get("metadata") or {}).get("count_miss", 0) or 0) for r in recent]

    avg_ur = (sum(urs) / len(urs)) if urs else 160.0
    avg_acc = (sum(accs) / len(accs)) if accs else 91.0
    avg_miss = (sum(misses) / len(misses)) if misses else 5.0

    target_ur = max(85, int(round((avg_ur - 12.0) / 5.0) * 5))
    target_acc = min(99.0, round(max(88.0, avg_acc + 1.5), 1))
    target_miss = max(0, min(4, int(round(avg_miss * 0.5))))

    now_iso = datetime.now(timezone.utc).isoformat()
    goals = [
        {
            "id": uuid.uuid4().hex[:8],
            "type": "ur_under",
            "title": f"Passer sous {target_ur} UR",
            "threshold": float(target_ur),
            "target_count": 2,
            "created_at": now_iso,
            "auto": True,
        },
        {
            "id": uuid.uuid4().hex[:8],
            "type": "acc_over",
            "title": f"Dépasser {target_acc:.1f}% d'Accuracy",
            "threshold": float(target_acc),
            "target_count": 2,
            "created_at": now_iso,
            "auto": True,
        },
        {
            "id": uuid.uuid4().hex[:8],
            "type": "max_misses",
            "title": f"Finir avec ≤ {target_miss} miss" if target_miss > 0 else "Faire un Full Combo (0 miss)",
            "threshold": float(target_miss),
            "target_count": 1 if target_miss == 0 else 2,
            "created_at": now_iso,
            "auto": True,
        },
    ]
    _save_raw_goals(goals)
    return goals


def add_custom_goal(
    goal_type: str,
    threshold: float,
    target_count: int = 1,
    custom_title: str = "",
) -> dict[str, Any]:
    allowed = {"ur_under", "acc_over", "max_misses", "no_sliderbreak", "runs_count"}
    gtype = goal_type if goal_type in allowed else "acc_over"
    tcount = max(1, min(20, int(target_count or 1)))
    thresh = float(threshold or 0.0)

    if not custom_title.strip():
        if gtype == "ur_under":
            custom_title = f"Passer sous {int(round(thresh))} UR"
        elif gtype == "acc_over":
            custom_title = f"Dépasser {thresh:.1f}% d'Accuracy"
        elif gtype == "max_misses":
            custom_title = "Faire un FC (0 miss)" if thresh <= 0 else f"Finir avec ≤ {int(round(thresh))} miss"
        elif gtype == "no_sliderbreak":
            custom_title = "Finir sans sliderbreak (0 SB)"
        else:
            custom_title = f"Compléter {tcount} map(s) dans la session"

    goal = {
        "id": uuid.uuid4().hex[:8],
        "type": gtype,
        "title": custom_title.strip()[:80],
        "threshold": thresh,
        "target_count": tcount,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "auto": False,
    }
    goals = _load_raw_goals()
    goals.append(goal)
    _save_raw_goals(goals[-12:])
    return goal


def delete_goal(goal_id: str) -> bool:
    goals = _load_raw_goals()
    new_goals = [g for g in goals if str(g.get("id")) != str(goal_id)]
    if len(new_goals) == len(goals):
        return False
    _save_raw_goals(new_goals)
    return True


def evaluate_session_goals(
    all_runs: list[dict[str, Any]],
    session_index: int = 0,
    include_simulation: bool = False,
) -> dict[str, Any]:
    """Évalue chaque objectif actif sur la session sélectionnée (ou la dernière session)."""
    goals = _load_raw_goals()
    if not goals:
        goals = generate_smart_goals(all_runs, include_simulation=include_simulation)

    filtered = _filter_runs(all_runs, include_simulation=include_simulation)
    sessions = group_runs_into_sessions(filtered)
    session_runs: list[dict[str, Any]] = []
    session_label = "Session en cours"
    if sessions:
        idx = max(0, min(session_index, len(sessions) - 1))
        session_runs = sessions[idx]["runs"]
        session_label = sessions[idx]["label"]

    evaluated: list[dict[str, Any]] = []
    completed_count = 0

    for g in goals:
        gtype = str(g.get("type") or "acc_over")
        thresh = float(g.get("threshold", 0.0) or 0.0)
        target = max(1, int(g.get("target_count", 1) or 1))
        matched_titles: list[str] = []

        for r in session_runs:
            meta = r.get("metadata") or {}
            summ = r.get("summary") or {}
            ur = float(summ.get("global_ur", 0.0) or 0.0)
            acc = float(meta.get("accuracy", 0.0) or 0.0)
            miss = int(meta.get("count_miss", 0) or 0)
            sb = int(meta.get("slider_breaks", 0) or 0)
            ok = False
            if gtype == "ur_under":
                ok = ur > 0.0 and ur <= thresh
            elif gtype == "acc_over":
                ok = acc >= thresh
            elif gtype == "max_misses":
                ok = (miss + sb) <= int(round(thresh))
            elif gtype == "no_sliderbreak":
                ok = sb == 0
            elif gtype == "runs_count":
                ok = True
            if ok:
                matched_titles.append(str(meta.get("title") or "Map"))

        progress = len(matched_titles)
        done = progress >= target
        if done:
            completed_count += 1
        pct = round(min(100.0, (progress / float(target)) * 100.0), 1)
        evaluated.append(
            {
                **g,
                "progress": progress,
                "target_count": target,
                "pct": pct,
                "completed": done,
                "matched_maps": matched_titles[:5],
            }
        )

    return {
        "session_label": session_label,
        "session_run_count": len(session_runs),
        "completed_count": completed_count,
        "total_count": len(evaluated),
        "goals": evaluated,
    }
