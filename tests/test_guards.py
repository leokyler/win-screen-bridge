"""Exercise the real policy with all desktop input replaced by a mock."""
from contextlib import closing
import http.client
from io import BytesIO
import json
import threading
import time
from unittest.mock import Mock, call

from PIL import Image
import pytest

from win_screen_bridge import win32_capture as cap
from win_screen_bridge.cli import build_parser, main
from win_screen_bridge.server import BridgeServer


@pytest.fixture
def desktop(monkeypatch):
    api = Mock()
    api.owner.return_value = (7, 8)
    api.title.return_value = "fixture"
    api.windows.return_value = [{"title": "fixture", "hwnd": 42}]
    api.client_rect.return_value = (-100, 20, 120, 80)
    api.visible.return_value = True
    api.covered.return_value = False
    api.stop_pressed.return_value = False
    api.hit.return_value = 43
    api.cursor.return_value = (-80, 40)
    api.capture.return_value = Image.new("RGB", (120, 80))
    api.mouse.return_value = True
    api.post.return_value = True

    def move(x, y):
        api.cursor.return_value = (x, y)
        return True

    api.move.side_effect = move
    monkeypatch.setattr(cap, "native", api, raising=False)
    monkeypatch.setattr(cap, "sys", Mock(platform="win32"))
    backends = []

    def make(**kw):
        backend = cap.Win32WindowBackend("fixture", click_hold_ms=1, **kw)
        backends.append(backend)
        return backend

    yield api, make
    for b in backends:
        b.close()


def request(server, path, body=None, ctype="application/json"):
    c = http.client.HTTPConnection(*server.server_address, timeout=2)
    try:
        c.request("GET" if body is None else "POST", path,
                  json.dumps(body) if body is not None else None,
                  {"Content-Type": ctype})
        response = c.getresponse()
        data = response.read()
        return response.status, json.loads(data) if data else None
    finally:
        c.close()


@pytest.mark.parametrize("mode", ["mouse", "message"])
@pytest.mark.parametrize("capture", ["screen", "window", "region"])
def test_two_guards_before_any_input(desktop, mode, capture):
    api, make = desktop
    region = (-80, 40, 30, 20) if capture == "region" else None
    b = make(click_mode=mode, capture_mode=capture, region=region)
    api.covered.return_value = True
    assert b.click_checked(0, 0) == "target_covered"
    api.covered.return_value = False
    api.cursor.return_value = (-50, 40) if region else (20, 40)
    assert b.click_checked(0, 0) == "cursor_outside"
    assert not b.status()["click_allowed"]
    assert b.capture_image() is not None
    api.cursor.return_value = None
    assert not b.click(0, 0)
    api.move.assert_not_called()
    api.mouse.assert_not_called()
    api.post.assert_not_called()


def test_region_translation_and_binding(desktop):
    api, make = desktop
    b = make(capture_mode="region", region=(-80, 40, 30, 20), move_ms=0, click_delay_ms=0, click_radius=0)
    b.capture_image()
    api.capture.assert_called_once_with(42, (-80, 40, 30, 20), False)
    assert b.click(29, 19, button="right")
    api.move.assert_called_once_with(-51, 59)
    assert api.mouse.call_args_list == [call("right", True), call("right", False)]
    assert b.click_checked(30, 19) == "invalid_click"
    api.client_rect.return_value = (50, 10, 120, 80)
    with pytest.raises(cap.TargetUnavailable, match="region_outside_target"):
        b.capture_image()
    assert not b.status()["target_available"]
    api.move.assert_called_once()


def test_offset_rejects_outside_region_diagonal_and_other_child(desktop, monkeypatch):
    api, make = desktop
    b = make(capture_mode="region", region=(-80, 40, 30, 20), move_ms=0, click_delay_ms=0)
    api.hit.side_effect = lambda hwnd, x, y: 44 if (x, y) == (-79, 40) else 43
    monkeypatch.setattr(cap.random, "randint", Mock(side_effect=[-1, 0, 2, 2, 1, 0, 0, 2]))
    assert b.click(0, 0)
    api.move.assert_called_once_with(-80, 42)


