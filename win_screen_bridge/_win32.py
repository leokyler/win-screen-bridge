"""Typed native calls. Imported only on Windows. All positions are physical pixels."""

from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w
from concurrent.futures import Future
from contextlib import contextmanager
import sys
import threading
from typing import NamedTuple

from PIL import Image

user = c.WinDLL("user32", use_last_error=True)
gdi = c.WinDLL("gdi32", use_last_error=True)
dwm = c.WinDLL("dwmapi", use_last_error=True)
kernel = c.WinDLL("kernel32", use_last_error=True)


def _bind(lib, name, result, *params):
    fn = getattr(lib, name)
    fn.restype, fn.argtypes = result, params
    return fn


H, B, I, D, U = w.HWND, w.BOOL, c.c_int, w.DWORD, w.UINT
DC, OBJ, PTR = w.HDC, w.HGDIOBJ, c.c_void_p
RECTP, POINTP = c.POINTER(w.RECT), c.POINTER(w.POINT)
ENUM = c.WINFUNCTYPE(B, H, w.LPARAM)
_enum = _bind(user, "EnumWindows", B, ENUM, w.LPARAM)
_visible = _bind(user, "IsWindowVisible", B, H)
_iconic = _bind(user, "IsIconic", B, H)
_owner = _bind(user, "GetWindowThreadProcessId", D, H, c.POINTER(D))
_title = _bind(user, "GetWindowTextW", I, H, w.LPWSTR, I)
_client = _bind(user, "GetClientRect", B, H, RECTP)
_to_screen = _bind(user, "ClientToScreen", B, H, POINTP)
_to_client = _bind(user, "ScreenToClient", B, H, POINTP)
_bounds = _bind(user, "GetWindowRect", B, H, RECTP)
_above = _bind(user, "GetWindow", H, H, U)
_attr = _bind(dwm, "DwmGetWindowAttribute", c.c_long, H, D, PTR, D)
_hit = _bind(user, "WindowFromPoint", H, w.POINT)
_root = _bind(user, "GetAncestor", H, H, U)
_cursor = _bind(user, "GetCursorPos", B, POINTP)
move = _bind(user, "SetCursorPos", B, I, I)
_key = _bind(user, "GetAsyncKeyState", c.c_short, I)
_post = _bind(user, "PostMessageW", B, H, U, w.WPARAM, w.LPARAM)
_get_dc = _bind(user, "GetDC", DC, H)
_release = _bind(user, "ReleaseDC", I, H, DC)
_print = _bind(user, "PrintWindow", B, H, DC, U)
_mem_dc = _bind(gdi, "CreateCompatibleDC", DC, DC)
_delete_dc = _bind(gdi, "DeleteDC", B, DC)
_dib = _bind(gdi, "CreateDIBSection", w.HBITMAP, DC, PTR, U, c.POINTER(PTR), w.HANDLE, D)
_select = _bind(gdi, "SelectObject", OBJ, DC, OBJ)
_delete = _bind(gdi, "DeleteObject", B, OBJ)
_blit = _bind(gdi, "BitBlt", B, DC, I, I, I, I, DC, I, I, D)
_flush = _bind(gdi, "GdiFlush", B)


class _MouseInput(c.Structure):
    _fields_ = [("x", w.LONG), ("y", w.LONG), ("data", D), ("flags", D),
                ("time", D), ("extra", c.c_size_t)]


class _Input(c.Structure):
    # MOUSEINPUT is the largest member of the INPUT union.
    _fields_ = [("type", D), ("mouse", _MouseInput)]


_send = _bind(user, "SendInput", U, U, c.POINTER(_Input), I)


def enable_dpi() -> None:
    try:
        _bind(user, "SetProcessDpiAwarenessContext", B, PTR)(-4)
    except AttributeError:
        user.SetProcessDPIAware()


def owner(hwnd: int) -> tuple[int, int] | None:
    pid = D()
    tid = _owner(hwnd, c.byref(pid))
    return (pid.value, tid) if tid else None


def title(hwnd: int) -> str:
    buf = c.create_unicode_buffer(32768)
    _title(hwnd, buf, len(buf))
    return buf.value.strip()


