"""API prices for AI models, from OpenRouter's public model list (keyless, refreshed daily).

One ~1 MB JSON lists every model OpenRouter serves with its per-token prices. It is cached in
DATA_DIR like the Epoch zip, so pricing a model card costs no round trip once it is on disk.
Charts use one number per model, the 3:1 input:output blend per million tokens; the model's own
card shows input, output and cached-input prices separately.
"""

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import date, datetime, timezone

import httpx

from archer.config import DATA_DIR

log = logging.getLogger("archer")

URL = "https://openrouter.ai/api/v1/models"
SOURCE_URL = "https://openrouter.ai/models"
CACHE_FILE = DATA_DIR / "openrouter_models.json"
MAX_AGE = 24 * 3600
RETRY = 600

_TOKEN = re.compile(r"[a-z]+|\d+(?:\.\d+)?")
# Words a listing adds to a model's name without making it a different model.
_NOISE = {"preview", "exp", "experimental", "latest", "beta", "free", "thinking", "online", "nitro"}


@dataclass(frozen=True)
class Price:
    """US dollars per million tokens."""
    input: float
    output: float
    cached: float | None = None  # reading a cached prompt, where the provider lists it

    @property
    def blended(self) -> float:
        return round((3 * self.input + self.output) / 4, 4)


@dataclass(frozen=True)
class Listing:
    """One model as OpenRouter lists it: enough for a card when Epoch hasn't benchmarked it yet."""
    id: str            # "openai/gpt-6.3-astra"
    name: str          # "GPT-6.3 Astra"
    org: str           # "OpenAI", from the listing's "OpenAI: …" prefix
    created: date | None
    context: int | None  # tokens
    description: str
    price: Price


_table: dict[tuple, Price] | None = None
_listings: dict[tuple, Listing] = {}  # exact name tokens -> listing, filled with _table
_loaded_at = 0.0
_failed_at = 0.0
_refresh: asyncio.Task | None = None


def key(name: str) -> tuple:
    """Order-free tokens of a model name, minus listing noise and date stamps ("-0528", "2025-11-20")."""
    base = re.sub(r"\s*\([^)]*\)", "", name.split(": ", 1)[-1]).lower().replace("_", " ")
    base = re.sub(r"\b\d{4}(?:-\d{2}-\d{2})?\b", " ", base)
    return tuple(sorted(t for t in _TOKEN.findall(base) if t not in _NOISE))


def exact_key(name: str) -> tuple:
    return ("exact", *re.findall(r"[a-z]+|\d+", name.casefold()))


def _parse(blob: bytes) -> dict[tuple, Price]:
    table: dict[tuple, Price] = {}
    for m in json.loads(blob)["data"]:
        if m.get("id", "").endswith(":free"):
            continue
        try:
            pricing = m["pricing"]
            cached = float(pricing.get("input_cache_read") or 0) * 1e6
            price = Price(round(float(pricing["prompt"]) * 1e6, 4), round(float(pricing["completion"]) * 1e6, 4),
                          round(cached, 4) or None)
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        if price.input <= 0 and price.output <= 0:
            continue
        # The listing is newest first, so the current price of a name wins over older snapshots.
        display = m.get("name") or ""
        ident = m["id"].split("/")[-1]
        for k in {key(display), key(ident), exact_key(ident), exact_key(display.split(": ", 1)[-1])}:
            if k:
                table.setdefault(k, price)
    return table


def model_tokens(text: str) -> tuple:
    """A model name as its words and numbers, in order: "GPT-6.3 Astra" -> ("gpt", "6", "3", "astra")."""
    return tuple(re.findall(r"[a-z]+|\d+", text.casefold()))


