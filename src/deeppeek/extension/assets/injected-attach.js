// =====================================================================
// injected-attach.js — DOM-based file attachment (STABILITY TIER 2)
// =====================================================================
(function () {
  "use strict";
  if (!window.__dsx__) window.__dsx__ = {};

  function base64ToFile(b64, name, mime) {
    const bin = atob(b64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    return new File([bytes], name,
                    { type: mime || "application/octet-stream" });
  }

  function resolveSiteName(targetOpt) {
    if (targetOpt === "gemini" || targetOpt === "deepseek") return targetOpt;
    if (typeof window.__dsx__.getSiteName === "function") {
      const s = window.__dsx__.getSiteName();
      if (s === "gemini" || s === "deepseek") return s;
    }
    if (typeof location !== "undefined" &&
        location.hostname.includes("gemini.google.com")) {
      return "gemini";
    }
    return "deepseek";
  }

  function isGeminiSite(targetOpt) {
    return resolveSiteName(targetOpt) === "gemini";
  }

  function getSiteAdapter(targetOpt) {
    const site = resolveSiteName(targetOpt);
    const adapters = window.__dsx__.siteAdapters || window.__dsx__.sites;
    if (adapters && typeof adapters === "object" && adapters[site]) {
      return adapters[site];
    }
    if (window.__dsx__.site && window.__dsx__.site.name === site) {
      return window.__dsx__.site;
    }
    return null;
  }

  // ---- DeepSeek DOM helpers ----

  function findDeepSeekTextarea() {
    const active = document.activeElement;
    if (active && active.tagName === "TEXTAREA") {
      const r = active.getBoundingClientRect();
      if (r.width > 100 && r.height > 20) return active;
    }
    return [...document.querySelectorAll("textarea")].find((el) => {
      const r = el.getBoundingClientRect();
      return r.width > 100 && r.height > 20;
    }) || null;
  }

  function findDeepSeekFileInput() {
    return document.querySelector('input[type="file"]');
  }

  // ---- Gemini DOM fallback helpers ----

  function findGeminiEditor() {
    const active = document.activeElement;
    if (
      active &&
      active.matches &&
      active.matches(
        'rich-textarea div.ql-editor[contenteditable="true"], ' +
        'rich-textarea [contenteditable="true"][role="textbox"], ' +
        '.ql-editor[role="textbox"][contenteditable="true"], ' +
        '[contenteditable="true"][role="textbox"]'
      )
    ) {
      const r = active.getBoundingClientRect();
      if (r.width > 50 && r.height > 10) return active;
    }
    return [...document.querySelectorAll(
      'rich-textarea div.ql-editor[contenteditable="true"], ' +
      'rich-textarea [contenteditable="true"][role="textbox"], ' +
      '.ql-editor[role="textbox"][contenteditable="true"], ' +
      '[contenteditable="true"][role="textbox"]'
    )].find((el) => {
      const r = el.getBoundingClientRect();
      return r.width > 50 && r.height > 10 && el.offsetParent !== null;
    }) || null;
  }

  function findGeminiDropContainer(editorEl) {
    const host = document.querySelector(
      "input-area-v2, .input-area, fieldset.input-area-fieldset"
    );
    if (host) return host;
    const ed = editorEl || findGeminiEditor();
    if (!ed) return null;
    return (
      ed.closest("input-area-v2, .input-area, fieldset, .textarea-wrapper") ||
      ed.parentElement ||
      null
    );
  }

  function findGeminiFileInput(dropTarget) {
    const scope = dropTarget || findGeminiDropContainer() || document;
    return scope.querySelector('input[type="file"]') ||
      document.querySelector('input[type="file"]');
  }

  // ---- Shared composer & preview resolution ----

  function findTextarea(targetOpt) {
    const adapter = getSiteAdapter(targetOpt);
    if (adapter && typeof adapter.findComposer === "function") {
      const found = adapter.findComposer();
      if (found) return found;
    }
    if (isGeminiSite(targetOpt)) return findGeminiEditor();
    return findDeepSeekTextarea();
  }

  function _resolveTextarea(strict, targetOpt) {
    if (strict && typeof window.__dsx__.resolveTargetComposer === "function") {
      const r = window.__dsx__.resolveTargetComposer({
        strict_composer: true,
      });
      if (r && r.el) return r.el;
    }
    return findTextarea(targetOpt);
  }

  function _resolveDropTarget(strict, targetOpt) {
    const composerEl = _resolveTextarea(strict, targetOpt);
    const adapter = getSiteAdapter(targetOpt);
    if (adapter && typeof adapter.findDropTarget === "function") {
      const target = adapter.findDropTarget(composerEl);
      if (target) return { composerEl, target };
    }

    if (isGeminiSite(targetOpt)) {
      const target = findGeminiDropContainer(composerEl);
      if (target) return { composerEl, target };
      return {
        composerEl,
        target: null,
        reason: strict
          ? "strict composer not found (no Gemini drop target)"
          : "no Gemini drop target",
      };
    }

    if (!composerEl || !composerEl.parentElement) {
      return {
        composerEl,
        target: null,
        reason: strict
          ? "strict composer not found (no drop target)"
          : "no textarea parent",
      };
    }
    return { composerEl, target: composerEl.parentElement };
  }

  function findFileInput(targetOpt) {
    const adapter = getSiteAdapter(targetOpt);
    if (adapter && typeof adapter.findFileInput === "function") {
      const found = adapter.findFileInput();
      if (found) return found;
    }
    if (isGeminiSite(targetOpt)) return findGeminiFileInput();
    return findDeepSeekFileInput();
  }

  function blobCount(targetOpt) {
    const adapter = getSiteAdapter(targetOpt);
    if (adapter && typeof adapter.countPreviews === "function") {
      return adapter.countPreviews();
    }
    return document.querySelectorAll('img[src^="blob:"]').length;
  }

  async function attachViaDrop(files, strict, targetOpt) {
    const resolved = _resolveDropTarget(strict, targetOpt);
    if (!resolved.target) {
      return {
        success: false,
        reason: resolved.reason || "no drop target",
      };
    }
    const target = resolved.target;
    const gemini = isGeminiSite(targetOpt);

    const dt = new DataTransfer();
    for (const f of files) dt.items.add(f);
    if (dt.files.length !== files.length) {
      return {
        success: false,
        reason: `DataTransfer only holds ` +
                `${dt.files.length}/${files.length}`,
      };
    }

    let overPrevented = false;
    try {
      const over = new DragEvent("dragover", {
        dataTransfer: dt, bubbles: true, cancelable: true,
      });
      target.dispatchEvent(over);
      overPrevented = !!over.defaultPrevented;
      if (!overPrevented && !gemini) {
        return { success: false, reason: "dragover not accepted by target" };
      }
    } catch (e) {
      return { success: false, reason: `dragover threw: ${e.message}` };
    }

    try {
      const drop = new DragEvent("drop", {
        dataTransfer: dt, bubbles: true, cancelable: true,
      });
      target.dispatchEvent(drop);
      if (!drop.defaultPrevented && !overPrevented && !gemini) {
        return { success: false, reason: "drop not accepted by target" };
      }
      return {
        success: true, method: "drop", dispatched: files.length,
      };
    } catch (e) {
      return { success: false, reason: `drop threw: ${e.message}` };
    }
  }

  async function attachViaFileInput(files, targetOpt) {
    const input = findFileInput(targetOpt);
    if (!input) return { success: false, reason: "no file input on page" };

    const dt = new DataTransfer();
    for (const f of files) dt.items.add(f);

    try {
      input.value = "";
      input.files = dt.files;
    } catch (e) {
      return {
        success: false,
        reason: `input.files assignment threw: ${e.message}`,
      };
    }
    if (input.files.length !== files.length) {
      return {
        success: false,
        reason: `input.files=${input.files.length} but files=${files.length}`,
      };
    }

    try {
      input.dispatchEvent(new Event("change", { bubbles: true }));
      input.dispatchEvent(new Event("input", { bubbles: true }));
    } catch (e) {
      return { success: false, reason: `dispatch threw: ${e.message}` };
    }

    return {
      success: true, method: "file-input", dispatched: files.length,
    };
  }

  async function attachOnce(files, skipPreviewWait, strict, targetOpt) {
    const gemini = isGeminiSite(targetOpt);
    const previewsBefore = blobCount(targetOpt);

    let result;
    if (gemini) {
      result = await attachViaFileInput(files, targetOpt);
      if (!result.success) {
        result = await attachViaDrop(files, strict, targetOpt);
      }
    } else {
      result = await attachViaDrop(files, strict, targetOpt);
      if (!result.success) {
        result = await attachViaFileInput(files, targetOpt);
      }
    }

    if (result.success && !skipPreviewWait) {
      await new Promise((r) => setTimeout(r, 400));
      const previewsAfter = blobCount(targetOpt);
      result.previews_before = previewsBefore;
      result.previews_after = previewsAfter;
      result.previews_added = previewsAfter - previewsBefore;
    } else if (result.success) {
      result.previews_before = previewsBefore;
      result.previews_after = previewsBefore;
      result.previews_added = 0;
      result.skipped_preview_wait = true;
    }

    return result;
  }

  async function doAttach(filesPayload, opts) {
    const delayMs = Math.max(0, Number(opts && opts.delay_ms) || 0);
    const skipPreviewWait = !!(opts && opts.skip_preview_wait);
    const strict = !!(opts && opts.strict_composer);
    const waitReady = !!(opts && opts.wait_upload);
    const targetOpt = (opts && opts.target) || "auto";

    let files;
    try {
      files = filesPayload.map((f) =>
        base64ToFile(f.base64, f.name, f.mime)
      );
    } catch (e) {
      return {
        success: false,
        reason: `base64 decode failed: ${e.message}`,
      };
    }

    let result;
    if (delayMs === 0) {
      result = await attachOnce(files, skipPreviewWait, strict, targetOpt);
      result.mode = "batch";
      result.total = files.length;
    } else {
      let successCount = 0;
      let lastMethod = null;
      let lastReason = null;
      const previewsBefore = blobCount(targetOpt);
      for (let i = 0; i < files.length; i++) {
        if (i > 0) await new Promise((r) => setTimeout(r, delayMs));
        const one = await attachOnce([files[i]], false, strict, targetOpt);
        if (one.success) {
          successCount++;
          lastMethod = one.method;
        } else {
          lastReason = `${files[i].name}: ${one.reason}`;
        }
      }
      await new Promise((r) => setTimeout(r, 400));
      const previewsAfter = blobCount(targetOpt);
      result = {
        success: successCount === files.length,
        mode: "serial", method: lastMethod, total: files.length,
        dispatched: successCount,
        previews_before: previewsBefore,
        previews_after: previewsAfter,
        previews_added: previewsAfter - previewsBefore,
        reason: successCount < files.length ? lastReason : undefined,
      };
    }

    if (result.success && waitReady) {
      const timeoutMs = Number(opts.wait_upload_timeout_ms) || 30000;
      const floorMs = Number(opts.wait_upload_min_ms) || 500;
      const composerEl = _resolveTextarea(strict, targetOpt);

      let wait;
      if (typeof window.__dsx__.waitComposerReady === "function") {
        wait = await window.__dsx__.waitComposerReady({
          timeout_ms: timeoutMs,
          floor_ms: floorMs,
          extended_grace_ms: 3000,
          poll_ms: 100,
          composer_el: composerEl,
          require_chip: !isGeminiSite(targetOpt),
        });
      } else {
        wait = await window.__dsx__.waitUploadComplete({
          timeout_ms: timeoutMs,
          min_wait_ms: Math.max(floorMs, 1000),
          poll_ms: 200,
        });
        wait.method = "chip";
      }

      result.upload_wait = wait;
      if (!wait.success) {
        result.success = false;
        result.reason = wait.reason || "composer not ready";
      }
    }

    return result;
  }

  window.__dsx__.doAttach = doAttach;
  window.__dsx__.attachOnce = attachOnce;
  window.__dsx__.attachViaDrop = attachViaDrop;
  window.__dsx__.attachViaFileInput = attachViaFileInput;
  window.__dsx__.findTextarea = findTextarea;
  window.__dsx__.findFileInput = findFileInput;
  window.__dsx__.blobCount = blobCount;

  window.__dsx_attach = async function (filesPayload, opts) {
    const result = await doAttach(filesPayload, opts || {});
    console.log("[deeppeek:attach] result:", result);
    return JSON.stringify(result);
  };

  window.__dsx_attach_json = async function (argsJson) {
    let args;
    try {
      args = JSON.parse(argsJson);
    } catch (e) {
      return JSON.stringify({
        success: false,
        reason: `arg parse failed: ${e.message}`,
      });
    }
    const files = Array.isArray(args.files) ? args.files : [];
    const opts = (args.opts && typeof args.opts === "object")
      ? args.opts : {};
    const result = await doAttach(files, opts);
    console.log("[deeppeek:attach] result:", result);
    return JSON.stringify(result);
  };
})();
