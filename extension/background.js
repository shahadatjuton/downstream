// IDM Clone — background service worker (Manifest V3).
// 1. Intercepts browser downloads and hands them to the desktop app.
// 2. Watches network responses for video/audio streams and lists them per tab.
// Runs as a service worker in Chromium browsers and as an event page in Firefox (both are
// declared in manifest.json); `chrome.*` is available in both.
// 3. Adds "Download with IDM Clone" context menus.

const HOST = "com.idmclone.host";
const MEDIA_TYPES = /^(video\/|audio\/|application\/(vnd\.apple\.mpegurl|x-mpegurl|dash\+xml|octet-stream))/i;
const MEDIA_EXT = /\.(mp4|m4v|webm|mkv|mov|avi|flv|mp3|m4a|aac|ogg|wav|flac|m3u8|mpd|ts)(\?|#|$)/i;
const FILE_EXT = /\.(zip|rar|7z|tar|gz|bz2|xz|iso|exe|msi|apk|dmg|deb|rpm|pdf|epub|mp4|mkv|mp3|flac|torrent)(\?|#|$)/i;
const SKIP_HOSTS = /(^|\.)googlevideo\.com$|(^|\.)fbcdn\.net$|(^|\.)ttvnw\.net$/i;
const MIN_MEDIA_BYTES = 512 * 1024;

const mediaByTab = new Map(); // tabId -> Map(url -> {url, type, size, filename, pageUrl, ts})

// ---------------------------------------------------------------- settings
async function getSettings() {
  const d = await chrome.storage.local.get({
    intercept: true, sniff: true, magnets: true, minSizeMB: 1,
    captureTypes: "",   // extensions to catch, e.g. "zip exe mp4"; empty = every download
    excludeSites: "",   // hosts whose downloads stay in the browser, e.g. "drive.google.com"
  });
  return d;
}

// ---------------------------------------------------------------- native host
function sendToApp(msg) {
  return new Promise((resolve) => {
    try {
      chrome.runtime.sendNativeMessage(HOST, msg, (resp) => {
        if (chrome.runtime.lastError) {
          resolve({ ok: false, error: chrome.runtime.lastError.message });
        } else {
          resolve(resp || { ok: false, error: "no reply" });
        }
      });
    } catch (e) {
      resolve({ ok: false, error: String(e) });
    }
  });
}

async function cookieHeaderFor(url) {
  if (!/^https?:/i.test(url)) return ""; // magnet: and friends carry no cookies
  try {
    const cookies = await chrome.cookies.getAll({ url });
    if (!cookies.length) return "";
    return cookies.map((c) => `${c.name}=${c.value}`).join("; ");
  } catch (_e) {
    return "";
  }
}

async function addDownload({ url, filename, referrer, pageUrl, kind, tabId, mime, size }) {
  const headers = {};
  if (referrer) headers["Referer"] = referrer;
  const cookie = await cookieHeaderFor(url);
  if (cookie) headers["Cookie"] = cookie;
  headers["User-Agent"] = navigator.userAgent;
  const resp = await sendToApp({
    cmd: "add",
    url,
    filename: filename || "",
    referrer: referrer || pageUrl || "",
    page_url: pageUrl || "",
    kind: kind || "auto",
    mime: mime || "",
    size: size || 0,
    headers,
  });
  if (!resp.ok) {
    notify("IDM Clone", resp.error || "Could not send to IDM Clone");
    if (tabId !== undefined && kind === "download") {
      // Fall back to the browser download so the user doesn't lose the file.
      chrome.downloads.download({ url, filename: filename || undefined });
    }
  }
  return resp;
}

function notify(title, message) {
  if (!chrome.notifications) return;
  chrome.notifications.create({ type: "basic", iconUrl: "icons/128.png", title, message });
}

// ---------------------------------------------------------------- capture rules
function splitList(text) {
  return String(text || "").toLowerCase().split(/[\s,;]+/).map((x) => x.replace(/^[*.]+/, "")).filter(Boolean);
}

function hostOf(url) {
  try { return new URL(url).hostname.toLowerCase(); } catch (_e) { return ""; }
}

function extensionOf(item) {
  const name = (item.filename || "").split(/[\\/]/).pop() || (item.finalUrl || item.url || "").split(/[?#]/)[0].split("/").pop() || "";
  const dot = name.lastIndexOf(".");
  return dot > 0 ? name.slice(dot + 1).toLowerCase() : "";
}

// IDM's "automatically start downloading the following file types" and "don't start downloading
// from the following sites", decided before the browser's own download is cancelled.
function captureAllowed(item, settings) {
  const types = splitList(settings.captureTypes);
  if (types.length && !types.includes(extensionOf(item))) return false;
  const blocked = splitList(settings.excludeSites);
  if (blocked.length) {
    const hosts = [hostOf(item.finalUrl || item.url), hostOf(item.referrer || "")].filter(Boolean);
    if (hosts.some((h) => blocked.some((b) => h === b || h.endsWith("." + b)))) return false;
  }
  return true;
}

// ---------------------------------------------------------------- download interception
const handled = new Set();
// Alt+click on a link (content.js) leaves the next download that starts within a few seconds to the
// browser. A time window rather than the URL, because redirects change the address.
const BYPASS_MS = 5000;
let bypassUntil = 0;

async function interceptDownload(item) {
    const settings = await getSettings();
    if (!settings.intercept) return;
    if (!/^https?:/i.test(item.url) && !/^https?:/i.test(item.finalUrl || "")) return;
    if (item.byExtensionId) return; // our own fallback or another extension
    if (Date.now() < bypassUntil) { bypassUntil = 0; return; } // Alt+click: the browser keeps it
    if (!captureAllowed(item, settings)) return; // not a type / site the user wants caught: the browser keeps it
    if (handled.has(item.id)) return;
    handled.add(item.id);
    const url = item.finalUrl || item.url;
    try {
      await chrome.downloads.cancel(item.id);
      await chrome.downloads.erase({ id: item.id });
    } catch (_e) {
      return;
    }
    await addDownload({
      url,
      filename: item.filename ? item.filename.split(/[\\/]/).pop() : "",
      referrer: item.referrer,
      pageUrl: item.referrer,
      kind: "download",
      mime: item.mime,
      size: item.totalBytes > 0 ? item.totalBytes : 0,
    });
}

if (chrome.downloads.onDeterminingFilename) {
  // Chromium: fires before the file is created, so cancelling leaves nothing behind.
  chrome.downloads.onDeterminingFilename.addListener((item, suggest) => {
    suggest();
    interceptDownload(item);
  });
} else {
  // Firefox has no onDeterminingFilename; onCreated fires as soon as the download starts.
  chrome.downloads.onCreated.addListener((item) => {
    interceptDownload(item);
  });
}

// ---------------------------------------------------------------- media sniffing
function headerValue(headers, name) {
  const h = (headers || []).find((x) => x.name.toLowerCase() === name);
  return h ? h.value || "" : "";
}

chrome.webRequest.onHeadersReceived.addListener(
  (details) => {
    if (details.tabId < 0) return;
    const ct = headerValue(details.responseHeaders, "content-type");
    const len = parseInt(headerValue(details.responseHeaders, "content-length") || "0", 10);
    const url = details.url;
    let host = "";
    try {
      host = new URL(url).hostname;
    } catch (_e) {
      return;
    }
    if (SKIP_HOSTS.test(host)) return; // chunked CDN streams (YouTube etc.) — use the page URL instead
    const isMedia = MEDIA_TYPES.test(ct) || MEDIA_EXT.test(url);
    if (!isMedia) return;
    const isPlaylist = /m3u8|mpd|mpegurl|dash/i.test(ct + url);
    if (!isPlaylist && len && len < MIN_MEDIA_BYTES) return;
    if (!isPlaylist && !len && !/^video\/|^audio\//i.test(ct)) return;
    getSettings().then((s) => {
      if (!s.sniff) return;
      let list = mediaByTab.get(details.tabId);
      if (!list) {
        list = new Map();
        mediaByTab.set(details.tabId, list);
      }
      const clean = url.split("#")[0];
      if (list.has(clean)) return;
      const name = clean.split("?")[0].split("/").pop() || "video";
      list.set(clean, { url: clean, type: ct.split(";")[0], size: len, filename: name, pageUrl: details.initiator || "", ts: Date.now(), playlist: isPlaylist });
      if (list.size > 30) list.delete(list.keys().next().value);
      updateBadge(details.tabId);
    });
  },
  { urls: ["<all_urls>"], types: ["media", "xmlhttprequest", "other", "object"] },
  ["responseHeaders"]
);

function updateBadge(tabId) {
  const list = mediaByTab.get(tabId);
  const n = list ? list.size : 0;
  chrome.action.setBadgeText({ tabId, text: n ? String(n) : "" });
  chrome.action.setBadgeBackgroundColor({ tabId, color: "#2d7dd2" });
}

chrome.tabs.onRemoved.addListener((tabId) => mediaByTab.delete(tabId));
chrome.webNavigation?.onCommitted?.addListener((d) => {
  if (d.frameId === 0) {
    mediaByTab.delete(d.tabId);
    updateBadge(d.tabId);
  }
});
chrome.tabs.onUpdated.addListener((tabId, info) => {
  if (info.status === "loading" && info.url) {
    mediaByTab.delete(tabId);
    updateBadge(tabId);
  }
});

// ---------------------------------------------------------------- context menus
chrome.runtime.onStartup.addListener(() => {
  sendToApp({ cmd: "hello", version: chrome.runtime.getManifest().version }).then(() => {});
});

chrome.runtime.onInstalled.addListener(() => {
  // Tell the desktop app we exist, so its setup screen can show "extension connected".
  sendToApp({ cmd: "hello", version: chrome.runtime.getManifest().version }).then(() => {});
  chrome.contextMenus.create({ id: "dl-link", title: "Download link with IDM Clone", contexts: ["link"] });
  chrome.contextMenus.create({ id: "dl-media", title: "Download with IDM Clone", contexts: ["video", "audio", "image"] });
  chrome.contextMenus.create({ id: "dl-page", title: "Download video from this page with IDM Clone", contexts: ["page", "frame"] });
  chrome.contextMenus.create({ id: "dl-all", title: "Download all links with IDM Clone", contexts: ["page"] });
  chrome.contextMenus.create({ id: "dl-selection", title: "Download selected links with IDM Clone", contexts: ["selection"] });
});

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  const pageUrl = info.pageUrl || (tab && tab.url) || "";
  if (info.menuItemId === "dl-link" && info.linkUrl) {
    const kind = /^magnet:/i.test(info.linkUrl) ? "torrent" : "auto";
    await addDownload({ url: info.linkUrl, referrer: pageUrl, pageUrl, kind });
  } else if (info.menuItemId === "dl-media" && info.srcUrl) {
    await addDownload({ url: info.srcUrl, referrer: pageUrl, pageUrl, kind: "file" });
  } else if (info.menuItemId === "dl-page" && pageUrl) {
    await addDownload({ url: pageUrl, referrer: pageUrl, pageUrl, kind: "media" });
  } else if ((info.menuItemId === "dl-all" || info.menuItemId === "dl-selection") && tab) {
    // The page itself lists its links (it sees what the logged-in user sees); the app shows them to pick from.
    const selection = info.menuItemId === "dl-selection";
    chrome.tabs.sendMessage(tab.id, { type: "collect-links", selection }, { frameId: info.frameId || 0 }, async (resp) => {
      if (chrome.runtime.lastError || !resp || !resp.links) {
        notify("IDM Clone", "Could not read the links of this page. Reload the page and try again.");
        return;
      }
      if (!resp.links.length) {
        notify("IDM Clone", selection ? "No links in the selection." : "No links found on this page.");
        return;
      }
      const sent = await sendToApp({ cmd: "grab", page_url: pageUrl, links: resp.links });
      if (!sent.ok) notify("IDM Clone", sent.error || "Could not send to IDM Clone");
    });
  }
});

// ---------------------------------------------------------------- popup API
chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  (async () => {
    const tabUrl = (sender && sender.tab && sender.tab.url) || "";
    if (msg.type === "overlay-list") {
      // The panel on a video asks what was seen on its own tab (it cannot know its tab id).
      const list = sender && sender.tab ? mediaByTab.get(sender.tab.id) : null;
      sendResponse({ ok: true, items: list ? [...list.values()].sort((a, b) => b.ts - a.ts) : [] });
    } else if (msg.type === "list") {
      const list = mediaByTab.get(msg.tabId);
      sendResponse({ items: list ? [...list.values()].sort((a, b) => b.ts - a.ts) : [] });
    } else if (msg.type === "download") {
      sendResponse(await addDownload(msg.item));
    } else if (msg.type === "page-video") {
      sendResponse(await addDownload({ url: msg.pageUrl, referrer: msg.pageUrl, pageUrl: msg.pageUrl, kind: "media" }));
    } else if (msg.type === "video-button") {
      // From the floating button over a <video>. Direct media file -> file download; otherwise (blob:/MSE
      // players such as YouTube) hand the page to yt-dlp through the app's quality picker.
      const src = msg.src || "";
      // A frame without an address of its own (about:blank, srcdoc) is analysed through its tab's page.
      const pageUrl = /^https?:/i.test(msg.pageUrl || "") ? msg.pageUrl : tabUrl;
      let direct = /^https?:/i.test(src);
      try { if (direct && SKIP_HOSTS.test(new URL(src).hostname)) direct = false; } catch (_e) { direct = false; }
      if (direct) {
        sendResponse(await addDownload({ url: src, referrer: pageUrl, pageUrl, kind: "file" }));
      } else if (!pageUrl) {
        sendResponse({ ok: false, error: "This page has no address IDM Clone can open" });
      } else {
        sendResponse(await addDownload({ url: pageUrl, referrer: pageUrl, pageUrl, kind: "media" }));
      }
    } else if (msg.type === "magnet") {
      // A magnet link was clicked on a page (content.js). Torrents go straight to the app.
      const s = await getSettings();
      if (!s.magnets) { sendResponse({ ok: false, error: "disabled" }); return; }
      sendResponse(await addDownload({ url: msg.url, referrer: msg.pageUrl, pageUrl: msg.pageUrl, kind: "torrent" }));
    } else if (msg.type === "bypass") {
      bypassUntil = Date.now() + BYPASS_MS;
      sendResponse({ ok: true });
    } else if (msg.type === "ping") {
      sendResponse(await sendToApp({ cmd: "host-ping" }));
    } else if (msg.type === "show-app") {
      sendResponse(await sendToApp({ cmd: "show" }));
    } else {
      sendResponse({ ok: false, error: "unknown message" });
    }
  })();
  return true;
});
