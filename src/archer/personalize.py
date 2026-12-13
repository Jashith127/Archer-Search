"""Personal search: what your history and site preferences change about a results page.

Everything is computed locally from `history.py` and `embed.py`; no model call, no network.

- **Ranking** blends the provider's order with meaning and with you:
  `score = 0.6·rank + 0.25·semantic + 0.15·affinity (+ site preference, + revisit)`, where
  *rank* is the provider's position (1, 0.8, 0.67, …), *semantic* is how close the result's title and snippet are to
  the query (normalised across the page), and *affinity* is how often you opened this site after
  searches like this one, fading over 30 days. Raised sites move up, lowered ones down, blocked
  ones disappear. The provider's order still carries the most weight, so exact matches (model
  numbers, names) stay near the top; meaning and habit reorder close calls, and a site you keep
  opening for a topic climbs a few places for that topic only.
- **Recall**: pages you opened before for searches like this one ("You found these before").
- **Related**: your earlier searches that mean the same thing, worded differently, and the ones
  from which you opened a page that is in this search's results.

Two searches "mean the same" when 0.7·embedding similarity + 0.3·word similarity clears a cutoff
(the two are stored as one concatenated vector, so a single dot product gives the blend), or when
they are the same after removing spaces and punctuation, or one typo apart. Calculator-style
searches (sums, units, currency) and one- or two-letter fragments never match anything, and a
one-word search needs a stronger match. These rules and the cutoffs come from an evaluation on a
real 1,400-search history (`scripts/eval_embeddings.py`, `docs/history-evaluation.md`).
- **Suggestions**: your past searches first in the address bar, by how often and how lately.
- **Meanings**: an "Other meanings" choice is remembered for the next search of that name.
- **Topics**: history grouped by meaning for the history page.
"""
from __future__ import annotations

import asyncio
import re
import time
from collections import Counter, OrderedDict
from difflib import SequenceMatcher
from functools import lru_cache
from dataclasses import dataclass, field, replace

import numpy as np

from archer.config import settings
from archer.embed import LEXICAL, Embeddings, embeddings as default_embeddings, words
from archer.evidence import public_url
from archer.history import History, host_of, norm
from archer.quality import signals, site_label, topical_fit

# Similarity above which two searches count as "about the same thing". Every model spreads its
# scores differently (one puts unrelated text near 0, another near 0.4), so each is calibrated on
# first use: CALIBRATION is twenty searches about unrelated things, and the cutoff sits SIGMAS
# standard deviations above how alike those look. Random unrelated pairs are easy; the hard
# negatives are near-topic searches ("the india" / "audi india"), so the margin is wide: on a
# hand-labelled set of 660 search pairs, 7 standard deviations gave 88% precision while still
# finding 85% of same-need pairs (3.5 found 92% but a third of what it showed was unrelated).
# Word matching alone has a fixed cutoff, fitted on the same pairs.
RELATED = {"lexical": 0.45}
SIGMAS = 7.0
DEFAULT_RELATED = 0.45  # if calibration itself fails
W_EMBED, W_LEXICAL = 0.7, 0.3
# A past search's meaning includes the searches around it (within SESSION seconds): "haiku" next to
# Claude searches is a model, not a poem. Its vector is blended with its neighbours' (CONTEXT_MIX).
SESSION, CONTEXT_MIX = 1800, 0.5
# Topics need more than "related": a group's searches must be this much above the match cutoff on
# average. On a real 1,221-search history, +0.04 mixed "cursor ide" with "mouse cursor ubuntu" and
# "monster energy" with "party monster"; +0.14 kept groups to one subject, +0.24 split them up.
TOPIC_MARGIN = 0.14
# Blending in neighbours pulls scores slightly toward the middle, so the cutoff moves down with it:
# at 0.96 of the calibrated cutoff the labelled pairs gained on precision and recall together.
CONTEXT_CUTOFF = 0.96
# Switches for the evaluation script's ablations; all on in normal use.
RULES = {"context": True, "prefix": True, "acronym": True, "site": True, "names": True}
CALIBRATION = (
    "how to bake sourdough bread", "python list comprehension syntax", "weather in tokyo tomorrow",
    "best budget running shoes", "who won the 2018 world cup", "symptoms of vitamin d deficiency",
    "cheap flights to lisbon", "how do black holes form", "replace a bike chain", "taylor swift tour dates",
    "mortgage interest rates today", "learn guitar chords for beginners", "history of the roman empire",
    "fix a leaking kitchen tap", "electric car battery lifespan", "meditation for anxiety",
    "dog food for puppies", "excel vlookup formula", "how volcanoes erupt", "wedding dress styles")
HALF_LIFE_DAYS = 30
# Site affinity was a weak predictor of the site actually opened in the evaluation, so it nudges
# rather than steers.
W_RANK, W_SEMANTIC, W_AFFINITY = 0.6, 0.25, 0.15
PREF_BONUS = {1: 0.35, -1: -0.35}


