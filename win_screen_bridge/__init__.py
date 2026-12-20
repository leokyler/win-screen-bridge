"""Standalone Windows window capture & input HTTP bridge."""

from .captures import CaptureRecord, CaptureStore, default_capture_dir
from .hotkeys import HotkeySpec, parse_hotkey, parse_hotkeys
from .server import BridgeServer
from .win32_capture import CaptureBackend, Win32WindowBackend, list_visible_windows

__all__ = [
    "BridgeServer",
    "CaptureBackend",
    "CaptureRecord",
    "CaptureStore",
    "HotkeySpec",
    "Win32WindowBackend",
    "default_capture_dir",
    "list_visible_windows",
    "parse_hotkey",
    "parse_hotkeys",
]
