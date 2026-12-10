"""How well does Archer rank the page you actually wanted? Measured on your own browser history.

Takes your recent web searches (Google, DuckDuckGo, Brave, Archer) that ended with a page opened
from them, asks SearXNG for each one, and finds where that page landed:

  * per engine, so you can see which engines find what you were after;
  * in SearXNG's own order, and after Archer's personalization using only the history from
    *before* the held-out searches (so a search's own click never helps rank it).

A hit is the same page (`quality.canonical`); a site hit is the same site. Reported as hit@1,
hit@3, hit@10 and MRR (mean reciprocal rank: 1 for first place, 1/2 for second, 0 when missing).

    uv run python scripts/eval_ranking.py                 # Helium, last 14 days held out, 40 searches
    uv run python scripts/eval_ranking.py --days 21 --n 60 --engines "duckduckgo,google cse,brave,bing"

SearXNG replies are kept in --cache (data/eval-ranking-cache.json by default), so a re-run after
changing ranking code sends nothing. New queries are spaced --gap seconds apart, since upstream
engines rate-limit quickly. Everything stays on this computer except the queries SearXNG sends
to its engines, as with any search.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path

import httpx

from archer import browser_history as bh
from archer import history as history_mod
from archer.config import DATA_DIR, settings
from archer.history import History, norm
from archer.personalize import Personalizer
from archer.quality import canonical
from archer.searxng import DISABLED_ENGINES, _to_result

WEB = ("google.", "duckduckgo.com", "search.brave.com", "bing.com", "archer.localhost", "localhost", "127.0.0.1")
NOT_A_RESULT = ("chatgpt.com", "claude.ai", "google.com", "gemini.google.com", "perplexity.ai")


def _host_in(url: str, hosts: tuple[str, ...]) -> bool:
    host = canonical(url).split("/")[0]
    return any(host == h or host.endswith("." + h) for h in hosts)


def held_out(snap: bh.Snapshot, cutoff: float, n: int) -> list[dict]:
    seen, out = set(), []
    for s in reversed(snap.searches):
        if s["at"] < cutoff:
            break
        if not any(w in s["engine"] for w in WEB):
            continue
        targets = [o for o in s["opened"] if not _host_in(o["url"], NOT_A_RESULT)]
        if not targets or norm(s["q"]) in seen:
            continue
        seen.add(norm(s["q"]))
        out.append({"q": s["q"], "at": s["at"], "targets": [o["url"] for o in targets]})
        if len(out) == n:
            break
    return out


def rank_of(urls: list[str], targets: list[str]) -> tuple[int, int]:
    """(1-based rank of the first exact page hit, of the first same-site hit); 0 when absent."""
    want = {canonical(t) for t in targets}
    sites = {canonical(t).split("/")[0] for t in targets}
    page = next((i + 1 for i, u in enumerate(urls) if canonical(u) in want), 0)
    site = next((i + 1 for i, u in enumerate(urls) if canonical(u).split("/")[0] in sites), 0)
    return page, site


def summary(ranks: list[int]) -> str:
    n = len(ranks) or 1
    hit = lambda k: sum(1 for r in ranks if 0 < r <= k) / n
    mrr = sum(1 / r for r in ranks if r) / n
    return f"hit@1 {hit(1):5.0%}  hit@3 {hit(3):5.0%}  hit@10 {hit(10):5.0%}  MRR {mrr:.3f}"


async def fetch(cases: list[dict], cache: dict, url: str, engines: str, gap: float, extra: dict) -> None:
    async with httpx.AsyncClient(timeout=20) as client:
        for i, c in enumerate(cases):
            key = f"{engines}|{c['q']}"
            if key in cache:
                continue
            r = await client.get(f"{url}/search", params={"q": c["q"], "format": "json", "engines": engines,
                                                          "timeout_limit": 4, "disabled_engines": DISABLED_ENGINES} | extra)
            data = r.json()
            cache[key] = {"results": data.get("results", []), "unresponsive": data.get("unresponsive_engines", [])}
            print(f"  fetched {i + 1}/{len(cases)}: {len(cache[key]['results'])} results"
                  + (f", unresponsive {cache[key]['unresponsive']}" if cache[key]["unresponsive"] else ""), file=sys.stderr)
            limited = [e for e, why in cache[key]["unresponsive"] if any(w in why.lower() for w in ("captcha", "too many", "suspended", "denied"))]
            if limited:
                # Stop at the first limit: more queries only lengthen the suspension, and they would
                # also slow your real searches, which share these engines.
                del cache[key]
                sys.exit(f"Stopped: {', '.join(limited)} rate-limited. Cached replies are kept; run again later.")
            await asyncio.sleep(gap)


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--browser", choices=sorted(bh.PROFILES))
    ap.add_argument("--days", type=float, default=14, help="hold out searches from the last N days")
    ap.add_argument("--n", type=int, default=25, help="how many held-out searches")
    ap.add_argument("--engines", default="duckduckgo,google cse,brave,wikipedia")
    ap.add_argument("--score-engines", default="duckduckgo,google cse,brave,wikipedia",
                    help="score only results from these engines (the ones your SearXNG uses), whatever was fetched")
    ap.add_argument("--language", default=settings.search_language or "en-IN")
    ap.add_argument("--safesearch", type=int, default=1 if settings.safesearch is None else settings.safesearch)
    ap.add_argument("--searxng", default=settings.searxng_url)
    ap.add_argument("--gap", type=float, default=8, help="seconds between new SearXNG queries")
    ap.add_argument("--cache", type=Path, default=DATA_DIR / "eval-ranking-cache.json")
    ap.add_argument("--offline", action="store_true", help="score cached replies only; send nothing")
    ap.add_argument("--show", action="store_true", help="print each search's ranks")
    args = ap.parse_args()

    found = bh.find_history(args.browser)
    if not found:
        sys.exit("No browser history found.")
    cutoff = time.time() - args.days * 86400
    cache = json.loads(args.cache.read_text(encoding="utf-8")) if args.cache.is_file() else {}
    cases = held_out(bh.read(found[1]), cutoff, args.n)
    if args.offline:
        cases = [c for c in cases if f"{args.engines}|{c['q']}" in cache]
    print(f"{len(cases)} held-out searches from {bh.LABELS[found[0]]}, last {args.days:g} days", file=sys.stderr)
    try:
        if not args.offline:
            extra = {k: v for k, v in (("language", args.language), ("safesearch", args.safesearch)) if v not in ("", None)}
            await fetch(cases, cache, args.searxng.rstrip("/"), args.engines, args.gap, extra)
    finally:
        args.cache.write_text(json.dumps(cache), encoding="utf-8")

    with tempfile.TemporaryDirectory() as tmp:
        store = History(Path(tmp) / "h.sqlite3")
        counts = bh.store(store, bh.read(found[1], until=cutoff))
        print(f"history before the cutoff: {counts['searches']} searches, {counts['opened']} opened, {counts['pages']} pages",
              file=sys.stderr)
        empty = Personalizer(History(Path(tmp) / "empty.sqlite3"))
        learned = Personalizer(store)
        per_engine: dict[str, list[int]] = {}
        raw, plain, personal, raw_site, personal_site = [], [], [], [], []
        for c in cases:
            got = cache[f"{args.engines}|{c['q']}"]
            live = set(args.score_engines.split(","))
            results = [r for r in (_to_result(x) for x in got["results"]) if r and live & set(r.engines)]
            urls = [r.url for r in results]
            page, site = rank_of(urls, c["targets"])
            raw.append(page)
            raw_site.append(site)
            every = [r for r in (_to_result(x) for x in got["results"]) if r]
            for engine in args.engines.split(","):
                mine = [r.url for r in every if engine in r.engines]
                per_engine.setdefault(engine, []).append(rank_of(mine, c["targets"])[0] if mine else 0)
            a = await empty.personalize(c["q"], results)
            b = await learned.personalize(c["q"], results)
            plain.append(rank_of([r.url for r in a.results], c["targets"])[0])
            p_page, p_site = rank_of([r.url for r in b.results], c["targets"])
            personal.append(p_page)
            personal_site.append(p_site)
            if args.show:
                print(f"{page:3d} -> {p_page:3d}  {c['q'][:60]}")
        store.close()
        empty.history.close()

    print(f"\nSame page ({len(cases)} searches)")
    print(f"  SearXNG order            {summary(raw)}")
    print(f"  Archer, no history       {summary(plain)}")
    print(f"  Archer, with history     {summary(personal)}")
    print("Same site")
    print(f"  SearXNG order            {summary(raw_site)}")
    print(f"  Archer, with history     {summary(personal_site)}")
    print("Each engine alone, same page")
    for engine, ranks in per_engine.items():
        print(f"  {engine:24s} {summary(ranks)}")


if __name__ == "__main__":
    history_mod.DB_PATH = Path(tempfile.gettempdir()) / "archer-eval-unused.sqlite3"  # never the real store
    asyncio.run(main())
