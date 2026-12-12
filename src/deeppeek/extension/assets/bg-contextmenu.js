// =====================================================================
// bg-contextmenu.js — right-click → DeepSeek submenu
// =====================================================================
//
// Single execution path: the native messaging host.  The extension
// sends {action, text, llm} (plus optional image/caption fields) to
// the `deeppeek_llm` host (see native/host.py), which imports the real
// llm_scripts/<name>.py and runs the exact same pipeline as
//
//     deeppeek editor --script <name> --file <tmp>
//
//       build_prompt(text, ctx)
//           → LLMClient.call(...)      ← same client, same defaults
//           → on_response(reply, ctx)
//
// The .py owns BOTH the prompt and the sink.  Whatever the script's
// on_response does — copy to clipboard, append to a file, POST to a
// URL, chain another llm_scripts.run_script — is what happens.  The
// extension does not touch the clipboard, write files, or emit HTTP
// requests; its only job is to deliver the selection/image and surface
// success/failure in a toast.
//
// This means the sink behaviour is entirely a property of the Python
// module and is identical between the CLI and the context menu.  To
// change what a given action does, edit its .py.  To add an action,
// drop a new llm_scripts/<name>.py and register it here by name only.
//
// The `llm` field carries the options-page settings (URL, model,
// API key, timeout) through to the host, so the endpoint the user
// configured is the endpoint the native host uses.  Missing/empty
// fields fall back to the module defaults from llm/client.py.
//
// If the native host is not installed, the click fails with an
// actionable toast.  There is deliberately no JS fallback: a
// duplicated prompt would drift from the .py, and a JS-side sink
// would silently override whatever the .py decided to do.
//
// Adding a new action
// -------------------
// Append to CONTEXT_MENU_ACTIONS.  The KEY is the llm_scripts/<name>.py
// module name — that is the only string you need to supply; there is
// no separate `nativeScript` field to keep in sync with it.
//
//   "my_action": {
//     title: "My action",
//   }
//
// No JS prompt, no JS sink, no alsoClipboard.  The .py owns all of
// it: build_prompt defines the prompt, on_response defines the side
// effect (clipboard, file, HTTP, chained run_script, …).

// =====================================================================
// bg-contextmenu.js — right-click → DeepSeek submenu
// =====================================================================

// ---- action registry ---------------------------------------------

const _IMAGE_ACTIONS =
  typeof CONTEXT_MENU_IMAGE_ACTIONS !== "undefined" &&
  CONTEXT_MENU_IMAGE_ACTIONS &&
  typeof CONTEXT_MENU_IMAGE_ACTIONS === "object"
    ? CONTEXT_MENU_IMAGE_ACTIONS
    : {};

const CONTEXT_MENU_ACTIONS = {
  "retrieve_paths_clipboard": {
    title: "Retrieve paths",
    contexts: ["selection"],
  },
  "translate_or_fix_clipboard": {
    title: "Translate / fix English",
    contexts: ["selection"],
  },
  "summarize_to_pastebin": {
    title: "Summarize",
    contexts: ["selection"],
  },
  "extract_element_names": {
    title: "Extract Element Names",
    contexts: ["selection"],
  },
  "send_as_is": {
    title: "Send As Is",
    contexts: ["selection"],
  },
  "select_model": {
    title: "Select Model",
    contexts: ["selection"],
  },
  ..._IMAGE_ACTIONS,
};

// ---- context menu registration -----------------------------------

async function _buildContextMenus() {
  try {
    await browser.menus.removeAll();
  } catch (e) {
    console.warn("[DSX:ctx] menus.removeAll threw (ignored):", e);
  }

  const rootContexts = new Set(["selection"]);
  for (const action of Object.values(CONTEXT_MENU_ACTIONS)) {
    for (const ctx of action.contexts || ["selection"]) {
      rootContexts.add(ctx);
    }
  }

  browser.menus.create({
    id: "deeppeek-root",
    title: "DeepSeek",
    contexts: Array.from(rootContexts),
  });

  for (const [actionId, action] of Object.entries(CONTEXT_MENU_ACTIONS)) {
    browser.menus.create({
      id: `deeppeek-${actionId}`,
      parentId: "deeppeek-root",
      title: action.title,
      contexts: action.contexts || ["selection"],
    });
  }
}

