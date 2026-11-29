// =====================================================================
// bg-contextmenu.js — right-click → DeepSeek submenu (no daemon)
// =====================================================================
//
// Adds a "DeepSeek" submenu to the browser's right-click menu when
// text is selected.  Each submenu item is a *self-contained action*:
// the extension builds the prompt, POSTs it to the configured
// OpenAI-compatible endpoint (llama-swap by default), and routes the
// reply to a sink — all inside the background page.  No deeppeek
// daemon, no /tmp file, no subprocess.
//
// The shape of one pipeline
// -------------------------
//
//   selection text
//       │
//       ▼
//   buildPrompt(selection, ctx)        ← per-action JS template
//       │
//       ▼
//   callLLM(prompt)                    ← POST to llama-swap,
//       │                                mirroring LLMClient.call
//       ▼                                (non-stream, same body)
//   applySink(reply, sink, actionId)   ← copy / post / log
//
// Parity with `deeppeek editor --script retrieve_paths_clipboard`
// --------------------------------------------------------------
// The request body below matches `deeppeek.llm.client.LLMClient.call`
// field-for-field (except `stream`, which we force to false so the
// background page reads one atomic JSON response instead of SSE):
//
//   model                 DEFAULT_LLM_MODEL
//                         = "qwen3.5-35b-heretic-mtp-mini"
//   max_tokens            2048   (editor.py default)
//   temperature           0.2    (editor.py default)
//   chat_template_kwargs  { enable_thinking: false }
//                         ← Qwen3-specific; without it the model
//                           prepends a <thinking> block to the
//                           reply and that lands in the clipboard.
//
// So a right-click action and the equivalent CLI invocation produce
// the same prompt + the same body + the same reply.
//
// Adding a new action
// -------------------
// Append an entry to CONTEXT_MENU_ACTIONS.  The key is the menu item
// id suffix (the menu entry becomes "deeppeek-<key>"); the value
// defines:
//
//   title:       menu item label
//   buildPrompt: (text, ctx) => prompt   (ctx = { url, title, tabId })
//   sink:        { kind: "clipboard" }   — copy reply to clipboard
//                { kind: "http-post", url }  — POST {action, reply}
//                { kind: "log" }         — console.log only
//
// If the prompt template matches an existing llm_scripts .py file,
// copy the template text over verbatim.  The .py file continues to
// serve the Copy Turn flow through `deeppeek editor`; the JS version
// serves the right-click flow.  Duplicating the template in JS is
// the price of skipping the Python process.
//
// Feedback
// --------
// The clipboard write IS the output.  To make it obvious the
// pipeline ran (it may take seconds), a small toast is injected into
// the page the user right-clicked on, and the same message goes to
// the background console.  If the tab is closed or navigated while
// the LLM is running, the toast fails silently — the clipboard
// write still completes.
//
// Config (browser.storage.local)
// ------------------------------
//   llmUrl       string   default "http://127.0.0.1:6006/v1/chat/completions"
//   llmModel     string   default "qwen3.5-35b-heretic-mtp-mini"
//   llmApiKey    string   default ""  (no Authorization header)
//   llmTimeoutMs number   default 180000
//
// Settable from the options page (options.html).  Defaults mirror
// deeppeek's `llm.client` constants so the right-click menu works
// out of the box with the same llama-swap alias `deeppeek answer`
// and `deeppeek editor` use.
//
// `llmUrl` uses 127.0.0.1 (already in host_permissions) rather than
// the literal DEFAULT_LLM_URL ("localhost"); llama-swap launched
// with `--listen :6006` binds to all interfaces so both resolve
// identically.  If you'd rather type "localhost" in the URL field,
// add "http://localhost/*" to host_permissions in manifest.json.

// ---- action registry ---------------------------------------------

const CONTEXT_MENU_ACTIONS = {
  "retrieve_paths_clipboard": {
    title: "Retrieve paths → clipboard",
    // Same envelope as llm_scripts/retrieve_paths_clipboard.py.
    buildPrompt: (text) =>
      "give me all the paths of files mentioned in this text, " +
      "give me a oneliner for a command, no commas:\n" +
      "\n" +
      "<<<BEGIN_TEXT>>>\n" +
      text + "\n" +
      "<<<END_TEXT>>>\n",
    sink: { kind: "clipboard" },
  },

  // ---- future actions, one block each -----------------------
  //
  //   "grammar_fix": {
  //     title: "Fix grammar",
  //     buildPrompt: (text) =>
  //       "Fix the grammar and spelling of the following text. " +
  //       "Return only the corrected text:\n\n" + text,
  //     sink: { kind: "clipboard" },
  //   },
  //
  //   "push_to_api": {
  //     title: "Push reply to API",
  //     buildPrompt: (text) => "Summarize in one paragraph:\n\n" + text,
  //     sink: { kind: "http-post",
  //             url: "http://127.0.0.1:9000/ingest" },
  //   },
};

// ---- context menu registration -----------------------------------

