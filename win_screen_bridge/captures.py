"""Hotkey specification parsing and persistent capture store."""

from __future__ import annotations

from bisect import bisect_right
from datetime import datetime, timezone
from io import BytesIO
import json
import os
from pathlib import Path
import re
import threading
import time
from typing import NamedTuple, Sequence

from PIL import Image

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

_MODIFIER_MAP = {
    "alt": ("alt", MOD_ALT),
    "ctrl": ("ctrl", MOD_CONTROL),
    "control": ("ctrl", MOD_CONTROL),
    "shift": ("shift", MOD_SHIFT),
    "win": ("win", MOD_WIN),
    "super": ("win", MOD_WIN),
    "meta": ("win", MOD_WIN),
}
_MODIFIER_ORDER = ("ctrl", "alt", "shift", "win")

_NAMED_KEYS: dict[str, tuple[str, int]] = {
    "backspace": ("backspace", 0x08),
    "tab": ("tab", 0x09),
    "enter": ("enter", 0x0D),
    "return": ("enter", 0x0D),
    "pause": ("pause", 0x13),
    "space": ("space", 0x20),
    "pageup": ("pageup", 0x21),
    "pgup": ("pageup", 0x21),
    "pagedown": ("pagedown", 0x22),
    "pgdn": ("pagedown", 0x22),
    "end": ("end", 0x23),
    "home": ("home", 0x24),
    "left": ("left", 0x25),
    "up": ("up", 0x26),
    "right": ("right", 0x27),
    "down": ("down", 0x28),
    "printscreen": ("printscreen", 0x2C),
    "prtsc": ("printscreen", 0x2C),
    "insert": ("insert", 0x2D),
    "ins": ("insert", 0x2D),
    "delete": ("delete", 0x2E),
    "del": ("delete", 0x2E),
}
for _i in range(1, 25):
    _NAMED_KEYS[f"f{_i}"] = (f"f{_i}", 0x6F + _i)
for _ch in "abcdefghijklmnopqrstuvwxyz":
    _NAMED_KEYS[_ch] = (_ch, ord(_ch.upper()))
for _digit in "0123456789":
    _NAMED_KEYS[_digit] = (_digit, ord(_digit))

# ESC (0x1B) and F12 (0x7B) are reserved by the emergency stop watcher regardless of modifiers.
_RESERVED_KEYS = {"esc", "escape", "f12"}
_LABEL_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def default_capture_dir() -> Path:
    return Path.home() / ".win-screen-bridge" / "captures"


class HotkeySpec(NamedTuple):
    raw: str
    label: str
    modifiers: int
    vk: int


