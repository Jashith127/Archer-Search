"""Start-with-Windows toggle, against throwaway registry keys (never the real Run key)."""

import sys
import uuid

import pytest

if sys.platform != "win32":
    pytest.skip("Windows registry", allow_module_level=True)

import winreg

from archer import autostart

SWITCHED_OFF = bytes([3]) + bytes(11)
SWITCHED_ON = bytes([2]) + bytes(11)


@pytest.fixture(autouse=True)
def keys(monkeypatch):
    root = rf"Software\ArcherTest-{uuid.uuid4().hex}"
    paths = [rf"{root}\Run", rf"{root}\Approved"]
    for path in paths:
        winreg.CreateKey(winreg.HKEY_CURRENT_USER, path).Close()
    monkeypatch.setattr(autostart, "_KEY", paths[0])
    monkeypatch.setattr(autostart, "_APPROVED_KEY", paths[1])
    yield
    for path in [*paths, root]:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)


def _approve(data: bytes) -> None:
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, autostart._APPROVED_KEY, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, "Archer", 0, winreg.REG_BINARY, data)


def test_switched_off_in_windows_reads_as_off():
    autostart.set_enabled(True)
    assert autostart.enabled()
    _approve(SWITCHED_OFF)
    assert not autostart.enabled()
    _approve(SWITCHED_ON)
    assert autostart.enabled()


def test_turning_on_clears_the_windows_switch_off():
    autostart.set_enabled(True)
    _approve(SWITCHED_OFF)
    autostart.set_enabled(True)
    assert autostart.enabled()
    assert not autostart._blocked()


def test_refresh_keeps_a_switched_off_entry_off():
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, autostart._KEY, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, "Archer", 0, winreg.REG_SZ, "old.exe")
    _approve(SWITCHED_OFF)
    autostart.refresh()
    assert autostart._current() == autostart._command()
    assert not autostart.enabled()


def test_turning_off_removes_the_entry():
    autostart.set_enabled(True)
    autostart.set_enabled(False)
    autostart.set_enabled(False)  # already gone
    assert autostart._current() is None
    assert not autostart.enabled()
