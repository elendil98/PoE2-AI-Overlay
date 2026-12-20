"""Unit tests for hotkey parsing."""

from poe2_overlay.win32.hotkeys import (
    MOD_CONTROL,
    MOD_NOREPEAT,
    MOD_SHIFT,
    VK_MAP,
    parse_hotkey_string,
)


def test_parse_single_function_keys():
    assert parse_hotkey_string("F5") == (MOD_NOREPEAT, VK_MAP["F5"])
    assert parse_hotkey_string("f8") == (MOD_NOREPEAT, VK_MAP["F8"])
    assert parse_hotkey_string("F12") == (MOD_NOREPEAT, VK_MAP["F12"])


def test_parse_combo_hotkeys():
    assert parse_hotkey_string("Ctrl+Shift+E") == (
        MOD_NOREPEAT | MOD_CONTROL | MOD_SHIFT,
        VK_MAP["E"],
    )


def test_parse_invalid_hotkeys():
    assert parse_hotkey_string("") is None
    assert parse_hotkey_string("InvalidKey") is None
    assert parse_hotkey_string("Ctrl+Nope+F5") is None
