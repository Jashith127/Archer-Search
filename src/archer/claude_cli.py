"""Claude through the person's own Claude plan, by running the installed Claude Code CLI.

Anthropic lets people sign in to the unmodified `claude` binary with their own subscription, and
`claude -p` usage draws from that plan's limits (code.claude.com/docs/en/legal-and-compliance,
support.claude.com/en/articles/15036540). Archer never handles a Claude login itself: it runs
`claude -p` as the person, with no tools, no settings, no MCP servers and no saved session, and
reads the answer from its stream-json output.

API-key variables are removed from the child's environment, so a key set for other tools can't
quietly switch these answers to API billing.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from archer.config import DATA_DIR

MODELS = ("haiku", "sonnet", "opus")
DEFAULT_MODEL = "haiku"  # quickest, and the lightest on the plan's limits
INSTALL_URL = "https://code.claude.com/docs/en/quickstart"
# Variables that would make the CLI bill an API key or another endpoint instead of the plan.
STRIP_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK",
             "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
WORKDIR = DATA_DIR / "claude-cli"  # an empty folder, so no project instructions are picked up

_status: tuple[float, dict] | None = None


class CLIError(Exception):
    pass


def executable() -> str:
    """The installed `claude` program, or "" when it isn't installed."""
    found = shutil.which("claude")
    candidates = [found] if found else []
    home = Path.home()
    candidates += [str(home / ".local" / "bin" / "claude.exe"), str(home / ".local" / "bin" / "claude")]
    if sys.platform == "win32" and os.environ.get("APPDATA"):
        candidates.append(str(Path(os.environ["APPDATA"]) / "npm" / "claude.cmd"))
    for path in candidates:
        if path and Path(path).is_file():
            return path
    return ""


def command(path: str, *args: str) -> list[str]:
    # A .cmd shim (npm installs) needs cmd.exe; the native installer gives a real .exe.
    if path.lower().endswith((".cmd", ".bat")):
        return ["cmd.exe", "/d", "/c", path, *args]
    return [path, *args]


def environment() -> dict:
    env = {k: v for k, v in os.environ.items() if k.upper() not in STRIP_ENV}
    env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
    return env


def status(force: bool = False, quick: bool = False) -> dict:
    """Installed, signed in, and with which account. Cached briefly: it runs a process.
    `quick` never starts one: without a recent check, signed_in is None (unknown)."""
    global _status
    if not force and _status and time.time() - _status[0] < (600 if quick else 20):
        return _status[1]
    if quick:
        return {"installed": bool(executable()), "signed_in": None, "method": "", "email": "", "plan": "",
                "install_url": INSTALL_URL, "models": list(MODELS), "default_model": DEFAULT_MODEL}
    path = executable()
    result = {"installed": bool(path), "signed_in": False, "method": "", "email": "", "plan": "",
              "install_url": INSTALL_URL, "models": list(MODELS), "default_model": DEFAULT_MODEL}
    if path:
        try:
            done = subprocess.run(command(path, "auth", "status", "--json"), capture_output=True, text=True,
                                  timeout=20, env=environment(), creationflags=NO_WINDOW, encoding="utf-8", errors="replace")
            info = json.loads(done.stdout or "{}")
            method = str(info.get("authMethod") or "")
            account = info.get("account") if isinstance(info.get("account"), dict) else {}
            result.update(signed_in=bool(info.get("loggedIn")), method=method,
                          email=str(info.get("email") or account.get("email") or ""),
                          plan=str(info.get("subscriptionType") or account.get("subscriptionType") or info.get("plan") or ""))
            # Signed in with a Console API key means API billing, not the plan.
            if method and "api" in method.lower() and "key" in method.lower():
                result["api_billing"] = True
        except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
            result["error"] = "Claude Code didn't answer. Open a terminal and run `claude` once."
    _status = (time.time(), result)
    return result


