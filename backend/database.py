"""Persistance locale SQLite pour l'historique des runs et la progression par compétence."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .config import DATA_DIR, DB_PATH


class CoachDatabase:
    def __init__(self, db_path: Path = DB_PATH) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def init_db(self) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'live',
                    beatmap_id INTEGER DEFAULT 0,
                    beatmap_checksum TEXT DEFAULT '',
                    title TEXT NOT NULL,
                    artist TEXT DEFAULT '',
                    version TEXT DEFAULT '',
                    mapper TEXT DEFAULT '',
                    mods TEXT DEFAULT '',
                    clock_rate REAL DEFAULT 1.0,
                    stars REAL DEFAULT 0.0,
                    ar REAL DEFAULT 0.0,
                    cs REAL DEFAULT 0.0,
                    od REAL DEFAULT 0.0,
                    bpm REAL DEFAULT 0.0,
                    score INTEGER DEFAULT 0,
                    accuracy REAL DEFAULT 0.0,
                    max_combo INTEGER DEFAULT 0,
                    count_300 INTEGER DEFAULT 0,
                    count_100 INTEGER DEFAULT 0,
                    count_50 INTEGER DEFAULT 0,
                    count_miss INTEGER DEFAULT 0,
                    slider_breaks INTEGER DEFAULT 0,
                    unstable_rate REAL DEFAULT 0.0,
                    mean_offset_ms REAL DEFAULT 0.0,
                    aim_score REAL DEFAULT 0.0,
                    tapping_score REAL DEFAULT 0.0,
                    reading_score REAL DEFAULT 0.0,
                    stamina_score REAL DEFAULT 0.0,
                    report_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_runs_created_at ON runs(created_at DESC)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS run_replays (
                    run_id INTEGER PRIMARY KEY,
                    size_bytes INTEGER NOT NULL,
                    payload BLOB NOT NULL
                )
                """
            )

    def save_run(self, report: dict[str, Any]) -> int:
        meta = report.get("metadata", {})
        summary = report.get("summary", {})
        skills = report.get("skill_scores", {})
        created_at = report.get("created_at") or datetime.now(timezone.utc).isoformat()
        report["created_at"] = created_at

        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO runs (
                    created_at, source, beatmap_id, beatmap_checksum,
                    title, artist, version, mapper, mods, clock_rate,
                    stars, ar, cs, od, bpm, score, accuracy, max_combo,
                    count_300, count_100, count_50, count_miss, slider_breaks,
                    unstable_rate, mean_offset_ms,
                    aim_score, tapping_score, reading_score, stamina_score,
                    report_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    created_at,
                    meta.get("source", "live"),
                    int(meta.get("beatmap_id", 0) or 0),
                    meta.get("beatmap_checksum", ""),
                    meta.get("title", "Unknown"),
                    meta.get("artist", ""),
                    meta.get("version", ""),
                    meta.get("mapper", ""),
                    meta.get("mods", ""),
                    float(meta.get("clock_rate", 1.0) or 1.0),
                    float(meta.get("stars", 0.0) or 0.0),
                    float(meta.get("ar", 0.0) or 0.0),
                    float(meta.get("cs", 0.0) or 0.0),
                    float(meta.get("od", 0.0) or 0.0),
                    float(meta.get("bpm_common", 0.0) or 0.0),
                    int(meta.get("score", 0) or 0),
                    float(meta.get("accuracy", 0.0) or 0.0),
                    int(meta.get("max_combo", 0) or 0),
                    int(meta.get("count_300", 0) or 0),
                    int(meta.get("count_100", 0) or 0),
                    int(meta.get("count_50", 0) or 0),
                    int(meta.get("count_miss", 0) or 0),
                    int(meta.get("slider_breaks", 0) or 0),
                    float(summary.get("global_ur", 0.0) or 0.0),
                    float(summary.get("mean_offset_ms", 0.0) or 0.0),
                    float(skills.get("aim", 0.0) or 0.0),
                    float(skills.get("tapping", 0.0) or 0.0),
                    float(skills.get("reading", 0.0) or 0.0),
                    float(skills.get("stamina", 0.0) or 0.0),
                    json.dumps(report, ensure_ascii=False),
                ),
            )
            run_id = int(cur.lastrowid)
            report["id"] = run_id
            conn.execute(
                "UPDATE runs SET report_json = ? WHERE id = ?",
                (json.dumps(report, ensure_ascii=False), run_id),
            )
            return run_id

    def get_recent_runs(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, created_at, source, title, artist, version, mods,
                       stars, bpm, accuracy, max_combo, count_300, count_100,
                       count_50, count_miss, slider_breaks, unstable_rate,
                       mean_offset_ms, aim_score, tapping_score, reading_score, stamina_score,
                       json_extract(report_json, '$.metadata.rank') AS rank
                FROM runs
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                item = dict(r)
                rk = str(item.get("rank") or "").upper().strip()
                if rk == "X":
                    rk = "SS"
                elif rk == "XH":
                    rk = "SSH"
                item["rank"] = rk
                out.append(item)
            return out

    def get_run_by_id(self, run_id: int) -> Optional[dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, report_json FROM runs WHERE id = ?", (run_id,)
            ).fetchone()
            if not row:
                return None
            data = json.loads(row["report_json"])
            data["id"] = row["id"]
            return data

    def update_run_report(self, run_id: int, report: dict[str, Any]) -> bool:
        report["id"] = run_id
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE runs SET report_json = ? WHERE id = ?",
                (json.dumps(report, ensure_ascii=False), run_id),
            )
            return cur.rowcount > 0

    def get_full_runs(self, limit: int = 120) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, report_json FROM runs ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            try:
                data = json.loads(row["report_json"])
                data["id"] = row["id"]
                out.append(data)
            except Exception:
                continue
        return out

    def get_recent_baseline(
        self,
        limit: int = 8,
        source: str = "live",
        exclude_run_id: Optional[int] = None,
    ) -> dict[str, Any]:
        with self._connect() as conn:
            if exclude_run_id is not None:
                rows = conn.execute(
                    """
                    SELECT accuracy, unstable_rate, stars, count_miss,
                           aim_score, tapping_score, reading_score, stamina_score
                    FROM runs
                    WHERE source = ? AND unstable_rate > 0 AND id != ?
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (source, exclude_run_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT accuracy, unstable_rate, stars, count_miss,
                           aim_score, tapping_score, reading_score, stamina_score
                    FROM runs
                    WHERE source = ? AND unstable_rate > 0
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (source, limit),
                ).fetchall()
        if not rows:
            return {"count": 0, "avg_acc": 0.0, "avg_ur": 0.0}
        n = len(rows)
        return {
            "count": n,
            "avg_acc": round(sum(float(r["accuracy"]) for r in rows) / n, 2),
            "avg_ur": round(sum(float(r["unstable_rate"]) for r in rows) / n, 1),
            "avg_stars": round(sum(float(r["stars"] or 0.0) for r in rows) / n, 2),
            "avg_misses": round(sum(int(r["count_miss"] or 0) for r in rows) / n, 1),
            "avg_skills": {
                "aim": round(sum(float(r["aim_score"] or 0.0) for r in rows) / n, 1),
                "tapping": round(sum(float(r["tapping_score"] or 0.0) for r in rows) / n, 1),
                "reading": round(sum(float(r["reading_score"] or 0.0) for r in rows) / n, 1),
                "stamina": round(sum(float(r["stamina_score"] or 0.0) for r in rows) / n, 1),
            },
        }

    def get_latest_run(self) -> Optional[dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, report_json FROM runs ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if not row:
                return None
            data = json.loads(row["report_json"])
            data["id"] = row["id"]
            return data

    def get_skill_progression(self, limit: int = 25) -> dict[str, Any]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, created_at, title, version, source, accuracy, unstable_rate,
                       aim_score, tapping_score, reading_score, stamina_score
                FROM runs
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

        points = [dict(r) for r in reversed(rows)]
        if not points:
            return {
                "count": 0,
                "averages": {"aim": 0.0, "tapping": 0.0, "reading": 0.0, "stamina": 0.0},
                "deltas": {"aim": 0.0, "tapping": 0.0, "reading": 0.0, "stamina": 0.0},
                "series": [],
            }

        def _avg(items: list[dict[str, Any]], key: str) -> float:
            if not items:
                return 0.0
            return round(sum(float(x[key]) for x in items) / len(items), 1)

        recent = points[-5:]
        older = points[:-5] if len(points) > 5 else points[:1]
        averages = {
            "aim": _avg(recent, "aim_score"),
            "tapping": _avg(recent, "tapping_score"),
            "reading": _avg(recent, "reading_score"),
            "stamina": _avg(recent, "stamina_score"),
        }
        deltas = {
            "aim": round(averages["aim"] - _avg(older, "aim_score"), 1),
            "tapping": round(averages["tapping"] - _avg(older, "tapping_score"), 1),
            "reading": round(averages["reading"] - _avg(older, "reading_score"), 1),
            "stamina": round(averages["stamina"] - _avg(older, "stamina_score"), 1),
        }
        return {
            "count": len(points),
            "averages": averages,
            "deltas": deltas,
            "series": points,
        }

    def delete_run(self, run_id: int) -> bool:
        with self._connect() as conn:
            conn.execute("DELETE FROM run_replays WHERE run_id = ?", (run_id,))
            cur = conn.execute("DELETE FROM runs WHERE id = ?", (run_id,))
            return cur.rowcount > 0

    def save_replay(self, run_id: int, blob: bytes) -> int:
        size = len(blob)
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO run_replays (run_id, size_bytes, payload) VALUES (?, ?, ?)",
                (run_id, size, blob),
            )
        return size

    def get_replay_blob(self, run_id: int) -> Optional[tuple[bytes, int]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload, size_bytes FROM run_replays WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            if not row:
                return None
            return bytes(row["payload"]), int(row["size_bytes"])

    def has_replay(self, run_id: int) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM run_replays WHERE run_id = ? LIMIT 1", (run_id,)
            ).fetchone()
            return row is not None

    def get_map_replay_siblings(self, run_id: int) -> list[dict[str, Any]]:
        """Retourne les autres essais possédant un replay sur la même map (pour le Mode Ghost)."""
        with self._connect() as conn:
            base = conn.execute(
                "SELECT title, version FROM runs WHERE id = ?", (run_id,)
            ).fetchone()
            if not base:
                return []
            t_norm = str(base["title"] or "").strip().lower()
            v_norm = str(base["version"] or "").strip().lower()
            rows = conn.execute(
                """
                SELECT r.id, r.created_at, r.mods, r.accuracy, r.unstable_rate,
                       r.count_miss, r.slider_breaks, r.max_combo,
                       json_extract(r.report_json, '$.metadata.rank') AS rank
                FROM runs r
                INNER JOIN run_replays rp ON rp.run_id = r.id
                WHERE LOWER(TRIM(r.title)) = ? AND LOWER(TRIM(r.version)) = ?
                ORDER BY r.id ASC
                """,
                (t_norm, v_norm),
            ).fetchall()

        siblings: list[dict[str, Any]] = []
        for idx, r in enumerate(rows):
            rid = int(r["id"])
            if rid == run_id:
                continue
            acc = round(float(r["accuracy"] or 0.0), 2)
            misses = int(r["count_miss"] or 0)
            siblings.append(
                {
                    "id": rid,
                    "attempt": idx + 1,
                    "created_at": r["created_at"],
                    "mods": r["mods"] or "NM",
                    "rank": self._normalize_rank(r["rank"], acc, misses),
                    "accuracy": acc,
                    "unstable_rate": round(float(r["unstable_rate"] or 0.0), 1),
                    "count_miss": misses,
                    "slider_breaks": int(r["slider_breaks"] or 0),
                    "max_combo": int(r["max_combo"] or 0),
                }
            )
        return siblings

    @staticmethod
    def _normalize_rank(raw_rank: Any, acc: float, misses: int) -> str:
        rk = str(raw_rank or "").upper().strip()
        if rk == "X":
            rk = "SS"
        elif rk == "XH":
            rk = "SSH"
        if rk in ("SSH", "SS", "SH", "S", "A", "B", "C", "D"):
            return rk
        if acc >= 100.0:
            return "SS"
        if acc >= 95.0 and misses == 0:
            return "S"
        if acc >= 90.0:
            return "A"
        if acc >= 80.0:
            return "B"
        if acc >= 70.0:
            return "C"
        return "D"

    def get_played_maps(self, include_simulation: bool = True) -> list[dict[str, Any]]:
        """Liste toutes les maps (titre + difficulté) déjà jouées avec records et tendance d'évolution."""
        rank_order = {"SSH": 8, "SS": 7, "SH": 6, "S": 5, "A": 4, "B": 3, "C": 2, "D": 1}
        with self._connect() as conn:
            where = "" if include_simulation else "WHERE source != 'simulation'"
            rows = conn.execute(
                f"""
                SELECT id, created_at, source, title, artist, version, mapper, mods,
                       stars, ar, cs, od, bpm, accuracy, max_combo, count_miss,
                       unstable_rate, json_extract(report_json, '$.metadata.rank') AS rank
                FROM runs
                {where}
                ORDER BY id ASC
                """
            ).fetchall()

        grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for r in rows:
            item = dict(r)
            key = (str(item.get("title") or "").strip().lower(), str(item.get("version") or "").strip().lower())
            grouped.setdefault(key, []).append(item)

        maps_out: list[dict[str, Any]] = []
        for (_, _), grp in grouped.items():
            first = grp[0]
            latest = grp[-1]
            accs = [float(x["accuracy"] or 0.0) for x in grp]
            valid_urs = [float(x["unstable_rate"] or 0.0) for x in grp if float(x["unstable_rate"] or 0.0) > 0]
            combos = [int(x["max_combo"] or 0) for x in grp]
            misses_list = [int(x["count_miss"] or 0) for x in grp]
            ranks = [self._normalize_rank(x.get("rank"), float(x["accuracy"] or 0.0), int(x["count_miss"] or 0)) for x in grp]
            best_rank = max(ranks, key=lambda rk: rank_order.get(rk, 0))

            acc_delta = round(accs[-1] - accs[0], 2) if len(grp) >= 2 else 0.0
            ur_delta = round(valid_urs[-1] - valid_urs[0], 1) if len(valid_urs) >= 2 else 0.0
            miss_delta = int(misses_list[-1] - misses_list[0]) if len(grp) >= 2 else 0

            maps_out.append(
                {
                    "title": latest.get("title") or "",
                    "artist": latest.get("artist") or "",
                    "version": latest.get("version") or "",
                    "mapper": latest.get("mapper") or "",
                    "source": latest.get("source") or "live",
                    "stars": round(float(latest.get("stars") or 0.0), 2),
                    "ar": round(float(latest.get("ar") or 0.0), 1),
                    "cs": round(float(latest.get("cs") or 0.0), 1),
                    "od": round(float(latest.get("od") or 0.0), 1),
                    "bpm": round(float(latest.get("bpm") or 0.0), 0),
                    "run_count": len(grp),
                    "best_rank": best_rank,
                    "best_accuracy": round(max(accs), 2),
                    "latest_accuracy": round(accs[-1], 2),
                    "best_ur": round(min(valid_urs), 1) if valid_urs else 0.0,
                    "best_combo": max(combos),
                    "min_misses": min(misses_list),
                    "acc_delta": acc_delta,
                    "ur_delta": ur_delta,
                    "miss_delta": miss_delta,
                    "last_played_at": latest.get("created_at") or "",
                    "last_run_id": int(latest["id"]),
                }
            )

        maps_out.sort(key=lambda m: (m["run_count"], m["last_run_id"]), reverse=True)
        return maps_out

    def get_map_history(self, title: str, version: str = "") -> dict[str, Any]:
        """Retourne toutes les runs chronologiques sur une map précise + records & bilan d'amélioration."""
        rank_order = {"SSH": 8, "SS": 7, "SH": 6, "S": 5, "A": 4, "B": 3, "C": 2, "D": 1}
        t_norm = title.strip().lower()
        v_norm = version.strip().lower()

        with self._connect() as conn:
            if v_norm:
                rows = conn.execute(
                    """
                    SELECT id, created_at, source, title, artist, version, mapper, mods,
                           stars, ar, cs, od, bpm, score, accuracy, max_combo,
                           count_300, count_100, count_50, count_miss, slider_breaks,
                           unstable_rate, mean_offset_ms,
                           aim_score, tapping_score, reading_score, stamina_score,
                           json_extract(report_json, '$.metadata.rank') AS rank,
                           EXISTS(SELECT 1 FROM run_replays rp WHERE rp.run_id = runs.id) AS has_replay
                    FROM runs
                    WHERE LOWER(TRIM(title)) = ? AND LOWER(TRIM(version)) = ?
                    ORDER BY id ASC
                    """,
                    (t_norm, v_norm),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT id, created_at, source, title, artist, version, mapper, mods,
                           stars, ar, cs, od, bpm, score, accuracy, max_combo,
                           count_300, count_100, count_50, count_miss, slider_breaks,
                           unstable_rate, mean_offset_ms,
                           aim_score, tapping_score, reading_score, stamina_score,
                           json_extract(report_json, '$.metadata.rank') AS rank,
                           EXISTS(SELECT 1 FROM run_replays rp WHERE rp.run_id = runs.id) AS has_replay
                    FROM runs
                    WHERE LOWER(TRIM(title)) = ?
                    ORDER BY id ASC
                    """,
                    (t_norm,),
                ).fetchall()

        if not rows:
            return {"empty": True, "runs": []}

        runs: list[dict[str, Any]] = []
        for idx, r in enumerate(rows):
            item = dict(r)
            item["attempt"] = idx + 1
            item["rank"] = self._normalize_rank(item.get("rank"), float(item["accuracy"] or 0.0), int(item["count_miss"] or 0))
            item["accuracy"] = round(float(item["accuracy"] or 0.0), 2)
            item["unstable_rate"] = round(float(item["unstable_rate"] or 0.0), 1)
            item["mean_offset_ms"] = round(float(item["mean_offset_ms"] or 0.0), 1)
            item["stars"] = round(float(item["stars"] or 0.0), 2)
            item["has_replay"] = bool(item.get("has_replay"))
            runs.append(item)

        best_acc_run = max(runs, key=lambda x: (x["accuracy"], -int(x["count_miss"] or 0)))
        valid_ur_runs = [x for x in runs if x["unstable_rate"] > 0]
        best_ur_run = min(valid_ur_runs, key=lambda x: x["unstable_rate"]) if valid_ur_runs else None
        best_combo_run = max(runs, key=lambda x: int(x["max_combo"] or 0))
        min_miss_val = min(int(x["count_miss"] or 0) for x in runs)
        best_rank = max((x["rank"] for x in runs), key=lambda rk: rank_order.get(rk, 0))

        for i, item in enumerate(runs):
            item["is_pb_acc"] = item["id"] == best_acc_run["id"]
            item["is_pb_ur"] = best_ur_run is not None and item["id"] == best_ur_run["id"]
            item["is_pb_combo"] = item["id"] == best_combo_run["id"] and int(item["max_combo"] or 0) > 0
            if i > 0:
                prev = runs[i - 1]
                item["acc_diff_prev"] = round(item["accuracy"] - prev["accuracy"], 2)
                item["ur_diff_prev"] = (
                    round(item["unstable_rate"] - prev["unstable_rate"], 1)
                    if item["unstable_rate"] > 0 and prev["unstable_rate"] > 0
                    else None
                )
                item["miss_diff_prev"] = int(item["count_miss"] or 0) - int(prev["count_miss"] or 0)
            else:
                item["acc_diff_prev"] = None
                item["ur_diff_prev"] = None
                item["miss_diff_prev"] = None

        first = runs[0]
        latest = runs[-1]
        n = len(runs)
        acc_delta = round(latest["accuracy"] - first["accuracy"], 2) if n >= 2 else 0.0
        best_acc_gain = round(best_acc_run["accuracy"] - first["accuracy"], 2) if n >= 2 else 0.0
        ur_delta = (
            round(valid_ur_runs[-1]["unstable_rate"] - valid_ur_runs[0]["unstable_rate"], 1)
            if len(valid_ur_runs) >= 2
            else 0.0
        )
        miss_delta = int(latest["count_miss"] or 0) - int(first["count_miss"] or 0) if n >= 2 else 0
        combo_delta = int(latest["max_combo"] or 0) - int(first["max_combo"] or 0) if n >= 2 else 0

        if n == 1:
            trend_status = "single"
            trend_label = "1er essai enregistré"
            verdict = (
                f"Premier repère enregistré sur {latest['title']} [{latest['version']}] : "
                f"{latest['accuracy']:.2f} % ({latest['rank']}), UR {latest['unstable_rate']:.1f}, "
                f"{latest['count_miss']} miss. Rejoue cette map pour suivre ta courbe de progression ici !"
            )
        else:
            score_gain = (1 if acc_delta >= 0.8 else (-1 if acc_delta <= -1.2 else 0)) + (
                1 if ur_delta <= -8.0 else (-1 if ur_delta >= 12.0 else 0)
            ) + (1 if miss_delta <= -2 else (-1 if miss_delta >= 3 else 0))

            if score_gain >= 1 or best_acc_gain >= 1.5:
                trend_status = "improving"
                trend_label = "En progression"
            elif score_gain <= -2:
                trend_status = "declining"
                trend_label = "En retrait récent"
            else:
                trend_status = "steady"
                trend_label = "Niveau stable"

            parts: list[str] = [
                f"Sur {n} essais, ton accuracy passe de {first['accuracy']:.2f} % à {latest['accuracy']:.2f} % ({acc_delta:+.2f} %, pic à {best_acc_run['accuracy']:.2f} %)"
            ]
            if len(valid_ur_runs) >= 2:
                parts.append(f"ton UR évolue de {ur_delta:+.1f} (meilleur : {best_ur_run['unstable_rate']:.1f})")
            parts.append(f"et tes miss passent de {first['count_miss']} à {latest['count_miss']} (min : {min_miss_val}).")
            verdict = ", ".join(parts[:-1]) + " " + parts[-1]

        return {
            "empty": False,
            "map": {
                "title": latest["title"],
                "artist": latest["artist"],
                "version": latest["version"],
                "mapper": latest["mapper"],
                "source": latest["source"],
                "stars": latest["stars"],
                "ar": round(float(latest["ar"] or 0.0), 1),
                "cs": round(float(latest["cs"] or 0.0), 1),
                "od": round(float(latest["od"] or 0.0), 1),
                "bpm": round(float(latest["bpm"] or 0.0), 0),
                "run_count": n,
            },
            "records": {
                "best_rank": best_rank,
                "best_accuracy": best_acc_run["accuracy"],
                "best_acc_run_id": best_acc_run["id"],
                "best_ur": best_ur_run["unstable_rate"] if best_ur_run else 0.0,
                "best_ur_run_id": best_ur_run["id"] if best_ur_run else None,
                "best_combo": int(best_combo_run["max_combo"] or 0),
                "min_misses": min_miss_val,
            },
            "progression": {
                "acc_delta": acc_delta,
                "best_acc_gain": best_acc_gain,
                "ur_delta": ur_delta,
                "miss_delta": miss_delta,
                "combo_delta": combo_delta,
                "trend_status": trend_status,
                "trend_label": trend_label,
                "verdict": verdict,
            },
            "runs": runs,
        }
