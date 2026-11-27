// Bunpro Review Companion content script.
//
// 1. Watches Bunpro's #quiz-metadata-element (data-meta-* attributes) and
//    reports the card on screen + typed answer to the local server.
// 2. Word picker: Alt+Shift+P or the floating pill. Hover highlights a word,
//    click sends it. With text already selected, the selection is sent instead.
(() => {
  "use strict";

  const META_SELECTOR = "#quiz-metadata-element";
  const SENTENCE_SELECTORS = [".QuestionSentenceQuestionCloze", ".bp-quiz-question"];
  const HIGHLIGHT = "bpc-pick";
  const segmenter =
    typeof Intl.Segmenter === "function" ? new Intl.Segmenter("ja", { granularity: "word" }) : null;

  // A copy injected before an extension reload leaves its pill behind; clear it.
  document.querySelectorAll(".bpc-ui").forEach((el) => el.remove());

  let observed = null;
  let observer = null;
  let watchTimer = null;
  let heartbeatTimer = null;
  let lastSent = "";
  let lastState = null;
  let debounce = null;
  let picking = false;
  let hovered = null; // { text, context }
  let pill = null;

  // ---- messaging ---------------------------------------------------------

  function send(kind, payload) {
    return new Promise((resolve) => {
      try {
        chrome.runtime.sendMessage({ kind, payload }, (response) => {
          if (chrome.runtime.lastError) {
            resolve({ ok: false, error: "Extension was reloaded. Refresh this page." });
          } else {
            resolve(response || { ok: false, error: "No response" });
          }
        });
      } catch {
        resolve({ ok: false, error: "Extension was reloaded. Refresh this page." });
      }
    });
  }

  // ---- reading the page --------------------------------------------------

  function visibleText(el) {
    if (!el) return null;
    const clone = el.cloneNode(true);
    clone.querySelectorAll("rt, rp, input, button").forEach((n) => n.remove());
    const text = clone.textContent.replace(/\s+/g, " ").trim();
    return text ? text.slice(0, 500) : null;
  }

  function sentenceText() {
    for (const selector of SENTENCE_SELECTORS) {
      const el = document.querySelector(selector);
      if (el) return visibleText(el);
    }
    return null;
  }

  function readState(meta) {
    const d = meta.dataset;
    let info = {};
    try {
      info = JSON.parse(d.metaInfo || "{}") || {};
    } catch {
      info = {};
    }
    return {
      session_id: d.metaSessionId || null,
      reviewable_type: typeof info.type === "string" ? info.type : null,
      reviewable_id: Number.isInteger(info.id) ? info.id : null,
      question_mode: d.metaQuestionMode || null,
      input: (d.metaInput || "").slice(0, 200),
      is_post_attempt: d.metaIsPostAttempt === "true",
      is_correct: d.metaIsCorrect === "true",
      sentence: sentenceText(),
      page_url: location.href.slice(0, 500),
    };
  }

  function scheduleReport() {
    clearTimeout(debounce);
    debounce = setTimeout(report, 400);
  }

  async function report() {
    if (!observed || !document.contains(observed)) return;
    const state = readState(observed);
    lastState = state;
    const key = JSON.stringify(state);
    if (key === lastSent || state.reviewable_id === null) return;
    // Only the tab the user can see reports, so a forgotten background tab
    // can't overwrite the card they're actually on.
    if (document.visibilityState !== "visible") return;
    const result = await send("state", state);
    if (result.ok) lastSent = key;
    setStatus(result.ok ? "ok" : "error", result.error);
  }

  function teardown() {
    clearInterval(watchTimer);
    clearInterval(heartbeatTimer);
    clearTimeout(debounce);
    observer?.disconnect();
    stopPicker();
    document.removeEventListener("keydown", onShortcut, true);
    document.removeEventListener("visibilitychange", onVisible);
    window.removeEventListener("focus", onVisible);
    pill?.remove();
    pill = null;
    observed = null;
  }

  function watch() {
    if (!chrome.runtime?.id) {
      teardown(); // extension was reloaded or removed; the new copy takes over
      return;
    }
    const meta = document.querySelector(META_SELECTOR);
    if (meta === observed) return;
    observer?.disconnect();
    observed = meta;
    lastSent = "";
    if (!meta) {
      pill?.remove();
      pill = null;
      return;
    }
    ensurePill();
    observer = new MutationObserver(scheduleReport);
    observer.observe(meta, { attributes: true });
    scheduleReport();
  }

  // ---- UI: pill + toast --------------------------------------------------

  function ensurePill() {
    if (pill && document.contains(pill)) return;
    pill = document.createElement("button");
    pill.type = "button";
    pill.className = "bpc-ui bpc-pill";
    pill.innerHTML = '<span class="bpc-dot"></span><span class="bpc-label">Pick word</span>';
    pill.title = "Bunpro Review Companion: pick a word (Alt+Shift+P)";
    pill.addEventListener("click", (event) => {
      event.preventDefault();
      event.stopPropagation();
      if (!sendNativeSelection()) togglePicker();
    });
    document.body.appendChild(pill);
  }

  function setStatus(status, error) {
    if (!pill) return;
    pill.dataset.status = status;
    pill.title =
      status === "error"
        ? `Companion: ${error}`
        : "Bunpro Review Companion: connected. Pick a word (Alt+Shift+P)";
  }

  function toast(message, isError = false) {
    const el = document.createElement("div");
    el.className = `bpc-ui bpc-toast${isError ? " bpc-toast-error" : ""}`;
    el.textContent = message;
    document.body.appendChild(el);
    setTimeout(() => el.classList.add("bpc-toast-hide"), 1800);
    setTimeout(() => el.remove(), 2300);
  }

  // ---- picker ------------------------------------------------------------

  function textNodesOf(container) {
    const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT, {
      acceptNode: (node) =>
        node.parentElement?.closest("rt, rp, .bpc-ui")
          ? NodeFilter.FILTER_REJECT
          : NodeFilter.FILTER_ACCEPT,
    });
    const nodes = [];
    let offset = 0;
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      nodes.push({ node: n, start: offset });
      offset += n.data.length;
    }
    return { nodes, text: nodes.map((n) => n.node.data).join("") };
  }

  function caretAt(x, y) {
    if (document.caretPositionFromPoint) {
      const pos = document.caretPositionFromPoint(x, y);
      return pos && { node: pos.offsetNode, offset: pos.offset };
    }
    const range = document.caretRangeFromPoint?.(x, y);
    return range && { node: range.startContainer, offset: range.startOffset };
  }

  function rangeFor(nodes, start, end) {
    const range = document.createRange();
    let started = false;
    for (const { node, start: nodeStart } of nodes) {
      const nodeEnd = nodeStart + node.data.length;
      if (!started && start < nodeEnd) {
        range.setStart(node, start - nodeStart);
        started = true;
      }
      if (started && end <= nodeEnd) {
        range.setEnd(node, end - nodeStart);
        return range;
      }
    }
    return null;
  }

  function wordAt(x, y) {
    const caret = caretAt(x, y);
    if (!caret || caret.node.nodeType !== Node.TEXT_NODE) return null;
    if (caret.node.parentElement?.closest(".bpc-ui")) return null;
    let textNode = caret.node;
    // Hovering furigana: use the kanji it belongs to.
    if (textNode.parentElement?.closest("rt")) {
      const ruby = textNode.parentElement.closest("ruby");
      const base = ruby && textNodesOf(ruby).nodes[0];
      if (!base) return null;
      textNode = base.node;
      caret.offset = 0;
    }
    const container = textNode.parentElement?.closest("p, div, li, td, h1, h2, h3") || textNode.parentElement;
    const { nodes, text } = textNodesOf(container);
    const entry = nodes.find((n) => n.node === textNode);
    if (!entry || !text.trim()) return null;
    const index = Math.min(entry.start + caret.offset, text.length - 1);

    let start = entry.start;
    let end = entry.start + textNode.data.length;
    if (segmenter) {
      for (const seg of segmenter.segment(text)) {
        if (index >= seg.index && index < seg.index + seg.segment.length) {
          if (!seg.isWordLike) return null;
          start = seg.index;
          end = seg.index + seg.segment.length;
          break;
        }
      }
    }
    const word = text.slice(start, end).trim();
    if (!word || word.length > 40) return null;
    return { text: word, context: text.trim().slice(0, 500), range: rangeFor(nodes, start, end) };
  }

  function setHighlight(range) {
    if (!("highlights" in CSS)) return;
    if (range) CSS.highlights.set(HIGHLIGHT, new Highlight(range));
    else CSS.highlights.delete(HIGHLIGHT);
  }

  function onMove(event) {
    hovered = wordAt(event.clientX, event.clientY);
    setHighlight(hovered?.range || null);
  }

  function swallow(event) {
    if (event.target instanceof Element && event.target.closest(".bpc-pill")) return;
    event.preventDefault();
    event.stopPropagation();
  }

  async function onPick(event) {
    swallow(event);
    if (event.target instanceof Element && event.target.closest(".bpc-pill")) return;
    const pick = hovered || wordAt(event.clientX, event.clientY);
    stopPicker();
    if (pick) await sendSelection(pick.text, pick.context);
  }

  function onKey(event) {
    if (event.key === "Escape") {
      event.preventDefault();
      stopPicker();
    }
  }

  function startPicker() {
    picking = true;
    document.documentElement.classList.add("bpc-picking");
    pill?.classList.add("bpc-active");
    document.addEventListener("mousemove", onMove, true);
    document.addEventListener("mousedown", swallow, true);
    document.addEventListener("mouseup", swallow, true);
    document.addEventListener("click", onPick, true);
    document.addEventListener("keydown", onKey, true);
  }

  function stopPicker() {
    picking = false;
    hovered = null;
    setHighlight(null);
    document.documentElement.classList.remove("bpc-picking");
    pill?.classList.remove("bpc-active");
    document.removeEventListener("mousemove", onMove, true);
    document.removeEventListener("mousedown", swallow, true);
    document.removeEventListener("mouseup", swallow, true);
    document.removeEventListener("click", onPick, true);
    document.removeEventListener("keydown", onKey, true);
  }

  function togglePicker() {
    if (picking) stopPicker();
    else startPicker();
  }

  async function sendSelection(text, context) {
    lastSent = ""; // picking on this tab makes it the authoritative card
    await report();
    const payload = {
      text: text.slice(0, 200),
      sentence: (context || sentenceText() || "").slice(0, 500) || null,
      reviewable_type: lastState?.reviewable_type ?? null,
      reviewable_id: lastState?.reviewable_id ?? null,
    };
    const result = await send("selection", payload);
    setStatus(result.ok ? "ok" : "error", result.error);
    toast(result.ok ? `Sent 「${payload.text}」 to the companion` : result.error, !result.ok);
  }

  function sendNativeSelection() {
    const selection = window.getSelection();
    const text = selection?.toString().trim();
    if (!text || text.length > 200) return false;
    const anchor = selection.anchorNode?.parentElement;
    sendSelection(text, visibleText(anchor?.closest("p, div, li") || anchor));
    selection.removeAllRanges();
    return true;
  }

  function onShortcut(event) {
    if (event.altKey && event.shiftKey && event.code === "KeyP" && observed) {
      event.preventDefault();
      event.stopPropagation();
      if (!sendNativeSelection()) togglePicker();
    }
  }

  function onVisible() {
    if (document.visibilityState === "visible" && observed) {
      lastSent = ""; // re-assert this tab's card when the user comes back to it
      scheduleReport();
    }
  }

  document.addEventListener("keydown", onShortcut, true);
  document.addEventListener("visibilitychange", onVisible);
  window.addEventListener("focus", onVisible);

  // Bunpro is a single-page app: the reviews view (and its metadata element)
  // can appear or be replaced without a page load.
  watchTimer = setInterval(watch, 1000);
  // Re-send the visible card now and then, so the server recovers its state
  // after a restart without waiting for the next card.
  heartbeatTimer = setInterval(() => {
    if (observed && document.visibilityState === "visible") {
      lastSent = "";
      scheduleReport();
    }
  }, 30000);
  watch();
})();
