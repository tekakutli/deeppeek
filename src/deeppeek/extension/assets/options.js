// Options page for the right-click DeepSeek submenu.  Writes to
// browser.storage.local; bg-contextmenu.js reads from there on
// every click, so no extension reload is needed after Save.

const DEFAULT_URL = "http://127.0.0.1:6006/v1/chat/completions";

const DEFAULTS = {
  llmUrl: DEFAULT_URL,
  llmModel: "",
  llmApiKey: "",
  llmTimeoutMs: 120000,
};

function _setStatus(text, ok) {
  const s = document.getElementById("status");
  s.textContent = text;
  s.style.color = ok ? "#188038" : "#c5221f";
}

async function load() {
  const cfg = await browser.storage.local.get(Object.keys(DEFAULTS));
  document.getElementById("llmUrl").value =
    cfg.llmUrl || DEFAULTS.llmUrl;
  document.getElementById("llmModel").value =
    cfg.llmModel || DEFAULTS.llmModel;
  document.getElementById("llmApiKey").value =
    cfg.llmApiKey || DEFAULTS.llmApiKey;
  document.getElementById("llmTimeoutMs").value =
    Number(cfg.llmTimeoutMs) || DEFAULTS.llmTimeoutMs;
}

// Derive the /v1/models URL from the configured chat-completions
// URL.  "/v1/chat/completions" → "/v1/models"; also tolerates
// "/chat/completions" and a trailing slash.
function _deriveModelsUrl(chatUrl) {
  try {
    const u = new URL(chatUrl);
    let path = u.pathname.replace(/\/chat\/completions\/?$/, "");
    if (!/\/models\/?$/.test(path)) {
      path = path.replace(/\/$/, "") + "/models";
    }
    u.pathname = path;
    return u.toString();
  } catch {
    return null;
  }
}

async function fetchModels() {
  const btn = document.getElementById("fetchModelsBtn");
  const input = document.getElementById("llmModel");
  const url = document.getElementById("llmUrl").value.trim();
  if (!url) {
    _setStatus("URL is required first.", false);
    return;
  }
  const modelsUrl = _deriveModelsUrl(url);
  if (!modelsUrl) {
    _setStatus(`Could not parse URL ${JSON.stringify(url)}.`, false);
    return;
  }

  btn.disabled = true;
  btn.textContent = "…";
  try {
    const res = await fetch(modelsUrl);
    if (!res.ok) {
      throw new Error(`HTTP ${res.status} from ${modelsUrl}`);
    }
    const data = await res.json();
    const ids = (data?.data || [])
      .map(m => m && m.id)
      .filter(Boolean);

    const dl = document.getElementById("llmModelOptions");
    dl.innerHTML = "";
    for (const id of ids) {
      const opt = document.createElement("option");
      opt.value = id;
      dl.appendChild(opt);
    }

    if (ids.length === 1 && !input.value) {
      // Convenience: single-model llama-swap configs usually want
      // the only model auto-filled.
      input.value = ids[0];
    }

    _setStatus(
      `Found ${ids.length} model${ids.length === 1 ? "" : "s"} — ` +
      `click the field to pick one.`, true);
  } catch (err) {
    _setStatus(
      `Cannot list models from ${modelsUrl}: ${err.message || err}`,
      false);
  } finally {
    btn.disabled = false;
    btn.textContent = "Fetch";
  }
}

async function save(evt) {
  evt.preventDefault();

  const url = document.getElementById("llmUrl").value.trim();
  const model = document.getElementById("llmModel").value.trim();
  const apiKey = document.getElementById("llmApiKey").value.trim();
  const timeout = parseInt(
    document.getElementById("llmTimeoutMs").value, 10) || 120000;

  if (!url) {
    _setStatus("URL is required.", false);
    return;
  }
  if (!model) {
    _setStatus(
      "Model name is required — llama-swap needs it to route.  " +
      "Click Fetch to list available models, pick one, then Save.",
      false);
    return;
  }

  await browser.storage.local.set({
    llmUrl: url,
    llmModel: model,
    llmApiKey: apiKey,
    llmTimeoutMs: timeout,
  });

  _setStatus("Saved.", true);
  setTimeout(() => {
    const s = document.getElementById("status");
    if (s.textContent === "Saved.") s.textContent = "";
  }, 2000);
}

document.addEventListener("DOMContentLoaded", () => {
  load();
  document.getElementById("config-form")
    .addEventListener("submit", save);
  document.getElementById("fetchModelsBtn")
    .addEventListener("click", fetchModels);
  document.getElementById("testNativeBtn")
    .addEventListener("click", testNativeHost);
});

async function testNativeHost() {
  try {
    const resp = await browser.runtime.sendNativeMessage(
      "deeppeek_llm", { action: "__ping__" });
    if (resp && resp.success && resp.pong) {
      _setStatus(
        "Native host OK — right-click actions run the real " +
        "llm_scripts pipeline.", true);
    } else {
      _setStatus(`Native host responded unexpectedly: ${JSON.stringify(resp)}`,
                 false);
    }
  } catch (err) {
    _setStatus(
      `Native host not installed (${err.message || err}).  Run ` +
      "`python -m deeppeek.extension.native.install` once, then " +
      "reload the extension.", false);
  }
}
