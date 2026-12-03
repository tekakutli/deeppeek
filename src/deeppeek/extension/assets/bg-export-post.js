// Background handler for forwarding page/content export POSTs
// outside the host page's Content-Security-Policy (connect-src).
(function () {
  "use strict";

  const api = typeof browser !== "undefined" ? browser : chrome;

  api.runtime.onMessage.addListener((msg) => {
    if (!msg || msg.type !== "DSX_EXPORT_POST") return;
    const url = msg.url;
    if (typeof url !== "string" || !url) {
      return Promise.resolve({ ok: false, error: "missing url" });
    }
    const body = typeof msg.body === "string"
      ? msg.body
      : JSON.stringify(msg.payload || {});

    return fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body,
    })
      .then(async (resp) => ({
        ok: resp.ok,
        status: resp.status,
        text: await resp.text().catch(() => ""),
      }))
      .catch((err) => ({
        ok: false,
        error: err && err.message ? err.message : String(err),
      }));
  });
})();
