"""Opt-in Windows integration checks using small, non-activating test windows."""
import ctypes as c
from ctypes import wintypes as w
import http.client
from io import BytesIO
import os
import sys
import threading
import time
from concurrent.futures import Future
from contextlib import closing

from PIL import Image
import pytest

from win_screen_bridge import BridgeServer, Win32WindowBackend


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


def _check_http_overlay(server, frame, layer):
    from win_screen_bridge import _win32 as n

    with closing(http.client.HTTPConnection(*server.server_address, timeout=3)) as client:
        client.request("POST", "/display", '{"x":20,"y":20}', {"Content-Type": "application/json"})
        response = client.getresponse()
        assert response.status == 200 and response.read()
        assert n.visible(layer)
        client.request("GET", "/frame")
        response = client.getresponse()
        assert response.status == 200
        assert Image.open(BytesIO(response.read())).tobytes() == frame.tobytes()
        cover = n._create(0x08000088, "STATIC", "", 0x80000004, 170, 134, 16, 16, None, None, None, None)
        assert cover
        try:
            n._show(cover, 4)
            end = time.monotonic() + 2
            while n.visible(layer) and time.monotonic() < end:
                n.pump_overlay()
                time.sleep(0.01)
            assert not n.visible(layer)
            client.request("GET", "/frame")
            assert client.getresponse().status == 204
        finally:
            n.destroy_overlay(cover)


@pytest.mark.skipif(sys.platform != "win32" or os.getenv("BRIDGE_TEST_WINDOWS") != "1",
                    reason="requires opt-in interactive Windows desktop")
def test_native_overlay():
    from win_screen_bridge import _win32 as n

    n.enable_dpi()
    foreground = n._bind(n.user, "GetForegroundWindow", w.HWND)
    flush = n._bind(n.dwm, "DwmFlush", c.c_long)
    title = f"BridgeOverlayTest-{os.getpid()}"
    ready = Future()
    stop = threading.Event()

    def fixture():
        # GetWindowTextW on a local HWND requires its owner to pump messages.
        hwnd = n._create(0x08000088, "STATIC", title, 0x80000106,
                         80, 80, 100, 64, None, None, None, None)
        try:
            n._show(hwnd, 4)
            ready.set_result(hwnd)
            while not stop.wait(0.005):
                n.pump_overlay()
        finally:
            n.destroy_overlay(hwnd)

    thread = threading.Thread(target=fixture, daemon=True)
    thread.start()
    try:
        hwnd = ready.result(2)
        assert hwnd
        time.sleep(0.15)
        for mode in ("screen", "region", "window"):
            region = (90, 90, 40, 20) if mode == "region" else None
            b = Win32WindowBackend(title, capture_mode=mode, region=region,
                                   click_mode="disabled", display_mode="overlay")
            with BridgeServer(b, port=0) as server:
                frame = b.capture_image()
                assert frame and frame.getpixel((10, 10)) == (255, 255, 255)
                before = foreground()
                b.display(Image.new("RGBA", frame.size, (0, 0, 255, 220)), 3000)
                time.sleep(0.1)
                flush()
                layer = b._overlay.hwnd
                assert n.visible(layer) and n.client_rect(layer) == b._area()
                assert foreground() == before
                assert n.hit(hwnd, 100, 100) == hwnd
                assert n.covered(hwnd) and not n.covered(hwnd, layer)
                assert b.capture_image().tobytes() == frame.tobytes()
                b.display(None)
                assert not n.visible(layer)
                if mode == "screen":
                    _check_http_overlay(server, frame, layer)
            assert b._overlay.hwnd is None
    finally:
        stop.set()
        thread.join(2)
