"""Sign in with ChatGPT: the person's own ChatGPT plan (Go, Plus, Pro, Business) pays for answers.

This is OpenAI's open-source token-sharing flow (developers.openai.com/siwc/token-sharing-open-source):
- First sign-in registers Archer dynamically (`client_id=dynamic_agent_client`); the callback returns
  an issued `oaiapp_…` client id that every later sign-in and refresh reuses. No client secret exists.
- Authorization code with PKCE, returning to a loopback listener on 127.0.0.1 (never `localhost`).
- Access tokens last an hour; refresh tokens 30 days and rotate on every refresh.
- Inference is the public Responses API with the access token as the bearer (see ai_provider).

Tokens are kept in data/chatgpt-account.json on this computer, as OpenAI's terms require, and never
reach the browser: the companion app only sees the email, whether plan use was granted, and the
model list.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import secrets
import threading
import time
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from archer import tls
from archer.config import DATA_DIR

ISSUER = "https://auth.openai.com"
AUTHORIZE_URL = ISSUER + "/api/accounts/authorize"
TOKEN_URL = ISSUER + "/api/accounts/oauth/token"
DISCOVERY_URL = ISSUER + "/.well-known/openid-configuration"
RESOURCE = "https://api.openai.com/v1"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
SCOPES = "openid profile email offline_access resource.invoke " + PLAN_SCOPE
APP_NAME = "Archer"
CALLBACK_PATH = "/auth/callback"
PORT = 1455  # OpenAI's example port; any free port works because only the port may vary
USAGE_URL = "https://chatgpt.com/settings/usage"
# Refresh errors that mean the saved session is gone for good (anything else is temporary).
DEAD_REFRESH = {"invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired",
                "refresh_token_invalidated", "refresh_token_reused"}

PATH = DATA_DIR / "chatgpt-account.json"
_lock = threading.Lock()  # serializes reads and writes of the account file (refresh tokens rotate)
_refreshing: asyncio.Lock | None = None
_flow: dict = {"pending": False, "error": "", "server": None}


class AccountError(Exception):
    """A problem worded for the person; `code` is the provider's error code when there is one."""
    def __init__(self, message: str, code: str = ""):
        super().__init__(message)
        self.code = code


# ------------------------------------------------------------------ storage

def load() -> dict:
    with _lock:
        try:
            data = json.loads(PATH.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}


def save(data: dict) -> None:
    with _lock:
        PATH.parent.mkdir(parents=True, exist_ok=True)
        temporary = PATH.with_suffix(".tmp")
        temporary.write_text(json.dumps(data, indent=1), encoding="utf-8")
        temporary.replace(PATH)


def host_id() -> str:
    """An opaque, stable id for this computer, chosen before the first sign-in (urn:uuid form)."""
    data = load()
    if not data.get("host_id"):
        data["host_id"] = "urn:uuid:" + str(uuid.uuid4())
        save(data)
    return data["host_id"]


def signed_in(data: dict | None = None) -> bool:
    data = load() if data is None else data
    return bool(data.get("refresh_token") and data.get("client_id"))


def plan_granted(data: dict | None = None) -> bool:
    data = load() if data is None else data
    return PLAN_SCOPE in (data.get("scopes") or [])


def models(data: dict | None = None) -> list[dict]:
    data = load() if data is None else data
    return [m for m in data.get("models") or [] if isinstance(m, dict) and m.get("slug")]


def default_model(data: dict | None = None) -> str:
    """A quick model from the person's catalog: answers want speed, and quick models use less of the plan."""
    listed = [m["slug"] for m in models(data)]
    for slug in listed:
        if any(word in slug for word in ("mini", "luna", "nano", "flash")):
            return slug
    return listed[0] if listed else ""


def status() -> dict:
    """What the companion app may know. No token ever leaves this function."""
    data = load()
    return {"signed_in": signed_in(data), "email": data.get("email", ""), "plan": plan_granted(data),
            "models": [{"id": m["slug"], "label": m.get("display_name") or m["slug"]} for m in models(data)],
            "default_model": default_model(data), "pending": _flow["pending"], "error": _flow["error"],
            "usage_url": USAGE_URL}


# -------------------------------------------------------------------- sign-in

def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def claims(jwt: str) -> dict:
    """The payload of a JWT. Only read for the email and checks against our own request (iss, aud,
    nonce, exp): the token arrives straight from OpenAI's token endpoint over TLS."""
    try:
        payload = jwt.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError):
        return {}


def _client() -> httpx.Client:
    return httpx.Client(timeout=15, trust_env=False, verify=tls.context())


def _token_error(response: httpx.Response) -> str:
    try:
        body = response.json()
        return str(body.get("error") or (body.get("detail") if isinstance(body.get("detail"), str) else "") or "")
    except ValueError:
        return ""


