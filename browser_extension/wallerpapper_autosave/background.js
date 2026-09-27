const BRIDGE_BASE = "http://127.0.0.1:43127/v1";
const BRIDGE_PROTOCOL_HEADERS = Object.freeze({ "X-WallerPaper-Protocol": "1" });
const EXTENSION_VERSION = chrome.runtime.getManifest().version;
const autoDispatchInFlight = new Set();

async function getSettings() {
  return chrome.storage.local.get({
    enabled: true,
    lastStatus: null,
  });
}

async function bridgeFetch(path, options = {}) {
  const headers = new Headers(options.headers || {});
  for (const [name, value] of Object.entries(BRIDGE_PROTOCOL_HEADERS)) headers.set(name, value);
  headers.set("X-WallerPaper-Extension-Version", EXTENSION_VERSION);
  const response = await fetch(`${BRIDGE_BASE}${path}`, {
    ...options,
    headers,
    cache: "no-store",
  });
  const text = await response.text();
  let body = null;
  if (text) {
    try { body = JSON.parse(text); }
    catch { body = text; }
  }
  return { response, body };
}

async function updateStatus(extra = {}) {
  const current = (await chrome.storage.local.get({ lastStatus: {} })).lastStatus || {};
  const next = { ...current, ...extra, updatedAt: new Date().toISOString() };
  await chrome.storage.local.set({ lastStatus: next });
  return next;
}

async function sendHeartbeat(pageUrl = "") {
  const { enabled } = await getSettings();
  if (!enabled) return { ok: false, error: "autosave_disabled" };
  try {
    const { response, body } = await bridgeFetch("/heartbeat", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-WallerPaper-Page-Url": pageUrl,
      },
      body: "{}",
    });
    if (!response.ok || !body?.ok) throw new Error(body?.error || `HTTP ${response.status}`);
    await updateStatus({ connected: true, lastHeartbeat: new Date().toISOString(), error: "" });
    return { ok: true };
  } catch (error) {
    await updateStatus({ connected: false, error: String(error) });
    return { ok: false, error: String(error) };
  }
}

async function saveCapture(payload) {
  const { enabled } = await getSettings();
  if (!enabled) return { ok: false, error: "autosave disabled in extension" };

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
      "X-WallerPaper-Page-Url": payload.pageUrl || "",
    };
    if (payload.fileId) headers["X-WallerPaper-File-Id"] = payload.fileId;
    if (payload.sourceUrl) headers["X-WallerPaper-Source-Url"] = payload.sourceUrl;
    if (payload.jobId) headers["X-WallerPaper-Job-Id"] = payload.jobId;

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
    const capturedJobId = String(payload?.jobId || "").trim();
    if (capturedJobId) {
      const stored = await chrome.storage.local.get({ activeGenerationAttempt: null });
      if (stored.activeGenerationAttempt?.jobId === capturedJobId) {
        await chrome.storage.local.remove("activeGenerationAttempt");
      }
    }
    return { ok: true, savedPath: body.saved_path, duplicate: body.already_saved };
  } catch (error) {
    await updateStatus({ connected: false, error: String(error) });
    return { ok: false, error: String(error) };
  }
}

async function jobBridgeFetch(path, options = {}) {
  return bridgeFetch(path, options);
}

async function testGenerationBridge() {
  try {
    const response = await fetch(`${BRIDGE_BASE}/health`, { cache: "no-store" });
    const body = await response.json().catch(() => ({}));
    if (!response.ok || body?.protocolVersion !== 1) {
      throw new Error(`WallerPaper bridge health failed: HTTP ${response.status}`);
    }
    await updateStatus({
      jobBridgeConnected: true,
      jobBridgeProtocolVersion: body.protocolVersion,
      jobBridgePort: body.port,
      jobBridgeError: "",
    });
    return { ok: true, health: body };
  } catch (error) {
    await updateStatus({ jobBridgeConnected: false, jobBridgeError: String(error) });
    return { ok: false, error: String(error) };
  }
}

async function claimGenerationJob(jobId = "") {
  const id = String(jobId || "").trim();
  const endpoint = id ? `/jobs/${encodeURIComponent(id)}/claim` : "/jobs/claim";
  try {
    const { response, body } = await jobBridgeFetch(endpoint, { method: "POST" });
    if (response.status === 204) return { ok: true, claim: null };
    if (!response.ok || !body || typeof body !== "object") {
      throw new Error(typeof body === "string" ? body : `HTTP ${response.status}`);
    }
    await updateStatus({
      jobBridgeConnected: true,
      lastClaimedJobId: body.job?.id || "",
      lastClaimedAt: new Date().toISOString(),
      jobBridgeError: "",
    });
    return { ok: true, claim: body };
  } catch (error) {
    await updateStatus({ jobBridgeConnected: false, jobBridgeError: String(error) });
    return { ok: false, error: String(error) };
  }
}

