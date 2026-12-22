// =====================================================================
// bg-bind.js — tab pinning + tab-target helper
// =====================================================================
//
// Responsibilities:
//
//   1. Handle the `bind-tab` SSE event.  Called once at CLI startup
//      to pin the pipeline to one specific chat tab.  After a
//      successful bind, every subsequent event payload carries a
//      `tab_id`, and `_targetTab` resolves directly to that tab —
//      no more "which tab is active?" queries, no more "hover to
//      enable".
//
//   2. Handle the `get-active-tab` SSE event.  Read-only query:
//      returns the currently-focused supported tab, or (if none is
//      focused) the only supported tab anywhere, or — when multiple
//      supported tabs exist and none is active — a `candidates` list
//      so the caller can pick one.  Backs the CLI's
//      `deeppeek daemon --which-tab` flag.  Never opens, submits
//      to, or mutates any tab.
//
//   3. Handle the `navigate-tab` SSE event.  Navigates the pinned
//      tab to a given URL — the site's stock chat URL, in the
//      current usage — via `tabs.update({url})` (or
//      `tabs.reload({bypassCache: true})` if the tab is already
//      there), then waits for `status: "complete"` on the target
//      host.  Backs the CLI's `--fresh-tab-by TAB_ID` and
//      `--fresh-tab-by-name NAME` flags (and the per-request
//      `tab.navigate_home: true` body field).
//
//   4. Handle the `assign-tab-name` and `resolve-tab-name` SSE
//      events (added 2026-12-05).  `assign-tab-name` binds a
//      user-chosen string to the currently-focused supported chat
//      tab; `resolve-tab-name` looks that string back up and
//      returns the current numeric tab id.  Together they back the
//      CLI's `--which-tab-gets-name NAME`, `--reuse-tab-by-name
//      NAME`, and `--fresh-tab-by-name NAME` flags.
//
//      The name→tab_id map lives in module-level Maps below.  It is
//      in-memory only — cleared on Firefox restart (by design), and
//      freed automatically when the named tab closes (see
//      `tabs.onRemoved` at the bottom).
//
//   5. Expose `_targetTab(data)` — used by every composer handler
//      (attach / type / enter / clear) and the read handlers
//      (watch / extract / retry-last / extract-attachments).  The
//      helper preserves backward compatibility: if `data.tab_id` is
//      absent, it falls back to the old active-tab query, so
//      interactive `deeppeek pipe` / `type` / `enter` behave
//      exactly as before.
//
//   6. Handle the `get-selected-tabs` SSE event (added 2026-12-22).
//      Read-only query for `deeppeek tabs` — returns the currently
//      highlighted tabs (the focused tab, or the full multi-selection
//      from Ctrl+click / Shift+click).  Unlike get-active-tab, no
//      domain filter is applied: this is a general-purpose tab-URL
//      retrieval utility, not a chat-tab finder.  Never opens,
//      closes, navigates, or mutates any tab.
//
// Design rationale (paraphrased from the CLI-side docstring):
//
//   - `tabs.query({active: true, currentWindow: true})` requires the
//     target tab to be the currently-focused tab in the currently-
//     focused window.  Any user focus change mid-run breaks it.
//   - `tabs.query({url: [...]})` returns every matching tab in every
//     window, active or not.  This is the correct primitive for
//     "find the tab the user means" when the pipeline is autonomous.
//   - Ambiguity (multiple matching tabs) is reported explicitly, not
//     silently resolved by picking whichever is active.  The CLI
//     prints candidates and prompts for `--tab-id`.
//
// Composition with the composer binding (bg-bind.js's counterpart in
// the page world, `__dsx_bind_composer_json`):
//
//   bind-tab       → which tab
//   bind-composer  → which textarea inside that tab
//
// These are orthogonal.  bind-tab returns a tab_id; bind-composer
// runs INSIDE that tab and returns a selector/source.  Composer
// handlers use the pinned tab_id to route to the right content
// script, and the content script's doType/doEnter use the bound
// composer element.

