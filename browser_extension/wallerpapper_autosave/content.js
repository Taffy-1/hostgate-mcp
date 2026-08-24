(() => {
  const GENERATED_IMAGE_SELECTOR = [
    'img[src*="/backend-api/estuary/content"]',
    'img[alt^="Generated image"]',
  ].join(",");

  const seen = new Set();
  const inFlight = new Set();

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
        },
      });
      if (!result?.ok) {
        throw new Error(result?.error || "background save failed");
      }
      seen.add(key);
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
    payload: { pageUrl: location.href },
  }).catch(() => {});
  heartbeat();
  setInterval(heartbeat, 20000);

  console.info("[WallerPapper Autosave] detector active");
})();