def parse_hotkey(text: str) -> HotkeySpec:
    """Parse '<combo>[:<label>]', e.g. 'ctrl+shift+s' or 'alt+1:battle'."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Hotkey must not be empty")
    combo_part, sep, label_part = text.partition(":")
    label = label_part.strip() if sep else ""
    if sep and not _LABEL_RE.fullmatch(label):
        raise ValueError(
            f"Invalid hotkey label {label_part!r}; use 1-64 ASCII letters, digits, '.', '_' or '-'"
        )
    tokens = [tok.strip().lower() for tok in combo_part.split("+") if tok.strip()]
    if not tokens:
        raise ValueError(f"Invalid hotkey {text!r}")

    mod_names: set[str] = set()
    mod_mask = 0
    key_tokens: list[str] = []
    for tok in tokens:
        if tok in _MODIFIER_MAP:
            canonical_mod, bit = _MODIFIER_MAP[tok]
            if canonical_mod in mod_names:
                raise ValueError(f"Duplicate modifier {tok!r} in hotkey {text!r}")
            mod_names.add(canonical_mod)
            mod_mask |= bit
        else:
            key_tokens.append(tok)

    if len(key_tokens) != 1:
        raise ValueError(f"Hotkey {text!r} must specify exactly one non-modifier key")
    key_token = key_tokens[0]
    if key_token in _RESERVED_KEYS:
        raise ValueError(
            f"Hotkey {text!r} cannot use reserved emergency-stop key {key_token!r}"
        )
    if key_token not in _NAMED_KEYS:
        raise ValueError(f"Unsupported key {key_token!r} in hotkey {text!r}")
    if not mod_mask:
        raise ValueError(
            f"Hotkey {text!r} must include at least one modifier (ctrl, alt, shift or win)"
        )

    canonical_key, vk = _NAMED_KEYS[key_token]
    ordered_mods = [m for m in _MODIFIER_ORDER if m in mod_names]
    canonical = "+".join([*ordered_mods, canonical_key])
    return HotkeySpec(raw=canonical, label=label, modifiers=mod_mask, vk=vk)


def parse_hotkeys(specs: Sequence[str]) -> tuple[HotkeySpec, ...]:
    parsed: list[HotkeySpec] = []
    seen: dict[tuple[int, int], str] = {}
    for raw in specs:
        spec = parse_hotkey(raw)
        key = (spec.modifiers, spec.vk)
        if key in seen:
            raise ValueError(f"Duplicate hotkey {spec.raw!r}")
        seen[key] = spec.raw
        parsed.append(spec)
    return tuple(parsed)


class CaptureRecord(NamedTuple):
    id: int
    file: str
    captured_at: str
    hotkey: str
    label: str
    width: int
    height: int
    target: str

    def as_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "file": self.file,
            "captured_at": self.captured_at,
            "hotkey": self.hotkey,
            "label": self.label,
            "width": self.width,
            "height": self.height,
            "target": self.target,
        }


class CaptureStore:
    """Append-only persistent capture store (PNG files + index.jsonl)."""

    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory).expanduser().resolve()
        if self.directory.exists() and not self.directory.is_dir():
            raise ValueError(f"Capture path is not a directory: {self.directory}")
        self.directory.mkdir(parents=True, exist_ok=True)
        self._index_path = self.directory / "index.jsonl"
        self._cond = threading.Condition()
        self._closed = False
        self._records: dict[int, CaptureRecord] = {}
        self._ids: list[int] = []
        self._last_id = 0
        self._last_captured_at: str | None = None
        self._last_error: str | None = None
        self._error_count = 0
        self._load_index()

    def _load_index(self) -> None:
        if not self._index_path.exists():
            return
        with self._index_path.open("r", encoding="utf-8") as fh:
            for lineno, line in enumerate(fh, start=1):
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    data = json.loads(stripped)
                    cid = data["id"]
                    filename = data["file"]
                    captured_at = data["captured_at"]
                    hotkey = data.get("hotkey", "")
                    label = data.get("label", "")
                    width = data["width"]
                    height = data["height"]
                    target = data.get("target", "")
                    if (
                        type(cid) is not int
                        or cid <= self._last_id
                        or not isinstance(filename, str)
                        or not filename
                        or Path(filename).name != filename
                        or not isinstance(captured_at, str)
                        or not isinstance(hotkey, str)
                        or not isinstance(label, str)
                        or type(width) is not int
                        or width <= 0
                        or type(height) is not int
                        or height <= 0
                        or not isinstance(target, str)
                    ):
                        raise ValueError("invalid record fields")
                except (ValueError, KeyError, TypeError) as exc:
                    raise ValueError(
                        f"Corrupt capture index {self._index_path} at line {lineno}"
                    ) from exc
                record = CaptureRecord(
                    id=cid,
                    file=filename,
                    captured_at=captured_at,
                    hotkey=hotkey,
                    label=label,
                    width=width,
                    height=height,
                    target=target,
                )
                self._records[cid] = record
                self._ids.append(cid)
                self._last_id = cid
                self._last_captured_at = captured_at

    @property
    def last_id(self) -> int:
        with self._cond:
            return self._last_id

    def save(
        self,
        image: Image.Image,
        *,
        hotkey: str = "",
        label: str = "",
        target: str = "",
    ) -> CaptureRecord:
        if image.mode != "RGB":
            image = image.convert("RGB")
        buf = BytesIO()
        image.save(buf, format="PNG")
        png_bytes = buf.getvalue()
        width, height = image.size

        now_utc = datetime.now(timezone.utc)
        captured_at = now_utc.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        local_stamp = now_utc.astimezone().strftime("%Y%m%d_%H%M%S")
        tag_source = label or hotkey or "capture"
        safe_tag = _SAFE_FILENAME_RE.sub("-", tag_source).strip("-") or "capture"

        with self._cond:
            if self._closed:
                raise RuntimeError("capture_store_closed")
            cid = self._last_id + 1
            filename = f"{cid:06d}_{local_stamp}_{safe_tag}.png"
            final_path = self.directory / filename
            tmp_path = self.directory / f".{filename}.{os.getpid()}.tmp"
            try:
                with tmp_path.open("wb") as fh:
                    fh.write(png_bytes)
                    fh.flush()
                os.replace(tmp_path, final_path)
            except Exception:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise

            record = CaptureRecord(
                id=cid,
                file=filename,
                captured_at=captured_at,
                hotkey=hotkey,
                label=label,
                width=width,
                height=height,
                target=target,
            )
            with self._index_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record.as_dict(), ensure_ascii=False) + "\n")
                fh.flush()

            self._records[cid] = record
            self._ids.append(cid)
            self._last_id = cid
            self._last_captured_at = captured_at
            self._last_error = None
            self._cond.notify_all()
            return record

    def record_error(self, reason: str) -> None:
        with self._cond:
            self._last_error = reason
            self._error_count += 1

    def get_record(self, capture_id: int) -> CaptureRecord | None:
        with self._cond:
            return self._records.get(capture_id)

    def list_records(self, after_id: int = 0, limit: int = 50) -> tuple[list[dict[str, object]], int]:
        with self._cond:
            idx = bisect_right(self._ids, after_id)
            selected = self._ids[idx : idx + limit]
            return [self._records[cid].as_dict() for cid in selected], self._last_id

    def wait_next(
        self,
        after_id: int | None,
        wait_ms: int,
        stop_event: threading.Event | None = None,
    ) -> tuple[CaptureRecord | None, int, bool]:
        """Return (record, missed_count, stopped)."""
        deadline = time.monotonic() + wait_ms / 1000.0
        with self._cond:
            cursor = self._last_id if after_id is None else after_id
            while True:
                if self._closed or (stop_event is not None and stop_event.is_set()):
                    return None, 0, True
                idx = bisect_right(self._ids, cursor)
                if idx < len(self._ids):
                    cid = self._ids[idx]
                    missed = max(0, cid - cursor - 1) if idx == 0 and cursor > 0 else 0
                    return self._records[cid], missed, False
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None, 0, False
                self._cond.wait(timeout=min(remaining, 0.25))

    def read_image(
        self,
        record: CaptureRecord,
        fmt: str = "png",
        quality: int = 85,
    ) -> tuple[bytes, str]:
        path = self.directory / record.file
        raw = path.read_bytes()
        if fmt == "png":
            return raw, "image/png"
        with Image.open(BytesIO(raw)) as img:
            rgb = img.convert("RGB") if img.mode != "RGB" else img
            out = BytesIO()
            rgb.save(out, format="JPEG", quality=quality)
            return out.getvalue(), "image/jpeg"

    def status(self) -> dict[str, object]:
        with self._cond:
            return {
                "directory": str(self.directory),
                "count": len(self._ids),
                "last_id": self._last_id,
                "last_captured_at": self._last_captured_at,
                "last_error": self._last_error,
                "error_count": self._error_count,
            }

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify_all()