def pref_bonus(pref: int, fit: float) -> float:
    """A lowered site always sinks; a raised one rises only as far as its page fits the search.

    A raise means "prefer this site when it has what I asked", not "put it first": a raised
    Wikipedia's "List of individual dogs" outranked every page about the series a question named.
    The scale is the one habit uses below (`topical_fit`, title and address words)."""
    bonus = PREF_BONUS.get(pref, 0.0)
    return bonus * min(1.0, 0.15 + 3 * fit) if bonus > 0 else bonus

# Sites you use, from an imported browser history (browser_history.py): up to W_FAMILIAR for a site
# visited FAMILIAR_FULL times or more (typed visits count double), fading with time since the last.
W_FAMILIAR = 0.06
FAMILIAR_FULL = 60
_DOC_CACHE_MAX = 4000


def threshold(model: str) -> float:
    return RELATED.get(model.split(":")[0], DEFAULT_RELATED)


def closeness(score: float, cutoff: float) -> int:
    """How close a match is, as 1–5 lit dots for the pages: 1 just clears the cutoff, 5 is the
    same words. Display only; ranking uses the raw score."""
    if score >= 0.999:
        return 5
    span = max(1e-6, 1 - cutoff)
    return int(np.clip(1 + round(3 * (score - cutoff) / span * 1.4), 1, 4))


def calibrated(vecs: np.ndarray) -> float:
    """The "related" cutoff for a model, from its vectors of the CALIBRATION searches."""
    sims = (vecs @ vecs.T)[np.triu_indices(len(vecs), 1)]
    return float(np.clip(sims.mean() + SIGMAS * sims.std(), 0.3, 0.75))


# "2 aed to inr", "$2.12 in rupees", "50000 mb in gb", "680 of 15000 in percentage"
_UNIT = (r"(?:usd|inr|eur|gbp|aed|jpy|cny|aud|cad|sgd|chf|btc|eth|dollars?|rupees?|euros?|pounds?|yen|dirhams?|"
         r"[kmgtp]?b|bytes?|bits?|[kmc]?m|km|cm|mm|kg|g|mg|lbs?|oz|mi|miles?|ft|feet|inch(?:es)?|in|yards?|"
         r"[cf]|celsius|fahrenheit|kelvin|l|ml|litres?|liters?|gallons?|sec(?:onds?)?|min(?:utes?)?|hours?|days?|weeks?|"
         r"mph|kmh|km/h|%|percent(?:age)?|lakhs?|crores?|million|billion)")
_CONVERSION = re.compile(r"[$€£₹(]*\s*[\d.,]+\s*(?:million|billion|k|m|bn)?\)?\s*" + _UNIT + r"?\s+(?:to|in|into|of)\s+"
                         r"(?:[\d.,]+\s*" + _UNIT + r"?|" + _UNIT + r")(?:\s+(?:in|to)\s+" + _UNIT + r")?[.?!]?")
# Pages that were never the content: challenge screens, errors, sign-ins, search pages.
_JUNK_TITLE = re.compile(r"^(?:(?:just a moment|attention required|404|not found|access denied|sign in|log ?in|"
                         r"startpage search results|error)\b|(?:google|bing|duckduckgo)$|.*\bat duckduckgo$)", re.I)
_UTILITY_KINDS = {"calc", "unit", "color", "timestamp", "random", "timer", "metronome", "finance", "solve", "graph",
                  "track", "currency", "time", "weather", "sun", "define", "translate", "crypto"}


@lru_cache(maxsize=8192)
def utility(q: str) -> bool:
    """Sums, conversions, timers, weather: instant answers, not interests. They never match."""
    text = q.strip().casefold()
    if re.fullmatch(r"[\d\s.,+\-*/x×%()=$€£₹^]+", text) or _CONVERSION.fullmatch(text):
        return True
    from archer.query import classify  # local import: query.py pulls in the utility parsers
    try:
        return classify(q, settings.home_currency).kind in _UTILITY_KINDS
    except Exception:
        return False


@lru_cache(maxsize=50000)
def compact(q: str) -> str:
    return re.sub(r"[^a-z0-9]", "", q.casefold())


@lru_cache(maxsize=50000)
def word_count(q: str) -> int:
    return len(words(q))


def fragment(q: str) -> bool:
    """A half-typed entry the browser recorded ("z", "ze")."""
    return len(compact(q)) < 3


@lru_cache(maxsize=50000)
def _letters(text: str) -> Counter:
    return Counter(text)


def spelled_alike(a: str, b: str) -> bool:
    """The same search after removing spaces ("light house" / "lighthouse"), or one or two typos apart."""
    ca, cb = compact(a), compact(b)
    if ca == cb:
        return True
    if min(len(ca), len(cb)) < 5 or abs(len(ca) - len(cb)) > 2:
        return False
    # SequenceMatcher.quick_ratio from cached letter counts: same bound, without building a matcher.
    if 2 * sum((_letters(ca) & _letters(cb)).values()) < 0.85 * (len(ca) + len(cb)):
        return False
    m = SequenceMatcher(None, ca, cb)  # the cheap upper bounds first: most pairs stop here
    return m.real_quick_ratio() >= 0.85 and m.quick_ratio() >= 0.85 and m.ratio() >= 0.85


