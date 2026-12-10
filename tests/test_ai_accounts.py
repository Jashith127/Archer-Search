"""ChatGPT and Claude through the person's own plan, and Gemini with a key. Everything is mocked:
no sign-in page opens, no Claude Code process starts, and nothing reaches OpenAI or Google."""
import asyncio
import base64
import json
import time

import httpx
import pytest

from archer import chatgpt_auth, claude_cli
from archer.ai_budget import Budget
from archer.ai_provider import ACCOUNTS, Provider, auth_mode, readiness, resolve
from archer.config import Settings
from archer.settings_service import SettingsService


def ai(**values):
    return Settings(_env_file=None, **values)


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def account_file(tmp_path, monkeypatch):
    path = tmp_path / "chatgpt-account.json"
    monkeypatch.setattr(chatgpt_auth, "PATH", path)
    return path


def jwt(claims):
    part = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    return f"e30.{part}.sig"


def signed_in(path, scopes=("openid", "email", chatgpt_auth.PLAN_SCOPE), expires_in=3600, models=("gpt-6-luna", "gpt-6-sol")):
    path.write_text(json.dumps({"host_id": "urn:uuid:x", "client_id": "oaiapp_1", "access_token": "at", "refresh_token": "rt",
                                "expires_at": time.time() + expires_in, "scopes": list(scopes), "email": "me@example.com",
                                "models": [{"slug": m, "display_name": m} for m in models]}))


# ------------------------------------------------------------------ auth mode

def test_auth_mode_keeps_existing_keys_and_defaults_to_the_plan():
    assert auth_mode(ai(), "openai") == "account"
    assert auth_mode(ai(openai_api_key="sk"), "openai") == "key"  # existing key setups keep working
    assert auth_mode(ai(openai_api_key="sk", openai_auth="account"), "openai") == "account"
    assert auth_mode(ai(anthropic_auth="key"), "anthropic") == "key"
    assert auth_mode(ai(), "deepseek") == "key"


def test_resolve_on_a_plan_uses_no_key(account_file):
    signed_in(account_file)
    r = resolve(ai(ai_provider="openai", openai_api_key="sk", openai_auth="account"))
    assert r.info is ACCOUNTS["openai"] and r.key == "" and r.model == "gpt-6-luna"  # the quick model first
    r = resolve(ai(ai_provider="anthropic"))
    assert r.info.protocol == "claude_cli" and r.model == "haiku"
    r = resolve(ai(ai_provider="anthropic", anthropic_api_key="sk-ant"))
    assert r.info.protocol == "anthropic" and r.key == "sk-ant"


def test_readiness_names_the_missing_sign_in(account_file, monkeypatch):
    assert readiness(ai(ai_provider="openai"))[1].startswith("Sign in with ChatGPT")
    signed_in(account_file, scopes=("openid", "email"))
    assert "plan use wasn't allowed" in readiness(ai(ai_provider="openai"))[1]
    signed_in(account_file)
    assert readiness(ai(ai_provider="openai")) == (True, "")

    quick = {"installed": False, "signed_in": None}
    monkeypatch.setattr(claude_cli, "status", lambda force=False, quick_=None, **kw: quick)
    assert readiness(ai(ai_provider="anthropic"))[1].startswith("Install Claude Code")
    quick.update(installed=True, signed_in=False)
    assert readiness(ai(ai_provider="anthropic"))[1].startswith("Sign in to Claude")
    quick.update(signed_in=None)  # unknown without running a process: the answer itself will say
    assert readiness(ai(ai_provider="anthropic")) == (True, "")


def test_plans_cost_nothing_in_the_budget(tmp_path, account_file):
    signed_in(account_file)
    assert Budget(ai(ai_provider="openai"), tmp_path / "u.json").rates == (0.0, 0.0, 0.0)
    assert Budget(ai(ai_provider="anthropic"), tmp_path / "u.json").rates == (0.0, 0.0, 0.0)


# ---------------------------------------------------------------- ChatGPT plan

def sse(*events):
    return "".join("data: " + json.dumps(e) + "\n\n" for e in events)


ANSWER = '{"visuals": {"images": []}, "blocks": [{"kind": "summary", "text": "Foxes are canids."}]}'


def test_chatgpt_streams_through_the_responses_api(account_file):
    signed_in(account_file)
    seen, blocks = [], []

    def reply(request):
        seen.append(request)
        return httpx.Response(200, text=sse(
            {"type": "response.output_text.delta", "delta": ANSWER[:30]},
            {"type": "response.output_text.delta", "delta": ANSWER[30:]},
            {"type": "response.completed", "response": {"usage": {"input_tokens": 120, "output_tokens": 40,
                                                                  "input_tokens_details": {"cached_tokens": 20}}}}))

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as http:
            return await Provider(ai(ai_provider="openai"), http).generate("system", {"q": "fox"}, 900, blocks.append)
    output, usage = run(go())
    body = json.loads(seen[0].content)
    assert str(seen[0].url) == "https://api.openai.com/v1/responses" and seen[0].headers["authorization"] == "Bearer at"
    assert body["store"] is False and body["stream"] is True and body["model"] == "gpt-6-luna"
    # Fields the plan route rejects are never sent.
    assert not {"temperature", "max_output_tokens", "metadata", "user", "previous_response_id"} & set(body)
    assert output["blocks"][0]["text"] == "Foxes are canids." and blocks
    assert usage == {"prompt_tokens": 120, "completion_tokens": 40, "prompt_tokens_details": {"cached_tokens": 20}}


