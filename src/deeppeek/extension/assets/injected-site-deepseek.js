// =====================================================================
// injected-site-deepseek.js — DeepSeek site adapter
// =====================================================================
(function () {
  "use strict";
  if (!window.__dsx__) window.__dsx__ = {};
  if (!window.__dsx__.sites) window.__dsx__.sites = {};

  const SEND_BUTTON_SEL =
    'div[role="button"].ds-button--primary.ds-button--circle' +
    '.ds-button--icon-relative-m';

  const STRICT_COMPOSER_SELECTORS = [
    'textarea[placeholder*="Message DeepSeek"]',
    'textarea[data-testid="chat-input"]',
    '#chat-input',
  ];

  const COMPOSER_STRATEGIES = [
    'textarea[placeholder*="Message DeepSeek"]',
    'textarea[data-testid="chat-input"]',
    '#chat-input',
    'textarea.message-input-textarea',
    'textarea[placeholder="Ask Qwen"]',
    'textarea',
    'div[contenteditable][role="textbox"]',
  ];

  const ERROR_PATTERNS = [
    {
      name: "rate-limit",
      category: "rate_limit",
      retryable: true,
      hint: "DeepSeek is rate-limiting this account; wait a moment " +
            "before retrying.",
      match: (t) => t === "Messages too frequent. Try again later.",
    },
    {
      name: "usage-limit",
      category: "quota_exhausted",
      retryable: false,
      hint: "DeepSeek quota is exhausted for this account; wait for " +
            "the quota to reset.",
      match: (t) => t.startsWith("Usage limit reached"),
    },
    {
      name: "length-limit",
      category: "length_limit",
      retryable: false,
      hint: "Conversation length limit reached; start a new chat.",
      match: (t) => t.startsWith("Length limit reached"),
    },
    {
      name: "model-unavailable",
      category: "model_unavailable",
      retryable: true,
      hint: "DeepSeek reports the model is unavailable; retry shortly.",
      match: (t) => /\bmodel\b.*\bunavailable\b/i.test(t),
    },
  ];

  function _isEditable(el) {
    if (typeof window.__dsx__._isEditable === "function") {
      return window.__dsx__._isEditable(el);
    }
    return !!(el && (el.isContentEditable || (el.tagName || "").toLowerCase() === "textarea"));
  }

  function _isVisible(el) {
    if (typeof window.__dsx__._isVisible === "function") {
      return window.__dsx__._isVisible(el);
    }
    if (!el || !el.isConnected) return false;
    const r = el.getBoundingClientRect();
    return r.width >= 5 && r.height >= 5;
  }

  function getSessionIdFromURL() {
    const m = window.location.href.match(/\/s\/([0-9a-f-]{20,})/i);
    return m ? m[1] : null;
  }

  function findChatContainer() {
    return document.querySelector(
      window.__dsx__.config?.chatContainerSelector
        || ".ds-virtual-list-visible-items, .chat-messages-container, .chat-messages");
  }

  function countMessages(container) {
    const root = container || findChatContainer() || document;
    return root.querySelectorAll(".ds-message").length;
  }

  function lastMessageEl(container) {
    const root = container || findChatContainer();
    if (!root) return null;
    const msgs = root.querySelectorAll(".ds-message");
    if (msgs.length) return msgs[msgs.length - 1];
    const a = root.querySelectorAll('[data-role="assistant"]');
    if (a.length) return a[a.length - 1];
    return null;
  }

  function findAnswerMarkdown(messageEl, isInsideThinking) {
    if (!messageEl) return null;
    const candidates = messageEl.querySelectorAll(
      ".ds-markdown, .markdown-body, .prose");
    for (let i = candidates.length - 1; i >= 0; i--) {
      if (!isInsideThinking(candidates[i])) return candidates[i];
    }
    return null;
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
    if (btn.classList.contains("ds-button--disabled")) return false;
    if (btn.getAttribute("aria-disabled") === "true") return false;
    if (btn.hasAttribute("disabled")) return false;
    if (typeof btn.disabled === "boolean" && btn.disabled) return false;
    return true;
  }

  function getChipCount() {
    try {
      return document.querySelectorAll(".ds-animated-size-item").length;
    } catch (_) {
      return 0;
    }
  }

  function setComposerValue(el, text) {
    if (el instanceof HTMLTextAreaElement
        || el instanceof HTMLInputElement) {
      el.focus();
      if (typeof el.select === "function") el.select();
      try {
        if (document.execCommand("insertText", false, text)) return true;
      } catch (_) { /* fall through */ }
      const proto = el instanceof HTMLTextAreaElement
        ? HTMLTextAreaElement.prototype
        : HTMLInputElement.prototype;
      const desc = Object.getOwnPropertyDescriptor(proto, "value");
      if (!desc || !desc.set) return false;
      desc.set.call(el, text);
      el.dispatchEvent(new InputEvent("input", {
        bubbles: true, cancelable: true,
        inputType: "insertText", data: text,
      }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
      return true;
    }
    if (el.isContentEditable) {
      el.focus();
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
    let target = root || document;
    if (target === document) {
      const cc = findChatContainer();
      if (cc) target = cc;
    }

    const spans = target.querySelectorAll("span");
    for (const span of spans) {
      const text = (span.textContent || "").trim();
      if (!text) continue;

      for (const pattern of ERROR_PATTERNS) {
        let matched = false;
        try { matched = pattern.match(text); }
        catch (_) { matched = false; }
        if (!matched) continue;

        const parent = span.parentElement;
        if (!parent) continue;
        if (!parent.querySelector(".ds-button--capsule")) continue;
        if (span.closest(".ds-message")) continue;

        return {
          pattern: pattern.name,
          category: pattern.category,
          retryable: !!pattern.retryable,
          hint: pattern.hint || "",
          text,
        };
      }
    }
    return null;
  }

  window.__dsx__.sites.deepseek = {
    id: "deepseek",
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
    getChipCount,
    setComposerValue,
    detectErrorBanner,
    extractDomMessages: null,
  };
})();
