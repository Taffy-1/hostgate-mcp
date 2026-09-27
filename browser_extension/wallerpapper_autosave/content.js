(() => {
  const GENERATED_IMAGE_SELECTOR = [
    'img[src*="/backend-api/estuary/content"]',
    'img[alt^="Generated image"]',
  ].join(",");

  const seen = new Set();
  const inFlight = new Set();
  const SESSION_JOB_KEY = "wallerpaper-job-id";
  const INJECTED_JOB_PREFIX = "wallerpaper-injected:";
  const SUBMITTED_JOB_PREFIX = "wallerpaper-submitted:";
  const GENERATION_MONITOR_TIMEOUT_MS = 180000;
  const generationMonitors = new Map();
  const attemptBaselines = new Map();

  function markedGenerationJobId() {
    const rawHash = location.hash.startsWith("#") ? location.hash.slice(1) : location.hash;
    const hashParams = new URLSearchParams(rawHash);
    const hashJobId = String(hashParams.get("wallerpaper-job") || "").trim();
    if (hashJobId) {
      sessionStorage.setItem(SESSION_JOB_KEY, hashJobId);
      return hashJobId;
    }
    try {
      const queryJobId = String(new URL(location.href).searchParams.get("wallerpaper_job") || "").trim();
      if (queryJobId) {
        sessionStorage.setItem(SESSION_JOB_KEY, queryJobId);
        return queryJobId;
      }
    } catch {
      // Fall through to the early document_start capture.
    }
    return String(sessionStorage.getItem(SESSION_JOB_KEY) || "").trim();
  }

  function sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  async function waitForValue(read, timeoutMs = 15000, intervalMs = 150) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      const value = read();
      if (value) return value;
      await sleep(intervalMs);
    }
    return null;
  }

  function composerElement() {
    const selectors = [
      "#prompt-textarea",
      'textarea[data-testid="composer-text-input"]',
      'form textarea[placeholder]',
      'form [contenteditable="true"]',
    ];
    for (const selector of selectors) {
      const element = document.querySelector(selector);
      if (element instanceof HTMLElement) return element;
    }
    return null;
  }

  function composerText(element) {
    if (element instanceof HTMLTextAreaElement || element instanceof HTMLInputElement) {
      return element.value || "";
    }
    return element.innerText || element.textContent || "";
  }

  function comparableText(value) {
    return String(value || "")
      .replace(/\u00a0/g, " ")
      .replace(/\r\n?/g, "\n")
      .replace(/\s+/g, " ")
      .trim();
  }

  function sameComposerText(actual, expected) {
    return comparableText(actual) === comparableText(expected);
  }

  function generationAttemptKey(jobId, iteration, attempt) {
    return `${String(jobId || "").trim()}:${Number(iteration)}:${Number(attempt)}`;
  }

  function latestAssistantText() {
    const nodes = [...document.querySelectorAll('[data-message-author-role="assistant"]')];
    const last = nodes.at(-1);
    return last instanceof HTMLElement ? comparableText(last.innerText || last.textContent || "") : "";
  }

  function generationSurfaceText() {
    const assistant = latestAssistantText();
    const alerts = [...document.querySelectorAll('[role="alert"], [data-testid*="error"]')]
      .filter((node) => node instanceof HTMLElement && node.getClientRects().length > 0)
      .map((node) => comparableText(node.innerText || node.textContent || ""))
      .filter(Boolean)
      .slice(-3)
      .join(" ");
    return comparableText(`${assistant} ${alerts}`);
  }

  function classifyGenerationFailure(text) {
    const value = comparableText(text);
    if (!value) return null;
    const refusalPatterns = [
      /\bI\s+(?:can(?:not|'t)|won't)\s+(?:help|assist|create|generate|provide)\b/i,
      /\bI(?:'m| am)\s+(?:sorry|unable).{0,100}\b(?:can't|cannot|unable to|won't)\b/i,
      /\b(?:content|safety)\s+policy\b/i,
      /(?:抱歉|对不起).{0,40}(?:无法|不能).{0,60}(?:帮助|协助|生成|创建|提供)/,
      /我(?:无法|不能).{0,60}(?:帮助|协助|生成|创建|提供)/,
    ];
    if (refusalPatterns.some((pattern) => pattern.test(value))) {
      return { kind: "provider_refusal", message: value.slice(0, 700) };
    }

    const transientPatterns = [
      /something went wrong/i,
      /there was an error generating/i,
      /error generating (?:a |the )?response/i,
      /network error/i,
      /please try again/i,
      /出了点问题/,
      /发生(?:了)?错误/,
      /生成.{0,20}(?:失败|出错)/,
      /请.{0,10}重试/,
    ];
    if (transientPatterns.some((pattern) => pattern.test(value))) {
      return { kind: "transient_error", message: value.slice(0, 700) };
    }
    return null;
  }

  function hasNewGeneratedImage() {
    return [...document.querySelectorAll(GENERATED_IMAGE_SELECTOR)].some((img) => {
      if (!(img instanceof HTMLImageElement)) return false;
      const key = canonicalKey(img);
      return Boolean(key && (!seen.has(key) || inFlight.has(key)));
    });
  }

  function stopGenerationMonitorsForJob(jobId) {
    const prefix = `${String(jobId || "").trim()}:`;
    if (prefix === ":") return;
    for (const [key, monitor] of generationMonitors.entries()) {
      if (!key.startsWith(prefix)) continue;
      monitor.cancelled = true;
      generationMonitors.delete(key);
      attemptBaselines.delete(key);
    }
  }

  function startGenerationMonitor(jobId, iteration, attempt) {
    const id = String(jobId || "").trim();
    const itemIndex = Number(iteration);
    const attemptNumber = Number(attempt);
    if (!id || !Number.isInteger(itemIndex) || itemIndex < 1 || !Number.isInteger(attemptNumber) || attemptNumber < 1) {
      return { ok: false, error: "invalid generation monitor identity" };
    }
    const key = generationAttemptKey(id, itemIndex, attemptNumber);
    if (generationMonitors.has(key)) return { ok: true, alreadyWatching: true };
    const monitor = { cancelled: false };
    generationMonitors.set(key, monitor);
    const baseline = attemptBaselines.get(key) || generationSurfaceText();

    void (async () => {
      const deadline = Date.now() + GENERATION_MONITOR_TIMEOUT_MS;
      try {
        while (!monitor.cancelled && Date.now() < deadline) {
          if (hasNewGeneratedImage()) return;
          const surface = generationSurfaceText();
          if (surface && surface !== baseline) {
            const failure = classifyGenerationFailure(surface);
            if (failure) {
              await chrome.runtime.sendMessage({
                type: "generation-attempt-failed",
                payload: {
                  jobId: id,
                  itemIndex,
                  attempt: attemptNumber,
                  kind: failure.kind,
                  message: failure.message,
                  pageUrl: location.href,
                },
              }).catch(() => {});
              return;
            }
          }
          await sleep(750);
        }
        if (!monitor.cancelled) {
          await chrome.runtime.sendMessage({
            type: "generation-attempt-failed",
            payload: {
              jobId: id,
              itemIndex,
              attempt: attemptNumber,
              kind: "timeout",
              message: "ChatGPT produced no generated image within 180 seconds",
              pageUrl: location.href,
            },
          }).catch(() => {});
        }
      } finally {
        generationMonitors.delete(key);
        attemptBaselines.delete(key);
      }
    })();
    return { ok: true, alreadyWatching: false };
  }

  function setNativeValue(element, value) {
    const prototype = element instanceof HTMLTextAreaElement
      ? HTMLTextAreaElement.prototype
      : HTMLInputElement.prototype;
    const descriptor = Object.getOwnPropertyDescriptor(prototype, "value");
    descriptor?.set?.call(element, value);
    element.dispatchEvent(new Event("input", { bubbles: true }));
    element.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function setComposerText(element, prompt) {
    element.focus();
    if (element instanceof HTMLTextAreaElement || element instanceof HTMLInputElement) {
      setNativeValue(element, prompt);
      return true;
    }

    const selection = window.getSelection();
    const range = document.createRange();
    range.selectNodeContents(element);
    selection?.removeAllRanges();
    selection?.addRange(range);
    const inserted = typeof document.execCommand === "function"
      ? document.execCommand("insertText", false, prompt)
      : false;
    if (inserted) return true;

    element.textContent = prompt;
    element.dispatchEvent(new InputEvent("input", {
      bubbles: true,
      inputType: "insertText",
      data: prompt,
    }));
    return false;
  }

  function usableSendButton() {
    const selectors = [
      'button[data-testid="send-button"]',
      'button[data-testid*="send"]',
      'button[aria-label="Send prompt"]',
      'button[aria-label="Send message"]',
      'button[aria-label^="Send"]',
      'button[aria-label*="发送"]',
      'form button[type="submit"]',
    ];
    for (const selector of selectors) {
      const button = document.querySelector(selector);
      if (!(button instanceof HTMLButtonElement)) continue;
      if (button.disabled || button.getAttribute("aria-disabled") === "true") continue;
      if (button.getClientRects().length === 0) continue;
      return button;
    }
    return null;
  }

  function submissionEvidence(initialHref) {
    if (location.href !== initialHref && /\/c\//.test(location.pathname || "")) return true;
    const stop = document.querySelector(
      'button[data-testid="stop-button"], button[aria-label*="Stop"], button[aria-label*="停止"]',
    );
    return stop instanceof HTMLButtonElement;
  }

  async function waitForSubmissionEvidence(initialHref, timeoutMs) {
    return Boolean(await waitForValue(
      () => submissionEvidence(initialHref) ? true : null,
      timeoutMs,
      120,
    ));
  }

  async function triggerSubmission(composer, initialHref) {
    const sendButton = await waitForValue(usableSendButton, 5000, 120);
    if (sendButton) {
      sendButton.click();
      if (await waitForSubmissionEvidence(initialHref, 2200)) {
        return "button";
      }
    }

    const form = typeof composer.closest === "function" ? composer.closest("form") : null;
    const submitForm = form instanceof HTMLFormElement
      ? form
      : (sendButton?.form instanceof HTMLFormElement ? sendButton.form : null);
    if (submitForm && typeof submitForm.requestSubmit === "function") {
      try {
        if (sendButton && sendButton.form === submitForm) submitForm.requestSubmit(sendButton);
        else submitForm.requestSubmit();
      } catch {
        submitForm.requestSubmit();
      }
      if (await waitForSubmissionEvidence(initialHref, 2200)) {
        return "form.requestSubmit";
      }
    }

    for (const type of ["keydown", "keypress", "keyup"]) {
      composer.dispatchEvent(new KeyboardEvent(type, {
        key: "Enter",
        code: "Enter",
        keyCode: 13,
        which: 13,
        bubbles: true,
        cancelable: true,
      }));
    }
    if (await waitForSubmissionEvidence(initialHref, 3000)) {
      return "enter";
    }

    return null;
  }

  async function submitGenerationJob(jobId, prompt, iteration, attempt) {
    const id = String(jobId || "").trim();
    const text = String(prompt || "").trim();
    const round = Number(iteration);
    const attemptNumber = Number(attempt);
    if (!id || !text) return { ok: false, retryable: false, error: "job id and prompt are required" };
    if (!Number.isInteger(round) || round < 1) return { ok: false, retryable: false, error: "generation iteration must be a positive integer" };
    if (!Number.isInteger(attemptNumber) || attemptNumber < 1) return { ok: false, retryable: false, error: "generation attempt must be a positive integer" };

    const markedId = markedGenerationJobId();
    if (markedId !== id) {
      return { ok: false, retryable: false, error: `page job marker mismatch: expected ${id}, got ${markedId || "none"}` };
    }

    const submittedKey = `${SUBMITTED_JOB_PREFIX}${id}:${round}:${attemptNumber}`;
    const injectedKey = `${INJECTED_JOB_PREFIX}${id}:${round}:${attemptNumber}`;
    const monitorKey = generationAttemptKey(id, round, attemptNumber);
    if (sessionStorage.getItem(submittedKey) === "submitted") {
      return { ok: true, alreadySubmitted: true };
    }

    const composer = await waitForValue(composerElement, 15000, 150);
    if (!composer) {
      return { ok: false, retryable: true, error: "ChatGPT composer was not found within 15 seconds" };
    }

    const current = composerText(composer);
    const wasInjected = sessionStorage.getItem(injectedKey) === "injected";
    if (comparableText(current) && !sameComposerText(current, text) && !wasInjected) {
      return { ok: false, retryable: false, error: "ChatGPT composer contains a different draft; refusing to overwrite it" };
    }

    let composerTextObservable = Boolean(comparableText(current));
    if (!composerTextObservable) {
      const stateAwareInsert = setComposerText(composer, text);
      if (!stateAwareInsert) {
        const populated = await waitForValue(
          () => comparableText(composerText(composer)) ? true : null,
          3000,
          100,
        );
        if (!populated) {
          return { ok: false, retryable: true, error: "ChatGPT fallback prompt injection produced no observable text" };
        }
      }
      composerTextObservable = Boolean(comparableText(composerText(composer)));
      sessionStorage.setItem(injectedKey, "injected");
      console.info("[WallerPapper Autosave] prompt injected", id, stateAwareInsert ? "state-aware" : "fallback", composerTextObservable ? "observable" : "opaque");
    } else if (sameComposerText(current, text)) {
      sessionStorage.setItem(injectedKey, "injected");
    }

    attemptBaselines.set(monitorKey, generationSurfaceText());
    const initialHref = location.href;
    const method = await triggerSubmission(composer, initialHref);
    if (!method) {
      return { ok: false, retryable: true, error: "ChatGPT submission failed after button, form.requestSubmit, and Enter attempts" };
    }

    sessionStorage.setItem(submittedKey, "submitted");
    sessionStorage.removeItem(injectedKey);
    console.info("[WallerPapper Autosave] generation job submitted", id, method);
    return { ok: true, alreadySubmitted: false, method };
  }

  function sourceUrl(img) {
    return img.currentSrc || img.src || "";
  }

  function canonicalKey(img) {
    const src = sourceUrl(img);
    if (!src) return "";
    try {
      const url = new URL(src, location.href);
      return url.searchParams.get("id") || url.href;
    } catch {
      return src;
    }
  }

  function fileIdFromUrl(src) {
    try {
      return new URL(src, location.href).searchParams.get("id") || "";
    } catch {
      return "";
    }
  }

  function isReady(img) {
    return img.complete && img.naturalWidth > 0 && img.naturalHeight > 0;
  }

  async function captureImage(img) {
    const key = canonicalKey(img);
    if (!key || seen.has(key) || inFlight.has(key) || !isReady(img)) return;

    inFlight.add(key);
    try {
      const src = sourceUrl(img);
      const response = await fetch(src, {
        credentials: "include",
        cache: "no-store",
      });
      if (!response.ok) {
        throw new Error(`image fetch failed: HTTP ${response.status}`);
      }
      const blob = await response.blob();
      if (!blob.type.startsWith("image/")) {
        throw new Error(`unexpected content type: ${blob.type || "unknown"}`);
      }
      const dataUrl = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result || ""));
        reader.onerror = () => reject(reader.error || new Error("FileReader failed"));
        reader.readAsDataURL(blob);
      });
      const result = await chrome.runtime.sendMessage({
        type: "capture-image",
        payload: {
          dataUrl,
          mimeType: blob.type,
          fileId: fileIdFromUrl(src),
          sourceUrl: src,
          pageUrl: location.href,
          jobId: markedGenerationJobId(),
        },
      });
      if (!result?.ok) {
        throw new Error(result?.error || "background save failed");
      }
      seen.add(key);
      const activeJobId = markedGenerationJobId();
      if (activeJobId) stopGenerationMonitorsForJob(activeJobId);
      console.info("[WallerPapper Autosave] saved", result.savedPath);
    } catch (error) {
      console.warn("[WallerPapper Autosave] capture failed", error);
    } finally {
      inFlight.delete(key);
    }
  }

  function processImage(img) {
    const key = canonicalKey(img);
    if (!key || seen.has(key) || inFlight.has(key)) return;
    if (isReady(img)) {
      void captureImage(img);
      return;
    }
    img.addEventListener("load", () => void captureImage(img), { once: true });
  }

  function scan(root = document) {
    if (root instanceof HTMLImageElement && root.matches(GENERATED_IMAGE_SELECTOR)) {
      processImage(root);
    }
    if (!(root instanceof Element || root instanceof Document || root instanceof DocumentFragment)) {
      return;
    }
    root.querySelectorAll?.(GENERATED_IMAGE_SELECTOR).forEach(processImage);
  }

  chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    if (message?.type === "submit-generation-job") {
      submitGenerationJob(message.payload?.jobId, message.payload?.prompt, message.payload?.iteration, message.payload?.attempt)
        .then(sendResponse)
        .catch((error) => sendResponse({ ok: false, retryable: true, error: String(error) }));
      return true;
    }
    if (message?.type === "monitor-generation-attempt" || message?.type === "watch-generation-attempt") {
      sendResponse(startGenerationMonitor(message.payload?.jobId, message.payload?.itemIndex, message.payload?.attempt));
      return false;
    }
    if (message?.type === "cancel-generation-monitor") {
      stopGenerationMonitorsForJob(message.payload?.jobId);
      sendResponse({ ok: true });
      return false;
    }
    return false;
  });

  document.querySelectorAll(GENERATED_IMAGE_SELECTOR).forEach((img) => {
    const key = canonicalKey(img);
    if (key) seen.add(key);
  });

  const observer = new MutationObserver((mutations) => {
    for (const mutation of mutations) {
      for (const node of mutation.addedNodes) scan(node);
      if (
        mutation.type === "attributes" &&
        mutation.target instanceof HTMLImageElement &&
        mutation.target.matches(GENERATED_IMAGE_SELECTOR)
      ) {
        processImage(mutation.target);
      }
    }
  });

  observer.observe(document.documentElement, {
    subtree: true,
    childList: true,
    attributes: true,
    attributeFilter: ["src", "alt"],
  });

  const heartbeat = () => chrome.runtime.sendMessage({
    type: "page-heartbeat",
    payload: {
      pageUrl: location.href,
      jobId: markedGenerationJobId(),
    },
  }).catch(() => {});
  heartbeat();
  setInterval(heartbeat, 2000);

  console.info("[WallerPapper Autosave] detector active");
})();
