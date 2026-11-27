// Review Companion chat panel. A plain extension page: Chromium shows it in the
// side panel, other browsers in a pop-out window (or a sidebar later). It
// streams replies from the local server's /companion/chat endpoint, which runs
// Claude Code with the bunpro tools.

const DEFAULTS = { serverUrl: "http://127.0.0.1:8000", secret: "" };
const STORE_KEY = "companionChat";
const MAX_SAVED = 60;
const TOOL_LABELS = {
  get_current_card: "Looking at your current card…",
  get_card_context: "Reading the card…",
  find_review_card: "Finding the card…",
  get_grammar_point: "Reading Bunpro's grammar notes…",
  search_grammar: "Searching Bunpro's grammar…",
  lookup_wanikani: "Checking WaniKani…",
  search_vocab: "Searching vocabulary…",
};

const $ = (id) => document.getElementById(id);
const log = $("log");
const input = $("input");
const sendButton = $("send");

let sessionId = null;
let history = []; // [{ role: "user" | "bot", text, error? }]
let controller = null;

// ---- storage (survives closing and reopening the panel) -------------------

const sessionStore = chrome.storage.session ?? chrome.storage.local;

async function loadChat() {
  const saved = (await sessionStore.get(STORE_KEY))[STORE_KEY];
  if (saved) {
    sessionId = saved.sessionId ?? null;
    history = Array.isArray(saved.history) ? saved.history : [];
  }
  history.forEach((m) => addMessage(m.role, m.text, m.error));
}

function saveChat() {
  sessionStore.set({ [STORE_KEY]: { sessionId, history: history.slice(-MAX_SAVED) } });
}

// ---- rendering --------------------------------------------------------------

function escapeHtml(text) {
  return text.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}

function inline(text) {
  return escapeHtml(text)
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
}

// Minimal Markdown: paragraphs, bullet/numbered lists, **bold**, `code`.
// Everything is escaped first, so model output can't inject HTML.
function renderMarkdown(text) {
  const blocks = text.trim().split(/\n{2,}/);
  return blocks
    .map((block) => {
      const lines = block.split("\n");
      if (lines.every((l) => /^\s*[-*•]\s+/.test(l))) {
        return `<ul>${lines.map((l) => `<li>${inline(l.replace(/^\s*[-*•]\s+/, ""))}</li>`).join("")}</ul>`;
      }
      if (lines.every((l) => /^\s*\d+[.)]\s+/.test(l))) {
        return `<ol>${lines.map((l) => `<li>${inline(l.replace(/^\s*\d+[.)]\s+/, ""))}</li>`).join("")}</ol>`;
      }
      return `<p>${lines.map(inline).join("<br>")}</p>`;
    })
    .join("");
}

function addMessage(role, text, error = false) {
  $("empty")?.remove();
  const el = document.createElement("div");
  el.className = `msg ${role}${error ? " error" : ""}`;
  const body = document.createElement("div");
  body.className = "body";
  if (role === "bot" && !error) body.innerHTML = renderMarkdown(text);
  else body.textContent = text;
  const status = document.createElement("div");
  status.className = "status";
  el.append(body, status);
  log.appendChild(el);
  log.scrollTop = log.scrollHeight;
  return { el, body, status };
}

function setBusy(busy) {
  input.disabled = busy;
  document.querySelectorAll(".chips button").forEach((b) => (b.disabled = busy));
  sendButton.textContent = busy ? "Stop" : "Send";
  sendButton.type = busy ? "button" : "submit";
}

function setDot(status, title) {
  const dot = $("status-dot");
  dot.dataset.status = status;
  dot.title = title;
}

// ---- server ----------------------------------------------------------------

async function settings() {
  return chrome.storage.local.get(DEFAULTS);
}