async function _targetTab(data) {
  if (data && data.tab_id != null) {
    try {
      const tab = await browser.tabs.get(data.tab_id);
      if (!tab || !isSupportedTab(tab)) return null;
      return tab;
    } catch (_) {
      return null;
    }
  }
  try {
    const [tab] = await browser.tabs.query({
      active: true, currentWindow: true,
    });
    return isSupportedTab(tab) ? tab : null;
  } catch (_) {
    return null;
  }
}

async function _listSupportedTabs() {
  const patterns = SUPPORTED_DOMAINS.map(d => d + "*");
  try {
    return await browser.tabs.query({ url: patterns });
  } catch (_) {
    return [];
  }
}

async function handleBindTab(data, port) {
  const batchId = data.batch_id;
  const tag = `[${port}]`;
  const requestedId = (data.tab_id != null) ? data.tab_id : null;

  let result;

  if (requestedId != null) {
    // ---- explicit pin: verify it, do NOT fall back ----
    try {
      const tab = await browser.tabs.get(requestedId);
      if (!tab) {
        result = { success: false,
                   reason: `tab ${requestedId} not found` };
      } else if (!isSupportedTab(tab)) {
        result = { success: false,
                   reason: `tab ${requestedId} is not a supported chat URL`,
                   url: tab.url };
      } else {
        result = { success: true,
                   tab_id: tab.id,
                   url: tab.url,
                   title: tab.title || null,
                   pinned_by: "explicit" };
      }
    } catch (err) {
      result = { success: false,
                 reason: `tabs.get threw: ${err.message}` };
    }
  } else {
    // ---- auto-discovery: query ALL supported tabs in ALL windows ----
    const all = await _listSupportedTabs();

    if (all.length === 0) {
      result = {
        success: false,
        reason: "no supported chat tab open.  Open chat.deepseek.com " +
                "in a tab and try again.",
      };
    } else if (all.length === 1) {
      const t = all[0];
      result = {
        success: true,
        tab_id: t.id,
        url: t.url,
        title: t.title || null,
        pinned_by: "auto-single",
      };
    } else {
      // Multiple matching tabs.  The active one is a legitimate
      // tiebreaker ONLY if exactly one of the matches is active;
      // if two windows each have an active DeepSeek tab (rare but
      // possible), we refuse to guess.
      const active = all.filter(t => t.active);
      if (active.length === 1) {
        const t = active[0];
        result = {
          success: true,
          tab_id: t.id,
          url: t.url,
          title: t.title || null,
          pinned_by: "auto-active-tiebreak",
          other_tab_count: all.length - 1,
        };
      } else {
        result = {
          success: false,
          reason: `multiple supported chat tabs open (${all.length}); ` +
                  `pass --tab-id <N> or focus exactly one tab`,
          candidates: all.map(t => ({
            tab_id: t.id,
            url: t.url,
            title: t.title || null,
            active: !!t.active,
          })),
        };
      }
    }
  }

  console.log(`DSX:${tag} bind-tab result:`, result);
  await postAck(port, {
    __ack: "bind-tab", batch_id: batchId, result,
  });
}

// get-active-tab — read-only query for the CLI's --which-tab flag.
//
// Precedence:
//   1. focused tab if it is a supported chat URL
//   2. the only supported tab anywhere (if exactly one exists)
//   3. error with a `candidates` list (if multiple exist but none
//      is focused) — caller can pass a tab id explicitly
//   4. error with no candidates (if no supported tab is open)
//
// The daemon never uses this to open or submit; it only lets the
// operator copy the id into `--reuse-tab-by TAB_ID` /
// `--fresh-tab-by TAB_ID`.
async function handleGetActiveTab(data, port) {
  const batchId = data.batch_id;
  const tag = `[${port}]`;
  let result;

  // 1. focused tab
  let active = null;
  try {
    const [t] = await browser.tabs.query({
      active: true, currentWindow: true,
    });
    if (isSupportedTab(t)) active = t;
  } catch (_) {}

  if (active) {
    result = {
      success: true,
      tab_id: active.id,
      url: active.url,
      title: active.title || null,
      cookie_store_id: active.cookieStoreId || null,
      source: "active",
    };
  } else {
    // 2. only supported tab anywhere
    const all = await _listSupportedTabs();
    if (all.length === 0) {
      result = {
        success: false,
        reason: "no supported chat tab open.  Open chat.deepseek.com " +
                "in a tab and retry.",
      };
    } else if (all.length === 1) {
      const t = all[0];
      result = {
        success: true,
        tab_id: t.id,
        url: t.url,
        title: t.title || null,
        cookie_store_id: t.cookieStoreId || null,
        source: "only-supported",
      };
    } else {
      result = {
        success: false,
        reason: `no supported chat tab is focused ` +
                `(${all.length} exist elsewhere).  Focus one, or ` +
                `pass a tab id directly (see candidates below).`,
        candidates: all.map(t => ({
          tab_id: t.id,
          url: t.url,
          title: t.title || null,
          active: !!t.active,
          cookie_store_id: t.cookieStoreId || null,
        })),
      };
    }
  }

  console.log(`DSX:${tag} get-active-tab result:`, result);
  await postAck(port, {
    __ack: "get-active-tab", batch_id: batchId, result,
  });
}

