"""Traduit les événements du viewer en souris et clavier sur cet ordinateur.

Ne jamais journaliser un événement : il contient les frappes.
"""

from __future__ import annotations

import logging
import math
import re
import threading

from pynput.keyboard import Key, KeyCode
from pynput.mouse import Button

log = logging.getLogger("visavis")

_CODE_RE = re.compile(r"[A-Za-z0-9]{0,32}")
_MODIFIERS = {"shift", "shift_r", "alt", "alt_r", "alt_gr", "ctrl", "ctrl_r", "cmd", "cmd_r"}

CODE_TO_KEY = {
    "Enter": Key.enter,
    "NumpadEnter": Key.enter,
    "Backspace": Key.backspace,
    "Tab": Key.tab,
    "Escape": Key.esc,
    "Space": Key.space,
    "ArrowUp": Key.up,
    "ArrowDown": Key.down,
    "ArrowLeft": Key.left,
    "ArrowRight": Key.right,
    "Delete": Key.delete,
    "Home": Key.home,
    "End": Key.end,
    "PageUp": Key.page_up,
    "PageDown": Key.page_down,
    "Insert": Key.insert,
    "ShiftLeft": Key.shift,
    "ShiftRight": Key.shift_r,
    "ControlLeft": Key.ctrl,
    "ControlRight": Key.ctrl_r,
    "AltLeft": Key.alt,
    "AltRight": Key.alt_r,
    "MetaLeft": Key.cmd,
    "MetaRight": Key.cmd_r,
    "CapsLock": Key.caps_lock,
    "ContextMenu": Key.menu,
    "Pause": Key.pause,
    "PrintScreen": Key.print_screen,
    "NumLock": Key.num_lock,
    "ScrollLock": Key.scroll_lock,
}
for _index in range(1, 13):
    CODE_TO_KEY[f"F{_index}"] = getattr(Key, f"f{_index}")

BUTTONS = {"left": Button.left, "right": Button.right, "middle": Button.middle}


def _clamp01(value: object) -> float | None:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return max(0.0, min(1.0, number))


def _clamp_step(value: object) -> int:
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0
    return max(-3, min(3, number))


def sanitize_input(event: object) -> dict | None:
    if not isinstance(event, dict):
        return None
    kind = event.get("t")
    if kind == "release":
        return {"t": "release"}
    if kind in {"move", "down", "up", "wheel"}:
        x = _clamp01(event.get("x"))
        y = _clamp01(event.get("y"))
        if x is None or y is None:
            return None
        if kind == "move":
            return {"t": "move", "x": x, "y": y}
        if kind == "wheel":
            return {"t": "wheel", "x": x, "y": y, "dx": _clamp_step(event.get("dx")), "dy": _clamp_step(event.get("dy"))}
        button = event.get("b")
        if button not in BUTTONS:
            return None
        return {"t": kind, "b": button, "x": x, "y": y}
    if kind != "key":
        return None
    if event.get("a") not in {"down", "up"}:
        return None
    key = event.get("key")
    code = event.get("code")
    if not isinstance(key, str) or not isinstance(code, str):
        return None
    if len(key) > 8 or not _CODE_RE.fullmatch(code):
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in key):
        return None
    return {
        "t": "key",
        "a": event["a"],
        "key": key,
        "code": code,
        "ctrl": bool(event.get("ctrl")),
        "alt": bool(event.get("alt")),
        "meta": bool(event.get("meta")),
        "shift": bool(event.get("shift")),
        "repeat": bool(event.get("repeat")),
    }


def _token_id(token: object) -> str:
    if isinstance(token, tuple):
        return repr(token)
    name = getattr(token, "name", None)
    if name:
        return f"key:{name}"
    char = getattr(token, "char", None)
    if char is not None:
        return f"char:{char}"
    return f"id:{id(token)}"


