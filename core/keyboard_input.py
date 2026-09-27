from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import time
from typing import Protocol

import pyautogui
import pyperclip


class KeyboardInjectionError(RuntimeError):
    """Windows rejected or only partially accepted injected keyboard input."""


class KeyboardBackend(Protocol):
    name: str
    diagnostic: str | None

    def type_text(
        self,
        text: str,
        *,
        interval: float,
    ) -> int | None: ...

    def press_key(self, key: str) -> int | None: ...

    def hotkey(self, keys: list[str]) -> int | None: ...


_KEY_ALIASES = {
    "control": "ctrl",
    "return": "enter",
    "escape": "esc",
    "del": "delete",
    "ins": "insert",
    "pgup": "pageup",
    "pgdn": "pagedown",
    "leftarrow": "left",
    "rightarrow": "right",
    "uparrow": "up",
    "downarrow": "down",
    "windows": "win",
    "super": "win",
}

_VIRTUAL_KEYS = {
    "backspace": 0x08,
    "tab": 0x09,
    "enter": 0x0D,
    "shift": 0x10,
    "ctrl": 0x11,
    "alt": 0x12,
    "pause": 0x13,
    "capslock": 0x14,
    "esc": 0x1B,
    "space": 0x20,
    "pageup": 0x21,
    "pagedown": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "printscreen": 0x2C,
    "insert": 0x2D,
    "delete": 0x2E,
    "lwin": 0x5B,
    "win": 0x5B,
    "rwin": 0x5C,
    "apps": 0x5D,
    "numlock": 0x90,
    "scrolllock": 0x91,
    ";": 0xBA,
    "=": 0xBB,
    ",": 0xBC,
    "-": 0xBD,
    ".": 0xBE,
    "/": 0xBF,
    "`": 0xC0,
    "[": 0xDB,
    "\\": 0xDC,
    "]": 0xDD,
    "'": 0xDE,
    "semicolon": 0xBA,
    "plus": 0xBB,
    "comma": 0xBC,
    "minus": 0xBD,
    "period": 0xBE,
    "slash": 0xBF,
    "backtick": 0xC0,
    "leftbracket": 0xDB,
    "backslash": 0xDC,
    "rightbracket": 0xDD,
    "quote": 0xDE,
}

_EXTENDED_KEYS = {
    0x21,
    0x22,
    0x23,
    0x24,
    0x25,
    0x26,
    0x27,
    0x28,
    0x2C,
    0x2D,
    0x2E,
    0x5B,
    0x5C,
    0x5D,
}


def normalize_key_name(key: str) -> str:
    key = key.strip().lower()
    if not key:
        raise ValueError("key must not be empty.")
    return _KEY_ALIASES.get(key, key)


def virtual_key_for_name(key: str) -> int:
    key = normalize_key_name(key)

    if len(key) == 1:
        char = key.upper()
        if "A" <= char <= "Z" or "0" <= char <= "9":
            return ord(char)

    if key.startswith("f") and key[1:].isdigit():
        number = int(key[1:])
        if 1 <= number <= 24:
            return 0x70 + number - 1

    try:
        return _VIRTUAL_KEYS[key]
    except KeyError as exc:
        raise ValueError(
            f"Unsupported keyboard key: {key}"
        ) from exc


def utf16_code_units(text: str) -> list[int]:
    raw = text.encode("utf-16-le", errors="surrogatepass")
    return [
        int.from_bytes(raw[index:index + 2], "little")
        for index in range(0, len(raw), 2)
    ]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [
        ("mi", _MOUSEINPUT),
        ("ki", _KEYBDINPUT),
        ("hi", _HARDWAREINPUT),
    ]


class _INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [
        ("type", wintypes.DWORD),
        ("u", _INPUTUNION),
    ]


