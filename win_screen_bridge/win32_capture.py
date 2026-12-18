"""Single-target capture, click policy and emergency stop."""

from __future__ import annotations

import sys
import threading
from functools import partial
from typing import NamedTuple, Protocol

from PIL import Image

if sys.platform == "win32":
    from . import _win32 as native


class CaptureBackend(Protocol):
    def capture_image(self) -> Image.Image | None: ...
    def click(self, x: int, y: int, label: str = "", button: str = "left") -> bool: ...
    def is_emergency_stop_pressed(self) -> bool: ...
    def describe(self) -> str: ...


class TargetUnavailable(RuntimeError):
    """The original target cannot be used safely."""


class Area(NamedTuple):
    x: int
    y: int
    width: int
    height: int

    def contains(self, x: int, y: int) -> bool:
        return self.x <= x < self.x + self.width and self.y <= y < self.y + self.height

    def includes(self, other: Area) -> bool:
        return (self.contains(other.x, other.y)
                and self.contains(other.x + other.width - 1, other.y + other.height - 1))


def list_visible_windows() -> list[dict[str, object]]:
    if sys.platform != "win32":
        return []
    native.enable_dpi()
    return native.windows()


class Win32WindowBackend:
    """Bind once. Never redirect input to a newly matched window."""

    def __init__(self, title_substring: str = "线下聚会游戏", click_hold_ms: int = 35,
                 *, capture_mode: str = "screen", click_mode: str = "mouse",
                 region: tuple[int, int, int, int] | None = None) -> None:
        if sys.platform != "win32":
            raise RuntimeError("仅支持 Windows，其他系统可用 --replay。")
        if capture_mode not in ("screen", "window", "region") or click_mode not in ("mouse", "message", "disabled"):
            raise ValueError("未知截图或点击模式")
        if (capture_mode == "region") != (region is not None):
            raise ValueError("--capture-mode region 必须配合 --region X Y W H 使用")
        if not 1 <= click_hold_ms <= 1000:
            raise ValueError("click-hold-ms 应在 1 到 1000 之间")
        self.region = Area(*region) if region is not None else None
        if self.region and (self.region.width <= 0 or self.region.height <= 0):
            raise ValueError("区域宽高必须为正数")
        self.title_substring = title_substring.strip()
        if not self.title_substring:
            raise ValueError("窗口标题不能为空")
        self.capture_mode, self.click_mode = capture_mode, click_mode
        self.click_hold_ms = click_hold_ms
        matches = [w for w in list_visible_windows() if self.title_substring in str(w["title"])]
        if len(matches) != 1:
            raise RuntimeError(f"标题 {self.title_substring!r} 匹配了 {len(matches)} 个窗口，请指定唯一目标。")
        self.hwnd = int(matches[0]["hwnd"])
        self._owner = native.owner(self.hwnd)
        if not self._owner:
            raise TargetUnavailable("target_lost")
        if self.region:
            self._area()
        self._stop = threading.Event()
        self._closed = threading.Event()
        self._input_lock = threading.Lock()
        self._watcher = threading.Thread(target=self._watch_keys, name="bridge-stop", daemon=True)
        self._watcher.start()

    def _watch_keys(self) -> None:
        try:
            while not self._closed.wait(0.01):
                if self.is_emergency_stop_pressed():
                    return
        finally:
            self._stop.set()

    def is_emergency_stop_pressed(self) -> bool:
        if not self._stop.is_set() and native.stop_pressed():
            self._stop.set()
        return self._stop.is_set()

    def close(self) -> None:
        self._stop.set()
        self._closed.set()
        self._watcher.join(timeout=1)
        # Allow a pending button-up to complete before the process exits.
        with self._input_lock:
            pass

    def _area(self) -> Area:
        if native.owner(self.hwnd) != self._owner or self.title_substring not in native.title(self.hwnd):
            raise TargetUnavailable("target_lost")
        if not native.visible(self.hwnd):
            raise TargetUnavailable("target_hidden")
        rect = native.client_rect(self.hwnd)
        if not rect:
            raise TargetUnavailable("target_unavailable")
        client = Area(*rect)
        if self.region and not client.includes(self.region):
            raise TargetUnavailable("region_outside_target")
        return self.region or client

    def _guard(self, area: Area) -> str | None:
        if self.click_mode == "disabled":
            return "click_disabled"
        if native.covered(self.hwnd):
            return "target_covered"
        cursor = native.cursor()
        if not cursor or not area.contains(*cursor):
            return "cursor_outside"
        if not native.hit(self.hwnd, *cursor):
            return "target_covered"
        return None

    def status(self) -> dict[str, object]:
        area = None
        try:
            area = self._area()
            reason = self._guard(area)
            available = True
        except TargetUnavailable as exc:
            reason, available = str(exc), False
        if self.is_emergency_stop_pressed():
            reason = "emergency_stopped"
        return dict(target_available=available, area=area._asdict() if area else None,
                    capture_mode=self.capture_mode,
                    click_mode=self.click_mode, click_allowed=reason is None, reason=reason)

    def capture_image(self) -> Image.Image | None:
        area = self._area()
        window = self.capture_mode == "window"
        if not window and native.covered(self.hwnd):
            return None
        img = native.capture(self.hwnd, area, window)
        # Do not publish a desktop crop if the window moved or became obscured.
        if self._area() != area or (not window and native.covered(self.hwnd)):
            return None
        return img

    def click(self, x: int, y: int, label: str = "", button: str = "left") -> bool:
        return self.click_checked(x, y, label, button) is None

    def click_checked(self, x: int, y: int, label: str = "", button: str = "left") -> str | None:
        """Return a rejection reason or None if both input events were sent."""
        if not self._input_lock.acquire(blocking=False):
            return "busy"
        try:
            if self.is_emergency_stop_pressed():
                return "emergency_stopped"
            if self.click_mode == "disabled":
                return "click_disabled"
            area = self._area()
            if (type(x) is not int or type(y) is not int or button not in ("left", "right")
                    or not (0 <= x < area.width and 0 <= y < area.height)):
                return "invalid_click"
            if reason := self._guard(area):
                return reason
            px, py = area.x + x, area.y + y
            child = native.hit(self.hwnd, px, py)
            if not child:
                return "target_covered"
            if self.is_emergency_stop_pressed():
                return "emergency_stopped"
            if self.click_mode == "mouse":
                if not native.move(px, py):
                    return "move_failed"
                emit = partial(native.mouse, button)
            else:
                target = native.message_target(child, px, py, button)
                if not target:
                    return "invalid_click"
                emit = partial(native.post, target)

            if self._area() != area or native.hit(self.hwnd, px, py) != child:
                return "target_changed"
            if reason := self._guard(area):
                return reason
            if self.click_mode == "mouse" and native.cursor() != (px, py):
                return "cursor_moved"
            if self.is_emergency_stop_pressed():
                return "emergency_stopped"
            if not emit(True):
                return "input_failed"
            try:
                self._stop.wait(self.click_hold_ms / 1000)
            finally:
                released = emit(False)
            if not released:
                self._stop.set()
                return "release_failed"
            return None
        finally:
            self._input_lock.release()

    def describe(self) -> str:
        return f"win32:hwnd=0x{self.hwnd:x} ({self.title_substring})"