// get-selected-tabs — read-only query for `deeppeek tabs`.
//
// Returns the currently-selected (highlighted) tabs.  In Firefox:
//
//   · `highlighted: true` matches the focused tab when only one tab
//     is highlighted, AND every tab in a Ctrl+click / Shift+click
//     multi-selection.  The focused one additionally has
//     `active: true`.
//
// Scope, driven by two flags in the event payload:
//
//   active_only=true   → just the single active tab in the current
//                        window (shortcut for the single-tab case
//                        even when the user has a multi-selection)
//   all_windows=true   → highlighted tabs across every window
//   (default)          → highlighted tabs in the current window
//
// No domain filter is applied.  `handleGetActiveTab` above filters
// to SUPPORTED_DOMAINS because it backs chat-tab pinning; this
// handler is a general-purpose tab-URL retrieval utility and returns
// whatever the user has highlighted, chat site or not.
//
// Never opens, closes, navigates, or mutates any tab.
async function handleGetSelectedTabs(data, port) {
  const batchId = data.batch_id;
  const tag = `[${port}]`;
  const activeOnly = !!data.active_only;
  const allWindows = !!data.all_windows;

  let query;
  if (activeOnly) {
    query = { active: true, currentWindow: true };
  } else if (allWindows) {
    query = { highlighted: true };
  } else {
    query = { highlighted: true, currentWindow: true };
  }

  let result;
  try {
    const tabs = await browser.tabs.query(query);
    result = {
      success: true,
      tabs: tabs.map(t => ({
        tab_id: t.id,
        url: t.url || null,
        title: t.title || null,
        active: !!t.active,
        window_id: t.windowId,
        cookie_store_id: t.cookieStoreId || null,
      })),
    };
  } catch (err) {
    result = {
      success: false,
      reason: `tabs.query threw: ${err.message || err}`,
    };
  }

  console.log(`DSX:${tag} get-selected-tabs result:`, result);
  await postAck(port, {
    __ack: "get-selected-tabs", batch_id: batchId, result,
  });
}