def windows() -> list[dict[str, object]]:
    handles = []
    _enum(ENUM(lambda h, _: handles.append(h) is None), 0)
    result = []
    for hwnd in handles:
        if _visible(hwnd) and (name := title(hwnd)):
            x, y, width, height = client_rect(hwnd) or (0, 0, 0, 0)
            result.append(dict(hwnd=hwnd, title=name, x=x, y=y, width=width, height=height))
    return result


def visible(hwnd: int) -> bool:
    cloaked = D()
    return bool(_visible(hwnd) and not _iconic(hwnd)
                and (_attr(hwnd, 14, c.byref(cloaked), c.sizeof(cloaked)) != 0
                     or not cloaked.value))


def client_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    origin, r = w.POINT(), w.RECT()
    if not _client(hwnd, c.byref(r)) or not _to_screen(hwnd, c.byref(origin)):
        return None
    if r.right <= 0 or r.bottom <= 0:
        return None
    return origin.x, origin.y, r.right, r.bottom


def _frame(hwnd: int) -> w.RECT | None:
    r = w.RECT()
    # DWMWA_EXTENDED_FRAME_BOUNDS excludes invisible resize margins.
    if _attr(hwnd, 9, c.byref(r), c.sizeof(r)) == 0 or _bounds(hwnd, c.byref(r)):
        return r
    return None


def covered(hwnd: int, ignore: int | None = None, preview: int | None = None) -> bool:
    """Conservative rectangle intersection across windows higher in Z order."""
    target = _frame(hwnd)
    if target is None:
        return True
    seen = {hwnd}
    while other := _above(hwnd, 3):  # GW_HWNDPREV
        if other in seen or len(seen) > 4096:
            return True
        seen.add(other)
        hwnd = other
        if other == ignore or other == preview or not visible(other):
            continue
        r = _frame(other)
        if r is None:
            return True
        if (max(target.left, r.left) < min(target.right, r.right)
                and max(target.top, r.top) < min(target.bottom, r.bottom)):
            return True
    return False


def cursor() -> tuple[int, int] | None:
    pt = w.POINT()
    return (pt.x, pt.y) if _cursor(c.byref(pt)) else None


def hit(hwnd: int, x: int, y: int) -> int | None:
    child = _hit(w.POINT(x, y))
    return child if child and _root(child, 2) == hwnd else None  # GA_ROOT


def stop_pressed() -> bool:
    return any(_key(key) & 0x8000 for key in (0x1B, 0x7B))


def mouse(button: str, down: bool) -> bool:
    flags = (2, 4) if button == "left" else (8, 16)
    event = _Input(mouse=_MouseInput(flags=flags[0 if down else 1]))
    return _send(1, c.byref(event), c.sizeof(event)) == 1


class Message(NamedTuple):
    hwnd: int
    coords: int
    right: bool


def message_target(child: int, x: int, y: int, button: str) -> Message | None:
    pt = w.POINT(x, y)
    if not _to_client(child, c.byref(pt)) or not (0 <= pt.x < 32768 and 0 <= pt.y < 32768):
        return None
    return Message(child, (pt.y << 16) | pt.x, button == "right")


def post(msg: Message, down: bool) -> bool:
    event, mask = (0x204, 2) if msg.right else (0x201, 1)
    return bool(_post(msg.hwnd, event if down else event + 1, mask if down else 0, msg.coords))


class _Header(c.Structure):
    _fields_ = [("size", D), ("width", w.LONG), ("height", w.LONG),
                ("planes", w.WORD), ("bits", w.WORD), ("compression", D),
                ("image_size", D), ("xppm", w.LONG), ("yppm", w.LONG),
                ("used", D), ("important", D)]


@contextmanager
def _bitmap(source, width, height):
    dc = _get_dc(source)
    if not dc:
        raise c.WinError(c.get_last_error())
    mem = bmp = old = None
    try:
        mem = _mem_dc(dc)
        if not mem:
            raise c.WinError(c.get_last_error())
        info = _Header(c.sizeof(_Header), width, -height, 1, 32)
        bits = PTR()
        bmp = _dib(dc, c.byref(info), 0, c.byref(bits), None, 0)
        if not bmp or not bits:
            raise c.WinError(c.get_last_error())
        old = _select(mem, bmp)
        if not old:
            raise c.WinError(c.get_last_error())
        yield dc, mem, bits
    finally:
        if old:
            _select(mem, old)
        if bmp:
            _delete(bmp)
        if mem:
            _delete_dc(mem)
        _release(source, dc)


