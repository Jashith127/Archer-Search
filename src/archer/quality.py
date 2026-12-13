"""Cheap result-quality signals for reranking: no network, no model, microseconds per page.

`signals(q, results)` returns one adjustment per result, added to the personalization score.
  * engine agreement: a result several engines returned independently is likelier to be good
  * duplicates: the same page under another URL (www, trailing slash, AMP, tracking query) is pushed down
  * freshness: only when the query asks for recent things ("latest", "news", "today", this year)
  * site name: a search that is a site's name ("hostinger", "skiplagged") puts that site first; a
    short search that names one among other words ("discord phoenix reddit") nudges it up
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from functools import lru_cache
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit

# Scale: the provider's rank is worth 0.6/(1+0.25·i), so neighbouring places differ by 0.12, 0.08, 0.06, …
# SearXNG already orders by how many engines agreed, so agreement is only a nudge (it would double count).
# Freshness can lift a new page over its neighbour but never over a raised site (±0.35) or a strong match.
W_AGREE = 0.015      # per extra engine, up to AGREE_MAX
AGREE_MAX = 0.03
DUP_PENALTY = -0.10  # about two places down from where the duplicate sat
W_FRESH = 0.10
# A search that is exactly a site's name is a way to that site (navigational): enough to lift it
# over the two places above it. A site named among a few other words gets a nudge of about one place.
W_SITE_IS_QUERY = 0.25
W_SITE_IN_QUERY = 0.08
SITE_WORDS_MAX = 4
_TLDS = {"com", "org", "net", "co", "in", "io", "ai", "app", "dev", "uk", "me", "tv", "gg", "so", "xyz", "edu", "gov", "us", "de"}

# Words that mean "recent" on their own; "new", "live", "results" and "update" were left out because
# they appear in names and how-tos ("new york", "live stream", "update windows").
_FRESH_WORDS = re.compile(r"\b(latest|news|today|tonight|yesterday|this (?:week|month|year)|breaking|"
                          r"release date|score|standings|price)\b", re.I)
_AMP = re.compile(r"(/amp/?$|^amp\.|\.amp\.html$)")


def wants_fresh(q: str) -> bool:
    return bool(_FRESH_WORDS.search(q)) or str(datetime.now().year) in q


def canonical(url: str) -> str:
    """A page's identity with the noise removed: host without www/amp, path without a trailing slash or amp suffix."""
    p = urlsplit(url)
    host = _AMP.sub("", p.netloc.lower()).removeprefix("www.")
    path = _AMP.sub("", p.path.rstrip("/"))
    # Keep identity-bearing parameters (video IDs, product variants, search terms).
    params = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
              if not k.lower().startswith("utm_") and k.lower() not in {"utm", "gclid", "fbclid", "msclkid"}]
    return f"{host}{path}" + ("?" + urlencode(params) if params else "")


@lru_cache(maxsize=16384)
def site_label(host: str) -> str:
    """The name a site's address spells: platform.deepseek.com -> deepseek, mobbin.com -> mobbin."""
    labels = host.lower().removeprefix("www.").split(".")
    while len(labels) > 1 and labels[-1] in _TLDS:
        labels.pop()
    return labels[-1] if labels else ""


def site_named(q: str, host: str) -> float:
    """How strongly the query names this result's site: W_SITE_IS_QUERY, W_SITE_IN_QUERY or 0."""
    label = site_label(host)
    if len(label) < 3:
        return 0.0
    words = re.findall(r"[a-z0-9]+", q.casefold())
    if "".join(words) == label:
        return W_SITE_IS_QUERY
    if len(words) <= SITE_WORDS_MAX and len(label) >= 4 and label in words:
        return W_SITE_IN_QUERY
    return 0.0


