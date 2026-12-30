"""Couche optionnelle de Coach IA (Ollama local, Gemini API ou OpenAI-compatible) avec distillation compacte."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from collections import Counter
from typing import Any, Optional

import httpx

from .analyzer import _analyze_timeline_dynamics, populate_local_coaching
from .config import DATA_DIR

logger = logging.getLogger("osucoach.ai")

SETTINGS_PATH = DATA_DIR / "coach_settings.json"

DEFAULT_PLAYER_PROFILE: dict[str, Any] = {
    "tapping_style": "auto",  # "auto" | "singletap_k1" | "singletap_k2" | "hybrid" | "alternate"
    "input_device": "tablet",  # "tablet" | "mouse" | "touch"
    "main_goal": "balanced",  # "balanced" | "fc" | "accuracy" | "speed" | "stamina"
}

DEFAULT_SETTINGS: dict[str, Any] = {
    "provider": "local",  # "local" | "ollama" | "gemini" | "openai"
    "model": "llama3.2",
    "base_url": "http://127.0.0.1:11434",
    "api_key": "",
    "auto_enhance_runs": False,
    "player_profile": dict(DEFAULT_PLAYER_PROFILE),
}

# Nettoyage automatique si un LLM recrache des noms de clés JSON brutes ou outils inventés
_JARGON_REPLACEMENTS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bcenter_aim_pct\b", re.I), "distance moyenne au centre du cercle"),
    (re.compile(r"\bedge_hits_pct\b", re.I), "part de clics au bord du cercle"),
    (re.compile(r"\btap_aim_sync_ms\b", re.I), "synchronisation aim/clic"),
    (re.compile(r"\bc100_near_300_pct\b", re.I), "part de 100 à la limite du 300"),
    (re.compile(r"\bc100_deep_pct\b", re.I), "part de 100 profonds"),
    (re.compile(r"\bvs_recent\b", re.I), "par rapport à ta moyenne récente"),
    (re.compile(r"\bavg_excess_px\b", re.I), "dépassement moyen hors du bord"),
    (re.compile(r"\bearly_sync_late_pct\b", re.I), "répartition tôt/centré/tard"),
    (re.compile(r"\bthirds_err_pct\b", re.I), "taux d'erreur par tiers de map"),
    (re.compile(r"\breading_skill\b|\breading skill\b", re.I), "score de Reading"),
    (re.compile(r"\baim_skill\b|\baim skill\b", re.I), "score d'Aim"),
    (re.compile(r"\btapping_skill\b|\btapping skill\b", re.I), "score de Tapping"),
    (re.compile(r"\bstamina_skill\b|\bstamina skill\b", re.I), "score de Stamina"),
    (re.compile(r"\bMaperfect\b|\bFunOrange\s+osu!\s+trainer\b", re.I), "le réglage de vitesse intégré d'osu!lazer (mod HT/DT)"),
]


def _clean_ai_jargon(text: str) -> str:
    cleaned = str(text or "").strip()
    for pat, repl in _JARGON_REPLACEMENTS:
        cleaned = pat.sub(repl, cleaned)
    return cleaned


def _effective_tapping_style(detected_style: str, cfg: Optional[dict[str, Any]] = None) -> str:
    c = cfg or load_ai_settings()
    prof = c.get("player_profile") or {}
    pref = str(prof.get("tapping_style") or "auto").lower()
    if pref in ("singletap_k1", "singletap_k2"):
        return "singletap"
    if pref == "hybrid":
        return "hybrid"
    if pref == "alternate":
        return "alternate"
    return detected_style or "alternate"


def _compact_player_profile(cfg: Optional[dict[str, Any]] = None) -> dict[str, str]:
    c = cfg or load_ai_settings()
    prof = c.get("player_profile") or {}
    style_map = {
        "auto": "auto",
        "singletap_k1": "singletap(K1)",
        "singletap_k2": "singletap(K2)",
        "hybrid": "hybrid",
        "alternate": "full-alt",
    }
    dev_map = {"tablet": "tablette", "mouse": "souris", "touch": "tactile"}
    goal_map = {
        "balanced": "progression équilibrée",
        "fc": "réussir plus de FC / régularité",
        "accuracy": "améliorer l'accuracy / UR",
        "speed": "monter en vitesse / BPM",
        "stamina": "améliorer la stamina / fin de map",
    }
    return {
        "style_pref": style_map.get(str(prof.get("tapping_style") or "auto"), "auto"),
        "device": dev_map.get(str(prof.get("input_device") or "tablet"), "tablette"),
        "goal": goal_map.get(str(prof.get("main_goal") or "balanced"), "progression équilibrée"),
    }

# Expressions typiques d'un faux conseil critiquant le single-tap
_SINGLETAP_BOGUS_RE = re.compile(
    r"(imbalance|déséquilibre|desequilibre|asymétri|asymetri|rééquilibr|reequilibr|"
    r"utilisation des touches|usage des doigts|utilisation de tes doigts|diversifier ton tapping|"
    r"alterner davantage|apprends à alterner|apprends a alterner|full.?alt|force.*alternance|"
    r"solliciter davantage k2|impliquer k2|repose à \d+.*sur k1|singletap exclusif)",
    re.IGNORECASE,
)


def is_bogus_singletap_advice(item: dict[str, Any]) -> bool:
    """Détecte un conseil qui reproche à tort au joueur de jouer en single-tap."""
    blob = " ".join(
        str(item.get(k) or "")
        for k in ("category", "headline", "metric_badge", "recommendation", "detail")
    )
    return bool(_SINGLETAP_BOGUS_RE.search(blob))


def normalize_coaching_items(
    items: list[dict[str, Any]],
    *,
    is_action_plan: bool,
    tapping_style: str = "alternate",
    fallback_items: Optional[list[dict[str, Any]]] = None,
    max_items: int = 5,
) -> list[dict[str, Any]]:
    """Normalise les champs texte (detail/recommendation) et filtre les faux conseils single-tap."""
    cleaned: list[dict[str, Any]] = []
    seen_headlines: set[str] = set()

    for raw in items:
        if not isinstance(raw, dict):
            continue
        item = dict(raw)
        if tapping_style != "alternate" and is_bogus_singletap_advice(item):
            continue

        body = _clean_ai_jargon(str(item.get("recommendation") or item.get("detail") or ""))
        if not body:
            continue

        if is_action_plan:
            item["recommendation"] = body
        else:
            item["detail"] = body

        hl = _clean_ai_jargon(str(item.get("headline") or ""))
        if not hl or hl.lower() in seen_headlines:
            continue
        item["headline"] = hl
        seen_headlines.add(hl.lower())

        item["metric_badge"] = _clean_ai_jargon(str(item.get("metric_badge") or ""))
        item.setdefault("category", "Analyse")
        cleaned.append(item)
        if len(cleaned) >= max_items:
            break

    # Complète avec des conseils locaux pertinents si des items ont été filtrés ou manquent
    if fallback_items and len(cleaned) < min(4, max_items):
        existing_cats = {str(x.get("category") or "").lower() for x in cleaned}
        for fb in fallback_items:
            if not isinstance(fb, dict):
                continue
            cat_low = str(fb.get("category") or "").lower()
            hl_low = str(fb.get("headline") or "").lower()
            if cat_low in existing_cats or hl_low in seen_headlines:
                continue
            cleaned.append(dict(fb))
            existing_cats.add(cat_low)
            seen_headlines.add(hl_low)
            if len(cleaned) >= min(4, max_items):
                break

    if is_action_plan:
        for i, item in enumerate(cleaned):
            item["priority"] = i + 1
    return cleaned[:max_items]


def sanitize_cached_ai_report(report: dict[str, Any]) -> dict[str, Any]:
    """Corrige à la volée les anciens rapports IA (champs manquants, jargon brut ou faux conseils single-tap)."""
    detected = str((report.get("finger_symmetry") or {}).get("tapping_style") or "alternate")
    style = _effective_tapping_style(detected)
    if style != "alternate" and isinstance(report.get("finger_symmetry"), dict):
        report["finger_symmetry"]["imbalance_pct"] = 0.0
        report["finger_symmetry"]["weakest_finger"] = None

    if report.get("coach_summary"):
        report["coach_summary"] = _clean_ai_jargon(str(report["coach_summary"]))

    local_copy = populate_local_coaching(json.loads(json.dumps(report)))
    if isinstance(report.get("strengths"), list):
        report["strengths"] = normalize_coaching_items(
            report["strengths"],
            is_action_plan=False,
            tapping_style=style,
            fallback_items=local_copy.get("strengths") or [],
            max_items=5,
        )
    if isinstance(report.get("action_plan"), list):
        report["action_plan"] = normalize_coaching_items(
            report["action_plan"],
            is_action_plan=True,
            tapping_style=style,
            fallback_items=local_copy.get("action_plan") or [],
            max_items=5,
        )
    return report


# ==========================================================================
# DISTILLATION COMPACTE DE LA TÉLÉMÉTRIE (HAUT SIGNAL / BAS TOKENS)
# ==========================================================================

def _fmt_mmss(sec: float) -> str:
    s = max(0, int(round(sec)))
    return f"{s // 60}:{s % 60:02d}"


def _quantile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    pos = max(0.0, min(len(sorted_vals) - 1, q * (len(sorted_vals) - 1)))
    lo = int(pos)
    hi = min(len(sorted_vals) - 1, lo + 1)
    frac = pos - lo
    return round(sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * frac, 1)


def _extract_hit_distribution(timeline_points: list[dict[str, Any]], hw_300: float) -> dict[str, Any]:
    """Calcule quantiles (p10/p50/p90) et part de 100 limites vs profonds (~40 tokens)."""
    offs = sorted(float(p["off"]) for p in timeline_points if p.get("off") is not None)
    if len(offs) < 10:
        return {}

    n = len(offs)
    early_pct = round((sum(1 for o in offs if o < -5.0) / n) * 100.0)
    late_pct = round((sum(1 for o in offs if o > 5.0) / n) * 100.0)
    sync_pct = max(0, 100 - early_pct - late_pct)

    c100_offs = [abs(float(p["off"])) for p in timeline_points if p.get("j") == "100" and p.get("off") is not None]
    out: dict[str, Any] = {
        "p10": _quantile(offs, 0.10),
        "p50": _quantile(offs, 0.50),
        "p90": _quantile(offs, 0.90),
        "early_sync_late_pct": f"{early_pct}/{sync_pct}/{late_pct}",
    }
    if len(c100_offs) >= 4:
        near = sum(1 for a in c100_offs if a <= hw_300 + 12.0)
        deep = sum(1 for a in c100_offs if a >= hw_300 + 25.0)
        out["c100_near_300_pct"] = round((near / len(c100_offs)) * 100.0)
        out["c100_deep_pct"] = round((deep / len(c100_offs)) * 100.0)
    return out


def _extract_error_hotspots(timeline_points: list[dict[str, Any]], window_sec: float = 8.0, max_spots: int = 4) -> list[str]:
    """Identifie les 3-4 fenêtres temporelles de 8s où le joueur perd le plus de points (~80 tokens)."""
    errs = [p for p in timeline_points if p.get("j") in ("100", "50", "miss", "sliderbreak")]
    if len(errs) < 3:
        return []

    min_t = float(timeline_points[0].get("t", 0.0) or 0.0)
    scored: list[tuple[float, float, float, list[dict[str, Any]]]] = []
    n = len(errs)

    for i in range(n):
        t_start = float(errs[i].get("t", 0.0) or 0.0)
        t_end = t_start + window_sec
        grp: list[dict[str, Any]] = []
        j = i
        while j < n and float(errs[j].get("t", 0.0) or 0.0) <= t_end:
            grp.append(errs[j])
            j += 1
        misses = sum(1 for x in grp if x.get("j") in ("miss", "sliderbreak"))
        c50 = sum(1 for x in grp if x.get("j") == "50")
        c100 = sum(1 for x in grp if x.get("j") == "100")
        if len(grp) < 3 and misses < 2:
            continue
        severity = misses * 3.2 + c50 * 2.0 + c100 * 1.0
        actual_end = float(grp[-1].get("t", t_start) or t_start)
        scored.append((severity, t_start, max(t_start + 1.0, actual_end), grp))

    scored.sort(key=lambda x: x[0], reverse=True)
    chosen: list[tuple[float, float, list[dict[str, Any]]]] = []
    for _, ts, te, grp in scored:
        if any(not (te < cs - 1.5 or ts > ce + 1.5) for cs, ce, _ in chosen):
            continue
        chosen.append((ts, te, grp))
        if len(chosen) >= max_spots:
            break

    chosen.sort(key=lambda x: x[0])
    formatted: list[str] = []
    for ts, te, grp in chosen:
        rel_s = max(0.0, ts - min_t)
        rel_e = max(rel_s + 1.0, te - min_t)
        misses = sum(1 for x in grp if x.get("j") == "miss")
        sbs = sum(1 for x in grp if x.get("j") == "sliderbreak")
        c50 = sum(1 for x in grp if x.get("j") == "50")
        c100 = sum(1 for x in grp if x.get("j") == "100")
        dom_pat = Counter(str(x.get("p") or "normal") for x in grp).most_common(1)[0][0]
        offs = [float(x["off"]) for x in grp if x.get("off") is not None]
        off_txt = f" off{sum(offs)/len(offs):+.0f}ms" if offs else ""

        parts: list[str] = []
        if misses:
            parts.append(f"{misses}m")
        if sbs:
            parts.append(f"{sbs}sb")
        if c50:
            parts.append(f"{c50}x50")
        if c100:
            parts.append(f"{c100}x100")
        formatted.append(f"{_fmt_mmss(rel_s)}-{_fmt_mmss(rel_e)}:{'+'.join(parts)}({dom_pat}{off_txt})")
    return formatted


def _extract_compact_misses(mech: dict[str, Any], timeline_points: list[dict[str, Any]], max_misses: int = 10) -> list[str]:
    """Condense miss_details avec horodatage et dépassement réel hors bord du cercle (~85 tokens)."""
    details = mech.get("miss_details") or []
    if not details:
        return []
    cr = float(mech.get("circle_radius_px", 36.0) or 36.0)
    t0_ms = (float(timeline_points[0].get("t", 0.0) or 0.0) * 1000.0) if timeline_points else 0.0

    # Échantillonnage régulier si > max_misses pour couvrir toute la map
    if len(details) > max_misses:
        step = len(details) / max_misses
        picked = [details[int(i * step)] for i in range(max_misses)]
    else:
        picked = details

    out: list[str] = []
    for m in picked:
        t_ms = float(m.get("time_ms", 0.0) or 0.0)
        rel_s = max(0.0, (t_ms - t0_ms) / 1000.0) if t_ms >= t0_ms else (t_ms / 1000.0)
        pat = str(m.get("pattern") or "?")
        sub = str(m.get("sub_cause") or m.get("cause") or "?")
        dist = m.get("dist_px")
        off = m.get("offset_ms")
        extra = ""
        if dist is not None:
            excess = max(0.0, float(dist) - cr)
            extra = f" +{excess:.0f}px_bord"
        elif off is not None:
            extra = f" {float(off):+.0f}ms"
        out.append(f"{_fmt_mmss(rel_s)} {pat} {sub}{extra}")
    return out


def build_ai_run_digest(
    report: dict[str, Any],
    recent_baseline: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Construit un condensé télémétrique chirurgical et ultra-économe en tokens (~700-950 tokens)."""
    meta = report.get("metadata") or {}
    summary = report.get("summary") or {}
    patterns = report.get("pattern_breakdown") or {}
    stream_segs = report.get("stream_segments") or {}
    mech = report.get("mechanical_diagnosis") or {}
    fingers = report.get("finger_symmetry") or {}
    timeline_pts = report.get("timeline_points") or []
    hw_300 = float(summary.get("hit_window_300_ms", 35.0) or 35.0)

    map_info: dict[str, Any] = {
        "title": meta.get("title"),
        "diff": meta.get("version"),
        "mods": meta.get("mods") or "NM",
        "sr": round(float(meta.get("stars", 0.0) or 0.0), 2),
        "ar": round(float(meta.get("ar", 0.0) or 0.0), 1),
        "cs": round(float(meta.get("cs", 0.0) or 0.0), 1),
        "od": round(float(meta.get("od", 0.0) or 0.0), 1),
        "bpm": round(float(meta.get("bpm_common", 0.0) or 0.0)),
        "hw300": round(hw_300, 1),
    }
    if float(meta.get("stars_aim", 0.0) or 0.0) > 0:
        map_info["sr_aim"] = round(float(meta["stars_aim"]), 2)
    if float(meta.get("stars_speed", 0.0) or 0.0) > 0:
        map_info["sr_spd"] = round(float(meta["stars_speed"]), 2)

    res_info: dict[str, Any] = {
        "acc": round(float(meta.get("accuracy", 0.0) or 0.0), 2),
        "rank": meta.get("rank") or "",
        "combo": int(meta.get("max_combo", 0) or 0),
        "hits": f"{meta.get('count_300',0)}/{meta.get('count_100',0)}/{meta.get('count_50',0)}/{meta.get('count_miss',0)}",
        "sb": int(meta.get("slider_breaks", 0) or 0),
        "ur": round(float(summary.get("global_ur", 0.0) or 0.0), 1),
        "off": round(float(summary.get("mean_offset_ms", 0.0) or 0.0), 1),
        "drift": summary.get("drift_label") or "STABLE",
    }
    tot_sl = int(meta.get("total_sliders", 0) or 0)
    if tot_sl > 0:
        res_info["sl_ends"] = f"{int(meta.get('slider_end_hits', 0) or 0)}/{tot_sl}"
    pp_cur = float(meta.get("pp_current", 0.0) or 0.0)
    if pp_cur > 0:
        pp_fc = float(meta.get("pp_fc", 0.0) or 0.0)
        res_info["pp"] = f"{round(pp_cur)}/{round(pp_fc)}" if pp_fc > 0 else round(pp_cur)

    # Patterns actifs uniquement, format condensé
    pat_compact: dict[str, str] = {}
    for k in ("jump", "burst_stream", "slider", "reading", "normal"):
        p = patterns.get(k)
        if not isinstance(p, dict):
            continue
        tot = int(p.get("total_notes", 0) or 0)
        err = int(p.get("errors", 0) or 0)
        if tot == 0 and err == 0:
            continue
        sr_p = float(p.get("success_rate_pct", 100.0) or 100.0)
        share = float(p.get("error_share_pct", 0.0) or 0.0)
        off_p = float(p.get("mean_offset_ms", 0.0) or 0.0)
        eoff_p = float(p.get("error_mean_offset_ms", 0.0) or 0.0)
        ur_p = float(p.get("ur", 0.0) or 0.0)
        pat_compact[k] = (
            f"{tot}n {sr_p:.0f}%ok {err}err({share:.0f}%) "
            f"[{p.get('c100',0)}x100/{p.get('c50',0)}x50/{p.get('miss',0)}m] "
            f"off{off_p:+.0f}ms eoff{eoff_p:+.0f}ms ur{ur_p:.0f}"
        )

    # Streams entrée / milieu / sortie condensé
    streams_compact: dict[str, str] = {}
    for sk in ("entry", "middle", "exit"):
        s = stream_segs.get(sk)
        if isinstance(s, dict) and (s.get("total", 0) or s.get("errors", 0)):
            streams_compact[sk] = (
                f"{s.get('errors',0)}err({s.get('share_of_stream_errors_pct',0):.0f}%) "
                f"off{float(s.get('mean_offset_ms',0.0) or 0.0):+.0f}ms"
            )

    mech_compact: dict[str, Any] = {
        "mode": "geo" if mech.get("cursor_telemetry_mode") == "geometric" else "inf",
        "cr_px": mech.get("circle_radius_px", 36.0),
        "aim_m": int(mech.get("aim_misses", 0) or 0),
        "tap_m": int(mech.get("tapping_misses", 0) or 0),
        "nl_m": int(mech.get("notelock_misses", 0) or 0),
        "dir": f"under:{mech.get('under_aim',0)}/over:{mech.get('over_aim',0)}/lat:{mech.get('off_axis',0)}",
        "avg_excess_px": round(float(mech.get("avg_aim_overshoot_px", 0.0) or 0.0), 1),
        "early_vs_late_100": f"{mech.get('tapping_early_errors',0)}/{mech.get('tapping_late_errors',0)}",
    }
    if mech.get("avg_hit_aim_pct") is not None:
        mech_compact["center_aim_pct"] = mech["avg_hit_aim_pct"]
        mech_compact["edge_hits_pct"] = mech.get("edge_hits_pct", 0.0)
    if mech.get("tap_aim_sync_ms") is not None:
        mech_compact["tap_aim_sync_ms"] = mech["tap_aim_sync_ms"]

    tapping_style = _effective_tapping_style(str(fingers.get("tapping_style") or "alternate"))
    k1 = fingers.get("k1") or {}
    k2 = fingers.get("k2") or {}
    if tapping_style != "alternate":
        dom = k1 if float(k1.get("press_share_pct", 50.0)) >= 50.0 else k2
        sec = k2 if dom is k1 else k1
        dom_hold = float(dom.get("avg_hold_ms", 0.0) or 0.0)
        hold_txt = f" hold{dom_hold:.0f}ms" if dom_hold > 0 else ""
        tap_compact: dict[str, Any] = {
            "style": tapping_style,
            "main": f"{dom.get('label','K1')} {dom.get('presses',0)}p ur{dom.get('ur',0):.0f} off{float(dom.get('mean_offset_ms',0) or 0):+.1f}ms{hold_txt}",
            "burst_support": f"{sec.get('label','K2')} {sec.get('presses',0)}p",
        }
    else:
        k1_h = f" hold{float(k1.get('avg_hold_ms',0) or 0):.0f}ms" if float(k1.get("avg_hold_ms", 0) or 0) > 0 else ""
        k2_h = f" hold{float(k2.get('avg_hold_ms',0) or 0):.0f}ms" if float(k2.get("avg_hold_ms", 0) or 0) > 0 else ""
        tap_compact = {
            "style": "alternate",
            "k1": f"{k1.get('press_share_pct',50):.0f}% err{k1.get('error_share_pct',50):.0f}% ur{k1.get('ur',0):.0f} drift{float(k1.get('stream_late_drift_ms',0) or 0):+.0f}ms{k1_h}",
            "k2": f"{k2.get('press_share_pct',50):.0f}% err{k2.get('error_share_pct',50):.0f}% ur{k2.get('ur',0):.0f} drift{float(k2.get('stream_late_drift_ms',0) or 0):+.0f}ms{k2_h}",
            "weak": fingers.get("weakest_finger"),
        }

    dyn = _analyze_timeline_dynamics(timeline_pts)
    pace_compact: dict[str, Any] = {}
    if dyn.get("has_data"):
        pace_compact = {
            "thirds_err_pct": f"{dyn['early_err_rate']:.0f}/{dyn['mid_err_rate']:.0f}/{dyn['late_err_rate']:.0f}",
            "thirds_miss": f"{dyn['early_misses']}/{dyn['mid_misses']}/{dyn['late_misses']}",
            "late_off_shift_ms": dyn["late_offset_shift"],
            "miss_clusters": dyn["miss_clusters"],
            "max_miss_chain": dyn["max_miss_chain"],
        }

    digest: dict[str, Any] = {
        "player": _compact_player_profile(),
        "map": map_info,
        "res": res_info,
        "skills": report.get("skill_scores") or {},
        "pat": pat_compact,
        "mech": mech_compact,
        "tap": tap_compact,
    }
    pf = report.get("playfield_analysis") or {}
    if pf.get("has_spatial_data"):
        spatial: dict[str, Any] = {}
        wz = pf.get("weakest_zone")
        if isinstance(wz, dict):
            spatial["weak_zone"] = f"{wz.get('label')} ({wz.get('error_rate_pct')}% err, {wz.get('misses')}m)"
        wd = pf.get("weakest_direction")
        if isinstance(wd, dict):
            spatial["weak_jump_dir"] = f"{wd.get('dir')} ({wd.get('error_rate_pct')}% err, {wd.get('misses')}m)"
        if spatial:
            digest["spatial"] = spatial
    if streams_compact:
        digest["streams"] = streams_compact
    if pace_compact:
        digest["pace"] = pace_compact

    dist = _extract_hit_distribution(timeline_pts, hw_300)
    if dist:
        digest["dist"] = dist

    hotspots = _extract_error_hotspots(timeline_pts)
    if hotspots:
        digest["hotspots"] = hotspots

    compact_misses = _extract_compact_misses(mech, timeline_pts)
    if compact_misses:
        digest["misses"] = compact_misses

    if recent_baseline and int(recent_baseline.get("count", 0) or 0) >= 2:
        vs: dict[str, Any] = {
            "n": recent_baseline["count"],
            "acc": recent_baseline.get("avg_acc"),
            "ur": recent_baseline.get("avg_ur"),
        }
        if recent_baseline.get("avg_stars"):
            vs["sr"] = recent_baseline["avg_stars"]
        if recent_baseline.get("avg_misses") is not None:
            vs["miss"] = recent_baseline["avg_misses"]
        if recent_baseline.get("avg_skills"):
            vs["skills"] = recent_baseline["avg_skills"]
        digest["vs_recent"] = vs

    return digest


