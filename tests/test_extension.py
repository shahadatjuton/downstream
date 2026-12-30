"""Static checks on the browser extension and the host registration scripts: one manifest that
loads in Chromium browsers and Firefox, and a gecko id that every registration path agrees on."""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / "extension"


def test_manifest_targets_chromium_and_firefox():
    manifest = json.loads((EXT / "manifest.json").read_text("utf-8"))
    assert manifest["manifest_version"] == 3
    # Chromium runs the service worker; Firefox runs the same file as an event page.
    assert manifest["background"]["service_worker"] == "background.js"
    assert manifest["background"]["scripts"] == ["background.js"]
    gecko = manifest["browser_specific_settings"]["gecko"]
    assert re.fullmatch(r"[\w.-]+@[\w.-]+", gecko["id"])
    assert "nativeMessaging" in manifest["permissions"]


def test_gecko_id_is_consistent_everywhere():
    manifest = json.loads((EXT / "manifest.json").read_text("utf-8"))
    gecko_id = manifest["browser_specific_settings"]["gecko"]["id"]
    key = json.loads((EXT / ".extension-key.json").read_text("utf-8"))
    assert key["gecko_id"] == gecko_id
    iss = (ROOT / "packaging" / "installer.iss").read_text("utf-8")
    assert f'#define GeckoId "{gecko_id}"' in iss
    assert "Software\\Mozilla\\NativeMessagingHosts" in iss
    assert '"allowed_extensions": ["{#GeckoId}"]' in iss
    ps1 = (ROOT / "scripts" / "register-browser.ps1").read_text("utf-8")
    assert "Software\\Mozilla\\NativeMessagingHosts" in ps1
    assert "allowed_extensions" in ps1 and "$keyInfo.gecko_id" in ps1


def test_background_handles_missing_onDeterminingFilename():  # noqa: N802
    js = (EXT / "background.js").read_text("utf-8")
    assert "if (chrome.downloads.onDeterminingFilename)" in js
    assert "chrome.downloads.onCreated.addListener" in js
    assert js.count("interceptDownload(item)") >= 2


def test_video_panel_appears_on_playback_and_talks_to_the_background():
    """The 'Download this video' panel: shown when a video starts playing (not only on hover),
    with a menu fed by the background script's list for the sender's own tab."""
    content = (EXT / "content.js").read_text("utf-8")
    assert 'document.addEventListener("playing"' in content, "the panel must not depend on mouse movement"
    assert "Download this video" in content
    assert "fullscreenElement" in content
    assert '{ type: "overlay-list" }' in content and 'type: "video-button"' in content
    background = (EXT / "background.js").read_text("utf-8")
    for message in ("overlay-list", "video-button", "download", "magnet"):
        assert f'msg.type === "{message}"' in background
    assert "mediaByTab.get(sender.tab.id)" in background
    manifest = json.loads((EXT / "manifest.json").read_text("utf-8"))
    script = manifest["content_scripts"][0]
    assert script["all_frames"] is True and script["js"] == ["content.js"], "embedded players live in frames"


def test_video_panel_hides_when_the_player_is_covered():
    """Found in a real Chrome run: the panel showed on top of a cookie dialog lying over the player."""
    content = (EXT / "content.js").read_text("utf-8")
    assert "function covered(v, r)" in content and "if (covered(v, r)) { hide(); return; }" in content
    assert "function partOfPlayer(el, v, r)" in content


_BYPASS_HARNESS = r"""
const fs = require("fs"), vm = require("vm");
const listeners = {}, cancelled = [];
const ev = (name) => ({ addListener: (f) => { listeners[name] = f; } });
const chrome = {
  runtime: { onMessage: ev("message"), onInstalled: ev("installed"), onStartup: ev("startup"),
             sendNativeMessage: (_h, _m, cb) => cb({ ok: true }), lastError: null },
  downloads: { onDeterminingFilename: ev("dfn"), onCreated: ev("created"),
               cancel: async (id) => { cancelled.push(id); }, erase: async () => {}, download: () => {} },
  storage: { local: { get: async (d) => d, set: async () => {} }, onChanged: ev("changed") },
  cookies: { getAll: async () => [] },
  webRequest: { onHeadersReceived: ev("headers"), onResponseStarted: ev("resp"), onBeforeRequest: ev("req") },
  tabs: { onRemoved: ev("tabRemoved"), onUpdated: ev("tabUpdated"), onActivated: ev("tabActivated"),
          query: async () => [], sendMessage: () => {} },
  contextMenus: { create: () => {}, removeAll: (cb) => cb && cb(), onClicked: ev("menu") },
  action: { setBadgeText: () => {}, setBadgeBackgroundColor: () => {} },
  notifications: { create: () => {} },
};
const ctx = { chrome, navigator: { userAgent: "test" }, console, URL, setTimeout, clearTimeout, Date, Promise };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[2], "utf8"), ctx);
const tick = () => new Promise((r) => setTimeout(r, 20));
const item = (id) => ({ id, url: "https://example.com/f.zip", finalUrl: "https://example.com/f.zip",
                        filename: "f.zip", referrer: "", mime: "application/zip", totalBytes: 5e6 });
(async () => {
  listeners.message({ type: "bypass", url: "https://example.com/f.zip" }, {}, () => {});
  await tick();
  listeners.dfn(item(1), () => {});   // Alt+click: the browser keeps it
  await tick();
  listeners.dfn(item(2), () => {});   // the next one is caught again
  await tick();
  console.log(JSON.stringify(cancelled));
})();
"""


def test_alt_click_leaves_one_download_to_the_browser(tmp_path):
    import shutil
    import subprocess

    import pytest

    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is not installed")
    harness = tmp_path / "harness.js"
    harness.write_text(_BYPASS_HARNESS, "utf-8")
    out = subprocess.run([node, str(harness), str(EXT / "background.js")], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout.strip().splitlines()[-1]) == [2]
    content = (EXT / "content.js").read_text("utf-8")
    assert 'type: "bypass"' in content and "e.altKey" in content