class Win32SendInputKeyboardBackend:
    """Keyboard injection using the Win32 SendInput API."""

    name = "win32_sendinput"
    diagnostic = None

    INPUT_KEYBOARD = 1
    KEYEVENTF_EXTENDEDKEY = 0x0001
    KEYEVENTF_KEYUP = 0x0002
    KEYEVENTF_UNICODE = 0x0004

    def __init__(self) -> None:
        if os.name != "nt":
            raise KeyboardInjectionError(
                "Win32 SendInput is only available on Windows."
            )

        self.user32 = ctypes.WinDLL(
            "user32",
            use_last_error=True,
        )
        self.user32.SendInput.argtypes = [
            wintypes.UINT,
            ctypes.POINTER(_INPUT),
            ctypes.c_int,
        ]
        self.user32.SendInput.restype = wintypes.UINT

    def type_text(
        self,
        text: str,
        *,
        interval: float,
    ) -> int:
        if not text:
            return 0

        total = 0
        for unit in utf16_code_units(text):
            events = [
                self._unicode_event(unit, key_up=False),
                self._unicode_event(unit, key_up=True),
            ]
            try:
                total += self._send(events)
            except KeyboardInjectionError:
                self._best_effort_send(
                    [self._unicode_event(unit, key_up=True)]
                )
                raise
            if interval:
                time.sleep(interval)
        return total

    def press_key(self, key: str) -> int:
        virtual_key = virtual_key_for_name(key)
        events = [
            self._key_event(virtual_key, key_up=False),
            self._key_event(virtual_key, key_up=True),
        ]
        try:
            return self._send(events)
        except KeyboardInjectionError:
            self._best_effort_send(
                [self._key_event(virtual_key, key_up=True)]
            )
            raise

    def hotkey(self, keys: list[str]) -> int:
        virtual_keys = [
            virtual_key_for_name(key)
            for key in keys
        ]
        if not virtual_keys:
            raise ValueError("hotkey requires at least one key.")

        events = [
            self._key_event(vk, key_up=False)
            for vk in virtual_keys
        ]
        events.extend(
            self._key_event(vk, key_up=True)
            for vk in reversed(virtual_keys)
        )

        try:
            return self._send(events)
        except KeyboardInjectionError:
            self._best_effort_send(
                [
                    self._key_event(vk, key_up=True)
                    for vk in reversed(virtual_keys)
                ]
            )
            raise

    def _send(self, events: list[_INPUT]) -> int:
        if not events:
            return 0

        event_array = (_INPUT * len(events))(*events)
        ctypes.set_last_error(0)
        sent = int(
            self.user32.SendInput(
                len(events),
                event_array,
                ctypes.sizeof(_INPUT),
            )
        )
        if sent != len(events):
            error = ctypes.get_last_error()
            detail = (
                f" WinError {error}."
                if error
                else ""
            )
            raise KeyboardInjectionError(
                "SendInput accepted "
                f"{sent}/{len(events)} keyboard events."
                f"{detail} Windows can reject injected input across "
                "UIPI integrity or desktop/session boundaries."
            )
        return sent

    def _best_effort_send(
        self,
        events: list[_INPUT],
    ) -> None:
        if not events:
            return
        try:
            event_array = (_INPUT * len(events))(*events)
            self.user32.SendInput(
                len(events),
                event_array,
                ctypes.sizeof(_INPUT),
            )
        except Exception:
            pass

    def _key_event(
        self,
        virtual_key: int,
        *,
        key_up: bool,
    ) -> _INPUT:
        flags = 0
        if virtual_key in _EXTENDED_KEYS:
            flags |= self.KEYEVENTF_EXTENDEDKEY
        if key_up:
            flags |= self.KEYEVENTF_KEYUP

        item = _INPUT()
        item.type = self.INPUT_KEYBOARD
        item.ki = _KEYBDINPUT(
            wVk=virtual_key,
            wScan=0,
            dwFlags=flags,
            time=0,
            dwExtraInfo=0,
        )
        return item

    def _unicode_event(
        self,
        code_unit: int,
        *,
        key_up: bool,
    ) -> _INPUT:
        flags = self.KEYEVENTF_UNICODE
        if key_up:
            flags |= self.KEYEVENTF_KEYUP

        item = _INPUT()
        item.type = self.INPUT_KEYBOARD
        item.ki = _KEYBDINPUT(
            wVk=0,
            wScan=code_unit,
            dwFlags=flags,
            time=0,
            dwExtraInfo=0,
        )
        return item


class PyAutoGUIKeyboardBackend:
    """Compatibility fallback when native SendInput cannot be initialized."""

    name = "pyautogui_fallback"

    def __init__(
        self,
        *,
        diagnostic: str | None = None,
    ) -> None:
        self.diagnostic = diagnostic

    def type_text(
        self,
        text: str,
        *,
        interval: float,
    ) -> None:
        if not text:
            return None

        old_clipboard: str | None
        try:
            old_clipboard = pyperclip.paste()
        except Exception:
            old_clipboard = None

        try:
            pyperclip.copy(text)
            pyautogui.hotkey("ctrl", "v")
            if interval:
                time.sleep(interval)
        finally:
            if old_clipboard is not None:
                try:
                    pyperclip.copy(old_clipboard)
                except Exception:
                    pass
        return None

    def press_key(self, key: str) -> None:
        pyautogui.press(normalize_key_name(key))
        return None

    def hotkey(self, keys: list[str]) -> None:
        normalized = [
            normalize_key_name(key)
            for key in keys
        ]
        pyautogui.hotkey(*normalized)
        return None


def create_keyboard_backend() -> KeyboardBackend:
    if os.name == "nt":
        try:
            return Win32SendInputKeyboardBackend()
        except Exception as exc:
            return PyAutoGUIKeyboardBackend(
                diagnostic=(
                    "native initialization failed: "
                    f"{type(exc).__name__}: {exc}"
                )
            )

    return PyAutoGUIKeyboardBackend(
        diagnostic="native SendInput unavailable on non-Windows host"
    )
