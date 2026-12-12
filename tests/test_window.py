"""The companion window: ArcherWindow (WebView2) first, a Chromium --app window next, the default
browser last; its size and place kept in Archer's data folder; Quit closes it over its pipe."""
import sys

import pytest

from archer import config, window


@pytest.fixture
def spawned(monkeypatch):
    """Every process the launcher would start, instead of starting it."""
    calls = []
    monkeypatch.setattr(window.subprocess, "Popen", lambda argv, **kw: calls.append(argv))
    return calls


@pytest.fixture
def opened(monkeypatch):
    calls = []
    monkeypatch.setattr(window.webbrowser, "open", lambda url: calls.append(url))
    return calls


@pytest.fixture
def chromium(monkeypatch, tmp_path):
    """One browser that exists, and no others."""
    browser = tmp_path / "chrome.exe"
    browser.write_bytes(b"")
    monkeypatch.setattr(window, "_candidates", lambda: [tmp_path / "missing.exe", browser])
    return browser


@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setattr(window.sys, "platform", "win32")


def test_state_lives_in_the_data_folder(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    assert window.state_file() == tmp_path / "window.json"
    assert window.webview_data() == tmp_path / "webview2"


def test_host_exe_prefers_the_installed_copy(monkeypatch, tmp_path):
    installed = tmp_path / "bin" / "ArcherWindow.exe"
    built = tmp_path / "window" / "dist" / "ArcherWindow.exe"
    monkeypatch.setattr(config, "ROOT", tmp_path)
    assert window.host_exe() is None
    built.parent.mkdir(parents=True)
    built.write_bytes(b"")
    assert window.host_exe() == built
    installed.parent.mkdir(parents=True)
    installed.write_bytes(b"")
    assert window.host_exe() == installed


def test_window_host_is_used_when_webview2_is_there(monkeypatch, windows, spawned, opened, tmp_path):
    exe = tmp_path / "ArcherWindow.exe"
    exe.write_bytes(b"")
    monkeypatch.setattr(window, "host_exe", lambda: exe)
    monkeypatch.setattr(window, "webview2_installed", lambda: True)
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    window.open_app("http://archer.localhost:4747/app#browser")
    assert len(spawned) == 1
    argv = spawned[0]
    assert argv[:2] == [str(exe), "http://archer.localhost:4747/app#browser"]
    assert argv[argv.index("--state") + 1] == str(tmp_path / "window.json")
    assert argv[argv.index("--webview-data") + 1] == str(tmp_path / "webview2")
    # A pinned taskbar button relaunches through Archer's launcher, not the bare window host.
    assert argv[argv.index("--relaunch") + 1] == window.relaunch_command()
    # Where to wait when Archer stops answering (a restart), instead of an error page.
    assert argv[argv.index("--splash") + 1] == window.SPLASH.as_uri()
    assert not opened


def test_relaunch_goes_through_the_launcher(monkeypatch, tmp_path):
    (tmp_path / "archerw.exe").write_bytes(b"")
    monkeypatch.setattr(window.sys, "executable", str(tmp_path / "pythonw.exe"))
    assert window.relaunch_command() == f'"{tmp_path / "archerw.exe"}"'
    (tmp_path / "archerw.exe").unlink()
    assert window.relaunch_command() == f'"{tmp_path / "pythonw.exe"}" -m archer'


def test_browser_window_stands_in_without_webview2(monkeypatch, windows, spawned, opened, chromium, tmp_path):
    exe = tmp_path / "ArcherWindow.exe"
    exe.write_bytes(b"")
    monkeypatch.setattr(window, "host_exe", lambda: exe)
    monkeypatch.setattr(window, "webview2_installed", lambda: False)
    window.open_app("http://archer.localhost:4747/app/welcome")
    assert len(spawned) == 1
    argv = spawned[0]
    assert argv[0] == str(chromium)
    assert argv[1] == "--app=http://archer.localhost:4747/app/welcome"
    # A profile of its own: the person's browser keeps its windows, sign-ins and history.
    assert any(arg.startswith("--user-data-dir=") and len(arg) > len("--user-data-dir=") for arg in argv)
    assert "--window-size=1120,820" in argv
    assert not opened


def test_default_browser_lasts(monkeypatch, windows, spawned, opened):
    monkeypatch.setattr(window, "host_exe", lambda: None)
    monkeypatch.setattr(window, "_candidates", lambda: [])
    window.open_app("http://archer.localhost:4747/app")
    assert spawned == []
    assert opened == ["http://archer.localhost:4747/app"]


def test_a_broken_spawn_falls_through(monkeypatch, windows, opened, chromium):
    def boom(argv, **kw):
        raise OSError("not that")

    monkeypatch.setattr(window, "host_exe", lambda: None)
    monkeypatch.setattr(window.subprocess, "Popen", boom)
    window.open_app("http://archer.localhost:4747/app")
    assert opened == ["http://archer.localhost:4747/app"]


def test_close_without_a_window_is_quiet():
    """Quit with no window open: nothing to close, and nothing raised."""
    assert window.close_window(1) is False


@pytest.mark.skipif(sys.platform != "win32", reason="named pipes are a Windows thing here")
def test_close_reaches_the_window_over_its_pipe():
    import threading
    received = []

    def serve():
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateNamedPipeW.restype = wintypes.HANDLE
        handle = k32.CreateNamedPipeW(window.pipe_name(1), 1, 0, 1, 512, 512, 0, None)  # inbound
        k32.ConnectNamedPipe(handle, None)
        buf = ctypes.create_string_buffer(64)
        read = wintypes.DWORD()
        k32.ReadFile(handle, buf, 64, ctypes.byref(read), None)
        received.append(buf.raw[: read.value].decode())
        k32.CloseHandle(handle)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    for _ in range(50):  # the server end takes a moment to appear
        if window.close_window(1):
            break
        thread.join(0.02)
    thread.join(2)
    assert received == ["close\n"]


def test_webview2_probe_answers():
    """Present or absent, the probe answers a bool and never raises."""
    assert isinstance(window.webview2_installed(), bool)
