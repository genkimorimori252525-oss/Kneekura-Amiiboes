import tempfile
import unittest
from pathlib import Path

from kneekura.league import LeagueManager
from kneekura.sae_adapter import SaeReadOnlyDecoder
from tests.test_sae_adapter import _build_synthetic_ssbu_dump


class LeagueManagerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.decoder = SaeReadOnlyDecoder()

    def test_same_character_individuals_snapshots_and_mode_separation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lm = LeagueManager(Path(tmp) / "league.sqlite")
            lm.register_fighter(
                fighter_id="fp_kirby_01",
                character="Kirby",
                label="Kirby Alpha",
                initial_league="League One",
            )
            lm.register_fighter(
                fighter_id="fp_kirby_02",
                character="Kirby",
                label="Kirby Beta",
                initial_league="League 2",
            )
            snap = lm.create_league_snapshot("init_2026_12_08", "Initial 3-tier snapshot")
            self.assertEqual(snap["count"], 2)

            # Synthetic results cannot enter official standings
            with self.assertRaises(ValueError):
                lm.record_match_result(
                    match_id="m_synth_illegal",
                    competition_mode="vanilla",
                    league_name="League One",
                    official=True,
                    data_source="synthetic",
                    fighter_a_id="fp_kirby_01",
                    fighter_b_id="fp_kirby_02",
                    winner_fighter_id="fp_kirby_01",
                    outcome_status="confirmed",
                )

            # Official live_game vanilla match
            lm.record_match_result(
                match_id="m_live_001",
                competition_mode="vanilla",
                league_name="League One",
                official=True,
                data_source="live_game",
                fighter_a_id="fp_kirby_01",
                fighter_b_id="fp_kirby_02",
                winner_fighter_id="fp_kirby_01",
                outcome_status="confirmed",
            )
            # Duplicate match_id rejected
            with self.assertRaises(ValueError):
                lm.record_match_result(
                    match_id="m_live_001",
                    competition_mode="vanilla",
                    league_name="League One",
                    official=True,
                    data_source="live_game",
                    fighter_a_id="fp_kirby_01",
                    fighter_b_id="fp_kirby_02",
                    winner_fighter_id="fp_kirby_01",
                    outcome_status="confirmed",
                )

            # Undetermined match does not credit a win/loss
            lm.record_match_result(
                match_id="m_live_002",
                competition_mode="vanilla",
                league_name="League One",
                official=True,
                data_source="live_game",
                fighter_a_id="fp_kirby_01",
                fighter_b_id="fp_kirby_02",
                winner_fighter_id=None,
                outcome_status="undetermined",
                outcome_reason="crash_detected",
            )

            # Hyper match kept completely separate from vanilla
            lm.record_match_result(
                match_id="m_hyper_001",
                competition_mode="hyper",
                league_name="League One",
                official=True,
                data_source="live_game",
                fighter_a_id="fp_kirby_01",
                fighter_b_id="fp_kirby_02",
                winner_fighter_id="fp_kirby_02",
                outcome_status="confirmed",
            )

            vanilla_board = {
                r["fighter_id"]: r for r in lm.get_standings(competition_mode="vanilla")
            }
            hyper_board = {
                r["fighter_id"]: r for r in lm.get_standings(competition_mode="hyper")
            }
            self.assertEqual(vanilla_board["fp_kirby_01"]["wins"], 1)
            self.assertEqual(vanilla_board["fp_kirby_01"]["undetermined"], 1)
            self.assertEqual(vanilla_board["fp_kirby_02"]["losses"], 1)
            self.assertEqual(hyper_board["fp_kirby_02"]["wins"], 1)
            self.assertEqual(hyper_board["fp_kirby_01"]["losses"], 1)

    def test_promotion_relegation_and_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lm = LeagueManager(Path(tmp) / "league.sqlite")
            lm.register_fighter(
                fighter_id="f1", character="Kirby", label="K1", initial_league="League One"
            )
            lm.register_fighter(
                fighter_id="f2", character="Mario", label="M1", initial_league="League 2"
            )
            lm.apply_league_movements(
                movement_id="day1_swap",
                reason="Relegation match day 1",
                moves={"f1": "League 2", "f2": "League One"},
            )
            self.assertEqual(lm.get_fighter("f1")["current_league"], "League 2")
            self.assertEqual(lm.get_fighter("f2")["current_league"], "League One")
            # Initial league stays immutable
            self.assertEqual(lm.get_fighter("f1")["initial_league"], "League One")

            lm.rollback_league_movement("day1_swap")
            self.assertEqual(lm.get_fighter("f1")["current_league"], "League One")
            self.assertEqual(lm.get_fighter("f2")["current_league"], "League 2")

    def test_league_comparison_overall_and_by_character(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lm = LeagueManager(Path(tmp) / "league.sqlite")
            specs = [
                ("k1", "Kirby", "League One", 85.0),
                ("k2", "Kirby", "League One", 80.0),
                ("k3", "Kirby", "League 2", 40.0),
                ("k4", "Kirby", "League 3", 35.0),
                ("m1", "Mario", "League One", 75.0),
                ("m2", "Mario", "League 2", 45.0),
            ]
            for fid, char, league, off_val in specs:
                lm.register_fighter(
                    fighter_id=fid, character=char, label=fid, initial_league=league
                )
                dump = _build_synthetic_ssbu_dump(
                    self.decoder,
                    character_name=char,
                    behavior_overrides={"offensive": off_val},
                )
                profile = self.decoder.decode_decrypted_bytes(dump, layout="dump")
                lm.attach_profile(fid, profile, data_origin="extracted")

            report = lm.compare_leagues(
                ["League One"],
                ["League 2", "League 3"],
                param_names=["offensive", "near"],
            )
            overall_off = report["overall"]["parameters"]["offensive"]
            self.assertEqual(overall_off["group_a"]["n"], 3)
            self.assertEqual(overall_off["group_b"]["n"], 3)
            self.assertGreater(overall_off["mean_diff_a_minus_b"], 30.0)
            self.assertIsNotNone(overall_off["hedges_g"])
            self.assertIn("Kirby", report["by_character"])
            self.assertIn("Mario", report["by_character"])
            self.assertEqual(
                report["by_character"]["Kirby"]["parameters"]["offensive"]["group_a"]["n"], 2
            )


if __name__ == "__main__":
    unittest.main()
