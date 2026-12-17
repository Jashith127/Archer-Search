**Archer v0.5.1 makes it easier to find the right recording and play it from search.** Try a song title followed by the artist, or include “remix” or “live” when you want a specific version. On wide screens, web results now sit on the left, with Balanced answers and pages you found before on the right. The companion also gives you live SearXNG controls and an optional budget for Brave Search.

Download **ArcherSetup.exe** below to install or update on Windows 10 or 11. Setup keeps your existing settings and data.

Items marked **[v0.5]** shipped between v0.4 and v0.5 and fill gaps in the previous release notes. Unmarked items are new in v0.5.1.

## Added

- **SearXNG monitor.** Open Search in the companion to see uptime, latency, the installed release and resting engines. Start, stop, restart, test or update SearXNG, switch individual engines on or off and check a recent log with search terms removed.
- **Brave Search controls.** Choose whether Brave comes before or after DuckDuckGo when SearXNG needs a fallback. Paid fallback is off by default. Set a monthly limit, enter earlier usage or sync usage with a read-only admin key.
- **Helium search estimate.** Count searches in your default profile locally to help choose a monthly budget.
- **[v0.5] Search controls.** Open the Classic, Balanced and AI menu with Alt+M. Copy a result link directly or use the shortcut to open a site when Archer identifies a destination.
- **[v0.5] AI accounts.** Sign in with ChatGPT or connect a Claude plan through Claude Code. API keys remain available.
- **[v0.5] Film releases.** Upcoming and newly released films can show opening dates, booking links, showtimes or the streaming service carrying the premiere.

## Improved

- **Song recognition.** Archer compares Spotify, Apple Music, lyrics pages and official YouTube results. It recognizes artist-first searches, “title by artist”, lyrics searches and titles in non-Latin scripts, even without a Wikipedia article.
- **Player startup.** A clear, playable match can skip the wait for Wikipedia. Archer reuses track IDs from the results, starts audio embeds eagerly and shows a loading message or a direct link while the player opens. YouTube still waits for a click.
- **Results layout.** On wide screens, the right column holds Balanced answers, the AI prompt and “You found these before”. The AI prompt uses the same icons as the mode menu. The header and answer share a dot animation while loading.
- **[v0.5] Search and sports cards.** Tall cards open in a compact view with an option to expand. The Grand Prix preview scales down the circuit to make room for the podium. Cast grids follow the first results.
- **[v0.5] AI Mode.** Compare, Explain and Find sources start editable questions. A row of dots tracks research steps, the question box stays within reach and the source list marks pages Archer read.
- **[v0.5] History.** Jump to a day from the date strip, see search counts at a glance and manage site preferences beside the timeline.
- **[v0.5] Companion and setup.** Search settings by name or select a stage in the diagram showing how a search travels. First-run setup shows each of its seven steps with a changing pixel icon and progress strip.
- **[v0.5] Personal results.** Site-name matches and familiar destinations influence ranking. Search results also help distinguish a song from an album or TV series, and a race from a similarly named game.

## Fixed

- **Wrong recordings.** Track selection now checks the title, artist and version. A snippet mentioning the artist is no longer enough to select a different recording. Lyrics use the same matching rules.
- **Hidden players.** Song panels no longer cut off the audio player below the video on narrow screens. Songs with a known Spotify track can show an embedded player alongside the direct link.
- **False rate-limit warnings.** An empty SearXNG page with some unavailable engines no longer puts the whole provider into cooldown.
- **[v0.5] AI follow-ups.** Short follow-up questions use the preceding conversation when Archer prepares a new search.

## Removed

- The extra boxes inside Balanced answers. Headings and spacing now separate the parts of a single answer.
- Album links as substitutes for a song’s track player.
- The old README download links pinned to v0.1. The Windows download now follows the latest release.
