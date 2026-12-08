import base64
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from kneekura.sae_adapter import (
    PERSONALITY_PARAM_DEFS,
    SSBU_APP_ID_HEX,
    SaeReadOnlyDecoder,
    amiitools_to_dump_layout,
    calculate_mii_crc16,
    calculate_ssbu_crc32,
    compare_profiles,
    dump_to_amiitools_layout,
    write_bits,
)


def _build_synthetic_ssbu_dump(
    decoder: SaeReadOnlyDecoder,
    *,
    character_name: str = "Kirby",
    level_exp: int = 3912,
    cpu_exp: int = 2765,
    attack_stat: int = 1200,
    defense_stat: int = -300,
    learning_on: bool = False,
    spirit_type: int = 1,
    abilities: tuple[int, int, int] = (1, 10, 0),
    behavior_overrides: dict[str, float] | None = None,
    amiibo_name: str = "KirbyTest",
    owner_name: str = "OwnerTest",
    is_ssbu: bool = True,
    watermark: bool = False,
) -> bytearray:
    """Build an in-memory synthetic decrypted 540-byte NTAG215 dump for tests."""
    amiitools = bytearray(540)

    # Character 64-bit big-endian at amiitools 0x1DC
    char_id = decoder.characters[character_name]
    write_bits(amiitools, 0x1DC, 0, 64, char_id, reverse=False)

    # Names (amiibo UTF-16BE at 0x38, owner UTF-16LE at 0x66)
    amiitools[0x38 : 0x38 + 20] = amiibo_name.encode("utf-16-be").ljust(20, b"\x00")
    amiitools[0x66 : 0x66 + 20] = owner_name.encode("utf-16-le").ljust(20, b"\x00")

    # Learning (0xE2 bit 7), Spirit Type (0xE3 bit 0..1)
    write_bits(amiitools, 0xE2, 7, 1, 1 if learning_on else 0, reverse=False)
    write_bits(amiitools, 0xE3, 0, 2, spirit_type, reverse=False)

    # Abilities at 0xEC..0xEE
    amiitools[0xEC] = abilities[0]
    amiitools[0xED] = abilities[1]
    amiitools[0xEE] = abilities[2]

    # Stats & EXP (little-endian)
    amiitools[0x14C:0x14E] = level_exp.to_bytes(2, "little", signed=False)
    amiitools[0x14E:0x150] = cpu_exp.to_bytes(2, "little", signed=False)
    amiitools[0x150:0x152] = attack_stat.to_bytes(2, "little", signed=True)
    amiitools[0x152:0x154] = defense_stat.to_bytes(2, "little", signed=True)

    # Apply SAE default template percentages first, then overrides
    overrides = behavior_overrides or {}
    for region in decoder.regions_raw:
        if region["type"] != "percentage":
            continue
        start = int(region["start"], 16)
        length = int(region["length"])
        bit_start = int(region["bit_start_location"])
        sig = f"percentage-{start}-{length}-{bit_start}"
        pct = float(decoder.default_template.get(sig, 50.0))
        if region["name"].lower() in overrides:
            pct = float(overrides[region["name"].lower()])
        raw_val = int(round((pct / 100.0) * ((1 << length) - 1)))
        write_bits(amiitools, start, bit_start, length, raw_val, reverse=True)

    dump = amiitools_to_dump_layout(amiitools)
    # Initialized + AppData bits in dump[0x14]
    dump[0x14] = (1 << 4) | (1 << 5)
    # SSBU game ID at dump[266:270] (0x10A:0x10E)
    dump[266:270] = bytes.fromhex(SSBU_APP_ID_HEX if is_ssbu else "00000000")
    if watermark:
        dump[311] |= 1
    # Mii CRC16 at dump[0xFE:0x100]
    mii_crc = calculate_mii_crc16(dump[0xA0:0xFE])
    dump[0xFE:0x100] = mii_crc.to_bytes(2, "big")
    # SSBU CRC32 at dump[304:308] over dump[308:520]
    ssbu_crc = calculate_ssbu_crc32(dump[308:520])
    dump[304:308] = ssbu_crc.to_bytes(4, "little")
    return dump


class SaeAdapterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.decoder = SaeReadOnlyDecoder()

    def test_layout_roundtrip_and_pyamiibo_parity(self) -> None:
        raw = bytes(range(256)) + bytes(range(256)) + bytes(range(28))
        self.assertEqual(len(raw), 540)
        internal = dump_to_amiitools_layout(raw)
        restored = amiitools_to_dump_layout(internal)
        self.assertEqual(bytes(restored), raw)

        try:
            from amiibo import cli as pyamiibo_cli
        except ImportError:
            return
        self.assertEqual(bytes(internal), bytes(pyamiibo_cli.dump_to_amiitools(bytearray(raw))))
        self.assertEqual(bytes(restored), bytes(pyamiibo_cli.amiitools_to_dump(bytearray(internal))))

    def test_decode_synthetic_kirby_cross_checks_all_66_behavior_params(self) -> None:
        dump = _build_synthetic_ssbu_dump(
            self.decoder,
            character_name="Kirby",
            level_exp=3912,
            cpu_exp=2765,
            attack_stat=1500,
            defense_stat=-250,
            learning_on=False,
            spirit_type=1,
            abilities=(1, 10, 0),
            behavior_overrides={
                "near": 95.0,
                "offensive": 95.0,
                "attack out cliff": 95.0,
                "dash": 95.0,
                "air offensive": 95.0,
                "dash attack": 95.0,
                "meteor smasher": 95.0,
                "feint shooter": 5.0,
                "item collector": 5.0,
                "item throw to target": 95.0,
                "dragoon collector": 5.0,
                "smash ball collector": 5.0,
                "hammer collector": 5.0,
                "special flagger": 5.0,
                "grounded up special": 35.0,
            },
            watermark=False,
        )
        profile = self.decoder.decode_decrypted_bytes(dump, layout="dump")

        ver = profile["verification"]
        self.assertTrue(ver["initialized_flag"])
        self.assertTrue(ver["app_data_initialized_flag"])
        self.assertTrue(ver["is_ssbu_game_data"])
        self.assertTrue(ver["ssbu_crc32_valid"])
        self.assertTrue(ver["mii_crc16_valid"])
        self.assertFalse(ver["sae_watermark_bit_set"])
        self.assertTrue(ver["behavior_cross_check_passed"])
        self.assertEqual(ver["behavior_cross_check_mismatches"], [])

        summary = profile["summary"]
        self.assertEqual(summary["character"], "Kirby")
        self.assertEqual(summary["level_experience"], 3912)
        self.assertEqual(summary["cpu_experience"], 2765)
        self.assertEqual(summary["attack_stat"], 1500)
        self.assertEqual(summary["defense_stat"], -250)
        self.assertFalse(summary["learning_enabled"])
        self.assertEqual(summary["spirit_type"], "Attack")
        self.assertEqual(summary["personality"], "Offensive")
        self.assertEqual(summary["abilities"][0], "Move Speed ↑ (L 1)")
        self.assertEqual(summary["abilities"][1], "Super Armor (L 3)")
        self.assertEqual(summary["abilities"][2], "None")

        # Personal names redacted by default
        fields = {f["internal_name"]: f for f in profile["fields"]}
        self.assertEqual(fields["amiibo_name"]["status"], "redacted")
        self.assertIsNone(fields["amiibo_name"]["converted_value"])
        self.assertEqual(fields["owner_mii_name"]["status"], "redacted")

        # Implicit sum check: Jab = 100 - sum(other 10 grounded moves)
        self.assertEqual(fields["jab"]["status"], "ok")
        self.assertEqual(fields["jab"]["bit_order"], "derived_implicit_sum")
        self.assertAlmostEqual(
            fields["jab"]["converted_value"]
            + sum(
                fields[m]["converted_value"]
                for m in (
                    "attack_s", "attack_hi", "attack_lw", "smash_s", "smash_hi",
                    "smash_lw", "special_n", "special_s", "special_hi", "special_lw",
                )
            ),
            100.0,
            places=2,
        )

        # Unknown regions in SSBU AppArea must be explicitly reported, never fabricated
        self.assertGreater(len(profile["unknown_regions"]), 0)
        self.assertTrue(all(u["status"] == "unknown_unmapped" for u in profile["unknown_regions"]))
        self.assertEqual(len(PERSONALITY_PARAM_DEFS), 66)

    def test_non_ssbu_dump_is_not_silently_initialized(self) -> None:
        dump = _build_synthetic_ssbu_dump(self.decoder, is_ssbu=False)
        profile = self.decoder.decode_decrypted_bytes(dump, layout="dump")
        self.assertFalse(profile["verification"]["is_ssbu_game_data"])
        self.assertIsNone(profile["summary"]["personality"])
        self.assertGreater(len(profile["unavailable_fields"]), 50)
        fields = {f["internal_name"]: f for f in profile["fields"]}
        self.assertEqual(fields["near"]["status"], "unavailable_not_ssbu")
        self.assertIsNone(fields["near"]["converted_value"])

    def test_checksum_tampering_and_watermark_observation(self) -> None:
        dump = _build_synthetic_ssbu_dump(self.decoder, watermark=True)
        profile_ok = self.decoder.decode_decrypted_bytes(dump, layout="dump")
        self.assertTrue(profile_ok["verification"]["ssbu_crc32_valid"])
        self.assertTrue(profile_ok["verification"]["sae_watermark_bit_set"])

        # Corrupt one byte inside SSBU game data without recomputing CRC
        dump[320] ^= 0xFF
        profile_bad = self.decoder.decode_decrypted_bytes(dump, layout="dump")
        self.assertFalse(profile_bad["verification"]["ssbu_crc32_valid"])

    def test_encrypted_header_inspection_never_modifies_532_byte_source_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bin_path = Path(tmp) / "kirby_532_synthetic.bin"
            raw = bytearray(532)
            raw[0x0C:0x10] = bytes.fromhex("f110ffee")
            raw[0x54:0x5C] = self.decoder.characters["Kirby"].to_bytes(8, "big")
            bin_path.write_bytes(raw)
            before_sha = hashlib.sha256(bin_path.read_bytes()).hexdigest()

            result = self.decoder.decode_encrypted_bin(bin_path, key_path=None)

            after_bytes = bin_path.read_bytes()
            after_sha = hashlib.sha256(after_bytes).hexdigest()
            self.assertEqual(len(after_bytes), 532)
            self.assertEqual(before_sha, after_sha)
            self.assertEqual(result["summary"]["character"], "Kirby")
            self.assertFalse(result["verification"]["decryption_performed"])
            self.assertTrue(result["verification"]["ntag215_cc_matches_standard"])
            self.assertGreater(len(result["unavailable_fields"]), 50)

    def test_ryujinx_json_decoding_and_profile_comparison(self) -> None:
        dump_a = _build_synthetic_ssbu_dump(
            self.decoder, behavior_overrides={"grounded up special": 10.0}
        )
        dump_b = _build_synthetic_ssbu_dump(
            self.decoder, behavior_overrides={"grounded up special": 40.0}
        )

        with tempfile.TemporaryDirectory() as tmp:
            jpath = Path(tmp) / "kirby_ryujinx.json"
            ryu_obj = {
                "FileVersion": 0,
                "Name": "KirbyRyu",
                "AmiiboId": dump_a[0x54:0x5C].hex(),
                "ApplicationAreas": [
                    {
                        "ApplicationAreaId": int.from_bytes(dump_a[0x10A:0x10E], "big"),
                        "ApplicationArea": base64.b64encode(bytes(dump_a[0x130:0x208])).decode("ascii"),
                    }
                ],
            }
            jpath.write_text(json.dumps(ryu_obj), encoding="utf-8")
            profile_a = self.decoder.decode_ryujinx_json(jpath, redact_personal=False)
            self.assertEqual(profile_a["source_metadata"]["input_format"], "ryujinx_json")
            self.assertEqual(profile_a["summary"]["character"], "Kirby")
            self.assertTrue(profile_a["verification"]["ssbu_crc32_valid"])
            self.assertTrue(profile_a["verification"]["behavior_cross_check_passed"])

        profile_b = self.decoder.decode_decrypted_bytes(dump_b, layout="dump", redact_personal=False)
        diff = compare_profiles(profile_a, profile_b)
        changed_names = {c["internal_name"] for c in diff["changes"]}
        self.assertIn("special_hi", changed_names)
        self.assertIn("jab", changed_names)


if __name__ == "__main__":
    unittest.main()
