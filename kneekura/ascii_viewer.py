"""ASCII spectator renderer projecting game telemetry coordinates onto a 2D grid.

Implements the spectator specification in docs/LEAGUE-MANAGER.md and
docs/RYUJINX-DEBUG-LAB.md:
- Projects observed coordinates only (never simulates separate physics).
- Supports independent display refresh throttling without skipping game ticks.
- Supports toggleable overlay layers (platforms, ledges, hitboxes, velocity).
- Always labels [SYNTHETIC] vs [LIVE] data source clearly in the HUD.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable


@dataclass
class AsciiRenderConfig:
    width: int = 64
    height: int = 20
    display_hz: int = 15
    game_hz: int = 60
    show_platforms: bool = True
    show_ledges: bool = True
    show_hitboxes: bool = True
    show_velocity: bool = False
    show_status_footer: bool = True

    def should_render_frame(self, game_frame: int) -> bool:
        """Return True if this game frame falls on the display refresh cadence."""
        if self.display_hz <= 0:
            return False
        step = max(1, round(self.game_hz / self.display_hz))
        return (game_frame % step) == 0


def _project_point(
    x: float,
    y: float,
    bounds: dict[str, float],
    inner_w: int,
    inner_h: int,
) -> tuple[int, int]:
    left, right = bounds["left"], bounds["right"]
    bottom, top = bounds["bottom"], bounds["top"]
    nx = (x - left) / max(1e-6, right - left)
    ny = (y - bottom) / max(1e-6, top - bottom)
    col = max(0, min(inner_w - 1, int(round(nx * (inner_w - 1)))))
    row = max(0, min(inner_h - 1, int(round((1.0 - ny) * (inner_h - 1)))))
    return col, row


def render_frame_ascii(
    event: dict[str, Any],
    config: AsciiRenderConfig | None = None,
) -> str:
    """Render a single `frame_state` telemetry event into an ASCII frame."""
    cfg = config or AsciiRenderConfig()
    payload = event.get("payload", {})
    stage = payload.get("stage") or {}
    fighters = payload.get("fighters") or []

    bounds = stage.get("blastzones") or {
        "left": -200.0,
        "right": 200.0,
        "bottom": -120.0,
        "top": 160.0,
    }

    inner_w = max(20, cfg.width - 2)
    inner_h = max(8, cfg.height - 2)
    grid = [[" " for _ in range(inner_w)] for _ in range(inner_h)]

    def put(col: int, row: int, ch: str) -> None:
        if 0 <= row < inner_h and 0 <= col < inner_w:
            grid[row][col] = ch

    def draw_hline(x1: float, x2: float, y: float, ch: str) -> None:
        c1, r = _project_point(x1, y, bounds, inner_w, inner_h)
        c2, _ = _project_point(x2, y, bounds, inner_w, inner_h)
        for c in range(min(c1, c2), max(c1, c2) + 1):
            put(c, r, ch)

    main_stage = stage.get("main_stage")
    if isinstance(main_stage, dict):
        draw_hline(main_stage["left"], main_stage["right"], main_stage["y"], "=")

    if cfg.show_platforms:
        for plat in stage.get("platforms") or []:
            draw_hline(plat["left"], plat["right"], plat["y"], "-")

    if cfg.show_ledges:
        for ledge in stage.get("ledges") or []:
            c, r = _project_point(ledge["x"], ledge["y"], bounds, inner_w, inner_h)
            put(c, r, "^")

    labels = "ABCDEFGH"
    hud_parts: list[str] = []
    footer_lines: list[str] = []

    for idx, fighter in enumerate(fighters):
        slot = fighter.get("slot", idx)
        marker = labels[slot % len(labels)]
        pos = fighter.get("position")
        facing = fighter.get("facing")
        pct = fighter.get("percent")
        stocks = fighter.get("stocks")
        kind = fighter.get("fighter_kind") or "UNKNOWN"
        ctrl = fighter.get("control_kind") or "UNKNOWN"
        status = fighter.get("status") or "UNKNOWN"

        pct_str = f"{pct:5.1f}%" if isinstance(pct, (int, float)) else "  ?  %"
        stk_str = f"x{stocks}" if isinstance(stocks, int) else "x?"
        hud_parts.append(f"{marker}[{kind}/{ctrl}] {pct_str} {stk_str}")

        fc = fr = None
        if isinstance(pos, (list, tuple)) and len(pos) >= 2 and pos[0] is not None and pos[1] is not None:
            fc, fr = _project_point(float(pos[0]), float(pos[1]), bounds, inner_w, inner_h)
            if facing == 1:
                put(fc + 1, fr, ">")
            elif facing == -1:
                put(fc - 1, fr, "<")
            if cfg.show_velocity:
                vel = fighter.get("velocity")
                if isinstance(vel, (list, tuple)) and len(vel) >= 2:
                    if vel[1] is not None and abs(float(vel[1])) > 0.5:
                        put(fc, fr - 1 if float(vel[1]) > 0 else fr + 1, "^" if float(vel[1]) > 0 else "v")

        if cfg.show_hitboxes and fighter.get("hitbox"):
            for hb in fighter["hitbox"]:
                if isinstance(hb, dict) and "x" in hb and "y" in hb:
                    hc, hr = _project_point(hb["x"], hb["y"], bounds, inner_w, inner_h)
                    put(hc, hr, "*")

        # Fighter marker always stays visible on top of facing/hitbox layers.
        if fc is not None and fr is not None:
            put(fc, fr, marker)

        if cfg.show_status_footer:
            mframe = fighter.get("motion_frame")
            mf_str = str(mframe) if mframe is not None else "?"
            footer_lines.append(
                f"  {marker}: {fighter.get('local_instance_id') or 'unknown'} | status={status} (f={mf_str})"
            )

    source_tag = "SYNTHETIC" if event.get("data_source") == "synthetic" else "LIVE"
    frame_no = event.get("game_frame")
    frame_str = f"{frame_no:06d}" if isinstance(frame_no, int) else "------"
    header = f"[{source_tag}] F:{frame_str}  " + "   ".join(hud_parts)
    border = "+" + ("-" * inner_w) + "+"

    lines = [header, border]
    for row in grid:
        lines.append("|" + "".join(row) + "|")
    lines.append(border)
    if cfg.show_status_footer and footer_lines:
        lines.extend(footer_lines)
    return "\n".join(lines)


def select_frames_for_display(
    events: Iterable[dict[str, Any]],
    config: AsciiRenderConfig | None = None,
) -> list[dict[str, Any]]:
    """Filter frame_state events according to display_hz without altering underlying frames."""
    cfg = config or AsciiRenderConfig()
    selected: list[dict[str, Any]] = []
    for ev in events:
        if ev.get("event_type") != "frame_state":
            continue
        frame = ev.get("game_frame")
        if isinstance(frame, int) and cfg.should_render_frame(frame):
            selected.append(ev)
    return selected


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render JSONL telemetry frames as ASCII.")
    parser.add_argument("jsonl_path", help="Path to telemetry JSONL log file.")
    parser.add_argument("--frame", type=int, default=None, help="Specific game_frame to render.")
    parser.add_argument("--width", type=int, default=64)
    parser.add_argument("--height", type=int, default=18)
    parser.add_argument("--hz", type=int, default=15)
    args = parser.parse_args(argv)

    events = [
        json.loads(line)
        for line in Path(args.jsonl_path).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    cfg = AsciiRenderConfig(width=args.width, height=args.height, display_hz=args.hz)
    frame_events = [e for e in events if e.get("event_type") == "frame_state"]
    if not frame_events:
        print("No frame_state events found.")
        return 1

    if args.frame is not None:
        target = next((e for e in frame_events if e.get("game_frame") == args.frame), None)
        if target is None:
            print(f"Frame {args.frame} not found.")
            return 1
        print(render_frame_ascii(target, cfg))
        return 0

    selected = select_frames_for_display(frame_events, cfg)
    print(render_frame_ascii(selected[-1] if selected else frame_events[-1], cfg))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
