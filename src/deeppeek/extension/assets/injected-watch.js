// Streaming watcher (v22: live delta/rewrite streaming + settle-tick
// completion + content-script /export POST bridge).
(function () {
  "use strict";
  if (!window.__dsx__) window.__dsx__ = {};

  const watchers = new Map();
  const _SUBMIT_TIMEOUT_MS = 20000;
  const _API_EXTRACT_TIMEOUT_MS = 15000;

  const _THINK_CLASS_HINTS = ["think", "reason", "thought"];

  const _UI_CHROME_LABELS = new Set([
    "开头", "结尾",
    "开始", "结束",
    "复制", "下载",
    "Copy", "Download",
    "Start", "End",
  ]);

  function _matchesStopLabel(label) {
    if (!label) return false;
    const s = String(label).trim().toLowerCase();
    if (/^(stop|detener|cancel(ar)?|abbrechen|arr[eê]ter|ferma|parar)\b/i
        .test(s)) {
      return true;
    }
    if (/^停止/.test(s)) return true;
    return false;
  }

  function _postToDaemon(url, payload) {
    window.postMessage({ dsx_export_post: { url, payload } }, "*");
  }

  function _siteAdapter() {
    if (typeof window.__dsx__.getSiteAdapter === "function") {
      return window.__dsx__.getSiteAdapter();
    }
    return null;
  }

  function findChatContainer() {
    const adapter = _siteAdapter();
    if (adapter && typeof adapter.findChatContainer === "function") {
      return adapter.findChatContainer();
    }
    return document.querySelector(
      window.__dsx__.config?.chatContainerSelector
        || ".ds-virtual-list-visible-items");
  }

  function isGenerating() {
    const adapter = _siteAdapter();
    if (adapter && typeof adapter.isGenerating === "function") {
      try { return !!adapter.isGenerating(); }
      catch (_) { /* fall through */ }
    }
    if (typeof window.__dsx__.isGenerating === "function") {
      try { return !!window.__dsx__.isGenerating(); }
      catch (_) { /* fall through */ }
    }
    for (const btn of document.querySelectorAll('button, [role="button"]')) {
      const r = btn.getBoundingClientRect();
      if (r.width === 0 || r.height === 0) continue;
      const label = (btn.getAttribute("aria-label") || "").toLowerCase().trim();
      const text = (btn.textContent || "").toLowerCase().trim();
      const testid = (btn.getAttribute("data-testid") || "").toLowerCase().trim();
      if (_matchesStopLabel(label) || _matchesStopLabel(text)
          || testid === "stop" || testid === "stop-button"
          || testid === "stop-generating") return true;
    }
    return false;
  }

  function detectError(el) {
    const fn = window.__dsx__ && window.__dsx__.detectErrorBanner;
    if (typeof fn !== "function") return null;
    try { return fn(el || document); }
    catch (e) {
      console.warn(`[DSX-WATCH] detectErrorBanner threw: ${e.message}`);
      return null;
    }
  }

  function _isInsideThinking(el) {
    let node = el;
    for (let i = 0; i < 6 && node; i++) {
      const cls = (node.className && typeof node.className === "string")
        ? node.className.toLowerCase() : "";
      for (const hint of _THINK_CLASS_HINTS) {
        if (cls.includes(hint)) return true;
      }
      node = node.parentElement;
    }
    return false;
  }

  function _findAnswerMarkdown(last) {
    if (!last) return null;
    const adapter = _siteAdapter();
    if (adapter && typeof adapter.findAnswerMarkdown === "function") {
      return adapter.findAnswerMarkdown(last, _isInsideThinking);
    }
    const candidates = last.querySelectorAll(
      ".ds-markdown, .markdown-body, .prose");
    for (let i = candidates.length - 1; i >= 0; i--) {
      if (!_isInsideThinking(candidates[i])) return candidates[i];
    }
    return null;
  }

  function _countMessages(container) {
    if (!container) return 0;
    const adapter = _siteAdapter();
    if (adapter && typeof adapter.countMessages === "function") {
      return adapter.countMessages(container);
    }
    return container.querySelectorAll(".ds-message").length;
  }

  function _lastMessageEl(container) {
    if (!container) return null;
    const adapter = _siteAdapter();
    if (adapter && typeof adapter.lastMessageEl === "function") {
      return adapter.lastMessageEl(container);
    }
    const msgs = container.querySelectorAll(".ds-message");
    if (msgs.length) return msgs[msgs.length - 1];
    const a = container.querySelectorAll('[data-role="assistant"]');
    if (a.length) return a[a.length - 1];
    return null;
  }

  function readLastAssistantInnerText(container) {
    const adapter = _siteAdapter();
    if (adapter && typeof adapter.readLastAssistantInnerText === "function") {
      return adapter.readLastAssistantInnerText(container, _isInsideThinking);
    }
    const last = _lastMessageEl(container);
    if (!last) return "";
    const answer = _findAnswerMarkdown(last);
    return answer ? (answer.innerText || "") : "";
  }

  function filterChrome(content) {
    if (!content) return "";
    const lines = content.split("\n");
    const kept = [];
    for (const line of lines) {
      const t = line.trim();
      if (t && _UI_CHROME_LABELS.has(t)) continue;
      kept.push(line);
    }
    while (kept.length && !kept[0].trim()) kept.shift();
    while (kept.length && !kept[kept.length - 1].trim()) kept.pop();
    return kept.join("\n");
  }

  // =====================================================================
  // wait-for-reply — fast "content appeared" detector
  // =====================================================================

  async function _waitForReplyImpl(opts) {
    const minChars = Math.max(1, Number(opts.min_reply_chars) || 1);
    const maxDurationMs = Number(opts.max_duration_ms) || 60000;
    const pollMs = Math.max(100, Number(opts.poll_interval_ms) || 200);
    const baselineReported = Number(opts.baseline_msg_count) || 0;

    const startedAt = Date.now();
    let baselineLastEl = undefined;
    let baselineLastText = "";
    let lastLogAt = 0;
    let sawContainer = false;

    while (Date.now() - startedAt < maxDurationMs) {
      const container = findChatContainer();
      if (!container) {
        await new Promise(r => setTimeout(r, pollMs));
        continue;
      }
      if (!sawContainer) {
        sawContainer = true;
        console.log(
          "[deeppeek:wait-reply] container found, polling for reply");
      }

      if (baselineLastEl === undefined) {
        const el = _lastMessageEl(container);
        if (el === null) {
          await new Promise(r => setTimeout(r, pollMs));
          continue;
        }
        baselineLastEl = el;
        baselineLastText = el.innerText || "";
        const count = _countMessages(container);
        console.log(
          `[deeppeek:wait-reply] baseline captured: ` +
          `${count} visible message(s), ` +
          `reported_baseline=${baselineReported}, ` +
          `baseline_last=${JSON.stringify(baselineLastText.trim().slice(0, 80))}`);
        await new Promise(r => setTimeout(r, pollMs));
        continue;
      }

      const currentLastEl = _lastMessageEl(container);
      const isNewNode = currentLastEl !== baselineLastEl;
      const currentLastText = currentLastEl ? (currentLastEl.innerText || "") : "";
      const isContentGrown = currentLastText !== baselineLastText;

      if (!isNewNode && !isContentGrown) {
        const now = Date.now();
        if (now - lastLogAt >= 5000) {
          const count = _countMessages(container);
          console.log(
            `[deeppeek:wait-reply] no change in last message ` +
            `(elapsed=${now - startedAt}ms, ` +
            `visible=${count}, ` +
            `reported_baseline=${baselineReported})`);
          lastLogAt = now;
        }
        await new Promise(r => setTimeout(r, pollMs));
        continue;
      }

      const answer = currentLastEl
        ? _findAnswerMarkdown(currentLastEl) : null;
      const text = answer ? (answer.innerText || "").trim() : "";

      if (text.length >= minChars) {
        console.log(
          `[deeppeek:wait-reply] reply detected after ` +
          `${Date.now() - startedAt}ms (${text.length} chars, ` +
          `new_node=${isNewNode}, grown=${isContentGrown}): ` +
          JSON.stringify(text.slice(0, 80)));
        return {
          success: true,
          found: true,
          reply_text: text,
          reply_length: text.length,
          waited_ms: Date.now() - startedAt,
          baseline: baselineReported,
          msg_count: _countMessages(container),
          is_generating: isGenerating(),
          detection: "new-or-grown-last-message",
        };
      }

      const now = Date.now();
      if (now - lastLogAt >= 5000) {
        console.log(
          `[deeppeek:wait-reply] last message changed, ` +
          `waiting for answer content ` +
          `(elapsed=${now - startedAt}ms, ` +
          `current_last_len=${text.length})`);
        lastLogAt = now;
      }
      await new Promise(r => setTimeout(r, pollMs));
    }

    const container = findChatContainer();
    const finalCount = _countMessages(container);
    return {
      success: false,
      found: false,
      reason: `no assistant reply with content appeared within ` +
              `${maxDurationMs}ms ` +
              `(new-or-grown-last-message detection; ` +
              `baseline=${baselineReported}, ` +
              `final_visible=${finalCount})`,
      waited_ms: Date.now() - startedAt,
      baseline: baselineReported,
      msg_count: finalCount,
      is_generating: isGenerating(),
      detection: "new-or-grown-last-message",
    };
  }

  window.__dsx__.waitForReply = _waitForReplyImpl;

  window.__dsx_wait_for_reply_json = async function (argsJson) {
    let args = {};
    try {
      args = JSON.parse(argsJson || "{}");
    } catch (e) {
      return JSON.stringify({
        success: false,
        reason: `arg parse failed: ${e.message}`,
      });
    }
    try {
      const result = await _waitForReplyImpl(args);
      console.log("[deeppeek:wait-reply] result:", result);
      return JSON.stringify(result);
    } catch (e) {
      return JSON.stringify({
        success: false,
        reason: `wait-for-reply threw: ${e.message}`,
      });
    }
  };

  // =====================================================================
  // watch — live streaming + settle-tick completion
  // =====================================================================

  async function fetchFinalFromApi(batchId) {
    if (typeof window.__dsx_extract !== "function") {
      return null;
    }
    const timeoutPromise = new Promise((_, reject) => {
      setTimeout(
        () => reject(new Error("extract timeout")),
        _API_EXTRACT_TIMEOUT_MS);
    });
    try {
      const respJson = await Promise.race([
        window.__dsx_extract(JSON.stringify({ include_forked: false })),
        timeoutPromise,
      ]);
      const data = JSON.parse(respJson);
      const msgs = data.messages || [];
      for (let i = msgs.length - 1; i >= 0; i--) {
        if (msgs[i].role === "assistant" && msgs[i].content) {
          return msgs[i].content;
        }
      }
      return null;
    } catch (_) {
      return null;
    }
  }

  function createWatcher(batchId, opts, onDelta, onRewrite, onDone) {
    const pollIntervalMs = Math.max(100, Number(opts.poll_interval_ms) || 300);
    const settleTicks = Math.max(1, Number(opts.settle_ticks) || 5);
    const maxDurationMs = Math.max(5000, Number(opts.max_duration_ms) || 180000);
    const submitTimeoutMs = Math.max(
      5000, Number(opts.submit_timeout_ms) || _SUBMIT_TIMEOUT_MS);
    const firstContentTimeoutMs = Math.max(
      5000, Number(opts.first_content_timeout_ms) || 600000);

    const startedAt = Date.now();
    let stopped = false;
    let msgObserver = null;
    let container = null;
    let containerPollTimer = null;
    let pollTimer = null;
    let rafScheduled = false;
    let settling = false;

    let submitted = false;
    let submitConfirmedAt = 0;
    let sawGenerating = false;
    let hasNewAssistantContent = false;
    let emittedText = "";
    let stableTicks = 0;
    let emitted = false;

    let initialMsgCount = 0;
    let initialLastMsgLen = 0;
    let baselineAssistantContent = "";

    function stop(reason, error) {
      if (stopped) return;
      stopped = true;
      console.log(`[DSX-WATCH ${batchId}] STOP reason=${reason} ` +
        `emitted=${emitted} chars=${emittedText.length}` +
        (error ? ` error=${error.pattern}/${error.category}` : ""));
      if (msgObserver) msgObserver.disconnect();
      if (containerPollTimer) clearInterval(containerPollTimer);
      if (pollTimer) clearInterval(pollTimer);
      watchers.delete(batchId);
      onDone(reason, error);
    }

    function emitCurrentText(nextText) {
      if (!nextText || nextText === emittedText) {
        return false;
      }
      if (!emittedText || nextText.startsWith(emittedText)) {
        const delta = nextText.slice(emittedText.length);
        emittedText = nextText;
        emitted = true;
        if (delta) onDelta(delta);
      } else {
        emittedText = nextText;
        emitted = true;
        onRewrite(nextText);
      }
      return true;
    }

    async function finalizeAndStop() {
      if (settling || stopped) return;
      settling = true;
      try {
        const lateErr = detectError(container);
        if (lateErr) {
          stop("error_banner", lateErr);
          return;
        }

        const apiContent = await fetchFinalFromApi(batchId);
        if (stopped) return;

        const domContent = filterChrome(readLastAssistantInnerText(container));
        const finalContent = apiContent || domContent;

        if (finalContent && finalContent.trim() !== baselineAssistantContent) {
          emitCurrentText(finalContent);
        }

        stop("settled");
      } finally {
        settling = false;
      }
    }

    function tick() {
      if (stopped || settling) return;

      const err = detectError(container);
      if (err) {
        console.warn(
          `[DSX-WATCH ${batchId}] ERROR_BANNER detected: ` +
          `pattern=${err.pattern} category=${err.category} ` +
          `text=${JSON.stringify(err.text.slice(0, 120))}`);
        stop("error_banner", err);
        return;
      }

      if (Date.now() - startedAt > maxDurationMs) {
        console.warn(`[DSX-WATCH ${batchId}] MAX_DURATION reached`);
        stop("max_duration");
        return;
      }

      const gen = isGenerating();
      const curAssistantText = filterChrome(
        readLastAssistantInnerText(container));
      const trimmedCur = curAssistantText.trim();

      if (trimmedCur && trimmedCur !== baselineAssistantContent) {
        hasNewAssistantContent = true;
      }

      if (!submitted) {
        const curCount = _countMessages(container);
        const lastMsg = _lastMessageEl(container);
        const curMsgLen = lastMsg ? (lastMsg.innerText || "").length : 0;
        if (gen || hasNewAssistantContent
            || curCount > initialMsgCount
            || curMsgLen > initialLastMsgLen) {
          submitted = true;
          submitConfirmedAt = Date.now();
          if (gen) sawGenerating = true;
          console.log(`[DSX-WATCH ${batchId}] SUBMIT_CONFIRMED`);
        } else if (Date.now() - startedAt > submitTimeoutMs) {
          console.warn(
            `[DSX-WATCH ${batchId}] SUBMIT_FAILED after ${submitTimeoutMs}ms`);
          stop("submit_failed");
        }
        return;
      }

      if (gen) {
        sawGenerating = true;
        stableTicks = 0;
      }

      if (hasNewAssistantContent) {
        const changed = emitCurrentText(curAssistantText);
        if (changed) {
          stableTicks = 0;
        } else if (!gen) {
          stableTicks++;
        }
      } else if (!sawGenerating) {
        if (submitConfirmedAt
            && Date.now() - submitConfirmedAt > firstContentTimeoutMs) {
          stop("no_first_content");
        }
        return;
      }

      if (!gen && hasNewAssistantContent && stableTicks >= settleTicks) {
        finalizeAndStop();
      }
    }

    function scheduleTick() {
      if (rafScheduled || stopped) return;
      rafScheduled = true;
      requestAnimationFrame(() => {
        rafScheduled = false;
        tick();
      });
    }

    function startObserving(el) {
      container = el;
      initialMsgCount = _countMessages(el);
      const last = _lastMessageEl(el);
      initialLastMsgLen = last ? (last.innerText || "").length : 0;
      baselineAssistantContent =
        filterChrome(readLastAssistantInnerText(el)).trim();
      console.log(
        `[DSX-WATCH ${batchId}] startObserving: initialCount=` +
        `${initialMsgCount} baselineLen=${baselineAssistantContent.length}`);
      msgObserver = new MutationObserver(() => scheduleTick());
      msgObserver.observe(el, {
        childList: true, characterData: true, subtree: true,
      });
      tick();
    }

    const tryObserve = () => {
      if (stopped) return;
      const el = findChatContainer();
      if (el) {
        if (containerPollTimer) clearInterval(containerPollTimer);
        containerPollTimer = null;
        startObserving(el);
      } else if (Date.now() - startedAt > submitTimeoutMs) {
        if (containerPollTimer) clearInterval(containerPollTimer);
        containerPollTimer = null;
        stop("no_target_tab");
      }
    };
    tryObserve();
    if (!container) containerPollTimer = setInterval(tryObserve, 50);

    pollTimer = setInterval(() => {
      if (stopped) return;
      const fresh = findChatContainer();
      if (fresh && fresh !== container) {
        if (msgObserver) msgObserver.disconnect();
        container = fresh;
        msgObserver = new MutationObserver(() => scheduleTick());
        msgObserver.observe(container, {
          childList: true, characterData: true, subtree: true,
        });
      }
      tick();
    }, pollIntervalMs);

    return { stop: () => { if (!stopped) stop("client_stop"); } };
  }

  window.__dsx_startWatch = function (argsJson) {
    let args;
    try { args = JSON.parse(argsJson); } catch (e) {
      return JSON.stringify({
        success: false, reason: `arg parse failed: ${e.message}`,
      });
    }
    const batchId = args.batch_id;
    if (!batchId) {
      return JSON.stringify({
        success: false, reason: "missing batch_id",
      });
    }

    const port = (typeof args.port === "number") ? args.port : 8765;
    const base = `http://127.0.0.1:${port}`;
    console.log(
      `DSX:watch start (batch=${batchId}, port=${port}, mode=live-stream)`);

    const existing = watchers.get(batchId);
    if (existing) existing.stop();

    const onDelta = (delta) => {
      _postToDaemon(`${base}/export`, {
        __ack: "watch-delta",
        batch_id: batchId,
        delta,
      });
    };
    const onRewrite = (content) => {
      _postToDaemon(`${base}/export`, {
        __ack: "watch-rewrite",
        batch_id: batchId,
        content,
      });
    };
    const onDone = (reason, error) => {
      const payload = {
        __ack: "watch-done",
        batch_id: batchId,
        reason,
      };
      if (error) payload.error = error;
      _postToDaemon(`${base}/export`, payload);
    };

    const w = createWatcher(batchId, args, onDelta, onRewrite, onDone);
    watchers.set(batchId, w);
    return JSON.stringify({ success: true, mode: "live-stream" });
  };

  window.__dsx_stopWatch = function (argsJson) {
    let args;
    try { args = JSON.parse(argsJson); } catch (_) { return "{}"; }
    const w = watchers.get(args.batch_id);
    if (w) { w.stop(); watchers.delete(args.batch_id); }
    return JSON.stringify({ success: true });
  };
})();