def test_no_valid_offset_keeps_original_point(desktop):
    api, make = desktop
    b = make(move_ms=0, click_delay_ms=0, click_radius=5)
    api.hit.side_effect = lambda hwnd, x, y: 43 if (x, y) in [(-80, 40), (-90, 30)] else 44
    assert b.click(10, 10)
    api.move.assert_called_once_with(-90, 30)


def test_curved_move_and_pause_before_press(desktop, monkeypatch):
    api, make = desktop
    b = make(capture_indicator="off", click_radius=0)
    clock = Mock()
    clock.monotonic.return_value = 0.0
    monkeypatch.setattr(cap, "time", clock)
    monkeypatch.setattr(cap, "random", Mock(uniform=lambda low, high: high))
    waits = []

    def advance(seconds):
        waits.append(seconds)
        clock.monotonic.return_value += seconds
        return False

    monkeypatch.setattr(b._stop, "wait", advance)
    api.mouse.side_effect = lambda button, down: not down or waits[-1] == pytest.approx(0.066)
    result = b.click_detailed(119, 20)
    timing = result["timing_ms"]
    assert timing["delay"] == 66 and timing["hold"] == 1
    assert timing["move"] == pytest.approx(sum(waits[:-2]) * 1000, abs=0.001)
    assert timing["total"] == pytest.approx(sum(waits) * 1000, abs=0.001)
    points = [c.args for c in api.move.call_args_list]
    assert len(points) > 5 and points[-1] == (19, 40)
    assert any(y > 40 for x, y in points)
    assert all(-80 <= x <= 19 and 20 <= y < 100 for x, y in points)
    assert [x for x, y in points] == sorted(x for x, y in points)


def test_mouse_api_reports_live_config_and_frame_coordinates(desktop, monkeypatch):
    api, make = desktop
    b = make(capture_mode="region", region=(-80, 40, 30, 20), click_radius=4,
             click_delay_ms=12, move_ms=30, capture_indicator="off")
    monkeypatch.setattr(cap.random, "randint", Mock(side_effect=[3, -2]))
    with BridgeServer(b, port=0) as s:
        assert request(s, "/status")[1]["mouse_config"] == {
            "trajectory": "quadratic_bezier", "easing": "ease_in_out",
            "move_ms": 30, "move_jitter": 0.12, "click_radius": 4,
            "click_delay_ms": 12, "click_delay_jitter": 0.2, "click_hold_ms": 1,
        }
        point = {"x": 10, "y": 8}
        code, data = request(s, "/click", point)
        assert code == 200 and data["ok"]
        assert data["requested"] == point and data["actual"] == {"x": 13, "y": 6}
        api.move.assert_called_with(-67, 46)
        timing = data["timing_ms"]
        assert timing["move"] > 0 and timing["delay"] > 0 and timing["hold"] > 0
        assert timing["total"] + 0.002 >= sum(timing[k] for k in ("move", "delay", "hold"))
        api.covered.return_value = True
        rejected = request(s, "/click", point)[1]
        assert rejected["reason"] == "target_covered"
        assert "actual" not in rejected and "timing_ms" not in rejected


def test_message_api_reports_dispatch_without_mouse_motion(desktop):
    api, make = desktop
    with BridgeServer(make(click_mode="message"), port=0) as s:
        assert request(s, "/status")[1]["mouse_config"] is None
        point = {"x": 5, "y": 9}
        data = request(s, "/click", point)[1]
        assert data["actual"] == data["requested"] == point
        assert data["timing_ms"]["move"] == data["timing_ms"]["delay"] == 0
        assert data["timing_ms"]["hold"] > 0
        api.move.assert_not_called()


@pytest.mark.parametrize("reason", ["cursor_moved", "emergency_stopped", "target_changed"])
def test_interrupted_travel_never_clicks(desktop, reason):
    api, make = desktop
    b = make(capture_indicator="off")

    def interrupt(x, y):
        api.cursor.return_value = (x, y)
        if reason == "cursor_moved":
            api.cursor.return_value = (-70, 65)
        elif reason == "emergency_stopped":
            b._stop.set()
        else:
            api.client_rect.return_value = (-99, 20, 120, 80)
        return True

    api.move.side_effect = interrupt
    assert b.click_checked(119, 20) == reason
    api.move.assert_called_once()
    api.mouse.assert_not_called()


