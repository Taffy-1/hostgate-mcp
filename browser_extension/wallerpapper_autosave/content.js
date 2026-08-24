(() => {
  const BRIDGE_URL = "http://127.0.0.1:17891/image";
  const GENERATED_IMAGE_SELECTOR = [
    'img[src*="/backend-api/estuary/content"]',
    'img[alt^="Generated image"]',
  ].join(",");

  const seen = new Set();
  const inFlight = new Set();

  function canonicalKey(img) {
    const src = img.currentSrc || img.src || "";
    if (!src) return "";
    try {
      const url = new URL(src, location.href);
      const fileId = url.searchParams.get("id");
      return fileId || url.href;
    } catch {
      return src;
    }
  }

  function fileIdFromImage(img) {
    const src = img.currentSrc || img.src || "";
    try {
      const url = new URL(src, location.href);
      return url.searchParams.get("id") || "";
    } catch {
      return "";
    }
  }

  function isReady(img) {
    return img.complete && img.naturalWidth > 0 && img.naturalHeight > 0;
  }

  async function saveImage(img) {
    const key = canonicalKey(img);
    if (!key || seen.has(key) || inFlight.has(key) || !isReady(img)) {
      return;
    }

    inFlight.add(key);
    try {
      const sourceUrl = img.currentSrc || img.src;
      const response = await fetch(sourceUrl, {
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

      const headers = {
        "Content-Type": blob.type || "application/octet-stream",
        "X-WallerPapper-Source-Url": sourceUrl,
      };
      const fileId = fileIdFromImage(img);
      if (fileId) {
        headers["X-WallerPapper-File-Id"] = fileId;
      }

      const saveResponse = await fetch(BRIDGE_URL, {
        method: "POST",
        headers,
        body: blob,
      });
      const result = await saveResponse.json().catch(() => ({}));
      if (!saveResponse.ok || !result.ok) {
        throw new Error(
          `local save failed: HTTP ${saveResponse.status} ${JSON.stringify(result)}`,
        );
      }

      seen.add(key);
      console.info("[WallerPapper Autosave] saved", result.saved_path);
    } catch (error) {
      console.warn("[WallerPapper Autosave] save failed", error);
    } finally {
      inFlight.delete(key);
    }
  }

  function processImage(img) {
    const key = canonicalKey(img);
    if (!key || seen.has(key) || inFlight.has(key)) {
      return;
    }

    if (isReady(img)) {
      void saveImage(img);
      return;
    }

    img.addEventListener("load", () => void saveImage(img), { once: true });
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

  // Existing images are intentionally marked as seen on startup. The MVP should
  // only persist images generated after the extension is loaded, avoiding a
  // surprise bulk-download of conversation history.
  document.querySelectorAll(GENERATED_IMAGE_SELECTOR).forEach((img) => {
    const key = canonicalKey(img);
    if (key) seen.add(key);
  });

  const observer = new MutationObserver((mutations) => {
    for (const mutation of mutations) {
      for (const node of mutation.addedNodes) {
        scan(node);
      }
      if (mutation.type === "attributes" && mutation.target instanceof HTMLImageElement) {
        if (mutation.target.matches(GENERATED_IMAGE_SELECTOR)) {
          processImage(mutation.target);
        }
      }
    }
  });

  observer.observe(document.documentElement, {
    subtree: true,
    childList: true,
    attributes: true,
    attributeFilter: ["src", "alt"],
  });

  console.info("[WallerPapper Autosave] watching for newly generated ChatGPT images");
})();
