"use strict";

// Install before parsing result links. The rest of Archer's script waits for the late card.
(() => {
  const sent = new Set();
  const remember = (event) => {
    if (event.type === "auxclick" && event.button !== 1) return;
    const link = event.target.closest("a[href]");
    const main = link?.closest("main[data-history]");
    const item = link?.closest("[data-result], .discussion, [data-recall], .news-item");
    if (!main || !item || !/^https?:\/\//.test(link.href) || sent.has(link.href)) return;
    sent.add(link.href);
    const all = [...main.querySelectorAll("[data-result], .news-item")];
    const title = item.querySelector(".result-title, .discussion-title, .recall-title")?.textContent || link.textContent;
    const snippet = item.querySelector(".result-snippet, .discussion-snippet")?.textContent || "";
    fetch("/api/history/click", { method: "POST", keepalive: true, headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ search: Number(main.dataset.history) || null, url: link.href.slice(0, 2000),
        title: title.trim().slice(0, 300), snippet: snippet.trim().slice(0, 500), position: Math.max(0, all.indexOf(item)) })
    }).catch(() => {});
  };
  document.addEventListener("click", remember);
  document.addEventListener("auxclick", remember);
})();
