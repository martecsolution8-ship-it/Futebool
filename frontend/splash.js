"use strict";

(() => {
  const splash = document.getElementById("entrySplash");
  if (!splash) return;

  const durationMs = 30_000;
  const storageKey = "marbet_entry_splash_v1";
  const progressTrack = document.getElementById("splashProgressTrack");
  const progressBar = document.getElementById("splashProgressBar");
  const progressValue = document.getElementById("splashProgressValue");
  const releaseSplash = () => {
    splash.hidden = true;
    splash.setAttribute("aria-hidden", "true");
    document.documentElement.classList.remove("splash-active");
  };
  const saveSession = value => {
    try { sessionStorage.setItem(storageKey, JSON.stringify(value)); } catch {}
  };
  document.getElementById("splashAccountButton")?.addEventListener("click", () => {
    document.getElementById("profileMini")?.click();
  });

  try {
    const saved = JSON.parse(sessionStorage.getItem(storageKey) || "null");
    if (saved?.completed) return;

    const startedAt = Number.isFinite(saved?.startedAt) ? saved.startedAt : Date.now();
    const elapsedAtStart = Math.max(0, Date.now() - startedAt);
    if (elapsedAtStart >= durationMs) {
      saveSession({ startedAt, completed: true });
      return;
    }

    saveSession({ startedAt, completed: false });
    splash.hidden = false;
    splash.setAttribute("aria-hidden", "false");
    document.documentElement.classList.add("splash-active");

    const finish = () => {
      saveSession({ startedAt, completed: true });
      splash.classList.add("is-leaving");
      window.setTimeout(() => {
        splash.hidden = true;
        splash.setAttribute("aria-hidden", "true");
        document.documentElement.classList.remove("splash-active");
      }, 380);
    };

    const update = () => {
      try {
        const elapsed = Math.max(0, Date.now() - startedAt);
        const percent = Math.min(100, (elapsed / durationMs) * 100);
        const wholePercent = Math.floor(percent);
        progressBar.style.width = `${percent}%`;
        progressValue.textContent = `${wholePercent}%`;
        progressTrack.setAttribute("aria-valuenow", String(wholePercent));

        if (elapsed >= durationMs) {
          progressBar.style.width = "100%";
          progressValue.textContent = "100%";
          progressTrack.setAttribute("aria-valuenow", "100");
          finish();
          return;
        }
        window.setTimeout(update, Math.min(100, durationMs - elapsed));
      } catch {
        releaseSplash();
      }
    };

    update();
  } catch {
    releaseSplash();
  }
})();