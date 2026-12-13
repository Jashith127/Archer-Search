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
