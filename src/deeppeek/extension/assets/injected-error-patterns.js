// =====================================================================
// injected-error-patterns.js — site-aware registry + detector for
// error banners (STABILITY TIER 2)
// =====================================================================
(function () {
  "use strict";
  if (!window.__dsx__) window.__dsx__ = {};

  function _siteAdapter() {
    if (typeof window.__dsx__.getSiteAdapter === "function") {
      return window.__dsx__.getSiteAdapter();
    }
    return null;
  }

  function _patterns() {
    const adapter = _siteAdapter();
    if (adapter && Array.isArray(adapter.errorPatterns)) {
      return adapter.errorPatterns;
    }
    return (window.__dsx__.sites && window.__dsx__.sites.deepseek
      && window.__dsx__.sites.deepseek.errorPatterns) || [];
  }

  function detectErrorBanner(root) {
    const adapter = _siteAdapter();
    if (adapter && typeof adapter.detectErrorBanner === "function") {
      return adapter.detectErrorBanner(root);
    }

    let target = root || document;
    if (target === document) {
      const cc = document.querySelector(
        ".ds-virtual-list-visible-items, " +
        ".chat-messages-container, .chat-messages");
      if (cc) target = cc;
    }

    const patterns = _patterns();
    const spans = target.querySelectorAll("span");
    for (const span of spans) {
      const text = (span.textContent || "").trim();
      if (!text) continue;

      for (const pattern of patterns) {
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

  window.__dsx__.errorPatterns = _patterns();
  window.__dsx__.detectErrorBanner = detectErrorBanner;

  window.__dsx_detect_error_json = function (argsJson) {
    try {
      const err = detectErrorBanner(document);
      return JSON.stringify({ success: true, error: err });
    } catch (e) {
      return JSON.stringify({
        success: false,
        reason: `detect-error threw: ${e.message}`,
      });
    }
  };
})();
