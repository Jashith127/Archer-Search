// Shared by the search workspace and the companion. Home keeps its own canvas and input.
(() => {
  "use strict";
  const one = (selector, root = document) => root.querySelector(selector);
  const many = (selector, root = document) => [...root.querySelectorAll(selector)];
  const icons = {
    hello: ["0001000","0011100","0011100","0110110","0110110","1100011","2100012"],
    search: ["0111000","1000100","1000100","1000100","0111100","0000010","0000001"],
    ai: ["0001000","0001000","0011100","1111111","0011100","0001000","0001000"],
    personal: ["0011100","0011100","0011100","0000000","0111110","1100011","1000001"],
    startup: ["0001000","0101010","1001001","1001001","1000001","0100010","0011100"],
    browser: ["1111111","1000001","1111111","1000001","1000001","1000001","1111111"],
    done: ["0000000","0000001","0000011","1000110","1101100","0111000","0010000"]
  };
  // The same seven-cell alphabet at two resolutions. Paint only on resize or step change.
  // "edge" is the header's field: it thickens toward the sheet and the right edge, and its lit
  // cells turn mint while an answer mode (Balanced or AI) is armed for the next search.
  const still = matchMedia("(prefers-reduced-motion: reduce)");
  // Boxes, in the canvas's own coordinates, of the header controls the field passes under.
  const clearings = canvas => {
    const box = canvas.getBoundingClientRect(), out = [];
    for (const part of many(".brand, .searchbar, .top-settings > svg, .tab", canvas.parentElement)) {
      const r = part.getBoundingClientRect();
      if (!r.width || r.right < box.left || r.left > box.right || r.bottom < box.top || r.top > box.bottom) continue;
      out.push([r.left - box.left, r.top - box.top, r.right - box.left, r.bottom - box.top].map(Math.round));
    }
    return out;
  };
  // The header's field, alive. A few soft gather points drift on slow looping paths through a turning
  // flow of noise; each cell's dot grows with the field under it, so where a gather point passes the
  // small dots swell until they nearly touch and read as one larger rounded shape, then thin out again
  // behind it. The field rises toward the right, and every control sits in a soft hollow measured to its
  // rounded outline once per layout (not per frame). Time comes from the clock, so the motion carries on
  // from one results page to the next instead of restarting.
  const hash = (x, y) => { const n = Math.sin(x * 127.1 + y * 311.7) * 43758.5453; return n - Math.floor(n); };
  const smooth = t => t * t * (3 - 2 * t);
  const noise = (x, y) => {
    const xi = Math.floor(x), yi = Math.floor(y), u = smooth(x - xi), v = smooth(y - yi);
    const a = hash(xi, yi), b = hash(xi + 1, yi), c = hash(xi, yi + 1), d = hash(xi + 1, yi + 1);
    return a + (b - a) * u + (c - a) * v + (a - b - c + d) * u * v;
  };
  const step01 = (lo, hi, x) => { const t = Math.min(1, Math.max(0, (x - lo) / (hi - lo))); return smooth(t); };
  const outline = (px, py, [l, t, r, b]) => {
    const rad = Math.min(10, (r - l) / 2, (b - t) / 2);
    const qx = Math.abs(px - (l + r) / 2) - ((r - l) / 2 - rad), qy = Math.abs(py - (t + b) / 2) - ((b - t) / 2 - rad);
    return Math.hypot(Math.max(qx, 0), Math.max(qy, 0)) + Math.min(Math.max(qx, qy), 0) - rad;
  };
  // Gather points: centre (share of width, height), swing, speeds (rad/s), phase, radius (share of height).
  const GATHER = [
    [.62, .45, .16, .30, .128, .203, 0, .36], [.80, .55, .12, .34, .095, .160, 2.1, .46],
    [.93, .40, .07, .28, .175, .110, 4.0, .32], [.72, .60, .20, .25, .077, .236, 5.3, .26],
    [.88, .62, .10, .32, .142, .085, 1.2, .40]];
  const edgeLayout = (w, h, holes) => {
    const pitch = 6, cols = Math.floor(w / pitch), rows = Math.floor(h / pitch);
    const ox = (w - (cols - 1) * pitch) / 2, oy = (h - (rows - 1) * pitch) / 2, cells = [];
    for (let y = 0; y < rows; y++) for (let x = 0; x < cols; x++) {
      const px = ox + x * pitch, py = oy + y * pitch, u = px / w;
      const rise = step01(.3, .96, u) * (.6 + .4 * py / h);
      if (rise < .03) continue;
      let near = Infinity;
      for (const box of holes) near = Math.min(near, outline(px, py, box));
      const hollow = step01(pitch * .4, pitch * 3.4, near + (hash(x, y + 51) - .5) * pitch);
      if (hollow < .04) continue;
      // Turned axes, so the drift never lines up with the grid's rows and columns.
      cells.push({ px, py, u, rx: x * .82 + y * .57, ry: y * .82 - x * .57, weight: rise * hollow, grain: hash(x + 9, y + 3) });
    }
    return { pitch, cells };
  };
  const ALPHA_STEPS = 10;
  const drawEdgeFrame = (ctx, w, h, { pitch, cells }, energy, t) => {
    ctx.clearRect(0, 0, w, h);
    const pulls = GATHER.map(([cx, cy, ax, ay, fx, fy, ph, r]) =>
      [w * (cx + ax * Math.sin(t * fx + ph)), h * (cy + ay * Math.sin(t * fy + ph * 1.7)), (r * h) ** 2]);
    // Dots are batched into one path per colour and opacity step: a few fills a frame, not thousands.
    const paths = new Map();
    for (const c of cells) {
      const warp = 1.8 * noise(c.rx / 11 + t * .08, c.ry / 11 - t * .055);
      const flow = noise(c.rx / 7 + warp + t * .2, c.ry / 6 - warp + t * .04);
      let gather = 0;
      for (const [gx, gy, r2] of pulls) {
        const dx = c.px - gx, dy = c.py - gy;
        gather += Math.exp(-(dx * dx + dy * dy) / r2);
      }
      const tone = c.weight * Math.min(1, .16 + .34 * step01(.3, .8, flow) + 1.1 * gather * (.75 + .5 * flow));
      if (tone < .07) continue;
      const size = pitch * (.18 + .74 * tone);
      // The mint wave runs in from the right while an answer mode is armed.
      const mint = c.grain > .35 && (1 - c.u) < energy * 1.1 - (c.grain - .35) * .45;
      const alpha = Math.min(.9, (mint ? .3 : .12) + tone * (mint ? .7 : .6));
      const key = (mint ? "m" : "w") + Math.round(alpha * ALPHA_STEPS);
      let path = paths.get(key);
      if (!path) paths.set(key, path = new Path2D());
      path.roundRect(c.px - size / 2, c.py - size / 2, size, size, size / 3.2);
    }
    for (const [key, path] of paths) {
      ctx.fillStyle = key[0] === "m" ? "#8ae1c5" : "#f4f6f5";
      ctx.globalAlpha = +key.slice(1) / ALPHA_STEPS;
      ctx.fill(path);
    }
    ctx.globalAlpha = 1;
  };
  // 20 fps (a frame costs ~7 ms at 1440 px wide) while the header is on screen and the tab is visible; reduced motion keeps one still frame.
  const edgeField = canvas => {
    const bar = canvas.parentElement;
    const armed = () => ["balanced", "research"].includes(document.body.dataset.mode) ? 1 : 0;
    let layout = null, ctx = null, w = 0, h = 0, energy = armed(), raf = 0, last = 0, visible = true;
    const clock = () => (Date.now() / 1000) % 100000;
    const paint = () => { if (layout) drawEdgeFrame(ctx, w, h, layout, energy, clock()); };
    const running = () => layout && visible && !document.hidden && !still.matches;
    const tick = now => {
      raf = 0;
      if (!running()) return;
      if (now - last >= 50) {
        last = now;
        const target = armed();
        energy += Math.sign(target - energy) * Math.min(.06, Math.abs(target - energy));
        paint();
      }
      raf = requestAnimationFrame(tick);
    };
    const kick = () => { if (running() && !raf) raf = requestAnimationFrame(tick); };
    const relayout = () => {
      w = canvas.clientWidth; h = canvas.clientHeight;
      if (!w || !h) { layout = null; return; }
      const scale = Math.min(devicePixelRatio, 2);
      canvas.width = Math.round(w * scale);
      canvas.height = Math.round(h * scale);
      ctx = canvas.getContext("2d");
      ctx.setTransform(scale, 0, 0, scale, 0, 0);
      layout = edgeLayout(w, h, clearings(canvas));
      paint();
      canvas.classList.add("is-drawn");
      kick();
    };
    new ResizeObserver(relayout).observe(bar);
    for (const part of many(":scope > .wrap", bar)) new ResizeObserver(relayout).observe(part);
    new IntersectionObserver(([entry]) => { visible = entry.isIntersecting; kick(); }).observe(canvas);
    document.addEventListener("visibilitychange", kick);
    still.addEventListener("change", () => { paint(); kick(); });
    new MutationObserver(() => {
      if (still.matches) { energy = armed(); paint(); } else kick();
    }).observe(document.body, { attributes: true, attributeFilter: ["data-mode"] });
  };
  for (const canvas of many('[data-matrix="edge"]')) edgeField(canvas);

  // Overlay scrollbar: the system bar's light track sat beside the dark frame. This 3px thumb
  // lives in the gutter, fades unless the surface is moving or the pointer is on the rail, and
  // can be dragged or clicked like the real one. Used on the results page, companion pane, setup
  // and the AI Mode sheet ([data-scroller] or the document).
  const overlayScroll = (box) => {
    const page = box === document.documentElement;
    const rail = document.createElement("div"), thumb = document.createElement("div");
    rail.className = page ? "a-scroll is-page page-scroll" : "a-scroll";
    rail.setAttribute("aria-hidden", "true");
    thumb.className = "a-scroll-thumb";
    rail.append(thumb);
    document.body.append(rail);
    let size = 0, span = 0, max = 0, view = 0, raf = 0, idle = 0, drag = null;
    const shown = () => {
      if (page) return !document.body.classList.contains("ai-fullview");
      if (box.hidden) return false;
      const r = box.getBoundingClientRect();
      return r.width > 8 && r.height > 24;
    };
    const pos = () => page ? scrollY : box.scrollTop;
    const jump = (y, smooth) => {
      if (page) (smooth ? scrollBy({ top: y, behavior: "smooth" }) : scrollTo(0, y));
      else if (smooth) box.scrollTo({ top: box.scrollTop + y, behavior: "smooth" });
      else box.scrollTop = y;
    };
    const place = () => {
      raf = 0;
      view = page ? innerHeight : box.clientHeight;
      const total = box.scrollHeight;
      max = total - view;
      const head = parseFloat(getComputedStyle(document.body).getPropertyValue("--head")) || 104;
      let track;
      if (page) {
        track = Math.max(0, innerHeight - head - 20);
      } else {
        const r = box.getBoundingClientRect();
        rail.style.top = `${Math.round(r.top + 6)}px`;
        track = Math.max(0, Math.round(r.height - 12));
        rail.style.height = `${track}px`;
        rail.style.left = `${Math.round(r.right - 8)}px`;
      }
      rail.hidden = !shown() || max < 2 || track < 16;
      if (rail.hidden) return;
      size = Math.max(28, Math.round(track * view / total));
      span = track - size;
      thumb.style.height = `${size}px`;
      thumb.style.transform = `translate3d(0, ${Math.round(span * Math.min(1, Math.max(0, pos() / max)))}px, 0)`;
    };
    const queue = () => { if (!raf) raf = requestAnimationFrame(place); };
    const wake = () => {
      rail.classList.add("is-moving");
      clearTimeout(idle);
      idle = setTimeout(() => { if (!drag) rail.classList.remove("is-moving"); }, 700);
    };
    const onScroll = () => { queue(); wake(); };
    (page ? window : box).addEventListener("scroll", onScroll, { passive: true });
    addEventListener("resize", queue);
    new MutationObserver(queue).observe(document.body, { attributes: true, attributeFilter: ["class"] });
    new ResizeObserver(queue).observe(page ? document.body : box);
    if (!page) for (const child of box.children) new ResizeObserver(queue).observe(child);
    if (!page) new MutationObserver(queue).observe(box, { attributes: true, attributeFilter: ["hidden", "class"] });
    addEventListener("pointermove", event => {
      if (rail.hidden) return;
      const r = rail.getBoundingClientRect();
      const near = event.clientX >= r.left - 14 && event.clientX <= r.right + 6
        && event.clientY >= r.top - 4 && event.clientY <= r.bottom + 4;
      rail.classList.toggle("is-near", near);
    });
    addEventListener("pointerleave", () => { if (!drag) rail.classList.remove("is-near"); });
    thumb.addEventListener("pointerdown", event => {
      event.preventDefault();
      thumb.setPointerCapture(event.pointerId);
      drag = { y: event.clientY, from: pos() };
      rail.classList.add("is-dragging", "is-moving");
    });
    thumb.addEventListener("pointermove", event => {
      if (!drag || !span) return;
      jump(drag.from + (event.clientY - drag.y) * (max / span), false);
    });
    const drop = () => { drag = null; rail.classList.remove("is-dragging"); wake(); };
    thumb.addEventListener("pointerup", drop);
    thumb.addEventListener("pointercancel", drop);
    rail.addEventListener("pointerdown", event => {
      if (event.target !== rail) return;
      const at = thumb.getBoundingClientRect();
      jump((event.clientY < at.top ? -1 : 1) * view * .9, true);
    });
    if (!page) rail.addEventListener("wheel", event => {
      event.preventDefault();
      box.scrollTop += event.deltaY;
      wake();
    }, { passive: false });
    place();
  };
  if (document.body.classList.contains("serp")) overlayScroll(document.documentElement);
  for (const box of many("[data-scroller]")) overlayScroll(box);

  for (const canvas of many("[data-matrix]")) {
    if (canvas.dataset.matrix === "edge") continue;
    const label = canvas.parentElement.querySelector(".c-version");
    const energy = 0;
    let drawn = "";
    const draw = () => {
      const w = canvas.clientWidth, h = canvas.clientHeight;
      if (!w || !h) return;
      const scale = Math.min(devicePixelRatio, 2);
      // A canvas with no CSS size is laid out at its pixel size. Setting pixels to size x scale then
      // grew it by the scale on every draw, and the ResizeObserver drew again: at 125% scaling the
      // companion's sidebar canvas reached gigabytes. Pin the CSS size it has now, so pixels never
      // feed back into layout; a size CSS sets (width:100%) still wins, since only px values are pinned
      // when nothing else sizes it.
      if (!canvas.style.width && canvas.width === canvas.clientWidth && canvas.height === canvas.clientHeight) {
        canvas.style.width = w + "px";
        canvas.style.height = h + "px";
      }
      const key = `${w}x${h}x${scale}x${energy}x${canvas.dataset.matrix}`;
      const cutout = label && [label.offsetLeft, label.offsetTop, label.offsetWidth, label.offsetHeight];
      const layout = key + (cutout || "");
      if (drawn === layout) return;
      drawn = layout;
      canvas.width = Math.round(w * scale);
      canvas.height = Math.round(h * scale);
      const ctx = canvas.getContext("2d");
      ctx.scale(scale, scale);
      const type = canvas.dataset.matrix, field = type === "field" || type === "edge", spark = type === "spark", edge = type === "edge";
      const mask = icons[type] || icons.hello;
      const small = h < 80 && !edge;
      const pitch = field ? 7 : spark ? 5 : small ? Math.min(w,h) / 10 : Math.max(4, Math.min(w, h) / 49);
      const unit = small ? 1 : spark ? 2 : 4;
      const cols = Math.floor(w / pitch), rows = Math.floor(h / pitch);
      for (let y = 0; y < rows; y++) for (let x = 0; x < cols; x++) {
        const dx = x - (cols - 1) / 2, dy = y - (rows - 1) / 2;
        const random = Math.abs(Math.sin(345 * x + 1234 * y + 35) * 2345) % 1;
        const bit = field ? null : mask[Math.floor(dy / unit + 3.5)]?.[Math.floor(dx / unit + 3.5)];
        const lit = bit === "1" || bit === "2";
        const tide = y / rows - .26 * Math.sin(5 * x / cols + .6);
        const weight = edge ? (x / cols) ** 1.6 * (.45 + .55 * y / rows)
          : field ? Math.max(0, tide - .38) : Math.max(0, 1 - Math.hypot(dx, dy) / (rows * .63));
        const opacity = lit ? (bit === "2" ? .4 : .95) * (.53 + random * .47)
          : edge ? weight * random ** 1.6 * .55
          : field ? weight * random ** 3 * .82 : .038 + weight * random ** 5 * .54;
        if (opacity < .024) continue;
        const size = pitch * (lit ? .8 : .64);
        // The mint wave runs in from the right as energy rises.
        const mint = edge && random > .45 && (1 - x / cols) < energy * 1.15 - (random - .45) * .4;
        ctx.fillStyle = mint || (lit && type !== "hello" && !spark) ? "#8ae1c5" : "#f4f6f5";
        ctx.globalAlpha = Math.min(mint ? .85 : 1, mint ? opacity * 1.8 + .14 : opacity);
        ctx.beginPath();
        ctx.roundRect(w / 2 + dx * pitch - size / 2, h / 2 + dy * pitch - size / 2, size, size, size / 4);
        ctx.fill();
      }
      if (cutout) {
        const [x, y, width, height] = cutout;
        ctx.clearRect(x - 4, y - 2, width + 8, height + 4);
      }
    };
    const observer = new ResizeObserver(draw);
    observer.observe(canvas);
    if (label) observer.observe(label);
    new MutationObserver(draw).observe(canvas, {attributes:true, attributeFilter:["data-matrix"]});
  }

  // The sheet starts under the frame's header, whatever height the header wraps to.
  const head = one(".serp > .top");
  // The glass header shows its edge once something has scrolled under it.
  if (head) {
    let queued = false;
    const mark = () => { queued = false; head.classList.toggle("is-scrolled", scrollY > 4); };
    addEventListener("scroll", () => { if (!queued) { queued = true; requestAnimationFrame(mark); } }, { passive: true });
    mark();
  }
  // --row: how far the header slides up when it collapses, i.e. the search row's own height.
  const row = head && one(".top-inner", head);
  if (head) new ResizeObserver(() => {
    if (head.offsetHeight) document.body.style.setProperty("--head", head.offsetHeight + "px");
    if (row?.offsetHeight) document.body.style.setProperty("--row", row.offsetHeight + "px");
  }).observe(head);

  const feed = one(".h-feed");
  const jumps = many("[data-jump]");
  if (feed && jumps.length) {
    const recount = () => {
      for (const jump of jumps) {
        const section = document.getElementById(jump.hash.slice(1));
        const count = section ? many(".h-entry", section).length : 0;
        jump.hidden = count === 0;
        jump.title = count + (count === 1 ? " search" : " searches");
        one("span", jump).replaceChildren(...Array.from({length:Math.min(12,count)}, () => document.createElement("i")));
      }
    };
    new MutationObserver(recount).observe(feed, {childList:true, subtree:true});
    recount();
  }

  for (const starter of many("[data-starter]")) {
    starter.addEventListener("click", () => {
      const input = one("[data-ai-followup] textarea");
      if (!input) return;
      const previous = many("[data-starter]").find(b => input.value.startsWith(b.dataset.starter));
      const text = previous ? input.value.slice(previous.dataset.starter.length) : input.value;
      input.value = (starter.dataset.starter + text).slice(0, input.maxLength > 0 ? input.maxLength : undefined);
      input.dispatchEvent(new Event("input", {bubbles:true}));
      input.focus();
    });
  }

  // Jump within long panes without changing the hash that owns pane navigation.
  for (const pane of many(".c-pane:not([data-pane=overview])")) {
    const sections = many(":scope > .c-sec", pane);
    if (sections.length < 2) continue;
    const jumps = document.createElement("nav");
    jumps.className = "pane-jumps";
    jumps.setAttribute("aria-label", "Sections");
    for (const section of sections) {
      const heading = one(".c-sec-head h2", section);
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = heading.textContent;
      button.addEventListener("click", () => {
        heading.tabIndex = -1;
        heading.focus({preventScroll:true});
        section.scrollIntoView({block:"start"});
      });
      jumps.append(button);
    }
    one(".c-head", pane).after(jumps);
  }

  const guide = one(".key-guide");
  if (!guide) return;
  const switcher = one("[data-modes]");
  const trigger = one("[data-mode-trigger]", switcher);
  const menu = one("[data-mode-menu]", switcher);
  const modeButtons = many("[data-ai-mode]", menu);
  const form = one(".top .searchbar");
  const go = one(".searchbar-go", form);
  const modeNote = one("[data-mode-note]");
  const fullTop = one(".ai-full-top");
  // The button is words only: the mode's glyph already sits on the switcher beside it.
  one("svg", go)?.remove();
  const NAMES = {classic:"Classic", balanced:"Balanced", research:"AI"};
  // One switcher: in the search bar, or in AI Mode's top bar, so its state and consent flow stay single.
  const positionModes = () => {
    if (document.body.classList.contains("ai-fullview") && fullTop) {
      if (switcher.parentNode !== fullTop) one("[data-ai-modes-slot]", fullTop).before(switcher);
    } else if (switcher.parentNode !== form) form.insertBefore(switcher, go);
  };
  const current = () => modeButtons.find(b => b.classList.contains("is-active"))?.dataset.aiMode || "classic";
  // What pressing Search will do next, said where the eye already is: the trigger, the button, one quiet line.
  const NOTES = {
    classic: "",
    balanced: "Balanced is on. Your next searches open with a quick answer.",
    research: "AI is on. Search sends your next question to AI Mode."
  };
  let shown = "", touched = false, fade = 0;
  const glyphOf = value => one(".mode-mark", one(`[data-ai-mode=${value}]`, menu)).cloneNode(true);
  const sync = () => {
    const value = current();
    if (value === shown) return;
    const first = !shown;
    shown = value;
    form.dataset.mode = value;
    switcher.dataset.mode = value;
    document.body.dataset.mode = value;
    one(".mode-mark", trigger).replaceWith(glyphOf(value));
    one(".mode-trigger-label", trigger).textContent = NAMES[value];
    trigger.setAttribute("aria-label", "Answer mode: " + NAMES[value]);
    go.lastChild.textContent = value === "research" ? "Ask" : "Search";
    go.setAttribute("aria-label", value === "classic" ? "Search" : value === "balanced" ? "Search with a quick answer" : "Ask in AI Mode");
    if (!first) for (const node of [trigger, go]) { node.classList.remove("is-armed"); void node.offsetWidth; node.classList.add("is-armed"); }
    modeNote.textContent = NOTES[value];
    modeNote.classList.toggle("is-fresh", touched);
    clearTimeout(fade);
    if (touched) fade = setTimeout(() => modeNote.classList.remove("is-fresh"), 2600);
  };
  const isOpen = () => !menu.hidden;
  const open = (focus = "active") => {
    menu.hidden = false;
    trigger.setAttribute("aria-expanded", "true");
    switcher.classList.add("is-open");
    const items = modeButtons.filter(b => !b.disabled);
    (focus === "last" ? items.at(-1) : focus === "first" ? items[0] : one(".is-active", menu) || items[0])?.focus();
  };
  const close = (refocus = true) => {
    if (!isOpen()) return;
    menu.hidden = true;
    trigger.setAttribute("aria-expanded", "false");
    switcher.classList.remove("is-open");
    // Keep focus where a choice sent it (the AI consent dialog); otherwise back on the trigger.
    if (refocus && (switcher.contains(document.activeElement) || document.activeElement === document.body)) trigger.focus();
  };
  new MutationObserver(sync).observe(menu, {subtree:true, attributes:true, attributeFilter:["class"]});
  positionModes();
  sync();
  new MutationObserver(positionModes).observe(document.body, {attributes:true, attributeFilter:["class"]});
  trigger.addEventListener("click", () => isOpen() ? close() : open());
  trigger.addEventListener("keydown", event => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") { event.preventDefault(); open(event.key === "ArrowUp" ? "last" : "active"); }
  });
  // Choosing closes the menu after archer.js has applied the mode (its listeners run first, on the item).
  menu.addEventListener("click", event => {
    if (!event.target.closest("[data-ai-mode]")) return;
    touched = true;
    sync();
    close();
  });
  menu.addEventListener("keydown", event => {
    // Arrows only move focus; the description sits beside each choice. Enter, Space or a click selects.
    const items = modeButtons.filter(b => !b.disabled);
    const i = items.indexOf(event.target.closest("[data-ai-mode]"));
    if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); close(); return; }
    if (event.key === "Tab") { close(false); return; }
    if (i < 0) return;
    const n = items.length;
    const next = {ArrowUp:(i+n-1)%n, ArrowLeft:(i+n-1)%n, ArrowDown:(i+1)%n, ArrowRight:(i+1)%n, Home:0, End:n-1}[event.key];
    if (next === undefined) return;
    event.preventDefault();
    items[next].focus();
  });
  document.addEventListener("pointerdown", event => { if (isOpen() && !switcher.contains(event.target)) close(false); });
  switcher.addEventListener("focusout", event => { if (isOpen() && !switcher.contains(event.relatedTarget)) close(false); });
  const query = () => one("input[name=q]", form).defaultValue.trim();
  // Balanced and AI on a media tab: open this search where they work, then run it there once.
  menu.addEventListener("click", event => {
    const button = event.target.closest("[data-elsewhere]");
    if (!button) return;
    const q = query();
    try {
      if (button.dataset.aiMode === "research") sessionStorage.setItem("archer-ai-autostart", q);
      else sessionStorage.setItem("archer-mode-intent", JSON.stringify({q, mode:"balanced"}));
    } catch {}
    location.href = (button.dataset.aiMode === "research" ? "/ai?q=" : "/search?q=") + encodeURIComponent(q);
  });
  // AI chosen: a new question goes straight to AI Mode, exactly like the home composer.
  form.addEventListener("submit", () => {
    const q = one("input[name=q]", form).value.trim();
    if (current() !== "research" || !q || q.startsWith("!")) return;
    form.action = "/ai";
    one("input[name=tab]", form)?.remove();
    try { sessionStorage.setItem("archer-ai-autostart", q); } catch {}
  });
  document.addEventListener("keydown", e => {
    if (e.altKey && e.code === "KeyM" && !e.ctrlKey && !e.metaKey && trigger.offsetWidth) {
      e.preventDefault();
      isOpen() ? close() : open();
    }
  });
  const rows = many(".results > [data-result]");
  const links = () => rows.filter(row => !row.hidden).map(row => one(".result-title a", row));
  const note = document.createElement("div");
  note.className = "copy-status";
  note.setAttribute("role", "status");
  note.hidden = true;
  document.body.append(note);
  let timer;
  const copy = async link => {
    try {
      await navigator.clipboard.writeText(link.href);
      note.textContent = "Link copied";
    } catch {
      note.textContent = "Copy unavailable. Use the link menu in your browser.";
    }
    note.hidden = false;
    clearTimeout(timer);
    timer = setTimeout(() => { note.hidden = true; }, 2200);
  };
  for (const button of many(".copy-link"))
    button.addEventListener("click", () => copy(one(".result-title a", button.closest("[data-result]"))));
  document.addEventListener("keydown", event => {
    if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey || event.isComposing ||
        event.target.closest("input,textarea,select,[contenteditable],dialog[open],.result-menu[open]") ||
        document.body.classList.contains("ai-fullview")) return;
    if (event.key === "Escape") guide.open = false;
    if (event.key === "?" && guide.offsetWidth) guide.open = !guide.open;
    if (!["j","k","c"].includes(event.key)) return;
    const items = links(), index = items.indexOf(document.activeElement);
    if (event.key === "c") {
      if (index >= 0) copy(items[index]);
      return;
    }
    if (!items.length) return;
    event.preventDefault();
    const target = items[index < 0 ? 0 : Math.max(0, Math.min(items.length - 1, index + (event.key === "j" ? 1 : -1)))];
    target.focus({preventScroll:true});
    const box = target.getBoundingClientRect();
    if (box.top < one(".top").getBoundingClientRect().bottom + 44 || box.bottom > innerHeight - 80)
      target.scrollIntoView({block:"center"});
  });
})();