class Injector:
    def __init__(self, mouse=None, keyboard=None, char_token=None) -> None:
        if mouse is None or keyboard is None:
            from pynput.keyboard import Controller as Keyboard
            from pynput.mouse import Controller as Mouse

            mouse = mouse or Mouse()
            keyboard = keyboard or Keyboard()
        self.mouse = mouse
        self.keyboard = keyboard
        self._char_token = char_token or KeyCode.from_char
        self._lock = threading.Lock()
        self._held: dict[str, object] = {}
        self._buttons: set = set()
        self.left = 0
        self.top = 0
        self.width = 1
        self.height = 1

    def set_geometry(self, left: int, top: int, width: int, height: int) -> None:
        with self._lock:
            self.left = int(left)
            self.top = int(top)
            self.width = max(1, int(width))
            self.height = max(1, int(height))

    def handle(self, event: dict) -> None:
        try:
            with self._lock:
                self._dispatch(event)
        except Exception:
            log.debug("entrée ignorée", exc_info=True)

    def release_all(self) -> None:
        with self._lock:
            for button in list(self._buttons):
                try:
                    self.mouse.release(button)
                except Exception:
                    pass
            self._buttons.clear()
            for token in list(self._held.values()):
                try:
                    self.keyboard.release(token)
                except Exception:
                    pass
            self._held.clear()

    def _point(self, nx: float, ny: float) -> tuple[int, int]:
        x = self.left + int(round(nx * (self.width - 1)))
        y = self.top + int(round(ny * (self.height - 1)))
        return x, y

    def _dispatch(self, event: dict) -> None:
        kind = event["t"]
        if kind == "release":
            self._release_unlocked()
            return
        if kind == "move":
            self.mouse.position = self._point(event["x"], event["y"])
            return
        if kind in {"down", "up"}:
            self.mouse.position = self._point(event["x"], event["y"])
            button = BUTTONS[event["b"]]
            if kind == "down":
                if button in self._buttons:
                    return
                self.mouse.press(button)
                self._buttons.add(button)
            elif button in self._buttons:
                self.mouse.release(button)
                self._buttons.discard(button)
            return
        if kind == "wheel":
            self.mouse.position = self._point(event["x"], event["y"])
            self.mouse.scroll(event["dx"], event["dy"])
            return
        if kind == "key":
            self._key(event)

    def _release_unlocked(self) -> None:
        for button in list(self._buttons):
            try:
                self.mouse.release(button)
            except Exception:
                pass
        self._buttons.clear()
        for token in list(self._held.values()):
            try:
                self.keyboard.release(token)
            except Exception:
                pass
        self._held.clear()

    def _key(self, event: dict) -> None:
        down = event["a"] == "down"
        key = event["key"]
        code = event["code"]
        if key in {"Dead", "Process", "Unidentified"}:
            return
        printable = len(key) == 1
        shortcut = bool(event["meta"] or (event["ctrl"] and not event["alt"]))
        if printable and not shortcut:
            if down:
                self._tap_char(key)
            return
        special = CODE_TO_KEY.get(code)
        if special is not None:
            self._set_held(special, down)
            return
        if shortcut and printable and key.isascii():
            char = key.lower() if key.isalpha() else key
            try:
                token = self._char_token(char)
            except Exception:
                return
            self._set_held(token, down)

    def _set_held(self, token: object, down: bool) -> None:
        ident = _token_id(token)
        if down:
            if ident in self._held:
                return
            self.keyboard.press(token)
            self._held[ident] = token
            return
        previous = self._held.pop(ident, None)
        if previous is not None:
            self.keyboard.release(previous)

    def _tap_char(self, char: str) -> None:
        try:
            token = self._char_token(char)
        except Exception:
            return
        suspended: list[tuple[str, object]] = []
        try:
            for ident, held in list(self._held.items()):
                if getattr(held, "name", None) in _MODIFIERS:
                    self.keyboard.release(held)
                    suspended.append((ident, held))
            for ident, _held in suspended:
                self._held.pop(ident, None)
            self.keyboard.press(token)
            self.keyboard.release(token)
        finally:
            for ident, held in suspended:
                try:
                    self.keyboard.press(held)
                    self._held[ident] = held
                except Exception:
                    pass
