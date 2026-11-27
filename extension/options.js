const DEFAULTS = { serverUrl: "http://127.0.0.1:8000", secret: "" };
const $ = (id) => document.getElementById(id);

function show(message, ok) {
  const status = $("status");
  status.textContent = message;
  status.className = ok ? "ok" : "error";
}

function isLocal(url) {
  try {
    const { protocol, hostname } = new URL(url);
    return protocol === "http:" && (hostname === "127.0.0.1" || hostname === "localhost");
  } catch {
    return false;
  }
}

async function load() {
  const { serverUrl, secret } = await chrome.storage.local.get(DEFAULTS);
  $("serverUrl").value = serverUrl;
  $("secret").value = secret;
}

async function save() {
  const serverUrl = $("serverUrl").value.trim() || DEFAULTS.serverUrl;
  if (!isLocal(serverUrl)) {
    show("Server URL must be http://127.0.0.1:<port> or http://localhost:<port>.", false);
    return false;
  }
  await chrome.storage.local.set({ serverUrl, secret: $("secret").value.trim() });
  show("Saved.", true);
  return true;
}

async function test() {
  if (!(await save())) return;
  const result = await chrome.runtime.sendMessage({ kind: "health" });
  if (result?.ok) {
    show(
      result.data.has_state
        ? "Connected. The server has seen a review card."
        : "Connected. Open bunpro.jp/reviews to start reporting cards.",
      true,
    );
  } else {
    show(result?.error || "No response from the extension.", false);
  }
}

$("save").addEventListener("click", save);
$("test").addEventListener("click", test);
load();
