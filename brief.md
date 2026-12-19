# Brief: the companion as a real Windows app

Source of truth for this task. The final gate ticks every line below against the running build.

## Problem

`window.open_app` opened `/app` as `<browser> --app=<url>` in the user's own browser profile, so
the window belonged to Helium or Edge: their taskbar group and icon, their shortcuts, menus and
extensions. An earlier attempt (DeepSeek) added `window/src/Window.cs`, a frameless WebView2 host
that the pages draw controls for. It ran, but: resizing only through 5 px page strips, the whole
page scrolled under a full-height scrollbar, pinning launched the exe with no arguments (a usage
dialog), Quit left an orphaned window on a dead page, a server restart showed WebView2's error
page, nothing built or shipped the exe, and debug probes and screenshots were left in `window/`.

## Decisions (made by the user)

- Shell: native WebView2 host (`ArcherWindow.exe`), built with Windows' own `csc`, as the installer is.
- Scope: the window plus app behaviours in the pages; no redesign of the panes.

## Requirements

- R1 Own taskbar entry and icon: AppUserModelID `Archer.Companion`, Archer's icon, the page title in
  Alt-Tab, and pinning works (a pinned button relaunches through `archerw.exe`).
- R2 Single instance per Archer address: tray, Start menu, `archer`, `archer --open` and setup focus
  the open window (restoring it if minimised) and move it to the requested pane.
- R3 Remembers size, place and maximised state in `data/window.json`; a place that is now off
  screen comes back centred. Nothing in the registry.
- R4 Works with Helium closed or no Chromium browser at all: only the WebView2 runtime is needed.
  Fallbacks: Chromium `--app` with a throwaway profile, then the default browser.
- R5 App behaviours: no browser context menu (fields keep cut/copy/paste), no browser shortcuts or
  zoom, labels not selectable (fields, code and values are), external links and the search box open
  in the default browser, the pane scrolls under a fixed title bar instead of the page scrolling.
- R6 A native-feeling frame: Windows' own resize borders and corner, drag, double-click to maximise,
  right-click system menu, Aero Snap, rounded corners and shadow; caption buttons in Windows' size
  and place, dimmed when the window is inactive.
- R7 Lifecycle: Quit from the tray closes the window; a restart or a server that is down shows the
  splash mark and reconnects by itself, never WebView2's error page.
- R8 Startup speed path kept: the window opens on `static/splash.html` before the app imports.
- R9 Shipped: `scripts/install.ps1` builds it, `ArcherSetup.exe` carries it into `bin/`, the
  installer and uninstaller stop it like the rest of Archer.

## Constraints

- C1 Server stays on 127.0.0.1 behind `TrustedHostMiddleware`; only Archer's origin loads in the window.
- C2 Strict CSP kept: no inline scripts in Archer's pages (host-injected scripts are not page scripts).
- C3 No new Python dependency. C# 5 only (the .NET Framework compiler).
- C4 Tests use temporary paths; `uv run pytest` passes.
- C5 `CLAUDE.md` and `concept-note.md` record the decision.
- C6 No em dashes in prose written for this task.

## Done when (checked by running it)

- D1 Taskbar screenshot: Archer's own button, not grouped with a browser.
- D2 Second launch: one window, focused, on the requested pane.
- D3 Resize, move, close, relaunch: same size and place; maximised comes back maximised.
- D4 Resize from left, right, bottom and top edges and corners; double-click the header maximises.
- D5 Kill the server: splash shows; start it again: the page comes back. Tray Quit closes the window.
- D6 `--browser-window` path still opens a window.
- D7 Screenshots at 1440, 1024 and minimum size look right.

## Personal search improvements
- Measure time to useful results against the one-second p95 target.
- Keep search fallback free, honor throttling and keep suggestions separate.
- Select existing sport and music cards for the intended entity and preserve explicit alternatives.
- Preserve local personalization and prioritize the intended website.
- Provide formatted practical answers and evidence-based comparisons while preserving Archer's visual language.

## Archer search improvements, December 2026
- [x] Measure and improve time to usable links.
- [x] Keep homepage, setup, visual settings and F1 cards intact. Polish the search results.
- [x] Improve relevance and recovery from provider failure.
- [x] Improve AI evidence and answer usefulness.
- [x] Keep SearXNG and improve ranking locally, as clarified.
- [x] Run regression tests and review 1440, 768 and 390 px renders.

Verification on the installed build and the isolated test servers