browser.runtime.onInstalled.addListener(_buildContextMenus);
browser.runtime.onStartup.addListener(_buildContextMenus);
_buildContextMenus();

// ---- native host -------------------------------------------------

const NATIVE_HOST_NAME = "deeppeek_llm";

async function _readLlmConfig() {
  const cfg = await browser.storage.local.get([
    "llmUrl", "llmModel", "llmApiKey", "llmTimeoutMs",
  ]);
  return {
    url: cfg.llmUrl || null,
    model: cfg.llmModel || null,
    apiKey: cfg.llmApiKey || null,
    timeoutMs: Number(cfg.llmTimeoutMs) || null,
  };
}

async function _callNativeHost(scriptName, text, extra = {}) {
  const llm = await _readLlmConfig();
  return browser.runtime.sendNativeMessage(NATIVE_HOST_NAME, {
    action: scriptName,
    text,
    ...extra,
    llm,
  });
}

async function _tryNativeHost(action, actionId, text, tabId, t0, extra = {}) {
  let resp;
  try {
    // actionId IS the llm_scripts/<name>.py module name; the registry
    // key is the single source of truth (no separate `nativeScript`
    // field to drift out of sync).
    resp = await _callNativeHost(actionId, text, extra);
  } catch (err) {
    console.error(
      `[DSX:ctx] ${actionId}: native host unavailable:`, err);
    if (tabId != null) {
      _toastInPage(tabId,
        `DeepSeek: native host not installed — run ` +
        `\`python -m deeppeek.extension.native.install\` once, ` +
        `then reload the extension. (${err.message || err})`, true);
    }
    return;
  }

  const ms = Date.now() - t0;

  if (!resp || !resp.success) {
    console.error(
      `[DSX:ctx] ${actionId}: native host reported failure:`, resp);
    if (tabId != null) {
      _toastInPage(tabId,
        `DeepSeek: ${(resp && resp.reason) || "native host error"}`, true);
    }
    return;
  }

  const outLen = (resp.output || resp.reply || "").length;
  const label = `${action.title}: ${outLen} chars (${ms}ms)`;
  console.log(`[DSX:ctx] ${actionId}: ${label}`);
  if (tabId != null) {
    _toastInPage(tabId, `DeepSeek: ${label}`, false);
  }
}

// ---- toast feedback ----------------------------------------------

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
  if (menuId === "deeppeek-root") return;

  const actionId = menuId.slice("deeppeek-".length);
  const action = CONTEXT_MENU_ACTIONS[actionId];
  if (!action) {
    console.warn(`[DSX:ctx] unknown menu item: ${menuId}`);
    return;
  }

  const tabId = (tab && tab.id != null) ? tab.id : null;
  const t0 = Date.now();

  if (info.mediaType === "image" && typeof handleImageContextMenuClick === "function") {
    await handleImageContextMenuClick(info, tab, action, actionId, t0, {
      _toastInPage,
      _tryNativeHost,
    });
    return;
  }

  const text = info.selectionText || "";
  if (!text) {
    console.warn(`[DSX:ctx] ${actionId}: empty selection, skipping`);
    return;
  }

  console.log(
    `[DSX:ctx] ${actionId}: start (${text.length} chars, ` +
    `tab=${tabId ?? "?"})`,
  );

  if (tabId != null) {
    _toastInPage(
      tabId,
      `DeepSeek: ${action.title}… (${text.length} chars)`,
      false,
    );
  }

  await _tryNativeHost(action, actionId, text, tabId, t0);
});
