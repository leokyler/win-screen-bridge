"""Single-target capture, click policy and emergency stop."""

from __future__ import annotations

import math
import random
import sys
import threading
import time
from concurrent.futures import Future
from functools import partial
from pathlib import Path
from queue import Empty, Full, Queue
from typing import NamedTuple, Protocol, Sequence

from PIL import Image

from .captures import CaptureStore, HotkeySpec, default_capture_dir, parse_hotkeys
from .display import DEFAULT_TTL, indicator_layer

if sys.platform == "win32":
    from . import _win32 as native

MOVE_JITTER = 0.12
DELAY_JITTER = 0.20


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
                 move_ms: int = 300, click_delay_ms: int = 55,
                 click_radius: int = 2,
                 capture_indicator: str = "on",
                 display_mode: str = "disabled",
                 preview_base: str | None = None,
                 region: tuple[int, int, int, int] | None = None,
                 hotkeys: Sequence[str] | None = None,
                 capture_dir: str | Path | None = None) -> None:
        if sys.platform != "win32":
            raise RuntimeError("Windows only; use --replay on other systems.")
        if capture_mode not in ("screen", "window", "region") or click_mode not in ("mouse", "message", "disabled"):
            raise ValueError("Unknown capture or click mode")
        if display_mode not in ("disabled", "overlay", "preview"):
            raise ValueError("Unknown display mode")
        if capture_indicator not in ("on", "off"):
            raise ValueError("--capture-indicator accepts only on or off")
        if preview_base is not None and (display_mode != "preview" or preview_base not in ("capture", "blank")):
            raise ValueError("--preview-base is only for preview mode and accepts capture or blank")
        if (capture_mode == "region") != (region is not None):
            raise ValueError("--capture-mode region requires --region X Y W H")
        if capture_dir is not None and not hotkeys:
            raise ValueError("--capture-dir requires at least one --hotkey")
        self.hotkeys: tuple[HotkeySpec, ...] = parse_hotkeys(hotkeys) if hotkeys else ()
        if not 1 <= click_hold_ms <= 1000:
            raise ValueError("click-hold-ms must be between 1 and 1000")
        if not 0 <= move_ms <= 1000 or not 0 <= click_delay_ms <= 1000:
            raise ValueError("move-ms and click-delay-ms must be between 0 and 1000")
        self.region = Area(*region) if region is not None else None
        if self.region and (self.region.width <= 0 or self.region.height <= 0):
            raise ValueError("Region width and height must be positive")
        self.title_substring = title_substring.strip()
        if not self.title_substring:
            raise ValueError("Window title must not be empty")
        self.capture_mode, self.click_mode = capture_mode, click_mode
        self.click_hold_ms = click_hold_ms
        self.move_ms, self.click_delay_ms = move_ms, click_delay_ms
        if type(click_radius) is not int or not 0 <= click_radius <= 32:
            raise ValueError("click-radius must be an integer between 0 and 32")
        self.click_radius = click_radius
        matches = [w for w in list_visible_windows() if self.title_substring in str(w["title"])]
        if len(matches) != 1:
            raise RuntimeError(f"Title {self.title_substring!r} matched {len(matches)} windows; "
                               "specify a unique target.")
        self.hwnd = int(matches[0]["hwnd"])
        self._owner = native.owner(self.hwnd)
        if not self._owner:
            raise TargetUnavailable("target_lost")
        if self.region:
            self._area()
        self._stop = threading.Event()
        self._closed = threading.Event()
        self._input_lock = threading.Lock()
        self.capture_indicator = capture_indicator
        self._active_until = 0.0
        self.display_mode = display_mode
        self.preview_base = (preview_base or "capture") if display_mode == "preview" else None
        self._display = None
        self._overlay = None
        self.capture_store: CaptureStore | None = None
        self._hotkey_listener = None
        self._hotkey_worker: threading.Thread | None = None
        self._hotkey_queue: Queue[HotkeySpec | None] | None = None
        self._last_hotkey_at: dict[str, float] = {}
        self.hotkey_debounce_s = 0.15
        if capture_indicator == "on" or display_mode == "overlay":
            self._overlay = _Overlay(self)
        if display_mode == "overlay":
            self._display = self._overlay
        elif display_mode == "preview":
            try:
                self._display = _Preview(self)
                self._display.start_capture()
            except Exception:
                self._closed.set()
                if self._overlay:
                    self._overlay.close()
                raise
        if self.hotkeys:
            try:
                target_dir = Path(capture_dir) if capture_dir is not None else default_capture_dir()
                self.capture_store = CaptureStore(target_dir)
                self._hotkey_queue = Queue(maxsize=32)
                self._hotkey_worker = threading.Thread(
                    target=self._run_hotkey_captures,
                    name="bridge-hotkey-capture",
                    daemon=True,
                )
                self._hotkey_worker.start()
                self._hotkey_listener = native.HotkeyListener(self.hotkeys, self._on_hotkey)
            except Exception:
                self._closed.set()
                self._stop_hotkey_worker()
                if self.capture_store is not None:
                    self.capture_store.close()
                if self._display:
                    self._display.close()
                if self._overlay and self._overlay is not self._display:
                    self._overlay.close()
                raise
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

    def _on_hotkey(self, spec: HotkeySpec) -> None:
        if self._closed.is_set() or self._hotkey_queue is None:
            return
        now = time.monotonic()
        if now - self._last_hotkey_at.get(spec.raw, -1e9) < self.hotkey_debounce_s:
            return
        self._last_hotkey_at[spec.raw] = now
        try:
            self._hotkey_queue.put_nowait(spec)
        except Full:
            self._hotkey_capture_failed(spec, "capture_queue_full")

    def _run_hotkey_captures(self) -> None:
        assert self._hotkey_queue is not None
        while not self._closed.is_set():
            spec = self._hotkey_queue.get()
            if spec is None or self._closed.is_set():
                return
            self._handle_hotkey_capture(spec)

    def _handle_hotkey_capture(self, spec: HotkeySpec) -> None:
        if self.capture_store is None:
            return
        try:
            image = self.capture_image()
        except TargetUnavailable as exc:
            self._hotkey_capture_failed(spec, str(exc))
            return
        except Exception:
            self._hotkey_capture_failed(spec, "capture_failed")
            return
        if image is None:
            self._hotkey_capture_failed(spec, "target_covered")
            return
        try:
            self.capture_store.save(
                image,
                hotkey=spec.raw,
                label=spec.label,
                target=self.describe(),
            )
        except Exception:
            self._hotkey_capture_failed(spec, "save_failed")

    def _hotkey_capture_failed(self, spec: HotkeySpec, reason: str) -> None:
        print(f"[hotkey {spec.raw}] capture failed: {reason}", file=sys.stderr)
        try:
            native.beep()
        except Exception:
            pass
        if self.capture_store is not None:
            self.capture_store.record_error(reason)

    def _stop_hotkey_worker(self) -> None:
        if self._hotkey_queue is not None:
            while True:
                try:
                    self._hotkey_queue.get_nowait()
                except Empty:
                    break
            try:
                self._hotkey_queue.put_nowait(None)
            except Full:
                pass
        if self._hotkey_worker is not None and self._hotkey_worker.is_alive():
            self._hotkey_worker.join(timeout=2)

    def close(self) -> None:
        self._stop.set()
        self._closed.set()
        if self._hotkey_listener is not None:
            self._hotkey_listener.close()
        self._stop_hotkey_worker()
        if self.capture_store is not None:
            self.capture_store.close()
        if self._display:
            self._display.close()
        if self._overlay and self._overlay is not self._display:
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

    def _covered(self, *, capture: bool = False) -> bool:
        # Both display windows are excluded from capture. Only the overlay passes clicks.
        overlay = self._overlay.hwnd if self._overlay else None
        if capture and self.display_mode == "preview" and self._display:
            return native.covered(self.hwnd, overlay, self._display.hwnd)
        return native.covered(self.hwnd, overlay)

    def _guard(self, area: Area, cursor: tuple[int, int] | None) -> str | None:
        if self.click_mode == "disabled":
            return "click_disabled"
        if self._covered():
            return "target_covered"
        if not cursor or not area.contains(*cursor):
            return "cursor_outside"
        if not native.hit(self.hwnd, *cursor):
            return "target_covered"
        return None

    def status(self) -> dict[str, object]:
        area = None
        try:
            area = self._area()
            reason = self._guard(area, native.cursor())
            available = True
        except TargetUnavailable as exc:
            reason, available = str(exc), False
        if self.is_emergency_stop_pressed():
            reason = "emergency_stopped"
        mouse_config = None
        if self.click_mode == "mouse":
            mouse_config = dict(trajectory="quadratic_bezier", easing="ease_in_out",
                                move_ms=self.move_ms, move_jitter=MOVE_JITTER,
                                click_radius=self.click_radius, click_delay_ms=self.click_delay_ms,
                                click_delay_jitter=DELAY_JITTER, click_hold_ms=self.click_hold_ms)
        return dict(target_available=available, area=area._asdict() if area else None,
                    mouse_config=mouse_config,
                    capture_mode=self.capture_mode,
                    capture_indicator=self.capture_indicator,
                    indicator_state=self._overlay.indicator_state if self._overlay else "off",
                    display_mode=self.display_mode,
                    display_visible=bool(self._display and self._display.visible.is_set()),
                    preview_base=self.preview_base,
                    hotkeys=[{"hotkey": h.raw, "label": h.label} for h in self.hotkeys],
                    capture_store=self.capture_store.status() if self.capture_store else None,
                    click_mode=self.click_mode, click_allowed=reason is None, reason=reason)

    def display_size(self) -> tuple[int, int]:
        if not self._display:
            raise TargetUnavailable("display_disabled")
        if self.is_emergency_stop_pressed():
            raise TargetUnavailable("emergency_stopped")
        return self._area()[2:]

    def display(self, layer: Image.Image | None, ttl_ms: int = DEFAULT_TTL) -> None:
        if not self._display:
            raise TargetUnavailable("display_disabled")
        self._display.update(layer, ttl_ms)

    def capture_image(self) -> Image.Image | None:
        image = self._capture_image()
        if image is not None:
            self._active_until = time.monotonic() + 2
        return image

    def _capture_image(self) -> Image.Image | None:
        area = self._area()
        window = self.capture_mode == "window"
        if not window and self._covered(capture=True):
            return None
        img = native.capture(self.hwnd, area, window)
        # Do not publish a desktop crop if the window moved or became obscured.
        if self._area() != area or (not window and self._covered(capture=True)):
            return None
        return img

    def _click_point(self, area: Area, x: int, y: int, child: int) -> tuple[int, int]:
        radius = self.click_radius
        if radius:
            # Bound hit tests even for a very narrow target.
            for _ in range(32):
                dx = random.randint(-radius, radius)
                dy = random.randint(-radius, radius)
                if not 1 <= dx * dx + dy * dy <= radius * radius:
                    continue
                point = x + dx, y + dy
                if area.contains(*point) and native.hit(self.hwnd, *point) == child:
                    return point
        return x, y

    def _move_cursor(self, area: Area, start: tuple[int, int], end: tuple[int, int]) -> str | None:
        # Use elapsed time so slow Win32 checks don't accumulate frame delays.
        distance = math.dist(start, end)
        travel = (85 + distance * 0.32) * random.uniform(1 - MOVE_JITTER, 1 + MOVE_JITTER)
        duration = min(self.move_ms, travel) / 1000
        # A quadratic Bezier stays inside the rectangle if its control point does.
        bend = random.uniform(-1, 1) * min(0.09, 48 / distance) if distance > 60 else 0
        dx, dy = end[0] - start[0], end[1] - start[1]
        cx = min(area.x + area.width - 1, max(area.x, start[0] + dx / 2 - dy * bend))
        cy = min(area.y + area.height - 1, max(area.y, start[1] + dy / 2 + dx * bend))
        began = time.monotonic()
        previous = start
        while previous != end:
            elapsed = time.monotonic() - began
            if elapsed < duration and self._stop.wait(min(1 / 120, duration - elapsed)):
                return "emergency_stopped"
            t = min(1.0, (time.monotonic() - began) / duration) if duration else 1.0
            # Peak speed at one third of the trip, then a longer approach.
            p = t * t * (6 - 8 * t + 3 * t * t)
            q = 1 - p
            x = round(q*q*start[0] + 2*q*p*cx + p*p*end[0])
            y = round(q*q*start[1] + 2*q*p*cy + p*p*end[1])
            if (x, y) == previous:
                continue
            if self._area() != area:
                return "target_changed"
            if self._covered() or not native.hit(self.hwnd, x, y):
                return "target_covered"
            if self.is_emergency_stop_pressed():
                return "emergency_stopped"
            if native.cursor() != previous:
                return "cursor_moved"
            if not native.move(x, y):
                return "move_failed"
            previous = (x, y)
        return None

    def click(self, x: int, y: int, label: str = "", button: str = "left") -> bool:
        return self.click_checked(x, y, label, button) is None

    def click_checked(self, x: int, y: int, label: str = "", button: str = "left") -> str | None:
        """Return a rejection reason or None if both input events were sent."""
        result = self.click_detailed(x, y, label, button)
        return result if isinstance(result, str) else None

    def click_detailed(self, x: int, y: int, label: str = "", button: str = "left") -> dict[str, object] | str:
        """Return per-request measurements on success, or a rejection reason."""
        if not self._input_lock.acquire(blocking=False):
            return "busy"
        try:
            began = time.monotonic()
            move = delay = 0.0
            if self.is_emergency_stop_pressed():
                return "emergency_stopped"
            if self.click_mode == "disabled":
                return "click_disabled"
            area = self._area()
            if (type(x) is not int or type(y) is not int or button not in ("left", "right")
                    or not (0 <= x < area.width and 0 <= y < area.height)):
                return "invalid_click"
            start = native.cursor()
            if reason := self._guard(area, start):
                return reason
            px, py = area.x + x, area.y + y
            child = native.hit(self.hwnd, px, py)
            if not child:
                return "target_covered"
            if self.is_emergency_stop_pressed():
                return "emergency_stopped"
            if self.click_mode == "mouse":
                if start is None:
                    return "cursor_outside"
                px, py = self._click_point(area, px, py, child)
                moving = time.monotonic()
                if reason := self._move_cursor(area, start, (px, py)):
                    return reason
                arrived = time.monotonic()
                move = arrived - moving
                pause = self.click_delay_ms * random.uniform(1 - DELAY_JITTER, 1 + DELAY_JITTER)
                if self._stop.wait(pause / 1000):
                    return "emergency_stopped"
                delay = time.monotonic() - arrived
                emit = partial(native.mouse, button)
            else:
                target = native.message_target(child, px, py, button)
                if not target:
                    return "invalid_click"
                emit = partial(native.post, target)

            if self._area() != area or native.hit(self.hwnd, px, py) != child:
                return "target_changed"
            original = area.x + x, area.y + y
            if (px, py) != original and native.hit(self.hwnd, *original) != child:
                return "target_changed"
            if reason := self._guard(area, native.cursor()):
                return reason
            if self.click_mode == "mouse" and native.cursor() != (px, py):
                return "cursor_moved"
            if self.is_emergency_stop_pressed():
                return "emergency_stopped"
            if not emit(True):
                return "input_failed"
            try:
                pressed = time.monotonic()
                self._stop.wait(self.click_hold_ms / 1000)
                hold = time.monotonic() - pressed
            finally:
                released = emit(False)
            if not released:
                self._stop.set()
                return "release_failed"
            timings = dict(move=move, delay=delay, hold=hold, total=time.monotonic() - began)
            return {
                "requested": {"x": x, "y": y},
                "actual": {"x": px - area.x, "y": py - area.y},
                "timing_ms": {k: round(v * 1000, 3) for k, v in timings.items()},
            }
        finally:
            self._input_lock.release()

    def describe(self) -> str:
        return f"win32:hwnd=0x{self.hwnd:x} ({self.title_substring})"


