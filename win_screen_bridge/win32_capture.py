"""Single-target capture, click policy and emergency stop."""

from __future__ import annotations

import sys
import threading
import time
from concurrent.futures import Future
from functools import partial
from queue import Empty, Full, Queue
from typing import NamedTuple, Protocol

from PIL import Image

from .display import DEFAULT_TTL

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
                 display_mode: str = "disabled",
                 region: tuple[int, int, int, int] | None = None) -> None:
        if sys.platform != "win32":
            raise RuntimeError("仅支持 Windows，其他系统可用 --replay。")
        if capture_mode not in ("screen", "window", "region") or click_mode not in ("mouse", "message", "disabled"):
            raise ValueError("未知截图或点击模式")
        if display_mode not in ("disabled", "overlay"):
            raise ValueError("未知显示模式")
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
        self.display_mode = display_mode
        self._overlay = _Overlay(self) if display_mode == "overlay" else None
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
        if self._overlay:
            self._overlay.close()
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

    def _covered(self) -> bool:
        return native.covered(self.hwnd, self._overlay.hwnd if self._overlay else None)

    def _guard(self, area: Area) -> str | None:
        if self.click_mode == "disabled":
            return "click_disabled"
        if self._covered():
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
                    display_mode=self.display_mode,
                    display_visible=bool(self._overlay and self._overlay.visible.is_set()),
                    click_mode=self.click_mode, click_allowed=reason is None, reason=reason)

    def display_size(self) -> tuple[int, int]:
        if not self._overlay:
            raise TargetUnavailable("display_disabled")
        if self.is_emergency_stop_pressed():
            raise TargetUnavailable("emergency_stopped")
        return self._area()[2:]

    def display(self, layer: Image.Image | None, ttl_ms: int = DEFAULT_TTL) -> None:
        if not self._overlay:
            raise TargetUnavailable("display_disabled")
        self._overlay.update(layer, ttl_ms)

    def capture_image(self) -> Image.Image | None:
        area = self._area()
        window = self.capture_mode == "window"
        if not window and self._covered():
            return None
        img = native.capture(self.hwnd, area, window)
        # Do not publish a desktop crop if the window moved or became obscured.
        if self._area() != area or (not window and self._covered()):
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


class _Overlay:
    """Own the HWND on one thread. Poll geometry and expiration even without requests."""

    def __init__(self, backend: Win32WindowBackend) -> None:
        self.backend = backend
        self.hwnd = None
        self.visible = threading.Event()
        self._ready = Future()
        self._commands = Queue(maxsize=1)
        self._area: Area | None = None
        self._deadline = 0.0
        self._thread = threading.Thread(target=self._run, daemon=True, name="bridge-display")
        self._thread.start()
        try:
            self._ready.result(timeout=3)
        except Exception:
            backend._closed.set()
            raise

    def close(self) -> None:
        self._thread.join(timeout=2)

    def update(self, layer: Image.Image | None, ttl_ms: int) -> None:
        if not self._thread.is_alive() or self.backend._closed.is_set():
            raise TargetUnavailable("display_unavailable")
        data = None
        if layer is not None:
            if layer.size != self.backend.display_size() or not 1 <= ttl_ms <= 60000:
                raise TargetUnavailable("target_changed")
            data = layer.size, layer.convert("RGBa").tobytes("raw", "BGRa")
        result = Future()
        try:
            self._commands.put_nowait((data, ttl_ms, result))
        except Full:
            raise TargetUnavailable("display_busy") from None
        try:
            result.result(timeout=3)
        except TimeoutError:
            result.cancel()
            raise TargetUnavailable("display_timeout") from None

    def _clear(self) -> None:
        native.hide_overlay(self.hwnd)
        self.visible.clear()
        self._area = None

    def _target(self, size) -> Area:
        if self.backend.is_emergency_stop_pressed():
            raise TargetUnavailable("emergency_stopped")
        area = self.backend._area()
        if area[2:] != size:
            raise TargetUnavailable("target_changed")
        if self.backend._covered():
            raise TargetUnavailable("target_covered")
        return area

    def _run(self) -> None:
        try:
            self.hwnd = native.create_overlay()
        except Exception as exc:
            self._ready.set_exception(exc)
            return
        self._ready.set_result(None)
        try:
            self._loop()
        finally:
            self.visible.clear()
            native.destroy_overlay(self.hwnd)
            self.hwnd = None

    def _refresh(self) -> None:
        if self._area is None:
            return
        try:
            if time.monotonic() >= self._deadline:
                self._clear()
                return
            current = self._target(self._area[2:])
            if current != self._area:
                native.move_overlay(self.hwnd, current.x, current.y)
                self._area = current
        except (TargetUnavailable, OSError):
            self._clear()

    def _loop(self) -> None:
        while not self.backend._closed.is_set():
            native.pump_overlay()
            try:
                data, ttl, result = self._commands.get(timeout=0.03)
            except Empty:
                self._refresh()
                continue
            if not result.set_running_or_notify_cancel():
                continue
            try:
                if data is None:
                    self._clear()
                else:
                    area = self._target(data[0])
                    native.paint_overlay(self.hwnd, area.x, area.y, *data)
                    self._area = area
                    self._deadline = time.monotonic() + ttl / 1000
                    self.visible.set()
            except Exception as exc:
                self._clear()
                result.set_exception(exc)
            else:
                result.set_result(None)
            finally:
                # Do not keep the previous full-size bitmap between requests.
                data = None
