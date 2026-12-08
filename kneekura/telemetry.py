"""Telemetry contract, validator, JSONL collector, and synthetic generator.

Implements the schema and quality rules defined in docs/RYUJINX-DEBUG-LAB.md:
- Strict separation between live_game and synthetic data sources.
- Monotonic sequence and game_frame gap detection.
- Separate quality judgments for match outcome confirmation vs. frame precision.
- Never fabricates missing/unobserved fields (preserved as None / UNKNOWN).
- Never exposes physical amiibo UIDs (uses local_instance_id only).
"""

from __future__ import annotations

import json
import math
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

SCHEMA_VERSION = "1.0"

VALID_MODES = frozenset({"league", "research", "ai_trace", "breakpoint"})
VALID_CONTROL_KINDS = frozenset({"FP", "CPU", "HUMAN", "UNKNOWN"})
VALID_DATA_SOURCES = frozenset({"live_game", "synthetic"})
VALID_EVENT_TYPES = frozenset(
    {
        "match_start",
        "match_end",
        "frame_state",
        "state_change",
        "input",
        "hit",
        "stock_loss",
        "target_change",
        "ai_decision",
        "learning_update",
        "nfp_scan",
        "nfp_remove",
        "nfp_read",
        "nfp_write",
        "nfp_flush",
        "capture_gap",
        "crash",
    }
)

REQUIRED_HEADER_FIELDS = (
    "schema_version",
    "match_id",
    "sequence",
    "game_frame",
    "host_monotonic_ns",
    "engine_build",
    "game_build_id",
    "probe_build",
    "mode",
    "event_type",
    "data_source",
)


class TelemetryValidationError(ValueError):
    """Raised when a telemetry event violates the schema contract."""


def validate_event(event: dict[str, Any]) -> None:
    """Validate an event dictionary against the Amiibo Debug Lab contract."""
    if not isinstance(event, dict):
        raise TelemetryValidationError("Event must be a JSON object")

    for key in REQUIRED_HEADER_FIELDS:
        if key not in event:
            raise TelemetryValidationError(f"Missing required header field: {key}")

    if event["schema_version"] != SCHEMA_VERSION:
        raise TelemetryValidationError(
            f"Unsupported schema_version: {event['schema_version']!r}"
        )
    if not isinstance(event["match_id"], str) or not event["match_id"].strip():
        raise TelemetryValidationError("match_id must be a non-empty string")
    if not isinstance(event["sequence"], int) or isinstance(event["sequence"], bool) or event["sequence"] < 0:
        raise TelemetryValidationError("sequence must be a non-negative integer")
    if event["game_frame"] is not None:
        if (
            not isinstance(event["game_frame"], int)
            or isinstance(event["game_frame"], bool)
            or event["game_frame"] < 0
        ):
            raise TelemetryValidationError("game_frame must be None or a non-negative integer")
    if (
        not isinstance(event["host_monotonic_ns"], int)
        or isinstance(event["host_monotonic_ns"], bool)
        or event["host_monotonic_ns"] < 0
    ):
        raise TelemetryValidationError("host_monotonic_ns must be a non-negative integer")
    for text_field in ("engine_build", "game_build_id", "probe_build"):
        if not isinstance(event[text_field], str) or not event[text_field]:
            raise TelemetryValidationError(f"{text_field} must be a non-empty string")
    if event["mode"] not in VALID_MODES:
        raise TelemetryValidationError(f"Invalid mode: {event['mode']!r}")
    if event["event_type"] not in VALID_EVENT_TYPES:
        raise TelemetryValidationError(f"Invalid event_type: {event['event_type']!r}")
    if event["data_source"] not in VALID_DATA_SOURCES:
        raise TelemetryValidationError(f"Invalid data_source: {event['data_source']!r}")

    payload = event.get("payload", {})
    if not isinstance(payload, dict):
        raise TelemetryValidationError("payload must be a dictionary")

    # Guard against accidental exposure of physical UID fields.
    for forbidden in ("uid", "uid_hex", "physical_uid", "tag_uid"):
        if forbidden in event or forbidden in payload:
            raise TelemetryValidationError(
                f"Forbidden physical identifier field present: {forbidden}"
            )

    fighters = payload.get("fighters")
    if fighters is not None:
        if not isinstance(fighters, list):
            raise TelemetryValidationError("payload.fighters must be a list")
        for fighter in fighters:
            if not isinstance(fighter, dict):
                raise TelemetryValidationError("Each fighter state must be a dict")
            if "slot" not in fighter or not isinstance(fighter["slot"], int):
                raise TelemetryValidationError("Fighter state requires integer slot")
            ctrl = fighter.get("control_kind", "UNKNOWN")
            if ctrl not in VALID_CONTROL_KINDS:
                raise TelemetryValidationError(f"Invalid control_kind: {ctrl!r}")
            for forbidden in ("uid", "uid_hex", "physical_uid", "tag_uid"):
                if forbidden in fighter:
                    raise TelemetryValidationError(
                        f"Forbidden physical identifier in fighter state: {forbidden}"
                    )