class _Display:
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
            data = layer.size, layer.convert("RGBA")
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

    def _target(self, size) -> Area:
        if self.backend.is_emergency_stop_pressed():
            raise TargetUnavailable("emergency_stopped")
        area = self.backend._area()
        if area[2:] != size:
            raise TargetUnavailable("target_changed")
        needs_screen = self.backend.preview_base == "capture" and self.backend.capture_mode != "window"
        if (self.backend.display_mode == "overlay" or needs_screen) and self.backend._covered(capture=True):
            raise TargetUnavailable("target_covered")
        return area

    def _run(self) -> None:
        try:
            self.hwnd = self._create()
        except Exception as exc:
            self._ready.set_exception(exc)
            return
        self._ready.set_result(None)
        try:
            while not self.backend._closed.is_set():
                native.pump_messages()
                self._tick(timeout=0.03)
        finally:
            self.visible.clear()
            native.destroy_window(self.hwnd)
            self.hwnd = None

    def _tick(self, timeout=0):
        try:
            data, ttl, result = self._commands.get(timeout=timeout)
        except Empty:
            self._refresh()
            return
        if not result.set_running_or_notify_cancel():
            return
        try:
            if data is None:
                self._clear()
            else:
                area = self._target(data[0])
                self._show(area, data[1])
                self._area = area
                self._deadline = time.monotonic() + ttl / 1000
        except Exception as exc:
            self._clear()
            result.set_exception(exc)
        else:
            result.set_result(None)