def test_message_targets_child_without_mouse_fallback(desktop):
    api, make = desktop
    b = make(click_mode="message")
    assert b.click(6, 7)
    api.message_target.assert_called_once_with(43, -94, 27, "left")
    msg = api.message_target.return_value
    assert api.post.call_args_list == [call(msg, True), call(msg, False)]
    api.post.return_value = False
    assert b.click_checked(6, 7) == "input_failed"
    api.move.assert_not_called()
    api.mouse.assert_not_called()


def test_no_dispatch_if_occluded_mid_click_or_wrong_hit(desktop):
    api, make = desktop
    b = make(capture_indicator="off")  # deterministic sequence of guard checks
    api.covered.side_effect = [False, True]
    assert b.click_checked(1, 1) == "target_covered"
    api.covered.side_effect = None
    api.hit.side_effect = [43, None]
    assert not b.click(1, 1)
    api.mouse.assert_not_called()


def test_input_failures_and_sticky_stop(desktop):
    api, make = desktop
    b = make(click_radius=0)
    api.move.side_effect = None
    api.move.return_value = False
    assert b.click_checked(1, 1) == "move_failed"
    api.move.return_value = True
    assert b.click_checked(1, 1) == "cursor_moved"
    api.mouse.assert_not_called()
    api.mouse.side_effect = [False, True, False]
    assert b.click_checked(20, 20) == "input_failed"
    assert b.click_checked(20, 20) == "release_failed"
    assert b.is_emergency_stop_pressed()


def test_stop_without_request_and_stop_during_hold(desktop):
    api, make = desktop
    b = make()
    api.stop_pressed.return_value = True
    assert b._stop.wait(1)
    api.stop_pressed.return_value = False
    assert not b.click(1, 1)
    api.move.assert_not_called()
    new = make()
    new.click_hold_ms = 500

    def send(button, down):
        if down:
            api.stop_pressed.return_value = True
        return True

    api.mouse.side_effect = send
    new.click(1, 1)
    assert new._stop.is_set()
    assert api.mouse.call_args_list == [call("left", True), call("left", False)]


def test_target_lost_http_and_no_rebind(desktop):
    api, make = desktop
    with BridgeServer(make(), port=0) as s:
        api.owner.return_value = (99, 100)
        assert request(s, "/status")[1]["ok"] is False
        assert request(s, "/health")[1]["ok"] is True
        code, data = request(s, "/frame")
        assert code == 503 and data["reason"] == "target_lost" and not data["ok"]
        assert request(s, "/click", {"x": 0, "y": 0})[0] == 503
        api.windows.assert_called_once()
        api.move.assert_not_called()


def test_http_guard_and_request_validation(desktop):
    api, make = desktop
    with BridgeServer(make(), port=0) as s:
        api.cursor.return_value = (99, 99)
        assert request(s, "/status")[1]["reason"] == "cursor_outside"
        assert request(s, "/click", {"x": 0, "y": 0})[1]["reason"] == "cursor_outside"
        for n in (-1, 2.5, True, "5", 120):
            assert request(s, "/click", {"x": n, "y": 0})[0] == 400
        assert request(s, "/click", {"label": "a"*5000})[0] == 413
        assert request(s, "/click", {"x": 0, "y": 0}, "text/plain")[0] == 415
        api.move.assert_not_called()


def test_slow_capture_is_bounded_and_status_available(desktop):
    api, make = desktop
    release = threading.Event()
    api.capture.side_effect = lambda *_: release.wait(2)
    with BridgeServer(make(capture_mode="window"), port=0) as s:
        s.frame_timeout = 0.05
        try:
            assert request(s, "/frame")[0] == 504
            code, data = request(s, "/frame")
            assert code == 503 and data["reason"] == "capture_busy"
            assert request(s, "/status")[0] == 200
            api.capture.assert_called_once()
        finally:
            release.set()


def test_reject_covered_or_stale_desktop_frames(desktop):
    api, make = desktop
    b = make(capture_indicator="off")
    api.covered.return_value = True
    assert b.capture_image() is None
    api.capture.assert_not_called()
    api.covered.side_effect = [False, True]
    assert b.capture_image() is None
    api.capture.assert_called_once()