def capture(hwnd: int, area: tuple[int, int, int, int], window: bool) -> Image.Image | None:
    x, y, width, height = area
    if width * height > 36_000_000:
        raise ValueError("capture too large")
    try:
        with _bitmap(hwnd if window else None, width, height) as (dc, mem, bits):
            if window:
                # PW_CLIENTONLY | PW_RENDERFULLCONTENT. Never mix in the title bar.
                ok = _print(hwnd, mem, 3) or _print(hwnd, mem, 1)
            else:
                ok = _blit(mem, 0, 0, width, height, dc, x, y, 0x00CC0020)
            if not ok or not _flush():
                return None
            raw = c.string_at(bits, width * height * 4)
            return Image.frombytes("RGB", (width, height), raw, "raw", "BGRX")
    except OSError:
        return None


_create = _bind(user, "CreateWindowExW", H, D, w.LPCWSTR, w.LPCWSTR, D, I, I, I, I,
                H, w.HMENU, w.HINSTANCE, PTR)
_affinity = _bind(user, "SetWindowDisplayAffinity", B, H, D)
_layer = _bind(user, "UpdateLayeredWindow", B, H, DC, POINTP, c.POINTER(w.SIZE),
               DC, POINTP, D, PTR, D)
_position = _bind(user, "SetWindowPos", B, H, H, I, I, I, I, U)
_show = _bind(user, "ShowWindow", B, H, I)
_peek = _bind(user, "PeekMessageW", B, PTR, H, U, U, U)
_dispatch = _bind(user, "DispatchMessageW", c.c_ssize_t, PTR)
destroy_window = _bind(user, "DestroyWindow", B, H)


def _display_window(ex_style, style, name, bounds) -> int:
    if sys.getwindowsversion().build < 19041:
        raise RuntimeError("Display requires Windows 10 version 2004 or later")
    hwnd = _create(ex_style, "STATIC", name, style, *bounds, None, None, None, None)
    if not hwnd:
        raise c.WinError(c.get_last_error())
    if not _affinity(hwnd, 0x11):  # WDA_EXCLUDEFROMCAPTURE, before first show
        error = c.WinError(c.get_last_error())
        destroy_window(hwnd)
        raise error
    return hwnd


def create_overlay() -> int:
    # WS_EX_LAYERED | TRANSPARENT | NOACTIVATE | TOOLWINDOW | TOPMOST, WS_POPUP
    return _display_window(0x080800A8, 0x80000000, "", (0, 0, 1, 1))


def pump_messages() -> None:
    msg = w.MSG()
    while _peek(c.byref(msg), None, 0, 0, 1):  # PM_REMOVE
        _dispatch(c.byref(msg))


def paint_overlay(hwnd: int, x: int, y: int, size: tuple[int, int], pixels: bytes) -> None:
    # AC_SRC_OVER, constant alpha 255, AC_SRC_ALPHA. Pixels are premultiplied BGRA.
    if len(pixels) != size[0] * size[1] * 4:
        raise ValueError("invalid_display")
    blend = (c.c_ubyte * 4)(0, 0, 255, 1)
    with _bitmap(None, *size) as (dc, mem, bits):
        c.memmove(bits, pixels, len(pixels))
        if not _layer(hwnd, dc, w.POINT(x, y), w.SIZE(*size), mem, w.POINT(), 0,
                      c.byref(blend), 2):  # ULW_ALPHA
            raise c.WinError(c.get_last_error())
    _show(hwnd, 4)  # SW_SHOWNOACTIVATE


def move_overlay(hwnd: int, x: int, y: int) -> None:
    if not _position(hwnd, None, x, y, 0, 0, 0x15):  # NOSIZE | NOZORDER | NOACTIVATE
        raise c.WinError(c.get_last_error())


def hide_overlay(hwnd: int) -> None:
    _show(hwnd, 0)


class _Paint(c.Structure):
    _fields_ = [("dc", DC), ("erase", B), ("rect", w.RECT), ("restore", B),
                ("update", B), ("reserved", c.c_byte * 32)]


class _Monitor(c.Structure):
    _fields_ = [("size", D), ("bounds", w.RECT), ("work", w.RECT), ("flags", D)]