def build_ai_session_digest(recap: dict[str, Any]) -> dict[str, Any]:
    """Condensé compact et riche d'une session complète (~550-750 tokens)."""
    ov = recap.get("overview") or {}
    pat_totals = recap.get("pattern_totals") or {}
    pats: dict[str, str] = {}
    for k in ("jump", "burst_stream", "slider", "reading", "normal"):
        p = pat_totals.get(k)
        if isinstance(p, dict) and p.get("total_notes", 0):
            pats[k] = (
                f"{p['total_notes']}n {p['success_rate_pct']:.0f}%ok {p['errors']}err({p['error_share_pct']:.0f}%) "
                f"[{p['c100']}x100/{p['c50']}x50/{p['miss']}m] off{float(p['mean_offset_ms']):+.0f}ms"
            )

    maps_compact = [
        f"#{i+1} {m.get('title','')[:24]} {m.get('stars',0):.2f}★ acc{m.get('accuracy',0):.1f}% ur{m.get('ur',0):.0f} {m.get('misses',0)}m"
        for i, m in enumerate((recap.get("series") or [])[:15])
    ]

    return {
        "player": _compact_player_profile(),
        "ov": {
            "runs": ov.get("run_count"),
            "min": ov.get("duration_min"),
            "acc": f"{ov.get('avg_accuracy')}% (best {ov.get('best_accuracy')}%)",
            "ur": f"{ov.get('avg_ur')} (best {ov.get('best_ur')})",
            "off": ov.get("avg_offset_ms"),
            "sr": f"{ov.get('star_min')}-{ov.get('star_max')}",
            "bpm": f"{ov.get('bpm_min')}-{ov.get('bpm_max')}",
            "hits": f"{ov.get('total_300')}/{ov.get('total_100')}/{ov.get('total_50')}/{ov.get('total_misses')}m/{ov.get('total_slider_breaks')}sb",
            "early_vs_late": f"{ov.get('early_errors')}/{ov.get('late_errors')}",
            "aim_vs_tap_m": f"{ov.get('aim_misses')}/{ov.get('tapping_misses')}",
            "style": _effective_tapping_style(str(ov.get("dominant_style") or "alternate")),
        },
        "skills": recap.get("skill_averages") or {},
        "trend": {
            "status": (recap.get("trend") or {}).get("status"),
            "acc_d": (recap.get("trend") or {}).get("acc_delta"),
            "ur_d": (recap.get("trend") or {}).get("ur_delta"),
        },
        "pat": pats,
        "maps": maps_compact,
    }