async function markGenerationJobSubmitted(jobId) {
  const id = String(jobId || "").trim();
  if (!id) return { ok: false, error: "job id is required" };
  try {
    const { response, body } = await jobBridgeFetch(`/jobs/${encodeURIComponent(id)}/submitted`, { method: "POST" });
    if (!response.ok) throw new Error(typeof body === "string" ? body : `HTTP ${response.status}`);
    await updateStatus({
      jobBridgeConnected: true,
      lastSubmittedJobId: id,
      lastSubmittedAt: new Date().toISOString(),
      jobBridgeError: "",
    });
    return { ok: true, dispatch: body };
  } catch (error) {
    await updateStatus({ jobBridgeError: String(error) });
    return { ok: false, error: String(error) };
  }
}

async function failGenerationJob(jobId, errorMessage) {
  const id = String(jobId || "").trim();
  if (!id) return { ok: false, error: "job id is required" };
  const error = String(errorMessage || "extension dispatch failed").slice(0, 1000);
  try {
    const { response, body } = await jobBridgeFetch(`/jobs/${encodeURIComponent(id)}/failed`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ error }),
    });
    if (!response.ok) throw new Error(typeof body === "string" ? body : `HTTP ${response.status}`);
    await updateStatus({
      jobBridgeConnected: true,
      lastFailedJobId: id,
      jobBridgeError: error,
    });
    return { ok: true, dispatch: body };
  } catch (requestError) {
    await updateStatus({ jobBridgeError: String(requestError) });
    return { ok: false, error: String(requestError) };
  }
}

async function reportGenerationFailure(payload) {
  const id = String(payload?.jobId || "").trim();
  const itemIndex = Number(payload?.itemIndex);
  const attempt = Number(payload?.attempt);
  const kind = String(payload?.kind || "unknown").trim().slice(0, 64);
  const message = String(payload?.message || "generation attempt failed").trim().slice(0, 1000);
  if (!id || !Number.isInteger(itemIndex) || itemIndex < 1 || !Number.isInteger(attempt) || attempt < 1) {
    return { ok: false, error: "invalid generation failure identity" };
  }
  try {
    const { response, body } = await jobBridgeFetch(`/jobs/${encodeURIComponent(id)}/failure`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ kind, message, itemIndex, attempt }),
    });
    if (!response.ok || !body || typeof body !== "object") {
      const text = typeof body === "string" ? body : `HTTP ${response.status}`;
      if (response.status === 409 && /stale|terminal|no longer waiting|already/i.test(text)) {
        await chrome.storage.local.remove(["pendingDispatchAck", "activeGenerationAttempt"]);
        return { ok: true, stale: true };
      }
      throw new Error(text);
    }
    await chrome.storage.local.remove(["pendingDispatchAck", "activeGenerationAttempt"]);
    await updateStatus({
      jobBridgeConnected: true,
      lastRecoveryJobId: id,
      lastRecoveryAction: body.action || "",
      lastRecoveryAttempt: body.recovery?.attempt || attempt,
      lastRecoveryFailureKind: kind,
      lastRecoveryFailureMessage: message,
      lastAutoDispatchState: body.action === "RETRY" ? "RETRY_WAIT" : "FAILED_FINAL",
      jobBridgeError: body.action === "RETRY" ? "" : message,
    });
    return { ok: true, outcome: body };
  } catch (error) {
    await updateStatus({ jobBridgeError: String(error) });
    return { ok: false, error: String(error) };
  }
}

async function armGenerationMonitor(tabId, attemptState) {
  if (!Number.isInteger(tabId) || !attemptState?.jobId) return { ok: false, error: "invalid generation monitor state" };
  try {
    const result = await chrome.tabs.sendMessage(tabId, {
      type: "monitor-generation-attempt",
      payload: {
        jobId: attemptState.jobId,
        itemIndex: attemptState.itemIndex,
        attempt: attemptState.attempt,
      },
    });
    return result?.ok ? result : { ok: false, error: result?.error || "content monitor did not start" };
  } catch (error) {
    return { ok: false, error: String(error) };
  }
}

