"""Archer's companion window.

The page opens in `ArcherWindow.exe` (built from `window/src/Window.cs` by `window/build.ps1`), a
small WinForms host that renders it with WebView2, the Edge engine that ships with Windows. The
window belongs to that process, so it has Archer's own taskbar button, icon and Alt-Tab entry,
apart from any browser; a pinned button relaunches through `archerw.exe`. It keeps its size, place
and maximised state in `data/window.json`, and one window serves every launch: a later one hands
its page over a named pipe (`ArcherCompanionWindow-<port>`), which is also how Quit closes it.

Without that exe, or without the WebView2 runtime, a Chromium `--app` window stands in (its own
throwaway profile, so it leaves the person's browser alone). Without a Chromium browser too, the
page opens in the default browser.

The search page is not a companion page: `__main__` sends `settings.base_url` to the real browser,
and only the setup app and the settings app come through here.
"""
import os
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path

# The runtime installs per machine or per user; on 64-bit Windows the per-machine entry sits under
# WOW6432Node. "0.0.0.0" means present but broken.
_RUNTIME_GUID = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
_RUNTIME_KEYS = (
    rf"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{_RUNTIME_GUID}",
    rf"SOFTWARE\Microsoft\EdgeUpdate\Clients\{_RUNTIME_GUID}",
)
SPLASH = Path(__file__).with_name("static") / "splash.html"


def webview2_installed() -> bool:
    """Whether the WebView2 runtime is on this machine, read from where its updater records it."""
    if sys.platform != "win32":
        return False
    import winreg
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for key_path in _RUNTIME_KEYS:
            try:
                with winreg.OpenKey(hive, key_path) as key:
                    version = winreg.QueryValueEx(key, "pv")[0]
            except OSError:
                continue
            if version and version != "0.0.0.0":
                return True
    return False


def host_exe() -> Path | None:
    """The window host: installed next to Archer (`bin/`), or built in this checkout."""
    from archer.config import ROOT
    for candidate in (ROOT / "bin" / "ArcherWindow.exe", ROOT / "window" / "dist" / "ArcherWindow.exe"):
        if candidate.is_file():
            return candidate
    return None


def state_file() -> Path:
    """Where the host keeps its size and place: Archer's own data folder, never the registry."""
    from archer.config import DATA_DIR
    return DATA_DIR / "window.json"


def webview_data() -> Path:
    """WebView2's profile folder for the window (cookies and cache of Archer's own pages)."""
    from archer.config import DATA_DIR
    return DATA_DIR / "webview2"


def relaunch_command() -> str:
    """What a pinned taskbar button runs: Archer's launcher, which opens (or focuses) this window."""
    launcher = Path(sys.executable).parent / "archerw.exe"
    if launcher.is_file():
        return f'"{launcher}"'
    return f'"{sys.executable}" -m archer'


def pipe_name(port: int) -> str:
    return rf"\\.\pipe\ArcherCompanionWindow-{port}"


def close_window(port: int) -> bool:
    """Ask the open window for this Archer address to close; False when there is none."""
    if sys.platform != "win32":
        return False
    try:
        with open(pipe_name(port), "w", encoding="utf-8", newline="") as pipe:
            pipe.write("close\n")
    except OSError:
        return False
    return True


def _candidates() -> list[Path]:
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    programs = [Path(os.environ.get(name, "")) for name in ("PROGRAMFILES", "PROGRAMFILES(X86)")]
    paths = [base / "imput" / "Helium" / "Application" / "chrome.exe" for base in [*programs, local]]
    paths += [base / "Microsoft" / "Edge" / "Application" / "msedge.exe" for base in programs]
    paths += [base / "Google" / "Chrome" / "Application" / "chrome.exe" for base in [*programs, local]]
    for name in ("helium", "msedge", "chrome", "chromium"):
        found = shutil.which(name)
        if found:
            paths.append(Path(found))
    return paths


def _spawn(argv: list[str]) -> bool:
    try:
        subprocess.Popen(argv, close_fds=True, creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
    except OSError:
        return False
    return True


def open_app(url: str, size: tuple[int, int] = (1120, 820)) -> None:
    if sys.platform == "win32":
        exe = host_exe()
        if exe and webview2_installed():
            argv = [str(exe), url, "--state", str(state_file()), "--webview-data", str(webview_data()),
                    "--relaunch", relaunch_command()]
            if SPLASH.is_file():
                argv += ["--splash", SPLASH.as_uri()]
            if _spawn(argv):
                return
        profile = Path(os.environ.get("TEMP", "")) / "Archer-companion"
        for path in _candidates():
            if path.is_file() and _spawn([str(path), f"--app={url}", f"--window-size={size[0]},{size[1]}",
                                          f"--user-data-dir={profile}", "--no-first-run",
                                          "--no-default-browser-check"]):
                return
    webbrowser.open(url)
