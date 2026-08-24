const BRIDGE_BASE = "http://127.0.0.1:17891";
const EXTENSION_VERSION = chrome.runtime.getManifest().version;

async function getSettings() {
  const stored = await chrome.storage.local.get({
    enabled: true,
    token: "",
    lastStatus: null,
  });
  return stored;
}

async function bridgeFetch(path, options = {}) {
  const { token } = await getSettings();
  const headers = new Headers(options.headers || {});
  if (token) headers.set("X-WallerPapper-Token", token);
  headers.set("X-WallerPapper-Extension-Version", EXTENSION_VERSION);
  const response = await fetch(`${BRIDGE_BASE}${path}`, {
    ...options,
    headers,
    cache: "no-store",
  });
  const body = await response.json().catch(() => ({}));
  return { response, body };
}

async function updateStatus(extra = {}) {
  const current = (await chrome.storage.local.get({ lastStatus: {} })).lastStatus || {};
  const next = { ...current, ...extra, updatedAt: new Date().toISOString() };
  await chrome.storage.local.set({ lastStatus: next });
  return next;
}

async function sendHeartbeat(pageUrl = "") {
  const { enabled, token } = await getSettings();
  if (!enabled || !token) return { ok: false, error: "not_configured" };
  try {
    const { response, body } = await bridgeFetch("/heartbeat", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-WallerPapper-Page-Url": pageUrl,
      },
      body: "{}",
    });
    if (!response.ok || !body.ok) throw new Error(body.error || `HTTP ${response.status}`);
    await updateStatus({ connected: true, lastHeartbeat: new Date().toISOString(), error: "" });
    return { ok: true };
  } catch (error) {
    await updateStatus({ connected: false, error: String(error) });
    return { ok: false, error: String(error) };
  }
}

async function saveCapture(payload) {
  const { enabled, token } = await getSettings();
  if (!enabled) return { ok: false, error: "autosave disabled in extension" };
  if (!token) return { ok: false, error: "pairing token not configured" };

  const dataUrl = String(payload?.dataUrl || "");
  const comma = dataUrl.indexOf(",");
  if (!dataUrl.startsWith("data:image/") || comma < 0) {
    return { ok: false, error: "invalid image payload" };
  }
  let bytes;
  try {
    const binary = atob(dataUrl.slice(comma + 1));
    bytes = new Uint8Array(binary.length);
    for (let index = 0; index < binary.length; index += 1) {
      bytes[index] = binary.charCodeAt(index);
    }
  } catch (error) {
    return { ok: false, error: `invalid base64 payload: ${error}` };
  }

  try {
    const headers = {
      "Content-Type": payload.mimeType || "application/octet-stream",
      "X-WallerPapper-Page-Url": payload.pageUrl || "",
    };
    if (payload.fileId) headers["X-WallerPapper-File-Id"] = payload.fileId;
    if (payload.sourceUrl) headers["X-WallerPapper-Source-Url"] = payload.sourceUrl;

    const { response, body } = await bridgeFetch("/image", {
      method: "POST",
      headers,
      body: bytes,
    });
    if (!response.ok || !body.ok) {
      throw new Error(body.error || `HTTP ${response.status}`);
    }
    await updateStatus({
      connected: true,
      lastSave: new Date().toISOString(),
      lastSavedPath: body.saved_path || "",
      lastSizeBytes: body.size_bytes || 0,
      lastDimensions: body.width && body.height ? `${body.width}×${body.height}` : "",
      lastDuplicate: Boolean(body.already_saved),
      error: "",
    });
    return { ok: true, savedPath: body.saved_path, duplicate: body.already_saved };
  } catch (error) {
    await updateStatus({ connected: false, error: String(error) });
    return { ok: false, error: String(error) };
  }
}

async function testConnection() {
  try {
    const healthResponse = await fetch(`${BRIDGE_BASE}/health`, { cache: "no-store" });
    const health = await healthResponse.json().catch(() => ({}));
    if (!healthResponse.ok || !health.ok) throw new Error("bridge health check failed");

    const { token } = await getSettings();
    if (!token) {
      await updateStatus({ connected: true, authenticated: false, error: "pairing token required" });
      return { ok: true, authenticated: false, health };
    }
    const { response, body } = await bridgeFetch("/status");
    if (!response.ok || !body.ok) {
      await updateStatus({ connected: true, authenticated: false, error: body.error || `HTTP ${response.status}` });
      return { ok: false, authenticated: false, error: body.error || `HTTP ${response.status}` };
    }
    await updateStatus({ connected: true, authenticated: true, error: "" });
    return { ok: true, authenticated: true, status: body };
  } catch (error) {
    await updateStatus({ connected: false, authenticated: false, error: String(error) });
    return { ok: false, authenticated: false, error: String(error) };
  }
}

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (message?.type === "capture-image") {
    saveCapture(message.payload).then(sendResponse);
    return true;
  }
  if (message?.type === "page-heartbeat") {
    sendHeartbeat(message.payload?.pageUrl || "").then(sendResponse);
    return true;
  }
  if (message?.type === "test-connection") {
    testConnection().then(sendResponse);
    return true;
  }
  if (message?.type === "get-status") {
    getSettings().then(sendResponse);
    return true;
  }
  if (message?.type === "save-settings") {
    const token = String(message.payload?.token || "").trim();
    const enabled = Boolean(message.payload?.enabled);
    chrome.storage.local.set({ token, enabled }).then(async () => {
      const result = await testConnection();
      sendResponse(result);
    });
    return true;
  }
});

chrome.runtime.onInstalled.addListener(() => {
  chrome.storage.local.set({ enabled: true });
});