class _Overlay(_Display):
    """One click-through surface for the service border and the optional caller layer."""

    def _create(self):
        self._layer = None
        self._painted = None
        self._stop_until = None
        self.indicator_state = "hidden" if self.backend.capture_indicator == "on" else "off"
        try:
            return native.create_overlay()
        except (RuntimeError, OSError) as exc:
            if self.backend.display_mode == "disabled":
                raise RuntimeError(f"Cannot initialize the capture indicator; "
                                   f"use --capture-indicator off to disable it: {exc}") from exc
            raise

    def _show(self, area, layer):
        self._layer = layer
        self._paint(area, self._state(time.monotonic()), changed=True)
        self.visible.set()

    def _state(self, now):
        if self.backend.capture_indicator == "off":
            return "off"
        if self.backend._stop.is_set():
            if self._stop_until is None:
                self._stop_until = now + 0.8
            return "stopped" if now < self._stop_until else "hidden"
        return "active" if now < self.backend._active_until else "idle"

    def _paint(self, area, state, *, changed):
        # A move only changes the destination. Rebuild pixels on size, layer or color changes.
        size = area[2:]
        if changed or not self._painted or self._painted[2:] != size or self.indicator_state != state:
            image = self._layer
            if state != "off":
                border = indicator_layer(size, state)
                image = Image.alpha_composite(border, image) if image else border
            pixels = image.convert("RGBa").tobytes("raw", "BGRa")
            # Large PNGs can take long enough to composite for the target to change.
            if self.backend._area() != area or self.backend._covered():
                raise TargetUnavailable("target_changed")
            if self._layer and self.backend.is_emergency_stop_pressed():
                raise TargetUnavailable("emergency_stopped")
            native.paint_overlay(self.hwnd, area.x, area.y, size, pixels)
        elif self._painted != area:
            native.move_overlay(self.hwnd, area.x, area.y)
        self._painted = area
        self.indicator_state = state

    def _drop_layer(self):
        self._area = None
        self._layer = None

    def _clear(self) -> None:
        self._refresh(clear=True)

    def _hide(self):
        self._drop_layer()
        if self._painted:
            native.hide_overlay(self.hwnd)
            self._painted = None
        self.visible.clear()
        if self.indicator_state != "off":
            self.indicator_state = "hidden"

    def _refresh(self, clear=False) -> None:
        if self.backend._closed.is_set():
            return
        now = time.monotonic()
        state = self._state(now)
        if state == "hidden" or (state == "off" and not self._layer):
            self._hide()
            return
        try:
            area = self.backend._area()
            if area.width * area.height > 36_000_000 or self.backend._covered():
                self._hide()
                return
            changed = self._layer is not None and (
                clear or self.backend._stop.is_set() or now >= self._deadline or self._layer.size != area[2:])
            if changed:
                self._drop_layer()
            if state == "off" and self._layer is None:
                self._hide()
                return
            self._paint(area, state, changed=changed)
            # Publish expiry only after the caller's pixels have been replaced.
            if changed:
                self.visible.clear()
        except (TargetUnavailable, OSError):
            self._hide()