@dataclass
class MatchCollectionSummary:
    match_id: str
    data_source: str
    mode: str
    engine_build: str
    game_build_id: str
    probe_build: str
    event_count: int = 0
    started: bool = False
    ended: bool = False
    crashed: bool = False
    sequence_gaps: int = 0
    frame_gaps: int = 0
    capture_gap_events: int = 0
    duplicate_sequences: int = 0
    out_of_order_sequences: int = 0
    winner_slot: int | None = None
    winner_local_instance_id: str | None = None
    final_stocks: dict[str, int | None] = field(default_factory=dict)
    final_percents: dict[str, float | None] = field(default_factory=dict)
    last_game_frame: int | None = None
    outcome_status: str = "undetermined"
    outcome_reason: str = "match_end_missing"
    precision_valid: bool = True
    precision_reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "match_id": self.match_id,
            "data_source": self.data_source,
            "mode": self.mode,
            "engine_build": self.engine_build,
            "game_build_id": self.game_build_id,
            "probe_build": self.probe_build,
            "event_count": self.event_count,
            "started": self.started,
            "ended": self.ended,
            "crashed": self.crashed,
            "sequence_gaps": self.sequence_gaps,
            "frame_gaps": self.frame_gaps,
            "capture_gap_events": self.capture_gap_events,
            "duplicate_sequences": self.duplicate_sequences,
            "out_of_order_sequences": self.out_of_order_sequences,
            "winner_slot": self.winner_slot,
            "winner_local_instance_id": self.winner_local_instance_id,
            "final_stocks": self.final_stocks,
            "final_percents": self.final_percents,
            "last_game_frame": self.last_game_frame,
            "outcome_status": self.outcome_status,
            "outcome_reason": self.outcome_reason,
            "precision_valid": self.precision_valid,
            "precision_reasons": self.precision_reasons,
        }


