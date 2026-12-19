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
            raise ValueError("回放模式需要有效的图片文件或非空图片目录")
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
        print("未检测到可见窗口（或当前不在 Windows 环境）。")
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
            raise ValueError("--preview-base 仅用于 --display-mode preview")
        if args.replay is not None:
            if (args.region or args.capture_mode != "screen" or args.click_mode != "mouse"
                    or args.display_mode != "disabled"):
                raise ValueError("--replay 独立运行，不能同时指定其他截图、点击或显示模式")
            backend = _ReplayImageBackend(args.replay)
        else:
            backend = Win32WindowBackend(
                title_substring=args.window,
                click_hold_ms=args.click_hold_ms,
                capture_mode=args.capture_mode,
                capture_indicator=args.capture_indicator,
                click_mode=args.click_mode,
                display_mode=args.display_mode,
                preview_base=args.preview_base,
                region=args.region,
            )
        server = BridgeServer(backend, host=args.host, port=args.port,
                              token=args.token, quiet=not args.verbose)
    except (RuntimeError, ValueError, OSError, OverflowError) as exc:
        if isinstance(backend, Win32WindowBackend):
            backend.close()
        print(f"启动桥接服务失败: {exc}", file=sys.stderr)
        return 2
    host, port = server.server_address
    print(f"监听 http://{host}:{port} | 目标：{backend.describe()} | 鉴权：{'已开启' if args.token else '无'}")
    if args.replay is None:
        print(f"截图 {args.capture_mode} | 捕获框 {args.capture_indicator} | 点击 {args.click_mode} | "
              f"显示 {args.display_mode} | ESC / F12 锁定急停，重启解除。")
    print("Ctrl+C 停止服务。")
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
        description="Windows 轻量窗口抓帧与鼠标点击 HTTP 桥接服务（供 Linux/WSL2 端连接）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("windows", help="列出当前 Windows 可见窗口标题与客户区尺寸")

    p_serve = sub.add_parser("serve", help="启动 HTTP 抓帧与点击桥接服务")
    p_serve.add_argument("--window", default="线下聚会游戏", help="目标窗口标题关键字（默认 线下聚会游戏）")
    p_serve.add_argument("--host", default="127.0.0.1", help="监听地址（WSL2 NAT 或局域网可用 0.0.0.0）")
    p_serve.add_argument("--port", type=int, default=18765, help="监听端口（默认 18765）")
    p_serve.add_argument("--token", default=os.environ.get("WIN_SCREEN_BRIDGE_TOKEN", ""),
                         help="Bearer 令牌，非本机监听必填，也可由 WIN_SCREEN_BRIDGE_TOKEN 提供")
    p_serve.add_argument("--capture-mode", choices=("screen", "window", "region"), default="screen")
    p_serve.add_argument("--capture-indicator", choices=("on", "off"), default="on",
                         help="标出捕获范围，默认开启。灰色表示已绑定，绿色表示最近 2 秒内成功取帧")
    p_serve.add_argument("--region", type=int, nargs=4, metavar=("X", "Y", "W", "H"),
                         help="固定屏幕区域，物理像素，须完整位于绑定窗口客户区内")
    p_serve.add_argument("--click-mode", choices=("mouse", "message", "disabled"), default="mouse")
    p_serve.add_argument("--display-mode", choices=("disabled", "overlay", "preview"), default="disabled",
                         help="透明提示层或独立预览，默认关闭。仅人工点击时请同时指定 --click-mode disabled")
    p_serve.add_argument("--preview-base", choices=("capture", "blank"),
                         help="独立预览底图：实时截图（默认）或空白画布")
    p_serve.add_argument("--click-hold-ms", type=int, default=35, help="鼠标按下持续毫秒数（默认 35ms）")
    p_serve.add_argument("--replay", nargs="+", default=None, help="可选：以离线图片代替 Win32 窗口进行测试")
    p_serve.add_argument("--verbose", action="store_true", help="打印 HTTP 请求日志")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "windows":
        return _cmd_windows(args)
    if args.command == "serve":
        return _cmd_serve(args)
    return 1
