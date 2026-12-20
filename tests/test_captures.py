"""Tests for global hotkey capture triggering, persistent storage, and /captures HTTP API."""

from __future__ import annotations

from contextlib import closing
import http.client
from io import BytesIO
import json
from pathlib import Path
import threading
import time
from unittest.mock import Mock

from PIL import Image
import pytest

from win_screen_bridge import win32_capture as cap
from win_screen_bridge.captures import (
    CaptureStore,
    MOD_ALT,
    MOD_CONTROL,
    MOD_SHIFT,
    default_capture_dir,
    parse_hotkey,
    parse_hotkeys,
)
from win_screen_bridge.cli import build_parser, main
from win_screen_bridge.server import BridgeServer


@pytest.fixture
def desktop(monkeypatch):
    api = Mock()
    api.owner.return_value = (7, 8)
    api.title.return_value = "fixture"
    api.windows.return_value = [{"title": "fixture", "hwnd": 42}]
    api.client_rect.return_value = (10, 20, 120, 80)
    api.visible.return_value = True
    api.covered.return_value = False
    api.stop_pressed.return_value = False
    api.hit.return_value = 43
    api.cursor.return_value = (30, 40)
    api.capture.return_value = Image.new("RGB", (120, 80), (10, 20, 30))
    api.mouse.return_value = True
    api.post.return_value = True

    monkeypatch.setattr(cap, "native", api, raising=False)
    monkeypatch.setattr(cap.sys, "platform", "win32")
    backends = []

    def make(**kw):
        kw.setdefault("capture_indicator", "off")
        backend = cap.Win32WindowBackend("fixture", click_hold_ms=1, **kw)
        backends.append(backend)
        return backend

    yield api, make
    for b in backends:
        b.close()


def _get(server, path, token=""):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    with closing(http.client.HTTPConnection(*server.server_address, timeout=5)) as conn:
        conn.request("GET", path, headers=headers)
        resp = conn.getresponse()
        body = resp.read()
        return resp.status, dict(resp.getheaders()), body


def _wait_for(predicate, timeout=2.0):
    end = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < end
        time.sleep(0.01)


def test_parse_hotkey_valid_and_canonical():
    spec = parse_hotkey("Shift+Control+S")
    assert spec.raw == "ctrl+shift+s"
    assert spec.label == ""
    assert spec.modifiers == (MOD_CONTROL | MOD_SHIFT)
    assert spec.vk == ord("S")

    labeled = parse_hotkey("alt+1:battle_end")
    assert labeled.raw == "alt+1"
    assert labeled.label == "battle_end"
    assert labeled.modifiers == MOD_ALT
    assert labeled.vk == ord("1")

    aliased = parse_hotkey("Ctrl+PgUp:log-1.0")
    assert aliased.raw == "ctrl+pageup"
    assert aliased.label == "log-1.0"

    specs = parse_hotkeys(["alt+1:score", "ctrl+alt+f8"])
    assert [s.raw for s in specs] == ["alt+1", "ctrl+alt+f8"]


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "   ",
        "s",
        "f8",
        "ctrl+esc",
        "alt+escape",
        "ctrl+f12",
        "f12",
        "ctrl+control+s",
        "ctrl+a+b",
        "ctrl+",
        "ctrl+unknownkey",
        "alt+s:",
        "alt+s:bad/label",
        "alt+s:has space",
        "alt+s:" + "a" * 65,
    ],
)
def test_parse_hotkey_rejects_invalid(bad):
    with pytest.raises(ValueError):
        parse_hotkey(bad)


def test_parse_hotkeys_rejects_duplicates():
    with pytest.raises(ValueError, match="Duplicate"):
        parse_hotkeys(["alt+s", "ALT+S:other"])


def test_capture_store_persistence_reload_and_formats(tmp_path):
    store_dir = tmp_path / "captures"
    store1 = CaptureStore(store_dir)
    rec1 = store1.save(Image.new("RGB", (64, 32), (255, 0, 0)), hotkey="alt+s", label="first", target="win")
    rec2 = store1.save(Image.new("RGBA", (64, 32), (0, 255, 0, 255)), hotkey="alt+1", label="second", target="win")
    assert (rec1.id, rec2.id) == (1, 2)
    assert (store_dir / rec1.file).is_file()
    assert (store_dir / "index.jsonl").is_file()
    store1.close()

    # Reload from disk: IDs continue monotonically from last_id + 1
    store2 = CaptureStore(store_dir)
    assert store2.last_id == 2
    records, last_id = store2.list_records()
    assert last_id == 2
    assert [r["id"] for r in records] == [1, 2]
    assert [r["label"] for r in records] == ["first", "second"]

    rec3 = store2.save(Image.new("RGB", (40, 20), (0, 0, 255)), hotkey="alt+s", target="win")
    assert rec3.id == 3

    png_bytes, png_ctype = store2.read_image(rec1, "png")
    assert png_ctype == "image/png"
    assert Image.open(BytesIO(png_bytes)).getpixel((5, 5)) == (255, 0, 0)

    jpg_bytes, jpg_ctype = store2.read_image(rec1, "jpeg", quality=90)
    assert jpg_ctype == "image/jpeg"
    assert Image.open(BytesIO(jpg_bytes)).size == (64, 32)
    store2.close()


