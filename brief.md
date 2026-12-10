# Brief: polish Archer to daily-driver quality

Personal tool, but held to the standard of any shipped product. It will be the default search engine.

## Requirements
- R1 Movie and other entity panels appear for sequel queries ("dune 3"). DONE: wiki._norm_tokens folds 3 / three / III.
- R2 Results page polish: no dead gap above the first result; the right column at 1440 is used or the layout is balanced when there is no panel; duplicate results collapsed; result meta line (engines) quieter and not monospace.
- R3 Knowledge panels: replace tiny all-caps tracked labels with sentence-case labels at a readable size; keep the card system's forms.
- R4 Setup and companion app: same label treatment; replace the icon-topped card row on the welcome screen; tighten the Browser step.
- R5 Default search engine, guided 2-click: rely on the browser's own OpenSearch auto-discovery. Archer opens the exact settings page, the user clicks Activate and Make default, no pasting. The setup screen shows live whether it worked. Manual paste stays as a fallback.
- R6 Existing tests pass (`uv run python -m pytest -q`).
- R7 Look-and-fix loop: screenshots at 1440 / 768 / 390 of every changed surface, critique, fix.
- R8 At the end, copy every changed file into the installed Archer (AppData\Local\Programs\Archer) and restart it (user approved: "patch with all edits later").

## Constraints
- Keep the existing dark theme, brand mark and palette tokens (restyle, not rebrand).
- Rules in CLAUDE.md: strict CSP (no inline scripts), DOM-only JS, 127.0.0.1 binding, no paid AI on GET.
- Avoid burst live searches; prefer the fixture servers (:4754 heroes, :4790 companion).
- No em dashes in user-facing copy.

## Assumptions
- [assumed] "Polish" means visual and interaction quality, not new features, except R5.

## AI accounts (2026-12-06)
- R9 ChatGPT: the OpenAI provider's first option is "Sign in with ChatGPT" (OpenAI's open-source token-sharing flow: dynamic client, PKCE, 127.0.0.1 loopback, Responses API with store:false stream:true). Tokens stay in data/, never sent to the page.
- R10 Claude: the Claude provider's first option is "Use your Claude plan" through the installed, unmodified `claude` CLI (`claude -p`), with sign-in via `claude auth login`. API-key env vars are stripped so it bills the plan.
- R11 Each of the two shows "or use an API key instead" as a quieter secondary choice; existing key users keep working (auth auto = key when a key is saved).
- R12 Gemini provider (Google AI Studio key, OpenAI-compatible endpoint, free tier), card + key field + models.
- R13 Planning (tool calls) and streamed answers work through all three new routes; errors are worded for the person.
- R14 Status is live in the companion app and setup wizard (signed in as, plan granted, CLI missing / signed out), with sign in / sign out.
- R15 Tests cover resolve/readiness, the Responses and CLI stream parsers, Gemini settings, and the UI renders.
- R16 Checked in the browser at 1440/768/390, then patched into the installed Archer.

## AI Mode and panel polish (separate session, 2026-12-06)
Another session owns AI accounts (R9-R16): this one leaves ai_provider.py, chatgpt_auth.py, claude_cli.py, companion*, settings*, config.py alone.
- A1 Answers know today's date: no "2026 flagship" for a 2025 phone; say when a newer successor or later season exists in the evidence; state how old time-sensitive evidence is.
- A2 Home market first: country and currency always reach the model; prices and availability for the home country when the evidence has them, otherwise say the local price wasn't found.
- A3 Summary answers plainly when verified sources back it (no "According to the reviews retrieved"), at most ~45 words.
- A4 No padding: a callout or limitation never repeats the summary; a limitation only when it changes the decision, one sentence, never a list of unread sources.
- A5 Stronger sources first: reputable outlets and official pages rank above SEO blogs for reading and citing; recent pages win on time-sensitive questions.
- A6 House style in answers: plain punctuation (no em dashes), sentence-case headings, concrete figures, no hype words.
- A7 Source list: drop the boilerplate "page may omit inaccessible content" line under every source.
- F1 Upcoming film: "Releasing" with the date and how far away (not "Released"); dates prefer the home country's release.
- F2 Upcoming or in-cinema film: "Where to watch" becomes a tickets panel (home-country booking sites plus showtimes); a streaming-original shows "Coming to <service>"; nothing pretends it can be streamed yet.
- P1 Polish pass over the hero gallery (:4754) at 1440/768/390; fix what reads broken or unfinished.
- P2 Tests pass; answer cache version bumped so old answers don't replay.
