const connection = document.getElementById("connection");
const enabled = document.getElementById("enabled");
const token = document.getElementById("token");
const saveButton = document.getElementById("save");
const testButton = document.getElementById("test");
const lastSave = document.getElementById("last-save");
const lastPath = document.getElementById("last-path");
const lastDimensions = document.getElementById("last-dimensions");
const lastError = document.getElementById("last-error");

function renderStatus(settings) {
  enabled.checked = Boolean(settings.enabled);
  token.value = settings.token || "";
  const status = settings.lastStatus || {};
  const connected = Boolean(status.connected);
  const authenticated = Boolean(status.authenticated);
  connection.textContent = connected
    ? authenticated
      ? "MCP 已连接并完成认证"
      : "MCP 可访问，但尚未完成认证"
    : "MCP 未连接";
  connection.className = `status ${connected && authenticated ? "ok" : "bad"}`;
  lastSave.textContent = status.lastSave ? new Date(status.lastSave).toLocaleString() : "—";
  lastPath.textContent = status.lastSavedPath || "—";
  lastDimensions.textContent = status.lastDimensions || "—";
  lastError.textContent = status.error || "—";
}

async function refresh() {
  const state = await chrome.runtime.sendMessage({ type: "get-status" });
  renderStatus(state || {});
}

async function runTest() {
  connection.textContent = "正在测试连接…";
  connection.className = "status";
  await chrome.runtime.sendMessage({ type: "test-connection" });
  await refresh();
}

saveButton.addEventListener("click", async () => {
  saveButton.disabled = true;
  try {
    await chrome.runtime.sendMessage({
      type: "save-settings",
      payload: {
        enabled: enabled.checked,
        token: token.value.trim(),
      },
    });
    await refresh();
  } finally {
    saveButton.disabled = false;
  }
});

testButton.addEventListener("click", async () => {
  testButton.disabled = true;
  try {
    await runTest();
  } finally {
    testButton.disabled = false;
  }
});

enabled.addEventListener("change", async () => {
  await chrome.runtime.sendMessage({
    type: "save-settings",
    payload: {
      enabled: enabled.checked,
      token: token.value.trim(),
    },
  });
  await refresh();
});

void refresh();