def sign_in() -> None:
    """Open a terminal running `claude auth login`; it opens the browser for the Claude sign-in."""
    path = executable()
    if not path:
        raise CLIError("Install Claude Code first.")
    global _status
    _status = None
    flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    subprocess.Popen(command(path, "auth", "login"), env=environment(), creationflags=flags,
                     cwd=str(Path.home()))


def sign_out() -> None:
    path = executable()
    global _status
    _status = None
    if path:
        subprocess.run(command(path, "auth", "logout"), capture_output=True, timeout=20, env=environment(),
                       creationflags=NO_WINDOW)


async def stream(system: str, prompt: str, model: str, timeout: float):
    """Run one `claude -p` turn; yields (text, usage, finish) like ai_provider's streams."""
    path = executable()
    if not path:
        raise CLIError("Claude Code isn't installed. Install it, or use an API key, in Archer's settings (AI).")
    WORKDIR.mkdir(parents=True, exist_ok=True)
    # The system prompt goes through a file: Windows caps a command line at 32,767 characters.
    handle = tempfile.NamedTemporaryFile("w", suffix=".txt", dir=WORKDIR, delete=False, encoding="utf-8")
    try:
        handle.write(system)
        handle.close()
        args = command(path, "-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages",
                       "--model", model or DEFAULT_MODEL, "--system-prompt-file", handle.name, "--tools", "",
                       "--no-session-persistence", "--setting-sources", "", "--strict-mcp-config",
                       "--disable-slash-commands")
        process = await asyncio.create_subprocess_exec(*args, cwd=str(WORKDIR), env=environment(),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            creationflags=NO_WINDOW, limit=4 * 1024 * 1024)
        try:
            process.stdin.write(prompt.encode("utf-8"))
            await process.stdin.drain()
            process.stdin.close()
            deadline = time.monotonic() + timeout
            streamed = False
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise CLIError("Claude took too long to answer. Try again.")
                line = await asyncio.wait_for(process.stdout.readline(), remaining)
                if not line:
                    break
                for text, usage, finish in parse_line(line, streamed):
                    streamed = streamed or bool(text)
                    yield text, usage, finish
                    if finish:
                        return
            raise CLIError("Claude Code stopped without an answer. Run `claude` in a terminal to check it.")
        except asyncio.TimeoutError as exc:
            raise CLIError("Claude took too long to answer. Try again.") from exc
        finally:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                await process.wait()
    finally:
        try:
            os.unlink(handle.name)
        except OSError:
            pass


def parse_line(line: bytes | str, streamed: bool):
    """One stream-json line into (text, usage, finish) tuples."""
    try:
        event = json.loads(line)
    except ValueError:
        return []
    if not isinstance(event, dict):
        return []
    kind = event.get("type")
    if kind == "stream_event":
        inner = event.get("event") or {}
        delta = inner.get("delta") or {}
        if inner.get("type") == "content_block_delta" and delta.get("type") == "text_delta":
            return [(delta.get("text", ""), None, None)]
        return []
    if kind == "result":
        if event.get("is_error"):
            raise CLIError(explain(str(event.get("result") or "")))
        usage = event.get("usage") or {}
        read = usage.get("cache_read_input_tokens") or 0
        tokens = {"prompt_tokens": (usage.get("input_tokens") or 0) + read + (usage.get("cache_creation_input_tokens") or 0),
                  "completion_tokens": usage.get("output_tokens") or 0, "prompt_tokens_details": {"cached_tokens": read}}
        stop = event.get("stop_reason")
        finish = "length" if stop == "max_tokens" else "stop"
        # Without partial messages (an older CLI) the whole answer arrives here.
        text = "" if streamed else str(event.get("result") or "")
        return [(text, tokens, finish)]
    return []


def explain(message: str) -> str:
    lowered = message.lower()
    if "authenticate" in lowered or "login" in lowered or "oauth" in lowered or "log in" in lowered:
        return "Claude Code isn't signed in. Choose Sign in under Claude in Archer's settings (AI)."
    if "limit" in lowered or "usage" in lowered:
        return "Your Claude plan's usage limit is reached for now. It resets later; an API key works meanwhile."
    return "Claude Code couldn't answer: " + message[:160]