_monitor = _bind(user, "MonitorFromWindow", H, H, D)
_info = _bind(user, "GetMonitorInfoW", B, H, c.POINTER(_Monitor))
_begin = _bind(user, "BeginPaint", DC, H, c.POINTER(_Paint))
_end = _bind(user, "EndPaint", B, H, c.POINTER(_Paint))
_invalidate = _bind(user, "InvalidateRect", B, H, RECTP, B)
_update_window = _bind(user, "UpdateWindow", B, H)
_set_title = _bind(user, "SetWindowTextW", B, H, w.LPCWSTR)
_fill = _bind(user, "FillRect", I, DC, RECTP, w.HBRUSH)
_brush = _bind(gdi, "GetStockObject", OBJ, I)
_stretch_mode = _bind(gdi, "SetStretchBltMode", I, DC, I)
_stretch = _bind(gdi, "StretchDIBits", I, DC, I, I, I, I, I, I, I, I, PTR, PTR, U, D)
_comctl = c.WinDLL("comctl32", use_last_error=True)
_proc = c.WINFUNCTYPE(c.c_ssize_t, H, U, w.WPARAM, w.LPARAM, c.c_size_t, c.c_size_t)
_subclass = _bind(_comctl, "SetWindowSubclass", B, H, _proc, c.c_size_t, c.c_size_t)
_default = _bind(_comctl, "DefSubclassProc", c.c_ssize_t, H, U, w.WPARAM, w.LPARAM)
_window_proc = _bind(user, "DefWindowProcW", c.c_ssize_t, H, U, w.WPARAM, w.LPARAM)
_timer = _bind(user, "SetTimer", c.c_size_t, H, c.c_size_t, U, PTR)
_kill_timer = _bind(user, "KillTimer", B, H, c.c_size_t)