async function _buildContextMenus() {
  try {
    await browser.menus.removeAll();
  } catch (e) {
    console.warn("[DSX:ctx] menus.removeAll threw (ignored):", e);
  }

  browser.menus.create({
    id: "deeppeek-root",
    title: "DeepSeek",
    contexts: ["selection"],
  });

  for (const [actionId, action] of Object.entries(CONTEXT_MENU_ACTIONS)) {
    browser.menus.create({
      id: `deeppeek-${actionId}`,
      parentId: "deeppeek-root",
      title: action.title,
      contexts: ["selection"],
    });
  }
}

// Menus are persisted by Firefox across sessions.  Re-register on
// install/update and on browser start so an update that adds an
// action shows up without the user needing to reinstall the
// extension.  A developer reload via about:debugging also fires
// onInstalled, so iterating on CONTEXT_MENU_ACTIONS is a reload away.
browser.runtime.onInstalled.addListener(_buildContextMenus);
browser.runtime.onStartup.addListener(_buildContextMenus);

// ---- LLM config + call -------------------------------------------

// Defaults mirror src/deeppeek/llm/client.py.  Keep them in sync
// when DEFAULT_LLM_MODEL / DEFAULT_LLM_URL change there.
const DEFAULT_LLM_URL =
  "http://127.0.0.1:6006/v1/chat/completions";
const DEFAULT_LLM_MODEL = "qwen3.5-35b-heretic-mtp-mini";
const DEFAULT_LLM_TIMEOUT_MS = 180000;
const DEFAULT_EDITOR_MAX_TOKENS = 2048;
const DEFAULT_EDITOR_TEMPERATURE = 0.2;

async function _getLLMConfig() {
  const cfg = await browser.storage.local.get([
    "llmUrl", "llmModel", "llmApiKey", "llmTimeoutMs",
  ]);
  return {
    url: cfg.llmUrl || DEFAULT_LLM_URL,
    model: (cfg.llmModel || "").trim() || DEFAULT_LLM_MODEL,
    apiKey: cfg.llmApiKey || "",
    timeoutMs: Number(cfg.llmTimeoutMs) || DEFAULT_LLM_TIMEOUT_MS,
  };
}

async function _callLLM(prompt) {
  const cfg = await _getLLMConfig();

  // Mirror LLMClient.call exactly (except `stream`, forced false).
  // In particular `chat_template_kwargs.enable_thinking = false` is
  // load-bearing for Qwen3: without it the model wraps the answer
  // in <thinking>…</thinking> and the clipboard sink captures the
  // reasoning instead of the answer.
  const body = {
    model: cfg.model,
    messages: [{ role: "user", content: prompt }],
    max_tokens: DEFAULT_EDITOR_MAX_TOKENS,
    temperature: DEFAULT_EDITOR_TEMPERATURE,
    chat_template_kwargs: { enable_thinking: false },
  };

  const headers = { "Content-Type": "application/json" };
  if (cfg.apiKey) headers["Authorization"] = `Bearer ${cfg.apiKey}`;

  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), cfg.timeoutMs);

  try {
    const res = await fetch(cfg.url, {
      method: "POST",
      headers,
      body: JSON.stringify(body),
      signal: ctrl.signal,
    });
    if (!res.ok) {
      let errText = "";
      try { errText = (await res.text()).slice(0, 300); } catch (_) {}
      const hint =
        res.status === 404 && /no model id/i.test(errText)
          ? `  (llama-swap says the model id ${JSON.stringify(cfg.model)} ` +
            `is unknown — check 'Model name' in the extension options ` +
            `against your llama-swap config)`
          : "";
      throw new Error(
        `LLM HTTP ${res.status} from ${cfg.url}` +
        (errText ? `: ${errText}` : "") + hint);
    }
    const data = await res.json();
    const reply = data?.choices?.[0]?.message?.content ?? "";
    if (!reply) throw new Error("LLM returned empty reply");
    return reply;
  } catch (err) {
    if (err.name === "AbortError") {
      throw new Error(`LLM call timed out after ${cfg.timeoutMs}ms`);
    }
    if (err instanceof TypeError) {
      throw new Error(
        `Cannot reach llama-swap at ${cfg.url} — is ` +
        `\`llama-swap --listen :6006\` running? (${err.message})`);
    }
    throw err;
  } finally {
    clearTimeout(timer);
  }
}

// ---- sinks -------------------------------------------------------

async function _sinkClipboard(reply) {
  // Preferred path: navigator.clipboard.writeText.  Requires the
  // `clipboardWrite` permission (declared in manifest.json); in
  // Firefox that lets a background page write without document
  // focus.  Fall back to execCommand for older builds where the
  // async clipboard API refuses from an unfocused document.
  try {
    await navigator.clipboard.writeText(reply);
    return;
  } catch (_) { /* fall through */ }

  const ta = document.createElement("textarea");
  ta.value = reply;
  ta.style.position = "fixed";
  ta.style.top = "-1000px";
  ta.style.opacity = "0";
  (document.body || document.documentElement).appendChild(ta);
  ta.select();
  try {
    if (!document.execCommand("copy")) {
      throw new Error("execCommand('copy') returned false");
    }
  } finally {
    ta.remove();
  }
}

