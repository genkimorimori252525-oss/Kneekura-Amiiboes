"""Local SQLite League Manager foundation (docs/LEAGUE-MANAGER.md).

Implements L0/L1/L3 core invariants:
- Fighter IDs are independent of character and nickname (supports multiple
  individuals of the same character).
- Preserves initial league snapshot separately from later promotion/relegation.
- Strictly separates vanilla vs. hyper competition modes.
- Strictly rejects synthetic telemetry from official league standings.
- Prevents double counting via unique match_id and handles crash/undetermined
  matches without guessing winners.
- Supports audited league promotion/relegation with full rollback.
- Computes League One vs. League 2/3 profile comparisons with overall and
  per-character stratification, sample size, missing count, SD, and Hedges' g.
"""

from __future__ import annotations

import json
import math
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean, median, stdev
from typing import Any

VALID_COMPETITION_MODES = frozenset({"vanilla", "hyper"})
VALID_DATA_ORIGINS = frozenset({"extracted", "manual"})


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _hedges_g(group_a: list[float], group_b: list[float]) -> float | None:
    n1, n2 = len(group_a), len(group_b)
    if n1 < 2 or n2 < 2:
        return None
    s1, s2 = stdev(group_a), stdev(group_b)
    pooled_var = ((n1 - 1) * (s1 ** 2) + (n2 - 1) * (s2 ** 2)) / (n1 + n2 - 2)
    if pooled_var <= 0.0:
        return 0.0
    d = (mean(group_a) - mean(group_b)) / math.sqrt(pooled_var)
    # Small-sample bias correction (Hedges' J)
    df = n1 + n2 - 2
    correction = 1.0 - (3.0 / max(1.0, 4.0 * df - 1.0))
    return round(d * correction, 4)


