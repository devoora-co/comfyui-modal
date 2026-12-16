import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";

const MODAL_PREFIX = "/comfymodal";
const STORAGE_KEY_ENABLED = "comfymodal_enabled";

let _originalFetchApi = null;

function isModalEnabled() {
  if (typeof window._comfyModalEnabled === "boolean") return window._comfyModalEnabled;
  try {
    const saved = localStorage.getItem(STORAGE_KEY_ENABLED);
    if (saved !== null) return saved === "true";
  } catch {}
  return true;
}

// Apply the saved Local/Cloud choice before any prompt can be sent (the
// settings sidebar may not have been opened yet after a ComfyUI restart).
window._comfyModalEnabled = isModalEnabled();

function log(...args) {
  console.log("[comfyui-modal]", ...args);
}

function setJobMessage(message) {
  api.dispatchEvent(new CustomEvent("comfymodal.status", { detail: { message } }));
}

// The server rejects a prompt whose models are neither on this machine nor on
// Modal. When the workflow itself says where to get them, offer to download
// them straight to the Modal volume and queue the prompt again.
async function offerMissingModelDownload(resp, options) {
  if (resp.status !== 400) return resp;
  let data;
  try {
    data = await resp.clone().json();
  } catch {
    return resp;
  }
  const items = data?.modal_missing_models;
  if (!Array.isArray(items) || items.length === 0) return resp;

  const list = items.map((i) => `  ${i.save_path}/${i.filename}`).join("\n");
  const ok = window.confirm(
    `This workflow needs ${items.length} model(s) that are not on Modal yet:\n\n${list}\n\n` +
      "Download them to your Modal volume and run the workflow?",
  );
  if (!ok) return resp;

  setJobMessage(`Downloading ${items.length} model(s) to Modal...`);
  try {
    const dl = await _originalFetchApi(`${MODAL_PREFIX}/models/batch-install`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ items }),
    });
    const result = await dl.json().catch(() => ({}));
    const failures = Array.isArray(result.results)
      ? result.results.filter((r) => r && r.status === "error")
      : [];
    if (!dl.ok || result.status !== "ok" || failures.length > 0) {
      const message = failures.length
        ? failures.map((r) => r.message || "download failed").join("; ")
        : (result.message || dl.status);
      window.alert(`Model download failed: ${message}`);
      return resp;
    }
  } catch (e) {
    window.alert(`Model download failed: ${e.message}`);
    return resp;
  } finally {
    setJobMessage("");
  }
  log("Missing models downloaded; queueing the prompt again");
  return _originalFetchApi(`${MODAL_PREFIX}/prompt`, options);
}

app.registerExtension({
  name: "comfyui.modal",

  async setup() {
    log("Extension loaded. Patching fetchApi...");

    _originalFetchApi = api.fetchApi.bind(api);
    api.fetchApi = async function (route, options = {}) {
      const method = String(options.method || "GET").toUpperCase();
      const routePath = typeof route === "string" ? route.split("?")[0] : "";
      const jobCancel = routePath.match(/\/jobs\/([^/]+)\/cancel$/);
      const isInterrupt = method === "POST" && (routePath === "/interrupt" || routePath === "interrupt");

      if (isModalEnabled() && (jobCancel || isInterrupt)) {
        let promptId = jobCancel ? decodeURIComponent(jobCancel[1]) : null;
        if (!promptId && isInterrupt && options.body) {
          try {
            const body = typeof options.body === "string" ? JSON.parse(options.body) : options.body;
            promptId = body?.prompt_id || null;
          } catch {}
        }
        if (promptId) {
          try {
            await _originalFetchApi(`${MODAL_PREFIX}/cancel/${encodeURIComponent(promptId)}`, { method: "DELETE" });
          } catch (e) {
            log("Cancel request failed:", e);
          }
        }
      }

      const isPromptPost =
        method === "POST" &&
        (route === "/prompt" || route === "prompt");

      if (isPromptPost) {
        if (!isModalEnabled()) {
          return _originalFetchApi(route, options);
        }
        log("Intercepted /prompt POST -> routing to Modal GPU");
        const resp = await _originalFetchApi(`${MODAL_PREFIX}/prompt`, options);
        return offerMissingModelDownload(resp, options);
      }

      if (
        options.method === "POST" &&
        (route === "/model/install" || route === "model/install")
      ) {
        log("Intercepted model/install -> routing to Modal Volume download");
        return _originalFetchApi(`${MODAL_PREFIX}/model/install`, options);
      }

      return _originalFetchApi(route, options);
    };

    log("fetchApi patched. All /prompt POST requests -> Modal GPU.");
  },
});
