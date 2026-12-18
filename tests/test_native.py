"""Opt-in Windows integration check. Shows two tiny non-activating test windows."""
import ctypes as c
from ctypes import wintypes as w
import os
import sys
import time

import pytest

from win_screen_bridge import Win32WindowBackend


@pytest.mark.skipif(sys.platform != "win32" or os.getenv("BRIDGE_TEST_WINDOWS") != "1",
                    reason="requires opt-in interactive Windows desktop")
def test_native_capture_and_partial_cover():
    from win_screen_bridge import _win32 as n

    n.enable_dpi()
    create = n._bind(n.user, "CreateWindowExW", w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR,
                     w.DWORD, c.c_int, c.c_int, c.c_int, c.c_int, w.HWND, w.HMENU,
                     w.HINSTANCE, c.c_void_p)
    destroy = n._bind(n.user, "DestroyWindow", w.BOOL, w.HWND)
    show = n._bind(n.user, "ShowWindow", w.BOOL, w.HWND, c.c_int)
    update = n._bind(n.user, "UpdateWindow", w.BOOL, w.HWND)
    title = f"BridgeFixture-{os.getpid()}"
    handles, backends = [], []

    def popup(name, style, x, y):
        # WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST
        hwnd = create(0x08000088, "STATIC", name, 0x80000000 | style,
                      x, y, 100, 64, None, None, None, None)
        assert hwnd
        handles.append(hwnd)
        show(hwnd, 4)  # SW_SHOWNOACTIVATE
        update(hwnd)
        time.sleep(0.15)
        return hwnd

    try:
        hwnd = popup(title, 6, 80, 80)  # SS_WHITERECT
        assert not n.covered(hwnd)
        for mode in ("window", "screen", "region"):
            region = (90, 90, 40, 20) if mode == "region" else None
            backend = Win32WindowBackend(title, capture_mode=mode, region=region,
                                         click_mode="disabled")
            backends.append(backend)
            frame = backend.capture_image()
            assert frame is not None, mode
            assert frame.size == ((40, 20) if region else (100, 64))
            assert frame.getpixel((10, 10)) == (255, 255, 255), mode
        popup("Cover", 4, 170, 134)  # only 10x10 pixels, outside fixed crop
        assert n.covered(hwnd)
        assert backends[1].capture_image() is None
        assert backends[2].capture_image() is None
    finally:
        for backend in backends:
            backend.close()
        for hwnd in reversed(handles):
            destroy(hwnd)
