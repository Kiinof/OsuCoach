"""Agrégation et récapitulatif global d'une session de jeu (ce qui était bon / moins bon)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from .analyzer import populate_local_coaching

SESSION_GAP_MINUTES = 60.0


def _parse_iso(ts: str) -> datetime:
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return datetime.now(timezone.utc)


def group_runs_into_sessions(
    runs: list[dict[str, Any]],
    gap_minutes: float = SESSION_GAP_MINUTES,
) -> list[dict[str, Any]]:
    """Regroupe les runs chronologiques en sessions (coupure si pause > gap_minutes)."""
    if not runs:
        return []

    ordered = sorted(runs, key=lambda r: _parse_iso(r.get("created_at", "")))
    groups: list[list[dict[str, Any]]] = []

    for run in ordered:
        dt = _parse_iso(run.get("created_at", ""))
        if not groups:
            groups.append([run])
            continue
        prev_dt = _parse_iso(groups[-1][-1].get("created_at", ""))
        if (dt - prev_dt).total_seconds() / 60.0 > gap_minutes:
            groups.append([run])
        else:
            groups[-1].append(run)

    # Retourne les sessions les plus récentes en premier
    sessions: list[dict[str, Any]] = []
    for idx, grp in enumerate(reversed(groups)):
        start_dt = _parse_iso(grp[0].get("created_at", ""))
        end_dt = _parse_iso(grp[-1].get("created_at", ""))
        dur_min = max(1, int(round((end_dt - start_dt).total_seconds() / 60.0)))
        sessions.append(
            {
                "session_index": idx,  # 0 = la plus récente
                "label": f"Session du {start_dt.astimezone().strftime('%d/%m à %H:%M')} ({len(grp)} map{'s' if len(grp) > 1 else ''})",
                "started_at": grp[0].get("created_at", ""),
                "ended_at": grp[-1].get("created_at", ""),
                "duration_min": dur_min,
                "run_count": len(grp),
                "runs": grp,
            }
        )
    return sessions


def build_session_recap(
    all_runs: list[dict[str, Any]],
    session_index: int = 0,
    include_simulation: bool = False,
) -> dict[str, Any]:
    """Construit le récapitulatif global détaillé pour la session sélectionnée."""
    filtered = [
        r for r in all_runs
        if include_simulation or (r.get("metadata", {}).get("source", "live") != "simulation")
    ]
    # Fallback sur toutes les runs s'il n'y a que des simulations
    if not filtered and all_runs:
        filtered = list(all_runs)

    sessions = group_runs_into_sessions(filtered)
    if not sessions:
        return {
            "empty": True,
            "sessions": [],
            "selected_index": 0,
        }

    idx = max(0, min(session_index, len(sessions) - 1))
    chosen = sessions[idx]
    runs = [populate_local_coaching(r) for r in chosen["runs"]]

    # Agrégation des métriques globales
    n = len(runs)
    accs = [float(r["metadata"].get("accuracy", 0.0) or 0.0) for r in runs]
    urs = [float(r["summary"].get("global_ur", 0.0) or 0.0) for r in runs if float(r["summary"].get("global_ur", 0.0) or 0.0) > 0]
    offsets = [float(r["summary"].get("mean_offset_ms", 0.0) or 0.0) for r in runs if float(r["summary"].get("global_ur", 0.0) or 0.0) > 0]
    stars = [float(r["metadata"].get("stars", 0.0) or 0.0) for r in runs if float(r["metadata"].get("stars", 0.0) or 0.0) > 0]
    bpms = [float(r["metadata"].get("bpm_common", 0.0) or 0.0) for r in runs if float(r["metadata"].get("bpm_common", 0.0) or 0.0) > 0]

    avg_acc = round(sum(accs) / n, 2)
    avg_ur = round(sum(urs) / len(urs), 1) if urs else 0.0
    avg_offset = round(sum(offsets) / len(offsets), 1) if offsets else 0.0
    total_misses = sum(int(r["metadata"].get("count_miss", 0) or 0) for r in runs)
    total_100 = sum(int(r["metadata"].get("count_100", 0) or 0) for r in runs)
    total_50 = sum(int(r["metadata"].get("count_50", 0) or 0) for r in runs)
    total_300 = sum(int(r["metadata"].get("count_300", 0) or 0) for r in runs)
    total_sb = sum(int(r["metadata"].get("slider_breaks", 0) or 0) for r in runs)
    total_sliders = sum(int(r["metadata"].get("total_sliders", 0) or 0) for r in runs)

    # Compétences moyennes de la session
    skill_avgs = {
        sk: round(sum(float(r.get("skill_scores", {}).get(sk, 0.0) or 0.0) for r in runs) / n, 1)
        for sk in ("aim", "tapping", "reading", "stamina")
    }

    # Agrégation des patterns sur toute la session
    cat_labels = {
        "jump": "Jumps",
        "burst_stream": "Bursts & Streams",
        "slider": "Sliders",
        "reading": "Reading / AR élevé",
        "normal": "Notes simples",
    }
    pat_agg: dict[str, dict[str, Any]] = {
        k: {"label": lbl, "total_notes": 0, "errors": 0, "c100": 0, "c50": 0, "miss": 0, "slider_breaks": 0, "offset_sum": 0.0, "offset_cnt": 0}
        for k, lbl in cat_labels.items()
    }

    early_total = 0
    late_total = 0
    aim_misses_total = 0
    tap_misses_total = 0
    under_total = 0
    over_total = 0
    styles_count: dict[str, int] = {}

    for r in runs:
        pb = r.get("pattern_breakdown") or {}
        for k, st in pat_agg.items():
            p = pb.get(k) or {}
            tot = int(p.get("total_notes", 0) or 0)
            st["total_notes"] += tot
            st["errors"] += int(p.get("errors", 0) or 0)
            st["c100"] += int(p.get("c100", 0) or 0)
            st["c50"] += int(p.get("c50", 0) or 0)
            st["miss"] += int(p.get("miss", 0) or 0)
            st["slider_breaks"] += int(p.get("slider_breaks", 0) or 0)
            if tot > 0:
                st["offset_sum"] += float(p.get("mean_offset_ms", 0.0) or 0.0) * tot
                st["offset_cnt"] += tot

        mech = r.get("mechanical_diagnosis") or {}
        early_total += int(mech.get("tapping_early_errors", 0) or 0)
        late_total += int(mech.get("tapping_late_errors", 0) or 0)
        aim_misses_total += int(mech.get("aim_misses", 0) or 0)
        tap_misses_total += int(mech.get("tapping_misses", 0) or 0) + int(mech.get("notelock_misses", 0) or 0)
        under_total += int(mech.get("under_aim", 0) or 0)
        over_total += int(mech.get("over_aim", 0) or 0)

        st_name = (r.get("finger_symmetry") or {}).get("tapping_style", "alternate")
        styles_count[st_name] = styles_count.get(st_name, 0) + 1

    total_pat_errors = sum(st["errors"] for st in pat_agg.values())
    pattern_totals: dict[str, Any] = {}
    for k, st in pat_agg.items():
        tot = st["total_notes"]
        err = st["errors"]
        pattern_totals[k] = {
            "label": st["label"],
            "total_notes": tot,
            "errors": err,
            "error_share_pct": round((err / total_pat_errors) * 100.0, 1) if total_pat_errors > 0 else 0.0,
            "success_rate_pct": round(max(0.0, min(100.0, ((tot - err) / tot) * 100.0)), 1) if tot > 0 else 100.0,
            "c100": st["c100"],
            "c50": st["c50"],
            "miss": st["miss"],
            "slider_breaks": st["slider_breaks"],
            "mean_offset_ms": round(st["offset_sum"] / st["offset_cnt"], 1) if st["offset_cnt"] > 0 else 0.0,
        }

    # Courbe d'échauffement / fatigue (début vs fin de session)
    trend = _compute_session_trend(runs)

    # Highlights (meilleure acc, meilleur UR, map la plus dure)
    best_acc_run = max(runs, key=lambda r: float(r["metadata"].get("accuracy", 0.0) or 0.0))
    valid_ur_runs = [r for r in runs if float(r["summary"].get("global_ur", 0.0) or 0.0) > 0]
    best_ur_run = min(valid_ur_runs, key=lambda r: float(r["summary"].get("global_ur", 999.0))) if valid_ur_runs else best_acc_run
    hardest_run = max(runs, key=lambda r: float(r["metadata"].get("stars", 0.0) or 0.0))

    def _brief(r: dict[str, Any]) -> dict[str, Any]:
        m = r["metadata"]
        return {
            "id": r.get("id"),
            "title": m.get("title", ""),
            "version": m.get("version", ""),
            "stars": round(float(m.get("stars", 0.0) or 0.0), 2),
            "accuracy": round(float(m.get("accuracy", 0.0) or 0.0), 2),
            "ur": round(float(r["summary"].get("global_ur", 0.0) or 0.0), 1),
            "misses": int(m.get("count_miss", 0) or 0),
            "rank": m.get("rank", ""),
        }

    dominant_style = max(styles_count.items(), key=lambda kv: kv[1])[0] if styles_count else "alternate"

    # Points forts & points faibles globaux de la session
    strengths, weaknesses, next_plan, verdict = _synthesize_session_coaching(
        n=n,
        avg_acc=avg_acc,
        avg_ur=avg_ur,
        avg_offset=avg_offset,
        total_misses=total_misses,
        total_50=total_50,
        total_sb=total_sb,
        total_sliders=total_sliders,
        accs=accs,
        stars=stars,
        bpms=bpms,
        skill_avgs=skill_avgs,
        pattern_totals=pattern_totals,
        trend=trend,
        early_total=early_total,
        late_total=late_total,
        aim_misses_total=aim_misses_total,
        tap_misses_total=tap_misses_total,
        under_total=under_total,
        over_total=over_total,
        dominant_style=dominant_style,
        best_acc=_brief(best_acc_run),
        best_ur=_brief(best_ur_run),
        hardest=_brief(hardest_run),
    )

    series = [
        {
            "id": r.get("id"),
            "title": r["metadata"].get("title", ""),
            "version": r["metadata"].get("version", ""),
            "stars": round(float(r["metadata"].get("stars", 0.0) or 0.0), 2),
            "accuracy": round(float(r["metadata"].get("accuracy", 0.0) or 0.0), 2),
            "ur": round(float(r["summary"].get("global_ur", 0.0) or 0.0), 1),
            "misses": int(r["metadata"].get("count_miss", 0) or 0),
            "created_at": r.get("created_at", ""),
        }
        for r in runs
    ]

    return {
        "empty": False,
        "selected_index": idx,
        "sessions": [
            {
                "session_index": s["session_index"],
                "label": s["label"],
                "run_count": s["run_count"],
                "duration_min": s["duration_min"],
            }
            for s in sessions
        ],
        "overview": {
            "label": chosen["label"],
            "started_at": chosen["started_at"],
            "ended_at": chosen["ended_at"],
            "duration_min": chosen["duration_min"],
            "run_count": n,
            "avg_accuracy": avg_acc,
            "best_accuracy": round(max(accs), 2),
            "avg_ur": avg_ur,
            "best_ur": round(min(urs), 1) if urs else 0.0,
            "avg_offset_ms": avg_offset,
            "star_min": round(min(stars), 2) if stars else 0.0,
            "star_max": round(max(stars), 2) if stars else 0.0,
            "bpm_min": round(min(bpms), 0) if bpms else 0,
            "bpm_max": round(max(bpms), 0) if bpms else 0,
            "total_300": total_300,
            "total_100": total_100,
            "total_50": total_50,
            "total_misses": total_misses,
            "total_slider_breaks": total_sb,
            "dominant_style": dominant_style,
            "early_errors": early_total,
            "late_errors": late_total,
            "aim_misses": aim_misses_total,
            "tapping_misses": tap_misses_total,
        },
        "skill_averages": skill_avgs,
        "pattern_totals": pattern_totals,
        "trend": trend,
        "highlights": {
            "best_accuracy": _brief(best_acc_run),
            "best_ur": _brief(best_ur_run),
            "hardest_map": _brief(hardest_run),
        },
        "verdict": verdict,
        "session_strengths": strengths,
        "session_weaknesses": weaknesses,
        "next_session_plan": next_plan,
        "series": series,
        "coach_source": "local",
    }


def _compute_session_trend(runs: list[dict[str, Any]]) -> dict[str, Any]:
    if len(runs) < 3:
        return {
            "status": "short",
            "label": "Session courte",
            "acc_delta": 0.0,
            "ur_delta": 0.0,
            "detail": "Joue au moins 3 maps dans la session pour mesurer la courbe d'échauffement et de fatigue.",
        }

    mid = len(runs) // 2
    first = runs[:mid]
    second = runs[mid:]

    acc1 = sum(float(r["metadata"].get("accuracy", 0.0) or 0.0) for r in first) / len(first)
    acc2 = sum(float(r["metadata"].get("accuracy", 0.0) or 0.0) for r in second) / len(second)
    acc_delta = round(acc2 - acc1, 2)

    u1_vals = [float(r["summary"].get("global_ur", 0.0) or 0.0) for r in first if float(r["summary"].get("global_ur", 0.0) or 0.0) > 0]
    u2_vals = [float(r["summary"].get("global_ur", 0.0) or 0.0) for r in second if float(r["summary"].get("global_ur", 0.0) or 0.0) > 0]
    ur_delta = round((sum(u2_vals) / len(u2_vals)) - (sum(u1_vals) / len(u1_vals)), 1) if (u1_vals and u2_vals) else 0.0

    if acc_delta >= 1.5 or ur_delta <= -12.0:
        return {
            "status": "warmup_gain",
            "label": "Montée en puissance",
            "acc_delta": acc_delta,
            "ur_delta": ur_delta,
            "detail": (
                f"Tu t'es amélioré au fil de la session ({acc_delta:+.1f}% d'accuracy, {ur_delta:+.0f} UR "
                f"entre le début et la fin) : bon échauffement !"
            ),
        }
    if acc_delta <= -2.0 or ur_delta >= 18.0:
        return {
            "status": "fatigue",
            "label": "Fatigue en fin de session",
            "acc_delta": acc_delta,
            "ur_delta": ur_delta,
            "detail": (
                f"Légère baisse en deuxième moitié de session ({acc_delta:+.1f}% d'accuracy, {ur_delta:+.0f} UR) : "
                f"pense à faire une pause de 5 min ou finir par des maps plus calmes."
            ),
        }
    return {
        "status": "steady",
        "label": "Régularité constante",
        "acc_delta": acc_delta,
        "ur_delta": ur_delta,
        "detail": (
            f"Niveau stable du début à la fin ({acc_delta:+.1f}% d'accuracy, {ur_delta:+.0f} UR) : "
            f"bonne endurance mentale sur la durée de la séance."
        ),
    }


def _synthesize_session_coaching(
    *,
    n: int,
    avg_acc: float,
    avg_ur: float,
    avg_offset: float,
    total_misses: int,
    total_50: int,
    total_sb: int,
    total_sliders: int,
    accs: list[float],
    stars: list[float],
    bpms: list[float],
    skill_avgs: dict[str, float],
    pattern_totals: dict[str, Any],
    trend: dict[str, Any],
    early_total: int,
    late_total: int,
    aim_misses_total: int,
    tap_misses_total: int,
    under_total: int,
    over_total: int,
    dominant_style: str,
    best_acc: dict[str, Any],
    best_ur: dict[str, Any],
    hardest: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], str]:
    strengths: list[dict[str, Any]] = []
    weaknesses: list[dict[str, Any]] = []
    next_plan: list[dict[str, Any]] = []

    skill_labels = {"aim": "Aim", "tapping": "Tapping", "reading": "Reading", "stamina": "Stamina"}
    sorted_skills = sorted(skill_avgs.items(), key=lambda kv: kv[1], reverse=True)
    best_skill = sorted_skills[0]
    worst_skill = sorted_skills[-1]
    acc_spread = round((max(accs) - min(accs)), 1) if len(accs) >= 2 else 0.0
    max_star = round(max(stars), 2) if stars else 0.0
    max_bpm = int(round(max(bpms))) if bpms else 0

    # --- POINTS FORTS DE LA SESSION (4 à 5 variés) ---
    strengths.append(
        {
            "category": f"Pilier · {skill_labels[best_skill[0]]}",
            "headline": f"{skill_labels[best_skill[0]]} au top sur la séance ({best_skill[1]:.0f}/100)",
            "metric_badge": f"{best_skill[1]:.0f}/100 en moyenne",
            "detail": f"Sur tes {n} map(s), le {skill_labels[best_skill[0]]} est ta compétence la plus solide et la plus régulière.",
        }
    )

    if trend["status"] in ("warmup_gain", "steady") and n >= 3:
        strengths.append(
            {
                "category": "Dynamique de séance",
                "headline": trend["label"],
                "metric_badge": f"Acc {trend['acc_delta']:+.1f}% · UR {trend['ur_delta']:+.0f}",
                "detail": trend["detail"],
            }
        )

    if total_sliders >= 35 and total_sb <= max(1, n // 3):
        strengths.append(
            {
                "category": "Discipline Sliders",
                "headline": f"Très peu de sliderbreaks ({total_sb} sur {total_sliders} sliders)",
                "metric_badge": f"{total_sb} SB · {n} maps",
                "detail": "Tu tiens proprement tes sliders d'une map à l'autre sans lâcher les combos bêtement.",
            }
        )

    if abs(avg_offset) <= 4.5 and avg_ur > 0:
        strengths.append(
            {
                "category": "Calage audio global",
                "headline": f"Offset moyen centré ({avg_offset:+.1f} ms)",
                "metric_badge": f"Offset {avg_offset:+.1f} ms",
                "detail": "Sur l'ensemble des maps jouées, ton timing moyen reste collé au tempo musical sans biais fort tôt/tard.",
            }
        )

    # Meilleur pattern global
    valid_pats = [
        (k, p) for k, p in pattern_totals.items()
        if k in ("jump", "burst_stream", "reading", "slider") and p["total_notes"] >= 20
    ]
    if valid_pats:
        _, best_p = max(valid_pats, key=lambda kv: kv[1]["success_rate_pct"])
        if best_p["success_rate_pct"] >= 86.0:
            strengths.append(
                {
                    "category": f"Pattern · {best_p['label']}",
                    "headline": f"{best_p['label']} fiables ({best_p['success_rate_pct']:.1f}% OK)",
                    "metric_badge": f"{best_p['total_notes'] - best_p['errors']}/{best_p['total_notes']} notes",
                    "detail": (
                        f"Tu valides {best_p['success_rate_pct']:.1f} % des notes en {best_p['label'].lower()} sur la séance "
                        f"(meilleure précision sur {best_acc['title']} à {best_acc['accuracy']:.1f} %)."
                    ),
                }
            )

    if n >= 3 and acc_spread <= 4.5:
        strengths.append(
            {
                "category": "Constance inter-maps",
                "headline": f"Niveau très régulier d'une map à l'autre (±{acc_spread:.1f}%)",
                "metric_badge": f"Écart {acc_spread:.1f}% sur {n} maps",
                "detail": f"Ton accuracy reste groupée autour de {avg_acc:.1f} % sur toute la séance : signe d'un niveau bien stabilisé.",
            }
        )

    if best_ur["ur"] > 0:
        strengths.append(
            {
                "category": "Pic de précision",
                "headline": f"Meilleur UR : {best_ur['ur']:.1f} sur {best_ur['title']}",
                "metric_badge": f"UR {best_ur['ur']:.1f} · {best_ur['accuracy']:.1f}%",
                "detail": f"Tu as prouvé que tu peux descendre à {best_ur['ur']:.1f} UR quand ton calage rythmique est verrouillé.",
            }
        )

    if max_star >= 5.0:
        strengths.append(
            {
                "category": "Plafond de difficulté",
                "headline": f"Maps tenues jusqu'à {max_star:.2f}★ ({max_bpm} BPM)",
                "metric_badge": f"{hardest['title'][:22]}",
                "detail": (
                    f"Tu t'exposes à du contenu exigeant jusqu'à {max_star:.2f}★ (dont {hardest['title']} à {hardest['accuracy']:.1f} %), "
                    f"idéal pour pousser ton plafond mécanique."
                ),
            }
        )

    # --- POINTS FAIBLES RÉCURRENTS & PLAN PROCHAINE SESSION (4 à 5 variés) ---
    tot_tap = early_total + late_total
    if tot_tap >= 12:
        early_pct = (early_total / tot_tap) * 100.0
        late_pct = (late_total / tot_tap) * 100.0
        if early_pct >= 60.0:
            weaknesses.append(
                {
                    "category": "Timing récurrent",
                    "headline": f"Tendance à cliquer trop tôt ({early_pct:.0f}% des 100/50)",
                    "metric_badge": f"{early_total} tôt vs {late_total} tard",
                    "detail": (
                        f"Sur la session, {early_pct:.0f} % de tes 100/50 sont en avance (offset moyen {avg_offset:+.1f} ms). "
                        f"Freiner l'anticipation est ton gain d'accuracy le plus rapide."
                    ),
                }
            )
            next_plan.append(
                {
                    "priority": 1,
                    "category": "Rythme & Écoute",
                    "headline": "Freiner l'anticipation (Rushing)",
                    "metric_badge": f"Réduire les tôt ({early_pct:.0f}%)",
                    "recommendation": (
                        "Démarre la prochaine session par 2 maps OD 8+ à BPM modéré avec les hitsounds bien audibles "
                        "pour caler le clic sur l'audio plutôt que sur le visuel."
                    ),
                }
            )
        elif late_pct >= 60.0:
            weaknesses.append(
                {
                    "category": "Timing récurrent",
                    "headline": f"Tendance au retard ({late_pct:.0f}% des 100/50)",
                    "metric_badge": f"{late_total} tard vs {early_total} tôt",
                    "detail": f"{late_pct:.0f} % de tes 100/50 tombent en retard (offset moyen {avg_offset:+.1f} ms) sur la session.",
                }
            )
            next_plan.append(
                {
                    "priority": 1,
                    "category": "Réactivité / Offset",
                    "headline": "Corriger le retard systématique",
                    "metric_badge": f"Offset moy. {avg_offset:+.1f} ms",
                    "recommendation": (
                        "Vérifie ton offset audio dans osu!lazer (teste -5 à -10 ms) et joue 2 maps d'échauffement "
                        "à AR confortable pour déclencher tes clics plus franchement."
                    ),
                }
            )
        elif avg_ur >= 155.0:
            target_ur = max(110, int(round(avg_ur * 0.84 / 5) * 5))
            weaknesses.append(
                {
                    "category": "Régularité (UR)",
                    "headline": f"UR moyen dispersé sur la session ({avg_ur:.0f})",
                    "metric_badge": f"UR moy. {avg_ur:.0f} · {early_total} tôt / {late_total} tard",
                    "detail": (
                        f"Ton UR moyen ({avg_ur:.0f}) s'étale des deux côtés ({early_total} tôt / {late_total} tard), "
                        f"ce qui plafonne ton accuracy moyenne à {avg_acc:.1f} %."
                    ),
                }
            )
            next_plan.append(
                {
                    "priority": 1,
                    "category": "Contrôle rythmique",
                    "headline": f"Descendre l'UR moyen sous {target_ur}",
                    "metric_badge": f"Cible UR < {target_ur}",
                    "recommendation": (
                        "Consacre les 10 premières minutes de la prochaine session à des maps 0.3–0.5★ sous ton max "
                        "avec pour seul objectif de dépasser 96 % d'accuracy."
                    ),
                }
            )

    # Pattern le plus coûteux de la session
    if valid_pats:
        worst_p_key, worst_p = max(valid_pats, key=lambda kv: kv[1]["errors"])
        if worst_p["errors"] >= 5:
            weaknesses.append(
                {
                    "category": f"Pattern coûteux · {worst_p['label']}",
                    "headline": f"{worst_p['label']} = {worst_p['error_share_pct']:.0f}% des erreurs",
                    "metric_badge": f"{worst_p['errors']} err · {worst_p['success_rate_pct']:.1f}% OK",
                    "detail": (
                        f"Sur toute la séance, les {worst_p['label'].lower()} concentrent {worst_p['errors']} erreurs "
                        f"({worst_p['c100']}×100, {worst_p['c50']}×50, {worst_p['miss']} miss)."
                    ),
                }
            )
            if worst_p_key == "burst_stream":
                next_plan.append(
                    {
                        "priority": len(next_plan) + 1,
                        "category": "Bursts & Streams",
                        "headline": "Consolider les bursts & transitions",
                        "metric_badge": f"{worst_p['errors']} err · {worst_p['mean_offset_ms']:+.0f} ms",
                        "recommendation": (
                            "Intègre 2–3 maps orientées bursts (5–9 notes) dans ta prochaine séance en surveillant "
                            "l'entrée et la sortie propres du pattern sans te crisper."
                        ),
                    }
                )
            elif worst_p_key == "jump":
                aim_hint = (
                    " (tendance under-aim)" if under_total > over_total + 1
                    else (" (tendance over-aim)" if over_total > under_total + 1 else "")
                )
                next_plan.append(
                    {
                        "priority": len(next_plan) + 1,
                        "category": "Aim & Jumps",
                        "headline": f"Fiabiliser l'aim sur les jumps{aim_hint}",
                        "metric_badge": f"{aim_misses_total} miss aim · {worst_p['miss']} miss jumps",
                        "recommendation": (
                            f"Travaille la lecture cible-par-cible sur des jumps espacés ({aim_misses_total} miss d'aim sur la session) "
                            f"en poussant ton curseur net jusqu'au centre du cercle."
                        ),
                    }
                )

    # Diagnostic Aim (under/over-aim cumulé sur la session)
    if aim_misses_total >= 4 and (under_total >= over_total + 2 or over_total >= under_total + 2):
        is_under = under_total > over_total
        weaknesses.append(
            {
                "category": "Direction d'Aim",
                "headline": f"{'Under-aim' if is_under else 'Over-aim'} dominant sur la séance",
                "metric_badge": f"{under_total} court · {over_total} long",
                "detail": (
                    f"Sur {aim_misses_total} miss d'aim analysés, tu finis majoritairement "
                    f"{'trop court (under-aim)' if is_under else 'trop loin (over-aim)'} sur les grands déplacements."
                ),
            }
        )
        next_plan.append(
            {
                "priority": len(next_plan) + 1,
                "category": "Calibrage Aim",
                "headline": "Corriger l'amplitude de snap" if is_under else "Stabiliser l'arrêt curseur",
                "metric_badge": f"{under_total if is_under else over_total} occurrences",
                "recommendation": (
                    "Fais 2 maps de jumps espacés en exagérant volontairement l'arrivée au centre du cercle avant de cliquer."
                    if is_under
                    else "Travaille des jumps à angles variés en freinant proprement ton curseur sur chaque cercle (vérifie ta sensibilité)."
                ),
            }
        )

    # Gestion des 50 sur la session
    if total_50 >= max(6, n * 2):
        weaknesses.append(
            {
                "category": "Jugements 50",
                "headline": f"{total_50} jugements 50 cumulés sur la séance",
                "metric_badge": f"{total_50}×50 · {n} maps",
                "detail": "Ces frappes très décalées (souvent des doubles ou transitions rapides mal lues) font chuter ton accuracy globale.",
            }
        )
        next_plan.append(
            {
                "priority": len(next_plan) + 1,
                "category": "Lecture de rythme",
                "headline": "Éliminer les 50 sur les transitions",
                "metric_badge": f"Cible < {max(2, total_50 // 2)} ×50",
                "recommendation": "Repère les patterns qui créent des 50 (triples/doubles/changements de rythme) et passe-les 2 minutes à 0.9× en Practice.",
            }
        )

    # Sliderbreaks récurrents
    if total_sb >= max(3, n):
        weaknesses.append(
            {
                "category": "Sliders",
                "headline": f"{total_sb} sliderbreaks sur la session",
                "metric_badge": f"{total_sb} SB · {total_sliders} sliders",
                "detail": "Tu lâches trop souvent tes sliders avant la fin ou tu rates le suivi de courbe, ce qui casse tes combos.",
            }
        )
        next_plan.append(
            {
                "priority": len(next_plan) + 1,
                "category": "Tenue Sliders",
                "headline": "Verrouiller les suivis de sliders",
                "metric_badge": f"Réduire {total_sb} SB",
                "recommendation": "Intègre 1–2 maps techniques orientées sliders rapides en accompagnant bien le sliderball jusqu'au bout.",
            }
        )

    # Fatigue intra-session
    if trend["status"] == "fatigue":
        weaknesses.append(
            {
                "category": "Endurance de session",
                "headline": "Baisse de précision en fin de séance",
                "metric_badge": f"Acc {trend['acc_delta']:+.1f}% · UR {trend['ur_delta']:+.0f}",
                "detail": trend["detail"],
            }
        )
        next_plan.append(
            {
                "priority": len(next_plan) + 1,
                "category": "Gestion d'énergie",
                "headline": "Structurer la durée de séance",
                "metric_badge": f"Chute {trend['acc_delta']:+.1f}%",
                "recommendation": "Coupe tes sessions par blocs de 25–30 min avec 5 min de pause pour garder ton pic de précision.",
            }
        )

    # Écart important entre pic et moyenne
    if n >= 3 and (best_acc["accuracy"] - avg_acc) >= 4.5:
        weaknesses.append(
            {
                "category": "Écart pic vs moyenne",
                "headline": f"Gros potentiel inexploité ({best_acc['accuracy']:.1f}% pic vs {avg_acc:.1f}% moy.)",
                "metric_badge": f"+{best_acc['accuracy'] - avg_acc:.1f}% de marge",
                "detail": (
                    f"Tu atteins {best_acc['accuracy']:.1f} % sur tes meilleures maps mais ta moyenne descend à {avg_acc:.1f} % : "
                    f"certaines maps sont peut-être un peu trop hautes en ★ pour consolider ta régularité."
                ),
            }
        )

    # Compléments si moins de 4 faiblesses ou objectifs
    if len(weaknesses) < 4:
        weaknesses.append(
            {
                "category": f"Compétence en retrait · {skill_labels[worst_skill[0]]}",
                "headline": f"{skill_labels[worst_skill[0]]} en dessous du reste ({worst_skill[1]:.0f}/100)",
                "metric_badge": f"{worst_skill[1]:.0f}/100 vs {best_skill[1]:.0f}/100",
                "detail": f"C'est ta compétence avec la plus grande marge de progression sur cette séance ({total_misses} miss cumulés).",
            }
        )

    if len(next_plan) < 4:
        next_plan.append(
            {
                "priority": len(next_plan) + 1,
                "category": f"Focus {skill_labels[worst_skill[0]]}",
                "headline": f"Remonter le {skill_labels[worst_skill[0]]} ({worst_skill[1]:.0f}/100)",
                "metric_badge": f"Objectif > {min(95, int(worst_skill[1] + 8))}/100",
                "recommendation": (
                    f"Choisis 3 maps ciblant ton {skill_labels[worst_skill[0]].lower()} à ta difficulté de confort "
                    f"pour rapprocher cette note de ton {skill_labels[best_skill[0]].lower()} ({best_skill[1]:.0f}/100)."
                ),
            }
        )
    if len(next_plan) < 4:
        next_plan.append(
            {
                "priority": len(next_plan) + 1,
                "category": "Routine d'échauffement",
                "headline": "Structurer 10 min d'échauffement ciblé",
                "metric_badge": f"Confort {max(3.5, max_star - 0.6):.1f}★",
                "recommendation": (
                    f"Démarre la prochaine séance par 2–3 maps autour de {max(3.5, max_star - 0.6):.1f}★ (acc > 96 %) "
                    f"avant d'attaquer tes maps de push à {max_star:.1f}★+."
                ),
            }
        )

    # Déduplication & renumérotation propre (4 à 5 items)
    def _dedup(items: list[dict[str, Any]], limit: int = 5) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for it in items:
            key = it["category"].lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(it)
            if len(out) >= limit:
                break
        return out

    strengths = _dedup(strengths, 5)
    weaknesses = _dedup(weaknesses, 5)
    next_plan = _dedup(next_plan, 5)
    for idx, p in enumerate(next_plan):
        p["priority"] = idx + 1

    verdict = (
        f"Séance de {n} map{'s' if n > 1 else ''} ({avg_acc:.1f} % moy., UR {avg_ur:.0f}) : "
        f"point fort sur le {skill_labels[best_skill[0]]} ({best_skill[1]:.0f}/100), "
        f"priorité suivante sur le {skill_labels[worst_skill[0]]} ({worst_skill[1]:.0f}/100)."
    )

    return strengths, weaknesses, next_plan, verdict
