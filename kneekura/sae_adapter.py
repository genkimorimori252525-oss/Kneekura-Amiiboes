"""Read-only Smash Amiibo Editor (v1.8.0) compatible decoder adapter.

Design guarantees:
- Strictly read-only: NEVER writes to, pads on disk, initializes, signs, or
  modifies input .bin/.json files. (Unlike SAE 1.8.0 VirtualAmiiboFile, which
  overwrites 532-byte files in-place to 540 bytes and silently initializes
  non-SSBU dumps in memory.)
- Never removes or modifies SAE edit watermarks; only observes watermark bit.
- Never fabricates unknown fields or encrypted fields when keys are unavailable.
- Never outputs physical NFC UID bytes.
- Supports:
  1. Encrypted retail .bin dumps (532..572 bytes) with user-supplied local keys
     (via optional external `pyamiibo` package) or header-only inspection
     without keys.
  2. Decrypted 540-byte dumps (`dump` or `amiitools` layout) for deterministic
     synthetic testing and offline verification.
  3. Ryujinx JSON virtual amiibo files (plaintext ApplicationArea).
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
from pathlib import Path
from typing import Any

SAE_VERSION = "1.8.0"
SAE_SOURCE_PREFIX = f"jozz024/smash-amiibo-editor@{SAE_VERSION}"
SSBU_APP_ID_HEX = "34f80200"
DEFAULT_SAE_DIR = Path(__file__).resolve().parent.parent / "third_party" / "sae_1_8_0"

# Behavior parameter bitstream order in decrypted NTAG215/dump layout [0x1BC:0x1F6] (58 bytes = 464 bits).
# Matches SAE 1.8.0 utils/personality.py `param_defs` (MIT License).
PERSONALITY_PARAM_DEFS: list[tuple[str, int]] = [
    ("near", 7),
    ("offensive", 7),
    ("grounded", 7),
    ("attack_out_cliff", 6),
    ("dash", 7),
    ("return_to_cliff", 6),
    ("air_offensive", 6),
    ("cliffer", 6),
    ("feint_master", 7),
    ("feint_counter", 7),
    ("feint_shooter", 7),
    ("catcher", 7),
    ("_100_attacker", 6),
    ("_100_keeper", 6),
    ("attack_cancel", 6),
    ("smash_holder", 7),
    ("dash_attacker", 7),
    ("critical_hitter", 6),
    ("meteor_master", 6),
    ("shield_master", 7),
    ("just_shield_master", 6),
    ("shield_catch_master", 6),
    ("item_collector", 5),
    ("item_throw_to_target", 5),
    ("dragoon_collector", 4),
    ("smashball_collector", 4),
    ("hammer_collector", 4),
    ("special_flagger", 4),
    ("item_swinger", 5),
    ("homerun_batter", 4),
    ("club_swinger", 4),
    ("death_swinger", 4),
    ("item_shooter", 5),
    ("carrier_broker", 5),
    ("charger", 5),
    ("appeal", 5),
    ("fighter_01", 7),
    ("fighter_02", 7),
    ("fighter_03", 7),
    ("fighter_04", 7),
    ("fighter_05", 7),
    ("advantagious_fighter", 7),
    ("weaken_fighter", 7),
    ("revenge", 7),
    ("attack_s", 10),
    ("attack_hi", 10),
    ("attack_lw", 10),
    ("smash_s", 10),
    ("smash_hi", 10),
    ("smash_lw", 10),
    ("special_n", 10),
    ("special_s", 10),
    ("special_hi", 10),
    ("special_lw", 10),
    ("attack_air_f", 9),
    ("attack_air_b", 9),
    ("attack_air_hi", 9),
    ("attack_air_lw", 9),
    ("special_air_n", 9),
    ("special_air_s", 9),
    ("special_air_hi", 9),
    ("special_air_lw", 9),
    ("escape_air_forward", 8),
    ("escape_air_backward", 8),
    ("appeal_hi", 7),
    ("appeal_lw", 7),
]

# Mapping from SAE regions.json region names (lowercased) to SAE personality.py internal names.
REGION_TO_PERSONALITY_PARAM: dict[str, str] = {
    "near": "near",
    "offensive": "offensive",
    "grounded": "grounded",
    "attack out cliff": "attack_out_cliff",
    "dash": "dash",
    "return to cliff": "return_to_cliff",
    "air offensive": "air_offensive",
    "cliffer": "cliffer",
    "feint master": "feint_master",
    "feint counter": "feint_counter",
    "feint shooter": "feint_shooter",
    "grab": "catcher",
    "100 attacker": "_100_attacker",
    "100 keeper": "_100_keeper",
    "attack cancel": "attack_cancel",
    "smash holder": "smash_holder",
    "dash attack": "dash_attacker",
    "critical hitter": "critical_hitter",
    "meteor smasher": "meteor_master",
    "shield master": "shield_master",
    "just shield master": "just_shield_master",
    "shield grab": "shield_catch_master",
    "item collector": "item_collector",
    "item throw to target": "item_throw_to_target",
    "dragoon collector": "dragoon_collector",
    "smash ball collector": "smashball_collector",
    "hammer collector": "hammer_collector",
    "special flagger": "special_flagger",
    "item swinger": "item_swinger",
    "homerun batter": "homerun_batter",
    "club swinger": "club_swinger",
    "death swinger": "death_swinger",
    "item shooter": "item_shooter",
    "carrier breaker": "carrier_broker",
    "charger": "charger",
    "taunt": "appeal",
    "fighter_1": "fighter_01",
    "fighter_2": "fighter_02",
    "fighter_3": "fighter_03",
    "fighter_4": "fighter_04",
    "fighter_5": "fighter_05",
    "advantageous fighter": "advantagious_fighter",
    "weaken fighter": "weaken_fighter",
    "revenge": "revenge",
    "forward tilt": "attack_s",
    "up tilt": "attack_hi",
    "down tilt": "attack_lw",
    "forward smash": "smash_s",
    "up smash": "smash_hi",
    "down smash": "smash_lw",
    "grounded neutral special": "special_n",
    "grounded side special": "special_s",
    "grounded up special": "special_hi",
    "grounded down special": "special_lw",
    "forward air": "attack_air_f",
    "back air": "attack_air_b",
    "up air": "attack_air_hi",
    "down air": "attack_air_lw",
    "aerial neutral special": "special_air_n",
    "aerial side special": "special_air_s",
    "aerial up special": "special_air_hi",
    "aerial down special": "special_air_lw",
    "forward air dodge": "escape_air_forward",
    "backward air dodge": "escape_air_backward",
    "up taunt": "appeal_hi",
    "down taunt": "appeal_lw",
}

PERSONALITY_NAMES: list[str] = [
    "Normal",
    "Cautious",
    "Realistic",
    "Unflappable",
    "Light",
    "Quick",
    "Lightning Fast",
    "Enthusiastic",
    "Aggressive",
    "Offensive",
    "Reckless",
    "Thrill Seeker",
    "Daredevil",
    "Versatile",
    "Tricky",
    "Technician",
    "Show-Off",
    "Flashy",
    "Entertainer",
    "Cool",
    "Logical",
    "Sly",
    "Laid Back",
    "Wild",
    "Lively",
]


class SaeAdapterError(Exception):
    """Base error for read-only SAE adapter failures."""


class MissingDecryptionDependencyError(SaeAdapterError):
    """Raised when encrypted .bin decryption is requested without pyamiibo."""


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _slugify(name: str) -> str:
    lower = name.strip().lower()
    if lower in REGION_TO_PERSONALITY_PARAM:
        return REGION_TO_PERSONALITY_PARAM[lower]
    slug = re.sub(r"[^a-z0-9]+", "_", lower).strip("_")
    return slug


def _classify_field(region: dict[str, Any], internal_name: str) -> str:
    rtype = region["type"]
    if rtype == "character":
        return "identity"
    if rtype == "text":
        return "personal_metadata"
    if rtype == "ability" or internal_name == "spirit_type":
        return "spirit"
    if internal_name in ("attack_stat", "defense_stat", "level_experience", "cpu_experience"):
        return "stats"
    if internal_name in ("learning", "journey", "alternate_skin"):
        return "metadata"
    if internal_name.startswith("mii_"):
        return "mii"
    if rtype == "implicitsum":
        return "implicit_sum"
    if internal_name.startswith("fighter_"):
        return "fighter_specific"
    if internal_name in ("advantagious_fighter", "weaken_fighter", "revenge", "stage_enemy"):
        return "targeting"
    if internal_name in (
        "attack_s", "attack_hi", "attack_lw", "smash_s", "smash_hi", "smash_lw",
        "special_n", "special_s", "special_hi", "special_lw", "jab",
    ):
        return "move_ground"
    if internal_name in (
        "attack_air_f", "attack_air_b", "attack_air_hi", "attack_air_lw",
        "special_air_n", "special_air_s", "special_air_hi", "special_air_lw",
        "neutral_air",
    ):
        return "move_air"
    if internal_name in ("escape_air_forward", "escape_air_backward", "neutral_air_dodge"):
        return "air_dodge"
    if internal_name in ("appeal_hi", "appeal_lw", "side_taunt"):
        return "taunt"
    return "behavior"


def dump_to_amiitools_layout(dump: bytes | bytearray) -> bytearray:
    """Convert decrypted NTAG215 dump layout (540B) to amiitools layout (540B)."""
    if len(dump) < 532:
        raise SaeAdapterError(f"Dump too short ({len(dump)} bytes); expected at least 532")
    padded = bytearray(dump[:540])
    if len(padded) < 540:
        padded.extend(b"\x00" * (540 - len(padded)))
    internal = bytearray(padded)
    internal[0x000:0x008] = padded[0x008:0x010]
    internal[0x008:0x028] = padded[0x080:0x0A0]
    internal[0x028:0x04C] = padded[0x010:0x034]
    internal[0x04C:0x1B4] = padded[0x0A0:0x208]
    internal[0x1B4:0x1D4] = padded[0x034:0x054]
    internal[0x1D4:0x1DC] = padded[0x000:0x008]
    internal[0x1DC:0x208] = padded[0x054:0x080]
    return internal


def amiitools_to_dump_layout(internal: bytes | bytearray) -> bytearray:
    """Convert amiitools layout (540B) back to decrypted NTAG215 dump layout (540B)."""
    if len(internal) < 532:
        raise SaeAdapterError(f"Internal buffer too short ({len(internal)} bytes)")
    padded = bytearray(internal[:540])
    if len(padded) < 540:
        padded.extend(b"\x00" * (540 - len(padded)))
    dump = bytearray(padded)
    dump[0x008:0x010] = padded[0x000:0x008]
    dump[0x080:0x0A0] = padded[0x008:0x028]
    dump[0x010:0x034] = padded[0x028:0x04C]
    dump[0x0A0:0x208] = padded[0x04C:0x1B4]
    dump[0x034:0x054] = padded[0x1B4:0x1D4]
    dump[0x000:0x008] = padded[0x1D4:0x1DC]
    dump[0x054:0x080] = padded[0x1DC:0x208]
    return dump


def calculate_ssbu_crc32(data: bytes | bytearray) -> int:
    """Calculate the SSBU game-data CRC32 used in dump[304:308] over dump[308:520].

    Matches SAE 1.8.0 SsbuAmiiboDump._calculate_crc32 (originating from amiibox).
    Note: initial accumulator is 0x0 and final XOR is 0xFFFFFFFF (non-standard init).
    """
    poly = 0xEDB88320
    table = [0] * 256
    for i in range(1, 256):
        val = i
        for _ in range(8):
            if val & 1:
                val = (val >> 1) ^ poly
            else:
                val >>= 1
        table[i] = val

    crc = 0
    for byte in data:
        crc = (crc >> 8) ^ table[(byte ^ crc) & 0xFF]
    return (crc ^ 0xFFFFFFFF) & 0xFFFFFFFF


def calculate_mii_crc16(data: bytes | bytearray) -> int:
    """Calculate CRC-16/CCITT-Wii over dump[0xA0:0xFE] (matches SAE 1.8.0)."""
    crc = 0
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc <<= 1
            if crc & 0x10000:
                crc ^= 0x1021
    return crc & 0xFFFF


def read_bits(
    buf: bytes | bytearray,
    byte_index: int,
    bit_index: int,
    number_of_bits: int,
    reverse: bool = False,
) -> int:
    """Read bits using the exact bit-traversal convention of SAE 1.8.0."""
    bits_out: list[str] = []
    b_idx = byte_index
    bit = bit_index
    while len(bits_out) != number_of_bits:
        bits_out.append(f"{buf[b_idx]:08b}"[bit])
        if reverse:
            bit -= 1
            if bit == -1:
                bit = 7
                b_idx += 1
        else:
            bit += 1
            if bit == 8:
                bit = 0
                b_idx += 1
    bit_str = "".join(bits_out)
    if reverse:
        bit_str = bit_str[::-1]
    return int(bit_str, 2)


def write_bits(
    buf: bytearray,
    byte_index: int,
    bit_index: int,
    number_of_bits: int,
    value: int,
    reverse: bool = False,
) -> None:
    """In-memory bit writer used only for building synthetic test buffers."""
    if value < 0 or value >= (1 << number_of_bits):
        raise ValueError(f"Value {value} out of range for {number_of_bits} bits")
    bit_str = f"{value:0{number_of_bits}b}"
    b_idx = byte_index
    bit = bit_index
    byte_bits = list(f"{buf[b_idx]:08b}")
    remaining = bit_str
    while remaining:
        if reverse:
            byte_bits[bit] = remaining[-1]
            remaining = remaining[:-1]
            bit -= 1
        else:
            byte_bits[bit] = remaining[0]
            remaining = remaining[1:]
            bit += 1
        if bit == 8 or bit == -1:
            buf[b_idx] = int("".join(byte_bits), 2)
            bit = 7 if reverse else 0
            b_idx += 1
            if remaining:
                byte_bits = list(f"{buf[b_idx]:08b}")
        elif not remaining:
            buf[b_idx] = int("".join(byte_bits), 2)


def _decode_behavior_bitstream_from_dump(
    dump: bytes | bytearray,
) -> tuple[dict[str, int], dict[str, float]]:
    """Decode the 58-byte behavior block dump[0x1BC:0x1F6] via SAE personality.py rules.

    Pure Python equivalent of BitString(dump[0x1BC:0x1F6][::-1]) without requiring
    the external `bitstring` package.
    """
    block = bytes(dump[0x1BC:0x1F6])
    if len(block) != 58:
        raise SaeAdapterError(f"Behavior block must be 58 bytes, got {len(block)}")
    reversed_int = int.from_bytes(block[::-1], "big")
    total_bits = len(block) * 8  # 464
    cursor = total_bits

    raw_map: dict[str, int] = {}
    pct_map: dict[str, float] = {}
    for name, size in reversed(PERSONALITY_PARAM_DEFS):
        cursor -= size
        mask = (1 << size) - 1
        raw = (reversed_int >> cursor) & mask
        raw_map[name] = raw
        pct_map[name] = (raw / mask) * 100.0
    if cursor != 0:
        raise SaeAdapterError(f"Behavior bitstream length mismatch: remaining {cursor} bits")
    return raw_map, pct_map


def _scale_personality_value(param: str, value: float, flip: bool) -> float:
    default = 0.0 if param == "appeal" else 50.0
    if flip:
        if default == 0.0:
            return 0.0
        scaled = (default - value) / default
    else:
        denom = 100.0 - default
        if denom == 0.0:
            return 0.0
        scaled = (value - default) / denom
    return max(0.0, min(1.0, scaled))


def calculate_personality(
    params_pct: dict[str, float],
    personality_groups: dict[str, Any],
    all_zero_behavior: bool = False,
) -> dict[str, Any]:
    """Compute SSBU personality name and group breakdown matching SAE 1.8.0."""
    if all_zero_behavior:
        return {
            "name": "Normal",
            "index": 0,
            "winning_group": None,
            "winning_score": 0,
            "eligible_groups": [],
        }

    candidates: list[tuple[tuple[float, int, int, int], int, str, dict[str, Any]]] = []
    eligible_breakdown: list[dict[str, Any]] = []

    for group_id, group_data in personality_groups.items():
        req_name = group_data["necessary_param"]
        if req_name:
            req_val = _scale_personality_value(
                req_name, params_pct[req_name], group_data["necessary_flip"]
            )
            if req_val < group_data["necessary_min"]:
                continue

        score = 0
        for pdata in group_data["scores"]:
            val = _scale_personality_value(
                pdata["param"], params_pct[pdata["param"]], pdata["flip"]
            )
            if val >= pdata["min_1"]:
                score += pdata["point_1"]
            if val >= pdata["min_2"]:
                score += pdata["point_2"]

        max_score = sum(p["point_1"] + p["point_2"] for p in group_data["scores"])
        normalized = score / max_score if max_score else 0.0
        key = (normalized, score, max_score, -group_data["index"])
        candidates.append((key, score, group_id, group_data))
        eligible_breakdown.append(
            {
                "group_id": group_id,
                "score": score,
                "max_score": max_score,
                "normalized_score": round(normalized, 6),
            }
        )

    if not candidates:
        return {
            "name": "Normal",
            "index": 0,
            "winning_group": None,
            "winning_score": 0,
            "eligible_groups": eligible_breakdown,
        }

    _, winner_score, winner_group_id, winner_group = max(candidates, key=lambda c: c[0])
    winner_idx = 0
    for tier in winner_group["tiers"]:
        if winner_score >= tier["points"]:
            winner_idx = tier["personality"]

    return {
        "name": PERSONALITY_NAMES[winner_idx],
        "index": winner_idx,
        "winning_group": winner_group_id,
        "winning_score": winner_score,
        "eligible_groups": sorted(
            eligible_breakdown, key=lambda item: item["normalized_score"], reverse=True
        ),
    }


def _compute_covered_app_bytes_amiitools(regions: list[dict[str, Any]]) -> set[int]:
    """Return byte offsets in amiitools layout [0xDC:0x1B4] covered by known fields."""
    covered: set[int] = set()
    # SSBU CRC32 at dump[0x130:0x134] == amiitools[0xDC:0xE0]
    covered.update(range(0xDC, 0xE0))
    # SAE watermark bit at dump[311] (0x137) == amiitools[0xE3] (also shares Spirit Type)
    covered.add(0xE3)
    for region in regions:
        rtype = region["type"]
        if rtype == "implicitsum":
            continue
        start = int(region["start"], 16)
        length = int(region["length"])
        if rtype in ("signed", "unsigned", "text"):
            for b in range(start, start + length // 8):
                covered.add(b)
        else:
            bit_start = int(region.get("bit_start_location", 0))
            reverse = rtype == "percentage"
            b_idx = start
            bit = bit_start
            for _ in range(length):
                covered.add(b_idx)
                if reverse:
                    bit -= 1
                    if bit == -1:
                        bit = 7
                        b_idx += 1
                else:
                    bit += 1
                    if bit == 8:
                        bit = 0
                        b_idx += 1
    return {b for b in covered if 0xDC <= b < 0x1B4}


def _find_unknown_regions(
    amiitools: bytes | bytearray,
    covered_amiitools: set[int],
    include_hex: bool = False,
) -> list[dict[str, Any]]:
    """List contiguous byte ranges inside SSBU AppArea [0xDC:0x1B4] not mapped by SAE."""
    unknown_offsets = [b for b in range(0xDC, 0x1B4) if b not in covered_amiitools]
    if not unknown_offsets:
        return []

    ranges: list[tuple[int, int]] = []
    start = prev = unknown_offsets[0]
    for off in unknown_offsets[1:]:
        if off == prev + 1:
            prev = off
        else:
            ranges.append((start, prev + 1))
            start = prev = off
    ranges.append((start, prev + 1))

    result: list[dict[str, Any]] = []
    for lo, hi in ranges:
        # amiitools [0x4C:0x1B4] maps linearly to dump [0xA0:0x208] (delta = +0x54)
        slice_bytes = bytes(amiitools[lo:hi])
        entry: dict[str, Any] = {
            "amiitools_range_hex": f"0x{lo:03X}..0x{hi - 1:03X}",
            "dump_range_hex": f"0x{lo + 0x54:03X}..0x{hi - 1 + 0x54:03X}",
            "byte_count": hi - lo,
            "nonzero_byte_count": sum(1 for b in slice_bytes if b != 0),
            "status": "unknown_unmapped",
        }
        if include_hex:
            entry["raw_hex"] = slice_bytes.hex()
        result.append(entry)
    return result


class SaeReadOnlyDecoder:
    """Read-only SSBU amiibo profile extractor backed by SAE 1.8.0 definitions."""

    def __init__(self, sae_dir: str | Path | None = None):
        self.sae_dir = Path(sae_dir) if sae_dir is not None else DEFAULT_SAE_DIR
        res = self.sae_dir / "resources"
        self.regions_raw = json.loads((res / "regions.json").read_text(encoding="utf-8"))["regions"]
        self.personality_data = json.loads(
            (res / "personality_data.json").read_text(encoding="utf-8")
        )
        self.characters: dict[str, int] = json.loads(
            (res / "characters.json").read_text(encoding="utf-8")
        )["characters"]
        self.characters_by_id: dict[int, str] = {v: k for k, v in self.characters.items()}
        self.abilities = self._load_abilities(res / "abilities.txt")
        self.abilities_by_id: dict[int, str] = {v: k for k, v in self.abilities.items()}
        default_tpl_path = self.sae_dir / "templates" / "default.json"
        self.default_template: dict[str, str] = (
            json.loads(default_tpl_path.read_text(encoding="utf-8"))
            if default_tpl_path.exists()
            else {}
        )
        self._covered_app_bytes = _compute_covered_app_bytes_amiitools(self.regions_raw)

    @staticmethod
    def _load_abilities(path: Path) -> dict[str, int]:
        mapping: dict[str, int] = {"None": 0}
        with path.open("r", encoding="utf-8") as fh:
            for idx, line in enumerate(fh, start=1):
                name = line.strip()
                if name:
                    mapping[name] = idx
        return mapping

    def inspect_encrypted_header(self, bin_path: str | Path) -> dict[str, Any]:
        """Inspect plaintext NTAG215 header fields without keys or file modification."""
        path = Path(bin_path)
        raw = path.read_bytes()
        digest = _sha256_bytes(raw)
        if not (532 <= len(raw) <= 572):
            raise SaeAdapterError(
                f"Unsupported dump size {len(raw)} bytes (expected 532..572 bytes)"
            )
        cc_hex = raw[0x0C:0x10].hex()
        model_id_bytes = raw[0x54:0x5C]
        model_id_int = int.from_bytes(model_id_bytes, "big")
        matched_char = self.characters_by_id.get(model_id_int)

        unavailable_fields = [
            {
                "internal_name": _slugify(r["name"]),
                "display_name": r["name"],
                "reason": "encrypted_requires_local_retail_keys",
            }
            for r in self.regions_raw
            if r["type"] != "character"
        ]

        return {
            "schema_version": "1.0",
            "data_origin": "extracted",
            "sae_resource_version": SAE_VERSION,
            "source_metadata": {
                "input_format": "encrypted_bin_header_only",
                "file_bytes": len(raw),
                "sha256": digest,
            },
            "verification": {
                "decryption_performed": False,
                "hmac_verified": False,
                "ntag215_cc_hex": cc_hex,
                "ntag215_cc_expected_hex": "f110ffee",
                "ntag215_cc_matches_standard": cc_hex == "f110ffee",
                "initialized_flag": None,
                "app_data_initialized_flag": None,
                "is_ssbu_game_data": None,
                "ssbu_crc32_valid": None,
                "mii_crc16_valid": None,
                "sae_watermark_bit_set": None,
                "note": (
                    "Only plaintext NTAG215 header fields were inspected. "
                    "Encrypted training data, HMAC authenticity, and SSBU CRC32 "
                    "cannot be verified without user-supplied local retail keys."
                ),
            },
            "summary": {
                "character": matched_char,
                "character_model_id_hex": model_id_bytes.hex(),
                "character_model_id_int": model_id_int,
                "personality": None,
                "level_experience": None,
                "cpu_experience": None,
                "learning_enabled": None,
            },
            "fields": [
                {
                    "internal_name": "character",
                    "display_name": "Character",
                    "category": "identity",
                    "layout": "plaintext_header",
                    "byte_offset_hex": "0x054",
                    "bit_start": 0,
                    "bit_length": 64,
                    "bit_order": "big_endian_uint",
                    "raw_value": model_id_int,
                    "converted_value": matched_char,
                    "unit": "enum",
                    "range": None,
                    "source": f"{SAE_SOURCE_PREFIX}:resources/characters.json",
                    "status": "ok" if matched_char is not None else "unknown_enum_raw",
                }
            ],
            "unknown_regions": [],
            "unavailable_fields": unavailable_fields,
        }

    def decode_encrypted_bin(
        self,
        bin_path: str | Path,
        key_path: str | Path | None = None,
        unfixed_key_path: str | Path | None = None,
        locked_key_path: str | Path | None = None,
        *,
        redact_personal: bool = True,
        include_unknown_hex: bool = False,
        verify_hmac: bool = True,
    ) -> dict[str, Any]:
        """Decrypt and decode a retail encrypted .bin file strictly in memory."""
        if key_path is None and (unfixed_key_path is None or locked_key_path is None):
            return self.inspect_encrypted_header(bin_path)

        try:
            from amiibo import AmiiboDump, AmiiboMasterKey
        except ImportError as exc:
            raise MissingDecryptionDependencyError(
                "Decryption requires `pyamiibo` in the local Python environment. "
                "Install it in a venv (`pip install pyamiibo`) or use header-only / "
                "Ryujinx JSON / decrypted modes."
            ) from exc

        path = Path(bin_path)
        raw = path.read_bytes()
        digest = _sha256_bytes(raw)
        if not (532 <= len(raw) <= 572):
            raise SaeAdapterError(
                f"Unsupported dump size {len(raw)} bytes (expected 532..572 bytes)"
            )

        # Normalize to 540 bytes ONLY in memory. Never touch the source file on disk.
        in_memory = bytearray(raw[:540])
        if len(in_memory) < 540:
            in_memory.extend(b"\x00" * (540 - len(in_memory)))

        if key_path is not None:
            master_keys = AmiiboMasterKey.from_combined_bin(Path(key_path).read_bytes())
        else:
            assert unfixed_key_path is not None and locked_key_path is not None
            master_keys = AmiiboMasterKey.from_separate_bin(
                Path(unfixed_key_path).read_bytes(),
                Path(locked_key_path).read_bytes(),
            )

        dump_obj = AmiiboDump(master_keys, bytes(in_memory), is_locked=True)
        dump_obj.unlock(verify=verify_hmac)
        decrypted_dump = bytes(dump_obj.data)

        return self.decode_decrypted_bytes(
            decrypted_dump,
            layout="dump",
            input_format="encrypted_bin",
            source_file_bytes=len(raw),
            source_sha256=digest,
            decryption_performed=True,
            hmac_verified=verify_hmac,
            redact_personal=redact_personal,
            include_unknown_hex=include_unknown_hex,
        )

    def decode_ryujinx_json(
        self,
        json_path: str | Path,
        *,
        redact_personal: bool = True,
        include_unknown_hex: bool = False,
    ) -> dict[str, Any]:
        """Decode a Ryujinx virtual amiibo JSON file without requiring retail keys."""
        path = Path(json_path)
        raw_bytes = path.read_bytes()
        digest = _sha256_bytes(raw_bytes)
        payload = json.loads(raw_bytes.decode("utf-8"))

        dump = bytearray(540)
        # Mark initialized + app-data bits in memory for structured decoding; report origin clearly.
        dump[0x14] = (1 << 4) | (1 << 5)
        amiibo_id_hex = payload["AmiiboId"]
        dump[0x54:0x5C] = bytes.fromhex(amiibo_id_hex)

        app_areas = payload.get("ApplicationAreas") or []
        if app_areas:
            area = app_areas[0]
            app_id = int(area["ApplicationAreaId"])
            app_bytes = base64.b64decode(area["ApplicationArea"])
            if len(app_bytes) != 0xD8:
                raise SaeAdapterError(
                    f"Expected 216-byte ApplicationArea in Ryujinx JSON, got {len(app_bytes)}"
                )
            dump[0x10A:0x10E] = app_id.to_bytes(4, "big")
            dump[0x130:0x208] = app_bytes

        name = payload.get("Name", "")
        if name:
            encoded = name.encode("utf-16-be")[:20].ljust(20, b"\x00")
            dump[0x020:0x034] = encoded

        return self.decode_decrypted_bytes(
            bytes(dump),
            layout="dump",
            input_format="ryujinx_json",
            source_file_bytes=len(raw_bytes),
            source_sha256=digest,
            decryption_performed=False,
            hmac_verified=None,
            redact_personal=redact_personal,
            include_unknown_hex=include_unknown_hex,
        )

    def decode_decrypted_bytes(
        self,
        data: bytes | bytearray,
        *,
        layout: str = "dump",
        input_format: str = "decrypted_dump",
        source_file_bytes: int | None = None,
        source_sha256: str | None = None,
        decryption_performed: bool = False,
        hmac_verified: bool | None = None,
        redact_personal: bool = True,
        include_unknown_hex: bool = False,
    ) -> dict[str, Any]:
        """Decode decrypted 532..540 byte amiibo buffer without modifying input."""
        if layout == "dump":
            dump = bytearray(data[:540])
            if len(dump) < 540:
                dump.extend(b"\x00" * (540 - len(dump)))
            amiitools = dump_to_amiitools_layout(dump)
        elif layout == "amiitools":
            amiitools = bytearray(data[:540])
            if len(amiitools) < 540:
                amiitools.extend(b"\x00" * (540 - len(amiitools)))
            dump = amiitools_to_dump_layout(amiitools)
        else:
            raise SaeAdapterError(f"Unsupported layout: {layout!r}")

        initialized_flag = bool((dump[0x14] >> 4) & 1)
        app_data_flag = bool((dump[0x14] >> 5) & 1)
        ssbu_game_id_hex = bytes(dump[266:270]).hex()
        is_ssbu = ssbu_game_id_hex == SSBU_APP_ID_HEX

        expected_crc = calculate_ssbu_crc32(dump[308:520])
        actual_crc = int.from_bytes(dump[304:308], "little")
        crc_valid = actual_crc == expected_crc

        expected_mii_crc = calculate_mii_crc16(dump[0xA0:0xFE])
        actual_mii_crc = int.from_bytes(dump[0xFE:0x100], "big")
        mii_crc_valid = (
            actual_mii_crc == expected_mii_crc if input_format != "ryujinx_json" else None
        )

        watermark_bit = bool(dump[311] & 1)

        fields: list[dict[str, Any]] = []
        unavailable_fields: list[dict[str, Any]] = []
        signature_to_value: dict[str, float] = {}
        region_behavior_raw: dict[str, int] = {}
        region_behavior_pct: dict[str, float] = {}

        for region in self.regions_raw:
            rtype = region["type"]
            display_name = region["name"]
            internal_name = _slugify(display_name)
            category = _classify_field(region, internal_name)

            if rtype == "implicitsum":
                # Handled in second pass once all counterpart percentages are extracted.
                continue

            start = int(region["start"], 16)
            length = int(region["length"])
            bit_start = int(region.get("bit_start_location", 0))
            in_app_area = 0xDC <= start < 0x1B4

            # Do not fabricate SSBU app fields when dump is not initialized for SSBU.
            if in_app_area and not is_ssbu:
                unavailable_fields.append(
                    {
                        "internal_name": internal_name,
                        "display_name": display_name,
                        "reason": f"not_ssbu_game_data (found_game_id={ssbu_game_id_hex})",
                    }
                )
                fields.append(
                    {
                        "internal_name": internal_name,
                        "display_name": display_name,
                        "category": category,
                        "layout": "amiitools",
                        "byte_offset_hex": f"0x{start:03X}",
                        "bit_start": bit_start,
                        "bit_length": length,
                        "bit_order": rtype,
                        "raw_value": None,
                        "converted_value": None,
                        "unit": None,
                        "range": None,
                        "source": f"{SAE_SOURCE_PREFIX}:resources/regions.json",
                        "status": "unavailable_not_ssbu",
                    }
                )
                continue

            if rtype == "character":
                raw_val = read_bits(amiitools, start, bit_start, length, reverse=False)
                converted = self.characters_by_id.get(raw_val)
                status = "ok" if converted is not None else "unknown_enum_raw"
                fields.append(
                    {
                        "internal_name": internal_name,
                        "display_name": display_name,
                        "category": category,
                        "layout": "amiitools",
                        "byte_offset_hex": f"0x{start:03X}",
                        "bit_start": bit_start,
                        "bit_length": length,
                        "bit_order": "msb_first",
                        "raw_value": raw_val,
                        "converted_value": converted,
                        "unit": "enum",
                        "range": None,
                        "source": f"{SAE_SOURCE_PREFIX}:resources/characters.json",
                        "status": status,
                    }
                )
            elif rtype == "ability":
                raw_val = read_bits(amiitools, start, 0, length, reverse=False)
                converted = self.abilities_by_id.get(raw_val)
                status = "ok" if converted is not None else "unknown_enum_raw"
                fields.append(
                    {
                        "internal_name": internal_name,
                        "display_name": display_name,
                        "category": category,
                        "layout": "amiitools",
                        "byte_offset_hex": f"0x{start:03X}",
                        "bit_start": 0,
                        "bit_length": length,
                        "bit_order": "msb_first",
                        "raw_value": raw_val,
                        "converted_value": converted,
                        "unit": "enum",
                        "range": [0, 255],
                        "source": f"{SAE_SOURCE_PREFIX}:resources/abilities.txt",
                        "status": status,
                    }
                )
            elif rtype == "enum":
                raw_val = read_bits(amiitools, start, bit_start, length, reverse=False)
                inv_opts = {v: k for k, v in region["options"].items()}
                converted = inv_opts.get(raw_val)
                status = "ok" if converted is not None else "unknown_enum_raw"
                fields.append(
                    {
                        "internal_name": internal_name,
                        "display_name": display_name,
                        "category": category,
                        "layout": "amiitools",
                        "byte_offset_hex": f"0x{start:03X}",
                        "bit_start": bit_start,
                        "bit_length": length,
                        "bit_order": "msb_first",
                        "raw_value": raw_val,
                        "converted_value": converted,
                        "unit": "enum",
                        "range": [0, (1 << length) - 1],
                        "source": f"{SAE_SOURCE_PREFIX}:resources/regions.json",
                        "status": status,
                    }
                )
            elif rtype == "unsigned":
                raw_bytes = bytes(amiitools[start : start + length // 8])
                raw_val = int.from_bytes(raw_bytes, "little", signed=False)
                fields.append(
                    {
                        "internal_name": internal_name,
                        "display_name": display_name,
                        "category": category,
                        "layout": "amiitools",
                        "byte_offset_hex": f"0x{start:03X}",
                        "bit_start": 0,
                        "bit_length": length,
                        "bit_order": "little_endian_uint",
                        "raw_value": raw_val,
                        "converted_value": raw_val,
                        "unit": "exp" if "experience" in internal_name else "uint",
                        "range": [0, (1 << length) - 1],
                        "source": f"{SAE_SOURCE_PREFIX}:resources/regions.json",
                        "status": "ok",
                    }
                )
            elif rtype == "signed":
                raw_bytes = bytes(amiitools[start : start + length // 8])
                raw_val = int.from_bytes(raw_bytes, "little", signed=True)
                half = 1 << (length - 1)
                fields.append(
                    {
                        "internal_name": internal_name,
                        "display_name": display_name,
                        "category": category,
                        "layout": "amiitools",
                        "byte_offset_hex": f"0x{start:03X}",
                        "bit_start": 0,
                        "bit_length": length,
                        "bit_order": "little_endian_int",
                        "raw_value": raw_val,
                        "converted_value": raw_val,
                        "unit": "stat",
                        "range": [-half, half - 1],
                        "source": f"{SAE_SOURCE_PREFIX}:resources/regions.json",
                        "status": "ok",
                    }
                )
            elif rtype == "text":
                raw_bytes = bytes(amiitools[start : start + length // 8])
                encoding = "utf-16-be" if region.get("big_endian", True) else "utf-16-le"
                if redact_personal:
                    converted_text: str | None = None
                    status = "redacted"
                    raw_out: Any = None
                else:
                    try:
                        converted_text = raw_bytes.decode(encoding).rstrip("\x00")
                        status = "ok"
                    except UnicodeDecodeError:
                        converted_text = None
                        status = "decode_error"
                    raw_out = raw_bytes.hex()
                fields.append(
                    {
                        "internal_name": internal_name,
                        "display_name": display_name,
                        "category": category,
                        "layout": "amiitools",
                        "byte_offset_hex": f"0x{start:03X}",
                        "bit_start": 0,
                        "bit_length": length,
                        "bit_order": encoding,
                        "raw_value": raw_out,
                        "converted_value": converted_text,
                        "unit": "text",
                        "range": [0, length // 16],
                        "source": f"{SAE_SOURCE_PREFIX}:resources/regions.json",
                        "status": status,
                    }
                )
            elif rtype == "percentage":
                raw_val = read_bits(amiitools, start, bit_start, length, reverse=True)
                max_raw = (1 << length) - 1
                pct = round((raw_val / max_raw) * 100.0, 5)
                sig = f"percentage-{start}-{length}-{bit_start}"
                signature_to_value[sig] = pct
                if display_name.lower() in REGION_TO_PERSONALITY_PARAM:
                    pname = REGION_TO_PERSONALITY_PARAM[display_name.lower()]
                    region_behavior_raw[pname] = raw_val
                    region_behavior_pct[pname] = pct
                fields.append(
                    {
                        "internal_name": internal_name,
                        "display_name": display_name,
                        "category": category,
                        "layout": "amiitools",
                        "byte_offset_hex": f"0x{start:03X}",
                        "bit_start": bit_start,
                        "bit_length": length,
                        "bit_order": "reverse_lsb",
                        "raw_value": raw_val,
                        "converted_value": pct,
                        "unit": "percent",
                        "range": [0.0, 100.0],
                        "raw_range": [0, max_raw],
                        "sae_signature": sig,
                        "source": f"{SAE_SOURCE_PREFIX}:resources/regions.json",
                        "status": "ok",
                    }
                )
            elif rtype == "bits":
                raw_val = read_bits(amiitools, start, bit_start, length, reverse=False)
                fields.append(
                    {
                        "internal_name": internal_name,
                        "display_name": display_name,
                        "category": category,
                        "layout": "amiitools",
                        "byte_offset_hex": f"0x{start:03X}",
                        "bit_start": bit_start,
                        "bit_length": length,
                        "bit_order": "msb_first",
                        "raw_value": raw_val,
                        "converted_value": f"{raw_val:0{length}b}",
                        "unit": "bits",
                        "range": [0, (1 << length) - 1],
                        "source": f"{SAE_SOURCE_PREFIX}:resources/regions.json",
                        "status": "ok",
                    }
                )

        # Second pass: ImplicitSum fields (Jab, Neutral Air, Neutral Air Dodge, Side Taunt, Stage Enemy)
        for region in self.regions_raw:
            if region["type"] != "implicitsum":
                continue
            display_name = region["name"]
            internal_name = _slugify(display_name)
            counterparts: list[str] = list(region["counterparts"])
            if not is_ssbu or not all(sig in signature_to_value for sig in counterparts):
                fields.append(
                    {
                        "internal_name": internal_name,
                        "display_name": display_name,
                        "category": _classify_field(region, internal_name),
                        "layout": "derived",
                        "byte_offset_hex": None,
                        "bit_start": None,
                        "bit_length": None,
                        "bit_order": "derived_implicit_sum",
                        "raw_value": None,
                        "converted_value": None,
                        "unit": "percent",
                        "range": [0.0, 100.0],
                        "counterparts": counterparts,
                        "source": f"{SAE_SOURCE_PREFIX}:resources/regions.json",
                        "status": "unavailable_not_ssbu",
                    }
                )
                continue

            rem = 100.0 - sum(signature_to_value[sig] for sig in counterparts)
            rem = round(rem, 5)
            if -0.01 < rem < 0.01:
                rem = 0.0
            fields.append(
                {
                    "internal_name": internal_name,
                    "display_name": display_name,
                    "category": _classify_field(region, internal_name),
                    "layout": "derived",
                    "byte_offset_hex": None,
                    "bit_start": None,
                    "bit_length": None,
                    "bit_order": "derived_implicit_sum",
                    "raw_value": None,
                    "converted_value": rem,
                    "unit": "percent",
                    "range": [0.0, 100.0],
                    "counterparts": counterparts,
                    "source": f"{SAE_SOURCE_PREFIX}:resources/regions.json",
                    "status": "ok",
                }
            )

        # Cross-check behavior bitstream from dump[0x1BC:0x1F6] against regions.json extraction
        personality_result: dict[str, Any] | None = None
        cross_check_passed: bool | None = None
        cross_check_mismatches: list[dict[str, Any]] = []

        if is_ssbu:
            bitstream_raw, bitstream_pct = _decode_behavior_bitstream_from_dump(dump)
            all_zero = bytes(dump[0x1BC:0x1F6]) == (b"\x00" * 58)
            personality_result = calculate_personality(
                bitstream_pct, self.personality_data, all_zero_behavior=all_zero
            )
            for pname, _size in PERSONALITY_PARAM_DEFS:
                if pname not in region_behavior_raw or region_behavior_raw[pname] != bitstream_raw[pname]:
                    cross_check_mismatches.append(
                        {
                            "param": pname,
                            "regions_raw": region_behavior_raw.get(pname),
                            "bitstream_raw": bitstream_raw[pname],
                        }
                    )
            cross_check_passed = len(cross_check_mismatches) == 0

        # Compare against SAE 1.8.0 templates/default.json (generic baseline, NOT character-verified)
        default_diff: dict[str, Any] = {
            "baseline_source": f"{SAE_SOURCE_PREFIX}:templates/default.json",
            "baseline_caveat": (
                "SAE default.json is a community generic default template, not a verified "
                "character-specific Lv1 untrained dump."
            ),
            "deltas": [],
        }
        if is_ssbu and self.default_template:
            sig_to_field = {
                f["sae_signature"]: f for f in fields if "sae_signature" in f and f["status"] == "ok"
            }
            for sig, tpl_str in self.default_template.items():
                if sig in sig_to_field:
                    tpl_val = float(tpl_str)
                    cur_val = float(sig_to_field[sig]["converted_value"])
                    delta = round(cur_val - tpl_val, 5)
                    if abs(delta) > 0.001:
                        default_diff["deltas"].append(
                            {
                                "internal_name": sig_to_field[sig]["internal_name"],
                                "display_name": sig_to_field[sig]["display_name"],
                                "current_value": cur_val,
                                "template_default": tpl_val,
                                "delta": delta,
                            }
                        )
            default_diff["deltas"].sort(key=lambda d: abs(d["delta"]), reverse=True)

        field_by_name = {f["internal_name"]: f for f in fields}
        summary = {
            "character": field_by_name["character"]["converted_value"],
            "character_model_id_int": field_by_name["character"]["raw_value"],
            "level_experience": field_by_name["level_experience"]["converted_value"],
            "level_experience_note": "SAE regions.json documents 3912 as Lv50; intermediate curve not assumed.",
            "cpu_experience": field_by_name["cpu_experience"]["converted_value"],
            "cpu_experience_note": "SAE regions.json documents 2765 as CPU Lv9.",
            "learning": field_by_name["learning"]["converted_value"],
            "learning_enabled": (
                field_by_name["learning"]["raw_value"] == 1
                if field_by_name["learning"]["status"] == "ok"
                else None
            ),
            "personality": personality_result["name"] if personality_result else None,
            "personality_detail": personality_result,
            "spirit_type": field_by_name["spirit_type"]["converted_value"],
            "attack_stat": field_by_name["attack_stat"]["converted_value"],
            "defense_stat": field_by_name["defense_stat"]["converted_value"],
            "abilities": [
                field_by_name["ability_1"]["converted_value"],
                field_by_name["ability_2"]["converted_value"],
                field_by_name["ability_3"]["converted_value"],
            ],
            "alternate_skin": field_by_name["alternate_skin"]["converted_value"],
        }

        unknown_regions = (
            _find_unknown_regions(amiitools, self._covered_app_bytes, include_hex=include_unknown_hex)
            if is_ssbu
            else []
        )

        return {
            "schema_version": "1.0",
            "data_origin": "extracted",
            "sae_resource_version": SAE_VERSION,
            "source_metadata": {
                "input_format": input_format,
                "file_bytes": source_file_bytes if source_file_bytes is not None else len(data),
                "sha256": source_sha256 if source_sha256 is not None else _sha256_bytes(bytes(data)),
            },
            "verification": {
                "decryption_performed": decryption_performed,
                "hmac_verified": hmac_verified,
                "initialized_flag": initialized_flag,
                "app_data_initialized_flag": app_data_flag,
                "ssbu_game_id_hex": ssbu_game_id_hex,
                "is_ssbu_game_data": is_ssbu,
                "ssbu_crc32_expected_hex": f"{expected_crc:08x}",
                "ssbu_crc32_actual_hex": f"{actual_crc:08x}",
                "ssbu_crc32_valid": crc_valid,
                "mii_crc16_valid": mii_crc_valid,
                "sae_watermark_bit_set": watermark_bit,
                "behavior_cross_check_passed": cross_check_passed,
                "behavior_cross_check_mismatches": cross_check_mismatches,
            },
            "summary": summary,
            "fields": fields,
            "default_template_diff": default_diff,
            "unknown_regions": unknown_regions,
            "unavailable_fields": unavailable_fields,
        }


def compare_profiles(profile_a: dict[str, Any], profile_b: dict[str, Any]) -> dict[str, Any]:
    """Compare two extracted profiles on normalized fields (never raw encrypted bytes)."""
    fields_a = {f["internal_name"]: f for f in profile_a.get("fields", [])}
    fields_b = {f["internal_name"]: f for f in profile_b.get("fields", [])}
    all_names = sorted(set(fields_a) | set(fields_b))

    changes: list[dict[str, Any]] = []
    for name in all_names:
        fa = fields_a.get(name)
        fb = fields_b.get(name)
        va = fa.get("converted_value") if fa else None
        vb = fb.get("converted_value") if fb else None
        sa = fa.get("status") if fa else "missing"
        sb = fb.get("status") if fb else "missing"
        if va != vb or sa != sb:
            delta: float | None = None
            if isinstance(va, (int, float)) and isinstance(vb, (int, float)):
                delta = round(float(vb) - float(va), 5)
            changes.append(
                {
                    "internal_name": name,
                    "display_name": (fa or fb or {}).get("display_name", name),
                    "value_a": va,
                    "value_b": vb,
                    "status_a": sa,
                    "status_b": sb,
                    "delta": delta,
                }
            )

    return {
        "schema_version": "1.0",
        "sha256_a": profile_a.get("source_metadata", {}).get("sha256"),
        "sha256_b": profile_b.get("source_metadata", {}).get("sha256"),
        "personality_a": profile_a.get("summary", {}).get("personality"),
        "personality_b": profile_b.get("summary", {}).get("personality"),
        "changed_field_count": len(changes),
        "changes": changes,
    }


def _build_cli() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Read-only SSBU amiibo decoder adapter (SAE 1.8.0 compatible)."
    )
    parser.add_argument("--sae-dir", default=None, help="Optional SAE 1.8.0 resource root.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_decode = sub.add_parser("decode", help="Decode an amiibo dump or Ryujinx JSON read-only.")
    p_decode.add_argument("source", help="Path to .bin or Ryujinx .json file.")
    p_decode.add_argument("--key", default=None, help="Path to user-owned key_retail.bin.")
    p_decode.add_argument("--unfixed-key", default=None, help="Path to unfixed-info.bin.")
    p_decode.add_argument("--locked-key", default=None, help="Path to locked-secret.bin.")
    p_decode.add_argument(
        "--decrypted",
        choices=("dump", "amiitools"),
        default=None,
        help="Treat input .bin as already decrypted in the given layout.",
    )
    p_decode.add_argument(
        "--include-names",
        action="store_true",
        help="Include amiibo/owner Mii text fields (redacted by default for safety).",
    )
    p_decode.add_argument(
        "--include-unknown-hex",
        action="store_true",
        help="Include raw hex for unmapped SSBU AppArea bytes.",
    )
    p_decode.add_argument("--out", default=None, help="Optional JSON output file path.")

    p_diff = sub.add_parser("compare", help="Compare two decoded profile JSON files.")
    p_diff.add_argument("profile_a")
    p_diff.add_argument("profile_b")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_cli()
    args = parser.parse_args(argv)
    decoder = SaeReadOnlyDecoder(sae_dir=args.sae_dir)

    if args.command == "decode":
        src = Path(args.source)
        redact = not args.include_names
        if src.suffix.lower() == ".json":
            result = decoder.decode_ryujinx_json(
                src,
                redact_personal=redact,
                include_unknown_hex=args.include_unknown_hex,
            )
        elif args.decrypted is not None:
            raw = src.read_bytes()
            result = decoder.decode_decrypted_bytes(
                raw,
                layout=args.decrypted,
                input_format=f"decrypted_{args.decrypted}",
                source_file_bytes=len(raw),
                source_sha256=_sha256_bytes(raw),
                redact_personal=redact,
                include_unknown_hex=args.include_unknown_hex,
            )
        else:
            result = decoder.decode_encrypted_bin(
                src,
                key_path=args.key,
                unfixed_key_path=args.unfixed_key,
                locked_key_path=args.locked_key,
                redact_personal=redact,
                include_unknown_hex=args.include_unknown_hex,
            )
        text = json.dumps(result, indent=2, ensure_ascii=False)
        if args.out:
            Path(args.out).write_text(text, encoding="utf-8")
        else:
            print(text)
        return 0

    pa = json.loads(Path(args.profile_a).read_text(encoding="utf-8"))
    pb = json.loads(Path(args.profile_b).read_text(encoding="utf-8"))
    print(json.dumps(compare_profiles(pa, pb), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