def test_capture_store_rejects_corrupt_or_traversal_index(tmp_path):
    bad_dir = tmp_path / "bad"
    bad_dir.mkdir()
    (bad_dir / "index.jsonl").write_text(
        json.dumps(
            {
                "id": 1,
                "file": "../escape.png",
                "captured_at": "2026-12-20T00:00:00.000Z",
                "width": 10,
                "height": 10,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Corrupt capture index"):
        CaptureStore(bad_dir)


def test_cli_hotkey_and_default_capture_dir(desktop, tmp_path, monkeypatch):
    api, make = desktop
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    assert default_capture_dir() == tmp_path / ".win-screen-bridge" / "captures"

    args = build_parser().parse_args(
        ["serve", "--hotkey", "alt+1:score", "--hotkey", "ctrl+shift+s"]
    )
    assert args.hotkey == ["alt+1:score", "ctrl+shift+s"]
    assert args.capture_dir is None

    # --capture-dir without --hotkey is rejected
    assert main(["serve", "--capture-dir", str(tmp_path / "out")]) == 2
    # --replay cannot be combined with --hotkey
    Image.new("RGB", (10, 10)).save(tmp_path / "sample.png")
    assert main(["serve", "--replay", str(tmp_path / "sample.png"), "--hotkey", "alt+s"]) == 2

    backend = make(hotkeys=["alt+s"])
    assert backend.capture_store is not None
    assert backend.capture_store.directory == (tmp_path / ".win-screen-bridge" / "captures").resolve()
    api.HotkeyListener.assert_called_once()


def test_hotkey_trigger_long_poll_list_and_by_id(desktop, tmp_path):
    api, make = desktop
    capture_dir = tmp_path / "saved"
    backend = make(hotkeys=["alt+1:score", "ctrl+shift+s"], capture_dir=capture_dir)
    backend.hotkey_debounce_s = 0
    on_trigger = api.HotkeyListener.call_args.args[1]
    spec_score, spec_plain = backend.hotkeys

    with BridgeServer(backend, port=0, token="secret") as server:
        # Auth protects all /captures endpoints
        for route in ("/captures", "/captures/next?wait_ms=0", "/captures/1"):
            assert _get(server, route)[0] == 401

        # Empty store: wait_ms=0 returns 204 immediately
        code, headers, body = _get(server, "/captures/next?after_id=0&wait_ms=0", token="secret")
        assert code == 204 and body == b""
        assert headers["X-Last-Capture-Id"] == "0"

        # Start a blocking long-poll for after_id=latest before triggering a hotkey
        result: dict[str, object] = {}

        def waiter():
            result["resp"] = _get(server, "/captures/next?after_id=latest&wait_ms=5000", token="secret")

        t = threading.Thread(target=waiter, daemon=True)
        t.start()
        time.sleep(0.08)

        api.capture.return_value = Image.new("RGB", (120, 80), (11, 22, 33))
        on_trigger(spec_score)
        t.join(timeout=3)
        assert not t.is_alive()

        code, headers, body = result["resp"]
        assert code == 200
        assert headers["Content-Type"] == "image/png"
        assert headers["X-Capture-Id"] == "1"
        assert headers["X-Capture-Hotkey"] == "alt+1"
        assert headers["X-Capture-Label"] == "score"
        assert headers["X-Capture-Missed"] == "0"
        assert headers["X-Frame-Width"] == "120"
        assert headers["X-Frame-Height"] == "80"
        assert headers["X-Emergency-Stop"] == "0"
        assert Image.open(BytesIO(body)).getpixel((5, 5)) == (11, 22, 33)

        # Trigger a second hotkey while client is busy; sequential fetch retrieves it without loss
        api.capture.return_value = Image.new("RGB", (120, 80), (44, 55, 66))
        on_trigger(spec_plain)
        _wait_for(lambda: backend.capture_store.last_id == 2)

        code, headers, body = _get(
            server, "/captures/next?after_id=1&wait_ms=1000&format=jpeg&quality=90", token="secret"
        )
        assert code == 200
        assert headers["Content-Type"] == "image/jpeg"
        assert headers["X-Capture-Id"] == "2"
        assert headers["X-Capture-Hotkey"] == "ctrl+shift+s"
        assert headers["X-Capture-Label"] == ""

        # List index metadata
        code, _, body = _get(server, "/captures?after_id=0&limit=10", token="secret")
        assert code == 200
        listing = json.loads(body)
        assert listing["ok"] is True
        assert listing["last_id"] == 2
        assert [item["id"] for item in listing["captures"]] == [1, 2]

        # Fetch by ID directly
        code, headers, body = _get(server, "/captures/1", token="secret")
        assert code == 200
        assert headers["X-Capture-Id"] == "1"
        assert Image.open(BytesIO(body)).getpixel((5, 5)) == (11, 22, 33)

        # Missing ID returns 404
        assert _get(server, "/captures/999", token="secret")[0] == 404

        # Deleted file on disk returns 410 capture_file_missing with capture_id
        rec1 = backend.capture_store.get_record(1)
        (capture_dir / rec1.file).unlink()
        code, _, body = _get(server, "/captures/1", token="secret")
        assert code == 410
        assert json.loads(body)["reason"] == "capture_file_missing"
        code, _, body = _get(server, "/captures/next?after_id=0&wait_ms=0", token="secret")
        assert code == 410
        payload = json.loads(body)
        assert payload["reason"] == "capture_file_missing" and payload["capture_id"] == 1

        # Status includes hotkeys and capture_store details
        code, _, body = _get(server, "/status", token="secret")
        status = json.loads(body)
        assert status["hotkeys"] == [
            {"hotkey": "alt+1", "label": "score"},
            {"hotkey": "ctrl+shift+s", "label": ""},
        ]
        assert status["capture_store"]["count"] == 2
        assert status["capture_store"]["last_id"] == 2
        assert status["capture_store"]["directory"] == str(capture_dir.resolve())


def test_captures_disabled_and_validation_errors(desktop, tmp_path):
    _, make = desktop
    with BridgeServer(make(), port=0) as server:
        for route in ("/captures", "/captures/next", "/captures/1"):
            code, _, body = _get(server, route)
            assert code == 409
            assert json.loads(body)["reason"] == "capture_hotkey_disabled"
        status = json.loads(_get(server, "/status")[2])
        assert status["hotkeys"] == []
        assert status["capture_store"] is None

    with BridgeServer(make(hotkeys=["alt+s"], capture_dir=tmp_path / "c"), port=0) as server:
        for bad in (
            "/captures?after_id=-1",
            "/captures?limit=0",
            "/captures?limit=501",
            "/captures/next?after_id=abc",
            "/captures/next?wait_ms=60001",
            "/captures/next?wait_ms=-1",
            "/captures/next?format=bmp",
            "/captures/1?format=webp",
        ):
            assert _get(server, bad)[0] == 400


def test_hotkey_failure_records_error_beeps_and_does_not_save(desktop, tmp_path, capsys):
    api, make = desktop
    backend = make(hotkeys=["alt+s"], capture_dir=tmp_path / "c")
    on_trigger = api.HotkeyListener.call_args.args[1]
    api.covered.return_value = True

    on_trigger(backend.hotkeys[0])
    _wait_for(lambda: backend.capture_store.status()["error_count"] == 1)

    st = backend.capture_store.status()
    assert st["count"] == 0
    assert st["last_error"] == "target_covered"
    api.beep.assert_called_once()
    assert "target_covered" in capsys.readouterr().err


def test_hotkey_conflict_cleans_up_on_startup(desktop, tmp_path):
    api, make = desktop
    api.HotkeyListener.side_effect = RuntimeError("already registered")
    with pytest.raises(RuntimeError, match="already registered"):
        make(capture_indicator="on", hotkeys=["alt+s"], capture_dir=tmp_path / "c")
    api.destroy_window.assert_called_once()


def test_capture_waiters_bounded_and_unblocked_on_close(desktop, tmp_path):
    _, make = desktop
    backend = make(hotkeys=["alt+s"], capture_dir=tmp_path / "c")
    server = BridgeServer(backend, port=0)
    server.start_in_thread()
    results = []

    def wait_one():
        results.append(_get(server, "/captures/next?after_id=0&wait_ms=30000")[0])

    threads = [threading.Thread(target=wait_one, daemon=True) for _ in range(4)]
    for t in threads:
        t.start()
    _wait_for(lambda: server._capture_waiters._value == 0)

    # 5th concurrent waiter gets 503 while /status stays healthy
    code, _, body = _get(server, "/captures/next?after_id=0&wait_ms=1000")
    assert code == 503 and json.loads(body)["reason"] == "capture_wait_busy"
    assert _get(server, "/status")[0] == 200

    # Closing the server immediately wakes all blocked waiters
    started = time.monotonic()
    server.close()
    for t in threads:
        t.join(timeout=2)
        assert not t.is_alive()
    assert time.monotonic() - started < 2.0
    assert all(code == 503 for code in results)
