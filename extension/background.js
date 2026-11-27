// Relays messages from the content script / options page to the local
// bunpro-mcp server. Runs in the extension's origin, so localhost is reachable
// (bunpro.jp itself can't call localhost).

const DEFAULTS = { serverUrl: "http://127.0.0.1:8000", secret: "" };
const KINDS = { state: "POST", selection: "POST", health: "GET" };

async function relay(kind, payload) {
  const { serverUrl, secret } = await chrome.storage.local.get(DEFAULTS);
  if (!secret) {
    return { ok: false, error: "Set the shared secret in the extension options." };
  }
  const init = { method: KINDS[kind], headers: { "X-Companion-Secret": secret } };
  if (init.method === "POST") {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(payload);
  }
  try {
    const response = await fetch(`${serverUrl.replace(/\/+$/, "")}/companion/${kind}`, init);
    if (response.status === 401) return { ok: false, error: "Secret doesn't match the server's." };
    if (response.status === 503) return { ok: false, error: "Bridge disabled on the server (no secret set)." };
    if (!response.ok) return { ok: false, error: `Server returned HTTP ${response.status}.` };
    return { ok: true, data: await response.json() };
  } catch {
    return { ok: false, error: "Server unreachable. Is bunpro-mcp running?" };
  }
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (sender.id !== chrome.runtime.id || !message || !(message.kind in KINDS)) return false;
  relay(message.kind, message.payload).then(sendResponse);
  return true; // async response
});

// The toolbar icon (and Alt+Shift+K) opens the chat. Chromium browsers show it
// in the side panel; browsers without one get a small pop-out window instead.
if (chrome.sidePanel?.setPanelBehavior) {
  chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true }).catch(() => {});
} else {
  chrome.action.onClicked.addListener(() => {
    chrome.windows.create({
      url: chrome.runtime.getURL("panel.html"),
      type: "popup",
      width: 420,
      height: 680,
    });
  });
}

// Content scripts only load into pages opened after install, so inject into
// bunpro.jp tabs that are already open when the extension is installed or reloaded.
chrome.runtime.onInstalled.addListener(async () => {
  const tabs = await chrome.tabs.query({ url: "https://bunpro.jp/*" });
  for (const tab of tabs) {
    try {
      await chrome.scripting.insertCSS({ target: { tabId: tab.id }, files: ["content.css"] });
      await chrome.scripting.executeScript({ target: { tabId: tab.id }, files: ["content.js"] });
    } catch {
      // Tab is discarded or not scriptable; it will pick the script up on reload.
    }
  }
});