// navigate-tab — navigate the pinned tab to a given URL and wait for
// it to finish loading.
//
// Backs the daemon's `--fresh-tab-by TAB_ID` / `--fresh-tab-by-name
// NAME` (and per-request `tab.navigate_home: true`).  The daemon
// passes the target URL — `SITES[site]` from `daemon/bridge.py`,
// derived from the request's `model` field — so this handler doesn't
// need to know about chat sites itself.
//
// Uses `tabs.update({url})` when the tab is elsewhere, and
// `tabs.reload({bypassCache: true})` when it's already at the stock
// URL (so a stale SPA state can't survive).  Either way, we require
// seeing `status: "loading"` before accepting the matching
// `status: "complete"` — otherwise a stale "complete" snapshot from
// the pre-navigation page could resolve us early (this is exactly
// why we can't reuse `waitForTabComplete` from bg-onmessage.js).
async function handleNavigateTab(data, port) {
  const batchId = data.batch_id;
  const tag = `[${port}]`;
  const requestedId = (data.tab_id != null) ? data.tab_id : null;
  const targetUrl = data.url;

  if (requestedId == null || !targetUrl) {
    await postAck(port, {
      __ack: "navigate-tab", batch_id: batchId,
      result: { success: false, reason: "tab_id and url required" },
    });
    return;
  }

  let result;
  try {
    const tab = await browser.tabs.get(requestedId);
    if (!tab) {
      result = { success: false,
                 reason: `tab ${requestedId} not found` };
    } else if (!isSupportedTab(tab)) {
      result = { success: false,
                 reason: `tab ${requestedId} is not a supported chat URL`,
                 url: tab.url };
    } else {
      const { tab: ready, error: navigateError } =
        await navigateTabAndWait(requestedId, targetUrl,
                                 TAB_LOAD_TIMEOUT_MS);

      if (navigateError) {
        result = {
          success: false,
          reason: `navigate threw: ${navigateError}`,
        };
      } else if (!ready) {
        // Timeout: report whatever state the tab is in now so the
        // daemon's submit retry can still recover.
        const t = await browser.tabs.get(requestedId).catch(() => tab);
        result = {
          success: true,
          tab_id: (t && t.id != null) ? t.id : requestedId,
          url: (t && t.url) || targetUrl,
          reason: "navigation did not report 'complete' within " +
                  `${TAB_LOAD_TIMEOUT_MS}ms — submit may retry`,
        };
      } else {
        result = {
          success: true,
          tab_id: ready.id != null ? ready.id : requestedId,
          url: ready.url || targetUrl,
        };
      }
    }
  } catch (err) {
    result = {
      success: false,
      reason: `navigate threw: ${err.message || err}`,
    };
  }

  console.log(`DSX:${tag} navigate-tab result:`, result);
  await postAck(port, {
    __ack: "navigate-tab", batch_id: batchId, result,
  });
}

// navigateTabAndWait — drive the tab to `targetUrl` (navigate or
// reload) and resolve when the page finishes loading on the target
// host.  Returns {tab, error}:
//
//   · tab:   the completed tabs.Tab, or null on timeout / navigation
//            throw
//   · error: the tabs.update/reload error message, or null
//
// Why not `waitForTabComplete` from bg-onmessage.js: that helper
// begins by checking the tab's CURRENT status, and resolves
// immediately if it's already "complete" on the target host.  After
// we hand off `tabs.update`/`tabs.reload`, the tab is briefly still
// "complete" at the pre-navigation URL (which, when navigating from
// `chat.deepseek.com/a/chat/s/abc123` to `chat.deepseek.com/`, is
// still the same host) — so `waitForTabComplete` would hand the
// daemon a tab that's about to be torn down.  We require seeing
// "loading" first, so a stale "complete" snapshot can't resolve us
// early.
function navigateTabAndWait(tabId, targetUrl, timeoutMs) {
  return new Promise((resolve) => {
    let done = false;
    let sawLoading = false;
    let navigateError = null;
    const targetHost = hostForUrl(targetUrl);

    const finish = (t) => {
      if (done) return;
      done = true;
      clearTimeout(timer);
      try {
        browser.tabs.onUpdated.removeListener(listener);
      } catch (_) {}
      resolve({ tab: t, error: navigateError });
    };

    const timer = setTimeout(() => finish(null), timeoutMs);

    const listener = (changedId, changeInfo, tab) => {
      if (changedId !== tabId) return;
      if (changeInfo.status === "loading") {
        sawLoading = true;
        return;
      }
      if (changeInfo.status !== "complete") return;
      if (!sawLoading) return;  // stale "complete" from before navigation
      const url = (tab && tab.url) || "";
      if (!url.includes(targetHost)) return;
      finish(tab);
    };

    browser.tabs.onUpdated.addListener(listener);

    browser.tabs.get(tabId).then((tab) => {
      if (!tab) {
        navigateError = "tab not found";
        finish(null);
        return;
      }
      const current = tab.url || "";
      // Normalize for comparison: keep origin + path (strip trailing
      // slash and any fragment), so `chat.deepseek.com/#foo` and
      // `chat.deepseek.com/` are treated as the same stock URL.
      const norm = (u) => {
        try {
          const parsed = new URL(u);
          let path = parsed.pathname.replace(/\/$/, "");
          if (path === "") path = "/";
          return parsed.origin + path;
        } catch (_) {
          return u;
        }
      };
      if (norm(current) === norm(targetUrl)) {
        // Already at the stock URL — reload with bypassCache so any
        // stale SPA state (partial conversation, autocomplete, etc.)
        // is discarded.
        return browser.tabs.reload(tabId, { bypassCache: true });
      }
      return browser.tabs.update(tabId, { url: targetUrl });
    }).catch((err) => {
      navigateError = (err && err.message) || String(err);
      finish(null);
    });
  });
}

