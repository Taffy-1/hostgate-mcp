(() => {
  const SESSION_JOB_KEY = "wallerpaper-job-id";

  function readJobIdFromUrl() {
    const rawHash = location.hash.startsWith("#") ? location.hash.slice(1) : location.hash;
    const hashParams = new URLSearchParams(rawHash);
    const fromHash = String(hashParams.get("wallerpaper-job") || "").trim();
    if (fromHash) return fromHash;
    try {
      return String(new URL(location.href).searchParams.get("wallerpaper_job") || "").trim();
    } catch {
      return "";
    }
  }

  const jobId = readJobIdFromUrl();
  if (jobId) {
    sessionStorage.setItem(SESSION_JOB_KEY, jobId);
    console.info("[WallerPapper Autosave] captured generation job marker", jobId);
  }
})();