# ==========================================================================
# PARAMÈTRES & APPEL LLM
# ==========================================================================

def load_ai_settings() -> dict[str, Any]:
    cfg = dict(DEFAULT_SETTINGS)
    cfg["player_profile"] = dict(DEFAULT_PLAYER_PROFILE)
    if SETTINGS_PATH.is_file():
        try:
            saved = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                prof = saved.get("player_profile")
                cfg.update(saved)
                merged_prof = dict(DEFAULT_PLAYER_PROFILE)
                if isinstance(prof, dict):
                    merged_prof.update(prof)
                cfg["player_profile"] = merged_prof
        except Exception:
            pass

    if os.getenv("OSUCOACH_AI_PROVIDER"):
        cfg["provider"] = os.getenv("OSUCOACH_AI_PROVIDER", cfg["provider"]).strip().lower()
    if os.getenv("OSUCOACH_AI_MODEL"):
        cfg["model"] = os.getenv("OSUCOACH_AI_MODEL", cfg["model"]).strip()
    if os.getenv("OSUCOACH_AI_BASE_URL"):
        cfg["base_url"] = os.getenv("OSUCOACH_AI_BASE_URL", cfg["base_url"]).strip()
    if os.getenv("OSUCOACH_AI_API_KEY") and not cfg.get("api_key"):
        cfg["api_key"] = os.getenv("OSUCOACH_AI_API_KEY", "").strip()
    elif os.getenv("GEMINI_API_KEY") and cfg.get("provider") == "gemini" and not cfg.get("api_key"):
        cfg["api_key"] = os.getenv("GEMINI_API_KEY", "").strip()
    return cfg


