"""Hotkey specification parsing and Win32 modifier/virtual-key mappings."""

from __future__ import annotations

import re
from typing import NamedTuple, Sequence

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008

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


class HotkeySpec(NamedTuple):
    combo: str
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
    return HotkeySpec(combo=canonical, label=label, modifiers=mod_mask, vk=vk)


def parse_hotkeys(specs: Sequence[str]) -> tuple[HotkeySpec, ...]:
    parsed: list[HotkeySpec] = []
    seen: dict[tuple[int, int], str] = {}
    for raw in specs:
        spec = parse_hotkey(raw)
        key = (spec.modifiers, spec.vk)
        if key in seen:
            raise ValueError(f"Duplicate hotkey {spec.combo!r}")
        seen[key] = spec.combo
        parsed.append(spec)
    return tuple(parsed)