class LeagueManager:
    """SQLite-backed manager for amiibo individuals, profiles, matches, and standings."""

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS fighters (
                    fighter_id TEXT PRIMARY KEY,
                    character TEXT NOT NULL,
                    label TEXT NOT NULL,
                    initial_league TEXT NOT NULL,
                    current_league TEXT NOT NULL,
                    original_sha256 TEXT,
                    notes TEXT DEFAULT '',
                    created_utc TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS league_snapshots (
                    snapshot_id TEXT PRIMARY KEY,
                    label TEXT NOT NULL,
                    created_utc TEXT NOT NULL,
                    assignments_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS fighter_profiles (
                    profile_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    fighter_id TEXT NOT NULL REFERENCES fighters(fighter_id),
                    dump_sha256 TEXT,
                    data_origin TEXT NOT NULL,
                    personality TEXT,
                    level_experience INTEGER,
                    spirit_type TEXT,
                    profile_json TEXT NOT NULL,
                    recorded_utc TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS match_jobs (
                    match_id TEXT PRIMARY KEY,
                    competition_mode TEXT NOT NULL,
                    league_name TEXT NOT NULL,
                    official INTEGER NOT NULL,
                    data_source TEXT NOT NULL,
                    fighter_a_id TEXT NOT NULL REFERENCES fighters(fighter_id),
                    fighter_b_id TEXT NOT NULL REFERENCES fighters(fighter_id),
                    winner_fighter_id TEXT REFERENCES fighters(fighter_id),
                    outcome_status TEXT NOT NULL,
                    outcome_reason TEXT NOT NULL,
                    precision_valid INTEGER NOT NULL,
                    engine_build TEXT NOT NULL,
                    game_build_id TEXT NOT NULL,
                    ai_config_json TEXT NOT NULL,
                    recorded_utc TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS league_movements (
                    movement_id TEXT PRIMARY KEY,
                    reason TEXT NOT NULL,
                    applied_utc TEXT NOT NULL,
                    rolled_back INTEGER NOT NULL DEFAULT 0,
                    changes_json TEXT NOT NULL
                );
                """
            )

    def register_fighter(
        self,
        *,
        fighter_id: str,
        character: str,
        label: str,
        initial_league: str,
        original_sha256: str | None = None,
        notes: str = "",
    ) -> dict[str, Any]:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO fighters (
                    fighter_id, character, label, initial_league, current_league,
                    original_sha256, notes, created_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    fighter_id,
                    character,
                    label,
                    initial_league,
                    initial_league,
                    original_sha256,
                    notes,
                    _utc_now(),
                ),
            )
        return self.get_fighter(fighter_id)

    def get_fighter(self, fighter_id: str) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM fighters WHERE fighter_id = ?", (fighter_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Unknown fighter_id: {fighter_id}")
            return dict(row)

    def list_fighters(
        self, *, league: str | None = None, character: str | None = None
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM fighters WHERE 1=1"
        params: list[Any] = []
        if league is not None:
            query += " AND current_league = ?"
            params.append(league)
        if character is not None:
            query += " AND character = ?"
            params.append(character)
        query += " ORDER BY current_league, character, fighter_id"
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(query, params).fetchall()]

    def create_league_snapshot(self, snapshot_id: str, label: str) -> dict[str, Any]:
        fighters = self.list_fighters()
        assignments = {f["fighter_id"]: f["current_league"] for f in fighters}
        now = _utc_now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO league_snapshots (snapshot_id, label, created_utc, assignments_json)
                VALUES (?, ?, ?, ?)
                """,
                (snapshot_id, label, now, json.dumps(assignments, ensure_ascii=False)),
            )
        return {"snapshot_id": snapshot_id, "label": label, "created_utc": now, "count": len(assignments)}

    def attach_profile(
        self,
        fighter_id: str,
        profile: dict[str, Any],
        *,
        data_origin: str = "extracted",
    ) -> int:
        if data_origin not in VALID_DATA_ORIGINS:
            raise ValueError(f"Invalid data_origin: {data_origin!r}")
        self.get_fighter(fighter_id)
        summary = profile.get("summary", {})
        meta = profile.get("source_metadata", {})
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO fighter_profiles (
                    fighter_id, dump_sha256, data_origin, personality,
                    level_experience, spirit_type, profile_json, recorded_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    fighter_id,
                    meta.get("sha256"),
                    data_origin,
                    summary.get("personality"),
                    summary.get("level_experience"),
                    summary.get("spirit_type"),
                    json.dumps(profile, ensure_ascii=False),
                    _utc_now(),
                ),
            )
            return int(cur.lastrowid)

    def record_match_result(
        self,
        *,
        match_id: str,
        competition_mode: str,
        league_name: str,
        official: bool,
        data_source: str,
        fighter_a_id: str,
        fighter_b_id: str,
        winner_fighter_id: str | None,
        outcome_status: str,
        outcome_reason: str = "ok",
        precision_valid: bool = True,
        engine_build: str = "unknown",
        game_build_id: str = "unknown",
        ai_config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if competition_mode not in VALID_COMPETITION_MODES:
            raise ValueError(f"Invalid competition_mode: {competition_mode!r}")
        if official and data_source != "live_game":
            raise ValueError(
                "Synthetic or non-live matches cannot be recorded as official league results."
            )
        if outcome_status == "confirmed" and winner_fighter_id not in (fighter_a_id, fighter_b_id):
            raise ValueError("Confirmed match must identify either fighter_a_id or fighter_b_id as winner.")
        if outcome_status != "confirmed":
            winner_fighter_id = None

        with self._connect() as conn:
            existing = conn.execute(
                "SELECT match_id FROM match_jobs WHERE match_id = ?", (match_id,)
            ).fetchone()
            if existing is not None:
                raise ValueError(f"Duplicate match_id rejected to prevent double counting: {match_id}")
            conn.execute(
                """
                INSERT INTO match_jobs (
                    match_id, competition_mode, league_name, official, data_source,
                    fighter_a_id, fighter_b_id, winner_fighter_id, outcome_status,
                    outcome_reason, precision_valid, engine_build, game_build_id,
                    ai_config_json, recorded_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    match_id,
                    competition_mode,
                    league_name,
                    1 if official else 0,
                    data_source,
                    fighter_a_id,
                    fighter_b_id,
                    winner_fighter_id,
                    outcome_status,
                    outcome_reason,
                    1 if precision_valid else 0,
                    engine_build,
                    game_build_id,
                    json.dumps(ai_config or {}, ensure_ascii=False),
                    _utc_now(),
                ),
            )
        return {"match_id": match_id, "outcome_status": outcome_status, "recorded": True}

    def get_standings(
        self,
        *,
        competition_mode: str,
        league_name: str | None = None,
        official_only: bool = True,
    ) -> list[dict[str, Any]]:
        if competition_mode not in VALID_COMPETITION_MODES:
            raise ValueError(f"Invalid competition_mode: {competition_mode!r}")

        fighters = self.list_fighters(league=league_name)
        table: dict[str, dict[str, Any]] = {
            f["fighter_id"]: {
                "fighter_id": f["fighter_id"],
                "character": f["character"],
                "label": f["label"],
                "league": f["current_league"],
                "wins": 0,
                "losses": 0,
                "undetermined": 0,
                "confirmed_matches": 0,
                "win_rate": None,
            }
            for f in fighters
        }

        query = "SELECT * FROM match_jobs WHERE competition_mode = ?"
        params: list[Any] = [competition_mode]
        if official_only:
            query += " AND official = 1 AND data_source = 'live_game'"
        if league_name is not None:
            query += " AND league_name = ?"
            params.append(league_name)

        with self._connect() as conn:
            for row in conn.execute(query, params).fetchall():
                fa, fb = row["fighter_a_id"], row["fighter_b_id"]
                status = row["outcome_status"]
                winner = row["winner_fighter_id"]
                for fid in (fa, fb):
                    if fid not in table:
                        continue
                    if status != "confirmed":
                        table[fid]["undetermined"] += 1
                    else:
                        table[fid]["confirmed_matches"] += 1
                        if winner == fid:
                            table[fid]["wins"] += 1
                        else:
                            table[fid]["losses"] += 1

        rows = list(table.values())
        for item in rows:
            if item["confirmed_matches"] > 0:
                item["win_rate"] = round(item["wins"] / item["confirmed_matches"], 4)
        rows.sort(
            key=lambda r: (
                r["wins"],
                r["win_rate"] if r["win_rate"] is not None else -1.0,
                -r["losses"],
                r["fighter_id"],
            ),
            reverse=True,
        )
        return rows

    def apply_league_movements(
        self,
        *,
        movement_id: str,
        reason: str,
        moves: dict[str, str],
    ) -> dict[str, Any]:
        """Apply promotion/relegation atomically with rollback audit history."""
        changes: list[dict[str, str]] = []
        with self._connect() as conn:
            for fighter_id, new_league in moves.items():
                row = conn.execute(
                    "SELECT current_league FROM fighters WHERE fighter_id = ?",
                    (fighter_id,),
                ).fetchone()
                if row is None:
                    raise KeyError(f"Unknown fighter_id: {fighter_id}")
                old_league = row["current_league"]
                changes.append(
                    {
                        "fighter_id": fighter_id,
                        "from_league": old_league,
                        "to_league": new_league,
                    }
                )
                conn.execute(
                    "UPDATE fighters SET current_league = ? WHERE fighter_id = ?",
                    (new_league, fighter_id),
                )
            conn.execute(
                """
                INSERT INTO league_movements (movement_id, reason, applied_utc, rolled_back, changes_json)
                VALUES (?, ?, ?, 0, ?)
                """,
                (movement_id, reason, _utc_now(), json.dumps(changes, ensure_ascii=False)),
            )
        return {"movement_id": movement_id, "applied_count": len(changes), "changes": changes}

    def rollback_league_movement(self, movement_id: str) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM league_movements WHERE movement_id = ?", (movement_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Unknown movement_id: {movement_id}")
            if row["rolled_back"]:
                raise ValueError(f"Movement {movement_id} already rolled back")
            changes = json.loads(row["changes_json"])
            for ch in changes:
                conn.execute(
                    "UPDATE fighters SET current_league = ? WHERE fighter_id = ?",
                    (ch["from_league"], ch["fighter_id"]),
                )
            conn.execute(
                "UPDATE league_movements SET rolled_back = 1 WHERE movement_id = ?",
                (movement_id,),
            )
        return {"movement_id": movement_id, "rolled_back": True, "reverted_count": len(changes)}

    def compare_leagues(
        self,
        group_a_leagues: list[str],
        group_b_leagues: list[str],
        *,
        param_names: list[str],
        use_initial_league: bool = True,
        extracted_only: bool = True,
    ) -> dict[str, Any]:
        """Compare numeric profile parameters between league groups overall and per character."""
        league_col = "initial_league" if use_initial_league else "current_league"
        origin_clause = "AND p.data_origin = 'extracted'" if extracted_only else ""

        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT f.fighter_id, f.character, f.{league_col} AS league_name, p.profile_json
                FROM fighters f
                LEFT JOIN fighter_profiles p ON p.profile_id = (
                    SELECT MAX(p2.profile_id)
                    FROM fighter_profiles p2
                    WHERE p2.fighter_id = f.fighter_id
                    {origin_clause.replace('p.', 'p2.')}
                )
                """
            ).fetchall()

        records: list[dict[str, Any]] = []
        for r in rows:
            field_vals: dict[str, float] = {}
            if r["profile_json"]:
                prof = json.loads(r["profile_json"])
                for f in prof.get("fields", []):
                    if f.get("status") == "ok" and isinstance(f.get("converted_value"), (int, float)):
                        field_vals[f["internal_name"]] = float(f["converted_value"])
            records.append(
                {
                    "fighter_id": r["fighter_id"],
                    "character": r["character"],
                    "league": r["league_name"],
                    "values": field_vals,
                }
            )

        def summarize_subset(subset: list[dict[str, Any]]) -> dict[str, Any]:
            group_a = [rec for rec in subset if rec["league"] in group_a_leagues]
            group_b = [rec for rec in subset if rec["league"] in group_b_leagues]
            params_out: dict[str, Any] = {}
            for pname in param_names:
                vals_a = [rec["values"][pname] for rec in group_a if pname in rec["values"]]
                vals_b = [rec["values"][pname] for rec in group_b if pname in rec["values"]]
                params_out[pname] = {
                    "group_a": {
                        "n": len(vals_a),
                        "missing": len(group_a) - len(vals_a),
                        "mean": round(mean(vals_a), 4) if vals_a else None,
                        "median": round(median(vals_a), 4) if vals_a else None,
                        "stdev": round(stdev(vals_a), 4) if len(vals_a) >= 2 else None,
                    },
                    "group_b": {
                        "n": len(vals_b),
                        "missing": len(group_b) - len(vals_b),
                        "mean": round(mean(vals_b), 4) if vals_b else None,
                        "median": round(median(vals_b), 4) if vals_b else None,
                        "stdev": round(stdev(vals_b), 4) if len(vals_b) >= 2 else None,
                    },
                    "mean_diff_a_minus_b": (
                        round(mean(vals_a) - mean(vals_b), 4) if vals_a and vals_b else None
                    ),
                    "hedges_g": _hedges_g(vals_a, vals_b),
                }
            return {
                "group_a_fighters": len(group_a),
                "group_b_fighters": len(group_b),
                "parameters": params_out,
            }

        by_char: dict[str, Any] = {}
        for ch in sorted({rec["character"] for rec in records}):
            sub = [rec for rec in records if rec["character"] == ch]
            if any(r["league"] in group_a_leagues for r in sub) and any(
                r["league"] in group_b_leagues for r in sub
            ):
                by_char[ch] = summarize_subset(sub)

        return {
            "group_a_leagues": group_a_leagues,
            "group_b_leagues": group_b_leagues,
            "stratification_key": league_col,
            "multiple_comparisons_tested": len(param_names),
            "caution": (
                "Observational comparison across selected league tiers; correlation "
                "does not establish causation. Adjust interpretation for multiple comparisons."
            ),
            "overall": summarize_subset(records),
            "by_character": by_char,
        }