def test_disabled_and_invalid_targets(desktop):
    api, make = desktop
    assert make(click_mode="disabled").click_checked(0, 0) == "click_disabled"
    api.move.assert_not_called()
    with pytest.raises(ValueError):
        make(capture_mode="region")
    with pytest.raises(cap.TargetUnavailable):
        make(capture_mode="region", region=(1, 1, 30, 40))
    api.windows.return_value *= 2
    with pytest.raises(RuntimeError):
        make()


def test_startup_defaults_and_auth(desktop, tmp_path):
    api, make = desktop
    args = build_parser().parse_args(["serve"])
    assert (args.host, args.capture_mode, args.click_mode) == ("127.0.0.1", "screen", "mouse")
    with pytest.raises(ValueError):
        BridgeServer(make(), host="0.0.0.0", port=0)
    with pytest.raises(SystemExit):
        main(["serve", "--replay"])
    assert main(["serve", "--replay", str(tmp_path)]) == 2
    api.windows.assert_called_once()


def test_protected_click_does_not_queue(desktop):
    api, make = desktop
    payload = {"x": 8, "y": 7}
    backend = make(click_radius=0)
    with BridgeServer(backend, port=0) as s:
        with backend._input_lock:
            code, data = request(s, "/click", payload)
            assert code == 200 and data["reason"] == "busy" and not data["ok"]
        api.move.assert_not_called()
        api.covered.return_value = True
        assert request(s, "/click", payload)[1]["reason"] == "target_covered"
        api.covered.return_value = False
        assert request(s, "/status")[1]["click_allowed"]
        api.move.assert_not_called()
        assert request(s, "/click", payload)[1]["ok"]
        api.move.assert_called_with(-92, 27)


def test_auth_protects_all_routes(desktop):
    api, make = desktop
    with BridgeServer(make(), port=0, token="test_only") as s:
        for route in ("/frame", "/status", "/windows", "/health", "/click"):
            body = {"x": 0, "y": 0} if route == "/click" else None
            assert request(s, route, body)[0] == 401
        api.move.assert_not_called()
        api.capture.assert_not_called()


def test_replay_does_not_use_desktop(desktop, tmp_path):
    from win_screen_bridge.cli import _ReplayImageBackend

    api, _ = desktop
    Image.new("RGB", (10, 20)).save(tmp_path / "test.png")
    with BridgeServer(_ReplayImageBackend([tmp_path]), port=0) as s:
        assert request(s, "/windows")[1]["windows"] == []
        assert request(s, "/click", {"x": 1, "y": 2})[1]["ok"]
    api.windows.assert_not_called()
    api.mouse.assert_not_called()


def display_request(server, data=None, content_type="application/json", query="", token=""):
    conn = http.client.HTTPConnection(*server.server_address, timeout=3)
    try:
        headers = {"Content-Type": content_type, "Authorization": f"Bearer {token}"}
        if isinstance(data, dict):
            data = json.dumps(data)
        conn.request("DELETE" if data is None else "POST", "/display" + query, data, headers)
        response = conn.getresponse()
        return response.status, json.loads(response.read())
    finally:
        conn.close()


def wait_for(predicate):
    end = time.monotonic() + 2
    while not predicate():
        assert time.monotonic() < end
        time.sleep(0.01)


def test_display_default_replay_and_auth(desktop, tmp_path):
    api, make = desktop
    assert build_parser().parse_args(["serve"]).display_mode == "disabled"
    assert main(["serve", "--replay", str(tmp_path), "--display-mode", "overlay"]) == 2
    with BridgeServer(make(capture_indicator="off"), port=0) as server:
        assert display_request(server, {"x": 1, "y": 2})[1]["reason"] == "display_disabled"
        assert display_request(server)[0] == 409
        assert request(server, "/status")[1]["display_visible"] is False
    api.create_overlay.assert_not_called()
    with BridgeServer(make(display_mode="overlay"), port=0, token="secret") as server:
        for body in ({"x": 1, "y": 2}, None):
            assert display_request(server, body)[0] == 401
            assert display_request(server, body, token="secret")[0] == 200
    api.destroy_window.assert_called_once()


