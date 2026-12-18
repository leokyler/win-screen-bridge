"""Standalone Windows window capture & input HTTP bridge."""

from .server import BridgeServer
from .win32_capture import CaptureBackend, Win32WindowBackend, list_visible_windows

__all__ = [
    "BridgeServer",
    "CaptureBackend",
    "Win32WindowBackend",
    "list_visible_windows",
]
