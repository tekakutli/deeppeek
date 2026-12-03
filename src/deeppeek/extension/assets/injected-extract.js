// =====================================================================
// injected-extract.js — extraction orchestrator (STABILITY TIER 2)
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

  function _isInsideThinking(el) {
    let node = el;
    for (let i = 0; i < 6 && node; i++) {
      const cls = (node.className && typeof node.className === "string")
        ? node.className.toLowerCase() : "";
      if (cls.includes("think") || cls.includes("reason") || cls.includes("thought")) {
        return true;
      }
      node = node.parentElement;
    }
    return false;
  }

  async function fetchSessionFromApi(sessionId) {
    const raw = localStorage.getItem("userToken");
    if (!raw) throw new Error("no userToken in localStorage");

    let token;
    try {
      const parsed = JSON.parse(raw);
      token = parsed && parsed.value;
    } catch (_) {
      token = raw;
    }
    if (!token || typeof token !== "string") {
      throw new Error("userToken present but no .value");
    }

    const url = "/api/v0/chat/history_messages" +
      "?chat_session_id=" + encodeURIComponent(sessionId) +
      "&cache_version=0&cache_reset_at=0";

    const r = await fetch(url, {
      credentials: "include",
      headers: {
        "accept": "*/*",
        "authorization": "Bearer " + token,
      },
    });
    if (!r.ok) throw new Error("HTTP " + r.status);

    const j = await r.json();
    if (!j || j.code !== 0) {
      throw new Error("code=" + (j && j.code) + " " + ((j && j.msg) || ""));
    }
    const bd = j.data && j.data.biz_data;
    if (!bd || !Array.isArray(bd.chat_messages)) {
      throw new Error("bad response shape (no biz_data.chat_messages)");
    }

    return {
      chatSession: bd.chat_session || {},
      chatMessages: bd.chat_messages,
    };
  }

  function activePathFromRaw(chatSession, raw) {
    if (!Array.isArray(raw) || raw.length === 0) return null;

    const byId = new Map();
    const usedAsParent = new Set();
    for (const m of raw) {
      if (!m || typeof m !== "object" || m.message_id == null) continue;
      byId.set(m.message_id, m);
      if (m.parent_id != null) usedAsParent.add(m.parent_id);
    }
    if (byId.size === 0) return null;

    let leafId = null;
    if (chatSession && chatSession.current_message_id != null
        && byId.has(chatSession.current_message_id)) {
      leafId = chatSession.current_message_id;
    } else {
      let best = null;
      for (const [id, m] of byId) {
        if (usedAsParent.has(id)) continue;
        const ts = typeof m.inserted_at === "number" ? m.inserted_at : 0;
        if (best === null || ts > best.ts) best = { id, ts };
      }
      if (best) leafId = best.id;
    }
    if (leafId == null) return null;

    const path = [];
    const seen = new Set();
    let cur = leafId;
    while (cur != null) {
      if (seen.has(cur)) break;
      const m = byId.get(cur);
      if (!m) break;
      seen.add(cur);
      path.push(m);
      if (m.parent_id == null) break;
      cur = m.parent_id;
    }
    if (path.length === 0) return null;
    path.reverse();
    return path;
  }

  function normalizeRole(role) {
    const s = String(role || "").toLowerCase();
    return (s === "user" || s === "human" || s === "customer")
      ? "user" : "assistant";
  }

  function parseFragments(m) {
    let content = "";
    let thinking = "";

    const frags = m.fragments || m.content_blocks || m.blocks || m.parts;
    if (Array.isArray(frags) && frags.length > 0) {
      const contentParts = [];
      const thinkParts = [];
      for (const f of frags) {
        if (!f || typeof f !== "object") continue;
        const t = String(f.type || f.kind || "").toUpperCase();
        const text = (typeof f.content === "string" && f.content)
          ? f.content
          : (typeof f.text === "string" ? f.text : "");
        if (!text) continue;
        if (/THINK|REASON|THOUGHT/.test(t)) thinkParts.push(text);
        else contentParts.push(text);
      }
      content = contentParts.join("\n\n");
      thinking = thinkParts.join("\n\n");
    } else if (typeof m.content === "string" && m.content) {
      content = m.content;
      if (typeof m.thinking === "string") thinking = m.thinking;
    }

    return {
      role: normalizeRole(m.role),
      content: content,
      thinking: thinking,
    };
  }

  async function extractViaApi(sessionId, includeForked) {
    const {chatSession, chatMessages} = await fetchSessionFromApi(sessionId);

    let selected;
    if (includeForked) {
      selected = chatMessages;
      console.log(
        `[deeppeek:api] --include-forked: using all ` +
        `${chatMessages.length} message(s)`);
    } else {
      const activePath = activePathFromRaw(chatSession, chatMessages);
      if (activePath) {
        selected = activePath;
        console.log(
          `[deeppeek:api] active path: ${activePath.length}/` +
          `${chatMessages.length} message(s) (forked branches excluded)`);
      } else {
        const allHaveMsgId = chatMessages.every(
          (m) => m && typeof m.message_id === "number");
        selected = allHaveMsgId
          ? [...chatMessages].sort((a, b) => a.message_id - b.message_id)
          : chatMessages;
        console.log(
          `[deeppeek:api] active path unavailable; using all ` +
          `${chatMessages.length} message(s)`);
      }
    }

    const out = [];
    for (const m of selected) {
      if (!m || typeof m !== "object") continue;
      const parsed = parseFragments(m);
      if (!parsed.content && !parsed.thinking) continue;
      const entry = { role: parsed.role, content: parsed.content };
      if (parsed.thinking) entry.thinking = parsed.thinking;
      out.push(entry);
    }
    return out.length > 0 ? out : null;
  }

  async function doExtraction(args) {
    const includeForked = !!(args && args.include_forked);
    const sessionId = window.__dsx__.getSessionIdFromURL();
    const adapter = _siteAdapter();
    // Only DeepSeek has API / IDB / Fiber paths.  Other sites (Gemini)
    // go straight to their DOM extractor — the server paths can never
    // succeed there and just add latency.
    const tryServerPaths = !adapter || adapter.id === "deepseek";
    let messages = null;
    let source = null;

    // 1. API
    if (tryServerPaths && sessionId) {
      try {
        messages = await extractViaApi(sessionId, includeForked);
        if (messages && messages.length) source = "api";
      } catch (e) {
        console.log("[deeppeek:api] threw:", e);
      }
    }

    // 2. IndexedDB fallback
    if (tryServerPaths && (!messages || !messages.length) && sessionId
        && typeof window.__dsx__.extractViaIndexedDB === "function") {
      try {
        messages = await window.__dsx__.extractViaIndexedDB(
          sessionId, includeForked);
        if (messages && messages.length) source = "indexeddb";
      } catch (e) {
        console.log("[deeppeek:idb] threw:", e);
      }
    }

    // 3. Fiber fallback
    if (tryServerPaths && (!messages || !messages.length)
        && typeof window.__dsx__.extractViaFiber === "function") {
      try {
        messages = window.__dsx__.extractViaFiber();
        if (messages && messages.length) source = "fiber";
      } catch (e) {
        console.log("[deeppeek:fiber] threw:", e);
      }
    }

    // 4. Site DOM extractor fallback (e.g. Gemini turns)
    if ((!messages || !messages.length)
        && adapter && typeof adapter.extractDomMessages === "function") {
      try {
        messages = adapter.extractDomMessages(_isInsideThinking);
        if (messages && messages.length) source = `${adapter.id}-dom`;
      } catch (e) {
        console.log("[deeppeek:dom] threw:", e);
      }
    }

    if (!messages || !messages.length) {
      throw new Error(
        "All extraction methods failed (api, indexeddb, fiber, dom).");
    }

    console.log(
      `[deeppeek] extract source=${source} count=${messages.length}`);
    messages = messages.map((m, i) => ({ ...m, index: i }));
    return {
      title: window.__dsx__.getChatTitle(),
      url: window.location.href,
      messages,
    };
  }

  window.__dsx__.doExtraction = doExtraction;
  window.__dsx__.extractViaApi = extractViaApi;
  window.__dsx__.fetchSessionFromApi = fetchSessionFromApi;

  window.__dsx_extract = async function (argsJson) {
    let args = {};
    if (typeof argsJson === "string" && argsJson.length > 0) {
      try { args = JSON.parse(argsJson); } catch (_) {}
    }
    return JSON.stringify(await doExtraction(args));
  };
})();
