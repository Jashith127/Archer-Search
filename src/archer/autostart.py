"""Start-with-Windows toggle, stored in the per-user Run registry key (no admin needed).

The entry passes --startup so the launcher knows Windows started it: it then honours the
sign-in delay and the "when Archer starts" choice instead of opening the companion app.

Task Manager and Settings → Apps → Startup switch an entry off without removing it: they mark it
under StartupApproved, and Windows then skips it at sign-in. So "on" needs both keys checked.
"""

import sys
import winreg
from pathlib import Path

_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
_NAME = "Archer"


def _command() -> str:
    scripts = Path(sys.executable).parent
    launcher = scripts / "archerw.exe"
    if launcher.exists():
        return f'"{launcher}" --startup'
    return f'"{scripts / "pythonw.exe"}" -m archer --startup'


def _current() -> str | None:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _KEY) as key:
            return str(winreg.QueryValueEx(key, _NAME)[0])
    except FileNotFoundError:
        return None


def _blocked() -> bool:
    """Whether Windows has the entry switched off (an odd first byte; no value means allowed)."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _APPROVED_KEY) as key:
            value = winreg.QueryValueEx(key, _NAME)[0]
    except FileNotFoundError:
        return False
    return isinstance(value, bytes) and bool(value) and value[0] % 2 == 1


def enabled() -> bool:
    return _current() is not None and not _blocked()


def _delete(path: str) -> None:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, _NAME)
    except FileNotFoundError:
        pass


def _write() -> None:
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _KEY, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, _NAME, 0, winreg.REG_SZ, _command())


def set_enabled(on: bool) -> None:
    if on:
        _write()
        _delete(_APPROVED_KEY)  # turning it on here overrides an earlier "off" in Task Manager
    else:
        _delete(_KEY)


def refresh() -> None:
    """Rewrite an existing entry that points elsewhere or predates --startup. Never adds one,
    and leaves an entry that Windows has switched off as it is."""
    value = _current()
    if value is not None and value != _command():
        _write()