class _Preview(_Display):
    """Keep one latest frame. A blocked PrintWindow must not freeze the UI or TTL."""

    def _create(self):
        self._layer = None
        self._latest = None
        self._painted = None
        self._stopped = False
        self._window = native.PreviewWindow(self.backend.hwnd, self._tick)
        self._render(None)
        return self._window.hwnd

    def start_capture(self):
        if self.backend.preview_base == "capture":
            threading.Thread(target=self._capture, name="bridge-preview", daemon=True).start()

    def _run(self):
        try:
            super()._run()
        finally:
            self._window = self._latest = self._painted = self._layer = None

    def _capture(self):
        while self.hwnd and not self.backend._stop.is_set():
            started = time.monotonic()
            image = None
            if native.visible(self.hwnd):
                try:
                    # Local preview refresh is independent of caller activity.
                    image = self.backend._capture_image()
                except (TargetUnavailable, OSError, ValueError):
                    pass
            if self.backend._stop.is_set():
                return
            self._latest = (started, image)
            self.backend._stop.wait(0.125)

    def _frame(self):
        latest = self._latest
        if latest is not None and time.monotonic() - latest[0] < 1:
            return latest[1]
        return None

    def _render(self, frame):
        self._painted = frame
        if self.backend._stop.is_set():
            self._window.paint(None, "Stopped")
            self.visible.clear()
            return
        if self.backend.preview_base == "capture" and (
                frame is None or (self._layer and frame.size != self._layer.size)):
            self._window.paint(None, "Waiting for capture")
            self.visible.clear()
            return
        if self._layer:
            canvas = frame.copy() if frame else Image.new("RGB", self._layer.size)
            canvas.paste(self._layer, mask=self._layer)
        else:
            canvas = frame
        self._window.paint(canvas, "Waiting for /display" if canvas is None else "")
        if self._layer:
            self.visible.set()
        else:
            self.visible.clear()

    def _show(self, area, layer):
        self._layer = layer
        self._render(self._frame())
        if not native.visible(self.hwnd):
            self._window.show()

    def _clear(self):
        self._area = None
        self._layer = None
        self._render(self._frame())

    def _refresh(self):
        if self._stopped:
            return
        if self.backend._stop.is_set():
            self._stopped = True
            self._latest = None
            self._clear()
            return
        if not native.visible(self.hwnd):
            self._latest = None
            if self._layer or self._painted:
                self._clear()
            return
        if self._area:
            try:
                self._target(self._area[2:])
            except (TargetUnavailable, OSError):
                self._latest = None
                self._clear()
                return
            if time.monotonic() >= self._deadline:
                self._clear()
                return
        frame = self._frame()
        if frame is not self._painted:
            if frame is None and self.visible.is_set():
                self._clear()
            else:
                self._render(frame)