def test_indicator_default_activity_and_stop(desktop):
    api, make = desktop
    parser = build_parser()
    assert parser.parse_args(["serve"]).capture_indicator == "on"
    assert parser.parse_args(["serve", "--capture-indicator", "off"]).capture_indicator == "off"
    with pytest.raises(ValueError):
        make(capture_indicator="bogus")
    b = make(click_mode="disabled")

    def state():
        return b.status()["indicator_state"]

    with BridgeServer(b, port=0) as server:
        wait_for(lambda: state() == "idle")
        assert display_request(server, {"x": 10, "y": 10})[0] == 409
        status = request(server, "/status")[1]
        assert status["capture_indicator"] == "on" and not status["display_visible"]
        assert status["display_mode"] == "disabled"
        api.capture.assert_not_called()
        api.capture.return_value = None
        assert request(server, "/frame")[0] == 204
        assert state() == "idle"
        api.capture.return_value = Image.new("RGB", (120, 80))
        with closing(http.client.HTTPConnection(*server.server_address, timeout=2)) as client:
            client.request("GET", "/frame")
            response = client.getresponse()
            assert response.status == 200 and response.read()
        wait_for(lambda: state() == "active")
        assert api.paint_overlay.call_args.args[-1][:4] == bytes([94, 197, 34, 255])
        assert 1.5 < b._active_until - time.monotonic() <= 2
        b._active_until = time.monotonic() - 1
        wait_for(lambda: state() == "idle")
        api.stop_pressed.return_value = True
        wait_for(lambda: state() == "stopped")
        assert api.paint_overlay.call_args.args[-1][:4] == bytes([68, 68, 239, 255])
        wait_for(lambda: state() == "hidden")
        assert b.is_emergency_stop_pressed()
        api.hide_overlay.assert_called_once()
    api.destroy_window.assert_called_once()


def test_indicator_shares_overlay_and_restores_only_border(desktop):
    api, make = desktop
    b = make(display_mode="overlay")

    def pixel(x, y):
        start = 4 * (y * 120 + x)
        return api.paint_overlay.call_args.args[-1][start:start+4]

    with BridgeServer(b, port=0) as server:
        wait_for(lambda: b.status()["indicator_state"] == "idle")
        gray = bytes([184, 163, 148, 255])
        assert pixel(3, 3) == pixel(60, 1) == gray
        assert pixel(60, 2) == pixel(60, 40) == bytes(4)
        png = BytesIO()
        layer = Image.new("RGBA", (120, 80))
        layer.putpixel((0, 0), (255, 0, 0, 255))
        layer.putpixel((60, 40), (255, 0, 0, 128))
        layer.save(png, "PNG")
        assert display_request(server, png.getvalue(), "image/png")[0] == 200
        assert pixel(0, 0) == bytes([0, 0, 255, 255])
        assert pixel(60, 40) == bytes([0, 0, 128, 128])
        b.capture_image()
        wait_for(lambda: b.status()["indicator_state"] == "active")
        assert pixel(0, 0) == bytes([0, 0, 255, 255])
        assert display_request(server)[0] == 200
        assert pixel(0, 0) == bytes([94, 197, 34, 255])
        assert pixel(60, 40) == bytes(4)
        api.hide_overlay.assert_not_called()
        b.display(layer, 100)
        wait_for(lambda: not b.status()["display_visible"])
        assert pixel(60, 40) == bytes(4)
        b.display(layer)
        api.covered.return_value = True
        wait_for(lambda: b.status()["indicator_state"] == "hidden")
        assert b.capture_image() is None
        api.covered.return_value = False
        wait_for(lambda: b.status()["indicator_state"] == "active")
        assert not b.status()["display_visible"] and pixel(60, 40) == bytes(4)
        api.create_overlay.assert_called_once()


@pytest.mark.parametrize("mode,indicator", [("overlay", "on"), ("overlay", "off"), ("preview", "off")])
def test_expiry_publishes_hidden_only_after_paint(desktop, mode, indicator):
    api, make = desktop
    b = make(display_mode=mode, capture_indicator=indicator,
             preview_base="blank" if mode == "preview" else None)
    entered, release = threading.Event(), threading.Event()

    def block(*args):
        entered.set()
        release.wait(3)

    with BridgeServer(b, port=0) as server:
        b.display(Image.new("RGBA", (120, 80), "red"), 5000)
        if mode == "preview":
            api.PreviewWindow.return_value.paint.side_effect = block
        elif indicator == "on":
            api.paint_overlay.side_effect = block
        else:
            api.hide_overlay.side_effect = block
        try:
            b._display._deadline = 0
            assert entered.wait(1)
            assert request(server, "/status")[1]["display_visible"]
        finally:
            release.set()
        wait_for(lambda: not b.status()["display_visible"])


