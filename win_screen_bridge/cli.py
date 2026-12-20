"""CLI entrypoint for the standalone Windows capture & click bridge."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
from typing import Sequence

from PIL import Image

from .server import BridgeServer, check_access
from .win32_capture import Win32WindowBackend, list_visible_windows


class _ReplayImageBackend:
    """Minimal replay backend for testing `serve --replay` without Win32."""

    def __init__(self, paths: Sequence[str | Path]) -> None:
        resolved: list[Path] = []
        for p in paths:
            path = Path(p)
            if path.is_dir():
                resolved.extend(
                    sorted(
                        f
                        for f in path.iterdir()
                        if f.is_file() and f.suffix.lower() in {".png", ".jpg", ".jpeg", ".bmp", ".webp"}
                    )
                )
            else:
                resolved.append(path)
        if not resolved or not all(p.is_file() for p in resolved):
            raise ValueError("Replay mode needs valid image files or a non-empty image directory")
        self.paths = resolved
        self._idx = 0
        self.emergency_stopped = False

    def capture_image(self) -> Image.Image | None:
        if self._idx >= len(self.paths):
            return None
        path = self.paths[self._idx]
        self._idx += 1
        with Image.open(path) as img:
            return img.convert("RGB")

    def windows(self) -> list:
        return []

    def click(self, x: int, y: int, label: str = "", button: str = "left") -> bool:
        if self.emergency_stopped:
            return False
        return True

    def is_emergency_stop_pressed(self) -> bool:
        return self.emergency_stopped

    def describe(self) -> str:
        return f"replay({len(self.paths)} frames)"


def _cmd_windows(_args: argparse.Namespace) -> int:
    wins = list_visible_windows()
    if not wins:
        print("No visible windows found (or not running on Windows).")
        return 0
    for w in wins:
        print(f"hwnd=0x{int(w['hwnd']):08x}  ({w['x']},{w['y']})  "
              f"{w['width']}x{w['height']}  {w['title']}")
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    backend = None
    try:
        check_access(args.host, args.token)
        if args.preview_base is not None and args.display_mode != "preview":
            raise ValueError("--preview-base requires --display-mode preview")
        if args.capture_dir is not None and not args.hotkey:
            raise ValueError("--capture-dir requires at least one --hotkey")
        if args.replay is not None:
            if (args.region or args.capture_mode != "screen" or args.click_mode != "mouse"
                    or args.display_mode != "disabled" or args.hotkey or args.capture_dir):
                raise ValueError("--replay runs standalone and cannot be combined with other "
                                 "capture, click, display or hotkey modes")
            backend = _ReplayImageBackend(args.replay)
        else:
            backend = Win32WindowBackend(
                title_substring=args.window,
                click_hold_ms=args.click_hold_ms,
                move_ms=args.move_ms,
                click_delay_ms=args.click_delay_ms,
                click_radius=args.click_radius,
                capture_mode=args.capture_mode,
                capture_indicator=args.capture_indicator,
                click_mode=args.click_mode,
                display_mode=args.display_mode,
                preview_base=args.preview_base,
                region=args.region,
                hotkeys=args.hotkey,
                capture_dir=args.capture_dir,
            )
        server = BridgeServer(backend, host=args.host, port=args.port,
                              token=args.token, quiet=not args.verbose)
    except (RuntimeError, ValueError, OSError, OverflowError) as exc:
        if isinstance(backend, Win32WindowBackend):
            backend.close()
        print(f"Failed to start the bridge: {exc}", file=sys.stderr)
        return 2
    host, port = server.server_address
    print(f"Listening on http://{host}:{port} | target: {backend.describe()} | "
          f"auth: {'on' if args.token else 'off'}")
    if args.replay is None:
        print(f"Capture {args.capture_mode} | indicator {args.capture_indicator} | "
              f"click {args.click_mode} | display {args.display_mode} | "
              f"ESC / F12 locks the emergency stop until restart.")
        if isinstance(backend, Win32WindowBackend) and backend.hotkeys and backend.capture_store:
            keys = ", ".join(
                f"{h.combo}:{h.label}" if h.label else h.combo for h in backend.hotkeys
            )
            print(f"Hotkeys [{keys}] -> {backend.capture_store.directory}")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="win-screen-bridge",
        description="Lightweight HTTP bridge for Windows window capture and mouse clicks "
                    "(for Linux/WSL2 clients)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("windows", help="List visible Windows windows with their client-area size")

    p_serve = sub.add_parser("serve", help="Start the HTTP capture and click bridge")
    p_serve.add_argument("--window", default="线下聚会游戏",
                         help="Target window title keyword (default: %(default)s)")
    p_serve.add_argument("--host", default="127.0.0.1",
                         help="Listen address (use 0.0.0.0 for WSL2 NAT or LAN)")
    p_serve.add_argument("--port", type=int, default=18765, help="Listen port (default: %(default)s)")
    p_serve.add_argument("--token", default=os.environ.get("WIN_SCREEN_BRIDGE_TOKEN", ""),
                         help="Bearer token; required when not listening on loopback; "
                              "also read from WIN_SCREEN_BRIDGE_TOKEN")
    p_serve.add_argument("--capture-mode", choices=("screen", "window", "region"), default="screen")
    p_serve.add_argument("--capture-indicator", choices=("on", "off"), default="on",
                         help="Outline the capture area (default: on). Gray means bound; "
                              "green means a frame was captured in the last 2 seconds")
    p_serve.add_argument("--region", type=int, nargs=4, metavar=("X", "Y", "W", "H"),
                         help="Fixed screen region in physical pixels; must lie entirely "
                              "inside the bound window's client area")
    p_serve.add_argument("--click-mode", choices=("mouse", "message", "disabled"), default="mouse")
    p_serve.add_argument("--display-mode", choices=("disabled", "overlay", "preview"), default="disabled",
                         help="Click-through hint overlay or standalone preview (default: disabled). "
                              "Add --click-mode disabled when the user clicks manually")
    p_serve.add_argument("--preview-base", choices=("capture", "blank"),
                         help="Preview background: live capture (default) or a blank canvas")
    p_serve.add_argument("--click-radius", type=int, default=2,
                         help="Random mouse offset radius in pixels (0-32, 0 for exact, default: %(default)s)")
    p_serve.add_argument("--move-ms", type=int, default=300,
                         help="Maximum cursor travel time in mouse mode (0-1000 ms, default: %(default)s)")
    p_serve.add_argument("--click-delay-ms", type=int, default=55,
                         help="Pause before button-down in mouse mode (0-1000 ms, default: %(default)s)")
    p_serve.add_argument("--click-hold-ms", type=int, default=35,
                         help="Mouse button hold time in milliseconds (default: %(default)s)")
    p_serve.add_argument("--hotkey", action="append", default=None, metavar="COMBO[:LABEL]",
                         help="Global hotkey to capture and save a frame, e.g. 'ctrl+shift+s' "
                              "or 'alt+1:battle' (may be repeated)")
    p_serve.add_argument("--capture-dir", default=None, metavar="DIR",
                         help="Directory for persisted hotkey captures "
                              "(default: ~/.win-screen-bridge/captures)")
    p_serve.add_argument("--replay", nargs="+", default=None,
                         help="Optional: use offline images instead of a Win32 window for testing")
    p_serve.add_argument("--verbose", action="store_true", help="Print HTTP request logs")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "windows":
        return _cmd_windows(args)
    if args.command == "serve":
        return _cmd_serve(args)
    return 1
