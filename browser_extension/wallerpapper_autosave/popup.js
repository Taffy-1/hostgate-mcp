const connection = document.getElementById("connection");
const enabled = document.getElementById("enabled");
const testButton = document.getElementById("test");
const lastSave = document.getElementById("last-save");
const lastPath = document.getElementById("last-path");
const lastDimensions = document.getElementById("last-dimensions");
const dispatchState = document.getElementById("dispatch-state");
const lastError = document.getElementById("last-error");

function renderStatus(settings) {
  enabled.checked = Boolean(settings.enabled);
  const status = settings.lastStatus || {};
  const connected = Boolean(status.connected || status.jobBridgeConnected);
  connection.textContent = connected ? "WallerPaper 已连接" : "WallerPaper 未连接";
  connection.className = `status ${connected ? "ok" : "bad"}`;
  lastSave.textContent = status.lastSave ? new Date(status.lastSave).toLocaleString() : "—";
  lastPath.textContent = status.lastSavedPath || "—";
  lastDimensions.textContent = status.lastDimensions || "—";
  dispatchState.textContent = status.lastAutoDispatchState
    ? `${status.lastAutoDispatchState}${status.lastAutoDispatchMethod ? ` · ${status.lastAutoDispatchMethod}` : ""}`
    : "—";
  lastError.textContent = status.jobBridgeError || status.error || "—";
}

async function refresh() {
  const state = await chrome.runtime.sendMessage({ type: "get-status" });
  renderStatus(state || {});
}

async function runTest() {
  connection.textContent = "正在检测…";
  connection.className = "status";
  await chrome.runtime.sendMessage({ type: "test-connection" });
  await refresh();
}

testButton.addEventListener("click", async () => {
  testButton.disabled = true;
  try { await runTest(); }
  finally { testButton.disabled = false; }
});

enabled.addEventListener("change", async () => {
  await chrome.runtime.sendMessage({ type: "save-settings", payload: { enabled: enabled.checked } });
  await refresh();
});

void refresh();
