// =====================================================================
// injected-clear.js — composer clearing (STABILITY TIER 3, VOLATILE)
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

  function _getChipCount() {
    const adapter = _siteAdapter();
    if (adapter && typeof adapter.getChipCount === "function") {
      return adapter.getChipCount();
    }
    return document.querySelectorAll(".ds-animated-size-item").length;
  }

  function _readEditorValue(el) {
    if (!el) return "";
    if (typeof el.value === "string") return el.value;
    return el.textContent || "";
  }

  function _clearEditor(el) {
    if (!el) return false;
    const adapter = _siteAdapter();
    if (adapter && typeof adapter.setComposerValue === "function") {
      const ok = adapter.setComposerValue(el, "");
      if (ok && _readEditorValue(el).trim() === "") return true;
    }

    el.focus();
    if (el instanceof HTMLTextAreaElement || el instanceof HTMLInputElement) {
      try {
        const proto = el instanceof HTMLTextAreaElement
          ? HTMLTextAreaElement.prototype
          : HTMLInputElement.prototype;
        const desc = Object.getOwnPropertyDescriptor(proto, "value");
        if (desc && desc.set) {
          desc.set.call(el, "");
        } else {
          el.value = "";
        }
        el.dispatchEvent(new InputEvent("input", {
          bubbles: true, cancelable: true,
          inputType: "deleteContentBackward",
        }));
        el.dispatchEvent(new Event("change", { bubbles: true }));
        return el.value === "";
      } catch (e) {
        console.warn("[deeppeek:clear] textarea clear failed:", e);
        return false;
      }
    }

    if (el.isContentEditable) {
      try {
        const sel = window.getSelection();
        if (sel) {
          const range = document.createRange();
          range.selectNodeContents(el);
          sel.removeAllRanges();
          sel.addRange(range);
        }
        document.execCommand("delete", false, null);
        if ((el.textContent || "").trim() !== "") {
          el.textContent = "";
        }
        el.dispatchEvent(new InputEvent("input", {
          bubbles: true, cancelable: true,
          inputType: "deleteContentBackward",
        }));
        return (el.textContent || "").trim() === "";
      } catch (e) {
        console.warn("[deeppeek:clear] contenteditable clear failed:", e);
        return false;
      }
    }

    return false;
  }

  async function _clearGeminiChips(result) {
    const scope = document.querySelector(
      "input-area-v2, .input-area, fieldset.input-area-fieldset") || document;
    let guard = 0;
    while (guard++ < 50) {
      const countBefore = _getChipCount();
      if (countBefore === 0) break;

      const removeBtn = scope.querySelector(
        'button[aria-label*="remove" i], button[aria-label*="delete" i], ' +
        'button[aria-label*="close" i], [role="button"][aria-label*="remove" i], ' +
        '[role="button"][aria-label*="delete" i]');
      if (!removeBtn) break;

      try {
        removeBtn.click();
        result.files_removed++;
      } catch (e) {
        console.warn("[deeppeek:clear] Gemini chip remove click failed:", e);
        break;
      }
      await new Promise(r => setTimeout(r, 50));
      if (_getChipCount() >= countBefore) break;
    }
  }

  async function _clearDeepSeekChips(result) {
    let guard = 0;
    while (guard++ < 50) {
      const chip = document.querySelector(".ds-animated-size-item");
      if (!chip) break;

      const tabbables = chip.querySelectorAll('div[tabindex="0"]');
      if (tabbables.length === 0) break;

      const removeBtn = tabbables[tabbables.length - 1];
      const propsKey = Object.keys(removeBtn)
        .find(k => k.startsWith("__reactProps$"));

      if (propsKey && removeBtn[propsKey]
          && typeof removeBtn[propsKey].onClick === "function") {
        try {
          removeBtn[propsKey].onClick({
            preventDefault: () => {},
            stopPropagation: () => {},
            target: removeBtn,
            currentTarget: removeBtn,
            nativeEvent: new MouseEvent("click"),
          });
          result.files_removed++;
        } catch (e) {
          console.warn("[deeppeek:clear] onClick failed:", e);
          break;
        }
      } else {
        try {
          removeBtn.click();
          result.files_removed++;
        } catch (_) {
          break;
        }
      }

      // Yield one event-loop tick so React can flush the removal.
      await new Promise(r => setTimeout(r, 0));
    }
  }

  async function doClear(opts) {
    const strict = !!(opts && opts.strict_composer);
    const adapter = _siteAdapter();
    const isGemini = adapter ? adapter.id === "gemini"
      : (typeof location !== "undefined" && location.hostname.includes("gemini.google.com"));

    const result = {
      success: false,
      files_removed: 0,
      files_remaining: 0,
      textarea_cleared: false,
      textarea_found: false,
      composer_source: strict ? "strict" : "default",
    };

    // ---- 1. Clear the composer / textarea ----
    let ta = null;
    if (typeof window.__dsx__.resolveTargetComposer === "function") {
      const resolved = window.__dsx__.resolveTargetComposer({
        strict_composer: strict,
      });
      ta = resolved.el || null;
      result.composer_source = resolved.source || (strict ? "strict-no-match" : "default");
    } else {
      ta = document.querySelector("textarea, [contenteditable='true'][role='textbox']");
    }

    if (ta) {
      result.textarea_found = true;
      result.textarea_cleared = _clearEditor(ta);
    }

    // ---- 2. Remove file chips ----
    if (isGemini) {
      await _clearGeminiChips(result);
    } else {
      await _clearDeepSeekChips(result);
    }

    result.files_remaining = _getChipCount();
    result.success = result.files_remaining === 0
      && (result.textarea_cleared || !result.textarea_found);
    return result;
  }

  window.__dsx__.doClear = doClear;

  window.__dsx_clear_json = async function (argsJson) {
    let args = {};
    try { args = JSON.parse(argsJson || "{}"); } catch (_) {}
    const opts = (args.opts && typeof args.opts === "object")
      ? args.opts : {};
    let result;
    try {
      result = await doClear(opts);
    } catch (e) {
      result = { success: false, reason: `doClear threw: ${e.message}` };
    }
    console.log("[deeppeek:clear] result:", result);
    return JSON.stringify(result);
  };
})();