def test_indicator_tracks_geometry_and_region(desktop):
    api, make = desktop
    b = make()
    wait_for(lambda: api.paint_overlay.called)
    api.client_rect.return_value = (20, 30, 120, 80)
    wait_for(lambda: api.move_overlay.called)
    api.paint_overlay.assert_called_once()
    api.client_rect.return_value = (20, 30, 150, 90)
    wait_for(lambda: api.paint_overlay.call_args.args[3] == (150, 90))
    b.close()
    b = make(capture_mode="region", region=(24, 34, 20, 12))
    wait_for(lambda: b.status()["indicator_state"] == "idle")
    assert api.paint_overlay.call_args.args[1:4] == (24, 34, (20, 12))
    api.client_rect.return_value = (50, 60, 150, 90)
    wait_for(lambda: b.status()["indicator_state"] == "hidden")
    api.client_rect.return_value = (21, 31, 150, 90)
    wait_for(lambda: b.status()["indicator_state"] == "idle")
    assert api.paint_overlay.call_args.args[1:4] == (24, 34, (20, 12))


def test_display_replaces_layer_without_input(desktop):
    api, make = desktop
    backend = make(click_mode="disabled", display_mode="overlay", capture_indicator="off")
    with BridgeServer(backend, port=0) as server:
        assert display_request(server, {"x": 30, "y": 20}) == (200, {"ok": True})
        status = request(server, "/status")[1]
        assert status["display_visible"] and status["display_mode"] == "overlay"
        assert not status["click_allowed"] and status["reason"] == "click_disabled"
        hwnd, x, y, size, data = api.paint_overlay.call_args.args
        assert (hwnd, x, y, size) == (api.create_overlay.return_value, -100, 20, (120, 80))
        assert data[4*(20*120+14):][:4] == bytes([136, 255, 0, 255])
        assert data[4*(20*120+30):][:4] == bytes(4)
        png = BytesIO()
        Image.new("RGBA", size, (100, 200, 0, 128)).save(png, "PNG")
        assert display_request(server, png.getvalue(), "image/png", "?ttl_ms=5000")[0] == 200
        assert api.paint_overlay.call_args.args[-1] == bytes([0, 100, 50, 128]) * (120*80)
        assert backend.capture_image() is not None
        api.covered.assert_called_with(42, hwnd)
        assert display_request(server)[0] == display_request(server)[0] == 200
        assert not backend.status()["display_visible"]
        api.move.assert_not_called()
        api.mouse.assert_not_called()
        api.post.assert_not_called()


def test_slow_png_uploads_do_not_block_or_restore_cleared_hints(desktop, monkeypatch):
    _, make = desktop
    b = make(display_mode="overlay")
    png = BytesIO()
    Image.new("RGBA", (120, 80), "red").save(png, "PNG")
    data = png.getvalue()
    with BridgeServer(b, port=0) as server:
        handler = server._httpd.RequestHandlerClass
        read_body = handler._read_body
        started = threading.Barrier(3, timeout=3)

        def observed_read(self, limit, closing):
            if self.headers.get("X-Slow"):
                started.wait()
            return read_body(self, limit, closing)

        monkeypatch.setattr(handler, "_read_body", observed_read)
        with closing(http.client.HTTPConnection(*server.server_address, timeout=3)) as first, \
                closing(http.client.HTTPConnection(*server.server_address, timeout=3)) as second:
            for client in (first, second):
                client.request("POST", "/display", data[:1], {
                    "Content-Type": "image/png", "Content-Length": str(len(data)), "X-Slow": "1"})
            started.wait()
            assert display_request(server, data, "image/png")[1]["reason"] == "display_busy"
            assert display_request(server, {"x": 8, "y": 8})[0] == 200
            assert display_request(server)[0] == 200
            for client in (first, second):
                client.send(data[1:])
                response = client.getresponse()
                assert response.status == 409
                assert json.loads(response.read())["reason"] == "display_superseded"
        assert not b.status()["display_visible"]
        assert display_request(server, data, "image/png")[0] == 200