async function _sinkHttpPost(reply, url, actionId) {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ action: actionId, reply }),
  });
  if (!res.ok) {
    throw new Error(`HTTP sink ${res.status} from ${url}`);
  }
}

async function _sinkLog(reply, actionId) {
  console.log(`[DSX:ctx] ${actionId} reply (${reply.length} chars):\n${reply}`);
}

async function _applySink(sink, reply, actionId) {
  switch (sink.kind) {
    case "clipboard":  return _sinkClipboard(reply);
    case "http-post":  return _sinkHttpPost(reply, sink.url, actionId);
    case "log":        return _sinkLog(reply, actionId);
    default:
      throw new Error(`unknown sink kind: ${JSON.stringify(sink.kind)}`);
  }
}

// ---- toast feedback ---------------------------------------------
//
// Best-effort.  Runs in the page the user right-clicked on.  The
// right-click is a user gesture, so `activeTab` is granted for that
// tab and `scripting.executeScript` can inject despite the
// extension's host_permissions being DeepSeek-only.  If the tab is
// gone (closed, navigated, injection refused), the toast silently
// doesn't happen — the clipboard write already succeeded.

function _toastInPage(tabId, message, isError) {
  const fn = (msg, err) => {
    const ID = "__deeppeek_ctx_toast__";
    let el = document.getElementById(ID);
    if (!el) {
      el = document.createElement("div");
      el.id = ID;
      el.style.cssText = `
        position: fixed;
        bottom: 24px;
        right: 24px;
        max-width: 480px;
        background: ${err ? "#c5221f" : "#1a73e8"};
        color: white;
        padding: 12px 18px;
        border-radius: 8px;
        font-family: system-ui, sans-serif;
        font-size: 14px;
        line-height: 1.4;
        white-space: pre-wrap;
        word-break: break-word;
        z-index: 2147483647;
        box-shadow: 0 6px 20px rgba(0,0,0,0.35);
        opacity: 0;
        transition: opacity 0.25s ease-in-out;
      `;
      (document.body || document.documentElement).appendChild(el);
    }
    el.textContent = msg;
    el.style.opacity = "1";
    clearTimeout(el.__deeppeek_timeout);
    el.__deeppeek_timeout = setTimeout(() => {
      el.style.opacity = "0";
      setTimeout(() => { try { el.remove(); } catch (_) {} }, 400);
    }, err ? 6000 : 2500);
  };

  return browser.scripting.executeScript({
    target: { tabId },
    func: fn,
    args: [message, !!isError],
  }).catch(() => { /* tab gone; ignore */ });
}

// ---- click handler ----------------------------------------------

browser.menus.onClicked.addListener(async (info, tab) => {
  const menuId = String(info.menuItemId || "");
  if (!menuId.startsWith("deeppeek-")) return;
  if (menuId === "deeppeek-root") return;   // parent; never clicked

  const actionId = menuId.slice("deeppeek-".length);
  const action = CONTEXT_MENU_ACTIONS[actionId];
  if (!action) {
    console.warn(`[DSX:ctx] unknown menu item: ${menuId}`);
    return;
  }

  const text = info.selectionText || "";
  if (!text) {
    console.warn(`[DSX:ctx] ${actionId}: empty selection, skipping`);
    return;
  }

  const tabId = (tab && tab.id != null) ? tab.id : null;
  const t0 = Date.now();

  console.log(
    `[DSX:ctx] ${actionId}: start (${text.length} chars, ` +
    `tab=${tabId ?? "?"})`);

  if (tabId != null) {
    _toastInPage(
      tabId,
      `DeepSeek: ${action.title}… (${text.length} chars)`,
      false);
  }

  let reply;
  try {
    const ctx = {
      url: (tab && tab.url) || null,
      title: (tab && tab.title) || null,
      tabId,
    };
    const prompt = action.buildPrompt(text, ctx);
    reply = await _callLLM(prompt);
  } catch (err) {
    console.error(`[DSX:ctx] ${actionId} LLM failed:`, err);
    if (tabId != null) {
      _toastInPage(tabId, `DeepSeek: ${err.message || err}`, true);
    }
    return;
  }

  try {
    await _applySink(action.sink, reply, actionId);
  } catch (err) {
    console.error(`[DSX:ctx] ${actionId} sink failed:`, err);
    if (tabId != null) {
      _toastInPage(tabId, `DeepSeek: ${err.message || err}`, true);
    }
    return;
  }

  const ms = Date.now() - t0;
  const label =
    action.sink.kind === "clipboard"
      ? `copied ${reply.length} chars to clipboard (${ms}ms)`
      : `${action.sink.kind} ok (${reply.length} chars, ${ms}ms)`;
  console.log(`[DSX:ctx] ${actionId}: ${label}`);

  if (tabId != null) {
    _toastInPage(tabId, `DeepSeek: ${label}`, false);
  }
});