async function autoDispatchGenerationJob(jobId, tabId) {
  const id = String(jobId || "").trim();
  if (!id || !Number.isInteger(tabId) || autoDispatchInFlight.has(id)) return;
  const { enabled } = await getSettings();
  if (!enabled) return;

  autoDispatchInFlight.add(id);
  let attemptState = null;
  try {
    const stored = await chrome.storage.local.get({ pendingDispatchAck: null });
    const pendingAck = stored.pendingDispatchAck;
    if (pendingAck?.jobId === id) {
      attemptState = {
        jobId: id,
        tabId,
        itemIndex: Number(pendingAck.itemIndex),
        attempt: Number(pendingAck.attempt),
      };
      const ack = await markGenerationJobSubmitted(id);
      if (ack.ok) {
        await chrome.storage.local.remove("pendingDispatchAck");
        await chrome.storage.local.set({ activeGenerationAttempt: attemptState });
        const monitor = await armGenerationMonitor(tabId, attemptState);
        if (!monitor.ok) {
          await reportGenerationFailure({
            ...attemptState,
            kind: "page_unavailable",
            message: monitor.error || "ChatGPT page became unavailable while recovering submission acknowledgement",
          });
          return;
        }
        await updateStatus({
          lastAutoDispatchJobId: id,
          lastAutoDispatchState: "SUBMITTED_RECOVERED",
          lastAutoDispatchAttempt: attemptState.attempt,
          jobBridgeError: "",
        });
      }
      return;
    }

    const claimed = await claimGenerationJob(id);
    if (!claimed.ok || !claimed.claim) return;
    if (claimed.claim.job?.id !== id) {
      await updateStatus({ jobBridgeError: `targeted claim returned unexpected job ${claimed.claim.job?.id || "unknown"}` });
      return;
    }

    const recovery = claimed.claim.recovery;
    const iteration = Number(recovery?.itemIndex || Number(claimed.claim.job?.completedCount || 0) + 1);
    const attempt = Number(recovery?.attempt || 1);
    attemptState = { jobId: id, tabId, itemIndex: iteration, attempt };

    const result = await chrome.tabs.sendMessage(tabId, {
      type: "submit-generation-job",
      payload: {
        jobId: id,
        prompt: claimed.claim.job.prompt,
        iteration,
        attempt,
      },
    });

    if (!result?.ok) {
      const message = result?.error || "ChatGPT content script did not submit the prompt";
      if (result?.retryable === false) {
        await failGenerationJob(id, message);
      } else {
        await reportGenerationFailure({
          jobId: id,
          itemIndex: iteration,
          attempt,
          kind: "submission_failed",
          message,
        });
      }
      return;
    }

    await chrome.storage.local.set({
      pendingDispatchAck: {
        jobId: id,
        tabId,
        itemIndex: iteration,
        attempt,
        method: result.method || (result.alreadySubmitted ? "recovered" : "unknown"),
        submittedAt: new Date().toISOString(),
      },
    });

    const ack = await markGenerationJobSubmitted(id);
    if (ack.ok) {
      await chrome.storage.local.remove("pendingDispatchAck");
      await chrome.storage.local.set({ activeGenerationAttempt: attemptState });
      const monitor = await armGenerationMonitor(tabId, attemptState);
      if (!monitor.ok) {
        await reportGenerationFailure({
          ...attemptState,
          kind: "page_unavailable",
          message: monitor.error || "ChatGPT page became unavailable after prompt submission",
        });
        return;
      }
      await updateStatus({
        lastAutoDispatchJobId: id,
        lastAutoDispatchState: result.alreadySubmitted ? "SUBMITTED_RECOVERED" : "SUBMITTED",
        lastAutoDispatchAttempt: attempt,
        lastAutoDispatchMethod: result.method || (result.alreadySubmitted ? "recovered" : "unknown"),
        lastAutoDispatchAt: new Date().toISOString(),
        jobBridgeError: "",
      });
    } else {
      await updateStatus({
        lastAutoDispatchJobId: id,
        lastAutoDispatchState: "ACK_PENDING",
        jobBridgeError: ack.error || "desktop acknowledgement failed",
      });
    }
  } catch (error) {
    const message = String(error);
    if (attemptState) {
      const kind = /Receiving end does not exist|Could not establish connection|No tab with id/i.test(message)
        ? "page_unavailable"
        : "transient_error";
      await reportGenerationFailure({ ...attemptState, kind, message });
    } else {
      await updateStatus({
        lastAutoDispatchJobId: id,
        lastAutoDispatchState: "RETRY_PENDING",
        jobBridgeError: message,
      });
    }
  } finally {
    autoDispatchInFlight.delete(id);
  }
}