def _store_tokens(data: dict, tokens: dict, client_id: str, nonce: str = "") -> dict:
    id_token = tokens.get("id_token") or data.get("id_token", "")
    info = claims(id_token) if tokens.get("id_token") else {}
    if info:
        audience = info.get("aud")
        audiences = audience if isinstance(audience, list) else [audience]
        if info.get("iss") != ISSUER or client_id not in audiences or (nonce and info.get("nonce") != nonce):
            raise AccountError("ChatGPT's sign-in reply didn't match this request. Try signing in again.")
    scope = tokens.get("scope")
    data.update({
        "client_id": client_id,
        "access_token": tokens["access_token"],
        "refresh_token": tokens.get("refresh_token") or data.get("refresh_token", ""),
        "id_token": id_token,
        "expires_at": time.time() + int(tokens.get("expires_in") or 3600),
        "scopes": scope.split() if isinstance(scope, str) else data.get("scopes", []),
        "email": info.get("email") or data.get("email", ""),
        "saved_at": int(time.time()),
    })
    return data


def fetch_models(access_token: str) -> list[dict]:
    """The models this account can use, in the server's order (only `visibility == "list"`)."""
    with _client() as client:
        response = client.get(RESOURCE + "/models", headers={"Authorization": "Bearer " + access_token})
    if response.status_code != 200:
        raise AccountError(f"ChatGPT didn't list your models (HTTP {response.status_code}).")
    body = response.json()
    items = body.get("models") or body.get("data") or []
    out = []
    for item in items:
        if not isinstance(item, dict) or item.get("visibility", "list") != "list":
            continue
        slug = item.get("slug") or item.get("id")
        if isinstance(slug, str) and slug:
            out.append({"slug": slug, "display_name": str(item.get("display_name") or slug)})
    return out


def begin() -> str:
    """Start a sign-in: listen on 127.0.0.1, open the browser at OpenAI's authorize page.
    Returns the URL (also opened), so the page can offer it if no browser opened."""
    stop_listener()
    data = load()
    host = host_id()
    data = load()
    verifier = _b64(secrets.token_bytes(48))
    state, nonce = _b64(secrets.token_bytes(24)), _b64(secrets.token_bytes(24))
    client_id = data.get("client_id") or ""

    server = None
    for port in (PORT, 0):
        try:
            server = HTTPServer(("127.0.0.1", port), _Callback)
            break
        except OSError:
            continue
    if server is None:
        raise AccountError("Archer couldn't open a local port for the sign-in. Close other sign-ins and try again.")
    redirect = f"http://127.0.0.1:{server.server_address[1]}{CALLBACK_PATH}"
    params = {"client_id": client_id or "dynamic_agent_client", "response_type": "code", "redirect_uri": redirect,
              "scope": SCOPES, "resource": RESOURCE, "state": state, "nonce": nonce,
              "code_challenge": _b64(hashlib.sha256(verifier.encode()).digest()), "code_challenge_method": "S256",
              "ext_agent_host_id": host}
    if client_id:
        if data.get("id_token"):
            params["id_token_hint"] = data["id_token"]
        elif data.get("email"):
            params["login_hint"] = data["email"]
    else:
        params["agent_name_hint"] = APP_NAME
    server.archer = {"state": state, "nonce": nonce, "verifier": verifier, "redirect": redirect, "client_id": client_id}
    _flow.update(pending=True, error="", server=server)
    threading.Thread(target=_serve, args=(server,), name="chatgpt-signin", daemon=True).start()
    url = AUTHORIZE_URL + "?" + urlencode(params)
    webbrowser.open(url)
    return url


def _serve(server: HTTPServer) -> None:
    deadline = time.time() + 600  # a sign-in left open for ten minutes is abandoned
    server.timeout = 1
    while _flow["server"] is server and time.time() < deadline and _flow["pending"]:
        server.handle_request()
    server.server_close()
    if _flow["server"] is server:
        if _flow["pending"]:
            _flow.update(pending=False, error="The sign-in timed out. Try again.")
        _flow["server"] = None


def stop_listener() -> None:
    _flow.update(pending=False, server=None)


def finish(query: dict, flow: dict) -> None:
    """Handle the callback: validate it, exchange the code, keep the tokens, load the models."""
    if query.get("state") != flow["state"]:
        raise AccountError("The sign-in reply didn't match. Try again.")
    if query.get("error"):
        if query["error"] == "access_denied":
            raise AccountError("Sign-in was cancelled.")
        raise AccountError("ChatGPT refused the sign-in (" + query["error"][:60] + ").")
    issued = query.get("client_id") or ""
    client_id = flow["client_id"]
    if client_id and issued and issued != client_id:
        raise AccountError("ChatGPT answered for a different app registration. Try again.")
    client_id = client_id or issued
    if not client_id:
        raise AccountError("ChatGPT didn't finish registering Archer. Try again.")
    with _client() as client:
        response = client.post(TOKEN_URL, data={"grant_type": "authorization_code", "client_id": client_id,
            "code": query.get("code", ""), "code_verifier": flow["verifier"], "redirect_uri": flow["redirect"],
            "resource": RESOURCE})
    if response.status_code != 200:
        raise AccountError(f"ChatGPT didn't accept the sign-in ({_token_error(response) or 'HTTP ' + str(response.status_code)}).")
    data = _store_tokens(load(), response.json(), client_id, flow["nonce"])
    if plan_granted(data):
        try:
            data["models"] = fetch_models(data["access_token"])
        except (AccountError, httpx.HTTPError, ValueError):
            data["models"] = data.get("models", [])
    save(data)