async function checkHealth() {
  const { serverUrl, secret } = await settings();
  if (!secret) return setDot("error", "Set the shared secret in Settings (⚙).");
  try {
    const r = await fetch(`${serverUrl.replace(/\/+$/, "")}/companion/health`, {
      headers: { "X-Companion-Secret": secret },
    });
    if (r.status === 401) return setDot("error", "Secret doesn't match the server's. Check Settings (⚙).");
    if (!r.ok) return setDot("error", `Server returned HTTP ${r.status}.`);
    const data = await r.json();
    if (!data.chat_available) return setDot("error", "Claude Code isn't available to the server.");
    if (!data.has_state) return setDot("warn", "Connected. Open a Bunpro review so I can see the card.");
    setDot("ok", "Connected. I can see your current card.");
  } catch {
    setDot("error", "Server unreachable. Is bunpro-mcp running?");
  }
}

async function* readEvents(response) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let newline;
    while ((newline = buffer.indexOf("\n")) >= 0) {
      const line = buffer.slice(0, newline).trim();
      buffer = buffer.slice(newline + 1);
      if (line) {
        try {
          yield JSON.parse(line);
        } catch {
          // ignore malformed lines
        }
      }
    }
  }
}

async function send(message) {
  message = message.trim();
  if (!message || controller) return;
  addMessage("user", message);
  history.push({ role: "user", text: message });
  saveChat();

  const bot = addMessage("bot", "");
  bot.status.textContent = "Thinking…";
  let text = "";
  let failed = null;
  controller = new AbortController();
  setBusy(true);

  try {
    const { serverUrl, secret } = await settings();
    if (!secret) throw new Error("Set the shared secret in Settings (⚙) first.");
    const response = await fetch(`${serverUrl.replace(/\/+$/, "")}/companion/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Companion-Secret": secret },
      body: JSON.stringify({ message, session_id: sessionId }),
      signal: controller.signal,
    });
    if (response.status === 409) throw new Error("Still answering the previous message.");
    if (response.status === 401) throw new Error("Secret doesn't match the server's. Check Settings (⚙).");
    if (!response.ok) throw new Error(`Server returned HTTP ${response.status}.`);

    for await (const event of readEvents(response)) {
      if (event.type === "session") {
        sessionId = event.session_id;
      } else if (event.type === "tool") {
        bot.status.textContent = TOOL_LABELS[event.name] ?? `Using ${event.name}…`;
      } else if (event.type === "text") {
        text += event.text;
        bot.body.innerHTML = renderMarkdown(text);
        bot.status.textContent = "";
        log.scrollTop = log.scrollHeight;
      } else if (event.type === "error") {
        failed = event.message;
      }
    }
  } catch (error) {
    if (error.name === "AbortError") failed = text ? null : "Stopped.";
    else failed = error.message.startsWith("Failed to fetch") ? "Server unreachable. Is bunpro-mcp running?" : error.message;
  } finally {
    controller = null;
    setBusy(false);
    bot.status.textContent = "";
    input.focus();
  }

  if (failed && !text) {
    bot.el.classList.add("error");
    bot.body.textContent = failed;
    history.push({ role: "bot", text: failed, error: true });
  } else {
    if (failed) bot.status.textContent = failed;
    history.push({ role: "bot", text });
  }
  saveChat();
  checkHealth();
}

// ---- wiring ------------------------------------------------------------------

$("composer").addEventListener("submit", (event) => {
  event.preventDefault();
  const message = input.value;
  input.value = "";
  send(message);
});

sendButton.addEventListener("click", (event) => {
  if (controller) {
    event.preventDefault();
    controller.abort();
  }
});

input.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    $("composer").requestSubmit();
  }
});

document.querySelectorAll(".chips button").forEach((button) =>
  button.addEventListener("click", () => send(button.dataset.prompt)),
);

$("new-chat").addEventListener("click", () => {
  if (controller) controller.abort();
  sessionId = null;
  history = [];
  saveChat();
  log.innerHTML = '<div id="empty" class="empty"><p>New chat. Ask about the card you\'re reviewing.</p></div>';
  input.focus();
});

$("settings").addEventListener("click", () => chrome.runtime.openOptionsPage());

loadChat();
checkHealth();
setInterval(checkHealth, 15000);
input.focus();