def test_chatgpt_planning_returns_tool_calls(account_file):
    signed_in(account_file)
    tools = [{"type": "function", "function": {"name": "search_web", "description": "Search", "parameters": {"type": "object"}}}]
    seen = []

    def reply(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, text=sse({"type": "response.completed", "response": {"output": [
            {"type": "function_call", "call_id": "c1", "name": "search_web", "arguments": '{"query": "fox"}'}], "usage": {}}}))

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as http:
            return await Provider(ai(ai_provider="openai"), http).plan("plan", {"q": "fox"}, tools)
    plan, _ = run(go())
    assert seen[0]["tools"] == [{"type": "function", "name": "search_web", "description": "Search", "parameters": {"type": "object"}}]
    assert plan["tool_calls"] == [{"id": "c1", "type": "function", "function": {"name": "search_web", "arguments": '{"query": "fox"}'}}]


@pytest.mark.parametrize("status, body, message", [
    (429, {"error": {"code": "subscription_sharing_usage_limit_exceeded"}}, "usage limit is reached"),
    (403, {"error": {"code": "subscription_sharing_user_not_eligible"}}, "can't be used by apps"),
    (401, {"detail": "nope"}, "sign-in was refused"),
])
def test_chatgpt_errors_are_worded_for_the_person(account_file, status, body, message):
    signed_in(account_file)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(status, json=body))) as http:
            return await Provider(ai(ai_provider="openai"), http).generate("s", {}, 900)
    with pytest.raises(Exception, match=message):
        run(go())


def test_chatgpt_refreshes_an_expiring_token_and_keeps_the_rotated_one(account_file, monkeypatch):
    signed_in(account_file, expires_in=10)
    posted = []

    class FakeClient:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def post(self, url, data):
            posted.append(data)
            return httpx.Response(200, json={"access_token": "at2", "refresh_token": "rt2", "expires_in": 3600,
                                             "scope": "openid email " + chatgpt_auth.PLAN_SCOPE})
    monkeypatch.setattr(chatgpt_auth.httpx, "Client", FakeClient)
    assert run(chatgpt_auth.access_token()) == "at2"
    assert posted[0] == {"grant_type": "refresh_token", "client_id": "oaiapp_1", "refresh_token": "rt", "resource": chatgpt_auth.RESOURCE}
    saved = json.loads(account_file.read_text())
    assert saved["refresh_token"] == "rt2" and saved["access_token"] == "at2"


def test_chatgpt_dead_refresh_signs_out(account_file, monkeypatch):
    signed_in(account_file, expires_in=10)

    class FakeClient:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def post(self, url, data): return httpx.Response(400, json={"error": "refresh_token_reused"})
    monkeypatch.setattr(chatgpt_auth.httpx, "Client", FakeClient)
    with pytest.raises(chatgpt_auth.AccountError, match="ended"):
        run(chatgpt_auth.access_token())
    saved = json.loads(account_file.read_text())
    assert "refresh_token" not in saved and saved["client_id"] == "oaiapp_1"  # the registration is kept


def test_chatgpt_sign_in_callback_registers_and_checks_the_reply(account_file, monkeypatch):
    flow = {"state": "s1", "nonce": "n1", "verifier": "v", "redirect": "http://127.0.0.1:1455/auth/callback", "client_id": ""}
    posted = []

    class FakeClient:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def post(self, url, data):
            posted.append(data)
            return httpx.Response(200, json={"access_token": "at", "refresh_token": "rt", "expires_in": 3600,
                "scope": "openid email offline_access " + chatgpt_auth.PLAN_SCOPE,
                "id_token": jwt({"iss": chatgpt_auth.ISSUER, "aud": "oaiapp_9", "nonce": "n1", "email": "me@example.com"})})
        def get(self, url, headers=None):
            return httpx.Response(200, json={"models": [{"slug": "gpt-6-luna", "display_name": "Luna", "visibility": "list"},
                                                        {"slug": "hidden", "visibility": "hide"}]})
    monkeypatch.setattr(chatgpt_auth.httpx, "Client", FakeClient)
    with pytest.raises(chatgpt_auth.AccountError):
        chatgpt_auth.finish({"state": "wrong", "code": "c"}, flow)
    with pytest.raises(chatgpt_auth.AccountError, match="cancelled"):
        chatgpt_auth.finish({"state": "s1", "error": "access_denied"}, flow)
    chatgpt_auth.finish({"state": "s1", "code": "c", "client_id": "oaiapp_9"}, flow)
    assert posted[0]["grant_type"] == "authorization_code" and posted[0]["client_id"] == "oaiapp_9"
    assert posted[0]["code_verifier"] == "v" and "client_secret" not in posted[0]
    state = chatgpt_auth.status()
    assert state["signed_in"] and state["plan"] and state["email"] == "me@example.com"
    assert state["models"] == [{"id": "gpt-6-luna", "label": "Luna"}]
    assert "access_token" not in json.dumps(state) and "rt" not in state.values()