def _preview_bounds(target):
    info = _Monitor(c.sizeof(_Monitor))
    frame = _frame(target)
    if not frame or not _info(_monitor(target, 2), c.byref(info)):
        raise OSError("Cannot locate preview monitor")
    work = info.work
    width = min(800, (work.right - work.left) // 2)
    height = min(600, (work.bottom - work.top) * 2 // 3)
    # Prefer the side with more space. Never move the target.
    right, left = work.right - frame.right, frame.left - work.left
    width = min(width, max(320, max(right, left) - 16))
    x = work.right - width if right >= left else work.left
    y = max(work.top, min(frame.top, work.bottom - height))
    return x, y, width, height


class PreviewWindow:
    """Resizable read-only window. Retain the last DIB for repaint and resizing."""

    _title = "Screen Bridge  ·  Preview"

    def __init__(self, target, tick):
        self._pixels = None
        self._tick = tick
        self._callback = _proc(self._message)
        # WS_OVERLAPPEDWINDOW | SS_NOTIFY. No owner or topmost style.
        self._caption = self._title + "  ·  Waiting"
        self.hwnd = _display_window(0, 0x00CF0100, self._caption, _preview_bounds(target))
        if not _subclass(self.hwnd, self._callback, 1, 0):
            destroy_window(self.hwnd)
            raise OSError("Cannot initialize preview window")
        self.show()

    def show(self):
        _show(self.hwnd, 4)  # SW_SHOWNOACTIVATE

    def paint(self, image: Image.Image | None, status: str = ""):
        self._pixels = None if image is None else image.tobytes("raw", "BGRX")
        if image is not None:
            self._size = image.size
        caption = self._title + ("  ·  " + status if status else "")
        if caption != self._caption:
            _set_title(self.hwnd, caption)
            self._caption = caption
        _invalidate(self.hwnd, None, False)
        _update_window(self.hwnd)  # Dispatch WM_PAINT before publishing visibility.

    def _draw(self, dc):
        r = w.RECT()
        if not _client(self.hwnd, c.byref(r)) or not r.right or not r.bottom:
            return
        if self._pixels is None:
            _fill(dc, c.byref(r), _brush(4))  # BLACK_BRUSH
            return
        w0, h0 = self._size
        scale = min(r.right / w0, r.bottom / h0)
        width, height = max(1, round(w0 * scale)), max(1, round(h0 * scale))
        x, y = (r.right - width) // 2, (r.bottom - height) // 2
        for bar in (w.RECT(0, 0, r.right, y), w.RECT(0, y + height, r.right, r.bottom),
                    w.RECT(0, y, x, y + height), w.RECT(x + width, y, r.right, y + height)):
            _fill(dc, c.byref(bar), _brush(4))
        header = _Header(c.sizeof(_Header), w0, -h0, 1, 32)
        _stretch_mode(dc, 4)  # HALFTONE
        _stretch(dc, x, y, width, height, 0, 0, w0, h0, self._pixels,
                 c.byref(header), 0, 0x00CC0020)

    def _message(self, hwnd, msg, wp, lp, _id, _data):
        if msg == 0x84:  # WM_NCHITTEST: STATIC treats even the caption as client area.
            return _window_proc(hwnd, msg, wp, lp)
        if msg == 0x10:  # WM_CLOSE: dismiss until a new POST
            _show(hwnd, 0)
            return 0
        if msg == 0x14:  # WM_ERASEBKGND
            return 1
        if msg == 0x0F:  # WM_PAINT
            ps = _Paint()
            dc = _begin(hwnd, c.byref(ps))
            try:
                self._draw(dc)
            finally:
                _end(hwnd, c.byref(ps))
            return 0
        if msg == 5:  # WM_SIZE
            _invalidate(hwnd, None, False)
        # Windows runs a nested message loop while the user drags the frame.
        if msg == 0x231:  # WM_ENTERSIZEMOVE
            _timer(hwnd, 1, 40, None)
        if msg == 0x232:
            _kill_timer(hwnd, 1)
        if msg == 0x113 and wp == 1:
            self._tick()
            return 0
        return _default(hwnd, msg, wp, lp)


_register_hotkey = _bind(user, "RegisterHotKey", B, H, I, U, U)
_unregister_hotkey = _bind(user, "UnregisterHotKey", B, H, I)
_get_message = _bind(user, "GetMessageW", I, PTR, H, U, U)
_post_thread = _bind(user, "PostThreadMessageW", B, D, U, w.WPARAM, w.LPARAM)
_current_tid = _bind(kernel, "GetCurrentThreadId", D)
_beep = _bind(user, "MessageBeep", B, U)


def beep() -> None:
    _beep(0x00000030)  # MB_ICONEXCLAMATION


class HotkeyListener:
    """Own global RegisterHotKey bindings on a dedicated Win32 message thread."""

    def __init__(self, hotkeys, on_trigger) -> None:
        self._hotkeys = tuple(hotkeys)
        self._on_trigger = on_trigger
        self._ready: Future[int] = Future()
        self._closed = threading.Event()
        self._tid: int | None = None
        self._thread = threading.Thread(target=self._run, daemon=True, name="bridge-hotkey")
        self._thread.start()
        try:
            self._tid = self._ready.result(timeout=3)
        except Exception:
            self._closed.set()
            raise

    def _run(self) -> None:
        msg = w.MSG()
        # Ensure this thread has a message queue before exposing its thread ID.
        _peek(c.byref(msg), None, 0, 0, 0)
        tid = int(_current_tid())
        registered: dict[int, object] = {}
        try:
            for idx, spec in enumerate(self._hotkeys, start=1):
                if not _register_hotkey(None, idx, spec.modifiers | 0x4000, spec.vk):  # MOD_NOREPEAT
                    err = c.get_last_error()
                    if err == 1409:  # ERROR_HOTKEY_ALREADY_REGISTERED
                        raise RuntimeError(
                            f"Hotkey {spec.combo!r} is already registered by another application; "
                            f"choose a different --hotkey"
                        )
                    raise RuntimeError(
                        f"Cannot register hotkey {spec.combo!r}: Win32 error {err}"
                    )
                registered[idx] = spec
        except Exception as exc:
            for idx in registered:
                _unregister_hotkey(None, idx)
            self._ready.set_exception(exc)
            return

        self._ready.set_result(tid)
        try:
            while not self._closed.is_set():
                res = _get_message(c.byref(msg), None, 0, 0)
                if res <= 0:
                    break
                if msg.message == 0x0312:  # WM_HOTKEY
                    spec = registered.get(int(msg.wParam))
                    if spec is not None:
                        self._on_trigger(spec)
        finally:
            for idx in registered:
                _unregister_hotkey(None, idx)

    def close(self) -> None:
        self._closed.set()
        if self._tid is not None:
            _post_thread(self._tid, 0x0012, 0, 0)  # WM_QUIT
        self._thread.join(timeout=2)