- Timed five Chromium navigations through local SearXNG, Classic, history and personalization off. In order, Python pathlib rename, Monaco GP, GitHub, green screen key Premiere Pro and a repeat of the first. First visible web link in milliseconds, baseline 1312, 903, 835, 1049, 31. Final 994, 793, 700, 888, 118. Median 903 to 793. Small sample only, including one slower repeat.
- 629 Python tests passed. Browser fixtures passed for site filtering, navigation, cards and simulated AI answers. Installed build verified on port 4747, all 14 application files match. The Python query returned 24 links, with raised YouTube first and the docs second.
- Design review, Achromatic ledger, seed 2037776486, existing dark DM Sans palette, no redraw. The site selector maps the first 30 web links onto Archer's dots. Before, low contrast, unused space and mobile mode controls missing. After, the selector uses the desktop margin, domains are readable and mobile users have mode controls. Inspector went from two failures and two warnings to zero at all three widths. Subjective scores, design 8, usability 8, creativity 8, content 8. The mobile site list still needs horizontal scrolling on long lists.

## Archer UI redesign
- [x] Commit the prior tracked changes before UI work (8426a76).
- [x] Preserve homepage layout and behavior (home template and composer untouched; workspace assets stay off the homepage).
- [x] Redesign results, media, custom cards and AI workspace (horizontal header by request, December 13).
- [ ] Redesign history, companion settings and setup (history verified; companion and setup unchanged this round, not re-reviewed).
- [x] Keep the pixel mark, dot field, DM Sans, quiet dark materials and interactive visualizations.
- [x] Verify navigation and core interactions, review at 1440, 768 and 390 px, refine and recheck.

User direction, December 13: navigation goes back to horizontal (query row, then result types), with more character,
and the Classic / Balanced / AI switcher becomes a dropdown in the search bar that shows the mode the next search uses.

Verified on isolated fixtures (4749 AI, 4752 history, 4759 gated personal search, 4765 race and AI):
- 629 Python tests pass. history.browser.cjs passes. personal_search.browser.cjs passes gated, and with
  ARCHER_ACCEPTANCE (19 PASS lines, AI fixtures chosen through the dropdown).
- Dropdown: Alt+M opens, arrows move focus with zero AI requests, Escape returns focus to the trigger,
  Balanced runs one answer and is remembered, AI moves the switcher into AI Mode's top bar, no overflow at 1440/768/390.
- Monaco GP card: whole circuit and podium above "Show full card" at 1440; full map and race summary on phones.

## AI Mode redesign, December 13

User direction: redesign AI Mode's UX and UI in Archer's own language. Keep the staggered reveal, the dot skeleton
and the letter-decode reveal. Remove the doubled web-results ways out (the "AI Mode / All results" tabs and the rail's
list button) and the Quick / Research switch. AI settings may stay, in one place.

- [x] A1 One shell shared with the results page: frame, 60 px bar with the Archer mark and name, one sheet (15 px radius).
- [x] A2 One way out: the Classic / Balanced / AI switcher in the bar. No tabs, no icon rail, no list button.
- [x] A3 No depth switch: AI Mode always researches; Balanced is the quick tier. No stale "compact" preference applied.
- [x] A4 AI settings in one place (the bar), opening the existing consent dialog. No per-turn settings button.
- [x] A5 Each turn: the question as the heading, a dot-cell trace of the research steps (expandable), the answer, actions, follow-ups.
- [x] A6 Sources beside the answer at 1101 px and up (the results page's right-rail language); a drawer from the composer below that.
- [x] A7 Welcome: chevron in the dot field, a direct question, starters and the composer grouped, no empty sources box.
- [x] A8 Kept: staggered reveal, dot skeleton, decode reveal, citations, compare, follow-ups, calculators, stop, restore.
- [x] A9 No overflow and usable at 1440, 768 and 390; reduced motion respected; keyboard focus visible.
  (Overflow 0 at 390. Reduced-motion rules added for the new live dots; not separately screenshotted.)
- [x] A10 House rules: no gradients, glows, glass, coloured left-border blocks, monospace labels, uppercase tracking.
- [x] A11 Tests: pytest passes; tests/ai.browser.cjs passes (updated only where the removed controls were used).

Verified December 13 on the AI fixture (4749): 637 Python tests pass; tests/ai.browser.cjs and
tests/personal_search.browser.cjs pass; design inspector 0 FAIL 0 WARN at 1440/768/390 on /ai; lint clean on the
template, two allowed shadow warnings in the CSS (the settings popover and the sources drawer float).
ai.browser.cjs changes: Classic through the switcher replaces the removed "All results" tab; new checks for no tabs,
no depth switch, trace dots and the bar's AI settings; the Stop step asks a fresh question (a saved answer
for the old one came back instantly, leaving nothing to stop); usage reads the first of its two displays.