def started(q: str, past: str) -> bool:
    """q is the first part of past, as when a search went off half-typed ("ascii gener")."""
    cq, cp = compact(q), compact(past)
    return len(cq) >= 4 and len(cp) > len(cq) and cp.startswith(cq) and len(cq) >= 0.4 * len(cp)


def acronym(q: str, past: str) -> bool:
    """q is past's initials: "dwc" for "delhi watch company"."""
    cq = compact(q)
    ws = [w for w in re.findall(r"[a-z0-9]+", past.casefold()) if w not in ("the", "of", "and", "a")]
    return 2 <= len(cq) <= 5 and len(ws) == len(cq) and q.strip().isalnum() and "".join(w[0] for w in ws) == cq


_TOKEN = re.compile(r"[a-z0-9]+(?:[.\-][a-z0-9]+)*")
_FILLER = {"the", "a", "an", "of", "in", "for", "vs", "and", "to", "on", "with", "best", "new", "how", "what", "is"}


def _shape(token: str) -> str:
    return re.sub(r"\d", "0", re.sub(r"[a-z]", "a", token))


def different_thing(query: str, text: str, known_word=None) -> bool:
    """True when text is about a different model, version or product of the same kind as the query:
    4060 for 4050, 2024 for 2021, g3 for c4, or another product name beside the same brand
    ("seltos" / "sonet"). Embeddings score these as near-identical, so pages about the other one
    must not be recalled. `known_word` (from the embedding model's vocabulary) tells product names
    from ordinary words; without it only numbers are compared."""
    mine, theirs = set(_TOKEN.findall(query.casefold())) - _FILLER, set(_TOKEN.findall(text.casefold())) - _FILLER
    if not mine & theirs:
        return False
    only_mine, only_theirs = mine - theirs, theirs - mine
    nums_m = {t for t in only_mine if re.search(r"\d", t)}
    nums_t = {t for t in only_theirs if re.search(r"\d", t)}
    if any(_shape(a) == _shape(b) for a in nums_m for b in nums_t):
        return True
    if known_word is None:
        return False
    names_m = [w for w in only_mine if w.isalpha() and len(w) >= 3 and known_word(w) is False]
    names_t = [w for w in only_theirs if w.isalpha() and len(w) >= 3 and known_word(w) is False]
    if not names_m or not names_t:
        return False
    alike = lambda a, b: a.startswith(b) or b.startswith(a) or SequenceMatcher(None, a, b).ratio() >= 0.7
    # A misspelling looks like an unknown name too ("bangalorwe"): only distinct names count.
    return not any(alike(a, b) for a in names_m for b in only_theirs) and not any(alike(b, a) for b in names_t for a in only_mine)


def other_model(query: str, text: str) -> bool:
    """Numbers-only form of different_thing, kept for callers without a vocabulary."""
    return different_thing(query, text)


def site_pref(host: str, prefs: dict[str, int]) -> int:
    """A preference for example.com also covers news.example.com."""
    host = host.removeprefix("www.")
    while host:
        if host in prefs:
            return prefs[host]
        _, _, host = host.partition(".")
        if "." not in host:
            return prefs.get(host, 0)
    return 0


def average_linkage(sims: np.ndarray, cutoff: float) -> list[list[int]]:
    """Agglomerative clustering: repeatedly merge the two groups whose members are most alike on
    average, while that average clears the cutoff. Unlike a running centroid, one shared word can't
    chain a group from one subject to the next. Each row keeps its best partner, so a merge only
    rescans the rows that pointed at the merged pair."""
    n = len(sims)
    m = sims.astype(np.float64)
    np.fill_diagonal(m, -np.inf)
    size = np.ones(n)
    alive = np.ones(n, dtype=bool)
    groups = {i: [i] for i in range(n)}
    arg = m.argmax(axis=1) if n else np.zeros(0, dtype=int)
    best = m[np.arange(n), arg]
    while n > 1:
        i = int(np.where(alive, best, -np.inf).argmax())
        if best[i] < cutoff:
            break
        j = int(arg[i])
        m[i] = (size[i] * m[i] + size[j] * m[j]) / (size[i] + size[j])
        m[:, i] = m[i]
        m[i, i] = -np.inf
        m[j], m[:, j] = -np.inf, -np.inf
        alive[j], best[j] = False, -np.inf
        size[i] += size[j]
        groups[i] += groups.pop(j)
        stale = np.where(alive & ((arg == i) | (arg == j)))[0]
        if len(stale):
            arg[stale] = m[stale].argmax(axis=1)
            best[stale] = m[stale, arg[stale]]
        closer = alive & (m[:, i] > best)
        arg[closer], best[closer] = i, m[closer, i]
    return list(groups.values())


def _decay(at: float, now: float) -> float:
    return 0.5 ** (max(0.0, now - at) / 86400 / HALF_LIFE_DAYS)


