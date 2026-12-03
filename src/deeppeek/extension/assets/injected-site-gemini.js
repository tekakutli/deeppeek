// =====================================================================
// injected-site-gemini.js — Gemini (gemini.google.com) site adapter
// =====================================================================
(function () {
  "use strict";
  if (!window.__dsx__) window.__dsx__ = {};
  if (!window.__dsx__.sites) window.__dsx__.sites = {};

  const SEND_BUTTON_SEL = [
    'button.send-button',
    'button[aria-label*="Send" i]',
    'button[data-testid*="send" i]',
    '[role="button"][aria-label*="Send" i]',
  ].join(", ");

  const STRICT_COMPOSER_SELECTORS = [
    'rich-textarea div.ql-editor[contenteditable="true"]',
    'rich-textarea [contenteditable="true"][role="textbox"]',
    'rich-textarea [contenteditable="true"]',
    'div.ql-editor[contenteditable="true"]',
    'div[contenteditable="true"][role="textbox"]',
  ];

  const COMPOSER_STRATEGIES = [
    'rich-textarea div.ql-editor[contenteditable="true"]',
    'rich-textarea [contenteditable="true"][role="textbox"]',
    'rich-textarea [contenteditable="true"]',
    'div.ql-editor[contenteditable="true"]',
    'div[contenteditable="true"][role="textbox"]',
    'textarea',
  ];

  const MESSAGE_TURN_SEL = [
    "user-query",
    "model-response",
    ".conversation-turn",
    "[data-message-id]",
  ].join(", ");

  const ERROR_PATTERNS = [
    {
      name: "gemini-rate-limit",
      category: "rate_limit",
      retryable: true,
      hint: "Gemini is rate-limiting requests; wait a moment before retrying.",
      match: (t) =>
        /too many requests|rate limit|try again (later|shortly|in a)/i.test(t),
    },
    {
      name: "gemini-quota-exhausted",
      category: "quota_exhausted",
      retryable: false,
      hint: "Gemini quota is exhausted for this account; wait for reset or switch accounts.",
      match: (t) =>
        /quota.*(exceeded|exhausted)|usage limit|limit reached/i.test(t),
    },
    {
      name: "gemini-model-unavailable",
      category: "model_unavailable",
      retryable: true,
      hint: "Gemini reports the model is temporarily unavailable; retry shortly.",
      match: (t) =>
        /\b(model|service|gemini)\b.*\b(unavailable|overloaded)\b/i.test(t),
    },
  ];

  // Multilingual "stop"-style labels.  Gemini localizes the composer
  // stop button ("Stop response" / "Detener respuesta" / "Arrêter…"
  // / "停止生成" / etc.); the watcher's English-only check used to
  // silently return false, causing settleNow to fire mid-generation
  // and either emit stale content or time out with no output.
  function _matchesStopLabel(label) {
    if (!label) return false;
    const s = String(label).trim().toLowerCase();
    // Latin-script languages
    if (/^(stop|detener|cancel(ar)?|abbrechen|arr[eê]ter|ferma|parar)\b/i
        .test(s)) {
      return true;
    }
    // CJK (no word boundaries)
    if (/^停止/.test(s)) return true;
    return false;
  }

  function isGenerating() {
    for (const btn of document.querySelectorAll('button, [role="button"]')) {
      const r = btn.getBoundingClientRect();
      if (r.width === 0 || r.height === 0) continue;
      const label = btn.getAttribute("aria-label") || "";
      if (_matchesStopLabel(label)) return true;
      const text = (btn.textContent || "").trim();
      if (text && _matchesStopLabel(text)) return true;
    }
    return false;
  }

  function _isVisible(el) {
    if (!el || !el.isConnected) return false;
    const style = window.getComputedStyle ? window.getComputedStyle(el) : null;
    if (style && (style.display === "none" || style.visibility === "hidden")) {
      return false;
    }
    if (typeof window.__dsx__._isVisible === "function") {
      if (window.__dsx__._isVisible(el)) return true;
    }
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  }

  function getSessionIdFromURL() {
    const m = window.location.href.match(/\/app\/([A-Za-z0-9_-]+)/);
    return m ? m[1] : null;
  }

  function findChatContainer() {
    // Gemini has multiple <infinite-scroller> elements (chat list,
    // sidebar, main thread) and the first in document order is not
    // the conversation.  Preference order: outermost chat-window,
    // then <main class="chat-app">, then <chat-app>, then any
    // infinite-scroller — but only pick a candidate that actually
    // holds conversation turns.  Falls back to <body> so extraction
    // degrades gracefully rather than returning [].
    const candidates = [];
    for (const sel of [
      "chat-window",
      "main.chat-app",
      "chat-app",
      "infinite-scroller",
    ]) {
      for (const el of document.querySelectorAll(sel)) candidates.push(el);
    }
    for (const c of candidates) {
      if (c.querySelector("user-query") || c.querySelector("model-response")) {
        return c;
      }
    }
    return candidates[0] || document.body;
  }

  function countMessages(container) {
    const root = container || findChatContainer();
    if (!root) return 0;
    const turns = root.querySelectorAll("user-query, model-response");
    if (turns.length) return turns.length;
    return root.querySelectorAll(MESSAGE_TURN_SEL).length;
  }

  function lastMessageEl(container) {
    const root = container || findChatContainer();
    if (!root) return null;
    const responses = root.querySelectorAll("model-response");
    if (responses.length) return responses[responses.length - 1];
    const turns = root.querySelectorAll(MESSAGE_TURN_SEL);
    return turns.length ? turns[turns.length - 1] : null;
  }

  function findAnswerMarkdown(messageEl, isInsideThinking) {
    if (!messageEl) return null;
    // Ordered by specificity.  NOTE: .response-content and
    // .response-container are intentionally excluded — they wrap the
    // "Gemini dijo" chrome line, not just the answer body.  The
    // elements below all report the bare answer text (verified live:
    // ~34 chars for "Hey! How can I help you out today?").
    const candidates = messageEl.querySelectorAll(
      "message-content, .markdown-main-panel, .markdown, .model-response-text");
    for (let i = candidates.length - 1; i >= 0; i--) {
      if (!isInsideThinking(candidates[i])) return candidates[i];
    }
    // Fallback: skip thinking content by walking children of the turn.
    return messageEl;
  }

  function readLastAssistantInnerText(container, isInsideThinking) {
    const last = lastMessageEl(container);
    if (!last) return "";
    const answer = findAnswerMarkdown(last, isInsideThinking);
    return answer ? (answer.innerText || "") : "";
  }

  function allSendButtonCandidates(composerEl) {
    const seen = new Set();
    if (composerEl && composerEl.parentElement) {
      let el = composerEl.parentElement;
      for (let i = 0; i < 15 && el; i++) {
        const found = el.querySelectorAll(SEND_BUTTON_SEL);
        if (found.length > 0) {
          for (const b of found) seen.add(b);
          break;
        }
        el = el.parentElement;
      }
    }
    if (seen.size === 0) {
      for (const b of document.querySelectorAll(SEND_BUTTON_SEL)) {
        seen.add(b);
      }
    }
    return [...seen].filter(_isVisible);
  }

  function isSendButtonEnabled(btn) {
    if (!btn) return false;
    if (btn.disabled) return false;
    if (btn.classList.contains("disabled")) return false;
    if (btn.getAttribute("aria-disabled") === "true") return false;
    if (btn.hasAttribute("disabled")) return false;
    return true;
  }

  function _getPreviewChipElements() {
    const previewNodes = [
      ...document.querySelectorAll(
        ".attachment-preview-wrapper uploader-file-preview.file-preview-chip, " +
        "uploader-file-preview.file-preview-chip"
      ),
    ].filter(
      (el) =>
        el.isConnected &&
        !el.parentElement?.closest("uploader-file-preview.file-preview-chip")
    );
    if (previewNodes.length > 0) return previewNodes;

    return [
      ...document.querySelectorAll(
        "gem-attachment, .attachment-chip, .file-preview-chip, [data-test-id*='attachment']"
      ),
    ].filter((el) => {
      if (!el.isConnected) return false;
      if (
        el.closest(
          ".hidden-uploader, .simplified-file-uploader, .upload-menu-item"
        )
      ) {
        return false;
      }
      return !el.parentElement?.closest(
        "uploader-file-preview, gem-attachment, .attachment-chip, .file-preview-chip"
      );
    });
  }

  function getChipCount() {
    try {
      return _getPreviewChipElements().length;
    } catch (_) {
      return 0;
    }
  }

  function countPreviews() {
    const chips = _getPreviewChipElements();
    if (chips.length > 0) return chips.length;
    return [...document.querySelectorAll('img[src^="blob:"]')].filter(_isVisible)
      .length;
  }

  function findComposer() {
    const active = document.activeElement;
    if (
      active &&
      active.matches &&
      active.matches(COMPOSER_STRATEGIES.join(", ")) &&
      _isVisible(active)
    ) {
      return active;
    }
    for (const sel of COMPOSER_STRATEGIES) {
      const found = [...document.querySelectorAll(sel)].find((el) => {
        if (!_isVisible(el)) return false;
        const r = el.getBoundingClientRect();
        return r.width > 50 && r.height > 10;
      });
      if (found) return found;
    }
    return null;
  }

  function findDropTarget(composerEl) {
    const host = document.querySelector(
      "input-area-v2, .input-area, fieldset.input-area-fieldset"
    );
    if (host) return host;
    const ed = composerEl || findComposer();
    if (!ed) return null;
    return (
      ed.closest("input-area-v2, .input-area, fieldset, .textarea-wrapper") ||
      ed.parentElement ||
      null
    );
  }

  function findFileInput(composerEl) {
    const scope = findDropTarget(composerEl) || document;
    return scope.querySelector('input[type="file"]') ||
      document.querySelector('input[type="file"]');
  }

  function setComposerValue(el, text) {
    if (!el) return false;
    if (el instanceof HTMLTextAreaElement || el instanceof HTMLInputElement) {
      el.focus();
      const proto = el instanceof HTMLTextAreaElement
        ? HTMLTextAreaElement.prototype
        : HTMLInputElement.prototype;
      const desc = Object.getOwnPropertyDescriptor(proto, "value");
      if (desc && desc.set) {
        desc.set.call(el, text);
      } else {
        el.value = text;
      }
      el.dispatchEvent(new InputEvent("input", {
        bubbles: true, cancelable: true,
        inputType: "insertText", data: text,
      }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
      return true;
    }

    if (el.isContentEditable) {
      el.focus();
      const sel = window.getSelection();
      if (sel) {
        const range = document.createRange();
        range.selectNodeContents(el);
        sel.removeAllRanges();
        sel.addRange(range);
      }
      try {
        if (document.execCommand("insertText", false, text)) {
          el.dispatchEvent(new InputEvent("input", {
            bubbles: true, cancelable: true,
            inputType: "insertText", data: text,
          }));
          return true;
        }
      } catch (_) { /* fall through */ }

      el.textContent = text;
      el.dispatchEvent(new InputEvent("input", {
        bubbles: true, cancelable: true,
        inputType: "insertText", data: text,
      }));
      return true;
    }
    return false;
  }

  function detectErrorBanner(root) {
    const target = root || findChatContainer() || document;
    const candidates = target.querySelectorAll(
      '[role="alert"], .error-message, .error-banner, mat-error');
    for (const el of candidates) {
      if (!_isVisible(el)) continue;
      if (el.closest("user-query, model-response")) continue;
      const text = (el.textContent || "").trim();
      if (!text) continue;
      for (const pattern of ERROR_PATTERNS) {
        let matched = false;
        try { matched = pattern.match(text); }
        catch (_) { matched = false; }
        if (matched) {
          return {
            pattern: pattern.name,
            category: pattern.category,
            retryable: !!pattern.retryable,
            hint: pattern.hint || "",
            text,
          };
        }
      }
    }
    return null;
  }

  function extractDomMessages(isInsideThinking) {
    const container = findChatContainer();
    if (!container) return [];
    const nodes = container.querySelectorAll("user-query, model-response");
    const out = [];
    for (const node of nodes) {
      if (!_isVisible(node)) continue;
      const tag = (node.tagName || "").toLowerCase();
      if (tag === "user-query") {
        // <user-query> may carry edit-button chrome; .query-text is
        // the bare prompt container (verified live).
        const qt = node.querySelector(".query-text");
        const txt = (qt ? qt.innerText : node.innerText || "").trim();
        if (txt) out.push({ role: "user", content: txt });
      } else if (tag === "model-response") {
        const md = findAnswerMarkdown(node, isInsideThinking);
        const txt = (md ? md.innerText : node.innerText || "").trim();
        if (txt) out.push({ role: "assistant", content: txt });
      }
    }
    return out;
  }

  window.__dsx__.sites.gemini = {
    id: "gemini",
    strictComposerSelectors: STRICT_COMPOSER_SELECTORS,
    composerStrategies: COMPOSER_STRATEGIES,
    sendButtonSelector: SEND_BUTTON_SEL,
    errorPatterns: ERROR_PATTERNS,
    getSessionIdFromURL,
    findChatContainer,
    countMessages,
    lastMessageEl,
    findAnswerMarkdown,
    readLastAssistantInnerText,
    allSendButtonCandidates,
    isSendButtonEnabled,
    isGenerating,
    getChipCount,
    findComposer,
    findDropTarget,
    findFileInput,
    countPreviews,
    setComposerValue,
    detectErrorBanner,
    extractDomMessages,
  };
})();