async function recoverPendingDispatchAckForTab(tabId) {
  if (!Number.isInteger(tabId)) return;
  const stored = await chrome.storage.local.get({ pendingDispatchAck: null });
  const pendingAck = stored.pendingDispatchAck;
  if (!pendingAck?.jobId || pendingAck.tabId !== tabId) return;
  await autoDispatchGenerationJob(pendingAck.jobId, tabId);
}

async function recoverActiveGenerationMonitorForTab(tabId, jobId) {
  if (!Number.isInteger(tabId)) return;
  const id = String(jobId || "").trim();
  const stored = await chrome.storage.local.get({ activeGenerationAttempt: null });
  const active = stored.activeGenerationAttempt;
  if (!active?.jobId || active.tabId !== tabId || (id && active.jobId !== id)) return;
  const monitor = await armGenerationMonitor(tabId, active);
  if (!monitor.ok) {
    await reportGenerationFailure({
      ...active,
      kind: "page_unavailable",
      message: monitor.error || "ChatGPT page monitor could not be restored",
    });
  }
}

async function testConnection() {
  try {
    const { response: healthResponse, body: health } = await bridgeFetch("/health");
    if (!healthResponse.ok || health?.protocolVersion !== 1 || health?.imageAutosave !== true) {
      throw new Error(`WallerPaper bridge health failed: HTTP ${healthResponse.status}`);
    }
    const { response, body } = await bridgeFetch("/status");
    if (!response.ok || !body?.ok) throw new Error(body?.error || `HTTP ${response.status}`);
    await updateStatus({
      connected: true,
      authenticated: true,
      jobBridgeConnected: true,
      jobBridgeProtocolVersion: health.protocolVersion,
      jobBridgePort: health.port,
      jobBridgeError: "",
      error: "",
    });
    return { ok: true, health, status: body };
  } catch (error) {
    await updateStatus({ connected: false, authenticated: false, jobBridgeConnected: false, jobBridgeError: String(error), error: String(error) });
    return { ok: false, error: String(error) };
  }
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (message?.type === "capture-image") {
    saveCapture(message.payload).then(sendResponse);
    return true;
  }
  if (message?.type === "page-heartbeat") {
    const pageUrl = message.payload?.pageUrl || "";
    const jobId = String(message.payload?.jobId || "").trim();
    const tabId = sender.tab?.id;
    if (jobId && Number.isInteger(tabId)) {
      void recoverActiveGenerationMonitorForTab(tabId, jobId);
      void autoDispatchGenerationJob(jobId, tabId);
    } else if (Number.isInteger(tabId)) {
      void recoverPendingDispatchAckForTab(tabId);
    }
    sendHeartbeat(pageUrl).then(sendResponse);
    return true;
  }
  if (message?.type === "test-connection") {
    testConnection().then(sendResponse);
    return true;
  }
  if (message?.type === "test-generation-bridge") {
    testGenerationBridge().then(sendResponse);
    return true;
  }
  if (message?.type === "claim-generation-job") {
    claimGenerationJob(message.payload?.jobId).then(sendResponse);
    return true;
  }
  if (message?.type === "generation-job-submitted") {
    markGenerationJobSubmitted(message.payload?.jobId).then(sendResponse);
    return true;
  }
  if (message?.type === "generation-job-failed") {
    failGenerationJob(message.payload?.jobId, message.payload?.error).then(sendResponse);
    return true;
  }
  if (message?.type === "generation-attempt-failed") {
    reportGenerationFailure(message.payload).then(sendResponse);
    return true;
  }
  if (message?.type === "get-status") {
    getSettings().then(sendResponse);
    return true;
  }
  if (message?.type === "save-settings") {
    const enabled = Boolean(message.payload?.enabled);
    chrome.storage.local.set({ enabled }).then(async () => {
      const result = await testConnection();
      sendResponse(result);
    });
    return true;
  }
});

chrome.tabs.onRemoved.addListener((tabId) => {
  void (async () => {
    const stored = await chrome.storage.local.get({ activeGenerationAttempt: null, pendingDispatchAck: null });
    const active = stored.activeGenerationAttempt;
    const pending = stored.pendingDispatchAck;
    const attemptState = active?.tabId === tabId ? active : (pending?.tabId === tabId ? pending : null);
    if (!attemptState?.jobId) return;
    await reportGenerationFailure({
      jobId: attemptState.jobId,
      itemIndex: attemptState.itemIndex,
      attempt: attemptState.attempt,
      kind: "page_unavailable",
      message: "The ChatGPT tab was closed before the current wallpaper generation completed",
    });
  })().catch(() => {});
});

chrome.runtime.onInstalled.addListener(() => {
  chrome.storage.local.set({ enabled: true });
  chrome.storage.local.remove("token");
});