@dataclass
class _Index:
    """Past searches ready for matching, kept in memory between searches. New and repeated searches
    are merged in (`History.queries(since=...)`); a removal or an import rebuilds it."""
    model: str
    version: int
    writes: int
    seen: float                                         # latest last_at read
    past: dict[str, dict] = field(default_factory=dict)  # norm -> entry (no fragments or utilities)
    keys: list[str] = field(default_factory=list)        # rows of `matrix`
    vecs: dict[str, np.ndarray] = field(default_factory=dict)
    matrix: np.ndarray | None = None


@dataclass
class Personal:
    results: list = field(default_factory=list)
    related: list[dict] = field(default_factory=list)   # {"q", "last", "dots", "how"}
    recall: list[dict] = field(default_factory=list)    # {"url", "title", "host", "last", "q", "dots", "n"}
    hidden: list[str] = field(default_factory=list)     # hosts of results removed by a block
    model: str = ""


class Personalizer:
    def __init__(self, history: History, emb: Embeddings = default_embeddings):
        self.history = history
        self.emb = emb
        self._docs: OrderedDict[tuple[str, str, int], np.ndarray] = OrderedDict()
        # History vectors by (kind, model), loaded from SQLite once and kept until something is deleted.
        self._stored: dict[tuple[str, str], tuple[int, dict[str, np.ndarray]]] = {}
        self._thresholds: dict[str, float] = {}
        self._contexts: tuple | None = None
        self._topics: tuple | None = None  # (stamp, topics): rebuilt only when history changes
        self._familiar: tuple[int, dict[str, float]] | None = None  # (history version, score by host)
        self._index: _Index | None = None
        self._clicks: tuple | None = None  # ((version, click_writes), pages, host_clicks)

    async def threshold(self, model: str) -> float:
        if model in RELATED:
            return RELATED[model]
        if model not in self._thresholds:
            used, vecs = await self._combine(list(CALIBRATION))
            self._thresholds[model] = calibrated(vecs) if used == model else threshold(model)
        return self._thresholds[model]

    async def _combine(self, texts: list[str]) -> tuple[str, np.ndarray]:
        """Blended vectors for texts: √0.7·embedding ⊕ √0.3·lexical, so a dot product is the blend."""
        used, vecs = await self.emb.encode(texts)
        if used == LEXICAL.name:
            return used, vecs
        lex = await asyncio.to_thread(LEXICAL.encode, texts) if len(texts) > 64 else LEXICAL.encode(texts)
        return f"{used}+lexical", np.hstack([np.sqrt(W_EMBED) * vecs, np.sqrt(W_LEXICAL) * lex]).astype(np.float32)

    def _load(self, kind: str, model: str) -> dict[str, np.ndarray]:
        hit = self._stored.get((kind, model))
        if hit is None or hit[0] != self.history.version:
            hit = (self.history.version, self.history.vectors(kind, model))
            self._stored[(kind, model)] = hit
        return hit[1]

    def familiar(self, now: float | None = None) -> dict[str, float]:
        """0..1 by host: how much you use each site, from an imported browser history."""
        if self._familiar is None or self._familiar[0] != self.history.version:
            now = time.time() if now is None else now
            full = np.log1p(FAMILIAR_FULL)
            scores = {host: min(1.0, float(np.log1p(h["visits"] + h["typed"])) / full) * (0.5 + 0.5 * _decay(h["last"], now))
                      for host, h in self.history.familiar_hosts().items()}
            self._familiar = (self.history.version, scores)
        return self._familiar[1]

    # ------------------------------------------------------------ vectors
    def _name(self) -> str:
        model = self.emb.active().name
        return model if model == LEXICAL.name else f"{model}+lexical"

    async def _vectors(self, kind: str, items: dict[str, str]) -> tuple[str, dict[str, np.ndarray]]:
        """Stored blended vectors for these keys (text by key), computing and saving the missing ones."""
        model = self._name()
        stored = self._load(kind, model)
        missing = [k for k in items if k not in stored]
        if missing:
            used, vecs = await self._combine([items[k] for k in missing])
            if used != model:  # the model failed mid-way: compare everything lexically this time
                model, stored = used, self._load(kind, used)
                missing = [k for k in items if k not in stored]
                used, vecs = await self._combine([items[k] for k in missing])
            fresh = dict(zip(missing, vecs))
            self.history.put_vectors(kind, model, fresh)
            stored.update(fresh)
        return model, {k: stored[k] for k in items if k in stored}

    async def _query(self, q: str) -> tuple[str, np.ndarray]:
        """The query's vector: from history when it was searched before, else computed and not stored
        (with history paused, nothing about this search may reach the disk)."""
        model = self._name()
        stored = self._load("q", model).get(norm(q))
        if stored is not None:
            return model, stored
        used, vecs = await self._combine([q])
        return used, vecs[0]

    async def _past_index(self, model: str) -> _Index | None:
        """The in-memory index of past searches for `model`, brought up to date. None when the model
        failed mid-way (matching then falls back to nothing for this search, as before)."""
        h, ix = self.history, self._index
        fresh = ix is None or ix.model != model or ix.version != h.version
        if not fresh and ix.writes == h.writes:
            return ix
        writes = h.writes  # read before the query, so a search recorded meanwhile is picked up next time
        rows = h.queries() if fresh else h.queries(since=ix.seen)
        if fresh:
            ix = _Index(model=model, version=h.version, writes=writes, seen=0.0)
        added = {}
        for e in rows:
            ix.seen = max(ix.seen, e["last"] or 0.0)
            if fragment(e["q"]) or utility(e["q"]):
                continue
            if e["norm"] not in ix.past:
                added[e["norm"]] = e["q"]
            ix.past[e["norm"]] = e
        if added:
            used, vecs = await self._vectors("q", added)
            if used != model:
                return None
            new = [k for k in added if k in vecs]
            ix.vecs.update({k: vecs[k] for k in new})
            ix.keys.extend(new)
            rows_new = np.stack([vecs[k] for k in new]) if new else None
            if rows_new is not None:
                ix.matrix = rows_new if ix.matrix is None else np.vstack([ix.matrix, rows_new])
        ix.writes = writes
        self._index = ix
        return ix

    async def prepare(self) -> None:
        """Compute vectors for searches and opened pages that have none yet (after an import), off
        the request path."""
        model = self._name()
        await self._past_index(model)
        pages, _ = self._click_data()
        await self._vectors("page", {p["url"]: f"{p['title']}. {p['snippet']}" for p in pages})

    def _click_data(self) -> tuple[list[dict], list[dict]]:
        """(opened pages, host clicks), re-read only when clicks were added or something was removed."""
        stamp = (self.history.version, self.history.click_writes)
        if self._clicks is None or self._clicks[0] != stamp:
            self._clicks = (stamp, self.history.pages(), self.history.host_clicks())
        return self._clicks[1], self._clicks[2]

    async def _past_scores(self, q: str) -> tuple[str, np.ndarray, float, dict, dict[str, float]]:
        """(model, query vector, cutoff, past searches by norm, score by norm) after the matching rules:
        utility searches and fragments are left out, spelling variants always match, and a one-word
        search needs a stronger match."""
        model, qvec = await self._query(q)
        thr = await self.threshold(model) * (CONTEXT_CUTOFF if RULES["context"] and model != LEXICAL.name else 1.0)
        qn = norm(q)
        ix = await self._past_index(model)
        if ix is None:  # the model failed: match against nothing, as when vectors were unavailable
            past = {e["norm"]: e for e in self.history.queries() if e["norm"] != qn and not fragment(e["q"]) and not utility(e["q"])}
            return model, qvec, thr, past, {}
        past = {k: e for k, e in ix.past.items() if k != qn}
        if utility(q) or fragment(q) or ix.matrix is None:
            return model, qvec, thr, past, {}
        keys, qvecs = ix.keys, ix.vecs
        raw = ix.matrix @ qvec
        if RULES["context"] and model != LEXICAL.name:  # word matching's cutoff was fitted without it
            raw = (1 - CONTEXT_MIX) * raw + CONTEXT_MIX * (self._context_matrix(model, keys, qvecs) @ qvec)
        short = word_count(q) <= 1
        cq = compact(q)
        initials = RULES["acronym"] and 2 <= len(cq) <= 5
        scores = {}
        for k, s in zip(keys, raw.tolist()):
            if k == qn:
                continue
            text = past[k]["q"]
            cp = compact(text)
            # The string rules only run where they can apply; most past searches stop at a length check.
            if abs(len(cp) - len(cq)) <= 2 and spelled_alike(q, text):
                s = max(s, 1.0 if cq == cp else thr + 0.1)
            elif (initials and acronym(q, text)) or (RULES["acronym"] and 2 <= len(cp) <= 5 and acronym(text, q)):
                s = max(s, thr + 0.1)
            elif RULES["prefix"] and len(cp) > len(cq) >= 4 and started(q, text):
                s = max(s, thr + 0.05)
            elif short or word_count(text) <= 1:
                if not (cq in cp or cp in cq):
                    s -= 0.1  # one shared word decides too much in a one-word search
            scores[k] = s
        return model, qvec, thr, past, scores

    def _context_matrix(self, model: str, keys: list[str], qvecs: dict[str, np.ndarray]) -> np.ndarray:
        """Each past search's vector blended with the searches made around it, cached until history changes."""
        # Rebuilt after deletions, or once 25 searches have been added since: a session's context
        # changes slowly, and rebuilding on every search doubled its cost.
        count = len(keys)  # searches in the index; cheaper than counting rows on every search
        if self._contexts:
            (m, version, built, keyset), matrix = self._contexts
            if m == model and version == self.history.version and count - built < 25:
                if len(keys) == len(keyset) and keys[-1:] == list(keyset[-1:]):
                    return matrix
                # Searches added since the last rebuild use their own vector until the next one; the
                # index only ever appends, so those are the rows after the ones already built.
                if len(keys) > len(keyset) and tuple(keys[:len(keyset)]) == keyset:
                    extra = np.stack([qvecs[k] / (np.linalg.norm(qvecs[k]) or 1) for k in keys[len(keyset):]]).astype(np.float32)
                    matrix = np.vstack([matrix, extra])
                    self._contexts = ((m, version, built, tuple(keys)), matrix)
                    return matrix
                pos = {k: i for i, k in enumerate(keyset)}
                return np.stack([matrix[pos[k]] if k in pos else qvecs[k] / (np.linalg.norm(qvecs[k]) or 1) for k in keys])
        stamp = (model, self.history.version, count, tuple(keys))
        neighbours = self.history.sessions(SESSION)
        rows = []
        for k in keys:
            near = [qvecs[n] for n in neighbours.get(k, ()) if n in qvecs]
            v = qvecs[k]
            if near:
                m = np.mean(near, axis=0)
                v = v + m / (np.linalg.norm(m) or 1)
            rows.append(v / (np.linalg.norm(v) or 1))
        matrix = np.stack(rows).astype(np.float32)
        self._contexts = (stamp, matrix)
        return matrix

    def known_word(self):
        """The embedding model's vocabulary test (word -> True/False), or None without one."""
        return getattr(self.emb.active(), "known_word", None) if RULES["names"] else None

    async def _docs_for(self, model: str, results: list) -> np.ndarray:
        texts, keys, out = [], [], [None] * len(results)
        # A result URL can return different snippets for different searches.
        cache_keys = [(model, r.url, hash((r.title, r.content))) for r in results]
        for i, r in enumerate(results):
            key = cache_keys[i]
            if key in self._docs:
                out[i] = self._docs[key]
                self._docs.move_to_end(key)
            else:
                keys.append(i)
                texts.append(f"{r.title}. {r.content}")
        if texts:
            # Match _query's blended space, including the lexical dimensions.
            used, vecs = await self._combine(texts)
            if used != model:
                return np.zeros((len(results), 1), dtype=np.float32)
            for i, vec in zip(keys, vecs):
                out[i] = vec
                self._docs[cache_keys[i]] = vec
            while len(self._docs) > _DOC_CACHE_MAX:
                self._docs.popitem(last=False)
        return np.stack(out) if out else np.zeros((0, 1), dtype=np.float32)

    # ------------------------------------------------------------ results
    def exact_destination(self, q: str) -> dict | None:
        if not (settings.history and settings.personalize) or utility(q) or fragment(q):
            return None
        prefs, dismissed = self.history.sites(), self.history.unrelated_to(q)
        pages = [page for page in self.history.exact_clicks(q, time.time() - 30 * 86400)
                 if public_url(page["url"]) and page["url"] not in dismissed and site_pref(page["host"], prefs) >= 0
                 and page["title"] and not _JUNK_TITLE.match(page["title"].strip())]
        if pages and pages[0]["n"] >= 2 and (len(pages) == 1 or pages[0]["n"] >= 2 * pages[1]["n"]):
            return pages[0]
        return None

    def fast_results(self, q: str, results: list, *, rerank: bool) -> Personal:
        prefs = self.history.sites()
        exact = self.exact_destination(q)
        kept = [r for r in results if site_pref(r.host, prefs) != -2]
        if rerank:
            quality = signals(q, kept)
            scored = []
            for i, result in enumerate(kept):
                rank = W_RANK / (1 + 0.25 * i)
                preference = pref_bonus(site_pref(result.host, prefs), topical_fit(q, result))
                repeat = 0.55 if exact and result.url == exact["url"] else 0.0
                scored.append((rank + quality[i] + 0.12 * topical_fit(q, result) + preference + repeat, result))
            kept = [result for _, result in sorted(scored, key=lambda pair: pair[0], reverse=True)]
        return Personal(results=kept, hidden=[r.host for r in results if site_pref(r.host, prefs) == -2], model="lexical")

    async def personalize(self, q: str, results: list, *, rerank: bool = True, exclude_search: int | None = None) -> Personal:
        """Rerank results and gather history for this query. Never mutates `results` (they are cached)."""
        now = time.time()
        out = Personal(results=list(results))
        prefs = self.history.sites()
        kept = []
        for r in results:
            if site_pref(r.host, prefs) == -2:
                out.hidden.append(r.host)
            else:
                kept.append(r)
        if not q.strip():
            out.results = kept
            return out
        model, qvec, thr, past, sims = await self._past_scores(q)
        out.model = model
        qn = norm(q)
        dismissed = self.history.unrelated_to(q)  # your own corrections beat every score
        mine = not (utility(q) or fragment(q))

        # Related: earlier searches that mean the same, freshest first among equals, then searches
        # from which you opened a page that is among these results (your clicks link them, even when
        # the words don't: an abbreviation, a product's other name).
        related = sorted(((s * (0.85 + 0.15 * _decay(past[k]["last"], now)), k) for k, s in sims.items() if s >= thr), reverse=True)
        q_words = set(words(q))
        picked = [k for _, k in related if set(words(past[k]["q"])) != q_words and k not in dismissed][:5]
        linked = set()
        if mine and kept:
            for k in self.history.queries_that_opened([r.url for r in kept]):
                if k in past and k not in picked and k not in dismissed and len(picked) < 6:
                    picked.append(k)
                    linked.add(k)
        out.related = [{"q": past[k]["q"], "last": past[k]["last"], "dots": closeness(sims.get(k, 0.0), thr),
                        "how": "opened" if k in linked else "meaning"} for k in picked]

        # Visited pages, and site affinity from what was opened after similar searches.
        visits = self.history.visits([r.url for r in kept])
        affinity: Counter = Counter()
        opened: Counter = Counter()
        all_pages, host_clicks = self._click_data() if mine else ([], [])
        for c in host_clicks:
            s = 1.0 if c["norm"] == qn else sims.get(c["norm"], 0.0)
            if s >= thr:
                affinity[c["host"]] += s * _decay(c["at"], now)
                opened[c["host"]] += 1

        if rerank and len(kept) > 1:
            docs = await self._docs_for(model, kept)
            sem = docs @ qvec if docs.shape[1] == qvec.shape[0] else np.zeros(len(kept))
            spread = float(sem.max() - sem.min()) if len(sem) else 0.0
            sem_n = (sem - sem.min()) / spread if spread > 0.05 else np.full(len(kept), 0.5)
            w_sem = W_SEMANTIC if model != "lexical" else 0.10
            scored = []
            quality = signals(q, kept)
            familiar = self.familiar(now) if mine else {}
            exact = self.exact_destination(q)
            for i, r in enumerate(kept):
                rank = 1 / (1 + 0.25 * i)  # the provider's order, independent of page length
                aff = 1 - np.exp(-affinity.get(r.host, 0.0)) if opened[r.host] >= 2 else 0.0
                fit = topical_fit(q, r)
                pref = pref_bonus(site_pref(r.host, prefs), fit)
                revisit = 0.08 if r.url in visits else 0.0
                known = familiar.get(r.host) or familiar.get(r.host.partition(".")[2], 0.0)
                habit = (W_AFFINITY * aff + revisit) * min(1.0, 0.15 + 3 * fit)
                habit += W_FAMILIAR * known * (0.15 + 0.85 * fit)
                if r.url in dismissed:
                    habit = 0.0
                clicked = 0.55 if exact and r.url == exact["url"] else 0.0
                score = W_RANK * rank + w_sem * float(sem_n[i]) + pref + quality[i] + habit + clicked
                scored.append((score, -i, r))
            scored.sort(reverse=True, key=lambda t: (t[0], t[1]))
            kept = [r for _, _, r in scored]

        tagged = []
        for r in kept:
            note = ""
            pref = site_pref(r.host, prefs)
            if pref == 1:
                note = "raised"
            elif pref == -1:
                note = "lowered"
            elif r.url not in dismissed and opened[r.host] >= 2 and affinity.get(r.host, 0) >= 0.8:
                note = "often"
            visit = visits.get(r.url)
            tagged.append(replace(r, visited=visit["last"] if visit else 0.0, personal=note))
        out.results = tagged

        # Recall: pages opened before for searches like this, not already on this page. One page per
        # site (three pages of one site crowded out the page you wanted), and never a page for a
        # different model or version than the one searched ("iphone 15 pro" for "iphone 16 pro").
        on_page = {r.url for r in kept}
        pages = [p for p in all_pages if p["url"] not in on_page and p["url"] not in dismissed
                 and site_pref(p["host"], prefs) != -2 and public_url(p["url"])
                 and norm(p["q"] or "") not in dismissed] if mine else []
        known = self.known_word()
        if pages and RULES["site"]:
            # A search that names a site you use ("mobbin", "deepseek api") is often a way back to it:
            # its most visited page leads the box, whatever the words around it.
            named = {w for w in re.findall(r"[a-z0-9]+", q.casefold()) if len(w) >= 4} | {compact(q)}
            visited = [p for p in pages if site_label(p["host"]) in named]
            if visited:
                top = max(visited, key=lambda p: (p["n"], -len(p["url"]), p["last"]))
                if top["title"] and not _JUNK_TITLE.match(top["title"].strip()):
                    out.recall.append({"url": top["url"], "title": top["title"], "host": top["host"], "last": top["last"],
                                       "q": top["q"] or "", "dots": 5, "n": top["n"]})
        if pages:
            pmodel, pvecs = await self._vectors("page", {p["url"]: f"{p['title']}. {p['snippet']}" for p in pages})
            picks = []
            for p in pages:
                s = float(pvecs[p["url"]] @ qvec) if pmodel == model and p["url"] in pvecs else 0.0
                pq = norm(p["q"] or "")
                via = 1.0 if pq == qn else sims.get(pq, 0.0)
                best = max(s, via * 0.95)
                if best < thr + 0.05:
                    continue
                if pq != qn and different_thing(q, f"{p['title']} {p['q'] or ''}", known):
                    continue
                if not p["title"] or _JUNK_TITLE.match(p["title"].strip()):
                    continue
                picks.append((best * (0.8 + 0.2 * _decay(p["last"], now)), best, p))
            picks.sort(key=lambda t: t[0], reverse=True)
            sites: set[str] = {r["host"] for r in out.recall}
            for _, best, p in picks:
                if p["host"] in sites:
                    continue
                sites.add(p["host"])
                out.recall.append({"url": p["url"], "title": p["title"] or p["host"], "host": p["host"], "last": p["last"],
                                   "q": p["q"] or "", "dots": closeness(best, thr), "n": p["n"]})
                if len(out.recall) == 3:
                    break
        return out

    # ------------------------------------------------------------ history page
    async def search_history(self, q: str, limit: int = 60) -> list[int]:
        """Search ids whose query, or a page opened from it, matches `q` by meaning or by words."""
        return [m["id"] for m in await self.match_history(q, limit)]

    async def match_history(self, q: str, limit: int = 60) -> list[dict]:
        """Like `search_history`, closest first, each with how it matched for the history page:
        `{"id", "dots" (1–5), "how": "words" | "meaning" | "page", "page": title when via a page}`."""
        q = q.strip()
        if not q:
            return []
        entries = self.history.queries()
        if not entries:
            return []
        model, qvec = await self._query(q)
        thr = await self.threshold(model) * 0.85
        qm, qvecs = await self._vectors("q", {e["norm"]: e["q"] for e in entries})
        scores: dict[str, tuple[float, str, str]] = {}
        needle = norm(q)
        for e in entries:
            s = float(qvecs[e["norm"]] @ qvec) if qm == model and e["norm"] in qvecs else 0.0
            how = "meaning"
            if needle in e["norm"] or spelled_alike(q, e["q"]):
                s, how = max(s, 1.0), "words"
            scores[e["norm"]] = (s, how, "")
        pages = self.history.pages()
        if pages:
            pm, pvecs = await self._vectors("page", {p["url"]: f"{p['title']}. {p['snippet']}" for p in pages})
            for p in pages:
                if not p["q"]:
                    continue
                s = float(pvecs[p["url"]] @ qvec) * 0.95 if pm == model and p["url"] in pvecs else 0.0
                if needle in (p["title"] or "").casefold():
                    s = max(s, 0.95)
                key = norm(p["q"])
                if s > scores.get(key, (0.0,))[0]:
                    scores[key] = (s, "page", p["title"] or p["host"])
        ranked = sorted(((v[0], k) for k, v in scores.items() if v[0] >= thr), reverse=True)
        norms = [k for _, k in ranked][:limit]
        if not norms:
            return []
        marks = ",".join("?" * len(norms))
        rows = self.history._q(f"SELECT id, norm FROM searches WHERE norm IN ({marks}) ORDER BY last_at DESC", tuple(norms))
        order = {k: i for i, k in enumerate(norms)}
        out = []
        for r in sorted(rows, key=lambda r: order[r["norm"]])[:limit]:
            s, how, page = scores[r["norm"]]
            out.append({"id": r["id"], "dots": closeness(min(s, 1.0), thr), "how": how, "page": page})
        return out

    async def topics(self, limit: int = 8) -> list[dict]:
        """History grouped by meaning (average-linkage clustering on query vectors), biggest first.
        Kept until history changes, so moving around the history page doesn't regroup it."""
        rows = self.history.queries()
        stamp = (self.history.version, len(rows), max((r["last"] for r in rows), default=0), self._name())
        if self._topics and self._topics[0] == stamp:
            return self._topics[1][:limit]
        entries = sorted((e for e in rows if not fragment(e["q"]) and not utility(e["q"])),
                         key=lambda e: e["last"], reverse=True)[:1500]
        out: list[dict] = []
        if len(entries) >= 3:
            model, vecs = await self._vectors("q", {e["norm"]: e["q"] for e in entries})
            entries = [e for e in entries if e["norm"] in vecs]
            cutoff = await self.threshold(model) + TOPIC_MARGIN
            matrix = np.stack([vecs[e["norm"]] for e in entries]) if entries else np.zeros((0, 1))
            matrix /= np.linalg.norm(matrix, axis=1, keepdims=True).clip(1e-9)
            groups = await asyncio.to_thread(average_linkage, matrix @ matrix.T, cutoff)
            for group in groups:
                if len(group) < 2:
                    continue
                group.sort()  # entries are freshest first
                items = [entries[i] for i in group]
                sub = matrix[group]
                central = items[int((sub @ sub.mean(axis=0)).argmax())]
                counts = Counter(w for e in items for w in set(words(e["q"])) if len(w) > 1 and not w.isdigit())
                common = {w for w, n in counts.most_common(2) if n >= max(2, (len(items) + 1) // 2)}
                # The two most shared words, in the order the most typical search uses them ("gaming monitor").
                label = [w for w in dict.fromkeys(words(central["q"])) if w in common]
                label += sorted(common - set(label))
                out.append({"label": " ".join(label) if label else central["q"],
                            "queries": [e["q"] for e in items[:6]], "size": len(items),
                            "searches": sum(e["n"] for e in items), "last": items[0]["last"]})
            out.sort(key=lambda t: (t["size"], t["last"]), reverse=True)
        self._topics = (stamp, out)
        return out[:limit]
