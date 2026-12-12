// =====================================================================
// bg-contextmenu-image.js — image context-menu helpers for DeepSeek
// =====================================================================
//
// Image-action registry.  The KEY of each entry is the
// llm_scripts/<name>.py module name — there is no separate
// `nativeScript` field.  The click dispatcher in bg-contextmenu.js
// strips "deeppeek-" from the menu ID to recover this key and uses it
// as both the action lookup and the native-host action name.
//
// `defaultPrompt` / `questionPrompts` are consumed only by the
// caption/comfy scripts' GUI pre-select logic (see the Python side);
// they are not sent as the "action" field.

const CONTEXT_MENU_IMAGE_ACTIONS = {
  "caption_image": {
    title: "Caption image",
    contexts: ["image"],
    defaultPrompt: "",
    questionPrompts: [],
  },
  "caption_and_translate_image": {
    title: "Caption + translate",
    contexts: ["image"],
    defaultPrompt: "",
    questionPrompts: [],
  },
  "translate": {
    title: "Translate",
    contexts: ["image"],
    defaultPrompt: "",
    questionPrompts: [],
  },
  "comfy_image": {
    title: "ComfyUI img2img…",
    contexts: ["image"],
    defaultPrompt: "",
    questionPrompts: [],
  },
};

function _guessDownloadFilename(imageUrl) {
  let ext = ".img";
  let stem = "image";
  try {
    const parsed = new URL(imageUrl);
    const rawName = (parsed.pathname.split("/").pop() || "").trim();
    if (rawName) {
      const dotIdx = rawName.lastIndexOf(".");
      if (dotIdx > 0) {
        stem = rawName.slice(0, dotIdx).replace(/[^a-zA-Z0-9_-]/g, "_") || "image";
        const candidateExt = rawName.slice(dotIdx).toLowerCase();
        if ([".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"].includes(candidateExt)) {
          ext = candidateExt;
        }
      } else {
        stem = rawName.replace(/[^a-zA-Z0-9_-]/g, "_") || "image";
      }
    }
  } catch (_) {}
  const nonce = `${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
  return `deeppeek_staging/${stem}_${nonce}${ext}`;
}

function _waitForDownloadComplete(downloadId, timeoutMs = 30000) {
  return new Promise((resolve, reject) => {
    let settled = false;
    const timer = setTimeout(() => {
      cleanup();
      if (!settled) {
        settled = true;
        reject(new Error(`Download ${downloadId} timed out after ${timeoutMs}ms`));
      }
    }, timeoutMs);

    const onChanged = (delta) => {
      if (!delta || delta.id !== downloadId) return;
      if (delta.state && delta.state.current === "complete") {
        cleanup();
        if (!settled) {
          settled = true;
          resolve();
        }
      } else if (delta.state && delta.state.current === "interrupted") {
        cleanup();
        if (!settled) {
          settled = true;
          reject(new Error(`Download interrupted: ${(delta.error && delta.error.current) || "unknown"}`));
        }
      } else if (delta.error && delta.error.current) {
        cleanup();
        if (!settled) {
          settled = true;
          reject(new Error(`Download error: ${delta.error.current}`));
        }
      }
    };

    const cleanup = () => {
      clearTimeout(timer);
      try {
        browser.downloads.onChanged.removeListener(onChanged);
      } catch (_) {}
    };

    browser.downloads.onChanged.addListener(onChanged);

    browser.downloads.search({ id: downloadId }).then((items) => {
      if (settled) return;
      const item = Array.isArray(items) && items[0];
      if (!item) return;
      if (item.state === "complete") {
        cleanup();
        settled = true;
        resolve();
      } else if (item.state === "interrupted") {
        cleanup();
        settled = true;
        reject(new Error(`Download interrupted: ${item.error || "unknown"}`));
      }
    }).catch(() => {});
  });
}

async function _downloadImageViaBrowser(imageUrl) {
  if (!imageUrl || !browser.downloads || typeof browser.downloads.download !== "function") {
    return { downloadId: null, downloadPath: null, downloadFilename: null };
  }

  const filename = _guessDownloadFilename(imageUrl);
  try {
    const downloadId = await browser.downloads.download({
      url: imageUrl,
      filename,
      conflictAction: "uniquify",
      saveAs: false,
    });
    await _waitForDownloadComplete(downloadId);
    const items = await browser.downloads.search({ id: downloadId });
    const item = Array.isArray(items) && items[0] ? items[0] : null;
    return {
      downloadId,
      downloadPath: (item && item.filename) || null,
      downloadFilename: filename,
    };
  } catch (err) {
    console.warn("[DSX:ctx-img] browser.downloads failed, falling back to host/URL:", err);
    return { downloadId: null, downloadPath: null, downloadFilename: null };
  }
}

async function _eraseDownloadHistoryEntry(downloadId) {
  if (downloadId == null || !browser.downloads || typeof browser.downloads.erase !== "function") {
    return;
  }
  try {
    await browser.downloads.erase({ id: downloadId });
  } catch (_) {}
}

async function _fetchImageBytesFallback(imageUrl) {
  if (!imageUrl || typeof fetch !== "function") return {};
  try {
    const resp = await fetch(imageUrl, { credentials: "include" });
    if (!resp.ok) return {};
    const blob = await resp.blob();
    const bytes = new Uint8Array(await blob.arrayBuffer());
    if (!bytes.length) return {};
    let bin = "";
    for (let i = 0; i < bytes.length; i += 0x8000) {
      bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
    }
    return { imageBase64: btoa(bin), imageMime: blob.type || "image/jpeg" };
  } catch (_) {
    return {};
  }
}

async function handleImageContextMenuClick(info, tab, action, actionId, t0, deps) {
  const { _toastInPage, _tryNativeHost } = deps;
  const tabId = (tab && tab.id != null) ? tab.id : null;
  const imageUrl = info.srcUrl || "";
  const pageUrl = info.pageUrl || (tab && tab.url) || "";

  if (!imageUrl) {
    console.warn(`[DSX:ctx-img] ${actionId}: missing image srcUrl, skipping`);
    return;
  }

  console.log(
    `[DSX:ctx-img] ${actionId}: start (image=${imageUrl}, tab=${tabId ?? "?"})`,
  );

  if (tabId != null) {
    _toastInPage(
      tabId,
      `DeepSeek: ${action.title}…`,
      false,
    );
  }

  const { downloadId, downloadPath, downloadFilename } = await _downloadImageViaBrowser(imageUrl);
  const fetched = downloadPath ? {} : await _fetchImageBytesFallback(imageUrl);

  try {
    await _tryNativeHost(action, actionId, imageUrl, tabId, t0, {
      imageUrl,
      pageUrl,
      downloadPath,
      downloadFilename,
      ...fetched,
    });
  } finally {
    await _eraseDownloadHistoryEntry(downloadId);
  }
}