// ---- tab names (in-memory, Firefox-lifetime) ----------------------
//
// Maps a user-chosen string name to a tab id.  Populated by the
// `assign-tab-name` SSE event (backing `deeppeek daemon
// --which-tab-gets-name NAME`); consumed by the `resolve-tab-name`
// SSE event (backing `--reuse-tab-by-name NAME` /
// `--fresh-tab-by-name NAME`).
//
// Lives in module scope, not storage.local — the user explicitly
// wants this to survive only as long as Firefox does.  Restarting
// the browser clears the map, and tabs.onRemoved (below) frees a
// name as soon as its tab closes.
//
// If Firefox ever suspends the background page (MV3 event pages),
// the map is also cleared; users re-run `--which-tab-gets-name` to
// re-establish names.  `storage.session` would survive suspension,
// but the rest of this extension already relies on module state
// (`connections`, `activePorts`, etc.), so we match that pattern.
const _tabNames = new Map();     // name -> tab_id
const _tabIdsToName = new Map(); // tab_id -> name

async function handleAssignTabName(data, port) {
  const batchId = data.batch_id;
  const tag = `[${port}]`;
  const name = (data.name || "").trim();

  if (!name) {
    await postAck(port, {
      __ack: "assign-tab-name", batch_id: batchId,
      result: { success: false, reason: "name required" },
    });
    return;
  }

  // Target tab: explicit tab_id if given, else focused supported
  // tab.  (The CLI never passes tab_id — it wants the focused tab —
  // but the field is honoured here for callers that want to name a
  // specific tab programmatically.)
  let tab = null;
  if (data.tab_id != null) {
    try {
      tab = await browser.tabs.get(data.tab_id);
    } catch (_) {
      tab = null;
    }
  } else {
    try {
      const [t] = await browser.tabs.query({
        active: true, currentWindow: true,
      });
      if (isSupportedTab(t)) tab = t;
    } catch (_) {}
  }

  if (!tab || !isSupportedTab(tab)) {
    await postAck(port, {
      __ack: "assign-tab-name", batch_id: batchId,
      result: { success: false,
                reason: "no focused supported chat tab" },
    });
    return;
  }

  // Collisions with a *different* tab are an error — the user must
  // pick a fresh name or close the other tab.  Same-tab re-naming
  // is fine (idempotent, and lets the user rename a tab in place).
  const existingId = _tabNames.get(name);
  if (existingId != null && existingId !== tab.id) {
    await postAck(port, {
      __ack: "assign-tab-name", batch_id: batchId,
      result: {
        success: false,
        reason: `name ${JSON.stringify(name)} already assigned to ` +
                `tab ${existingId}; close that tab or pick a ` +
                `different name`,
        existing_tab_id: existingId,
      },
    });
    return;
  }

  // Drop any previous binding this tab had under a different name.
  const prevName = _tabIdsToName.get(tab.id);
  if (prevName && prevName !== name) {
    _tabNames.delete(prevName);
  }
  _tabNames.set(name, tab.id);
  _tabIdsToName.set(tab.id, name);

  const result = {
    success: true,
    name,
    tab_id: tab.id,
    url: tab.url,
    title: tab.title || null,
    cookie_store_id: tab.cookieStoreId || null,
  };
  console.log(`DSX:${tag} assign-tab-name result:`, result);
  await postAck(port, {
    __ack: "assign-tab-name", batch_id: batchId, result,
  });
}