def test_display_validates_payload_before_replacing(desktop):
    api, make = desktop
    backend = make(display_mode="overlay", capture_indicator="off")
    rect = dict(type="rect", x=100, y=60, width=20, height=20, color="#FF000088", stroke=2)
    with BridgeServer(backend, port=0) as server:
        assert display_request(server, {"shapes": [rect]})[0] == 200
        assert api.paint_overlay.call_args.args[-1][-4:] == bytes([0, 0, 136, 136])
        for bad in (dict(width=21), dict(x=-1), dict(stroke=True), dict(type="unknown"),
                    dict(color="bad"), dict(height=0), dict(y=1.5)):
            assert display_request(server, {"shapes": [rect | bad]})[0] == 400
        for bad in ({"shapes": []}, {"shapes": [rect]*129}, {"x": True, "y": 1},
                    {"x": 120, "y": 1}, {"x": 1, "y": 2, "ttl_ms": 0}):
            assert display_request(server, bad)[0] == 400
        buf = BytesIO()
        Image.new("RGBA", (121, 80)).save(buf, "PNG")
        assert display_request(server, buf.getvalue(), "image/png")[0] == 400
        assert display_request(server, b"bad", "image/png")[0] == 400
        for query in ("?ttl_ms=60001", "?ttl_ms=-1", "?ttl_ms=", "?ttl_ms=1&ttl_ms=2"):
            assert display_request(server, {"x": 1, "y": 2}, query=query)[0] == 400
        # A rejected multi-packet upload must not reset the connection or
        # keep the display lock through the next request.
        for _ in range(10):
            assert display_request(server, b"x" * 65537)[0] == 413
            assert display_request(server, b"bad", "image/jpeg")[0] == 415
        with server._display_lock:
            assert display_request(server)[1]["reason"] == "display_busy"
        assert backend.status()["display_visible"]
        api.paint_overlay.assert_called_once()


def test_display_follow_expire_cover_stop(desktop):
    api, make = desktop
    api.create_overlay.return_value = 99
    b = make(display_mode="overlay")
    layer = Image.new("RGBA", (120, 80))
    b.display(layer, 100)
    wait_for(lambda: not b.status()["display_visible"])
    b.display(layer, 5000)
    api.client_rect.return_value = (20, 30, 120, 80)
    wait_for(lambda: api.move_overlay.called)
    api.move_overlay.assert_called_with(99, 20, 30)
    api.client_rect.return_value = (20, 30, 121, 80)
    wait_for(lambda: not b.status()["display_visible"])
    api.client_rect.return_value = (-100, 20, 120, 80)
    b.display(layer, 5000)
    api.covered.return_value = True
    wait_for(lambda: not b.status()["display_visible"])
    assert not b.click(2, 2)
    assert b.capture_image() is None
    with BridgeServer(b, port=0) as server:
        body = {"x": 20, "y": 30}
        assert display_request(server, body)[1]["reason"] == "target_covered"
        api.covered.return_value = False
        assert not b.status()["display_visible"]
        assert display_request(server, body)[0] == 200
        api.stop_pressed.return_value = True
        wait_for(lambda: not b.status()["display_visible"])
        api.stop_pressed.return_value = False
        assert display_request(server, body)[1]["reason"] == "emergency_stopped"
        assert display_request(server)[0] == 200


def test_overlay_fixed_region_and_lost_target(desktop):
    api, make = desktop
    b = make(display_mode="overlay", capture_mode="region", region=(-80, 40, 30, 20))
    b.display(Image.new("RGBA", (30, 20)), 5000)
    assert api.paint_overlay.call_args.args[1:4] == (-80, 40, (30, 20))
    api.client_rect.return_value = (-90, 25, 120, 80)
    time.sleep(0.08)
    assert b.status()["display_visible"]
    api.move_overlay.assert_not_called()
    api.owner.return_value = None
    wait_for(lambda: not b.status()["display_visible"])
    api.hide_overlay.assert_called_once()


def test_overlay_startup_failure_does_not_fall_back(desktop):
    api, make = desktop
    api.create_overlay.side_effect = OSError("affinity")
    with pytest.raises(OSError, match="affinity"):
        make(display_mode="overlay")
    api.paint_overlay.assert_not_called()


