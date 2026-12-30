// IDM Clone — the "Download this video" panel that appears on video players, like IDM's.
//
// Runs in every frame. As soon as a video starts playing, a small panel attaches itself to the
// player's top-right corner: above the player when there is free room there, otherwise inside
// the corner. It stays with the player while it is on screen (scrolling, resizing, theatre
// mode, full screen), also shows for a paused video under the mouse pointer, and has a ▾ menu
// listing what can be downloaded. ✕ hides it for that video.

(() => {
  if (window.__idmCloneOverlay) return;
  window.__idmCloneOverlay = true;

  const MIN_W = 200, MIN_H = 120;  // smaller players are thumbnails, previews and ads
  const GAP = 6;                   // space between the panel and the player when it sits above
  const INSET = 10;                // distance from the player's corner when it sits inside
  const FS_IDLE_MS = 3000;         // in full screen the panel follows the mouse, like player controls
  const TITLE = "Download this video with IDM Clone";

  let enabled = true;
  let host = null, shadow = null, wrap = null, btn = null, label = null, menu = null;
  let current = null;      // the video the panel is attached to
  let hovered = null;      // the video under the pointer, if any
  let ticker = null;       // keeps the panel on the player while the layout changes
  let menuOpen = false;
  let lastMove = 0, lastActivity = 0, resetTimer = null, leaveTimer = null;

  chrome.storage.local.get({ overlay: true }, (d) => { enabled = d.overlay !== false; refresh(); });
  chrome.storage.onChanged.addListener((changes) => {
    if (changes.overlay) { enabled = changes.overlay.newValue !== false; refresh(); }
  });

  // ------------------------------------------------------------------ panel
  function build() {
    host = document.createElement("div");
    host.setAttribute("data-idm-clone", "overlay");
    host.style.cssText = "all:initial;position:fixed;z-index:2147483647;top:0;left:0;display:none;pointer-events:none;";
    shadow = host.attachShadow({ mode: "closed" });
    const style = document.createElement("style");
    style.textContent = `
      :host { all: initial; }
      .wrap { position:relative; display:inline-flex; align-items:stretch; pointer-events:auto; user-select:none;
              font:600 13px/1 system-ui,"Segoe UI",sans-serif; color:#fff; white-space:nowrap;
              background:rgba(20,24,30,.94); border:1px solid rgba(255,255,255,.2); border-radius:8px;
              box-shadow:0 4px 16px rgba(0,0,0,.4); transition:opacity .25s; }
      .wrap.dim { opacity:.55; }
      .wrap.dim:hover, .wrap.open { opacity:1; }
      .wrap.gone { opacity:0; pointer-events:none; }
      .seg { display:flex; align-items:center; cursor:pointer; transition:background .12s; }
      .main { gap:8px; padding:8px 10px 8px 9px; border-radius:7px 0 0 7px; }
      .more, .close { padding:0 8px; border-left:1px solid rgba(255,255,255,.16); }
      .close { border-radius:0 7px 7px 0; opacity:.75; }
      .seg:hover { background:#2d7dd2; opacity:1; }
      .close:hover { background:#c9453f; }
      .ic { width:16px; height:16px; flex:none; }
      .sm { width:11px; height:11px; }
      .sent .main { background:#2e9e5b; }
      .failed .main { background:#c9453f; }
      .menu { position:absolute; right:-1px; top:calc(100% + 4px); min-width:270px; max-width:380px; padding:4px;
              background:rgba(20,24,30,.97); border:1px solid rgba(255,255,255,.2); border-radius:8px;
              box-shadow:0 8px 24px rgba(0,0,0,.45); display:none; }
      .open .menu { display:block; }
      .item { padding:7px 9px; border-radius:6px; cursor:pointer; }
      .item:hover { background:#2d7dd2; }
      .item .t { font-weight:600; line-height:1.3; overflow:hidden; text-overflow:ellipsis; }
      .item .s { margin-top:2px; font-weight:400; font-size:11px; line-height:1.3; opacity:.72; }
      .note { padding:6px 9px; font-weight:400; font-size:11px; opacity:.6; }
    `;
    const svg = (cls, d) =>
      `<svg class="${cls}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round">${d}</svg>`;
    wrap = document.createElement("div");
    wrap.className = "wrap";
    wrap.innerHTML =
      `<div class="seg main" part="main">${svg("ic", '<path d="M12 3v12"/><path d="M6 10l6 6 6-6"/><path d="M4 21h16"/>')}<span></span></div>` +
      `<div class="seg more" title="Choose what to download">${svg("sm", '<path d="M5 9l7 7 7-7"/>')}</div>` +
      `<div class="seg close" title="Hide for this video">${svg("sm", '<path d="M5 5l14 14"/><path d="M19 5L5 19"/>')}</div>` +
      `<div class="menu"></div>`;
    btn = wrap.querySelector(".main");
    label = btn.querySelector("span");
    menu = wrap.querySelector(".menu");
    resetLabel();
    btn.addEventListener("click", (e) => { swallow(e); sendPage(); });
    wrap.querySelector(".more").addEventListener("click", (e) => { swallow(e); toggleMenu(); });
    wrap.querySelector(".close").addEventListener("click", (e) => { swallow(e); dismiss(); });
    // Clicks on the panel must never reach the player underneath (they would pause the video).
    for (const type of ["mousedown", "mouseup", "pointerdown", "pointerup", "dblclick", "contextmenu"]) {
      wrap.addEventListener(type, (e) => e.stopPropagation());
    }
    shadow.append(style, wrap);
  }

  function swallow(e) { e.preventDefault(); e.stopPropagation(); }

  function resetLabel() {
    if (!label) return;
    label.textContent = "Download this video";
    btn.title = TITLE;
    wrap.classList.remove("sent", "failed");
  }

  function flash(text, cls, tip) {
    label.textContent = text;
    wrap.classList.remove("sent", "failed");
    if (cls) wrap.classList.add(cls);
    if (tip) btn.title = tip;
    clearTimeout(resetTimer);
    resetTimer = setTimeout(resetLabel, 3000);
  }

  // --------------------------------------------------------- which video?
  function dismissed(v) { return v.__idmDismissed === location.href; }

  function rectOf(v) {
    if (!v.isConnected || dismissed(v)) return null;
    const r = v.getBoundingClientRect();
    if (r.width < MIN_W || r.height < MIN_H) return null;
    // Enough of the player has to be on screen for the panel to have something to sit on.
    if (r.bottom < 60 || r.top > innerHeight - 60 || r.right < 60 || r.left > innerWidth - 60) return null;
    const cs = getComputedStyle(v);
    if (cs.visibility === "hidden" || cs.display === "none" || cs.opacity === "0") return null;
    return r;
  }

  // A silent, looping, control-less video is page decoration (hero banners, "GIFs"), not something
  // the user sat down to watch: it only gets the panel when the mouse is on it.
  function decoration(v) { return v.loop && v.muted && !v.controls; }

  function pick() {
    let best = null, bestScore = 0;
    for (const v of document.getElementsByTagName("video")) {
      if (v !== hovered && !(v.__idmPlayed && !decoration(v))) continue;
      const r = rectOf(v);
      if (!r) continue;
      let score = r.width * r.height;
      if (!v.paused && !v.ended) score *= 4;
      if (v === hovered) score *= 2;
      if (score > bestScore) { best = v; bestScore = score; }
    }
    return best;
  }

  function videoAt(x, y) {
    let best = null, bestArea = 0;
    for (const v of document.getElementsByTagName("video")) {
      if (dismissed(v)) continue;
      const r = v.getBoundingClientRect();
      if (r.width < MIN_W || r.height < MIN_H) continue;
      if (x < r.left || x > r.right || y < r.top || y > r.bottom) continue;
      const area = r.width * r.height;
      if (area > bestArea) { best = v; bestArea = area; }
    }
    return best;
  }

  // ------------------------------------------------------------- placement
  // What the page shows at a point, looking through our own panel.
  function pageElementAt(x, y) {
    if (x < 0 || y < 0 || x >= innerWidth || y >= innerHeight) return null;
    const before = wrap.style.pointerEvents;
    wrap.style.pointerEvents = "none";
    const el = document.elementFromPoint(x, y);
    wrap.style.pointerEvents = before;
    return el;
  }

  function freeAbove(v, x, y) {
    // "Above the player" only when nothing of the page is there (a fixed header, a title, a
    // button): the panel must not cover something the user may want to click.
    const el = pageElementAt(x, y);
    return !!el && (el === document.documentElement || el === document.body || el.contains(v));
  }

  // Is the thing drawn at this point the video, or a part of its player (controls, overlays,
  // a wrapper about the size of the picture)? Anything else is something lying over the player.
  function partOfPlayer(el, v, r) {
    for (let n = el, i = 0; n && i < 14; i++) {
      if (n === v) return true;
      if (n.contains(v)) {
        const b = n.getBoundingClientRect();
        return b.width * b.height <= r.width * r.height * 2.2;
      }
      const root = n.getRootNode();
      n = n.parentElement || (root instanceof ShadowRoot ? root.host : null);
    }
    return false;
  }

  // A dialog, a menu or another layer covers the corner the panel belongs to: it must not show
  // through (it would sit on top of that dialog's own buttons).
  function covered(v, r) {
    const x = Math.min(r.right - 6, innerWidth - 3);
    const y = Math.min(Math.max(r.top + 64, 3), r.bottom - 6, innerHeight - 3);
    const el = pageElementAt(x, y);
    return !!el && !partOfPlayer(el, v, r);
  }

  function place(v, r) {
    const fs = document.fullscreenElement || document.webkitFullscreenElement || null;
    if (fs === v) { hide(); return; }  // the browser shows only the <video> itself: nothing can sit on it
    const inFs = !!fs && fs.contains(v);
    const parent = inFs ? fs : document.body || document.documentElement;
    if (host.parentNode !== parent) parent.appendChild(host);
    host.style.display = "block";
    const pw = wrap.offsetWidth || 200, ph = wrap.offsetHeight || 34;
    const left = Math.min(Math.max(4, r.right - pw), Math.max(4, innerWidth - pw - 4));
    const aboveTop = r.top - ph - GAP;
    const above = !inFs && window === window.top && aboveTop >= 2 && freeAbove(v, left + pw / 2, aboveTop + ph / 2);
    const top = above ? aboveTop : Math.max(r.top, 0) + INSET;
    host.style.left = Math.round(above ? left : Math.max(4, Math.min(left, r.right - pw - INSET))) + "px";
    host.style.top = Math.round(top) + "px";
    // Inside the picture it steps back until the mouse comes near; in full screen it leaves with the cursor.
    const idle = Date.now() - lastActivity > FS_IDLE_MS;
    wrap.classList.toggle("dim", !above && !inFs && hovered !== v);
    wrap.classList.toggle("gone", inFs && idle && !menuOpen);
  }

  function refresh() {
    const v = enabled ? pick() : null;
    if (!v) { hide(); return; }
    const r = rectOf(v);
    if (!r) { hide(); return; }
    if (!host) build();
    if (covered(v, r)) { hide(); return; }
    if (current !== v) { current = v; closeMenu(); resetLabel(); }
    place(v, r);
  }

  function hide() {
    if (host) host.style.display = "none";
    closeMenu();
    current = null;
    if (ticker && !document.getElementsByTagName("video").length) { clearInterval(ticker); ticker = null; }
  }

  function dismiss() {
    if (current) current.__idmDismissed = location.href;  // a new video in the same player gets the panel again
    clearTimeout(leaveTimer);
    hovered = null;
    hide();
  }

  function watch() {
    if (!ticker) ticker = setInterval(refresh, 400);
    refresh();
  }

  // ---------------------------------------------------------------- events
  // Media events do not bubble, but they can be captured on the document.
  document.addEventListener("playing", (e) => {
    if (e.target instanceof HTMLVideoElement) { e.target.__idmPlayed = true; watch(); }
  }, true);
  document.addEventListener("emptied", (e) => {
    if (e.target instanceof HTMLVideoElement) e.target.__idmPlayed = false;
  }, true);

  document.addEventListener("mousemove", (e) => {
    if (!enabled) return;
    const now = Date.now();
    lastActivity = now;
    if (now - lastMove < 100) return;
    lastMove = now;
    const onPanel = !!host && e.composedPath().includes(host);
    const v = onPanel ? hovered : videoAt(e.clientX, e.clientY);
    clearTimeout(leaveTimer);
    if (v === hovered) {
      if (current && wrap && wrap.classList.contains("gone")) refresh();
    } else if (v) {
      hovered = v;
      watch();
    } else {
      // The pointer left the player. Give it a moment to reach the panel, which may sit just
      // outside the player, before a video that never played loses it.
      leaveTimer = setTimeout(() => { hovered = null; refresh(); }, 700);
    }
  }, { passive: true, capture: true });

  document.addEventListener("mousedown", (e) => {
    if (menuOpen && host && !e.composedPath().includes(host)) closeMenu();
  }, true);
  window.addEventListener("scroll", () => { if (current) refresh(); }, { passive: true, capture: true });
  window.addEventListener("resize", () => { if (current) refresh(); });
  for (const type of ["fullscreenchange", "webkitfullscreenchange"]) {
    document.addEventListener(type, () => { lastActivity = Date.now(); refresh(); });
  }

  // A video that was already playing when this script arrived (it loads after the page).
  for (const v of document.getElementsByTagName("video")) {
    if (!v.paused && !v.ended && v.readyState > 2) v.__idmPlayed = true;
  }
  if (document.getElementsByTagName("video").length) watch();

  // --------------------------------------------------------------- sending
  function directSource(v) {
    const candidates = [v.currentSrc, v.src];
    for (const s of v.querySelectorAll("source")) candidates.push(s.src);
    for (const c of candidates) {
      if (c && /^https?:/i.test(c)) return c;
    }
    return "";
  }

  function send(msg, done) {
    try {
      chrome.runtime.sendMessage(msg, (resp) => {
        const err = chrome.runtime.lastError;
        done(err ? { ok: false, error: err.message } : resp || { ok: false, error: "no reply" });
      });
    } catch (_e) {
      // The extension was updated or reloaded while this page stayed open.
      done({ ok: false, error: "IDM Clone was updated: reload this page" });
    }
  }

  function report(resp) {
    if (!host) return;
    if (resp && resp.ok) flash("Sent to IDM Clone", "sent");
    else flash("Could not send", "failed", (resp && resp.error) || "Could not reach IDM Clone");
  }

  function sendPage() {
    if (!current) return;
    closeMenu();
    label.textContent = "Sending…";
    send(
      { type: "video-button", src: directSource(current), pageUrl: location.href, title: document.title, frame: window !== window.top },
      report
    );
  }

  // ------------------------------------------------------------------ menu
  function fmtSize(n) {
    if (!n) return "";
    const units = ["B", "KB", "MB", "GB"];
    let v = n, i = 0;
    while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
    return `${v.toFixed(i >= 2 ? 1 : 0)} ${units[i]}`;
  }

  function menuItem(title, sub, onPick) {
    const item = document.createElement("div");
    item.className = "item";
    const t = document.createElement("div");
    t.className = "t";
    t.textContent = title;
    const s = document.createElement("div");
    s.className = "s";
    s.textContent = sub;
    item.append(t, s);
    item.title = title;
    item.addEventListener("click", (e) => { swallow(e); closeMenu(); onPick(); });
    return item;
  }

  function fillMenu(items) {
    menu.textContent = "";
    menu.appendChild(menuItem("Video on this page", "Every quality, or audio only: choose in IDM Clone", sendPage));
    const direct = current ? directSource(current) : "";
    for (const it of items.slice(0, 8)) {
      const kind = it.playlist ? "Stream" : (it.type || "").replace(/^(video|audio)\//, "$1 ");
      const sub = [kind, fmtSize(it.size), it.url === direct ? "playing now" : ""].filter(Boolean).join("  ·  ");
      menu.appendChild(menuItem(it.filename || "video", sub, () => {
        label.textContent = "Sending…";
        send({ type: "download", item: { ...it, kind: it.playlist ? "media" : "file", referrer: location.href, pageUrl: location.href } }, report);
      }));
    }
    if (!items.length) {
      const note = document.createElement("div");
      note.className = "note";
      note.textContent = "No separate media files seen on this page yet.";
      menu.appendChild(note);
    }
  }

  function toggleMenu() {
    if (menuOpen) { closeMenu(); return; }
    menuOpen = true;
    wrap.classList.add("open");
    fillMenu([]);
    send({ type: "overlay-list" }, (resp) => { if (menuOpen) fillMenu((resp && resp.items) || []); });
  }

  function closeMenu() {
    menuOpen = false;
    if (wrap) wrap.classList.remove("open");
  }
})();


// ---------------------------------------------------------------- magnet links
// Clicking a magnet: link sends it to IDM Clone instead of asking the browser which torrent
// client to open (the toggle lives in the extension popup).
(() => {
  if (window.__idmCloneMagnets) return;
  window.__idmCloneMagnets = true;
  let enabled = true;
  chrome.storage.local.get({ magnets: true }, (d) => { enabled = d.magnets !== false; });
  chrome.storage.onChanged.addListener((changes) => {
    if (changes.magnets) enabled = changes.magnets.newValue !== false;
  });
  document.addEventListener("click", (e) => {
    if (!enabled || e.button !== 0 || e.defaultPrevented || e.altKey) return; // Alt: leave it to the browser
    const a = e.target && e.target.closest ? e.target.closest("a[href]") : null;
    if (!a) return;
    const href = a.getAttribute("href") || "";
    if (!/^magnet:/i.test(href)) return;
    e.preventDefault();
    e.stopPropagation();
    try {
      chrome.runtime.sendMessage({ type: "magnet", url: href, pageUrl: location.href }, (resp) => {
        if (chrome.runtime.lastError || !resp || !resp.ok) {
          // The app is not reachable: fall back to whatever the browser would have done.
          if (!resp || resp.error !== "disabled") location.href = href;
        }
      });
    } catch (_e) {
      location.href = href;
    }
  }, true);
})();


// ---------------------------------------------------------------- link collector
// "Download all links with IDM Clone" / "Download selected links": the background script asks
// the page for its links and hands the list to the app, which shows them to pick from.
(() => {
  if (window.__idmCloneLinks) return;
  window.__idmCloneLinks = true;
  const MAX = 3000;

  function collect(selectionOnly) {
    const sel = selectionOnly ? window.getSelection() : null;
    if (selectionOnly && (!sel || sel.isCollapsed)) return [];
    const inScope = (el) => !sel || sel.containsNode(el, true);
    const seen = new Set();
    const out = [];
    const add = (url, text, tag) => {
      if (!url || !/^(https?|ftp):/i.test(url) || seen.has(url) || out.length >= MAX) return;
      seen.add(url);
      out.push({ url, text: (text || "").replace(/\s+/g, " ").trim().slice(0, 200), tag });
    };
    for (const a of document.querySelectorAll("a[href]")) {
      if (inScope(a)) add(a.href, a.textContent || a.title, "a");
    }
    for (const el of document.querySelectorAll("img[src], video[src], audio[src], source[src]")) {
      if (inScope(el)) add(el.currentSrc || el.src, el.alt || el.title, el.tagName.toLowerCase());
    }
    return out;
  }

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (!msg || msg.type !== "collect-links") return false;
    try {
      sendResponse({ links: collect(!!msg.selection) });
    } catch (e) {
      sendResponse({ links: [], error: String(e) });
    }
    return false;
  });
})();


// ---------------------------------------------------------------- Alt+click bypass
// As in IDM, holding Alt while clicking a link lets the browser download it itself (Chrome's
// Alt+click is "save link"). The background is told on mousedown, before the download exists.
(() => {
  if (window.__idmCloneBypass) return;
  window.__idmCloneBypass = true;
  document.addEventListener("mousedown", (e) => {
    if (!e.altKey || e.button !== 0) return;
    const a = e.target && e.target.closest ? e.target.closest("a[href]") : null;
    if (!a) return;
    try { chrome.runtime.sendMessage({ type: "bypass", url: a.href }); } catch (_e) { /* extension reloaded */ }
  }, true);
})();