async function handleResolveTabName(data, port) {
  const batchId = data.batch_id;
  const tag = `[${port}]`;
  const name = (data.name || "").trim();

  if (!name) {
    await postAck(port, {
      __ack: "resolve-tab-name", batch_id: batchId,
      result: { success: false, reason: "name required" },
    });
    return;
  }

  const tabId = _tabNames.get(name);
  if (tabId == null) {
    await postAck(port, {
      __ack: "resolve-tab-name", batch_id: batchId,
      result: {
        success: false,
        reason: `no tab named ${JSON.stringify(name)}.  Run ` +
                `\`deeppeek daemon --which-tab-gets-name ` +
                `${name}\` while the target tab is focused, ` +
                `then retry.`,
        known_names: Array.from(_tabNames.keys()),
      },
    });
    return;
  }

  // Verify the tab still exists and is still a supported chat.  If
  // it was closed or navigated away (user typed a different URL),
  // free the name and report the failure.
  let tab = null;
  try {
    tab = await browser.tabs.get(tabId);
  } catch (_) {
    tab = null;
  }
  if (!tab || !isSupportedTab(tab)) {
    _tabNames.delete(name);
    _tabIdsToName.delete(tabId);
    await postAck(port, {
      __ack: "resolve-tab-name", batch_id: batchId,
      result: {
        success: false,
        reason: `tab named ${JSON.stringify(name)} was closed or ` +
                `navigated away`,
      },
    });
    return;
  }

  const result = {
    success: true,
    name,
    tab_id: tab.id,
    url: tab.url,
    title: tab.title || null,
    cookie_store_id: tab.cookieStoreId || null,
  };
  console.log(`DSX:${tag} resolve-tab-name result:`, result);
  await postAck(port, {
    __ack: "resolve-tab-name", batch_id: batchId, result,
  });
}

// Free names when their tabs close.  Called for any tab close, not
// just ones we're tracking, so it's a cheap O(1) lookup for
// untracked tabs (both maps miss → no-op).
browser.tabs.onRemoved.addListener((tabId) => {
  const name = _tabIdsToName.get(tabId);
  if (name != null) {
    _tabNames.delete(name);
    _tabIdsToName.delete(tabId);
  }
});

// bind-composer runs in the CONTENT SCRIPT (this handler just
// forwards).  Same pattern as attach/type/enter: pick the target
// tab, sendMessage, ack the result.

async function handleBindComposer(data, port) {
  const batchId = data.batch_id;
  const opts = data.opts || {};
  const tag = `[${port}]`;

  const tab = await _targetTab(data);
  if (!tab) {
    await postAck(port, {
      __ack: "bind-composer", batch_id: batchId,
      result: { success: false, reason: "target tab unavailable" },
    });
    return;
  }

  let result;
  try {
    result = await browser.tabs.sendMessage(tab.id, {
      type: "DSX_BIND_COMPOSER", opts,
    });
    if (!result) {
      result = { success: false,
                 reason: "no response from content script" };
    }
  } catch (err) {
    result = { success: false,
               reason: `sendMessage threw: ${err.message}` };
  }

  console.log(`DSX:${tag} bind-composer result:`, result);
  await postAck(port, {
    __ack: "bind-composer", batch_id: batchId, result,
  });
}

async function handleProbeComposer(data, port) {
  const batchId = data.batch_id;
  const opts = data.opts || {};
  const tag = `[${port}]`;

  const tab = await _targetTab(data);
  if (!tab) {
    await postAck(port, {
      __ack: "probe-composer", batch_id: batchId,
      result: { success: false, reason: "target tab unavailable" },
    });
    return;
  }

  let result;
  try {
    result = await browser.tabs.sendMessage(tab.id, {
      type: "DSX_PROBE_COMPOSER", opts,
    });
    if (!result) {
      result = { success: false,
                 reason: "no response from content script" };
    }
  } catch (err) {
    result = { success: false,
               reason: `sendMessage threw: ${err.message}` };
  }

  await postAck(port, {
    __ack: "probe-composer", batch_id: batchId, result,
  });
}