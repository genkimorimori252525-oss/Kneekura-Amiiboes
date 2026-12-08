from contextlib import closing
import sqlite3
import tempfile
import unittest
from pathlib import Path

from kneekura.ascii_viewer import (
    AsciiRenderConfig,
    render_frame_ascii,
    select_frames_for_display,
)
from kneekura.telemetry import (
    TelemetryCollector,
    TelemetryValidationError,
    generate_synthetic_match_events,
    validate_event,
)


class TelemetryAndAsciiTests(unittest.TestCase):
    def test_synthetic_match_collection_and_sqlite_summary(self) -> None:
        events = generate_synthetic_match_events(
            match_id="synth_001", total_frames=60, mode="research"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "telemetry.sqlite"
            collector = TelemetryCollector(root / "logs", sqlite_path=db)
            summaries = collector.ingest_stream(events)

            summary = summaries["synth_001"]
            self.assertEqual(summary.data_source, "synthetic")
            self.assertEqual(summary.outcome_status, "confirmed")
            self.assertTrue(summary.precision_valid)
            self.assertEqual(summary.winner_slot, 0)
            self.assertEqual(summary.frame_gaps, 0)
            self.assertEqual(summary.sequence_gaps, 0)
            self.assertTrue(collector.log_path_for("synth_001").exists())

            with closing(sqlite3.connect(db)) as conn:
                row = conn.execute(
                    "SELECT data_source, outcome_status, precision_valid FROM telemetry_matches WHERE match_id = ?",
                    ("synth_001",),
                ).fetchone()
            self.assertEqual(row, ("synthetic", "confirmed", 1))

    def test_frame_gap_invalidates_precision_separately_from_outcome(self) -> None:
        events = generate_synthetic_match_events(
            match_id="synth_gap", total_frames=30, mode="research", drop_frame=12
        )
        with tempfile.TemporaryDirectory() as tmp:
            collector = TelemetryCollector(Path(tmp) / "logs")
            summary = collector.ingest_stream(events)["synth_gap"]
            self.assertEqual(summary.outcome_status, "confirmed")
            self.assertFalse(summary.precision_valid)
            self.assertEqual(summary.frame_gaps, 1)
            self.assertIn("frame_gaps:1", summary.precision_reasons)

    def test_crash_or_missing_end_marks_outcome_undetermined(self) -> None:
        events = generate_synthetic_match_events(match_id="synth_crash", total_frames=20)
        # Drop match_end and inject crash
        events = events[:-1]
        crash_ev = dict(events[-1])
        crash_ev["sequence"] = events[-1]["sequence"] + 1
        crash_ev["event_type"] = "crash"
        crash_ev["payload"] = {"reason": "emulator_terminated"}
        events.append(crash_ev)

        with tempfile.TemporaryDirectory() as tmp:
            collector = TelemetryCollector(Path(tmp) / "logs")
            summary = collector.ingest_stream(events)["synth_crash"]
            self.assertEqual(summary.outcome_status, "undetermined")
            self.assertEqual(summary.outcome_reason, "crash_detected")
            self.assertFalse(summary.precision_valid)

    def test_duplicate_sequence_ignored_and_physical_uid_rejected(self) -> None:
        events = generate_synthetic_match_events(match_id="synth_dup", total_frames=10)
        dup_events = [events[0], events[0], *events[1:]]
        with tempfile.TemporaryDirectory() as tmp:
            collector = TelemetryCollector(Path(tmp) / "logs")
            summary = collector.ingest_stream(dup_events)["synth_dup"]
            self.assertEqual(summary.duplicate_sequences, 1)
            self.assertEqual(summary.event_count, len(events))

        bad = dict(events[0])
        bad["payload"] = {"uid": "04112233445566"}
        with self.assertRaises(TelemetryValidationError):
            validate_event(bad)

    def test_ascii_projection_and_display_rate_decimation(self) -> None:
        events = generate_synthetic_match_events(match_id="synth_ascii", total_frames=60)
        cfg = AsciiRenderConfig(width=60, height=16, display_hz=15, game_hz=60)
        selected = select_frames_for_display(events, cfg)
        # 60 game frames at 15Hz => step 4 => 15 display frames
        self.assertEqual(len(selected), 15)

        # Render a frame where Kirby is in SPECIAL_HI_DESCEND (frame 44 has hitbox)
        frame_44 = next(
            e for e in events if e["event_type"] == "frame_state" and e["game_frame"] == 44
        )
        ascii_art = render_frame_ascii(frame_44, cfg)
        self.assertIn("[SYNTHETIC]", ascii_art)
        self.assertIn("Kirby/FP", ascii_art)
        self.assertIn("Mario/FP", ascii_art)
        self.assertIn("=", ascii_art)
        self.assertIn("-", ascii_art)
        self.assertIn("*", ascii_art)


if __name__ == "__main__":
    unittest.main()