def save_ai_settings(updates: dict[str, Any]) -> dict[str, Any]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    current = load_ai_settings()
    for key in ("provider", "model", "base_url", "auto_enhance_runs"):
        if key in updates and updates[key] is not None:
            current[key] = updates[key]
    if "api_key" in updates and updates["api_key"] is not None:
        raw_key = str(updates["api_key"]).strip()
        if raw_key and not raw_key.startswith("••"):
            current["api_key"] = raw_key
        elif raw_key == "":
            current["api_key"] = ""
    if isinstance(updates.get("player_profile"), dict):
        prof = dict(current.get("player_profile") or DEFAULT_PLAYER_PROFILE)
        up = updates["player_profile"]
        if up.get("tapping_style") in ("auto", "singletap_k1", "singletap_k2", "hybrid", "alternate"):
            prof["tapping_style"] = up["tapping_style"]
        if up.get("input_device") in ("tablet", "mouse", "touch"):
            prof["input_device"] = up["input_device"]
        if up.get("main_goal") in ("balanced", "fc", "accuracy", "speed", "stamina"):
            prof["main_goal"] = up["main_goal"]
        current["player_profile"] = prof
    SETTINGS_PATH.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
    return public_ai_settings(current)


def public_ai_settings(cfg: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    c = cfg or load_ai_settings()
    key = str(c.get("api_key") or "")
    prof = dict(DEFAULT_PLAYER_PROFILE)
    if isinstance(c.get("player_profile"), dict):
        prof.update(c["player_profile"])
    return {
        "provider": c.get("provider", "local"),
        "model": c.get("model", "llama3.2"),
        "base_url": c.get("base_url", "http://127.0.0.1:11434"),
        "auto_enhance_runs": bool(c.get("auto_enhance_runs", False)),
        "has_api_key": bool(key),
        "api_key_preview": f"••••{key[-4:]}" if len(key) >= 6 else ("••••" if key else ""),
        "player_profile": prof,
    }


def _extract_json_block(text: str) -> Optional[dict[str, Any]]:
    raw = text.strip()
    candidates: list[str] = []

    if "```" in raw:
        for p in raw.split("```"):
            cleaned = p.strip()
            if cleaned.startswith("json"):
                cleaned = cleaned[4:].strip()
            if cleaned.startswith("{"):
                candidates.append(cleaned)

    start = raw.find("{")
    end = raw.rfind("}")
    if start != -1 and end > start:
        candidates.append(raw[start : end + 1])

    for cand in candidates:
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            # Répare les virgules traînantes fréquentes avant } ou ]
            repaired = re.sub(r",\s*([}\]])", r"\1", cand)
            try:
                obj = json.loads(repaired)
                if isinstance(obj, dict):
                    return obj
            except json.JSONDecodeError:
                pass
    return None


def _format_llm_error(exc: Exception, provider: str) -> str:
    """Formate une erreur LLM proprement en français SANS JAMAIS exposer de clé API ni d'URL sensible."""
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code == 503:
            return f"Serveurs {provider.capitalize()} temporairement saturés (503) — réessaie dans quelques secondes."
        if code == 429:
            return f"Quota {provider.capitalize()} temporairement atteint (429) — patiente quelques secondes."
        if code in (401, 403):
            return f"Clé API {provider.capitalize()} refusée ({code}) — vérifie ta clé dans les paramètres IA."
        if code == 404:
            return f"Modèle {provider.capitalize()} introuvable (404) — vérifie le nom du modèle (ex. gemini-2.5-flash)."
        return f"Erreur serveur {provider.capitalize()} (HTTP {code})."
    if isinstance(exc, httpx.TimeoutException):
        return f"Délai dépassé en attendant {provider.capitalize()} (timeout)."
    if isinstance(exc, httpx.RequestError):
        return f"Impossible de joindre {provider.capitalize()} (connexion réseau)."
    # Nettoie toute fuite potentielle de clé dans un message libre
    msg = re.sub(r"([?&]key=)[^&\s'\"]+", r"\1***", str(exc))
    return msg[:160]


_GEMINI_FALLBACK_MODELS = ("gemini-2.5-flash-lite", "gemini-2.5-flash")
_RETRYABLE_STATUS = {429, 500, 502, 503, 504}


async def _call_llm(
    prompt: str,
    cfg: dict[str, Any],
    *,
    max_output_tokens: int = 4096,
    expect_json: bool = True,
) -> str:
    provider = str(cfg.get("provider", "local")).lower()
    model = str(cfg.get("model") or "").strip()
    base_url = str(cfg.get("base_url") or "").rstrip("/")
    api_key = str(cfg.get("api_key") or "").strip()

    system_msg = (
        "Tu es un coach expert osu!standard (osu!lazer) chirurgical, naturel et concret. "
        "Utilise le vrai vocabulaire osu! en français (under-aim, over-aim, rushing, overstreaming, understreaming, notelock, sliderbreak, bursts, streams, jumps, diffspike, offset, UR, OD, AR, CS). "
        "INTERDIT d'écrire des noms de clés JSON brutes dans ta réponse (JAMAIS 'center_aim_pct', 'vs_recent', 'c100_near_300_pct', 'reading_skill', 'edge_hits_pct', 'tap_aim_sync_ms') : reformule toujours en français naturel ('précision au centre du cercle', 'par rapport à ta moyenne récente', '100 à la limite du 300'). "
        "OUTILS OSU!LAZER : n'invente JAMAIS d'outil externe inexistant (comme 'Maperfect'). Recommande uniquement les vrais outils intégrés d'osu!lazer : réglage de vitesse libre sur les mods HT/DT (ex. 0.90x, 1.05x), mod DA (Difficulty Adjust pour régler AR/CS/OD) et éditeur/mode Practice. "
        "RÈGLE SINGLE-TAP : si style='singletap' ou 'hybrid' (ou player.style_pref contient singletap), le joueur joue volontairement en single-tap (100% normal sur osu!) — INTERDICTION ABSOLUE de signaler un déséquilibre K1/K2 ou de conseiller d'alterner. "
        "Adapte tes conseils au périphérique (player.device : tablette vs souris) et à l'objectif (player.goal). "
        "INTERDIT aux banalités : cite des preuves exactes (timestamps 0:48-0:56, px hors bord, ms, zone du playfield, écart vs moyenne récente) + un exercice concret."
        + (" Réponds UNIQUEMENT en JSON valide et concis." if expect_json else " Réponds en français naturel, concis et structuré (3 à 6 phrases max, sans markdown lourd).")
    )

    async with httpx.AsyncClient(timeout=40.0) as client:
        if provider == "ollama":
            url = f"{base_url or 'http://127.0.0.1:11434'}/api/chat"
            payload: dict[str, Any] = {
                "model": model or "llama3.2",
                "stream": False,
                "options": {"temperature": 0.45, "num_predict": max_output_tokens},
                "messages": [
                    {"role": "system", "content": system_msg},
                    {"role": "user", "content": prompt},
                ],
            }
            if expect_json:
                payload["format"] = "json"
            resp = await client.post(url, json=payload)
            resp.raise_for_status()
            data = resp.json()
            return str((data.get("message") or {}).get("content", ""))

        if provider == "gemini":
            if not api_key:
                raise ValueError("Clé API Gemini manquante")
            primary_model = model or "gemini-2.5-flash"
            models_to_try: list[str] = [primary_model]
            for fb in _GEMINI_FALLBACK_MODELS:
                if fb != primary_model:
                    models_to_try.append(fb)

            gen_cfg: dict[str, Any] = {
                "temperature": 0.45,
                "maxOutputTokens": max_output_tokens,
            }
            if expect_json:
                gen_cfg["responseMimeType"] = "application/json"

            body = {
                "systemInstruction": {"parts": [{"text": system_msg}]},
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": gen_cfg,
            }
            headers = {"x-goog-api-key": api_key}

            last_exc: Optional[Exception] = None
            data: Optional[dict[str, Any]] = None
            used_model = primary_model

            for m_idx, cand_model in enumerate(models_to_try):
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{cand_model}:generateContent"
                # 2 tentatives sur le modèle principal, 1 sur chaque fallback
                max_attempts = 2 if m_idx == 0 else 1
                for attempt in range(max_attempts):
                    try:
                        resp = await client.post(url, headers=headers, json=body)
                        if resp.status_code in _RETRYABLE_STATUS:
                            last_exc = httpx.HTTPStatusError(
                                f"HTTP {resp.status_code}", request=resp.request, response=resp
                            )
                            logger.warning(
                                "Gemini %s HTTP %d (tentative %d/%d)",
                                cand_model,
                                resp.status_code,
                                attempt + 1,
                                max_attempts,
                            )
                            if attempt + 1 < max_attempts:
                                await asyncio.sleep(1.1 * (attempt + 1))
                                continue
                            break
                        if resp.status_code == 404 and m_idx + 1 < len(models_to_try):
                            last_exc = httpx.HTTPStatusError(
                                "HTTP 404", request=resp.request, response=resp
                            )
                            break
                        resp.raise_for_status()
                        data = resp.json()
                        used_model = cand_model
                        break
                    except httpx.TimeoutException as exc:
                        last_exc = exc
                        if attempt + 1 < max_attempts:
                            await asyncio.sleep(1.0)
                            continue
                        break
                if data is not None:
                    if used_model != primary_model:
                        logger.info("Gemini fallback réussi sur %s (après erreur sur %s)", used_model, primary_model)
                    break

            if data is None:
                if last_exc is not None:
                    raise last_exc
                raise ValueError("Aucune réponse Gemini reçue")

            cands = data.get("candidates") or []
            if not cands:
                raise ValueError("Réponse Gemini vide")
            finish = cands[0].get("finishReason")
            if finish and finish != "STOP":
                logger.warning("Gemini finishReason=%s (model=%s)", finish, used_model)
            parts = (cands[0].get("content") or {}).get("parts") or []
            # Ignore les blocs de réflexion interne (thought=True) sur Gemini 2.5/3.x
            text_parts = [str(p.get("text", "")) for p in parts if not p.get("thought")]
            return "".join(text_parts) if text_parts else "".join(str(p.get("text", "")) for p in parts)

        if provider == "openai":
            if not api_key and "127.0.0.1" not in base_url and "localhost" not in base_url:
                raise ValueError("Clé API manquante")
            url = f"{base_url or 'https://api.openai.com/v1'}/chat/completions"
            headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
            payload = {
                "model": model or "gpt-4o-mini",
                "temperature": 0.45,
                "max_tokens": max_output_tokens,
                "messages": [
                    {"role": "system", "content": system_msg},
                    {"role": "user", "content": prompt},
                ],
            }
            if expect_json:
                payload["response_format"] = {"type": "json_object"}
            resp = await client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
            choices = data.get("choices") or []
            if not choices:
                raise ValueError("Réponse OpenAI vide")
            return str((choices[0].get("message") or {}).get("content", ""))

    raise ValueError(f"Fournisseur IA inactif : {provider}")


async def enhance_run_with_ai(
    report: dict[str, Any],
    recent_baseline: Optional[dict[str, Any]] = None,
) -> tuple[dict[str, Any], Optional[str]]:
    """Enrichit une run avec un coaching IA chirurgical basé sur une télémétrie compacte à haut signal."""
    cfg = load_ai_settings()
    provider = str(cfg.get("provider", "local")).lower()
    if provider == "local":
        return report, "Mode local actif (configure Ollama, Gemini ou OpenAI dans les paramètres IA)."

    tapping_style = _effective_tapping_style(str((report.get("finger_symmetry") or {}).get("tapping_style") or "alternate"), cfg)
    digest = build_ai_run_digest(report, recent_baseline=recent_baseline)
    payload_str = json.dumps(digest, ensure_ascii=False, separators=(",", ":"))

    prompt = (
        "Analyse cette télémétrie osu!lazer et retourne UNIQUEMENT ce JSON (français naturel, AUCUN nom de clé JSON dans le texte) :\n"
        '{"coach_summary":"2 phrases précises (meilleur point fort + cause #1 des pertes)",'
        '"strengths":[4 à 5 objets d\'angles DIFFÉRENTS {"category":"...","headline":"...","metric_badge":"...","detail":"2 phrases factuelles chiffrées"}],'
        '"action_plan":[4 à 5 objets d\'angles DIFFÉRENTS {"priority":1,"category":"...","headline":"...","metric_badge":"...","recommendation":"2-3 phrases : diagnostic précis (timestamps, px hors bord, zone du playfield, timing/100 limites, ou écart vs moyenne récente) + exercice osu!lazer concret (vitesse HT/DT, mod DA ou Practice)"}]}\n'
        "Chaque item de action_plan DOIT remplir 'recommendation'.\n"
        f"DATA:{payload_str}"
    )

    try:
        raw = await _call_llm(prompt, cfg, max_output_tokens=4096)
        parsed = _extract_json_block(raw)
        if not parsed:
            logger.warning("Run AI JSON parse failed. Preview: %s", raw[:300])
            return report, "Réponse IA non parseable en JSON (fallback local conservé)."

        local_fallback = populate_local_coaching(json.loads(json.dumps(report)), recent_baseline=recent_baseline)

        if isinstance(parsed.get("strengths"), list) and parsed["strengths"]:
            report["strengths"] = normalize_coaching_items(
                parsed["strengths"],
                is_action_plan=False,
                tapping_style=tapping_style,
                fallback_items=local_fallback.get("strengths") or [],
                max_items=5,
            )
        if isinstance(parsed.get("action_plan"), list) and parsed["action_plan"]:
            report["action_plan"] = normalize_coaching_items(
                parsed["action_plan"],
                is_action_plan=True,
                tapping_style=tapping_style,
                fallback_items=local_fallback.get("action_plan") or [],
                max_items=5,
            )
        if parsed.get("coach_summary"):
            report["coach_summary"] = _clean_ai_jargon(str(parsed["coach_summary"]))
        report["coach_source"] = f"ai:{provider}"
        return report, None
    except Exception as exc:
        err_msg = _format_llm_error(exc, provider)
        logger.warning("Échec Coach IA (%s) : %s", provider, err_msg)
        return report, f"{err_msg} Analyse locale conservée."


async def enhance_session_with_ai(recap: dict[str, Any]) -> tuple[dict[str, Any], Optional[str]]:
    """Enrichit le récap global de session avec un bilan IA chirurgical et compact."""
    cfg = load_ai_settings()
    provider = str(cfg.get("provider", "local")).lower()
    if provider == "local":
        return recap, "Mode local actif."

    dominant_style = _effective_tapping_style(str((recap.get("overview") or {}).get("dominant_style") or "alternate"), cfg)
    digest = build_ai_session_digest(recap)
    payload_str = json.dumps(digest, ensure_ascii=False, separators=(",", ":"))

    prompt = (
        "Analyse cette session osu!lazer et retourne UNIQUEMENT ce JSON (français naturel, AUCUN nom de clé JSON dans le texte, 1-2 phrases max par champ) :\n"
        '{"verdict":"2 phrases synthétiques (meilleur levier + frein #1 de la séance)",'
        '"session_strengths":[4 objets variés {"category":"...","headline":"...","metric_badge":"...","detail":"1-2 phrases factuelles citant les maps/chiffres"}],'
        '"session_weaknesses":[4 objets variés {"category":"...","headline":"...","metric_badge":"...","detail":"1-2 phrases factuelles citant les patterns/maps"}],'
        '"next_session_plan":[4 objets variés {"priority":1,"category":"...","headline":"...","metric_badge":"...","recommendation":"1-2 phrases : protocole concret osu!lazer (vitesse HT/DT, mod DA, Practice, cibles) pour la prochaine séance"}]}\n'
        "Chaque item de next_session_plan DOIT remplir 'recommendation'.\n"
        f"DATA:{payload_str}"
    )

    try:
        raw = await _call_llm(prompt, cfg, max_output_tokens=6144)
        parsed = _extract_json_block(raw)
        if not parsed:
            logger.warning("Session AI JSON parse failed. Preview: %s", raw[:300])
            return recap, "Réponse IA non parseable en JSON (bilan local conservé)."

        if parsed.get("verdict"):
            recap["verdict"] = _clean_ai_jargon(str(parsed["verdict"]))
        if isinstance(parsed.get("session_strengths"), list) and parsed["session_strengths"]:
            recap["session_strengths"] = normalize_coaching_items(
                parsed["session_strengths"],
                is_action_plan=False,
                tapping_style=dominant_style,
                fallback_items=recap.get("session_strengths") or [],
                max_items=5,
            )
        if isinstance(parsed.get("session_weaknesses"), list) and parsed["session_weaknesses"]:
            recap["session_weaknesses"] = normalize_coaching_items(
                parsed["session_weaknesses"],
                is_action_plan=False,
                tapping_style=dominant_style,
                fallback_items=recap.get("session_weaknesses") or [],
                max_items=5,
            )
        if isinstance(parsed.get("next_session_plan"), list) and parsed["next_session_plan"]:
            recap["next_session_plan"] = normalize_coaching_items(
                parsed["next_session_plan"],
                is_action_plan=True,
                tapping_style=dominant_style,
                fallback_items=recap.get("next_session_plan") or [],
                max_items=5,
            )
        recap["coach_source"] = f"ai:{provider}"
        return recap, None
    except Exception as exc:
        err_msg = _format_llm_error(exc, provider)
        logger.warning("Échec Coach IA session (%s) : %s", provider, err_msg)
        return recap, f"{err_msg} Bilan local conservé."


async def ask_coach_about_run(
    report: dict[str, Any],
    question: str,
    history: Optional[list[dict[str, str]]] = None,
    recent_baseline: Optional[dict[str, Any]] = None,
) -> tuple[str, str, Optional[str]]:
    """Répond à une question de suivi sur une run précise en réutilisant le digest compact (~500 tokens)."""
    q = str(question or "").strip()
    if not q:
        return "", "local", "Question vide."

    cfg = load_ai_settings()
    provider = str(cfg.get("provider", "local")).lower()
    if provider == "local":
        # Réponse locale intelligente en fallback
        meta = report.get("metadata") or {}
        summ = report.get("summary") or {}
        mech = report.get("mechanical_diagnosis") or {}
        pats = report.get("pattern_breakdown") or {}
        worst_pat = max(pats.values(), key=lambda p: int(p.get("errors", 0) or 0)) if pats else {}
        ans = (
            f"[Mode Local] Sur {meta.get('title','cette map')} ({meta.get('accuracy',0):.2f}%, UR {summ.get('global_ur',0):.1f}, offset {summ.get('mean_offset_ms',0):+.1f} ms), "
            f"tes principales pertes viennent des {worst_pat.get('label','erreurs')} ({worst_pat.get('errors',0)} erreurs) "
            f"avec {mech.get('aim_misses',0)} miss Aim ({mech.get('aim_tendency','équilibré')}) et {mech.get('tapping_misses',0)} miss Tapping. "
            "Configure Gemini ou Ollama dans les paramètres IA pour un dialogue libre sur tes runs."
        )
        return ans, "local", None

    digest = build_ai_run_digest(report, recent_baseline=recent_baseline)
    payload_str = json.dumps(digest, ensure_ascii=False, separators=(",", ":"))
    hist_lines: list[str] = []
    for turn in (history or [])[-4:]:
        role = "Joueur" if turn.get("role") == "user" else "Coach"
        txt = str(turn.get("content") or "").strip()[:280]
        if txt:
            hist_lines.append(f"{role}: {txt}")
    hist_block = ("\nHISTORIQUE:\n" + "\n".join(hist_lines) + "\n") if hist_lines else ""

    prompt = (
        f"DATA_RUN:{payload_str}{hist_block}\n"
        f"QUESTION_JOUEUR: {q}\n"
        "Réponds directement au joueur en français naturel (3 à 6 phrases max, chiffres précis de la run, zéro nom de clé JSON, vrais outils osu!lazer uniquement)."
    )
    try:
        raw = await _call_llm(prompt, cfg, max_output_tokens=900, expect_json=False)
        return _clean_ai_jargon(raw), f"ai:{provider}", None
    except Exception as exc:
        err_msg = _format_llm_error(exc, provider)
        logger.warning("Échec Ask Coach run (%s) : %s", provider, err_msg)
        return "", f"ai:{provider}", err_msg


async def ask_coach_about_session(
    recap: dict[str, Any],
    question: str,
    history: Optional[list[dict[str, str]]] = None,
) -> tuple[str, str, Optional[str]]:
    """Répond à une question de suivi sur une session complète (~500 tokens)."""
    q = str(question or "").strip()
    if not q:
        return "", "local", "Question vide."

    cfg = load_ai_settings()
    provider = str(cfg.get("provider", "local")).lower()
    if provider == "local":
        ov = recap.get("overview") or {}
        ans = (
            f"[Mode Local] Sur cette session ({ov.get('run_count',0)} maps, {ov.get('avg_accuracy',0)}% Acc moy., {ov.get('avg_ur',0)} UR moy.), "
            f"ton bilan indique : {recap.get('verdict','')}. "
            "Configure Gemini ou Ollama dans les paramètres IA pour poser des questions libres sur ta séance."
        )
        return ans, "local", None

    digest = build_ai_session_digest(recap)
    payload_str = json.dumps(digest, ensure_ascii=False, separators=(",", ":"))
    hist_lines: list[str] = []
    for turn in (history or [])[-4:]:
        role = "Joueur" if turn.get("role") == "user" else "Coach"
        txt = str(turn.get("content") or "").strip()[:280]
        if txt:
            hist_lines.append(f"{role}: {txt}")
    hist_block = ("\nHISTORIQUE:\n" + "\n".join(hist_lines) + "\n") if hist_lines else ""

    prompt = (
        f"DATA_SESSION:{payload_str}{hist_block}\n"
        f"QUESTION_JOUEUR: {q}\n"
        "Réponds directement au joueur en français naturel (3 à 6 phrases max, chiffres précis de la session, zéro nom de clé JSON, vrais outils osu!lazer uniquement)."
    )
    try:
        raw = await _call_llm(prompt, cfg, max_output_tokens=900, expect_json=False)
        return _clean_ai_jargon(raw), f"ai:{provider}", None
    except Exception as exc:
        err_msg = _format_llm_error(exc, provider)
        logger.warning("Échec Ask Coach session (%s) : %s", provider, err_msg)
        return "", f"ai:{provider}", err_msg