class _Callback(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 (http.server's naming)
        parsed = urlparse(self.path)
        if parsed.path != CALLBACK_PATH:
            self.send_response(404)
            self.end_headers()
            return
        query = {key: values[0] for key, values in parse_qs(parsed.query).items()}
        ok, message = True, ""
        try:
            finish(query, self.server.archer)
        except (AccountError, httpx.HTTPError, KeyError, ValueError) as exc:
            ok, message = False, str(exc) if isinstance(exc, AccountError) else "Archer couldn't reach ChatGPT. Try again."
        _flow.update(pending=False, error="" if ok else message)
        granted = plan_granted()
        title = "Archer is connected to ChatGPT" if ok else "Archer couldn't connect"
        text = (("Answers now use your ChatGPT plan. You can close this tab." if granted else
                 "You're signed in, but plan use wasn't allowed, so Archer can't use your plan for answers. Sign in again and allow it.")
                if ok else message)
        page = (f"<!doctype html><meta charset=utf-8><title>{title}</title><body style=\"font:16px system-ui;"
                f"background:#0b0b0c;color:#ececec;display:grid;place-items:center;height:90vh;margin:0\"><div style=\"max-width:440px\">"
                f"<h1 style=\"font-size:22px\">{title}</h1><p style=\"color:#aaa\">{_escape(text)}</p></div>")
        body = page.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # the callback URL carries the code: never log it
        pass


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ------------------------------------------------------------------- tokens

async def access_token() -> str:
    """A fresh access token, refreshing (once, serialized) when it is about to expire."""
    global _refreshing
    data = load()
    if not signed_in(data):
        raise AccountError("Sign in with ChatGPT in Archer's settings (AI) to use your plan.")
    if not plan_granted(data):
        raise AccountError("ChatGPT plan use wasn't allowed at sign-in. Sign in again in Archer's settings and allow it.")
    if data.get("access_token") and data.get("expires_at", 0) - 90 > time.time():
        return data["access_token"]
    if _refreshing is None:
        _refreshing = asyncio.Lock()
    async with _refreshing:
        data = load()
        if data.get("access_token") and data.get("expires_at", 0) - 90 > time.time():
            return data["access_token"]
        return await asyncio.to_thread(_refresh, data)


def _refresh(data: dict) -> str:
    try:
        with _client() as client:
            response = client.post(TOKEN_URL, data={"grant_type": "refresh_token", "client_id": data["client_id"],
                                                    "refresh_token": data["refresh_token"], "resource": RESOURCE})
    except httpx.HTTPError as exc:
        raise AccountError("Archer couldn't reach ChatGPT to renew the sign-in. Check the connection.") from exc
    if response.status_code != 200:
        code = _token_error(response)
        if code in DEAD_REFRESH or response.status_code in (400, 401) and not code:
            for key in ("access_token", "refresh_token", "expires_at"):
                data.pop(key, None)
            save(data)
            raise AccountError("Your ChatGPT sign-in has ended. Sign in again in Archer's settings (AI).", code)
        raise AccountError(f"ChatGPT couldn't renew the sign-in right now (HTTP {response.status_code}). Try again shortly.", code)
    data = _store_tokens(data, response.json(), data["client_id"])
    save(data)
    return data["access_token"]


def sign_out() -> None:
    """Revoke the refresh token (best effort) and forget the session. The registration and this
    computer's host id stay, so signing in again skips the consent screen."""
    stop_listener()
    data = load()
    token = data.get("refresh_token")
    if token and data.get("client_id"):
        try:
            with _client() as client:
                endpoint = client.get(DISCOVERY_URL).json().get("revocation_endpoint")
                if isinstance(endpoint, str) and endpoint.startswith(ISSUER):
                    client.post(endpoint, data={"token": token, "token_type_hint": "refresh_token", "client_id": data["client_id"]})
        except (httpx.HTTPError, ValueError, AttributeError):
            pass
    keep = {key: data[key] for key in ("host_id", "client_id", "email") if key in data}
    save(keep)
    _flow.update(error="")


async def refresh_models() -> list[dict]:
    """Re-read the model catalog (the Test button) and keep it with the account."""
    token = await access_token()
    listed = await asyncio.to_thread(fetch_models, token)
    data = load()
    data["models"] = listed
    save(data)
    return listed