def destination_evidence(q: str, result) -> float:
    """Boost an explicitly named site only when the specific destination also matches."""
    if result.host == "formula1.com":
        from archer.sources.f1 import official_driver_matches

        if official_driver_matches(q, result.url):
            return 0.34
    label = site_label(result.host)
    query = _name_words(q)
    for i in range(len(query)):
        for size in (1, 2, 3):
            if len(label) < 4 or "".join(query[i:i + size]) != label:
                continue
            wanted = set(query[:i] + query[i + size:])
            path = urlsplit(result.url).path.strip("/")
            subdomain = result.host.partition("." + label + ".")[0] if "." + label + "." in result.host else ""
            if not wanted or not (path or subdomain):
                return 0.0
            # An issue tracker is a poor default reference for an API lookup.
            if subdomain in {"bugs", "issues", "tracker"} and not (
                    wanted & {"bug", "bugs", "issue", "issues", "error", "tracker", "regression"}
                    or any(token.isdigit() for token in wanted)):
                return 0.0
            addressed = set(_name_words(f"{subdomain} {path}"))
            titled = set(_name_words(result.title))
            if subdomain in {"docs", "developer", "learn"} and wanted & addressed and (
                    wanted <= addressed | titled | set(_name_words(result.content[:500]))):
                return 0.46
            if wanted <= addressed | titled:
                return 0.34 + 0.1 * len(wanted & addressed) / len(wanted)
            return 0.0
    return 0.0


def _name_words(text: str) -> list[str]:
    folded = unicodedata.normalize("NFKD", text.casefold()).encode("ascii", "ignore").decode()
    return ["docs" if word == "documentation" else word for word in re.findall(r"[a-z0-9]+", folded)]


def joined_pairs(q: str) -> dict[str, tuple[str, str]]:
    """Adjacent query words as a page may write them, run together: "vision quest" -> visionquest.

    Titles name things as one word ("VisionQuest", "PlayStation", "YouTube") that people type as two,
    and a word-set match then finds neither half."""
    words = re.findall(r"[a-z0-9]+", q.casefold())
    return {a + b: (a, b) for a, b in zip(words, words[1:])
            if len(a) >= 2 and len(b) >= 2 and not (a.isdigit() and b.isdigit())}


def joined_spelling(q: str, titles: list[str], least: int = 2) -> str:
    """How the pages write two adjacent query words as one name: "vision quest" with result titles
    saying "VisionQuest" gives "VisionQuest". It must appear in `least` titles; the commonest
    capitalisation wins. "" when no pair is written that way."""
    pairs = joined_pairs(q)
    if not pairs:
        return ""
    seen: Counter = Counter()
    for title in titles:
        for word in set(re.findall(r"[A-Za-z0-9]+", title)):
            if word.casefold() in pairs:
                seen[word] += 1
    by_name: Counter = Counter()
    for word, n in seen.items():
        by_name[word.casefold()] += n
    name = next((k for k, n in by_name.most_common() if n >= least), "")
    return max((w for w in seen if w.casefold() == name), key=lambda w: seen[w]) if name else ""


def with_compounds(found: set[str], pairs: dict[str, tuple[str, str]]) -> set[str]:
    """`found` (a page's words) plus both halves of every joined query pair it contains."""
    extra = {half for joined, both in pairs.items() if joined in found for half in both}
    return found | extra if extra else found


def topical_fit(q: str, result) -> float:
    """Fraction of query words found in the destination identity, excluding snippet boilerplate."""
    words = set(re.findall(r"[a-z0-9]{2,}", q.casefold()))
    parts = urlsplit(result.url)
    destination = set(re.findall(r"[a-z0-9]{2,}", f"{parts.hostname} {parts.path} {result.title}".casefold()))
    destination = with_compounds(destination, joined_pairs(q))
    return len(words & destination) / len(words) if words else 0.0


def _age_days(date: str, now: datetime) -> float | None:
    if not date:
        return None
    try:
        d = datetime.fromisoformat(date.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return max(0.0, (now - d).total_seconds() / 86400)


def signals(q: str, results: list, *, now: datetime | None = None) -> list[float]:
    now = now or datetime.now(timezone.utc)
    fresh = wants_fresh(q)
    seen: set[str] = set()
    out = []
    for r in results:
        adj = min(AGREE_MAX, W_AGREE * max(0, len(r.engines) - 1)) + site_named(q, r.host) + destination_evidence(q, r)
        key = canonical(r.url)
        if key in seen:
            adj += DUP_PENALTY
        seen.add(key)
        if fresh:
            age = _age_days(r.date, now)
            if age is not None:
                adj += W_FRESH * (1 / (1 + age / 30))  # a month old earns half, a year old almost nothing
        out.append(adj)
    return out