class TelemetryCollector:
    """Validates, stores (JSONL), and summarizes match telemetry events."""

    def __init__(self, log_dir: str | Path, sqlite_path: str | Path | None = None):
        self.log_dir = Path(log_dir)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.sqlite_path = Path(sqlite_path) if sqlite_path is not None else None
        self._summaries: dict[str, MatchCollectionSummary] = {}
        self._last_sequence: dict[str, int] = {}
        self._seen_sequences: dict[str, set[int]] = {}
        self._last_frame: dict[str, int] = {}
        if self.sqlite_path is not None:
            self._init_db()

    def _init_db(self) -> None:
        assert self.sqlite_path is not None
        self.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.sqlite_path)) as conn:
            with conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS telemetry_matches (
                        match_id TEXT PRIMARY KEY,
                        data_source TEXT NOT NULL,
                        mode TEXT NOT NULL,
                        engine_build TEXT NOT NULL,
                        game_build_id TEXT NOT NULL,
                        probe_build TEXT NOT NULL,
                        outcome_status TEXT NOT NULL,
                        outcome_reason TEXT NOT NULL,
                        precision_valid INTEGER NOT NULL,
                        winner_slot INTEGER,
                        winner_local_instance_id TEXT,
                        event_count INTEGER NOT NULL,
                        sequence_gaps INTEGER NOT NULL,
                        frame_gaps INTEGER NOT NULL,
                        summary_json TEXT NOT NULL
                    )
                    """
                )

    def log_path_for(self, match_id: str) -> Path:
        safe_name = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in match_id)
        return self.log_dir / f"{safe_name}.jsonl"

    def ingest_event(self, event: dict[str, Any]) -> MatchCollectionSummary:
        validate_event(event)
        match_id = event["match_id"]
        seq = event["sequence"]

        if match_id not in self._summaries:
            self._summaries[match_id] = MatchCollectionSummary(
                match_id=match_id,
                data_source=event["data_source"],
                mode=event["mode"],
                engine_build=event["engine_build"],
                game_build_id=event["game_build_id"],
                probe_build=event["probe_build"],
            )
            self._seen_sequences[match_id] = set()

        summary = self._summaries[match_id]
        seen = self._seen_sequences[match_id]

        # Duplicate sequence check prevents double counting of retransmitted events.
        if seq in seen:
            summary.duplicate_sequences += 1
            return summary

        if match_id in self._last_sequence:
            prev_seq = self._last_sequence[match_id]
            if seq < prev_seq:
                summary.out_of_order_sequences += 1
            elif seq > prev_seq + 1:
                summary.sequence_gaps += seq - prev_seq - 1
        elif seq > 0:
            summary.sequence_gaps += seq

        seen.add(seq)
        self._last_sequence[match_id] = max(self._last_sequence.get(match_id, -1), seq)

        # Persist verified non-duplicate event to JSONL.
        log_path = self.log_path_for(match_id)
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(event, ensure_ascii=False) + "\n")

        summary.event_count += 1
        ev_type = event["event_type"]
        payload = event.get("payload", {})
        game_frame = event["game_frame"]

        if ev_type == "frame_state" and game_frame is not None:
            if match_id in self._last_frame and game_frame > self._last_frame[match_id] + 1:
                summary.frame_gaps += game_frame - self._last_frame[match_id] - 1
            self._last_frame[match_id] = max(self._last_frame.get(match_id, -1), game_frame)
            summary.last_game_frame = self._last_frame[match_id]
            for fighter in payload.get("fighters", []):
                slot_key = str(fighter["slot"])
                summary.final_stocks[slot_key] = fighter.get("stocks")
                summary.final_percents[slot_key] = fighter.get("percent")
        elif game_frame is not None:
            if summary.last_game_frame is None or game_frame > summary.last_game_frame:
                summary.last_game_frame = game_frame

        if ev_type == "match_start":
            summary.started = True
        elif ev_type == "capture_gap":
            summary.capture_gap_events += 1
        elif ev_type == "crash":
            summary.crashed = True
        elif ev_type == "match_end":
            summary.ended = True
            summary.winner_slot = payload.get("winner_slot")
            summary.winner_local_instance_id = payload.get("winner_local_instance_id")
            if isinstance(payload.get("final_stocks"), dict):
                summary.final_stocks = {str(k): v for k, v in payload["final_stocks"].items()}
            if isinstance(payload.get("final_percents"), dict):
                summary.final_percents = {str(k): v for k, v in payload["final_percents"].items()}

        self._recompute_quality(summary)
        return summary

    def ingest_stream(self, events: Iterable[dict[str, Any]]) -> dict[str, MatchCollectionSummary]:
        for ev in events:
            self.ingest_event(ev)
        for match_id in list(self._summaries):
            self.finalize_match(match_id)
        return dict(self._summaries)

    def _recompute_quality(self, summary: MatchCollectionSummary) -> None:
        reasons: list[str] = []
        if summary.crashed:
            reasons.append("crash_detected")
        if summary.sequence_gaps > 0:
            reasons.append(f"sequence_gaps:{summary.sequence_gaps}")
        if summary.out_of_order_sequences > 0:
            reasons.append(f"out_of_order:{summary.out_of_order_sequences}")
        if summary.capture_gap_events > 0:
            reasons.append(f"capture_gap_events:{summary.capture_gap_events}")
        if summary.mode in ("research", "ai_trace") and summary.frame_gaps > 0:
            reasons.append(f"frame_gaps:{summary.frame_gaps}")

        summary.precision_reasons = reasons
        summary.precision_valid = len(reasons) == 0

        if summary.crashed:
            summary.outcome_status = "undetermined"
            summary.outcome_reason = "crash_detected"
        elif not summary.started:
            summary.outcome_status = "undetermined"
            summary.outcome_reason = "match_start_missing"
        elif not summary.ended:
            summary.outcome_status = "undetermined"
            summary.outcome_reason = "match_end_missing"
        elif summary.winner_slot is None and summary.winner_local_instance_id is None:
            summary.outcome_status = "undetermined"
            summary.outcome_reason = "winner_missing"
        else:
            summary.outcome_status = "confirmed"
            summary.outcome_reason = "ok"

    def finalize_match(self, match_id: str) -> MatchCollectionSummary:
        summary = self._summaries[match_id]
        self._recompute_quality(summary)
        if self.sqlite_path is not None:
            with closing(sqlite3.connect(self.sqlite_path)) as conn:
                with conn:
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO telemetry_matches (
                            match_id, data_source, mode, engine_build, game_build_id,
                            probe_build, outcome_status, outcome_reason, precision_valid,
                            winner_slot, winner_local_instance_id, event_count,
                            sequence_gaps, frame_gaps, summary_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            summary.match_id,
                            summary.data_source,
                            summary.mode,
                            summary.engine_build,
                            summary.game_build_id,
                            summary.probe_build,
                            summary.outcome_status,
                            summary.outcome_reason,
                            1 if summary.precision_valid else 0,
                            summary.winner_slot,
                            summary.winner_local_instance_id,
                            summary.event_count,
                            summary.sequence_gaps,
                            summary.frame_gaps,
                            json.dumps(summary.to_dict(), ensure_ascii=False),
                        ),
                    )
        return summary

    def get_summary(self, match_id: str) -> MatchCollectionSummary:
        return self._summaries[match_id]


def generate_synthetic_match_events(
    match_id: str = "synthetic_kirby_demo_001",
    total_frames: int = 180,
    mode: str = "research",
    fighter_a: tuple[str, str] = ("Kirby", "fp_local_kirby_01"),
    fighter_b: tuple[str, str] = ("Mario", "fp_local_mario_01"),
    drop_frame: int | None = None,
) -> list[dict[str, Any]]:
    """Generate deterministic synthetic telemetry events for host-side testing.

    All generated events are explicitly marked with data_source='synthetic' so they
    can never be mistaken for real emulator/game measurements.
    """
    base_ns = time.monotonic_ns()
    stage_geometry = {
        "stage_name": "Synthetic Battlefield",
        "blastzones": {"left": -240.0, "right": 240.0, "top": 180.0, "bottom": -140.0},
        "main_stage": {"left": -80.0, "right": 80.0, "y": 0.0},
        "platforms": [
            {"left": -55.0, "right": -20.0, "y": 28.0},
            {"left": 20.0, "right": 55.0, "y": 28.0},
            {"left": -18.0, "right": 18.0, "y": 56.0},
        ],
        "ledges": [{"x": -80.0, "y": 0.0}, {"x": 80.0, "y": 0.0}],
    }

    events: list[dict[str, Any]] = []
    seq = 0

    def make_event(event_type: str, game_frame: int | None, payload: dict[str, Any]) -> dict[str, Any]:
        nonlocal seq
        ev = {
            "schema_version": SCHEMA_VERSION,
            "match_id": match_id,
            "sequence": seq,
            "game_frame": game_frame,
            "host_monotonic_ns": base_ns + seq * 16_666_667,
            "engine_build": "synthetic-generator-v1",
            "game_build_id": "SYNTHETIC_NOT_LIVE_GAME",
            "probe_build": "synthetic-probe-v1",
            "mode": mode,
            "event_type": event_type,
            "data_source": "synthetic",
            "payload": payload,
        }
        seq += 1
        return ev

    events.append(
        make_event(
            "match_start",
            0,
            {
                "ruleset": {"stocks": 3, "learning_enabled": False},
                "stage": stage_geometry,
                "participants": [
                    {
                        "slot": 0,
                        "fighter_kind": fighter_a[0],
                        "control_kind": "FP",
                        "local_instance_id": fighter_a[1],
                    },
                    {
                        "slot": 1,
                        "fighter_kind": fighter_b[0],
                        "control_kind": "FP",
                        "local_instance_id": fighter_b[1],
                    },
                ],
            },
        )
    )

    stocks_a, stocks_b = 3, 3
    pct_a, pct_b = 0.0, 0.0
    ko_frames = {max(1, total_frames // 3), max(2, (2 * total_frames) // 3), total_frames - 1}

    for frame in range(total_frames):
        if drop_frame is not None and frame == drop_frame:
            continue
        t = frame / max(1, total_frames - 1)
        ax = -45.0 + 90.0 * math.sin(t * math.pi * 2.0) * 0.6
        ay = max(0.0, 35.0 * abs(math.sin(t * math.pi * 4.0)))
        bx = 45.0 - 85.0 * math.sin(t * math.pi * 1.8) * 0.6
        by = max(0.0, 28.0 * abs(math.cos(t * math.pi * 3.0)))

        status_a = "SPECIAL_HI_DESCEND" if 40 <= (frame % 60) <= 49 else "RUN"
        status_b = "DAMAGE_FLY" if frame in ko_frames else "WAIT"

        if frame % 15 == 0 and frame > 0:
            pct_b = round(pct_b + 14.5, 1)
            events.append(
                make_event(
                    "hit",
                    frame,
                    {
                        "attacker_slot": 0,
                        "defender_slot": 1,
                        "move": "final_cutter_descend" if status_a == "SPECIAL_HI_DESCEND" else "attack_air_f",
                        "damage": 14.5,
                    },
                )
            )
        if frame % 25 == 0 and frame > 0:
            pct_a = round(pct_a + 9.0, 1)

        if frame in ko_frames and stocks_b > 0:
            stocks_b -= 1
            pct_b = 0.0
            events.append(
                make_event(
                    "stock_loss",
                    frame,
                    {"slot": 1, "local_instance_id": fighter_b[1], "remaining_stocks": stocks_b},
                )
            )

        fighters = [
            {
                "slot": 0,
                "fighter_kind": fighter_a[0],
                "control_kind": "FP",
                "local_instance_id": fighter_a[1],
                "position": [round(ax, 2), round(ay, 2)],
                "velocity": [round(1.5 * math.cos(t * math.pi * 2.0), 2), round(0.8 * math.cos(t * math.pi * 4.0), 2)],
                "facing": 1 if bx >= ax else -1,
                "situation": "AIR" if ay > 0.5 else "GROUND",
                "status": status_a,
                "motion_frame": frame % 60,
                "percent": pct_a,
                "stocks": stocks_a,
                "jumps_remaining": 5 if ay > 0.5 else 6,
                "target_slot": 1,
                "input": None,
                "hitbox": [{"x": round(ax + 8.0, 2), "y": round(ay + 5.0, 2), "r": 6.0}]
                if status_a == "SPECIAL_HI_DESCEND"
                else None,
                "hurtbox": [{"x": round(ax, 2), "y": round(ay + 5.0, 2), "r": 5.5}],
            },
            {
                "slot": 1,
                "fighter_kind": fighter_b[0],
                "control_kind": "FP",
                "local_instance_id": fighter_b[1],
                "position": [round(bx, 2), round(by, 2)],
                "velocity": [round(-1.2 * math.cos(t * math.pi * 1.8), 2), 0.0],
                "facing": 1 if ax >= bx else -1,
                "situation": "AIR" if by > 0.5 else "GROUND",
                "status": status_b,
                "motion_frame": frame % 45,
                "percent": pct_b,
                "stocks": stocks_b,
                "jumps_remaining": 1 if by > 0.5 else 2,
                "target_slot": 0,
                "input": None,
                "hitbox": None,
                "hurtbox": [{"x": round(bx, 2), "y": round(by + 6.0, 2), "r": 6.0}],
            },
        ]

        events.append(
            make_event(
                "frame_state",
                frame,
                {"stage": stage_geometry, "fighters": fighters},
            )
        )

    events.append(
        make_event(
            "match_end",
            total_frames - 1,
            {
                "winner_slot": 0,
                "winner_local_instance_id": fighter_a[1],
                "final_stocks": {"0": stocks_a, "1": stocks_b},
                "final_percents": {"0": pct_a, "1": pct_b},
                "end_reason": "stocks_depleted",
            },
        )
    )
    return events