def _parse_listings(blob: bytes) -> dict[tuple, Listing]:
    """Paid, current listings by their exact name tokens. Batch and free variants are the same model."""
    out: dict[tuple, Listing] = {}
    for m in json.loads(blob)["data"]:
        ident = m.get("id", "")
        if ":" in ident or "/" not in ident:
            continue
        price = _price(m)
        if not price:
            continue
        display = m.get("name") or ident
        org, _, name = display.rpartition(": ")
        name = re.sub(r"\s*\([^)]*\)$", "", name).strip() or ident.split("/")[-1]
        try:
            created = datetime.fromtimestamp(int(m["created"]), timezone.utc).date()
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            created = None
        context = m.get("context_length")
        listing = Listing(ident, name, org.strip() or ident.split("/")[0], created,
                          context if isinstance(context, int) and context > 0 else None,
                          " ".join(str(m.get("description") or "").split()), price)
        for k in {model_tokens(name), model_tokens(ident.split("/")[-1])}:
            if k:
                out.setdefault(k, listing)
    return out


def _price(m: dict) -> Price | None:
    try:
        pricing = m["pricing"]
        cached = float(pricing.get("input_cache_read") or 0) * 1e6
        price = Price(round(float(pricing["prompt"]) * 1e6, 4), round(float(pricing["completion"]) * 1e6, 4),
                      round(cached, 4) or None)
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    return price if price.input > 0 or price.output > 0 else None


def _load_cache() -> None:
    global _table, _listings, _loaded_at
    try:
        blob = CACHE_FILE.read_bytes()
        _table, _listings, _loaded_at = _parse(blob), _parse_listings(blob), CACHE_FILE.stat().st_mtime
    except (OSError, ValueError, KeyError, TypeError):
        _table = None


def listing(text: str, filler: set[str] = frozenset()) -> Listing | None:
    """The listing a search names exactly, after framing words ("release date", "openai") are dropped.
    Needs a number in the name, so a bare "gpt" or "claude" never picks one model."""
    tokens = model_tokens(text)
    core = tuple(t for t in tokens if t not in filler) or tokens
    if not any(t.isdigit() for t in core):
        return None
    return _listings.get(core)


async def _refresh_now(client: httpx.AsyncClient) -> None:
    global _table, _listings, _loaded_at, _failed_at
    try:
        resp = await client.get(URL, timeout=20)
        resp.raise_for_status()
        table = _parse(resp.content)  # validate before replacing the cached copy
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = CACHE_FILE.with_suffix(".tmp")
        tmp.write_bytes(resp.content)
        tmp.replace(CACHE_FILE)
        _table, _listings, _loaded_at = table, _parse_listings(resp.content), time.time()
    except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError) as exc:
        log.warning("openrouter price refresh failed: %s", type(exc).__name__)
        _failed_at = time.monotonic()
        if _table is not None:
            _loaded_at = time.time() - MAX_AGE + 3600  # retry in an hour, keep the old prices


async def ensure(client: httpx.AsyncClient, wait: float = 3) -> dict[tuple, Price]:
    """Price table keyed by `key(name)`. Never raises; empty means no prices (charts fall back to dates)."""
    global _refresh
    if _table is None and CACHE_FILE.exists():
        _load_cache()
    stale = _table is None or time.time() - _loaded_at > MAX_AGE
    if stale and not (_failed_at and time.monotonic() - _failed_at < RETRY) and (_refresh is None or _refresh.done()):
        _refresh = asyncio.create_task(_refresh_now(client))
    if _table is None and _refresh and not _refresh.done():
        try:  # first run: wait a little, but let the download finish in the background regardless
            await asyncio.wait_for(asyncio.shield(_refresh), wait)
        except asyncio.TimeoutError:
            pass
    return _table or {}


def lookup(table: dict[tuple, Price], name: str) -> Price | None:
    return table.get(key(name)) if table else None


def exact_price(name: str) -> Price | None:
    """A cached public listing for the stated version, including date suffixes."""
    cached_price(name)  # populate the local table without refreshing it
    return (_table or {}).get(exact_key(name))


def cached_price(model: str) -> Price | None:
    """A model's price from the cached list, without network. "claude-haiku-5-5" and
    "anthropic/claude-haiku-5.5" name the same model, so dashed versions are tried dotted too."""
    if _table is None and CACHE_FILE.exists():
        _load_cache()
        if _table is None:
            return None
    name = model.split("/")[-1]
    for variant in (name, re.sub(r"(\d)-(\d)(?!\d)", r"\1.\2", name)):
        if price := lookup(_table or {}, variant):
            return price
    return None