# ----------------------------------------------------------------- Claude plan

def test_claude_cli_stream_lines():
    lines = [
        {"type": "system", "subtype": "init"},
        {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Hel"}}},
        {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "lo"}}},
        {"type": "result", "subtype": "success", "is_error": False, "result": "Hello", "stop_reason": "end_turn",
         "usage": {"input_tokens": 10, "cache_read_input_tokens": 5, "output_tokens": 2}},
    ]
    out, streamed = [], False
    for line in lines:
        for item in claude_cli.parse_line(json.dumps(line), streamed):
            streamed = streamed or bool(item[0])
            out.append(item)
    assert "".join(t for t, _, _ in out) == "Hello"  # the final result isn't repeated after streaming
    assert out[-1][1]["prompt_tokens"] == 15 and out[-1][2] == "stop"
    # An older CLI without partial messages: the result carries the whole answer.
    assert claude_cli.parse_line(json.dumps(lines[-1]), False)[0][0] == "Hello"


def test_claude_cli_errors_are_worded_for_the_person():
    with pytest.raises(claude_cli.CLIError, match="isn't signed in"):
        claude_cli.parse_line(json.dumps({"type": "result", "is_error": True,
            "result": "Failed to authenticate: OAuth session expired and could not be refreshed"}), False)


def test_claude_cli_strips_api_keys(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://example")
    env = claude_cli.environment()
    assert "ANTHROPIC_API_KEY" not in env and "ANTHROPIC_BASE_URL" not in env


def test_claude_plan_answers_and_plans_through_the_cli(monkeypatch):
    calls = []

    async def fake_stream(system, prompt, model, timeout):
        calls.append((system, prompt, model))
        if "You can't call tools directly" in system:
            yield '{"calls": [{"name": "search_web", "arguments": {"query": "fox"}}, {"name": "rm_rf", "arguments": {}}]}', {"prompt_tokens": 5}, "stop"
        else:
            yield ANSWER, {"prompt_tokens": 5, "completion_tokens": 9}, "stop"
    monkeypatch.setattr(claude_cli, "stream", fake_stream)
    monkeypatch.setattr(claude_cli, "status", lambda *a, **k: {"installed": True, "signed_in": True})
    provider = Provider(ai(ai_provider="anthropic", ai_model="sonnet"))
    output, usage = run(provider.generate("system", {"q": "fox"}, 900))
    assert output["blocks"][0]["kind"] == "summary" and calls[0][2] == "sonnet"
    tools = [{"type": "function", "function": {"name": "search_web", "parameters": {"type": "object"}}}]
    plan, _ = run(provider.plan("plan", {"q": "fox"}, tools))
    # Only tools Archer offered are kept.
    assert [c["function"]["name"] for c in plan["tool_calls"]] == ["search_web"]


# --------------------------------------------------------------------- Gemini

def test_gemini_uses_the_openai_compatible_endpoint():
    seen = []

    def reply(request):
        seen.append(request)
        chunk = {"choices": [{"delta": {"content": ANSWER}, "finish_reason": "stop"}]}
        return httpx.Response(200, text="data: " + json.dumps(chunk) + "\n\ndata: [DONE]\n\n")

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as http:
            return await Provider(ai(ai_provider="gemini", GEMINI_API_KEY="AIza"), http).generate("system", {"q": "fox"}, 900)
    output, _ = run(go())
    body = json.loads(seen[0].content)
    assert str(seen[0].url) == "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    assert seen[0].headers["authorization"] == "Bearer AIza" and body["model"] == "gemini-3.8-flash"
    assert "response_format" not in body and body["reasoning_effort"] == "low" and body["max_tokens"] == 900 + 1024
    assert readiness(ai(ai_provider="gemini"))[1] == "Add your Gemini API key in Archer's settings (AI) to enable answers."


def test_switching_how_to_connect_resets_the_model(tmp_path):
    env = tmp_path / ".env"
    env.write_text("ARCHER_AI_PROVIDER=openai\nARCHER_AI_MODEL=gpt-5-mini\nARCHER_OPENAI_API_KEY=sk\n")
    live = Settings(_env_file=env)
    service = SettingsService(env, live)
    assert next(f for f in service.fields() if f["name"] == "openai_auth")["value"] == "key"
    service.apply({"openai_auth": "account"})
    text = env.read_text()
    active = [line for line in text.splitlines() if not line.startswith("#")]
    assert "ARCHER_OPENAI_AUTH=account" in active and not any(line.startswith("ARCHER_AI_MODEL=") for line in active)
