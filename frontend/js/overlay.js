(() => {
  const params = new URLSearchParams(window.location.search);
  if (params.get("bg") === "black") {
    document.body.classList.add("bg-black");
  }
  if (params.get("layout") === "vertical") {
    document.body.classList.add("layout-vertical");
  }

  const elRollingUr = document.getElementById("val-rolling-ur");
  const elGlobalUr = document.getElementById("val-global-ur");
  const elOffset = document.getElementById("val-offset");
  const elNeedle = document.getElementById("offset-needle");
  const elHebCanvas = document.getElementById("overlay-heb-canvas");
  const elK1 = document.getElementById("val-k1");
  const elK2 = document.getElementById("val-k2");
  const elPillK1 = document.getElementById("pill-k1");
  const elPillK2 = document.getElementById("pill-k2");
  const elBpm = document.getElementById("val-bpm");
  const elDriftCard = document.getElementById("card-drift");
  const elDrift = document.getElementById("val-drift");
  const elStatus = document.getElementById("val-status");

  function drawOverlayTicks(recentErrors) {
    if (!elHebCanvas) return;
    const dpr = window.devicePixelRatio || 1;
    const rect = elHebCanvas.getBoundingClientRect();
    const w = Math.max(120, Math.round(rect.width || 170));
    const h = 14;
    elHebCanvas.width = w * dpr;
    elHebCanvas.height = h * dpr;
    const ctx = elHebCanvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);

    const maxMs = 55;
    const xFor = (ms) => {
      const clamped = Math.max(-maxMs, Math.min(maxMs, ms));
      return w * 0.5 + (clamped / maxMs) * (w * 0.45);
    };

    // Zones 50 / 100 / 300 authentiques osu!
    const x50a = xFor(-50), x50b = xFor(50);
    ctx.fillStyle = "rgba(255, 170, 51, 0.28)";
    ctx.fillRect(x50a, 4, x50b - x50a, h - 8);
    const x100a = xFor(-36), x100b = xFor(36);
    ctx.fillStyle = "rgba(136, 221, 85, 0.36)";
    ctx.fillRect(x100a, 4, x100b - x100a, h - 8);
    const x300a = xFor(-22), x300b = xFor(22);
    ctx.fillStyle = "rgba(102, 204, 255, 0.52)";
    ctx.fillRect(x300a, 4, x300b - x300a, h - 8);

    const errs = Array.isArray(recentErrors) ? recentErrors.slice(-24) : [];
    const n = errs.length;
    for (let i = 0; i < n; i++) {
      const ms = Number(errs[i]);
      if (Number.isNaN(ms)) continue;
      const age = (i + 1) / Math.max(1, n);
      const absMs = Math.abs(ms);
      const col = absMs <= 22 ? [102, 204, 255] : absMs <= 36 ? [136, 221, 85] : [255, 170, 51];
      ctx.fillStyle = `rgba(${col[0]},${col[1]},${col[2]},${(0.24 + age * 0.76).toFixed(2)})`;
      ctx.fillRect(xFor(ms) - 1, 2, 2, h - 4);
    }
  }

  function render(d) {
    // 1. UR glissant + UR global
    elRollingUr.textContent = Number(d.rolling_ur || 0).toFixed(1);
    elGlobalUr.textContent = Number(d.global_ur || 0).toFixed(1);

    // 2. Décalage moyen (ms) + ticks live
    elOffset.textContent = d.offset_label || "0 ms SYNC";
    elOffset.className = "metric-value-sm tabular " + (
      d.offset_direction === "early"
        ? "tone-early"
        : d.offset_direction === "late"
          ? "tone-late"
          : "tone-sync"
    );

    const clamped = Math.max(-35, Math.min(35, Number(d.mean_offset_ms || 0)));
    const pct = 50 + (clamped / 35) * 44;
    elNeedle.style.left = `${pct}%`;
    elNeedle.style.backgroundColor =
      d.offset_direction === "early"
        ? "var(--osu-300)"
        : d.offset_direction === "late"
          ? "var(--osu-50)"
          : "var(--osu-100)";

    drawOverlayTicks(d.recent_errors);

    // 3. Touches K1 / K2 + BPM instantané
    elK1.textContent = `${Math.round(d.k1_pct ?? 50)}%`;
    elK2.textContent = `${Math.round(d.k2_pct ?? 50)}%`;
    elPillK1.classList.toggle("pressed", Boolean(d.k1_pressed));
    elPillK2.classList.toggle("pressed", Boolean(d.k2_pressed));

    if (d.instant_bpm && d.instant_bpm > 0) {
      elBpm.textContent = `${Math.round(d.instant_bpm)} BPM${d.is_streaming ? " · STREAM" : ""}`;
      elBpm.className = "metric-tag tabular " + (d.is_streaming ? "bpm-hot" : "");
    } else {
      elBpm.textContent = "— BPM";
      elBpm.className = "metric-tag tabular";
    }

    // 4. Alerte de dérive
    const sev = d.drift_severity || "none";
    elDriftCard.dataset.severity = sev;
    elDrift.textContent = d.drift_label || "STABLE";

    if (d.mode === "simulation") {
      elStatus.textContent = "Mode simulation";
    } else if (!d.tosu_connected) {
      elStatus.textContent = "tosu hors-ligne";
    } else if (d.is_playing) {
      elStatus.textContent = d.is_paused ? "En pause" : "En jeu · osu!lazer";
    } else {
      elStatus.textContent = `tosu (${d.game_state || "menu"})`;
    }
  }

  new window.OsuCoachSocket({
    onLive: render,
    onConnectionChange: (ok) => {
      if (!ok) elStatus.textContent = "Reconnexion...";
    },
  });
})();