## Archer Home customization

- H1: Open Customize Home from the default page and from the companion app.
- H2: Preview draft settings on the real Home layout before saving.
- H3: Offer Search and AI, Search only, and AI Mode only.
- H4: Offer the original background, a solid color, an uploaded photo, and Archer's rounded-square dot treatment for that photo.
- H5: Independently control the bottom dot animation, Archer logo, and greeting visibility. Allow custom greeting and secondary text.
- H6: Apply changes on Save, persist locally, and provide a way to restore defaults.
- H7: Verify the feature at 1440, 768, and 390 px and exercise saved Home behavior.

## Companion Home, Start page and shortcuts (December 17)

Decisions from the user: the bento's customizer card is a link into a second layer of the Home
pane, not a top-level pane; Home becomes Overview; Customize Home becomes Start page; eight
shortcut tiles above the logo, added browser-style; the AI starter chips under the composer go.

- [x] S1: Rename the companion nav item Home to Overview and drop the top-level Customize Home item.
  The customizer is one layer inside Overview, reached from its card, with a way back.
- [x] S2: The Overview pane is a clean two-column bento: Search path and the Start page card on the
  left, AI use today and On this PC on the right. Both columns end on the same bottom edge and no
  card leaves a dead band.
- [x] S3: Replace the Start page form's native selects and checkboxes: mode as illustrated radio cards,
  background as four visual swatches with contextual colour/upload controls, visibility as switches,
  and the greeting fields kept. The live preview stays.
- [x] S4: Home shows up to eight shortcut tiles above the logo. Each tile is the site favicon alone at
  64 px (no plate), with the Archer subject dot mark when no icon loads. A dotted plus tile opens a
  small dialog to add a shortcut; hover/focus reveals edit and remove. Stored on this PC in Archer's
  data folder.
- [x] S5: The AI starter chips are removed, so switching Search/AI Mode never moves the composer or its
  hit area.
- [x] S6: Verify at 1440, 768 and 390 px, run pytest and the companion browser test, and look at every
  screenshot before calling it done.

## Start page refinement

- [x] R1 Preview follows the normal Archer window aspect ratio.
- [x] R2 Save Changes uses the existing companion dialog.
- [x] R3 Shortcut creation is available only in the companion Start page.
- [x] R4 Main-page shortcuts share the Settings and History row.
- [x] R5 The main page has no Start Page button.
- [x] R6 Run Setup Again sits above the bottom sidebar artwork, with Archer 0.5.1 in its negative space.

Both browser suites passed at 1440, 768 and 390 px. The targeted Python suite passed 53 tests.

## Tidbit entity panel refinement

- [x] T1 Full names, dates, durations, values, chips and metadata readable with content-specific hierarchy.
- [x] T2 Content-driven grid and responsive layout, no cut-off grid or empty-space expansions.
- [x] T3 Meaning navigation structurally outside the panel alongside entity identity.
- [x] T4 External links left-aligned and wrap only when needed.
- [x] T5 Full people, About, cast and streaming information accessible with meaningful disclosure.
- [x] T6 Preserve dark design and existing entity routes, variants and lazy updates.
- [x] T7 Verify responsive output at 1440, 768 and 390 and run targeted tests.
- [x] T8 Keep fact typography proportional, align labels and gaps, and foreground streaming services in a flat, uncluttered list.

Verified: 134 targeted tests passed. Nine Chromium fixture cases (Dune, Skins, Zendaya at 1440, 768 and 390 px) reported no card overlap or unintended overflow. Dune used seven external links, Hulu and Apple TV, and visible box office, budget and country metadata while About was collapsed. Live provider availability was not verified.

## Progressive tidbit loading

- [ ] P1 Close the search document after results and local tidbits, regardless of pending network tidbits (including empty results).
- [ ] P2 Show a content-shaped skeleton above results, matching Archer's spacing, surfaces and pixel texture, with reduced-motion support.
- [ ] P3 Resolve ambiguous identity before expensive enrichment, preserving remembered/explicit meanings and intent.
- [ ] P4 Publish confirmed title, media and direct facts while dependent labels and live data continue loading.
- [ ] P5 Apply updates to their own tidbit slots without reloading results, losing scroll/focus or duplicating widget initialization.
- [ ] P6 Keep existing specialist tidbits and lazy APIs working, with no overall tidbit deadline and source-local failure handling.
- [ ] P7 Verify cold, warm, delayed, failed and ambiguous retrieval, and browser screenshots at desktop/tablet/mobile widths.