def test_preview_options(desktop, tmp_path):
    api, make = desktop
    args = build_parser().parse_args(["serve", "--display-mode", "preview", "--preview-base", "blank"])
    assert (args.display_mode, args.preview_base) == ("preview", "blank")
    assert main(["serve", "--replay", str(tmp_path), "--display-mode", "preview"]) == 2
    assert main(["serve", "--preview-base", "blank"]) == 2
    with pytest.raises(ValueError):
        make(display_mode="overlay", preview_base="blank")
    api.PreviewWindow.side_effect = OSError("affinity")
    with pytest.raises(OSError):
        make(display_mode="preview")
    api.destroy_window.assert_called_once_with(api.create_overlay.return_value)


def test_preview_live_composition_and_delete(desktop):
    api, make = desktop
    paint = api.PreviewWindow.return_value.paint
    source = Image.new("RGB", (120, 80), "white")
    api.capture.return_value = source
    b = make(display_mode="preview", click_mode="disabled")
    with BridgeServer(b, port=0, token="secret") as server:
        wait_for(lambda: paint.call_args.args[0] is source)
        assert paint.call_args.args[0] is source
        assert b.status()["preview_base"] == "capture"
        assert not b.status()["display_visible"]
        point = {"x": 42, "y": 42, "color": "#FF000080"}
        assert display_request(server, point)[0] == 401
        assert display_request(server, point, token="secret")[0] == 200
        assert paint.call_args.args[0].getpixel((26, 26)) == (255, 127, 127)
        assert source.getpixel((26, 26)) == (255, 255, 255)
        assert b.status()["display_visible"]
        api.capture.return_value = Image.new("RGB", source.size, "black")
        wait_for(lambda: paint.call_args.args[0].getpixel((26, 26)) == (128, 0, 0))
        assert display_request(server, token="secret")[0] == 200
        assert paint.call_args.args[0] is api.capture.return_value
        assert not b.status()["display_visible"]
        api.covered.return_value = True
        wait_for(lambda: paint.call_args.args[0] is None)
        assert display_request(server, point, token="secret")[1]["reason"] == "target_covered"
    api.move.assert_not_called()
    api.mouse.assert_not_called()
    api.post.assert_not_called()
    assert api.destroy_window.call_count == 2


def test_preview_blank_png_and_guards(desktop):
    api, make = desktop
    paint = api.PreviewWindow.return_value.paint
    b = make(display_mode="preview", preview_base="blank",
             capture_mode="region", region=(-80, 40, 30, 20))
    api.covered.return_value = True
    with BridgeServer(b, port=0) as server:
        png = BytesIO()
        Image.new("RGBA", (30, 20), (100, 200, 0, 128)).save(png, format="PNG")
        assert display_request(server, png.getvalue(), "image/png", "?ttl_ms=200")[0] == 200
        assert paint.call_args.args[0].getpixel((0, 0)) == (50, 100, 0)
        assert b.click_checked(1, 1) == "target_covered"
        api.covered.assert_called_with(42, b._overlay.hwnd)
        wait_for(lambda: not b.status()["display_visible"])
        assert paint.call_args.args[0] is None
        assert display_request(server, {"x": 1, "y": 1})[0] == 200
        api.client_rect.return_value = (10, 10, 120, 80)
        wait_for(lambda: not b.status()["display_visible"])
        api.capture.assert_not_called()


def test_preview_blocked_capture_expires_and_stops(desktop):
    api, make = desktop
    paint = api.PreviewWindow.return_value.paint
    api.covered.return_value = True
    b = make(display_mode="preview", capture_mode="window")
    wait_for(lambda: paint.call_args.args[0] is not None)
    release = threading.Event()
    blocked = threading.Event()

    def slow_capture(*args):
        blocked.set()
        release.wait(3)
        return Image.new("RGB", (120, 80))

    api.capture.side_effect = slow_capture
    try:
        assert blocked.wait(1)
        layer = Image.new("RGBA", (120, 80), "red")
        b.display(layer, 100)
        wait_for(lambda: not b.status()["display_visible"])
        b.display(layer)
        api.stop_pressed.return_value = True
        wait_for(lambda: paint.call_args.args[0] is None)
        assert not b.status()["display_visible"]
        with pytest.raises(cap.TargetUnavailable, match="emergency_stopped"):
            b.display(layer)
    finally:
        release.set()
