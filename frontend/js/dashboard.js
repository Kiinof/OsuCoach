(() => {
  let currentTab = "run";
  let currentReportId = null;
  let currentReport = null;
  let currentRecap = null;
  let allRunsCache = [];
  let allMapsCache = [];
  let selectedMapKey = null; // "title||version"
  let currentMapHistory = null;
  let mapFilter = "all"; // "all" | "multi" | "live"
  let mapSort = "runs"; // "runs" | "recent" | "acc" | "stars"
  let mapChartMode = "acc_ur"; // "acc_ur" | "miss_combo" | "skills"
  let wikiCategory = "all"; // "all" | "timing" | "aim" | "patterns" | "tapping" | "scores"
  let progressionData = null;
  let lastLiveSnap = null;
  let timelineFilter = "all"; // "all" | "errors"
  let historySourceFilter = "all"; // "all" | "live" | "simulation"
  let historySort = "recent"; // "recent" | "acc" | "ur" | "stars"
  let visibleProgKeys = new Set(["aim_score", "tapping_score", "reading_score", "stamina_score"]);
  let aiSettings = {
    provider: "local",
    model: "llama3.2",
    base_url: "http://127.0.0.1:11434",
    auto_enhance_runs: false,
    player_profile: { tapping_style: "auto", input_device: "tablet", main_goal: "balanced" },
  };

  // État Playfield / Replay de Miss
  let pfMode = "heatmap"; // "heatmap" | "replay"
  let pfGridRes = "3x3"; // "3x3" | "6x4" | "9x9"
  let pfDrillCell = null; // { row: 0..2, col: 0..2, label } quand on clique sur une case 3x3
  let pfHoverCell = null; // { row, col } survolé sur la grille 3x3
  let pfHeatmapHitBoxes = []; // [{ x, y, w, h, row, col, label }]
  let pfMissHitDots = []; // [{ x, y, r, missIdx }]
  let pfZoomMode = "auto"; // "auto" (sections assemblées) | "full" (écran entier + marge)
  let selectedMissIdx = 0;
  let pfAnimFrame = null;
  let pfAnimProgress = 1.0;

  // État Zones de confort, Recommandations, Objectifs et Chat Coach
  let comfortData = null;
  let comfortAxis = "bpm";
  let comfortHitCache = [];
  let recoData = null;
  let goalsData = null;
  let runAskHistory = [];
  let sessionAskHistory = [];

  // Interactive chart hit-testing caches
  let timelineHitCache = [];
  let modalTimelineHitCache = [];
  let sessionHitCache = [];
  let progHitCache = [];
  let mapHitCache = [];

  // État de la modale Timeline grand format (zoom, pan, filtres)
  const tlModal = {
    open: false,
    zoom: 1.0,
    centerFrac: 0.5, // 0..1 position du centre de la vue
    jFilter: "all",  // "all" | "errors" | "miss"
    pFilter: "all",  // "all" | "jump" | "burst_stream" | "slider" | "reading"
    showTrend: true,
    dragging: false,
    dragStartX: 0,
    dragStartCenter: 0.5,
  };

  const PATTERN_NAMES = {
    jump: "Jumps",
    burst_stream: "Bursts & Streams",
    slider: "Sliders",
    reading: "Reading",
    normal: "Notes simples",
  };

  const $ = (id) => document.getElementById(id);

  const TAB_TITLES = {
    run: "Analyse de Run",
    session: "Récap de Session",
    history: "Progression & Historique",
    maps: "Mes Maps",
    live: "Moniteur Live",
    wiki: "Wiki & Glossaire osu!",
  };

  function showToast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(el._t);
    el._t = setTimeout(() => el.classList.add("hidden"), 3200);
  }
  window.osucoachToast = showToast;

  function escapeHtml(str) {
    return String(str ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;");
  }

  function formatShortDate(iso) {
    if (!iso) return "—";
    try {
      const d = new Date(iso);
      if (Number.isNaN(d.getTime())) return "—";
      return d.toLocaleString("fr-FR", {
        day: "2-digit",
        month: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
      });
    } catch {
      return "—";
    }
  }

  function formatSeconds(sec, withTenths = false) {
    const val = Math.max(0, Number(sec) || 0);
    const totalSec = Math.floor(val);
    const m = Math.floor(totalSec / 60);
    const s = totalSec % 60;
    if (withTenths) {
      const tenths = Math.floor((val - totalSec) * 10);
      return `${m}:${String(s).padStart(2, "0")}.${tenths}`;
    }
    return `${m}:${String(s).padStart(2, "0")}`;
  }

  function normalizeRank(rawRank, acc, miss) {
    let rk = String(rawRank || "").toUpperCase().trim();
    if (rk === "X") rk = "SS";
    else if (rk === "XH") rk = "SSH";
    if (["SS", "SSH", "S", "SH", "A", "B", "C", "D"].includes(rk)) {
      return rk;
    }
    // Fallback aligné sur les seuils officiels osu!lazer
    const a = Number(acc || 0);
    const m = Number(miss || 0);
    if (a >= 100) return "SS";
    if (a >= 95 && m === 0) return "S";
    if (a >= 90) return "A";
    if (a >= 80) return "B";
    if (a >= 70) return "C";
    return "D";
  }

  function skillGrade(score) {
    if (score >= 85) return "Élite";
    if (score >= 70) return "Solide";
    if (score >= 52) return "En progrès";
    return "À renforcer";
  }

  function starTier(sr) {
    if (sr < 2.0) return "easy";
    if (sr < 3.0) return "normal";
    if (sr < 4.0) return "hard";
    if (sr < 5.3) return "insane";
    if (sr < 6.5) return "expert";
    return "expertplus";
  }

  function renderModChips(modsStr, modsList) {
    const list = Array.isArray(modsList) && modsList.length
      ? modsList
      : (modsStr && modsStr !== "NM" ? modsStr.split(/[\s,+]+/).filter(Boolean) : []);
    if (!list.length) {
      return '<span class="mod-chip" data-mod="NM">NM</span>';
    }
    return list
      .map((m) => {
        const up = String(m).toUpperCase();
        return `<span class="mod-chip" data-mod="${escapeHtml(up)}">${escapeHtml(up)}</span>`;
      })
      .join("");
  }

  function setupCanvas(canvas, fixedHeight) {
    const dpr = window.devicePixelRatio || 1;
    const parent = canvas.parentElement;
    let availW = 0;
    if (parent) {
      const ps = window.getComputedStyle(parent);
      const padX = (parseFloat(ps.paddingLeft) || 0) + (parseFloat(ps.paddingRight) || 0);
      availW = Math.max(0, parent.clientWidth - padX);
    }
    if (!availW) {
      availW = canvas.getBoundingClientRect().width || 600;
    }
    const cs = window.getComputedStyle(canvas);
    // Applique max-width uniquement si exprimé en px (jamais "100%" qui donnerait 100px !)
    if (cs.maxWidth && cs.maxWidth.endsWith("px")) {
      const maxW = parseFloat(cs.maxWidth);
      if (Number.isFinite(maxW) && maxW > 0) {
        availW = Math.min(availW, maxW);
      }
    }
    const w = Math.max(180, Math.round(availW));
    const h = fixedHeight || Math.round(canvas.getBoundingClientRect().height || 220);
    canvas.style.width = `${w}px`;
    canvas.style.height = `${h}px`;
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    return { ctx, w, h };
  }

  // ==================== SIDEBAR MOBILE DRAWER ====================
  function setSidebarOpen(open) {
    $("sidebar").classList.toggle("open", open);
    $("sidebar-scrim").classList.toggle("open", open);
  }

  $("btn-open-sidebar")?.addEventListener("click", () => setSidebarOpen(true));
  $("btn-close-sidebar")?.addEventListener("click", () => setSidebarOpen(false));
  $("sidebar-scrim")?.addEventListener("click", () => setSidebarOpen(false));

  // ==================== NAVIGATION ONGLETS ====================
  function switchTab(tabName) {
    currentTab = tabName;
    $("topbar-view-title").textContent = TAB_TITLES[tabName] || "OsuCoach";
    setSidebarOpen(false);

    document.querySelectorAll(".nav-tab").forEach((btn) => {
      const act = btn.dataset.tab === tabName;
      btn.classList.toggle("active", act);
      btn.setAttribute("aria-selected", act ? "true" : "false");
    });

    ["run", "session", "history", "maps", "live", "wiki"].forEach((t) => {
      const el = $(`tab-${t}`);
      if (el) el.classList.toggle("hidden", t !== tabName);
    });

    if (tabName === "run" && currentReport) {
      requestAnimationFrame(() => {
        drawSkillRadar(currentReport.skill_scores || {});
        drawTimeline(currentReport);
        drawHistogram(currentReport);
        drawPlayfieldCanvas(currentReport);
      });
    } else if (tabName === "session") {
      loadSessionRecap();
    } else if (tabName === "history") {
      requestAnimationFrame(() => {
        if (progressionData) drawProgressionChart(progressionData.series || []);
        if (comfortData) drawComfortChart();
      });
    } else if (tabName === "maps") {
      openMapsTab();
    } else if (tabName === "wiki") {
      renderWiki();
    } else if (tabName === "live" && lastLiveSnap) {
      requestAnimationFrame(() => drawHitErrorBar($("cockpit-heb-canvas"), lastLiveSnap, 88));
    }
  }

  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  // ==================== TELEMETRIE LIVE + HIT ERROR BAR ====================
  function drawHitErrorBar(canvas, snap, height) {
    if (!canvas) return;
    const { ctx, w, h } = setupCanvas(canvas, height);
    const maxMs = 65;
    const xFor = (ms) => {
      const clamped = Math.max(-maxMs, Math.min(maxMs, ms));
      return (w * 0.5) + (clamped / maxMs) * (w * 0.46);
    };

    const cy = h * 0.54;
    const barH = Math.max(4, Math.round(h * 0.14));

    // Zones 50 / 100 / 300 authentiques osu! (50=orange, 100=vert, 300=cyan)
    const drawBand = (msHalf, color) => {
      const x1 = xFor(-msHalf);
      const x2 = xFor(msHalf);
      ctx.fillStyle = color;
      ctx.fillRect(x1, cy - barH / 2, x2 - x1, barH);
    };
    drawBand(60, "rgba(255, 170, 51, 0.45)");
    drawBand(42, "rgba(136, 221, 85, 0.55)");
    drawBand(22, "rgba(102, 204, 255, 0.72)");

    // Ligne centrale 0ms
    ctx.fillStyle = "rgba(255, 255, 255, 0.92)";
    ctx.fillRect(w * 0.5 - 1, 5, 2, h - 10);

    // Ticks des hit errors récentes
    const errs = Array.isArray(snap?.recent_errors) ? snap.recent_errors : [];
    const total = errs.length;
    for (let i = 0; i < total; i++) {
      const ms = Number(errs[i]);
      if (Number.isNaN(ms)) continue;
      const age = (i + 1) / Math.max(1, total);
      const absMs = Math.abs(ms);
      const color = absMs <= 22 ? [102, 204, 255] : absMs <= 42 ? [136, 221, 85] : [255, 170, 51];
      ctx.fillStyle = `rgba(${color[0]},${color[1]},${color[2]},${(0.22 + age * 0.78).toFixed(2)})`;
      const x = xFor(ms);
      const tickH = h * (0.38 + age * 0.24);
      ctx.fillRect(x - 1.2, cy - tickH / 2, 2.4, tickH);
    }

    // Marqueur triangle de la moyenne (offset moyen)
    const mean = Number(snap?.mean_offset_ms || 0);
    const mx = xFor(mean);
    ctx.fillStyle = "#ffffff";
    ctx.beginPath();
    ctx.moveTo(mx, Math.max(3, cy - h * 0.34));
    ctx.lineTo(mx - 5, 3);
    ctx.lineTo(mx + 5, 3);
    ctx.closePath();
    ctx.fill();
  }

  function renderLive(d) {
    lastLiveSnap = d;
    const pill = $("conn-pill");
    const label = $("conn-label");
    const sub = $("conn-sub");
    const badge = $("live-state-badge");
    const navDot = $("nav-live-dot");

    const isActivePlay = Boolean(d.mode === "simulation" || d.simulator_running || (d.tosu_connected && d.is_playing));

    if (d.mode === "simulation" || d.simulator_running) {
      pill.dataset.state = "simulation";
      label.textContent = "Simulation active";
      sub.textContent = "Flux télémétrie simulé";
      badge.textContent = "SIMU";
      badge.className = "state-badge live-play";
    } else if (d.tosu_connected && d.is_playing) {
      pill.dataset.state = "playing";
      label.textContent = d.is_paused ? "En pause · osu!lazer" : "En jeu · osu!lazer";
      sub.textContent = "Capture temps réel active";
      badge.textContent = d.is_paused ? "PAUSE" : "EN JEU";
      badge.className = "state-badge live-play";
    } else if (d.tosu_connected) {
      pill.dataset.state = "connected";
      label.textContent = "tosu connecté";
      sub.textContent = `État : ${d.game_state || "menu"}`;
      badge.textContent = (d.game_state || "menu").toUpperCase();
      badge.className = "state-badge";
    } else {
      pill.dataset.state = "offline";
      label.textContent = "tosu hors-ligne";
      sub.textContent = "En attente d'osu!lazer";
      badge.textContent = "HORS-LIGNE";
      badge.className = "state-badge";
    }

    navDot.classList.toggle("live", isActivePlay);

    const bm = d.beatmap || {};
    const mapLabel = bm.title
      ? `${bm.artist ? bm.artist + " — " : ""}${bm.title}${bm.version ? " [" + bm.version + "]" : ""}`
      : "En attente d'une partie osu!lazer...";
    $("live-map-name").textContent = mapLabel;

    // Topbar mini ticker
    $("mini-ur").textContent = `${Number(d.rolling_ur || 0).toFixed(1)} / ${Number(d.global_ur || 0).toFixed(1)}`;
    const offEl = $("mini-offset");
    offEl.textContent = d.offset_label || "0 ms SYNC";
    offEl.className = "tabular " + (
      d.offset_direction === "early" ? "tone-early" :
      d.offset_direction === "late" ? "tone-late" : "tone-sync"
    );

    const bpmTxt = d.instant_bpm > 0 ? `${Math.round(d.instant_bpm)} BPM` : "—";
    $("mini-keys").textContent = `${Math.round(d.k1_pct ?? 50)}/${Math.round(d.k2_pct ?? 50)} · ${bpmTxt}`;

    const drEl = $("mini-drift");
    drEl.textContent = d.drift_label || "STABLE";
    drEl.className = "tabular " + (
      d.drift_severity === "alert" ? "tone-alert" :
      d.drift_severity === "watch" ? "tone-late" : "tone-sync"
    );

    // Live Telemetry Dock (visible automatiquement quand on joue ou simule, hors onglet Moniteur Live)
    const dock = $("live-dock");
    const showDock = isActivePlay && currentTab !== "live";
    dock.classList.toggle("hidden", !showDock);
    if (showDock) {
      $("dock-mode-label").textContent = d.mode === "simulation" ? "SIMULATION TEMPS RÉEL" : (d.is_paused ? "EN PAUSE · OSU!LAZER" : "EN JEU · OSU!LAZER");
      $("dock-map-title").textContent = mapLabel;
      const hits = d.hits || {};
      $("dock-map-sub").textContent = `Acc ${Number(d.accuracy ?? 100).toFixed(2)}% · Combo ${d.combo || 0}x · ${hits.miss || 0} miss · ${d.offset_label || "0 ms SYNC"}`;
      $("dock-ur").textContent = Number(d.rolling_ur || 0).toFixed(1);
      const dockBpm = $("dock-bpm");
      dockBpm.textContent = d.instant_bpm > 0 ? `${Math.round(d.instant_bpm)}` : "—";
      dockBpm.className = "tabular " + (d.is_streaming ? "tone-accent" : "");
      $("dock-k1").classList.toggle("pressed", Boolean(d.k1_pressed));
      $("dock-k2").classList.toggle("pressed", Boolean(d.k2_pressed));
      $("dock-k1-pct").textContent = `${Math.round(d.k1_pct ?? 50)}%`;
      $("dock-k2-pct").textContent = `${Math.round(d.k2_pct ?? 50)}%`;
      drawHitErrorBar($("live-heb-canvas"), d, 36);
    }

    // Onglet Moniteur Live (second écran)
    if (currentTab === "live") {
      $("cockpit-map-title").textContent = mapLabel;
      $("cockpit-status-text").textContent = isActivePlay
        ? `${d.mode === "simulation" ? "Simulation" : "Capture live tosu"} · Offset ${d.offset_label || "0 ms"}`
        : "En attente d'une partie active sur osu!lazer (ou lance une simulation).";

      const dp = $("cockpit-drift-pill");
      dp.textContent = d.drift_label || "STABLE";
      dp.className = "pill " + (
        d.drift_severity === "alert" ? "pill-rose" :
        d.drift_severity === "watch" ? "pill-amber" : "pill-emerald"
      );

      $("cockpit-ur30").textContent = Number(d.rolling_ur || 0).toFixed(1);
      $("cockpit-ur-global").textContent = Number(d.global_ur || 0).toFixed(1);

      const cOff = $("cockpit-offset");
      cOff.textContent = `${Number(d.mean_offset_ms || 0) >= 0 ? "+" : ""}${Number(d.mean_offset_ms || 0).toFixed(1)} ms`;
      cOff.className = "tabular " + (
        d.offset_direction === "early" ? "tone-early" :
        d.offset_direction === "late" ? "tone-late" : "tone-sync"
      );
      $("cockpit-offset-dir").textContent =
        d.offset_direction === "early" ? "Tendance trop tôt" :
        d.offset_direction === "late" ? "Tendance trop tard" : "Timing centré";

      const cBpm = $("cockpit-bpm");
      cBpm.textContent = d.instant_bpm > 0 ? `${Math.round(d.instant_bpm)} BPM` : "—";
      cBpm.className = "tabular " + (d.is_streaming ? "tone-accent" : "");
      $("cockpit-stream-state").textContent = d.is_streaming ? "Stream / Burst détecté" : "Cadence standard";

      const hits = d.hits || {};
      $("cockpit-acc").textContent = `${Number(d.accuracy ?? 100).toFixed(2)}%`;
      $("cockpit-combo").textContent = `${d.combo || 0}x · ${hits.miss || 0} miss`;

      $("cockpit-k1").classList.toggle("pressed", Boolean(d.k1_pressed));
      $("cockpit-k2").classList.toggle("pressed", Boolean(d.k2_pressed));
      $("cockpit-k1-pct").textContent = `${Math.round(d.k1_pct ?? 50)}%`;
      $("cockpit-k2-pct").textContent = `${Math.round(d.k2_pct ?? 50)}%`;
      $("cockpit-keys-counts").textContent = `${d.k1_count || 0} / ${d.k2_count || 0} frappes`;

      drawHitErrorBar($("cockpit-heb-canvas"), d, 88);
    }
  }

  // ==================== SIDEBAR RECENT RUNS ====================
  function renderSidebarRecent(runs) {
    const list = $("sidebar-recent-list");
    $("nav-runs-count").textContent = String(runs.length);
    $("sidebar-recent-count").textContent = `${runs.length} total`;

    if (!runs.length) {
      list.innerHTML = '<div class="recent-empty">Aucune run enregistrée</div>';
      return;
    }

    const slice = runs.slice(0, 12);
    list.innerHTML = slice.map((r) => {
      const rank = normalizeRank(r.rank, r.accuracy, r.count_miss);
      const isAct = r.id === currentReportId;
      return `
        <button class="recent-item ${isAct ? "active" : ""}" data-run-id="${r.id}" title="${escapeHtml(r.title)} [${escapeHtml(r.version || "?")}]">
          <span class="recent-rank" data-rank="${rank}">${rank}</span>
          <div class="recent-meta">
            <div class="recent-title">${escapeHtml(r.title)}</div>
            <div class="recent-sub tabular">
              <span>${Number(r.accuracy || 0).toFixed(1)}%</span>
              <span>·</span>
              <span>${Number(r.stars || 0).toFixed(2)}★</span>
              ${r.source === "simulation" ? "<span>· Simu</span>" : ""}
            </div>
          </div>
        </button>
      `;
    }).join("");

    list.querySelectorAll(".recent-item[data-run-id]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const rid = Number(btn.dataset.runId);
        if (!rid) return;
        await loadAndShowRun(rid);
      });
    });
  }

  async function loadAndShowRun(runId) {
    const res = await fetch(`/api/runs/${runId}`).then((r) => r.json());
    if (res.report) {
      renderReport(res.report);
      switchTab("run");
      renderSidebarRecent(allRunsCache);
      renderRunsTable(allRunsCache);
    }
  }

  // ==================== ONGLET 1 : RAPPORT DE RUN ====================
  function renderReport(report) {
    if (!report) {
      $("empty-state").classList.remove("hidden");
      $("report-view").classList.add("hidden");
      return;
    }

    const prevReportId = currentReportId;
    currentReport = report;
    currentReportId = report.id || null;
    if (currentReportId !== prevReportId) {
      runAskHistory = [];
      renderAskThread("run", runAskHistory);
    }
    $("empty-state").classList.add("hidden");
    $("report-view").classList.remove("hidden");

    const meta = report.metadata || {};
    const sum = report.summary || {};
    const acc = Number(meta.accuracy || 0);
    const rank = normalizeRank(meta.rank, acc, meta.count_miss);

    const rankEl = $("rep-rank");
    rankEl.textContent = rank;
    rankEl.dataset.rank = rank;

    $("rep-source").textContent = meta.source === "simulation" ? "SIMULATION" : "LIVE · OSU!LAZER";
    $("rep-source").className = meta.source === "simulation" ? "pill pill-cyan" : "pill pill-accent";
    $("rep-mods-wrap").innerHTML = renderModChips(meta.mods, meta.mods_list);
    $("rep-date").textContent = formatShortDate(report.created_at);

    const coachSrc = report.coach_source || "local";
    const cBadge = $("rep-coach-badge");
    cBadge.textContent = coachSrc.startsWith("ai:") ? `Coach IA (${coachSrc.slice(3)})` : "Coach Local";
    cBadge.className = coachSrc.startsWith("ai:") ? "pill pill-violet" : "pill pill-subtle";

    $("rep-title").textContent = `${meta.artist ? meta.artist + " — " : ""}${meta.title || "Map inconnue"}`;
    $("rep-subtitle").textContent = `[${meta.version || "?"}]${meta.mapper ? " · mappée par " + meta.mapper : ""}`;
    syncRunMapHistoryButton(meta.title, meta.version);

    // Beatmap specs chips avec pill Star Rating colorée façon osu!web
    const srVal = Number(meta.stars || 0);
    $("rep-specs").innerHTML = `
      <span class="sr-chip tabular" data-tier="${starTier(srVal)}">★ ${srVal.toFixed(2)}</span>
      <span class="spec-chip tabular"><b>AR</b> ${Number(meta.ar || 0).toFixed(1)}</span>
      <span class="spec-chip tabular"><b>CS</b> ${Number(meta.cs || 0).toFixed(1)}</span>
      <span class="spec-chip tabular"><b>OD</b> ${Number(meta.od || 0).toFixed(1)}</span>
      <span class="spec-chip tabular"><b>BPM</b> ${Math.round(meta.bpm_common || 0)}</span>
    `;

    $("rep-verdict").textContent = report.coach_summary || "Analyse terminée.";
    $("btn-ai-run").classList.toggle("hidden", aiSettings.provider === "local" || !currentReportId);

    // Circular Accuracy SVG Ring (r=36 -> circ = 226.19)
    $("rep-acc").textContent = `${acc.toFixed(2)}%`;
    const circ = 2 * Math.PI * 36;
    const fg = $("ring-acc-fg");
    fg.style.strokeDasharray = `${circ}`;
    fg.style.strokeDashoffset = `${circ * (1 - Math.max(0, Math.min(100, acc)) / 100)}`;
    const ringCol = acc >= 95 ? "var(--osu-gold)" : acc >= 88 ? "var(--osu-300)" : "var(--accent)";
    fg.style.stroke = ringCol;

    $("rep-ur").textContent = Number(sum.global_ur || 0).toFixed(1);
    const offVal = Number(sum.mean_offset_ms || 0);
    const repOff = $("rep-offset");
    repOff.textContent = `${offVal >= 0 ? "+" : ""}${offVal.toFixed(1)} ms`;
    repOff.className = offVal <= -3.5 ? "tone-early" : (offVal >= 3.5 ? "tone-late" : "tone-sync");

    $("rep-combo").textContent = `${meta.max_combo || 0}x`;

    // 4e tile : PP si disponible, sinon Dérive stamina
    const ppCur = Number(meta.pp_current || 0);
    const ppFc = Number(meta.pp_fc || 0);
    if (ppCur > 0) {
      $("rep-fourth-label").textContent = "PP (Actuel / FC)";
      $("rep-fourth-val").textContent = `${Math.round(ppCur)}${ppFc > 0 ? " / " + Math.round(ppFc) : ""} pp`;
      $("rep-fourth-val").className = "tone-accent";
    } else {
      $("rep-fourth-label").textContent = "Dérive";
      $("rep-fourth-val").textContent = sum.drift_label || "STABLE";
      $("rep-fourth-val").className = sum.drift_severity === "alert" ? "tone-alert" : (sum.drift_severity === "watch" ? "tone-late" : "tone-sync");
    }

    // Barre empilée 300 / 100 / 50 / Miss
    const c300 = Number(meta.count_300 || 0);
    const c100 = Number(meta.count_100 || 0);
    const c50 = Number(meta.count_50 || 0);
    const cMiss = Number(meta.count_miss || 0);
    const totHits = Math.max(1, c300 + c100 + c50 + cMiss);
    $("jbar-300").style.width = `${(c300 / totHits) * 100}%`;
    $("jbar-100").style.width = `${(c100 / totHits) * 100}%`;
    $("jbar-50").style.width = `${(c50 / totHits) * 100}%`;
    $("jbar-miss").style.width = `${(cMiss / totHits) * 100}%`;

    const sbHtml = meta.slider_breaks
      ? `<span class="j-pill"><i style="background:var(--accent)"></i>${meta.slider_breaks} SB</span>`
      : "";
    $("rep-hits").innerHTML = `
      <span class="j-pill"><i style="background:var(--osu-300)"></i>${c300} ×300</span>
      <span class="j-pill"><i style="background:var(--osu-100)"></i>${c100} ×100</span>
      <span class="j-pill"><i style="background:var(--osu-50)"></i>${c50} ×50</span>
      <span class="j-pill"><i style="background:var(--osu-miss)"></i>${cMiss} Miss</span>
      ${sbHtml}
    `;

    // 4 Skills + Radar
    const sk = report.skill_scores || {};
    let skSum = 0;
    ["aim", "tapping", "reading", "stamina"].forEach((k) => {
      const v = Math.round(Number(sk[k] || 0));
      skSum += v;
      $(`rsk-${k}`).innerHTML = `${v}<small>/100</small>`;
      $(`rsk-${k}-bar`).style.width = `${Math.max(4, Math.min(100, v))}%`;
      $(`rsk-${k}-grade`).textContent = skillGrade(v);
    });
    $("rep-avg-skill").textContent = `Moy. ${Math.round(skSum / 4)} / 100`;

    // Points forts
    const strengths = report.strengths || [];
    $("strengths-list").innerHTML = strengths.length
      ? strengths.map((s) => `
          <article class="insight-card is-pos">
            <div class="insight-top">
              <span class="insight-cat pos">✓ ${escapeHtml(s.category)}</span>
              <span class="insight-badge tabular">${escapeHtml(s.metric_badge || "")}</span>
            </div>
            <h4>${escapeHtml(s.headline)}</h4>
            <p>${escapeHtml(s.detail || s.recommendation || "")}</p>
          </article>
        `).join("")
      : '<p class="tone-muted">Aucun point fort calculé.</p>';

    // Plan d'action
    const plan = report.action_plan || [];
    $("action-plan-grid").innerHTML = plan.map((item) => `
      <article class="insight-card is-focus">
        <div class="insight-top">
          <span class="insight-cat focus">Priorité #${item.priority} · ${escapeHtml(item.category)}</span>
          <span class="insight-badge tabular">${escapeHtml(item.metric_badge || "")}</span>
        </div>
        <h4>${escapeHtml(item.headline)}</h4>
        <p>${escapeHtml(item.recommendation || item.detail || "")}</p>
      </article>
    `).join("");

    // Patterns
    $("rep-total-errors").textContent = `${sum.total_errors || 0} err / ${sum.total_events_analyzed || 0} notes`;
    renderPatternList($("pattern-list"), report.pattern_breakdown || {});

    // Anatomie Bursts & Streams
    const segs = report.stream_segments || {};
    const segOrder = ["entry", "middle", "exit"];
    let worstSegKey = null;
    let maxShare = 0;
    segOrder.forEach((k) => {
      const sh = Number(segs[k]?.share_of_stream_errors_pct || 0);
      if (sh > maxShare) {
        maxShare = sh;
        worstSegKey = k;
      }
    });

    $("stream-seg-grid").innerHTML = segOrder.map((k, idx) => {
      const s = segs[k] || { label: k, errors: 0, share_of_stream_errors_pct: 0, mean_offset_ms: 0, dominant_key: "—" };
      const sign = s.mean_offset_ms >= 0 ? "+" : "";
      const offCls = s.mean_offset_ms <= -8 ? "tone-early" : (s.mean_offset_ms >= 8 ? "tone-late" : "tone-muted");
      const isHot = worstSegKey === k && s.errors > 0;
      return `
        <div class="seg-card ${isHot ? "hot" : ""}">
          <div class="seg-step">
            <span>0${idx + 1} · ${escapeHtml(s.label)}</span>
            ${isHot ? '<span class="tone-accent">PIC</span>' : ""}
          </div>
          <strong class="tabular">${s.share_of_stream_errors_pct}% <small>(${s.errors} err)</small></strong>
          <div class="seg-meta tabular ${offCls}">Offset ${sign}${s.mean_offset_ms} ms · ${escapeHtml(s.dominant_key)}</div>
        </div>
      `;
    }).join("");

    // Diagnostic Mécanique visuel (barres de ratio Aim vs Tap + Early vs Late + Précision centre-cercle)
    const mech = report.mechanical_diagnosis || {};
    const interpTag = mech.cursor_interpolated_misses > 0 ? " interpolé" : "";
    $("cursor-mode-badge").textContent = mech.cursor_telemetry_mode === "geometric"
      ? `Géométrique${interpTag} (CR ${mech.circle_radius_px} px)`
      : `Inféré (CR ${mech.circle_radius_px} px)`;
    $("cursor-mode-badge").className = mech.cursor_telemetry_mode === "geometric" ? "pill pill-cyan" : "pill pill-subtle";

    const aimPct = Number(mech.aim_miss_pct || 0);
    const tapPct = Number(mech.tapping_miss_pct || 0);
    const tapMissTot = (mech.tapping_misses || 0) + (mech.notelock_misses || 0);
    const earlyErr = Number(mech.tapping_early_errors || 0);
    const lateErr = Number(mech.tapping_late_errors || 0);
    const totEL = Math.max(1, earlyErr + lateErr);
    const earlyPct = Math.round((earlyErr / totEL) * 100);
    const latePct = 100 - earlyPct;

    const aimDetail = mech.cursor_telemetry_mode === "geometric"
      ? `Under-aim ${mech.under_aim || 0} · Over-aim ${mech.over_aim || 0} · Latéral ${mech.off_axis || 0}`
      : `Tendance : ${mech.aim_tendency || "équilibrée"}`;

    let precisionRowHtml = "";
    if (mech.avg_hit_aim_pct !== null && mech.avg_hit_aim_pct !== undefined) {
      const centerVal = Number(mech.avg_hit_aim_pct);
      const edgePct = Number(mech.edge_hits_pct || 0);
      const syncVal = mech.tap_aim_sync_ms;
      const syncTxt = syncVal !== null && syncVal !== undefined
        ? `${Number(syncVal) >= 0 ? "+" : ""}${Number(syncVal).toFixed(0)} ms`
        : "—";
      const syncHint = syncVal !== null && syncVal !== undefined
        ? (Number(syncVal) >= 5 ? "Curseur posé avant le clic" : (Number(syncVal) <= -5 ? "Clic en avance sur le curseur" : "Aim et clic synchronisés"))
        : "Disponible sur les prochaines runs live";
      precisionRowHtml = `
        <div class="finger-stats tabular" style="margin-top:11px;">
          <div class="f-stat">
            <span>Centrage curseur (sur ${mech.aim_hits_measured || 0} notes)</span>
            <b class="${centerVal <= 48 ? "tone-sync" : (centerVal >= 66 ? "tone-late" : "")}">${centerVal.toFixed(0)}% du rayon · ${edgePct.toFixed(0)}% bords</b>
          </div>
          <div class="f-stat">
            <span>Sync Aim ↔ Tap</span>
            <b class="${syncVal !== null && syncVal !== undefined && Number(syncVal) < -4 ? "tone-alert" : "tone-early"}">${syncTxt} <small class="tone-muted" style="font-weight:600">(${syncHint})</small></b>
          </div>
        </div>
      `;
    }

    // Bloc Aim avancé : Snap vs Flow, Nerfs/Shake et Diffspikes
    const advCards = [];
    if (mech.snap_aim_avg_pct != null || mech.flow_aim_avg_pct != null) {
      const snapTxt = mech.snap_aim_avg_pct != null ? `${Number(mech.snap_aim_avg_pct).toFixed(0)}%` : "—";
      const flowTxt = mech.flow_aim_avg_pct != null ? `${Number(mech.flow_aim_avg_pct).toFixed(0)}%` : "—";
      advCards.push(`
        <div class="f-stat">
          <span>Snap Aim (Jumps) vs Flow Aim</span>
          <b><span class="tone-accent">${snapTxt}</span> · <span class="tone-early">${flowTxt}</span> <small class="tone-muted" style="font-weight:600">(du rayon)</small></b>
        </div>
      `);
    }
    if (mech.nerve_spike_pct != null && mech.shake_early != null) {
      const np = Number(mech.nerve_spike_pct);
      const nerveCls = np >= 28 ? "tone-alert" : (np >= 12 ? "tone-late" : "tone-sync");
      const nerveLbl = np >= 28 ? "Nerfs marqués" : (np >= 12 ? "Légère tension" : "Main stable");
      advCards.push(`
        <div class="f-stat">
          <span>Stabilité fin de map (Shake)</span>
          <b class="${nerveCls}">${np >= 0 ? "+" : ""}${np.toFixed(0)}% <small class="tone-muted" style="font-weight:600">(${nerveLbl})</small></b>
        </div>
      `);
    }
    if (mech.errors_on_diffspikes_pct != null) {
      const dp = Number(mech.errors_on_diffspikes_pct);
      const dpHint = dp >= 55 ? "sur les pics durs" : "sur passages calmes";
      advCards.push(`
        <div class="f-stat">
          <span>Erreurs sur Diffspikes</span>
          <b class="${dp >= 55 ? "tone-early" : "tone-late"}">${dp.toFixed(0)}% <small class="tone-muted" style="font-weight:600">(${dpHint})</small></b>
        </div>
      `);
    }
    const advAimHtml = advCards.length
      ? `<div class="finger-stats tabular" style="margin-top:8px;">${advCards.join("")}</div>`
      : "";

    $("mech-summary").innerHTML = `
      <div class="ratio-block">
        <div class="ratio-head">
          <span class="tone-accent"><strong>Aim ${aimPct}%</strong> <span class="tabular">(${mech.aim_misses || 0} miss)</span></span>
          <span class="tone-early"><strong>Tapping / NL ${tapPct}%</strong> <span class="tabular">(${tapMissTot} miss)</span></span>
        </div>
        <div class="ratio-bar">
          <div class="ratio-bar-left" style="width:${Math.max(4, aimPct)}%;background:var(--accent)"></div>
          <div class="ratio-bar-right" style="width:${Math.max(4, tapPct)}%;background:var(--cyan)"></div>
        </div>
        <div class="ratio-sub">
          <span>${escapeHtml(aimDetail)}</span>
          <span class="tabular">Notelock : ${mech.notelock_misses || 0}</span>
        </div>
      </div>

      <div class="ratio-block" style="margin-bottom:0">
        <div class="ratio-head">
          <span class="tone-early"><strong>Trop Tôt : ${earlyErr}</strong> <span class="tabular">(${earlyPct}%)</span></span>
          <span class="tone-late"><strong>Trop Tard : ${lateErr}</strong> <span class="tabular">(${latePct}%)</span></span>
        </div>
        <div class="ratio-bar">
          <div class="ratio-bar-left" style="width:${Math.max(4, earlyPct)}%;background:var(--cyan)"></div>
          <div class="ratio-bar-right" style="width:${Math.max(4, latePct)}%;background:var(--amber)"></div>
        </div>
        <div class="ratio-sub">
          <span>100/50 par anticipation (rushing)</span>
          <span>100/50 par retard / fatigue</span>
        </div>
      </div>
      ${precisionRowHtml}
      ${advAimHtml}
    `;

    // Symétrie K1 / K2 + barre tug-of-war
    const fs = report.finger_symmetry || {};
    const styleLabels = { singletap: "Single-tap", hybrid: "Hybride", alternate: "Alternance" };
    $("tapping-style-badge").textContent = `Style : ${styleLabels[fs.tapping_style] || "Alternance"}`;
    const weak = fs.weakest_finger;

    const k1Share = Number(fs.k1?.press_share_pct ?? 50);
    const k2Share = Number(fs.k2?.press_share_pct ?? 50);
    $("finger-tug").innerHTML = `
      <div class="ratio-head" style="margin-bottom:6px;font-size:11.5px;">
        <span class="tabular"><b style="color:var(--accent-bright)">${escapeHtml(fs.k1?.label || "K1")}</b> ${k1Share}%</span>
        <span class="tone-muted" style="font-size:10.5px;">Répartition des frappes</span>
        <span class="tabular">${k2Share}% <b style="color:var(--cyan)">${escapeHtml(fs.k2?.label || "K2")}</b></span>
      </div>
      <div class="finger-tug-bar">
        <div class="finger-tug-k1" style="width:${k1Share}%"></div>
        <div class="finger-tug-k2" style="width:${k2Share}%"></div>
      </div>
    `;

    $("finger-grid").innerHTML = ["k1", "k2"].map((fk) => {
      const f = fs[fk];
      if (!f) return "";
      const isWeak = weak && weak === f.label;
      const dSign = f.stream_late_drift_ms >= 0 ? "+" : "";
      const oSign = f.mean_offset_ms >= 0 ? "+" : "";
      const tagHtml = isWeak
        ? '<span class="pill pill-amber">À renforcer</span>'
        : (fs.tapping_style === "singletap" && f.press_share_pct < 20
            ? '<span class="pill pill-subtle">Secondaire</span>'
            : '<span class="pill pill-emerald">Solide</span>');
      return `
        <div class="finger-card ${isWeak ? "weak" : ""}">
          <div class="finger-head">
            <span class="finger-key-badge">
              <span class="pattern-swatch" style="background:${fk === "k1" ? "var(--accent)" : "var(--cyan)"}"></span>
              ${escapeHtml(f.label)}
              <span class="tabular tone-muted" style="font-size:12px;">(${f.press_share_pct}%)</span>
            </span>
            ${tagHtml}
          </div>
          <div class="finger-stats tabular">
            <div class="f-stat"><span>Part 100/50</span><b>${f.error_share_pct}%</b></div>
            <div class="f-stat"><span>UR doigt</span><b>${f.ur}</b></div>
            <div class="f-stat"><span>Offset moy.</span><b>${oSign}${f.mean_offset_ms} ms</b></div>
            <div class="f-stat"><span>${f.avg_hold_ms > 0 ? "Appui moy." : "Dérive stream"}</span><b>${f.avg_hold_ms > 0 ? `${f.avg_hold_ms} ms` : `${dSign}${f.stream_late_drift_ms} ms`}</b></div>
          </div>
        </div>
      `;
    }).join("");

    selectedMissIdx = 0;
    pfDrillCell = null;
    pfHoverCell = null;
    const hasRp = Boolean(report.has_replay);
    const rpBtn = $("btn-open-full-replay");
    const rpLbl = $("btn-open-full-replay-label");
    if (rpBtn && rpLbl) {
      rpBtn.classList.toggle("btn-primary", hasRp);
      rpBtn.classList.toggle("btn-ghost", !hasRp);
      rpLbl.textContent = hasRp
        ? `Replay complet${report.replay_size_kb ? ` (${report.replay_size_kb} Ko)` : ""}`
        : "Replay (nouvelles runs)";
    }
    renderPlayfieldPanel(report);

    if (currentTab === "run") {
      requestAnimationFrame(() => {
        drawSkillRadar(sk);
        drawTimeline(report);
        drawHistogram(report);
        drawPlayfieldCanvas(report);
      });
    }
  }

  // ==================== PLAYFIELD 512x384 & REPLAY DES MISS ====================
  const DIR_ARROWS = {
    N: "↑ Haut",
    NE: "↗ Haut-Droite",
    E: "→ Droite",
    SE: "↘ Bas-Droite",
    S: "↓ Bas",
    SW: "↙ Bas-Gauche",
    W: "← Gauche",
    NW: "↖ Haut-Gauche",
  };

  function causeLabelFr(cause, sub) {
    if (sub === "under_aim") return "Under-aim";
    if (sub === "over_aim") return "Over-aim";
    if (sub === "off_axis") return "Hors-axe";
    if (cause === "notelock" || sub === "notelock") return "Notelock";
    if (cause === "aim") return "Aim";
    if (sub === "early") return "Tapping (tôt)";
    if (sub === "late") return "Tapping (tard)";
    return "Tapping";
  }

  function renderPlayfieldPanel(report) {
    const mech = report?.mechanical_diagnosis || {};
    const pf = report?.playfield_analysis || {};
    const misses = Array.isArray(mech.miss_details) ? mech.miss_details : [];
    const cr = Number(mech.circle_radius_px || pf.circle_radius_px || 36);
    const t0Ms = (report?.timeline_points?.length ? Number(report.timeline_points[0].t || 0) * 1000 : 0);

    const cntEl = $("pf-misses-count");
    if (cntEl) cntEl.textContent = `${misses.length} miss`;

    const listEl = $("miss-replay-list");
    if (listEl) {
      if (!misses.length) {
        listEl.innerHTML = '<div class="tone-muted" style="font-size:13px;padding:18px 4px;">Aucun miss analysé sur cette run — bien joué !</div>';
      } else {
        listEl.innerHTML = misses.map((m, i) => {
          const tMs = Number(m.time_ms || 0);
          const relSec = Math.max(0, (tMs >= t0Ms ? (tMs - t0Ms) : tMs) / 1000);
          const pat = PATTERN_NAMES[m.pattern] || m.pattern || "Note";
          const causeTxt = causeLabelFr(m.cause, m.sub_cause);
          const hasGeo = m.obj_x != null && m.obj_y != null;
          let extra = "";
          if (m.dist_px != null) {
            const excess = Math.max(0, Number(m.dist_px) - cr);
            extra = excess > 0 ? `+${Math.round(excess)} px hors bord` : "dans le cercle";
          } else if (m.offset_ms != null) {
            extra = `${m.offset_ms >= 0 ? "+" : ""}${Math.round(m.offset_ms)} ms`;
          }
          const badgeCls = m.cause === "aim" ? "pill-accent" : (m.cause === "notelock" ? "pill-amber" : "pill-cyan");
          return `
            <button type="button" class="miss-item ${i === selectedMissIdx ? "active" : ""}" data-miss-idx="${i}">
              <div class="miss-item-left">
                <span class="miss-time-chip tabular">${formatSeconds(relSec)}</span>
                <div class="miss-item-meta">
                  <strong>#${i + 1} · ${escapeHtml(pat)} · ${escapeHtml(causeTxt)}</strong>
                  <span>${escapeHtml(extra || (hasGeo ? "Position enregistrée" : "Ancienne run (sans coords)"))}</span>
                </div>
              </div>
              <span class="pill ${badgeCls}">${hasGeo && m.trail?.length ? "Replay ▶" : escapeHtml(causeTxt)}</span>
            </button>
          `;
        }).join("");

        listEl.querySelectorAll(".miss-item").forEach((btn) => {
          btn.addEventListener("click", () => {
            selectedMissIdx = Number(btn.dataset.missIdx || 0);
            pfMode = "replay";
            syncPfModeButtons();
            updateMissSelectionUI(report);
            animateMissReplay(report);
          });
        });
      }
    }

    // Badges spatiaux (zone faible + direction faible)
    const badgesEl = $("pf-spatial-badges");
    if (badgesEl) {
      const pills = [];
      if (pf.weakest_zone) {
        pills.push(`<span class="pill pill-amber">Zone faible : ${escapeHtml(pf.weakest_zone.label)} (${pf.weakest_zone.error_rate_pct}% err · ${pf.weakest_zone.misses}m)</span>`);
      } else if (pf.has_spatial_data) {
        pills.push('<span class="pill pill-emerald">Couverture playfield homogène</span>');
      } else {
        pills.push('<span class="pill pill-subtle">Rejoue une map pour capturer la heatmap 512×384</span>');
      }
      if (pf.weakest_direction) {
        const lbl = DIR_ARROWS[pf.weakest_direction.dir] || pf.weakest_direction.dir;
        pills.push(`<span class="pill pill-accent">Angle difficile : ${escapeHtml(lbl)} (${pf.weakest_direction.error_rate_pct}% err)</span>`);
      }
      badgesEl.innerHTML = pills.join("");
    }

    // Directions de jumps
    const dirEl = $("pf-dir-chips");
    if (dirEl) {
      const dirs = pf.directions || {};
      const items = Object.entries(dirs)
        .filter(([, v]) => v && v.notes >= 2)
        .sort((a, b) => (b[1].error_rate_pct - a[1].error_rate_pct) || (b[1].errors - a[1].errors))
        .slice(0, 6);
      if (!items.length) {
        dirEl.innerHTML = '<span class="tone-muted" style="font-size:12px;">Pas encore de données directionnelles sur cette run.</span>';
      } else {
        dirEl.innerHTML = items.map(([k, v]) => {
          const isBad = v.error_rate_pct >= 25 && v.errors >= 2;
          return `<span class="dir-chip ${isBad ? "bad" : ""} tabular">${escapeHtml(DIR_ARROWS[k] || k)} · <b>${v.error_rate_pct}%</b> (${v.errors}/${v.notes})</span>`;
        }).join("");
      }
    }

    updateMissSelectionUI(report);
    syncPfModeButtons();
  }

  function syncPfModeButtons() {
    $("pf-mode-switch")?.querySelectorAll(".seg-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.pf === pfMode);
    });
    $("pf-zoom-switch")?.querySelectorAll(".seg-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.pfz === pfZoomMode);
    });
    $("pf-grid-switch")?.querySelectorAll(".seg-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.pfg === pfGridRes);
    });
    $("pf-heatmap-controls")?.classList.toggle("hidden", pfMode !== "heatmap");
    $("pf-replay-controls")?.classList.toggle("hidden", pfMode !== "replay");
    $("btn-pf-drill-back")?.classList.toggle("hidden", !pfDrillCell);
    const hint = $("pf-heatmap-hint");
    if (hint) {
      if (pfDrillCell) {
        hint.textContent = `Sous-zones de ${pfDrillCell.label} (9 micro-cases · vert=100, orange=50, rose=Miss)`;
      } else if (pfGridRes === "3x3") {
        hint.textContent = "Clique sur une case 3×3 pour la diviser en 9 sous-zones";
      } else {
        hint.textContent = `Vue globale ${pfGridRes} · clique sur un point Miss pour lancer son replay`;
      }
    }
  }

  function updateMissSelectionUI(report) {
    const misses = report?.mechanical_diagnosis?.miss_details || [];
    const total = misses.length;
    if (total > 0) {
      selectedMissIdx = Math.max(0, Math.min(total - 1, selectedMissIdx));
    } else {
      selectedMissIdx = 0;
    }
    const cnt = $("pf-miss-counter");
    if (cnt) cnt.textContent = total ? `Miss ${selectedMissIdx + 1} / ${total}` : "Aucun miss";
    const det = $("pf-active-detail");
    if (det) {
      if (!total) {
        det.textContent = "Aucun miss sur cette run";
      } else {
        const m = misses[selectedMissIdx];
        const cr = Number(report?.mechanical_diagnosis?.circle_radius_px || 36);
        const cTxt = causeLabelFr(m.cause, m.sub_cause);
        const distTxt = m.dist_px != null
          ? (m.dist_px > cr ? ` · +${Math.round(m.dist_px - cr)} px hors bord` : " · curseur dans le cercle")
          : "";
        det.textContent = `${PATTERN_NAMES[m.pattern] || m.pattern} · ${cTxt}${distTxt}`;
      }
    }
    $("miss-replay-list")?.querySelectorAll(".miss-item").forEach((el) => {
      el.classList.toggle("active", Number(el.dataset.missIdx) === selectedMissIdx);
    });
  }

  function animateMissReplay(report) {
    if (pfAnimFrame) cancelAnimationFrame(pfAnimFrame);
    pfAnimProgress = 0.0;
    const start = performance.now();
    const duration = 720;
    function step(now) {
      pfAnimProgress = Math.min(1.0, (now - start) / duration);
      drawPlayfieldCanvas(report);
      if (pfAnimProgress < 1.0) {
        pfAnimFrame = requestAnimationFrame(step);
      } else {
        pfAnimFrame = null;
      }
    }
    pfAnimFrame = requestAnimationFrame(step);
  }

  function drawPlayfieldCanvas(report) {
    const canvas = $("playfield-canvas");
    if (!canvas || !report) return;
    const dpr = window.devicePixelRatio || 1;
    const cw = 560;
    const ch = 420;
    canvas.width = Math.round(cw * dpr);
    canvas.height = Math.round(ch * dpr);
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    // Fond hors-playfield légèrement plus sombre pour distinguer le cadre 512×384
    ctx.fillStyle = "#100c1b";
    ctx.fillRect(0, 0, cw, ch);

    const pf = report.playfield_analysis || {};
    const mech = report.mechanical_diagnosis || {};
    const misses = mech.miss_details || [];
    const cr = Number(mech.circle_radius_px || pf.circle_radius_px || 36);
    const COL_LETTERS = ["A", "B", "C", "D", "E", "F"];
    const FINE_COLS = Number(pf.grid_cols || 6);
    const FINE_ROWS = Number(pf.grid_rows || 4);

    // Helper caméra : transforme une coordonnée playfield (512x384) en pixel canvas avec ratio 1:1 exact
    function makeCamera(viewMinX, viewMinY, viewW, viewH) {
      const scale = Math.min(cw / viewW, ch / viewH);
      const ox = (cw - viewW * scale) / 2 - viewMinX * scale;
      const oy = (ch - viewH * scale) / 2 - viewMinY * scale;
      return {
        scale,
        sx: (x) => ox + x * scale,
        sy: (y) => oy + y * scale,
        sr: (r) => r * scale,
      };
    }

    function drawPlayfieldFrame(cam, cols, rows, highlightBox = null) {
      const px0 = cam.sx(0);
      const py0 = cam.sy(0);
      const pw = cam.sr(512);
      const ph = cam.sr(384);

      // Intérieur du playfield osu! 512x384
      ctx.fillStyle = "#181228";
      ctx.fillRect(px0, py0, pw, ph);

      // Grille fine (6x4 = 24 sections)
      const cellW = 512 / cols;
      const cellH = 384 / rows;
      ctx.strokeStyle = "rgba(255,255,255,0.07)";
      ctx.lineWidth = 1;
      for (let c = 1; c < cols; c++) {
        const x = cam.sx(c * cellW);
        ctx.beginPath();
        ctx.moveTo(x, py0);
        ctx.lineTo(x, py0 + ph);
        ctx.stroke();
      }
      for (let r = 1; r < rows; r++) {
        const y = cam.sy(r * cellH);
        ctx.beginPath();
        ctx.moveTo(px0, y);
        ctx.lineTo(px0 + pw, y);
        ctx.stroke();
      }

      // Mise en évidence des sections assemblées en Replay
      if (highlightBox) {
        const { cMin, cMax, rMin, rMax } = highlightBox;
        const hx0 = cam.sx(cMin * cellW);
        const hy0 = cam.sy(rMin * cellH);
        const hw = cam.sr((cMax - cMin + 1) * cellW);
        const hh = cam.sr((rMax - rMin + 1) * cellH);

        ctx.fillStyle = "rgba(102, 204, 255, 0.055)";
        ctx.fillRect(hx0, hy0, hw, hh);
        ctx.save();
        ctx.setLineDash([5, 4]);
        ctx.strokeStyle = "rgba(102, 204, 255, 0.36)";
        ctx.lineWidth = 1.5;
        ctx.strokeRect(hx0, hy0, hw, hh);
        ctx.restore();

        // Petits codes discrets de chaque section assemblée (A1..F4)
        ctx.fillStyle = "rgba(255,255,255,0.22)";
        ctx.font = "700 9.5px 'JetBrains Mono', monospace";
        ctx.textAlign = "left";
        for (let r = rMin; r <= rMax; r++) {
          for (let c = cMin; c <= cMax; c++) {
            const lx = cam.sx(c * cellW) + 5;
            const ly = cam.sy(r * cellH) + 12;
            if (lx > 4 && lx < cw - 24 && ly > 26 && ly < ch - 6) {
              ctx.fillText(`${COL_LETTERS[c] || c}${r + 1}`, lx, ly);
            }
          }
        }
      }

      // Bordure du playfield osu! (très utile quand un over-aim sort du bord gauche/droit)
      ctx.strokeStyle = "rgba(255, 102, 170, 0.38)";
      ctx.lineWidth = 1.5;
      ctx.strokeRect(px0, py0, pw, ph);
    }

    if (pfMode === "heatmap") {
      pfHeatmapHitBoxes = [];
      pfMissHitDots = [];
      const has9x9 = Array.isArray(pf.grid_9x9) && pf.grid_9x9.length === 81;
      const has6x4 = Array.isArray(pf.grid_6x4) && pf.grid_6x4.length === FINE_COLS * FINE_ROWS;
      const errPts = Array.isArray(pf.error_points) ? pf.error_points : [];
      const missPts = Array.isArray(pf.miss_points) ? pf.miss_points : [];

      function cellFillColor(notes, rate) {
        if (!notes) return "rgba(102, 204, 255, 0.04)";
        if (rate >= 28) return `rgba(255, 85, 102, ${Math.min(0.48, 0.15 + rate / 105)})`;
        if (rate >= 15) return `rgba(255, 170, 51, ${Math.min(0.38, 0.11 + rate / 115)})`;
        return "rgba(136, 221, 85, 0.11)";
      }

      function cellTextColor(notes, rate) {
        if (!notes) return "rgba(255,255,255,0.22)";
        if (rate >= 28) return "#ff8896";
        if (rate >= 15) return "#ffc566";
        return "#b4f08e";
      }

      // === VUE DRILL-DOWN : 1 CASE 3x3 DIVISÉE EN 3x3 = 9 SOUS-ZONES ===
      if (pfDrillCell) {
        const zW = 512 / 3;
        const zH = 384 / 3;
        const zx0 = pfDrillCell.col * zW;
        const zy0 = pfDrillCell.row * zH;
        const padX = 20;
        const padY = 18;
        const cam = makeCamera(zx0 - padX, zy0 - padY, zW + padX * 2, zH + padY * 2);

        // Fond de la zone zoomée
        const bx0 = cam.sx(zx0);
        const by0 = cam.sy(zy0);
        const bw = cam.sr(zW);
        const bh = cam.sr(zH);
        ctx.fillStyle = "#181228";
        ctx.fillRect(bx0, by0, bw, bh);

        if (!has9x9) {
          ctx.strokeStyle = "rgba(255, 102, 170, 0.45)";
          ctx.lineWidth = 2;
          ctx.strokeRect(bx0, by0, bw, bh);
          ctx.fillStyle = "#e0d4f7";
          ctx.font = "800 14px 'Exo 2', sans-serif";
          ctx.textAlign = "center";
          ctx.fillText(`Zone ${pfDrillCell.label} — ancienne run (grille 3×3 uniquement)`, cw / 2, ch / 2 - 8);
          ctx.fillStyle = "#9b8cb6";
          ctx.font = "600 12px 'Nunito', sans-serif";
          ctx.fillText("Joue une nouvelle map (ou lance une simulation) pour diviser chaque case en 9 sous-zones.", cw / 2, ch / 2 + 16);
          return;
        }

        const subW = zW / 3;
        const subH = zH / 3;
        const subRowNames = ["Haut", "Milieu", "Bas"];
        const subColNames = ["Gauche", "Centre", "Droite"];

        for (let sr = 0; sr < 3; sr++) {
          for (let sc = 0; sc < 3; sc++) {
            const gr = pfDrillCell.row * 3 + sr;
            const gc = pfDrillCell.col * 3 + sc;
            const [notes, errors, mCnt] = pf.grid_9x9[gr * 9 + gc] || [0, 0, 0];
            const rate = notes > 0 ? (errors / notes) * 100 : 0;

            const sx0 = cam.sx(zx0 + sc * subW);
            const sy0 = cam.sy(zy0 + sr * subH);
            const sw = cam.sr(subW);
            const sh = cam.sr(subH);

            ctx.fillStyle = cellFillColor(notes, rate);
            ctx.fillRect(sx0 + 2, sy0 + 2, sw - 4, sh - 4);
            ctx.strokeStyle = "rgba(255,255,255,0.10)";
            ctx.lineWidth = 1;
            ctx.strokeRect(sx0, sy0, sw, sh);

            ctx.textAlign = "left";
            ctx.fillStyle = "rgba(255,255,255,0.42)";
            ctx.font = "700 9.5px 'Nunito', sans-serif";
            ctx.fillText(`${subRowNames[sr]}-${subColNames[sc]}`, sx0 + 7, sy0 + 15);

            ctx.textAlign = "center";
            ctx.fillStyle = cellTextColor(notes, rate);
            ctx.font = "900 22px 'Exo 2', sans-serif";
            ctx.fillText(notes > 0 ? `${rate.toFixed(0)}%` : "—", sx0 + sw / 2, sy0 + sh / 2 + 6);

            ctx.fillStyle = "rgba(255,255,255,0.68)";
            ctx.font = "700 10.5px 'JetBrains Mono', monospace";
            ctx.fillText(notes > 0 ? `${errors} err${mCnt ? ` · ${mCnt}m` : ""} / ${notes}n` : "0 note", sx0 + sw / 2, sy0 + sh - 10);
          }
        }

        // Points exacts d'erreurs (100 vert, 50 orange, Miss rose) dans la zone zoomée
        errPts.forEach(([ex, ey, code]) => {
          if (ex < zx0 - 8 || ex > zx0 + zW + 8 || ey < zy0 - 8 || ey > zy0 + zH + 8) return;
          if (code === 3) return; // Les misses sont dessinés au-dessus en plus gros + cliquables
          const px = cam.sx(ex);
          const py = cam.sy(ey);
          ctx.beginPath();
          ctx.arc(px, py, code === 2 ? 5.5 : 4.2, 0, Math.PI * 2);
          ctx.fillStyle = code === 2 ? "rgba(255, 170, 51, 0.9)" : "rgba(136, 221, 85, 0.85)";
          ctx.fill();
          ctx.strokeStyle = "rgba(16, 12, 27, 0.85)";
          ctx.lineWidth = 1.2;
          ctx.stroke();
        });

        missPts.forEach((pt, idx) => {
          if (pt.x < zx0 - 14 || pt.x > zx0 + zW + 14 || pt.y < zy0 - 14 || pt.y > zy0 + zH + 14) return;
          const px = cam.sx(pt.x);
          const py = cam.sy(pt.y);
          const col = pt.cause === "aim" ? "#ff66aa" : (pt.cause === "notelock" ? "#ffaa33" : "#66ccff");
          ctx.beginPath();
          ctx.arc(px, py, 8, 0, Math.PI * 2);
          ctx.fillStyle = col;
          ctx.fill();
          ctx.lineWidth = 2.2;
          ctx.strokeStyle = "#ffffff";
          ctx.stroke();
          pfMissHitDots.push({ x: px, y: py, r: 12, missIdx: idx });
        });

        ctx.strokeStyle = "rgba(255, 102, 170, 0.55)";
        ctx.lineWidth = 2;
        ctx.strokeRect(bx0, by0, bw, bh);

        // Bandeau HUD en haut
        ctx.fillStyle = "rgba(255,255,255,0.88)";
        ctx.font = "800 10.5px 'JetBrains Mono', monospace";
        ctx.textAlign = "left";
        ctx.fillText(`Zoom : ${pfDrillCell.label} (9 sous-zones) · clique sur un point rose pour son replay`, 10, 14);
        return;
      }

      // === VUE GLOBALE PLAYFIELD : 3x3, 6x4 OU 9x9 ===
      const pad = 24;
      const cam = makeCamera(-pad, -pad, 512 + pad * 2, 384 + pad * 2);

      let effRes = pfGridRes;
      if (effRes === "9x9" && !has9x9) effRes = has6x4 ? "6x4" : "3x3";
      if (effRes === "6x4" && !has6x4) effRes = "3x3";

      const cols = effRes === "9x9" ? 9 : (effRes === "6x4" ? FINE_COLS : 3);
      const rows = effRes === "9x9" ? 9 : (effRes === "6x4" ? FINE_ROWS : 3);
      drawPlayfieldFrame(cam, cols, rows);

      if (!pf.has_spatial_data) {
        ctx.fillStyle = "#9b8cb6";
        ctx.font = "700 14px 'Nunito', sans-serif";
        ctx.textAlign = "center";
        ctx.fillText("Aucune donnée spatiale enregistrée sur cette ancienne run.", cw / 2, ch / 2 - 6);
        ctx.font = "600 12px 'Nunito', sans-serif";
        ctx.fillText("Joue une nouvelle map (ou lance une simulation) pour activer la heatmap.", cw / 2, ch / 2 + 16);
        return;
      }

      const cellW = 512 / cols;
      const cellH = 384 / rows;

      if (effRes === "9x9") {
        for (let r = 0; r < 9; r++) {
          for (let c = 0; c < 9; c++) {
            const [notes, errors, mCnt] = pf.grid_9x9[r * 9 + c] || [0, 0, 0];
            const rate = notes > 0 ? (errors / notes) * 100 : 0;
            const x0 = cam.sx(c * cellW);
            const y0 = cam.sy(r * cellH);
            const bw = cam.sr(cellW);
            const bh = cam.sr(cellH);
            ctx.fillStyle = cellFillColor(notes, rate);
            ctx.fillRect(x0 + 1, y0 + 1, bw - 2, bh - 2);

            if (notes > 0) {
              ctx.textAlign = "center";
              ctx.fillStyle = cellTextColor(notes, rate);
              ctx.font = "900 11px 'Exo 2', sans-serif";
              ctx.fillText(`${rate.toFixed(0)}%`, x0 + bw / 2, y0 + bh / 2 + 1);
              ctx.fillStyle = "rgba(255,255,255,0.55)";
              ctx.font = "700 8px 'JetBrains Mono', monospace";
              ctx.fillText(`${errors}/${notes}`, x0 + bw / 2, y0 + bh - 4);
            }
          }
        }
        // Lignes de séparation 3x3 un peu plus marquées par-dessus le 9x9 pour garder les repères
        ctx.strokeStyle = "rgba(255,255,255,0.20)";
        ctx.lineWidth = 1.2;
        for (let i = 1; i < 3; i++) {
          ctx.beginPath();
          ctx.moveTo(cam.sx((512 / 3) * i), cam.sy(0));
          ctx.lineTo(cam.sx((512 / 3) * i), cam.sy(384));
          ctx.stroke();
          ctx.beginPath();
          ctx.moveTo(cam.sx(0), cam.sy((384 / 3) * i));
          ctx.lineTo(cam.sx(512), cam.sy((384 / 3) * i));
          ctx.stroke();
        }
      } else {
        const grid = effRes === "6x4" ? pf.grid_6x4 : (pf.grid_3x3 || []);
        const isFine = effRes === "6x4";
        grid.forEach((cell) => {
          const x0 = cam.sx(cell.col * cellW);
          const y0 = cam.sy(cell.row * cellH);
          const bw = cam.sr(cellW);
          const bh = cam.sr(cellH);
          const rate = Number(cell.error_rate_pct || 0);
          ctx.fillStyle = cellFillColor(cell.notes, rate);
          ctx.fillRect(x0 + 1.5, y0 + 1.5, bw - 3, bh - 3);

          // Surbrillance au survol en mode 3x3 (cliquable pour diviser en 9 sous-zones !)
          if (!isFine) {
            pfHeatmapHitBoxes.push({ x: x0, y: y0, w: bw, h: bh, row: cell.row, col: cell.col, label: cell.label });
            if (pfHoverCell && pfHoverCell.row === cell.row && pfHoverCell.col === cell.col) {
              ctx.strokeStyle = "#ff66aa";
              ctx.lineWidth = 2;
              ctx.strokeRect(x0 + 2, y0 + 2, bw - 4, bh - 4);
            }
          }

          const tag = cell.code || cell.label || "";
          ctx.textAlign = "left";
          ctx.fillStyle = "rgba(255,255,255,0.45)";
          ctx.font = isFine ? "700 9px 'JetBrains Mono', monospace" : "700 10px 'Nunito', sans-serif";
          ctx.fillText(tag, x0 + 6, y0 + 14);

          if (!isFine && has9x9) {
            ctx.textAlign = "right";
            ctx.fillStyle = "rgba(255,255,255,0.28)";
            ctx.font = "700 9px 'Nunito', sans-serif";
            ctx.fillText("⊕", x0 + bw - 6, y0 + 14);
          }

          ctx.textAlign = "center";
          ctx.fillStyle = cellTextColor(cell.notes, rate);
          ctx.font = isFine ? "900 16px 'Exo 2', sans-serif" : "900 21px 'Exo 2', sans-serif";
          ctx.fillText(cell.notes > 0 ? `${rate.toFixed(0)}%` : "—", x0 + bw / 2, y0 + bh / 2 + 5);

          if (cell.notes > 0) {
            ctx.fillStyle = "rgba(255,255,255,0.65)";
            ctx.font = isFine ? "700 9px 'JetBrains Mono', monospace" : "700 10.5px 'JetBrains Mono', monospace";
            const txt = isFine
              ? `${cell.errors}/${cell.notes}${cell.misses ? ` · ${cell.misses}m` : ""}`
              : `${cell.errors} err · ${cell.misses}m / ${cell.notes}n`;
            ctx.fillText(txt, x0 + bw / 2, y0 + bh - 10);
          }
        });
      }

      // Superpose les points de miss (cliquables pour lancer le Replay directement !)
      missPts.forEach((pt, idx) => {
        const px = cam.sx(pt.x);
        const py = cam.sy(pt.y);
        const col = pt.cause === "aim" ? "#ff66aa" : (pt.cause === "notelock" ? "#ffaa33" : "#66ccff");
        ctx.beginPath();
        ctx.arc(px, py, 6.5, 0, Math.PI * 2);
        ctx.fillStyle = col;
        ctx.globalAlpha = 0.92;
        ctx.fill();
        ctx.globalAlpha = 1;
        ctx.lineWidth = 2;
        ctx.strokeStyle = "#ffffff";
        ctx.stroke();
        pfMissHitDots.push({ x: px, y: py, r: 10, missIdx: idx });
      });

      const unavailableMsg = (pfGridRes !== effRes) ? " (nouvelle run requise pour " + pfGridRes + ")" : "";
      ctx.fillStyle = "rgba(255,255,255,0.58)";
      ctx.font = "700 10px 'JetBrains Mono', monospace";
      ctx.textAlign = "left";
      ctx.fillText(`Grille ${cols}×${rows} (${cols * rows} sections)${unavailableMsg}`, 10, 14);
      return;
    }

    // ==================== MODE REPLAY DE MISS ====================
    if (!misses.length) {
      const cam = makeCamera(-24, -24, 560, 432);
      drawPlayfieldFrame(cam, FINE_COLS, FINE_ROWS);
      ctx.fillStyle = "#88dd55";
      ctx.font = "800 15px 'Exo 2', sans-serif";
      ctx.textAlign = "center";
      ctx.fillText("0 miss sur cette run !", cw / 2, ch / 2);
      return;
    }

    const m = misses[selectedMissIdx] || misses[0];
    if (m.obj_x == null || m.obj_y == null) {
      const cam = makeCamera(-24, -24, 560, 432);
      drawPlayfieldFrame(cam, FINE_COLS, FINE_ROWS);
      ctx.fillStyle = "#9b8cb6";
      ctx.font = "700 13.5px 'Nunito', sans-serif";
      ctx.textAlign = "center";
      ctx.fillText("Ce miss provient d'une ancienne run sans coordonnées 512×384.", cw / 2, ch / 2 - 8);
      ctx.fillText("Joue une nouvelle map (ou lance une simulation) pour voir le replay curseur.", cw / 2, ch / 2 + 14);
      return;
    }

    // Rassemble tous les points impliqués (note ratée, note précédente, curseur, trajectoire)
    const allPts = [{ x: m.obj_x, y: m.obj_y }];
    if (m.prev_x != null && m.prev_y != null) allPts.push({ x: m.prev_x, y: m.prev_y });
    if (m.cursor_x != null && m.cursor_y != null) allPts.push({ x: m.cursor_x, y: m.cursor_y });
    const trail = Array.isArray(m.trail) ? m.trail : [];
    trail.forEach((tp) => allPts.push({ x: tp[0], y: tp[1] }));

    // Détermine les petites sections (6x4) touchées pour les assembler visuellement
    const cellW = 512 / FINE_COLS;
    const cellH = 384 / FINE_ROWS;
    let cMin = FINE_COLS - 1, cMax = 0, rMin = FINE_ROWS - 1, rMax = 0;
    allPts.forEach((pt) => {
      const c = Math.max(0, Math.min(FINE_COLS - 1, Math.floor(pt.x / cellW)));
      const r = Math.max(0, Math.min(FINE_ROWS - 1, Math.floor(pt.y / cellH)));
      if (c < cMin) cMin = c;
      if (c > cMax) cMax = c;
      if (r < rMin) rMin = r;
      if (r > rMax) rMax = r;
    });
    const assembledBox = { cMin, cMax, rMin, rMax };
    const assembledLabel = (cMin === cMax && rMin === rMax)
      ? `Section ${COL_LETTERS[cMin]}${rMin + 1}`
      : `Sections ${COL_LETTERS[cMin]}${rMin + 1}–${COL_LETTERS[cMax]}${rMax + 1}`;

    // Calcule le cadrage caméra (Zoom sur les sections assemblées OU Écran entier avec grande marge)
    let minX = Math.min(...allPts.map((p) => p.x)) - cr - 34;
    let maxX = Math.max(...allPts.map((p) => p.x)) + cr + 34;
    let minY = Math.min(...allPts.map((p) => p.y)) - cr - 34;
    let maxY = Math.max(...allPts.map((p) => p.y)) + cr + 34;

    let cam;
    let zoomFactor = 1.0;
    if (pfZoomMode === "auto") {
      // Étend doucement aux bordures des sections assemblées tout en incluant le dépassement hors-bord
      minX = Math.min(minX, cMin * cellW - 14);
      maxX = Math.max(maxX, (cMax + 1) * cellW + 14);
      minY = Math.min(minY, rMin * cellH - 14);
      maxY = Math.max(maxY, (rMax + 1) * cellH + 14);

      // Largeur/hauteur minimales pour garder du contexte lisible (~2.5x max zoom)
      const minW = 215;
      const minH = 162;
      let vw = Math.max(minW, maxX - minX);
      let vh = Math.max(minH, maxY - minY);
      // Aligne sur le ratio 4:3 du canvas
      if (vw / vh < 4 / 3) {
        const nw = vh * (4 / 3);
        minX -= (nw - vw) / 2;
        vw = nw;
      } else {
        const nh = vw / (4 / 3);
        minY -= (nh - vh) / 2;
        vh = nh;
      }
      cam = makeCamera(minX, minY, vw, vh);
      zoomFactor = Math.max(1.0, 512 / vw);
    } else {
      // Vue Playfield entier aux proportions réalistes osu!lazer (marges autour du 512x384 pour une taille de cercle fidèle au jeu)
      const padX = Math.max(115, cr + 28, -Math.min(...allPts.map((p) => p.x)) + cr + 18, Math.max(...allPts.map((p) => p.x)) - 512 + cr + 18);
      const padY = Math.max(48, cr + 20, -Math.min(...allPts.map((p) => p.y)) + cr + 18, Math.max(...allPts.map((p) => p.y)) - 384 + cr + 18);
      cam = makeCamera(-padX, -padY, 512 + padX * 2, 384 + padY * 2);
      zoomFactor = 1.0;
    }

    drawPlayfieldFrame(cam, FINE_COLS, FINE_ROWS, assembledBox);

    const ox = cam.sx(m.obj_x);
    const oy = cam.sy(m.obj_y);
    const rPx = cam.sr(cr);
    // Sur osu!, l'anneau visible est ~92% de la hitbox cliquable (les 8% externes sont la marge du contour)
    const rVis = Math.max(3, rPx * 0.92);

    // Note précédente (n-1) à la MÊME taille CS exacte + flèche pointillée vers la note ratée
    if (m.prev_x != null && m.prev_y != null) {
      const px = cam.sx(m.prev_x);
      const py = cam.sy(m.prev_y);
      ctx.save();
      ctx.setLineDash([6, 6]);
      ctx.strokeStyle = "rgba(255,255,255,0.28)";
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.moveTo(px, py);
      ctx.lineTo(ox, oy);
      ctx.stroke();
      ctx.restore();

      ctx.beginPath();
      ctx.arc(px, py, rVis, 0, Math.PI * 2);
      ctx.fillStyle = "rgba(102, 204, 255, 0.13)";
      ctx.fill();
      ctx.lineWidth = 2;
      ctx.strokeStyle = "rgba(102, 204, 255, 0.65)";
      ctx.stroke();

      ctx.fillStyle = "#99ddff";
      ctx.font = "800 12px 'Exo 2', sans-serif";
      ctx.textAlign = "center";
      ctx.fillText("n-1", px, py + 4);
    }

    // Limite exacte de la hitbox cliquable (très fine en pointillé) + anneau visuel osu! (92%)
    ctx.save();
    ctx.setLineDash([3, 3]);
    ctx.beginPath();
    ctx.arc(ox, oy, rPx, 0, Math.PI * 2);
    ctx.strokeStyle = "rgba(255, 85, 102, 0.35)";
    ctx.lineWidth = 1;
    ctx.stroke();
    ctx.restore();

    ctx.beginPath();
    ctx.arc(ox, oy, rVis, 0, Math.PI * 2);
    ctx.fillStyle = "rgba(255, 85, 102, 0.18)";
    ctx.fill();
    ctx.lineWidth = 2.5;
    ctx.strokeStyle = "#ff5566";
    ctx.stroke();

    // Centre exact de la note
    ctx.beginPath();
    ctx.arc(ox, oy, 3.5, 0, Math.PI * 2);
    ctx.fillStyle = "#ffffff";
    ctx.fill();

    // Trajectoire curseur animée (bleu = avant t=0, orange = après t=0)
    if (trail.length >= 2) {
      const visibleCount = Math.max(2, Math.ceil(trail.length * pfAnimProgress));
      for (let i = 1; i < visibleCount; i++) {
        const p0 = trail[i - 1];
        const p1 = trail[i];
        const frac = i / Math.max(1, trail.length - 1);
        ctx.beginPath();
        ctx.moveTo(cam.sx(p0[0]), cam.sy(p0[1]));
        ctx.lineTo(cam.sx(p1[0]), cam.sy(p1[1]));
        ctx.strokeStyle = p1[2] <= 0 ? `rgba(102, 204, 255, ${0.42 + frac * 0.58})` : "rgba(255, 170, 51, 0.92)";
        ctx.lineWidth = 2.8 + frac * 1.6;
        ctx.lineCap = "round";
        ctx.stroke();
      }
      const head = trail[visibleCount - 1];
      ctx.beginPath();
      ctx.arc(cam.sx(head[0]), cam.sy(head[1]), 5.5, 0, Math.PI * 2);
      ctx.fillStyle = "#ff66aa";
      ctx.fill();
      ctx.strokeStyle = "#ffffff";
      ctx.lineWidth = 1.8;
      ctx.stroke();
    }

    // Position exacte du curseur à t = 0 ms avec placement intelligent du label (jamais coupé !)
    if (m.cursor_x != null && m.cursor_y != null && pfAnimProgress >= 0.65) {
      const cxp = cam.sx(m.cursor_x);
      const cyp = cam.sy(m.cursor_y);

      ctx.save();
      ctx.setLineDash([4, 3]);
      ctx.strokeStyle = "rgba(255, 102, 170, 0.78)";
      ctx.lineWidth = 1.8;
      ctx.beginPath();
      ctx.moveTo(cxp, cyp);
      ctx.lineTo(ox, oy);
      ctx.stroke();
      ctx.restore();

      ctx.beginPath();
      ctx.arc(cxp, cyp, 7, 0, Math.PI * 2);
      ctx.fillStyle = "#ff66aa";
      ctx.fill();
      ctx.lineWidth = 2.2;
      ctx.strokeStyle = "#ffffff";
      ctx.stroke();

      const lblText = m.dist_px != null && m.dist_px > cr
        ? `Curseur t=0 (+${Math.round(m.dist_px - cr)}px)`
        : "Curseur (t=0)";
      ctx.font = "800 10.5px 'JetBrains Mono', monospace";
      const tw = ctx.measureText(lblText).width;
      const lx = Math.max(tw / 2 + 8, Math.min(cw - tw / 2 - 8, cxp));
      const ly = cyp < 44 ? cyp + 22 : cyp - 13;

      // Petit fond pilule sombre pour une lisibilité parfaite
      ctx.fillStyle = "rgba(16, 12, 27, 0.85)";
      ctx.beginPath();
      ctx.roundRect(lx - tw / 2 - 6, ly - 11, tw + 12, 16, 6);
      ctx.fill();
      ctx.fillStyle = "#ffffff";
      ctx.textAlign = "center";
      ctx.fillText(lblText, lx, ly + 1);
    }

    // Bandeau HUD discret en haut (jamais masqué par le replay)
    const hudText = `${assembledLabel} · ${pfZoomMode === "auto" ? `Zoom ${zoomFactor.toFixed(1)}×` : "Écran entier"} · CS ${cr.toFixed(1)} px · ${causeLabelFr(m.cause, m.sub_cause)}`;
    ctx.font = "700 10.5px 'JetBrains Mono', monospace";
    const hudW = ctx.measureText(hudText).width;
    ctx.fillStyle = "rgba(16, 12, 27, 0.82)";
    ctx.beginPath();
    ctx.roundRect(8, 7, hudW + 16, 20, 7);
    ctx.fill();
    ctx.fillStyle = "rgba(255,255,255,0.88)";
    ctx.textAlign = "left";
    ctx.fillText(hudText, 16, 20);

    // Légende couleur trajectoire en bas à droite
    ctx.fillStyle = "rgba(16, 12, 27, 0.78)";
    ctx.beginPath();
    ctx.roundRect(cw - 178, ch - 25, 170, 19, 6);
    ctx.fill();
    ctx.font = "700 9.5px 'Nunito', sans-serif";
    ctx.fillStyle = "#66ccff";
    ctx.fillText("━ Avant t=0", cw - 170, ch - 12);
    ctx.fillStyle = "#ffaa33";
    ctx.fillText("━ Après t=0", cw - 94, ch - 12);
  }

  function renderPatternList(container, patterns) {
    const keys = ["jump", "burst_stream", "slider", "reading", "normal"];
    const active = keys
      .map((k) => ({ key: k, p: patterns[k] }))
      .filter(({ p }) => p && (p.total_notes > 0 || p.errors > 0));

    let topErrKey = null;
    let maxErr = 0;
    active.forEach(({ key, p }) => {
      if (Number(p.errors || 0) > maxErr) {
        maxErr = Number(p.errors || 0);
        topErrKey = key;
      }
    });

    container.innerHTML = active.map(({ key, p }) => {
      const sr = Number(p.success_rate_pct ?? 100);
      const offVal = Number(p.mean_offset_ms || 0);
      const offSign = offVal >= 0 ? "+" : "";
      const offCls = offVal <= -6 ? "tone-early" : (offVal >= 6 ? "tone-late" : "tone-sync");
      const srCls = sr >= 92 ? "tone-sync" : (sr >= 82 ? "tone-late" : "tone-alert");

      const tot = Math.max(1, Number(p.total_notes || 0));
      const c100 = Number(p.c100 || 0);
      const c50 = Number(p.c50 || 0);
      const cMiss = Number(p.miss || 0);
      const c300 = Math.max(0, tot - c100 - c50 - cMiss);

      const pct300 = (c300 / tot) * 100;
      const pct100 = (c100 / tot) * 100;
      const pct50 = (c50 / tot) * 100;
      const pctMiss = (cMiss / tot) * 100;

      const isHot = key === topErrKey && Number(p.errors || 0) >= 3;
      const sharePct = Number(p.error_share_pct || 0);
      const shareTag = sharePct >= 15 && Number(p.errors || 0) > 0
        ? `<span class="pattern-share-tag tabular">${isHot ? "Source #1 · " : ""}${sharePct.toFixed(0)}% des erreurs</span>`
        : "";

      const extraSlider = key === "slider" && (p.slider_breaks || p.missed_slider_ends)
        ? `<span class="pat-jchip"><i style="background:var(--accent)"></i>${p.slider_breaks || 0} SB${p.missed_slider_ends ? ` · ${p.missed_slider_ends} fins` : ""}</span>`
        : "";

      const segHtml = (cls, pct, label, count) => {
        if (count <= 0) return "";
        const txt = pct >= 14 ? `${Math.round(pct)}%` : "";
        const tip = `${p.label} — ${count} × ${label} (${pct.toFixed(1)}%)`;
        return `<div class="p-seg ${cls}" style="width:${Math.max(1.5, pct)}%" title="${escapeHtml(tip)}">${txt}</div>`;
      };

      return `
        <div class="pattern-row ${isHot ? "is-hotspot" : ""}">
          <div class="pattern-row-head">
            <div class="pattern-title-group">
              <span class="pattern-name">${escapeHtml(p.label)}</span>
              <span class="pattern-notes-tag tabular">${p.total_notes} notes</span>
              ${shareTag}
            </div>
            <div class="pattern-head-right tabular">
              <span class="pattern-rate ${srCls}">${sr.toFixed(1)}% OK</span>
            </div>
          </div>

          <div class="pattern-bar-stacked">
            ${segHtml("j300", pct300, "300", c300)}
            ${segHtml("j100", pct100, "100", c100)}
            ${segHtml("j50", pct50, "50", c50)}
            ${segHtml("jmiss", pctMiss, "Miss", cMiss)}
          </div>

          <div class="pattern-row-meta tabular">
            <div class="pat-judgments">
              <span class="pat-jchip"><i style="background:var(--osu-300)"></i>${c300} ×300</span>
              <span class="pat-jchip ${c100 === 0 ? "dim" : ""}"><i style="background:var(--osu-100)"></i>${c100} ×100</span>
              <span class="pat-jchip ${c50 === 0 ? "dim" : ""}"><i style="background:var(--osu-50)"></i>${c50} ×50</span>
              <span class="pat-jchip ${cMiss === 0 ? "dim" : ""}"><i style="background:var(--osu-miss)"></i>${cMiss} Miss</span>
              ${extraSlider}
            </div>
            <div class="pat-timing">
              <span class="${offCls}">Offset ${offSign}${offVal.toFixed(1)} ms</span>
              ${p.ur ? `<span>UR <b style="color:#fff">${Number(p.ur).toFixed(0)}</b></span>` : ""}
            </div>
          </div>
        </div>
      `;
    }).join("");
  }

  // ==================== GRAPHIQUE 1 : RADAR DES 4 COMPÉTENCES ====================
  function drawSkillRadar(skills) {
    const canvas = $("skill-radar-canvas");
    if (!canvas) return;
    const { ctx, w, h } = setupCanvas(canvas, 210);
    const cx = w / 2;
    const cy = h / 2 + 2;
    const r = Math.min(w, h) * 0.36;

    const axes = [
      { key: "aim", label: "AIM", angle: -Math.PI / 2, color: "#ff66aa" },
      { key: "tapping", label: "TAP", angle: 0, color: "#66ccff" },
      { key: "stamina", label: "STAM", angle: Math.PI / 2, color: "#88dd55" },
      { key: "reading", label: "READ", angle: Math.PI, color: "#b380ff" },
    ];

    // Grille concentrique (25 / 50 / 75 / 100)
    [0.25, 0.5, 0.75, 1].forEach((lvl) => {
      ctx.beginPath();
      axes.forEach((a, i) => {
        const x = cx + Math.cos(a.angle) * r * lvl;
        const y = cy + Math.sin(a.angle) * r * lvl;
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      });
      ctx.closePath();
      ctx.strokeStyle = lvl === 1 ? "rgba(255,255,255,0.14)" : "rgba(255,255,255,0.06)";
      ctx.lineWidth = 1;
      ctx.stroke();
    });

    // Axes diagonaux
    ctx.strokeStyle = "rgba(255,255,255,0.08)";
    axes.forEach((a) => {
      ctx.beginPath();
      ctx.moveTo(cx, cy);
      ctx.lineTo(cx + Math.cos(a.angle) * r, cy + Math.sin(a.angle) * r);
      ctx.stroke();
    });

    // Polygone joueur
    const pts = axes.map((a) => {
      const val = Math.max(8, Math.min(100, Number(skills[a.key] || 0))) / 100;
      return {
        x: cx + Math.cos(a.angle) * r * val,
        y: cy + Math.sin(a.angle) * r * val,
        color: a.color,
        label: a.label,
        val: Math.round(Number(skills[a.key] || 0)),
        angle: a.angle,
      };
    });

    const grad = ctx.createRadialGradient(cx, cy, 4, cx, cy, r);
    grad.addColorStop(0, "rgba(255, 102, 170, 0.42)");
    grad.addColorStop(1, "rgba(102, 204, 255, 0.16)");

    ctx.beginPath();
    pts.forEach((p, i) => (i === 0 ? ctx.moveTo(p.x, p.y) : ctx.lineTo(p.x, p.y)));
    ctx.closePath();
    ctx.fillStyle = grad;
    ctx.fill();
    ctx.strokeStyle = "#ff85bc";
    ctx.lineWidth = 2.4;
    ctx.stroke();

    // Sommets + labels
    ctx.font = "800 11px 'Nunito', sans-serif";
    pts.forEach((p) => {
      ctx.fillStyle = p.color;
      ctx.beginPath();
      ctx.arc(p.x, p.y, 4.5, 0, Math.PI * 2);
      ctx.fill();
      ctx.strokeStyle = "#201a1e";
      ctx.lineWidth = 1.8;
      ctx.stroke();

      const lx = cx + Math.cos(p.angle) * (r + 18);
      const ly = cy + Math.sin(p.angle) * (r + 16);
      ctx.fillStyle = "#dfd6dc";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(p.label, lx, ly);
    });
  }

  // ==================== GRAPHIQUE 2 : TIMELINE INTERACTIVE (INLINE + GRAND FORMAT) ====================
  function computeSliceStats(pts, clockRate = 1.0) {
    let c300 = 0, c100 = 0, c50 = 0, cMiss = 0;
    const offs = [];
    for (const p of pts) {
      if (p.j === "300") c300++;
      else if (p.j === "100") c100++;
      else if (p.j === "50") c50++;
      else if (p.j === "miss" || p.j === "sliderbreak") cMiss++;
      if (p.off !== null && p.off !== undefined) offs.push(Number(p.off));
    }
    let ur = 0;
    let mean = 0;
    if (offs.length >= 2) {
      mean = offs.reduce((a, b) => a + b, 0) / offs.length;
      const variance = offs.reduce((acc, v) => acc + (v - mean) ** 2, 0) / offs.length;
      ur = (Math.sqrt(variance) * 10.0) / Math.max(0.5, clockRate || 1.0);
    } else if (offs.length === 1) {
      mean = offs[0];
    }
    return { count: pts.length, c300, c100, c50, cMiss, ur, mean };
  }

  function renderTimelineCanvas(canvas, report, opts = {}) {
    if (!canvas || !report) return [];
    const detailed = Boolean(opts.detailed);
    const jFilter = opts.jFilter || "all";
    const pFilter = opts.pFilter || "all";
    const showTrend = opts.showTrend !== false;
    const zoom = Math.max(1, Math.min(16, Number(opts.zoom || 1)));
    const hoverIdx = opts.hoverIdx ?? -1;

    const fixedH = detailed ? Math.max(320, Math.round(canvas.parentElement?.getBoundingClientRect().height || 520)) : 236;
    const { ctx, w, h } = setupCanvas(canvas, fixedH);

    const rawPts = report.timeline_points || [];
    const sum = report.summary || {};
    const hw300 = Number(sum.hit_window_300_ms || 35);
    const hw100 = Number(sum.hit_window_100_ms || 80);
    const maxY = Math.max(85, Math.min(135, hw100 * 1.18));
    const padL = detailed ? 56 : 48;
    const padR = detailed ? 22 : 16;
    const padT = detailed ? 24 : 18;
    const padB = detailed ? 32 : 26;
    const plotW = w - padL - padR;
    const plotH = h - padT - padB;
    const yFor = (ms) => padT + plotH * (0.5 - Math.max(-maxY, Math.min(maxY, ms)) / (2 * maxY));

    // Bandes ±100 (vert osu!) et ±300 (cyan osu!)
    ctx.fillStyle = "rgba(136, 221, 85, 0.06)";
    ctx.fillRect(padL, yFor(hw100), plotW, yFor(-hw100) - yFor(hw100));
    ctx.fillStyle = "rgba(102, 204, 255, 0.11)";
    ctx.fillRect(padL, yFor(hw300), plotW, yFor(-hw300) - yFor(hw300));

    // Lignes horizontales de référence
    const yRefs = [
      { val: 0, color: "rgba(255,255,255,0.28)", dash: [] },
      { val: hw300, color: "rgba(102, 204, 255, 0.32)", dash: [4, 4] },
      { val: -hw300, color: "rgba(102, 204, 255, 0.32)", dash: [4, 4] },
    ];
    if (detailed) {
      yRefs.push(
        { val: hw100, color: "rgba(136, 221, 85, 0.22)", dash: [3, 5] },
        { val: -hw100, color: "rgba(136, 221, 85, 0.22)", dash: [3, 5] },
      );
    }
    yRefs.forEach(({ val, color, dash }) => {
      const y = yFor(val);
      ctx.save();
      ctx.setLineDash(dash);
      ctx.strokeStyle = color;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(w - padR, y);
      ctx.stroke();
      ctx.restore();
    });

    // Labels axe Y
    ctx.font = `${detailed ? 11.5 : 10.5}px 'JetBrains Mono', monospace`;
    ctx.textAlign = "right";
    ctx.fillStyle = "#8e7f89";
    ctx.fillText(`+${Math.round(maxY)}`, padL - 8, padT + 7);
    ctx.fillText(`-${Math.round(maxY)}`, padL - 8, h - padB);
    if (detailed) {
      ctx.fillStyle = "#66ccff";
      ctx.fillText(`+${Math.round(hw300)}`, padL - 8, yFor(hw300) + 3);
      ctx.fillText(`-${Math.round(hw300)}`, padL - 8, yFor(-hw300) + 3);
      ctx.fillStyle = "#88dd55";
      ctx.fillText(`+${Math.round(hw100)}`, padL - 8, yFor(hw100) + 3);
      ctx.fillText(`-${Math.round(hw100)}`, padL - 8, yFor(-hw100) + 3);
    }
    ctx.fillStyle = "#ffffff";
    ctx.fillText("0 ms", padL - 8, yFor(0) + 3);

    if (!rawPts.length) {
      ctx.fillStyle = "#786a73";
      ctx.textAlign = "center";
      ctx.fillText("Aucune donnée temporelle", w / 2, h / 2);
      return [];
    }

    const absMinT = Number(rawPts[0].t || 0);
    const absMaxT = Math.max(absMinT + 1, Number(rawPts[rawPts.length - 1].t || absMinT + 1));
    const totalDur = absMaxT - absMinT;
    const span = totalDur / zoom;
    const halfSpan = span / 2;
    const centerFrac = Math.max(halfSpan / totalDur, Math.min(1 - halfSpan / totalDur, Number(opts.centerFrac ?? 0.5)));
    if (detailed) tlModal.centerFrac = centerFrac;

    const viewMinT = absMinT + centerFrac * totalDur - halfSpan;
    const viewMaxT = viewMinT + span;
    const xFor = (t) => padL + ((t - viewMinT) / Math.max(0.01, viewMaxT - viewMinT)) * plotW;

    // Courbe de difficulté (Diffspikes / Strain) en arrière-plan
    const strainCurve = Array.isArray(report.strain_curve) ? report.strain_curve : [];
    if (strainCurve.length >= 2) {
      ctx.save();
      ctx.beginPath();
      ctx.rect(padL, padT, plotW, plotH);
      ctx.clip();

      const baseY = padT + plotH;
      const maxH = plotH * 0.42;
      ctx.beginPath();
      let started = false;
      let lastX = padL;
      for (const [stSec, stVal] of strainCurve) {
        const px = xFor(stSec);
        const py = baseY - (Math.max(0, Math.min(100, stVal)) / 100) * maxH;
        if (!started) {
          ctx.moveTo(px, baseY);
          ctx.lineTo(px, py);
          started = true;
        } else {
          ctx.lineTo(px, py);
        }
        lastX = px;
      }
      if (started) {
        ctx.lineTo(lastX, baseY);
        ctx.closePath();
        const grad = ctx.createLinearGradient(0, baseY - maxH, 0, baseY);
        grad.addColorStop(0, "rgba(180, 138, 255, 0.28)");
        grad.addColorStop(1, "rgba(180, 138, 255, 0.03)");
        ctx.fillStyle = grad;
        ctx.fill();

        // Fin liseré supérieur sur les pics
        ctx.beginPath();
        strainCurve.forEach(([stSec, stVal], idx) => {
          const px = xFor(stSec);
          const py = baseY - (Math.max(0, Math.min(100, stVal)) / 100) * maxH;
          if (idx === 0) ctx.moveTo(px, py);
          else ctx.lineTo(px, py);
        });
        ctx.strokeStyle = "rgba(180, 138, 255, 0.48)";
        ctx.lineWidth = 1.4;
        ctx.stroke();
      }
      ctx.restore();
    }

    // Grille verticale + ticks temps axe X (en secondes réelles !)
    const tickCount = detailed ? Math.min(12, Math.max(6, Math.floor(plotW / 110))) : 4;
    ctx.textAlign = "center";
    for (let i = 0; i <= tickCount; i++) {
      const f = i / tickCount;
      const tVal = viewMinT + (viewMaxT - viewMinT) * f;
      const x = padL + plotW * f;
      if (detailed && i > 0 && i < tickCount) {
        ctx.strokeStyle = "rgba(255, 255, 255, 0.045)";
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(x, padT);
        ctx.lineTo(x, h - padB);
        ctx.stroke();
      }
      ctx.fillStyle = "#8e7f89";
      ctx.fillText(formatSeconds(tVal - absMinT, span < 20), x, h - (detailed ? 9 : 7));
    }

    // Filtrage des points dans la fenêtre visible
    const visibleRaw = rawPts.filter((p) => p.t >= viewMinT - 0.5 && p.t <= viewMaxT + 0.5);
    const pts = visibleRaw.filter((p) => {
      if (jFilter === "errors" && p.j === "300") return false;
      if (jFilter === "miss" && p.j !== "miss" && p.j !== "sliderbreak") return false;
      if (pFilter !== "all" && (p.p || "normal") !== pFilter) return false;
      return true;
    });

    // Mise à jour stats de la zone visible dans la modale
    if (detailed) {
      $("tl-zoom-range").textContent = `${formatSeconds(viewMinT - absMinT)} – ${formatSeconds(viewMaxT - absMinT)} (${zoom.toFixed(1)}×)`;
      const st = computeSliceStats(pts, Number((report.metadata || {}).clock_rate || 1.0));
      $("tl-stat-notes").textContent = `${st.count} notes`;
      $("tl-stat-ur").textContent = st.ur.toFixed(1);
      const offEl = $("tl-stat-off");
      offEl.textContent = `${st.mean >= 0 ? "+" : ""}${st.mean.toFixed(1)} ms`;
      offEl.className = st.mean <= -4 ? "tone-early" : (st.mean >= 4 ? "tone-late" : "tone-sync");
      $("tl-stat-hits").textContent = `${st.c300} / ${st.c100} / ${st.c50} / ${st.cMiss}`;
    }

    // Clipping de la zone de tracé
    ctx.save();
    ctx.beginPath();
    ctx.rect(padL, padT - 4, plotW, plotH + 8);
    ctx.clip();

    const hitCache = [];
    const baseRad300 = detailed ? (zoom >= 3 ? 4.0 : 3.2) : 2.5;
    const baseRadErr = detailed ? (zoom >= 3 ? 5.6 : 4.8) : 4.0;

    pts.forEach((p, idx) => {
      const x = xFor(p.t);
      const isHovered = idx === hoverIdx;
      if (p.j === "miss" || p.j === "sliderbreak") {
        ctx.strokeStyle = isHovered ? "#ff99a8" : "rgba(255, 85, 102, 0.72)";
        ctx.lineWidth = isHovered ? 2.8 : (detailed ? 1.8 : 1.5);
        ctx.beginPath();
        ctx.moveTo(x, padT + 4);
        ctx.lineTo(x, h - padB - 4);
        ctx.stroke();

        ctx.fillStyle = "#ff5566";
        ctx.beginPath();
        ctx.arc(x, padT + 4, detailed ? 4.2 : 3.2, 0, Math.PI * 2);
        ctx.fill();

        hitCache.push({ x, y: yFor(0), pt: p, relSec: p.t - absMinT });
        return;
      }
      if (p.off === null || p.off === undefined) return;
      const y = yFor(p.off);
      ctx.fillStyle = p.j === "300" ? "rgba(102, 204, 255, 0.9)" : (p.j === "100" ? "#88dd55" : "#ffaa33");
      const rad = isHovered ? (detailed ? 7.2 : 5.5) : (p.j === "300" ? baseRad300 : baseRadErr);
      ctx.beginPath();
      ctx.arc(x, y, rad, 0, Math.PI * 2);
      ctx.fill();
      if (isHovered) {
        ctx.strokeStyle = "#ffffff";
        ctx.lineWidth = 2;
        ctx.stroke();
      }
      hitCache.push({ x, y, pt: p, relSec: p.t - absMinT });
    });

    // Courbe de tendance moyenne glissante
    if (showTrend) {
      const trendSource = pFilter === "all" ? visibleRaw : pts;
      const validPts = trendSource.filter((p) => p.off !== null && p.off !== undefined);
      if (validPts.length >= 6) {
        ctx.strokeStyle = "#ff66aa";
        ctx.lineWidth = detailed ? 2.6 : 2.3;
        ctx.beginPath();
        const win = detailed ? Math.max(6, Math.min(12, Math.round(validPts.length / 18))) : 10;
        for (let i = 0; i < validPts.length; i++) {
          const slice = validPts.slice(Math.max(0, i - win + 1), i + 1);
          const avg = slice.reduce((a, b) => a + b.off, 0) / slice.length;
          const x = xFor(validPts[i].t);
          const y = yFor(avg);
          if (i === 0) ctx.moveTo(x, y);
          else ctx.lineTo(x, y);
        }
        ctx.stroke();
      }
    }

    // Crosshair hover (vertical + horizontal en mode détaillé)
    if (hoverIdx >= 0 && hitCache[hoverIdx]) {
      const target = hitCache[hoverIdx];
      ctx.setLineDash([3, 3]);
      ctx.strokeStyle = "rgba(255,255,255,0.34)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(target.x, padT);
      ctx.lineTo(target.x, h - padB);
      if (detailed && target.pt.off !== null && target.pt.off !== undefined) {
        ctx.moveTo(padL, target.y);
        ctx.lineTo(w - padR, target.y);
      }
      ctx.stroke();
    }

    ctx.restore();
    return hitCache;
  }

  function drawTimeline(report, hoverIdx = -1) {
    timelineHitCache = renderTimelineCanvas($("timeline-canvas"), report, {
      detailed: false,
      jFilter: timelineFilter,
      pFilter: "all",
      showTrend: true,
      zoom: 1,
      hoverIdx,
    });
  }

  function drawModalTimeline(hoverIdx = -1) {
    if (!tlModal.open || !currentReport) return;
    modalTimelineHitCache = renderTimelineCanvas($("timeline-modal-canvas"), currentReport, {
      detailed: true,
      jFilter: tlModal.jFilter,
      pFilter: tlModal.pFilter,
      showTrend: tlModal.showTrend,
      zoom: tlModal.zoom,
      centerFrac: tlModal.centerFrac,
      hoverIdx,
    });
  }

  function openTimelineModal() {
    if (!currentReport) return;
    tlModal.open = true;
    tlModal.zoom = 1.0;
    tlModal.centerFrac = 0.5;
    const meta = currentReport.metadata || {};
    $("tl-modal-title").textContent = `${meta.title || "Chronologie"} [${meta.version || "?"}] — Hit Errors`;
    $("timeline-modal").classList.remove("hidden");
    requestAnimationFrame(() => drawModalTimeline());
  }

  function closeTimelineModal() {
    tlModal.open = false;
    tlModal.dragging = false;
    $("timeline-modal").classList.add("hidden");
    $("timeline-modal-tooltip").classList.add("hidden");
  }

  // ==================== GRAPHIQUE 3 : HISTOGRAMME DISTRIBUTION TIMING ====================
  function drawHistogram(report) {
    const canvas = $("histogram-canvas");
    if (!canvas) return;
    const { ctx, w, h } = setupCanvas(canvas, 170);

    const pts = (report.timeline_points || []).filter((p) => p.off !== null && p.off !== undefined);
    const sum = report.summary || {};
    $("hist-ur-badge").textContent = `UR ${Number(sum.global_ur || 0).toFixed(1)}`;

    if (!pts.length) {
      $("hist-early-pct").textContent = "0%";
      $("hist-sync-pct").textContent = "0%";
      $("hist-late-pct").textContent = "0%";
      ctx.fillStyle = "#555e6f";
      ctx.font = "11px 'JetBrains Mono', monospace";
      ctx.textAlign = "center";
      ctx.fillText("Pas assez d'événements", w / 2, h / 2);
      return;
    }

    const offsets = pts.map((p) => Number(p.off));
    const earlyCnt = offsets.filter((o) => o < -5).length;
    const lateCnt = offsets.filter((o) => o > 5).length;
    const syncCnt = offsets.length - earlyCnt - lateCnt;
    $("hist-early-pct").textContent = `${Math.round((earlyCnt / offsets.length) * 100)}%`;
    $("hist-sync-pct").textContent = `${Math.round((syncCnt / offsets.length) * 100)}%`;
    $("hist-late-pct").textContent = `${Math.round((lateCnt / offsets.length) * 100)}%`;

    const range = 70; // -70ms .. +70ms
    const binsCount = 28;
    const binSize = (range * 2) / binsCount;
    const bins = new Array(binsCount).fill(0);

    offsets.forEach((o) => {
      const idx = Math.floor((o + range) / binSize);
      if (idx >= 0 && idx < binsCount) bins[idx]++;
    });

    const maxBin = Math.max(1, ...bins);
    const padL = 12, padR = 12, padT = 16, padB = 24;
    const plotW = w - padL - padR;
    const plotH = h - padT - padB;
    const barW = plotW / binsCount;

    // Ligne zéro centrale
    const zeroX = padL + plotW * 0.5;
    ctx.strokeStyle = "rgba(255,255,255,0.16)";
    ctx.setLineDash([3, 3]);
    ctx.beginPath();
    ctx.moveTo(zeroX, padT);
    ctx.lineTo(zeroX, h - padB);
    ctx.stroke();
    ctx.setLineDash([]);

    // Barres de distribution (palette osu!)
    bins.forEach((cnt, i) => {
      if (!cnt) return;
      const centerMs = -range + (i + 0.5) * binSize;
      const bh = (cnt / maxBin) * plotH;
      const x = padL + i * barW + 1;
      const y = padT + plotH - bh;
      ctx.fillStyle = centerMs < -8
        ? "rgba(102, 204, 255, 0.82)"
        : centerMs > 8
          ? "rgba(255, 170, 51, 0.82)"
          : "rgba(136, 221, 85, 0.88)";
      ctx.beginPath();
      ctx.roundRect(x, y, Math.max(2, barW - 2), bh, [4, 4, 0, 0]);
      ctx.fill();
    });

    // Ligne de moyenne
    const meanMs = Number(sum.mean_offset_ms || 0);
    const clampedMean = Math.max(-range, Math.min(range, meanMs));
    const meanX = padL + ((clampedMean + range) / (range * 2)) * plotW;
    ctx.strokeStyle = "#ff66aa";
    ctx.lineWidth = 2.2;
    ctx.beginPath();
    ctx.moveTo(meanX, padT);
    ctx.lineTo(meanX, h - padB);
    ctx.stroke();

    // Axe X labels
    ctx.fillStyle = "#6c7689";
    ctx.font = "10px 'JetBrains Mono', monospace";
    ctx.textAlign = "left";
    ctx.fillText(`-${range}ms`, padL, h - 6);
    ctx.textAlign = "center";
    ctx.fillText("0", zeroX, h - 6);
    ctx.textAlign = "right";
    ctx.fillText(`+${range}ms`, w - padR, h - 6);
  }

  // ==================== ONGLET 2 : RÉCAP DE SESSION ====================
  async function loadSessionRecap(index = null) {
    const sel = $("session-select");
    const chosenIdx = index !== null ? index : Number(sel.value || 0);
    const incSim = $("chk-include-sim").checked;
    const [recap, goals] = await Promise.all([
      fetch(`/api/session/recap?session_index=${chosenIdx}&include_simulation=${incSim}`).then((r) => r.json()),
      fetch(`/api/goals?session_index=${chosenIdx}&include_simulation=${incSim}`).then((r) => r.json()),
    ]);
    sessionAskHistory = [];
    renderAskThread("session", sessionAskHistory);
    renderSessionRecap(recap);
    renderSessionGoals(goals);
  }

  function renderSessionGoals(data) {
    goalsData = data;
    const grid = $("session-goals-grid");
    const pill = $("goals-summary-pill");
    if (!grid) return;
    const goals = data?.goals || [];
    if (pill) {
      pill.textContent = `${data?.completed_count || 0} / ${data?.total_count || goals.length} validés`;
    }
    if (!goals.length) {
      grid.innerHTML = '<div class="tone-muted" style="font-size:13px;">Aucun objectif actif. Clique sur « Régénérer » ou « + Objectif ».</div>';
      return;
    }
    grid.innerHTML = goals.map((g) => {
      const done = Boolean(g.completed);
      const pct = Math.min(100, Math.max(0, Number(g.pct || 0)));
      const mapsTxt = (g.matched_maps || []).length ? g.matched_maps.slice(0, 2).join(", ") : "En cours sur cette session";
      return `
        <article class="goal-card ${done ? "done" : ""}">
          <div class="goal-card-top">
            <h4>${done ? "✓ " : ""}${escapeHtml(g.title)}</h4>
            <button type="button" class="goal-del-btn" data-del-goal="${escapeHtml(g.id)}" title="Supprimer l'objectif">×</button>
          </div>
          <div class="goal-bar-track"><div class="goal-bar-fill" style="width:${pct}%"></div></div>
          <div class="goal-card-foot tabular">
            <span>${escapeHtml(mapsTxt)}</span>
            <strong>${g.progress} / ${g.target_count} map${g.target_count > 1 ? "s" : ""}</strong>
          </div>
        </article>
      `;
    }).join("");

    grid.querySelectorAll("[data-del-goal]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const idx = Number($("session-select")?.value || 0);
        const inc = Boolean($("chk-include-sim")?.checked);
        const updated = await fetch(`/api/goals/${btn.dataset.delGoal}?session_index=${idx}&include_simulation=${inc}`, {
          method: "DELETE",
        }).then((r) => r.json());
        renderSessionGoals(updated);
      });
    });
  }

  function renderSessionRecap(recap) {
    currentRecap = recap;
    if (!recap || recap.empty) {
      $("session-empty").classList.remove("hidden");
      $("session-content").classList.add("hidden");
      $("session-select").innerHTML = "<option value='0'>Aucune session</option>";
      return;
    }

    $("session-empty").classList.add("hidden");
    $("session-content").classList.remove("hidden");
    $("btn-ai-session").classList.toggle("hidden", aiSettings.provider === "local");

    const sel = $("session-select");
    sel.innerHTML = (recap.sessions || []).map((s) => `
      <option value="${s.session_index}" ${s.session_index === recap.selected_index ? "selected" : ""}>
        ${escapeHtml(s.label)}
      </option>
    `).join("");

    const ov = recap.overview || {};
    const tr = recap.trend || {};

    $("sess-title").textContent = ov.label || "Récapitulatif de session";
    $("sess-count-pill").textContent = `${ov.run_count} map${ov.run_count > 1 ? "s" : ""}`;
    $("sess-duration-pill").textContent = `~${ov.duration_min} min`;
    $("sess-range-pill").textContent = `${ov.star_min}★–${ov.star_max}★ · ${ov.bpm_min}–${ov.bpm_max} BPM`;

    const trPill = $("sess-trend-pill");
    trPill.textContent = tr.label || "Stable";
    trPill.className = "pill " + (
      tr.status === "warmup_gain" ? "pill-emerald" :
      tr.status === "fatigue" ? "pill-amber" : "pill-cyan"
    );

    $("sess-verdict").textContent = recap.verdict || "";
    $("sess-trend-detail").textContent = tr.detail || "";

    $("sess-avg-acc").textContent = `${ov.avg_accuracy}%`;
    $("sess-avg-ur").textContent = `${ov.avg_ur}`;
    const offSign = ov.avg_offset_ms >= 0 ? "+" : "";
    $("sess-avg-off").textContent = `${offSign}${ov.avg_offset_ms} ms`;
    $("sess-miss-sb").textContent = `${ov.total_misses} / ${ov.total_slider_breaks}`;

    // Highlights cliquables
    const hl = recap.highlights || {};
    const cards = [
      { kind: "acc", kicker: "Meilleure Précision", item: hl.best_accuracy, stat: (x) => `${x.accuracy}% · ${x.misses} miss · ${x.stars}★` },
      { kind: "ur", kicker: "Meilleur Unstable Rate", item: hl.best_ur, stat: (x) => `UR ${x.ur} · ${x.accuracy}%` },
      { kind: "hardest", kicker: "Map la plus difficile", item: hl.hardest_map, stat: (x) => `${x.stars}★ · ${x.accuracy}% · UR ${x.ur}` },
    ];
    $("sess-highlights").innerHTML = cards.map((c) => {
      if (!c.item) return "";
      const rk = normalizeRank(c.item.rank, c.item.accuracy, c.item.misses);
      return `
        <article class="highlight-card" data-kind="${c.kind}" data-run-id="${c.item.id}">
          <div class="hl-top">
            <span class="hl-kicker">${c.kicker}</span>
            <span class="recent-rank" data-rank="${rk}">${rk}</span>
          </div>
          <h4>${escapeHtml(c.item.title)} <span class="tone-muted">[${escapeHtml(c.item.version)}]</span></h4>
          <p class="tabular">${c.stat(c.item)}</p>
        </article>
      `;
    }).join("");

    $("sess-highlights").querySelectorAll(".highlight-card[data-run-id]").forEach((card) => {
      card.addEventListener("click", () => {
        const rid = Number(card.dataset.runId);
        if (rid) loadAndShowRun(rid);
      });
    });

    $("sess-strengths").innerHTML = (recap.session_strengths || []).map((s) => `
      <article class="insight-card is-pos">
        <div class="insight-top">
          <span class="insight-cat pos">✓ ${escapeHtml(s.category)}</span>
          <span class="insight-badge tabular">${escapeHtml(s.metric_badge || "")}</span>
        </div>
        <h4>${escapeHtml(s.headline)}</h4>
        <p>${escapeHtml(s.detail || s.recommendation || "")}</p>
      </article>
    `).join("");

    $("sess-weaknesses").innerHTML = (recap.session_weaknesses || []).map((w) => `
      <article class="insight-card is-warn">
        <div class="insight-top">
          <span class="insight-cat warn">! ${escapeHtml(w.category)}</span>
          <span class="insight-badge tabular">${escapeHtml(w.metric_badge || "")}</span>
        </div>
        <h4>${escapeHtml(w.headline)}</h4>
        <p>${escapeHtml(w.detail || w.recommendation || "")}</p>
      </article>
    `).join("");

    $("sess-next-plan").innerHTML = (recap.next_session_plan || []).map((p) => `
      <article class="insight-card is-focus">
        <div class="insight-top">
          <span class="insight-cat focus">Priorité #${p.priority} · ${escapeHtml(p.category)}</span>
          <span class="insight-badge tabular">${escapeHtml(p.metric_badge || "")}</span>
        </div>
        <h4>${escapeHtml(p.headline)}</h4>
        <p>${escapeHtml(p.recommendation || p.detail || "")}</p>
      </article>
    `).join("");

    renderPatternList($("sess-patterns"), recap.pattern_totals || {});
    requestAnimationFrame(() => drawSessionChart(recap.series || []));
  }

  function drawSessionChart(series, hoverIdx = -1) {
    const canvas = $("session-chart-canvas");
    if (!canvas) return;
    const { ctx, w, h } = setupCanvas(canvas, 236);

    const padL = 44, padR = 40, padT = 18, padB = 28;
    const plotW = w - padL - padR;
    const plotH = h - padT - padB;
    sessionHitCache = [];

    if (!series.length) return;
    const n = series.length;
    const xFor = (i) => padL + (n === 1 ? plotW / 2 : (i / (n - 1)) * plotW);

    const minAcc = Math.max(50, Math.floor(Math.min(...series.map((s) => s.accuracy)) - 5));
    const yAcc = (v) => padT + plotH * (1 - (Math.max(minAcc, Math.min(100, v)) - minAcc) / Math.max(1, 100 - minAcc));

    const maxUr = Math.max(180, ...series.map((s) => s.ur || 0)) + 20;
    const yUr = (v) => padT + plotH * (1 - Math.max(0, Math.min(maxUr, v)) / maxUr);

    // Grille horizontale
    ctx.strokeStyle = "rgba(255,255,255,0.06)";
    ctx.fillStyle = "#6c7689";
    ctx.font = "10.5px 'JetBrains Mono', monospace";
    [minAcc, Math.round((minAcc + 100) / 2), 100].forEach((val) => {
      const y = yAcc(val);
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(w - padR, y);
      ctx.stroke();
      ctx.textAlign = "right";
      ctx.fillText(`${val}%`, padL - 7, y + 3);
    });

    // Aire gradient Accuracy (osu! cyan)
    if (n > 1) {
      const areaGrad = ctx.createLinearGradient(0, padT, 0, padT + plotH);
      areaGrad.addColorStop(0, "rgba(102, 204, 255, 0.25)");
      areaGrad.addColorStop(1, "rgba(102, 204, 255, 0.0)");
      ctx.beginPath();
      series.forEach((s, i) => {
        const x = xFor(i);
        const y = yAcc(s.accuracy);
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      });
      ctx.lineTo(xFor(n - 1), padT + plotH);
      ctx.lineTo(xFor(0), padT + plotH);
      ctx.closePath();
      ctx.fillStyle = areaGrad;
      ctx.fill();
    }

    // Courbe Accuracy
    ctx.strokeStyle = "#66ccff";
    ctx.lineWidth = 2.6;
    ctx.beginPath();
    series.forEach((s, i) => {
      const x = xFor(i);
      const y = yAcc(s.accuracy);
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();

    // Courbe UR
    const urPts = series.map((s, i) => ({ i, ur: s.ur })).filter((p) => p.ur > 0);
    if (urPts.length) {
      ctx.strokeStyle = "#ff66aa";
      ctx.lineWidth = 2.2;
      ctx.beginPath();
      urPts.forEach((p, idx) => {
        const x = xFor(p.i);
        const y = yUr(p.ur);
        if (idx === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      });
      ctx.stroke();
    }

    // Crosshair hover
    if (hoverIdx >= 0 && series[hoverIdx]) {
      const hx = xFor(hoverIdx);
      ctx.save();
      ctx.setLineDash([3, 3]);
      ctx.strokeStyle = "rgba(255,255,255,0.28)";
      ctx.beginPath();
      ctx.moveTo(hx, padT);
      ctx.lineTo(hx, padT + plotH);
      ctx.stroke();
      ctx.restore();
    }

    // Points & labels
    series.forEach((s, i) => {
      const x = xFor(i);
      const isHov = i === hoverIdx;
      sessionHitCache.push({ x, y: yAcc(s.accuracy), item: s, index: i });

      ctx.fillStyle = "#66ccff";
      ctx.beginPath();
      ctx.arc(x, yAcc(s.accuracy), isHov ? 5.5 : 3.8, 0, Math.PI * 2);
      ctx.fill();
      if (isHov) {
        ctx.strokeStyle = "#fff";
        ctx.lineWidth = 1.5;
        ctx.stroke();
      }

      if (s.ur > 0) {
        ctx.fillStyle = "#ff66aa";
        ctx.beginPath();
        ctx.arc(x, yUr(s.ur), isHov ? 5 : 3.5, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.fillStyle = isHov ? "#ffffff" : "#a698a1";
      ctx.textAlign = "center";
      ctx.fillText(`#${i + 1}`, x, h - 8);
    });
  }

  // ==================== ONGLET 3 : PROGRESSION & HISTORIQUE ====================
  async function refreshHistoryAndSkills() {
    const [runsRes, progRes, mapsRes, comfortRes, recoRes] = await Promise.all([
      fetch("/api/runs?limit=80").then((r) => r.json()),
      fetch("/api/skills/progression?limit=30").then((r) => r.json()),
      fetch("/api/maps?include_simulation=true").then((r) => r.json()),
      fetch("/api/analytics/comfort?include_simulation=false").then((r) => r.json()),
      fetch("/api/analytics/recommendations?include_simulation=false").then((r) => r.json()),
    ]);
    allRunsCache = runsRes.runs || [];
    allMapsCache = mapsRes.maps || [];
    comfortData = comfortRes;
    recoData = recoRes;
    $("nav-maps-count").textContent = String(allMapsCache.length);
    if (currentReport?.metadata) {
      syncRunMapHistoryButton(currentReport.metadata.title, currentReport.metadata.version);
    }
    renderSidebarRecent(allRunsCache);
    renderRunsTable(allRunsCache);
    progressionData = progRes;
    renderSkills(progRes);
    renderComfortAndOffset(comfortRes);
    renderRecommendations(recoRes);
    if (currentTab === "maps") {
      renderMapsList();
    }
  }

  function renderComfortAndOffset(data) {
    if (!data) return;
    renderComfortBadgesAndInsight();
    if (currentTab === "history") {
      requestAnimationFrame(() => drawComfortChart());
    }

    const cal = data.offset_calibration || {};
    $("offset-cal-samples").textContent = `${cal.sample_size || 0} runs`;
    const delta = Number(cal.recommended_delta_ms || 0);
    const valEl = $("offset-cal-value");
    if (valEl) {
      valEl.textContent = cal.status === "insufficient"
        ? "—"
        : (delta === 0 ? "0 ms" : `${delta > 0 ? "+" : ""}${delta} ms`);
    }
    const stEl = $("offset-cal-status");
    if (stEl) {
      stEl.className = "pill";
      if (cal.status === "calibrated") {
        stEl.classList.add("pill-emerald");
        stEl.textContent = "Bien calibré";
      } else if (cal.status === "adjust_negative" || cal.status === "adjust_positive") {
        stEl.classList.add("pill-accent");
        stEl.textContent = cal.status === "adjust_negative" ? "Biais tôt constant" : "Biais tard constant";
      } else if (cal.status === "inconsistent") {
        stEl.classList.add("pill-amber");
        stEl.textContent = "Variable par map";
      } else {
        stEl.classList.add("pill-subtle");
        stEl.textContent = "Données insuffisantes";
      }
    }
    $("offset-cal-med").textContent = `${Number(cal.median_offset_ms || 0) >= 0 ? "+" : ""}${Number(cal.median_offset_ms || 0).toFixed(1)} ms`;
    $("offset-cal-iqr").textContent = `${Number(cal.iqr_ms || 0).toFixed(1)} ms`;
    $("offset-cal-cons").textContent = `${cal.consistency_pct || 0}%`;
    $("offset-cal-instruction").textContent = cal.instruction || "—";
  }

  function renderComfortBadgesAndInsight() {
    const axisObj = comfortData?.axes?.[comfortAxis];
    const badgesEl = $("comfort-badges-row");
    const insEl = $("comfort-insight");
    if (!axisObj) return;
    const pills = [];
    if (axisObj.comfort_zone) {
      pills.push(`<span class="pill pill-emerald">Zone de confort : ${escapeHtml(axisObj.comfort_zone)}</span>`);
    }
    if (axisObj.wall_zone) {
      pills.push(`<span class="pill pill-accent">Plafond actuel : ${escapeHtml(axisObj.wall_zone)}</span>`);
    }
    pills.push('<span class="pill pill-subtle">Barres = Acc % · Courbe rose = UR</span>');
    if (badgesEl) badgesEl.innerHTML = pills.join("");
    if (insEl) insEl.textContent = axisObj.insight || "—";
  }

  function drawComfortChart(hoverIdx = -1) {
    const canvas = $("comfort-canvas");
    if (!canvas) return;
    const axisObj = comfortData?.axes?.[comfortAxis];
    const buckets = axisObj?.buckets || [];
    const { ctx, w, h } = setupCanvas(canvas, 215);
    ctx.clearRect(0, 0, w, h);
    comfortHitCache = [];

    if (!buckets.length) {
      ctx.fillStyle = "#9b8cb6";
      ctx.font = "700 13px 'Nunito', sans-serif";
      ctx.textAlign = "center";
      ctx.fillText("Pas encore assez de runs pour tracer cet axe.", w / 2, h / 2);
      return;
    }

    const pad = { top: 22, right: 44, bottom: 32, left: 44 };
    const cw = Math.max(80, w - pad.left - pad.right);
    const ch = Math.max(60, h - pad.top - pad.bottom);

    const minAcc = Math.max(60, Math.floor(Math.min(...buckets.map((b) => b.avg_acc)) - 5));
    const maxAcc = 100;
    const maxUr = Math.max(120, Math.ceil(Math.max(...buckets.map((b) => b.avg_ur || 0)) * 1.15));

    // Grille horizontale
    ctx.strokeStyle = "rgba(255,255,255,0.08)";
    ctx.lineWidth = 1;
    ctx.font = "700 10px 'JetBrains Mono', monospace";
    for (let i = 0; i <= 3; i++) {
      const y = pad.top + (ch * i) / 3;
      ctx.beginPath();
      ctx.moveTo(pad.left, y);
      ctx.lineTo(w - pad.right, y);
      ctx.stroke();
      const valAcc = maxAcc - ((maxAcc - minAcc) * i) / 3;
      ctx.fillStyle = "#9b8cb6";
      ctx.textAlign = "right";
      ctx.fillText(`${Math.round(valAcc)}%`, pad.left - 8, y + 3);
    }

    const slotW = cw / buckets.length;
    const barW = Math.min(54, Math.max(20, slotW * 0.52));
    const urPts = [];

    buckets.forEach((b, i) => {
      const cx = pad.left + slotW * (i + 0.5);
      const accRatio = Math.max(0.05, Math.min(1, (b.avg_acc - minAcc) / Math.max(1, maxAcc - minAcc)));
      const barH = accRatio * ch;
      const by = pad.top + ch - barH;
      const col = b.status === "comfort" ? "#88dd55" : (b.status === "wall" ? "#ff5566" : "#66ccff");

      ctx.fillStyle = col;
      ctx.globalAlpha = hoverIdx === i ? 0.95 : 0.72;
      ctx.beginPath();
      ctx.roundRect(cx - barW / 2, by, barW, barH, [7, 7, 2, 2]);
      ctx.fill();
      ctx.globalAlpha = 1;

      if (hoverIdx === i) {
        ctx.strokeStyle = "#ffffff";
        ctx.lineWidth = 2;
        ctx.stroke();
      }

      // Label Acc au-dessus
      ctx.fillStyle = "#ffffff";
      ctx.font = "800 11px 'JetBrains Mono', monospace";
      ctx.textAlign = "center";
      ctx.fillText(`${b.avg_acc.toFixed(1)}%`, cx, Math.max(12, by - 6));

      // Label tranche en bas
      ctx.fillStyle = "#d4c8eb";
      ctx.font = "700 11px 'Nunito', sans-serif";
      ctx.fillText(b.label, cx, h - 14);
      ctx.fillStyle = "#9b8cb6";
      ctx.font = "700 9.5px 'JetBrains Mono', monospace";
      ctx.fillText(`${b.runs}r`, cx, h - 3);

      const urY = b.avg_ur > 0 ? pad.top + ch - Math.min(1, b.avg_ur / maxUr) * ch : null;
      if (urY !== null) urPts.push({ x: cx, y: urY, b });
      comfortHitCache.push({ x: cx, y: by, w: slotW, b });
    });

    // Courbe UR
    if (urPts.length >= 2) {
      ctx.beginPath();
      ctx.strokeStyle = "#ff66aa";
      ctx.lineWidth = 2.5;
      urPts.forEach((p, idx) => {
        if (idx === 0) ctx.moveTo(p.x, p.y);
        else ctx.lineTo(p.x, p.y);
      });
      ctx.stroke();
    }
    urPts.forEach((p) => {
      ctx.beginPath();
      ctx.arc(p.x, p.y, 4.5, 0, Math.PI * 2);
      ctx.fillStyle = "#ff66aa";
      ctx.fill();
      ctx.strokeStyle = "#ffffff";
      ctx.lineWidth = 1.5;
      ctx.stroke();
    });
  }

  function renderRecommendations(data) {
    const chokes = data?.choke_list || [];
    const drills = data?.targeted_drills || [];
    const chokeCount = $("choke-count-pill");
    if (chokeCount) chokeCount.textContent = `${chokes.length} map${chokes.length > 1 ? "s" : ""}`;

    const chokeEl = $("choke-list");
    if (chokeEl) {
      if (!chokes.length) {
        chokeEl.innerHTML = '<div class="tone-muted" style="font-size:13px;padding:12px 0;">Aucune map « presque FC » (1–4 miss) détectée pour le moment.</div>';
      } else {
        chokeEl.innerHTML = chokes.map((c) => `
          <button type="button" class="reco-item" data-open-map-title="${escapeHtml(c.title)}" data-open-map-ver="${escapeHtml(c.version || "")}">
            <div class="reco-item-main">
              <div class="reco-item-title">${escapeHtml(c.title)}</div>
              <div class="reco-item-sub tabular">[${escapeHtml(c.version || "")}] · ${c.stars.toFixed(2)}★ · ${c.bpm} BPM · ${c.run_count} essai${c.run_count > 1 ? "s" : ""}</div>
            </div>
            <div class="reco-item-right tabular">
              <span class="pill pill-amber">${escapeHtml(c.badge)}</span>
              <span style="font-size:12px;font-weight:800;color:var(--osu-300)">${c.best_acc.toFixed(2)}% · UR ${c.best_ur}</span>
            </div>
          </button>
        `).join("");
      }
    }

    const drillsEl = $("drills-list");
    if (drillsEl) {
      if (!drills.length) {
        drillsEl.innerHTML = '<div class="tone-muted" style="font-size:13px;padding:12px 0;">Joue quelques maps pour débloquer des exercices ciblés depuis ton historique.</div>';
      } else {
        drillsEl.innerHTML = drills.map((d) => `
          <button type="button" class="reco-item" data-open-map-title="${escapeHtml(d.title)}" data-open-map-ver="${escapeHtml(d.version || "")}">
            <div class="reco-item-main">
              <div class="reco-item-title">${escapeHtml(d.title)} <span class="tone-muted" style="font-weight:700;font-size:12px;">[${escapeHtml(d.version || "")}]</span></div>
              <div class="reco-item-reason">${escapeHtml(d.reason)}</div>
              <div class="reco-item-sub" style="color:var(--osu-100);font-weight:700;">Cible : ${escapeHtml(d.target_hint)}</div>
            </div>
            <div class="reco-item-right tabular">
              <span class="pill pill-violet">${escapeHtml(d.skill_label)}</span>
              <span style="font-size:11.5px;color:var(--text-muted)">${d.stars.toFixed(2)}★ · ${d.bpm} BPM</span>
            </div>
          </button>
        `).join("");
      }
    }

    document.querySelectorAll("[data-open-map-title]").forEach((btn) => {
      btn.addEventListener("click", () => {
        switchTab("maps");
        openMapsTab(btn.dataset.openMapTitle, btn.dataset.openMapVer || "");
      });
    });
  }

  // ==================== POSER UNE QUESTION AU COACH ====================
  function renderAskThread(scope, history) {
    const el = $(`${scope}-ask-thread`);
    if (!el) return;
    if (!history.length) {
      el.classList.add("hidden");
      el.innerHTML = "";
      return;
    }
    el.classList.remove("hidden");
    el.innerHTML = history.map((m) => {
      if (m.role === "user") {
        return `<div class="ask-msg user">${escapeHtml(m.content)}</div>`;
      }
      return `<div class="ask-msg coach"><div class="ask-msg-tag">Coach OsuCoach</div><div>${escapeHtml(m.content)}</div></div>`;
    }).join("");
    el.scrollTop = el.scrollHeight;
  }

  async function sendAskCoach(scope, questionText) {
    const q = String(questionText || "").trim();
    if (!q) return;
    if (scope === "run" && !currentReportId) return;

    const hist = scope === "run" ? runAskHistory : sessionAskHistory;
    const input = $(`${scope}-ask-input`);
    const btn = $(`btn-${scope}-ask-send`);
    hist.push({ role: "user", content: q });
    renderAskThread(scope, hist);
    if (input) input.value = "";
    if (btn) {
      btn.disabled = true;
      btn.textContent = "Réflexion...";
    }

    try {
      const url = scope === "run" ? `/api/runs/${currentReportId}/ask` : "/api/session/recap/ask";
      const body = scope === "run"
        ? { question: q, history: hist.slice(-6) }
        : {
            question: q,
            session_index: Number($("session-select")?.value || 0),
            include_simulation: Boolean($("chk-include-sim")?.checked),
            history: hist.slice(-6),
          };
      const res = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      }).then((r) => r.json());
      if (res.warning && !res.answer) {
        hist.push({ role: "assistant", content: res.warning });
      } else {
        hist.push({ role: "assistant", content: res.answer || "Aucune réponse reçue." });
      }
      renderAskThread(scope, hist);
    } catch {
      hist.push({ role: "assistant", content: "Impossible de contacter le Coach pour le moment." });
      renderAskThread(scope, hist);
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.textContent = "Demander";
      }
    }
  }

  // ==================== ONGLET 4 : MES MAPS (SUIVI PAR MAP) ====================
  function makeMapKey(title, version) {
    return `${String(title || "").trim().toLowerCase()}||${String(version || "").trim().toLowerCase()}`;
  }

  function syncRunMapHistoryButton(title, version) {
    const lbl = $("btn-view-map-history-label");
    if (!lbl) return;
    const key = makeMapKey(title, version);
    const match = allMapsCache.find((m) => makeMapKey(m.title, m.version) === key);
    if (match && match.run_count > 1) {
      lbl.textContent = `Historique map (${match.run_count} essais)`;
    } else {
      lbl.textContent = "Suivi sur cette map";
    }
  }

  async function openMapsTab(targetTitle = null, targetVersion = null) {
    if (!allMapsCache.length) {
      const res = await fetch("/api/maps?include_simulation=true").then((r) => r.json());
      allMapsCache = res.maps || [];
      $("nav-maps-count").textContent = String(allMapsCache.length);
    }

    const isEmpty = !allMapsCache.length;
    $("maps-empty").classList.toggle("hidden", !isEmpty);
    $("maps-layout").classList.toggle("hidden", isEmpty);
    if (isEmpty) return;

    if (targetTitle) {
      selectedMapKey = makeMapKey(targetTitle, targetVersion || "");
      await loadMapHistory(targetTitle, targetVersion || "");
    } else if (!selectedMapKey || !allMapsCache.some((m) => makeMapKey(m.title, m.version) === selectedMapKey)) {
      const first = allMapsCache[0];
      selectedMapKey = makeMapKey(first.title, first.version);
      await loadMapHistory(first.title, first.version);
    } else if (currentMapHistory && !currentMapHistory.empty) {
      requestAnimationFrame(() => drawMapHistoryChart(currentMapHistory));
    }
    renderMapsList();
  }

  function renderMapsList() {
    const q = ($("maps-search")?.value || "").trim().toLowerCase();
    let list = allMapsCache.filter((m) => {
      if (mapFilter === "multi" && m.run_count < 2) return false;
      if (mapFilter === "live" && m.source === "simulation") return false;
      if (q && !`${m.title} ${m.artist} ${m.version} ${m.mapper}`.toLowerCase().includes(q)) return false;
      return true;
    });

    list = [...list];
    if (mapSort === "recent") list.sort((a, b) => Number(b.last_run_id || 0) - Number(a.last_run_id || 0));
    else if (mapSort === "acc") list.sort((a, b) => Number(b.best_accuracy || 0) - Number(a.best_accuracy || 0));
    else if (mapSort === "stars") list.sort((a, b) => Number(b.stars || 0) - Number(a.stars || 0));
    else list.sort((a, b) => (b.run_count - a.run_count) || (b.last_run_id - a.last_run_id));

    $("maps-filtered-count").textContent = `${list.length}`;
    const box = $("maps-list");
    if (!list.length) {
      box.innerHTML = '<div class="recent-empty">Aucune map correspondante</div>';
      return;
    }

    box.innerHTML = list.map((m) => {
      const key = makeMapKey(m.title, m.version);
      const isAct = key === selectedMapKey;
      const rk = normalizeRank(m.best_rank, m.best_accuracy, m.min_misses);
      let deltaHtml = "";
      if (m.run_count >= 2) {
        const d = Number(m.acc_delta || 0);
        const cls = d > 0.3 ? "tone-sync" : (d < -0.3 ? "tone-alert" : "tone-muted");
        deltaHtml = `<span class="${cls}">${d >= 0 ? "+" : ""}${d.toFixed(1)}%</span>`;
      } else {
        deltaHtml = `<span class="tone-muted">${Number(m.stars || 0).toFixed(2)}★</span>`;
      }
      return `
        <button class="map-pick-item ${isAct ? "active" : ""}" data-title="${escapeHtml(m.title)}" data-version="${escapeHtml(m.version)}">
          <div class="mp-top">
            <span class="recent-rank" data-rank="${rk}">${rk}</span>
            <div class="mp-title-wrap">
              <div class="mp-title">${escapeHtml(m.title)}</div>
              <div class="mp-diff">[${escapeHtml(m.version || "?")}]${m.source === "simulation" ? " · Simu" : ""}</div>
            </div>
            <span class="mp-count tabular ${m.run_count >= 2 ? "multi" : ""}">×${m.run_count}</span>
          </div>
          <div class="mp-foot tabular">
            <span>PB ${Number(m.best_accuracy || 0).toFixed(2)}% · ${m.best_ur > 0 ? "UR " + Number(m.best_ur).toFixed(0) : "—"}</span>
            ${deltaHtml}
          </div>
        </button>
      `;
    }).join("");

    box.querySelectorAll(".map-pick-item").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const t = btn.dataset.title || "";
        const v = btn.dataset.version || "";
        selectedMapKey = makeMapKey(t, v);
        renderMapsList();
        await loadMapHistory(t, v);
      });
    });
  }

  async function loadMapHistory(title, version) {
    const qs = new URLSearchParams({ title, version: version || "" });
    const data = await fetch(`/api/maps/history?${qs.toString()}`).then((r) => r.json());
    currentMapHistory = data;
    renderMapHistoryDetail(data);
  }

  function renderMapHistoryDetail(data) {
    if (!data || data.empty) return;
    const m = data.map || {};
    const rec = data.records || {};
    const prog = data.progression || {};
    const runs = data.runs || [];

    const rk = normalizeRank(rec.best_rank, rec.best_accuracy, rec.min_misses);
    const rkEl = $("md-best-rank");
    rkEl.textContent = rk;
    rkEl.dataset.rank = rk;

    $("md-count-pill").textContent = `${m.run_count} essai${m.run_count > 1 ? "s" : ""}`;
    const replayRuns = runs.filter((r) => r.has_replay);
    const ghostBtn = $("btn-map-compare-ghost");
    if (ghostBtn) {
      ghostBtn.classList.toggle("hidden", replayRuns.length < 2);
      if (replayRuns.length >= 2) {
        const latestRp = replayRuns[replayRuns.length - 1];
        const prevRp = replayRuns[replayRuns.length - 2];
        ghostBtn.dataset.mainId = String(latestRp.id);
        ghostBtn.dataset.ghostId = String(prevRp.id);
      }
    }
    const trPill = $("md-trend-pill");
    trPill.textContent = prog.trend_label || "Stable";
    trPill.className = "pill " + (
      prog.trend_status === "improving" ? "pill-emerald" :
      prog.trend_status === "declining" ? "pill-amber" :
      prog.trend_status === "single" ? "pill-subtle" : "pill-cyan"
    );

    $("md-title").textContent = `${m.artist ? m.artist + " — " : ""}${m.title || "—"}`;
    $("md-subtitle").textContent = `[${m.version || "?"}]${m.mapper ? " · mappée par " + m.mapper : ""}`;

    const srVal = Number(m.stars || 0);
    $("md-specs").innerHTML = `
      <span class="sr-chip tabular" data-tier="${starTier(srVal)}">★ ${srVal.toFixed(2)}</span>
      <span class="spec-chip tabular"><b>AR</b> ${Number(m.ar || 0).toFixed(1)}</span>
      <span class="spec-chip tabular"><b>CS</b> ${Number(m.cs || 0).toFixed(1)}</span>
      <span class="spec-chip tabular"><b>OD</b> ${Number(m.od || 0).toFixed(1)}</span>
      <span class="spec-chip tabular"><b>BPM</b> ${Math.round(m.bpm || 0)}</span>
    `;
    $("md-verdict").textContent = prog.verdict || "";

    // Records & Deltas vs 1er essai
    $("md-best-acc").textContent = `${Number(rec.best_accuracy || 0).toFixed(2)}%`;
    $("md-best-ur").textContent = rec.best_ur > 0 ? Number(rec.best_ur).toFixed(1) : "—";
    $("md-best-combo").textContent = `${rec.best_combo || 0}x`;
    $("md-min-miss").textContent = `${rec.min_misses ?? 0}`;

    const setDelta = (id, val, suffix, lowerIsBetter = false) => {
      const el = $(id);
      if (runs.length < 2) {
        el.textContent = "1er repère";
        el.className = "tone-muted";
        return;
      }
      const num = Number(val || 0);
      const sign = num > 0 ? "+" : "";
      el.textContent = `${sign}${num}${suffix} vs #1`;
      const isGood = lowerIsBetter ? num < -0.2 : num > 0.2;
      const isBad = lowerIsBetter ? num > 0.2 : num < -0.2;
      el.className = isGood ? "tone-sync" : (isBad ? "tone-alert" : "tone-muted");
    };
    setDelta("md-delta-acc", Number(prog.acc_delta || 0).toFixed(2), "%", false);
    setDelta("md-delta-ur", Number(prog.ur_delta || 0).toFixed(1), " UR", true);
    setDelta("md-delta-combo", Math.round(Number(prog.combo_delta || 0)), "x", false);
    setDelta("md-delta-miss", Math.round(Number(prog.miss_delta || 0)), " miss", true);

    // Tableau de tous les essais (du plus récent au plus ancien)
    const tbody = $("map-runs-tbody");
    const descRuns = [...runs].reverse();
    tbody.innerHTML = descRuns.map((r) => {
      const isAct = r.id === currentReportId;
      const accDiffHtml = r.acc_diff_prev !== null && r.acc_diff_prev !== undefined
        ? `<span class="delta-mini ${r.acc_diff_prev > 0 ? "tone-sync" : (r.acc_diff_prev < 0 ? "tone-alert" : "tone-muted")}">${r.acc_diff_prev >= 0 ? "+" : ""}${r.acc_diff_prev.toFixed(1)}%</span>`
        : "";
      const urDiffHtml = r.ur_diff_prev !== null && r.ur_diff_prev !== undefined
        ? `<span class="delta-mini ${r.ur_diff_prev < 0 ? "tone-sync" : (r.ur_diff_prev > 0 ? "tone-alert" : "tone-muted")}">${r.ur_diff_prev >= 0 ? "+" : ""}${r.ur_diff_prev.toFixed(0)}</span>`
        : "";
      const offVal = Number(r.mean_offset_ms || 0);
      const offCls = offVal <= -4 ? "tone-early" : (offVal >= 4 ? "tone-late" : "tone-sync");
      return `
        <tr data-run-id="${r.id}" class="${isAct ? "active-row" : ""}">
          <td>
            <strong>Essai #${r.attempt}</strong>
            <div class="tone-muted" style="font-size:11px">${formatShortDate(r.created_at)}</div>
          </td>
          <td>
            <div class="map-cell">
              <span class="recent-rank" data-rank="${r.rank}">${r.rank}</span>
              ${renderModChips(r.mods, null)}
            </div>
          </td>
          <td class="tabular">
            <strong>${r.accuracy.toFixed(2)}%</strong>
            ${r.is_pb_acc && runs.length > 1 ? '<span class="pb-tag">PB</span>' : ""}
            ${accDiffHtml}
          </td>
          <td class="tabular">
            ${r.unstable_rate > 0 ? r.unstable_rate.toFixed(1) : "—"}
            ${r.is_pb_ur && runs.length > 1 ? '<span class="pb-tag">PB</span>' : ""}
            ${urDiffHtml}
          </td>
          <td class="tabular ${offCls}">${offVal >= 0 ? "+" : ""}${offVal.toFixed(1)} ms</td>
          <td class="tabular">${r.count_miss || 0}${r.slider_breaks ? ` · ${r.slider_breaks} SB` : ""}</td>
          <td class="tabular">${r.max_combo || 0}x${r.is_pb_combo && runs.length > 1 ? '<span class="pb-tag">PB</span>' : ""}</td>
          <td class="tabular" style="font-size:12px">
            <span style="color:var(--accent-bright)">${Math.round(r.aim_score || 0)}</span> /
            <span style="color:var(--osu-300)">${Math.round(r.tapping_score || 0)}</span> /
            <span style="color:var(--violet-bright)">${Math.round(r.reading_score || 0)}</span> /
            <span style="color:var(--osu-100)">${Math.round(r.stamina_score || 0)}</span>
          </td>
        </tr>
      `;
    }).join("");

    tbody.querySelectorAll("tr[data-run-id]").forEach((tr) => {
      tr.addEventListener("click", () => {
        const rid = Number(tr.dataset.runId);
        if (rid) loadAndShowRun(rid);
      });
    });

    requestAnimationFrame(() => drawMapHistoryChart(data));
  }

  function drawMapHistoryChart(data, hoverIdx = -1) {
    const canvas = $("map-chart-canvas");
    if (!canvas || !data || data.empty) return;
    const { ctx, w, h } = setupCanvas(canvas, 250);
    const runs = data.runs || [];
    mapHitCache = [];

    // Légende dynamique selon le mode
    const legEl = $("map-chart-legend");
    if (legEl) {
      if (mapChartMode === "acc_ur") {
        legEl.innerHTML = '<span><i class="lg-dot" style="background:var(--osu-300)"></i>Accuracy (%)</span><span><i class="lg-dot" style="background:var(--accent)"></i>UR (plus bas = mieux)</span>';
      } else if (mapChartMode === "miss_combo") {
        legEl.innerHTML = '<span><i class="lg-dot" style="background:var(--osu-100)"></i>Combo max</span><span><i class="lg-dot" style="background:var(--osu-miss)"></i>Miss</span>';
      } else {
        legEl.innerHTML = '<span><i class="lg-dot" style="background:var(--accent)"></i>Aim</span><span><i class="lg-dot" style="background:var(--osu-300)"></i>Tapping</span><span><i class="lg-dot" style="background:var(--violet)"></i>Reading</span><span><i class="lg-dot" style="background:var(--osu-100)"></i>Stamina</span>';
      }
    }

    if (!runs.length) return;
    const padL = 48, padR = 44, padT = 20, padB = 30;
    const plotW = w - padL - padR;
    const plotH = h - padT - padB;
    const n = runs.length;
    const xFor = (i) => padL + (n === 1 ? plotW / 2 : (i / (n - 1)) * plotW);

    ctx.font = "10.5px 'JetBrains Mono', monospace";

    if (mapChartMode === "acc_ur") {
      const minAcc = Math.max(50, Math.floor(Math.min(...runs.map((r) => r.accuracy)) - 4));
      const yAcc = (v) => padT + plotH * (1 - (Math.max(minAcc, Math.min(100, v)) - minAcc) / Math.max(1, 100 - minAcc));
      const validUrs = runs.map((r) => r.unstable_rate).filter((u) => u > 0);
      const maxUr = Math.max(160, ...(validUrs.length ? validUrs : [160])) + 20;
      const yUr = (v) => padT + plotH * (1 - Math.max(0, Math.min(maxUr, v)) / maxUr);

      // Grille Y (Accuracy à gauche, UR à droite)
      ctx.strokeStyle = "rgba(255,255,255,0.06)";
      [minAcc, Math.round((minAcc + 100) / 2), 100].forEach((val) => {
        const y = yAcc(val);
        ctx.beginPath();
        ctx.moveTo(padL, y);
        ctx.lineTo(w - padR, y);
        ctx.stroke();
        ctx.fillStyle = "#66ccff";
        ctx.textAlign = "right";
        ctx.fillText(`${val}%`, padL - 7, y + 3);
      });
      ctx.fillStyle = "#ff85bc";
      ctx.textAlign = "left";
      ctx.fillText(`${Math.round(maxUr)}`, w - padR + 6, padT + 6);
      ctx.fillText("0 UR", w - padR + 6, padT + plotH + 3);

      // Aire + ligne Accuracy
      if (n > 1) {
        const grad = ctx.createLinearGradient(0, padT, 0, padT + plotH);
        grad.addColorStop(0, "rgba(102, 204, 255, 0.25)");
        grad.addColorStop(1, "rgba(102, 204, 255, 0.0)");
        ctx.beginPath();
        runs.forEach((r, i) => (i === 0 ? ctx.moveTo(xFor(i), yAcc(r.accuracy)) : ctx.lineTo(xFor(i), yAcc(r.accuracy))));
        ctx.lineTo(xFor(n - 1), padT + plotH);
        ctx.lineTo(xFor(0), padT + plotH);
        ctx.closePath();
        ctx.fillStyle = grad;
        ctx.fill();

        ctx.strokeStyle = "#66ccff";
        ctx.lineWidth = 2.6;
        ctx.beginPath();
        runs.forEach((r, i) => (i === 0 ? ctx.moveTo(xFor(i), yAcc(r.accuracy)) : ctx.lineTo(xFor(i), yAcc(r.accuracy))));
        ctx.stroke();
      }

      // Ligne UR
      const urPts = runs.map((r, i) => ({ i, ur: r.unstable_rate })).filter((p) => p.ur > 0);
      if (urPts.length > 1) {
        ctx.strokeStyle = "#ff66aa";
        ctx.lineWidth = 2.2;
        ctx.beginPath();
        urPts.forEach((p, idx) => (idx === 0 ? ctx.moveTo(xFor(p.i), yUr(p.ur)) : ctx.lineTo(xFor(p.i), yUr(p.ur))));
        ctx.stroke();
      }

      // Crosshair hover
      if (hoverIdx >= 0 && runs[hoverIdx]) {
        ctx.save();
        ctx.setLineDash([3, 3]);
        ctx.strokeStyle = "rgba(255,255,255,0.3)";
        ctx.beginPath();
        ctx.moveTo(xFor(hoverIdx), padT);
        ctx.lineTo(xFor(hoverIdx), padT + plotH);
        ctx.stroke();
        ctx.restore();
      }

      runs.forEach((r, i) => {
        const x = xFor(i);
        const yA = yAcc(r.accuracy);
        const isHov = i === hoverIdx;
        mapHitCache.push({ x, y: yA, run: r, idx: i });

        ctx.fillStyle = r.is_pb_acc && n > 1 ? "#ffcc22" : "#66ccff";
        ctx.beginPath();
        ctx.arc(x, yA, isHov ? 6.5 : (r.is_pb_acc && n > 1 ? 5.2 : 4.2), 0, Math.PI * 2);
        ctx.fill();
        if (isHov || (r.is_pb_acc && n > 1)) {
          ctx.strokeStyle = "#ffffff";
          ctx.lineWidth = 1.6;
          ctx.stroke();
        }
        if (r.unstable_rate > 0) {
          ctx.fillStyle = "#ff66aa";
          ctx.beginPath();
          ctx.arc(x, yUr(r.unstable_rate), isHov ? 5.5 : 3.8, 0, Math.PI * 2);
          ctx.fill();
        }
        ctx.fillStyle = isHov ? "#ffffff" : "#a698a1";
        ctx.textAlign = "center";
        ctx.fillText(`#${r.attempt}`, x, h - 9);
      });
    } else if (mapChartMode === "miss_combo") {
      const maxCombo = Math.max(50, ...runs.map((r) => Number(r.max_combo || 0)));
      const maxMiss = Math.max(5, ...runs.map((r) => Number(r.count_miss || 0))) + 2;
      const yCombo = (v) => padT + plotH * (1 - Math.max(0, v) / maxCombo);
      const yMiss = (v) => padT + plotH * (1 - Math.max(0, v) / maxMiss);

      ctx.strokeStyle = "rgba(255,255,255,0.06)";
      [0, Math.round(maxCombo / 2), maxCombo].forEach((val) => {
        const y = yCombo(val);
        ctx.beginPath();
        ctx.moveTo(padL, y);
        ctx.lineTo(w - padR, y);
        ctx.stroke();
        ctx.fillStyle = "#88dd55";
        ctx.textAlign = "right";
        ctx.fillText(`${val}x`, padL - 7, y + 3);
      });
      ctx.fillStyle = "#ff7788";
      ctx.textAlign = "left";
      ctx.fillText(`${maxMiss}m`, w - padR + 6, padT + 6);
      ctx.fillText("0m", w - padR + 6, padT + plotH + 3);

      // Barres de Miss (rouge translucide)
      const barW = Math.min(26, Math.max(10, plotW / Math.max(4, n * 2.5)));
      runs.forEach((r, i) => {
        const x = xFor(i);
        const mVal = Number(r.count_miss || 0);
        const yM = yMiss(mVal);
        ctx.fillStyle = i === hoverIdx ? "rgba(255, 85, 102, 0.75)" : "rgba(255, 85, 102, 0.35)";
        ctx.beginPath();
        ctx.roundRect(x - barW / 2, yM, barW, padT + plotH - yM, [4, 4, 0, 0]);
        ctx.fill();
      });

      // Courbe Combo Max
      if (n > 1) {
        ctx.strokeStyle = "#88dd55";
        ctx.lineWidth = 2.6;
        ctx.beginPath();
        runs.forEach((r, i) => (i === 0 ? ctx.moveTo(xFor(i), yCombo(r.max_combo || 0)) : ctx.lineTo(xFor(i), yCombo(r.max_combo || 0))));
        ctx.stroke();
      }

      runs.forEach((r, i) => {
        const x = xFor(i);
        const yC = yCombo(r.max_combo || 0);
        const isHov = i === hoverIdx;
        mapHitCache.push({ x, y: yC, run: r, idx: i });

        ctx.fillStyle = "#88dd55";
        ctx.beginPath();
        ctx.arc(x, yC, isHov ? 6 : 4.2, 0, Math.PI * 2);
        ctx.fill();
        if (isHov) {
          ctx.strokeStyle = "#fff";
          ctx.lineWidth = 1.6;
          ctx.stroke();
        }
        ctx.fillStyle = isHov ? "#ffffff" : "#a698a1";
        ctx.textAlign = "center";
        ctx.fillText(`#${r.attempt}`, x, h - 9);
      });
    } else {
      // 4 Skills
      const ySk = (v) => padT + plotH * (1 - Math.max(0, Math.min(100, v)) / 100);
      ctx.strokeStyle = "rgba(255,255,255,0.06)";
      ctx.fillStyle = "#8e7f89";
      ctx.textAlign = "right";
      [0, 25, 50, 75, 100].forEach((v) => {
        const y = ySk(v);
        ctx.beginPath();
        ctx.moveTo(padL, y);
        ctx.lineTo(w - padR, y);
        ctx.stroke();
        ctx.fillText(String(v), padL - 7, y + 3);
      });

      const lines = [
        { key: "aim_score", color: "#ff66aa" },
        { key: "tapping_score", color: "#66ccff" },
        { key: "reading_score", color: "#b380ff" },
        { key: "stamina_score", color: "#88dd55" },
      ];

      runs.forEach((r, i) => {
        mapHitCache.push({ x: xFor(i), y: padT + plotH * 0.4, run: r, idx: i });
      });

      if (hoverIdx >= 0 && runs[hoverIdx]) {
        ctx.save();
        ctx.setLineDash([3, 3]);
        ctx.strokeStyle = "rgba(255,255,255,0.3)";
        ctx.beginPath();
        ctx.moveTo(xFor(hoverIdx), padT);
        ctx.lineTo(xFor(hoverIdx), padT + plotH);
        ctx.stroke();
        ctx.restore();
      }

      lines.forEach(({ key, color }) => {
        ctx.strokeStyle = color;
        ctx.fillStyle = color;
        ctx.lineWidth = 2.3;
        if (n > 1) {
          ctx.beginPath();
          runs.forEach((r, i) => (i === 0 ? ctx.moveTo(xFor(i), ySk(r[key] || 0)) : ctx.lineTo(xFor(i), ySk(r[key] || 0))));
          ctx.stroke();
        }
        runs.forEach((r, i) => {
          const isHov = i === hoverIdx;
          ctx.beginPath();
          ctx.arc(xFor(i), ySk(r[key] || 0), isHov ? 5.5 : 3.6, 0, Math.PI * 2);
          ctx.fill();
          if (isHov) {
            ctx.strokeStyle = "#fff";
            ctx.lineWidth = 1.4;
            ctx.stroke();
          }
        });
      });

      runs.forEach((r, i) => {
        ctx.fillStyle = i === hoverIdx ? "#ffffff" : "#a698a1";
        ctx.textAlign = "center";
        ctx.fillText(`#${r.attempt}`, xFor(i), h - 9);
      });
    }
  }

  function renderRunsTable(runs) {
    const q = ($("history-search").value || "").trim().toLowerCase();
    let filtered = runs.filter((r) => {
      if (historySourceFilter !== "all" && (r.source || "live") !== historySourceFilter) return false;
      if (q && !`${r.title} ${r.artist} ${r.version}`.toLowerCase().includes(q)) return false;
      return true;
    });

    filtered = [...filtered];
    if (historySort === "acc") filtered.sort((a, b) => Number(b.accuracy || 0) - Number(a.accuracy || 0));
    else if (historySort === "ur") filtered.sort((a, b) => Number(a.unstable_rate || 999) - Number(b.unstable_rate || 999));
    else if (historySort === "stars") filtered.sort((a, b) => Number(b.stars || 0) - Number(a.stars || 0));

    const tbody = $("runs-tbody");
    if (!filtered.length) {
      tbody.innerHTML = '<tr><td colspan="7" class="tone-muted" style="text-align:center;padding:26px;">Aucune run correspondante</td></tr>';
      return;
    }

    tbody.innerHTML = filtered.map((r) => {
      const isAct = r.id === currentReportId;
      const rk = normalizeRank(r.rank, r.accuracy, r.count_miss);
      return `
        <tr data-id="${r.id}" class="${isAct ? "active-row" : ""}">
          <td>
            <div class="map-cell">
              <span class="recent-rank" data-rank="${rk}">${rk}</span>
              <div>
                <strong>${escapeHtml(r.title)}</strong>
                <div class="tone-muted" style="font-size:11px">[${escapeHtml(r.version || "?")}]${r.source === "simulation" ? " · Simu" : ""} · ${formatShortDate(r.created_at)}</div>
              </div>
            </div>
          </td>
          <td class="tabular">${Number(r.stars || 0).toFixed(2)}★ · ${Math.round(r.bpm || 0)}</td>
          <td class="tabular"><strong>${Number(r.accuracy || 0).toFixed(2)}%</strong></td>
          <td class="tabular">${Number(r.unstable_rate || 0).toFixed(1)}</td>
          <td class="tabular ${Number(r.count_miss || 0) === 0 ? "tone-sync" : ""}">${r.count_miss || 0}</td>
          <td class="tabular" style="font-size:12px">
            <span style="color:var(--accent-bright)">${Math.round(r.aim_score || 0)}</span> /
            <span style="color:var(--cyan)">${Math.round(r.tapping_score || 0)}</span> /
            <span style="color:var(--violet-bright)">${Math.round(r.reading_score || 0)}</span> /
            <span style="color:var(--emerald-bright)">${Math.round(r.stamina_score || 0)}</span>
          </td>
          <td><button class="del-btn" data-del="${r.id}" title="Supprimer">×</button></td>
        </tr>
      `;
    }).join("");

    tbody.querySelectorAll("tr[data-id]").forEach((tr) => {
      tr.addEventListener("click", async (ev) => {
        const delBtn = ev.target.closest("[data-del]");
        if (delBtn) {
          ev.stopPropagation();
          const delId = Number(delBtn.dataset.del);
          await fetch(`/api/runs/${delId}`, { method: "DELETE" });
          showToast("Run supprimée");
          await refreshHistoryAndSkills();
          return;
        }
        const id = Number(tr.dataset.id);
        if (id) await loadAndShowRun(id);
      });
    });
  }

  function renderSkills(prog) {
    $("prog-count").textContent = `${prog.count || 0} run(s)`;
    const avgs = prog.averages || {};
    const deltas = prog.deltas || {};

    ["aim", "tapping", "reading", "stamina"].forEach((k) => {
      const val = prog.count ? Number(avgs[k] || 0).toFixed(0) : "—";
      const d = Number(deltas[k] || 0);
      $(`sk-${k}`).textContent = val;
      const dEl = $(`sk-${k}-d`);
      if (!prog.count) {
        dEl.textContent = "";
      } else {
        dEl.textContent = `${d >= 0 ? "+" : ""}${d.toFixed(1)} pts vs début`;
        dEl.className = d > 0.5 ? "tone-sync" : (d < -0.5 ? "tone-alert" : "tone-muted");
      }
    });

    if (currentTab === "history") {
      requestAnimationFrame(() => drawProgressionChart(prog.series || []));
    }
  }

  function drawProgressionChart(series, hoverIdx = -1) {
    const canvas = $("progression-canvas");
    if (!canvas) return;
    const { ctx, w, h } = setupCanvas(canvas, 248);

    const padL = 38, padR = 18, padT = 18, padB = 26;
    const plotW = w - padL - padR;
    const plotH = h - padT - padB;
    const yFor = (v) => padT + plotH * (1 - Math.max(0, Math.min(100, v)) / 100);
    progHitCache = [];

    ctx.strokeStyle = "rgba(255,255,255,0.06)";
    ctx.fillStyle = "#6c7689";
    ctx.font = "10.5px 'JetBrains Mono', monospace";
    ctx.textAlign = "right";
    [0, 25, 50, 75, 100].forEach((v) => {
      const y = yFor(v);
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(w - padR, y);
      ctx.stroke();
      ctx.fillText(String(v), padL - 7, y + 3);
    });

    if (!series.length) return;
    const lines = [
      { key: "aim_score", color: "#ff66aa" },
      { key: "tapping_score", color: "#66ccff" },
      { key: "reading_score", color: "#b380ff" },
      { key: "stamina_score", color: "#88dd55" },
    ];
    const n = series.length;
    const xFor = (i) => padL + (n === 1 ? plotW / 2 : (i / (n - 1)) * plotW);

    series.forEach((pt, idx) => {
      progHitCache.push({ x: xFor(idx), pt, idx });
    });

    if (hoverIdx >= 0 && progHitCache[hoverIdx]) {
      ctx.save();
      ctx.setLineDash([3, 3]);
      ctx.strokeStyle = "rgba(255,255,255,0.28)";
      ctx.beginPath();
      ctx.moveTo(progHitCache[hoverIdx].x, padT);
      ctx.lineTo(progHitCache[hoverIdx].x, padT + plotH);
      ctx.stroke();
      ctx.restore();
    }

    lines.forEach(({ key, color }) => {
      if (!visibleProgKeys.has(key)) return;
      ctx.strokeStyle = color;
      ctx.fillStyle = color;
      ctx.lineWidth = 2.2;
      ctx.beginPath();
      series.forEach((pt, idx) => {
        const x = xFor(idx);
        const y = yFor(Number(pt[key] || 0));
        if (idx === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      });
      ctx.stroke();

      series.forEach((pt, idx) => {
        const isHov = idx === hoverIdx;
        ctx.beginPath();
        ctx.arc(xFor(idx), yFor(Number(pt[key] || 0)), isHov ? 5 : 3, 0, Math.PI * 2);
        ctx.fill();
        if (isHov) {
          ctx.strokeStyle = "#fff";
          ctx.lineWidth = 1.4;
          ctx.stroke();
        }
      });
    });
  }

  // ==================== INTERACTIONS TOOLTIPS CANVAS ====================
  function positionTooltip(tooltipEl, wrapEl, x, y) {
    const rect = wrapEl.getBoundingClientRect();
    const tw = tooltipEl.offsetWidth || 170;
    const th = tooltipEl.offsetHeight || 80;
    let left = x + 14;
    if (left + tw > rect.width - 8) left = x - tw - 14;
    let top = y - th / 2;
    top = Math.max(8, Math.min(rect.height - th - 8, top));
    tooltipEl.style.left = `${Math.max(8, left)}px`;
    tooltipEl.style.top = `${top}px`;
  }

  function formatTimelineTooltipHtml(hit) {
    const p = hit.pt;
    const offStr = p.off !== null && p.off !== undefined
      ? `${p.off >= 0 ? "+" : ""}${Number(p.off).toFixed(1)} ms`
      : "—";
    const jLabel = p.j === "sliderbreak" ? "Slider Break" : p.j === "miss" ? "Miss" : `Jugement ${p.j}`;
    const patLabel = PATTERN_NAMES[p.p] || p.p || "—";
    const keyRow = p.k ? `<div class="tt-row"><span>Touche</span><b>${escapeHtml(String(p.k).toUpperCase())}</b></div>` : "";
    return `
      <div class="tt-title">${escapeHtml(jLabel)}</div>
      <div class="tt-row"><span>Temps</span><b>${formatSeconds(hit.relSec, true)}</b></div>
      <div class="tt-row"><span>Décalage</span><b>${offStr}</b></div>
      <div class="tt-row"><span>Pattern</span><b>${escapeHtml(patLabel)}</b></div>
      ${keyRow}
    `;
  }

  // Timeline inline hover + double-clic pour agrandir
  const tlCanvas = $("timeline-canvas");
  const tlTip = $("timeline-tooltip");
  if (tlCanvas && tlTip) {
    tlCanvas.addEventListener("mousemove", (ev) => {
      if (!currentReport || !timelineHitCache.length) return;
      const rect = tlCanvas.getBoundingClientRect();
      const mx = ev.clientX - rect.left;
      const my = ev.clientY - rect.top;

      let bestIdx = -1;
      let bestDist = 26;
      for (let i = 0; i < timelineHitCache.length; i++) {
        const c = timelineHitCache[i];
        const d = Math.hypot(c.x - mx, c.y - my);
        if (d < bestDist) {
          bestDist = d;
          bestIdx = i;
        }
      }

      if (bestIdx < 0) {
        tlTip.classList.add("hidden");
        drawTimeline(currentReport, -1);
        return;
      }

      drawTimeline(currentReport, bestIdx);
      const hit = timelineHitCache[bestIdx];
      tlTip.innerHTML = formatTimelineTooltipHtml(hit);
      tlTip.classList.remove("hidden");
      positionTooltip(tlTip, tlCanvas.parentElement, hit.x, hit.y);
    });

    tlCanvas.addEventListener("mouseleave", () => {
      tlTip.classList.add("hidden");
      if (currentReport) drawTimeline(currentReport, -1);
    });

    tlCanvas.addEventListener("dblclick", openTimelineModal);
  }

  // ==================== INTERACTIONS MODALE TIMELINE GRAND FORMAT ====================
  $("btn-expand-timeline")?.addEventListener("click", openTimelineModal);
  $("btn-close-timeline")?.addEventListener("click", closeTimelineModal);
  $("timeline-modal")?.addEventListener("click", (e) => {
    if (e.target === $("timeline-modal")) closeTimelineModal();
  });

  $("tl-modal-jfilter")?.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      tlModal.jFilter = btn.dataset.j;
      $("tl-modal-jfilter").querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      drawModalTimeline();
    });
  });

  $("tl-modal-pfilter")?.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      tlModal.pFilter = btn.dataset.p;
      $("tl-modal-pfilter").querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      drawModalTimeline();
    });
  });

  $("tl-modal-trend")?.addEventListener("change", (e) => {
    tlModal.showTrend = e.target.checked;
    drawModalTimeline();
  });

  function applyModalZoom(factor, anchorFrac = 0.5) {
    const oldZoom = tlModal.zoom;
    const newZoom = Math.max(1, Math.min(16, oldZoom * factor));
    if (Math.abs(newZoom - oldZoom) < 0.001) return;
    const oldSpan = 1 / oldZoom;
    const newSpan = 1 / newZoom;
    const anchorGlobal = (tlModal.centerFrac - oldSpan / 2) + anchorFrac * oldSpan;
    tlModal.zoom = newZoom;
    tlModal.centerFrac = anchorGlobal + (0.5 - anchorFrac) * newSpan;
    drawModalTimeline();
  }

  $("btn-tl-zoom-in")?.addEventListener("click", () => applyModalZoom(1.6, 0.5));
  $("btn-tl-zoom-out")?.addEventListener("click", () => applyModalZoom(1 / 1.6, 0.5));
  $("btn-tl-zoom-reset")?.addEventListener("click", () => {
    tlModal.zoom = 1.0;
    tlModal.centerFrac = 0.5;
    drawModalTimeline();
  });

  const tlModalCanvas = $("timeline-modal-canvas");
  const tlModalTip = $("timeline-modal-tooltip");
  if (tlModalCanvas && tlModalTip) {
    tlModalCanvas.addEventListener("wheel", (ev) => {
      if (!tlModal.open) return;
      ev.preventDefault();
      const rect = tlModalCanvas.getBoundingClientRect();
      const plotFrac = Math.max(0, Math.min(1, (ev.clientX - rect.left - 56) / Math.max(1, rect.width - 78)));
      const factor = ev.deltaY < 0 ? 1.32 : 1 / 1.32;
      applyModalZoom(factor, plotFrac);
    }, { passive: false });

    tlModalCanvas.addEventListener("mousedown", (ev) => {
      if (!tlModal.open || tlModal.zoom <= 1.01) return;
      tlModal.dragging = true;
      tlModal.dragStartX = ev.clientX;
      tlModal.dragStartCenter = tlModal.centerFrac;
      tlModalCanvas.classList.add("dragging");
      tlModalTip.classList.add("hidden");
    });

    window.addEventListener("mouseup", () => {
      if (!tlModal.dragging) return;
      tlModal.dragging = false;
      tlModalCanvas.classList.remove("dragging");
    });

    tlModalCanvas.addEventListener("mousemove", (ev) => {
      if (!tlModal.open || !currentReport) return;
      const rect = tlModalCanvas.getBoundingClientRect();
      if (tlModal.dragging) {
        const dx = ev.clientX - tlModal.dragStartX;
        const plotW = Math.max(1, rect.width - 78);
        const span = 1 / tlModal.zoom;
        tlModal.centerFrac = tlModal.dragStartCenter - (dx / plotW) * span;
        drawModalTimeline(-1);
        return;
      }

      if (!modalTimelineHitCache.length) return;
      const mx = ev.clientX - rect.left;
      const my = ev.clientY - rect.top;
      let bestIdx = -1;
      let bestDist = 28;
      for (let i = 0; i < modalTimelineHitCache.length; i++) {
        const c = modalTimelineHitCache[i];
        const d = Math.hypot(c.x - mx, c.y - my);
        if (d < bestDist) {
          bestDist = d;
          bestIdx = i;
        }
      }

      if (bestIdx < 0) {
        tlModalTip.classList.add("hidden");
        drawModalTimeline(-1);
        return;
      }

      drawModalTimeline(bestIdx);
      const hit = modalTimelineHitCache[bestIdx];
      tlModalTip.innerHTML = formatTimelineTooltipHtml(hit);
      tlModalTip.classList.remove("hidden");
      positionTooltip(tlModalTip, tlModalCanvas.parentElement, hit.x, hit.y);
    });

    tlModalCanvas.addEventListener("mouseleave", () => {
      tlModalTip.classList.add("hidden");
      if (tlModal.open && !tlModal.dragging) drawModalTimeline(-1);
    });
  }

  // Session chart hover & click (snap fluide sur l'essai le plus proche)
  const sessCanvas = $("session-chart-canvas");
  const sessTip = $("session-tooltip");
  if (sessCanvas && sessTip) {
    sessCanvas.classList.add("clickable");
    let lastSessHover = -1;
    sessCanvas.addEventListener("mousemove", (ev) => {
      if (!currentRecap || !sessionHitCache.length) return;
      const rect = sessCanvas.getBoundingClientRect();
      const mx = ev.clientX - rect.left;
      if (mx < 16 || mx > rect.width - 16) {
        lastSessHover = -1;
        sessTip.classList.add("hidden");
        drawSessionChart(currentRecap.series || [], -1);
        return;
      }
      let best = 0;
      let bestDx = Infinity;
      sessionHitCache.forEach((c, idx) => {
        const dx = Math.abs(c.x - mx);
        if (dx < bestDx) {
          bestDx = dx;
          best = idx;
        }
      });
      if (best !== lastSessHover) {
        lastSessHover = best;
        drawSessionChart(currentRecap.series || [], best);
      }
      const hit = sessionHitCache[best];
      const s = hit.item;
      sessTip.innerHTML = `
        <div class="tt-title">#${best + 1} · ${escapeHtml(s.title)}</div>
        <div class="tt-row"><span>Accuracy</span><b class="tone-early">${s.accuracy}%</b></div>
        <div class="tt-row"><span>UR</span><b class="tone-accent">${s.ur}</b></div>
        <div class="tt-row"><span>Miss / ★</span><b>${s.misses} miss · ${s.stars}★</b></div>
        <div class="tone-muted" style="font-size:10px;margin-top:4px;">Cliquer pour ouvrir cette run</div>
      `;
      sessTip.classList.remove("hidden");
      positionTooltip(sessTip, sessCanvas.parentElement, hit.x, hit.y);
    });

    sessCanvas.addEventListener("mouseleave", () => {
      lastSessHover = -1;
      sessTip.classList.add("hidden");
      if (currentRecap && !currentRecap.empty) drawSessionChart(currentRecap.series || [], -1);
    });

    sessCanvas.addEventListener("click", () => {
      if (lastSessHover >= 0 && sessionHitCache[lastSessHover]?.item?.id) {
        loadAndShowRun(sessionHitCache[lastSessHover].item.id);
      }
    });
  }

  // Progression chart hover & click (snap fluide + clic pour ouvrir la run)
  const progCanvas = $("progression-canvas");
  const progTip = $("progression-tooltip");
  if (progCanvas && progTip) {
    progCanvas.classList.add("clickable");
    let lastProgHover = -1;
    progCanvas.addEventListener("mousemove", (ev) => {
      if (!progressionData || !progHitCache.length) return;
      const rect = progCanvas.getBoundingClientRect();
      const mx = ev.clientX - rect.left;
      if (mx < 16 || mx > rect.width - 10) {
        lastProgHover = -1;
        progTip.classList.add("hidden");
        drawProgressionChart(progressionData.series || [], -1);
        return;
      }
      let best = 0;
      let bestDx = Infinity;
      progHitCache.forEach((c, idx) => {
        const dx = Math.abs(c.x - mx);
        if (dx < bestDx) {
          bestDx = dx;
          best = idx;
        }
      });
      if (best !== lastProgHover) {
        lastProgHover = best;
        drawProgressionChart(progressionData.series || [], best);
      }
      const hit = progHitCache[best];
      const pt = hit.pt;
      progTip.innerHTML = `
        <div class="tt-title">${escapeHtml(pt.title || "Run #" + (best + 1))}</div>
        <div class="tt-row"><span>Aim</span><b class="tone-accent">${Math.round(pt.aim_score || 0)}</b></div>
        <div class="tt-row"><span>Tapping</span><b class="tone-early">${Math.round(pt.tapping_score || 0)}</b></div>
        <div class="tt-row"><span>Reading</span><b class="tone-violet">${Math.round(pt.reading_score || 0)}</b></div>
        <div class="tt-row"><span>Stamina</span><b class="tone-sync">${Math.round(pt.stamina_score || 0)}</b></div>
        <div class="tone-muted" style="font-size:10px;margin-top:4px;">Cliquer pour ouvrir cette run</div>
      `;
      progTip.classList.remove("hidden");
      positionTooltip(progTip, progCanvas.parentElement, hit.x, 70);
    });

    progCanvas.addEventListener("mouseleave", () => {
      lastProgHover = -1;
      progTip.classList.add("hidden");
      if (progressionData) drawProgressionChart(progressionData.series || [], -1);
    });

    progCanvas.addEventListener("click", () => {
      if (lastProgHover >= 0 && progHitCache[lastProgHover]?.pt?.id) {
        loadAndShowRun(progHitCache[lastProgHover].pt.id);
      }
    });
  }

  // Filter controls
  $("timeline-filter")?.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      timelineFilter = btn.dataset.mode;
      $("timeline-filter").querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      if (currentReport) drawTimeline(currentReport);
    });
  });

  $("prog-toggles")?.querySelectorAll(".legend-toggle").forEach((btn) => {
    btn.addEventListener("click", () => {
      const k = btn.dataset.key;
      if (visibleProgKeys.has(k) && visibleProgKeys.size > 1) {
        visibleProgKeys.delete(k);
        btn.classList.add("muted");
      } else {
        visibleProgKeys.add(k);
        btn.classList.remove("muted");
      }
      if (progressionData) drawProgressionChart(progressionData.series || []);
    });
  });

  $("history-source-filter")?.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      historySourceFilter = btn.dataset.src;
      $("history-source-filter").querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      renderRunsTable(allRunsCache);
    });
  });

  $("history-sort")?.addEventListener("change", (e) => {
    historySort = e.target.value;
    renderRunsTable(allRunsCache);
  });

  // Interactions Onglet Mes Maps
  $("btn-map-compare-ghost")?.addEventListener("click", (e) => {
    const btn = e.currentTarget;
    const mainId = Number(btn.dataset.mainId || 0);
    const ghostId = Number(btn.dataset.ghostId || 0);
    if (mainId && ghostId && window.OsuReplayPlayer) {
      window.OsuReplayPlayer.openForRun(mainId, null, ghostId);
    }
  });

  $("btn-view-map-history")?.addEventListener("click", () => {
    if (!currentReport?.metadata?.title) return;
    const { title, version } = currentReport.metadata;
    switchTab("maps");
    openMapsTab(title, version || "");
  });

  $("maps-search")?.addEventListener("input", renderMapsList);
  $("maps-sort")?.addEventListener("change", (e) => {
    mapSort = e.target.value;
    renderMapsList();
  });

  $("maps-filter-bar")?.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      mapFilter = btn.dataset.mf;
      $("maps-filter-bar").querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      renderMapsList();
    });
  });

  $("map-chart-mode")?.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      mapChartMode = btn.dataset.cm;
      $("map-chart-mode").querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      if (currentMapHistory && !currentMapHistory.empty) drawMapHistoryChart(currentMapHistory);
    });
  });

  const mapCanvas = $("map-chart-canvas");
  const mapTip = $("map-chart-tooltip");
  if (mapCanvas && mapTip) {
    mapCanvas.classList.add("clickable");
    let lastMapHover = -1;
    mapCanvas.addEventListener("mousemove", (ev) => {
      if (!currentMapHistory || !mapHitCache.length) return;
      const rect = mapCanvas.getBoundingClientRect();
      const mx = ev.clientX - rect.left;
      if (mx < 18 || mx > rect.width - 18) {
        lastMapHover = -1;
        mapTip.classList.add("hidden");
        drawMapHistoryChart(currentMapHistory, -1);
        return;
      }
      let best = 0;
      let bestDx = Infinity;
      mapHitCache.forEach((c, idx) => {
        const dx = Math.abs(c.x - mx);
        if (dx < bestDx) {
          bestDx = dx;
          best = idx;
        }
      });
      if (best !== lastMapHover) {
        lastMapHover = best;
        drawMapHistoryChart(currentMapHistory, best);
      }
      const hit = mapHitCache[best];
      const r = hit.run;
      const extraRows = mapChartMode === "skills"
        ? `
          <div class="tt-row"><span>Aim / Tap</span><b>${Math.round(r.aim_score || 0)} / ${Math.round(r.tapping_score || 0)}</b></div>
          <div class="tt-row"><span>Read / Stam</span><b>${Math.round(r.reading_score || 0)} / ${Math.round(r.stamina_score || 0)}</b></div>
        `
        : `
          <div class="tt-row"><span>Accuracy</span><b class="tone-early">${r.accuracy.toFixed(2)}%${r.is_pb_acc ? " ★PB" : ""}</b></div>
          <div class="tt-row"><span>UR / Offset</span><b class="tone-accent">${r.unstable_rate > 0 ? r.unstable_rate.toFixed(1) : "—"} · ${r.mean_offset_ms >= 0 ? "+" : ""}${r.mean_offset_ms.toFixed(1)} ms</b></div>
          <div class="tt-row"><span>Miss / Combo</span><b>${r.count_miss}m · ${r.max_combo}x</b></div>
        `;
      mapTip.innerHTML = `
        <div class="tt-title">Essai #${r.attempt} · ${r.rank}${r.mods ? " (" + escapeHtml(r.mods) + ")" : ""}</div>
        <div class="tt-row"><span>Date</span><b>${formatShortDate(r.created_at)}</b></div>
        ${extraRows}
        <div class="tone-muted" style="font-size:10px;margin-top:4px;">Cliquer pour ouvrir cette run</div>
      `;
      mapTip.classList.remove("hidden");
      positionTooltip(mapTip, mapCanvas.parentElement, hit.x, hit.y);
    });

    mapCanvas.addEventListener("mouseleave", () => {
      lastMapHover = -1;
      mapTip.classList.add("hidden");
      if (currentMapHistory && !currentMapHistory.empty) drawMapHistoryChart(currentMapHistory, -1);
    });

    mapCanvas.addEventListener("click", () => {
      if (lastMapHover >= 0 && mapHitCache[lastMapHover]?.run?.id) {
        loadAndShowRun(mapHitCache[lastMapHover].run.id);
      }
    });
  }

  // ==================== ONGLET 6 : WIKI / GLOSSAIRE OSU! ====================
  const WIKI_CAT_PILLS = {
    timing: "pill-cyan",
    aim: "pill-accent",
    patterns: "pill-violet",
    tapping: "pill-emerald",
    scores: "pill-amber",
  };

  function renderWiki(highlightId = null) {
    const entries = Array.isArray(window.OSU_WIKI_ENTRIES) ? window.OSU_WIKI_ENTRIES : [];
    const navCnt = $("nav-wiki-count");
    if (navCnt) navCnt.textContent = String(entries.length);
    const totalPill = $("wiki-total-pill");
    if (totalPill) totalPill.textContent = `${entries.length} termes expliqués`;

    const grid = $("wiki-grid");
    if (!grid) return;

    const q = ($("wiki-search")?.value || "").trim().toLowerCase();
    const filtered = entries.filter((e) => {
      if (wikiCategory !== "all" && e.category !== wikiCategory) return false;
      if (q) {
        const hay = `${e.term} ${e.alias} ${e.catLabel} ${e.summary} ${e.scale} ${e.tip}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    if (!filtered.length) {
      grid.innerHTML = '<div class="card" style="grid-column:1/-1;text-align:center;color:var(--text-muted);padding:32px;">Aucun terme trouvé pour cette recherche.</div>';
      return;
    }

    grid.innerHTML = filtered.map((e) => {
      const pillCls = WIKI_CAT_PILLS[e.category] || "pill-subtle";
      const isHi = highlightId && e.id === highlightId;
      return `
        <article class="wiki-card ${isHi ? "highlight" : ""}" id="wiki-entry-${escapeHtml(e.id)}" data-wcat="${escapeHtml(e.category)}">
          <div class="wiki-card-top">
            <div>
              <h4>${escapeHtml(e.term)}</h4>
              <span class="wiki-alias">${escapeHtml(e.alias)}</span>
            </div>
            <span class="pill ${pillCls}">${escapeHtml(e.catLabel)}</span>
          </div>
          <p class="wiki-summary">${escapeHtml(e.summary)}</p>
          <div class="wiki-scale tabular">${escapeHtml(e.scale)}</div>
          <div class="wiki-tip"><span><b>Conseil :</b> ${escapeHtml(e.tip)}</span></div>
        </article>
      `;
    }).join("");

    if (highlightId) {
      requestAnimationFrame(() => {
        const target = $(`wiki-entry-${highlightId}`);
        if (target) {
          target.scrollIntoView({ behavior: "smooth", block: "center" });
          setTimeout(() => target.classList.remove("highlight"), 2600);
        }
      });
    }
  }

  function openWikiTerm(termId) {
    wikiCategory = "all";
    if ($("wiki-search")) $("wiki-search").value = "";
    $("wiki-cat-filter")?.querySelectorAll(".seg-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.wcat === "all");
    });
    switchTab("wiki");
    renderWiki(termId);
  }

  $("btn-open-wiki")?.addEventListener("click", () => switchTab("wiki"));
  $("wiki-search")?.addEventListener("input", () => renderWiki());
  $("wiki-cat-filter")?.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      wikiCategory = btn.dataset.wcat;
      $("wiki-cat-filter").querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      renderWiki();
    });
  });

  document.addEventListener("click", (ev) => {
    const chip = ev.target.closest("[data-wiki-term]");
    if (!chip) return;
    ev.stopPropagation();
    openWikiTerm(chip.dataset.wikiTerm);
  });

  // ==================== MODALE PARAMÈTRES IA ====================
  async function loadAiSettings() {
    aiSettings = await fetch("/api/settings/ai").then((r) => r.json());
    const isAi = aiSettings.provider && aiSettings.provider !== "local";
    $("ai-dot").classList.toggle("active", isAi);
    $("ai-btn-label").textContent = isAi ? `IA : ${aiSettings.provider}` : "Coach Local";
    $("btn-ai-run").classList.toggle("hidden", !isAi || !currentReportId);
    $("btn-ai-session").classList.toggle("hidden", !isAi || !currentRecap || currentRecap.empty);
  }

  function syncAiFormVisibility() {
    const p = $("ai-provider").value;
    $("ai-extra-fields").classList.toggle("hidden", p === "local");
    $("field-base-url").classList.toggle("hidden", p === "gemini");
    $("field-api-key").classList.toggle("hidden", p === "ollama");
    if (p === "ollama" && !$("ai-model").value) $("ai-model").value = "llama3.2";
    if (p === "gemini" && (!$("ai-model").value || $("ai-model").value === "llama3.2")) $("ai-model").value = "gemini-2.5-flash";
    if (p === "openai" && (!$("ai-model").value || $("ai-model").value === "llama3.2")) $("ai-model").value = "gpt-4o-mini";
  }

  $("btn-open-ai").addEventListener("click", () => {
    const prof = aiSettings.player_profile || {};
    if ($("prof-tapping")) $("prof-tapping").value = prof.tapping_style || "auto";
    if ($("prof-device")) $("prof-device").value = prof.input_device || "tablet";
    if ($("prof-goal")) $("prof-goal").value = prof.main_goal || "balanced";
    $("ai-provider").value = aiSettings.provider || "local";
    $("ai-model").value = aiSettings.model || "";
    $("ai-base-url").value = aiSettings.base_url || "http://127.0.0.1:11434";
    $("ai-api-key").value = "";
    $("ai-key-status").textContent = aiSettings.has_api_key ? `(enregistrée : ${aiSettings.api_key_preview})` : "(aucune clé)";
    $("ai-auto-runs").checked = Boolean(aiSettings.auto_enhance_runs);
    syncAiFormVisibility();
    $("ai-modal").classList.remove("hidden");
  });

  $("ai-provider").addEventListener("change", syncAiFormVisibility);
  $("btn-close-ai").addEventListener("click", () => $("ai-modal").classList.add("hidden"));
  $("btn-cancel-ai").addEventListener("click", () => $("ai-modal").classList.add("hidden"));
  $("ai-modal").addEventListener("click", (e) => {
    if (e.target === $("ai-modal")) $("ai-modal").classList.add("hidden");
  });

  $("ai-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const payload = {
      provider: $("ai-provider").value,
      model: $("ai-model").value.trim(),
      base_url: $("ai-base-url").value.trim(),
      auto_enhance_runs: $("ai-auto-runs").checked,
      player_profile: {
        tapping_style: $("prof-tapping")?.value || "auto",
        input_device: $("prof-device")?.value || "tablet",
        main_goal: $("prof-goal")?.value || "balanced",
      },
    };
    const keyVal = $("ai-api-key").value.trim();
    if (keyVal) payload.api_key = keyVal;

    aiSettings = await fetch("/api/settings/ai", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }).then((r) => r.json());

    await loadAiSettings();
    $("ai-modal").classList.add("hidden");
    showToast(`Profil & Coach enregistrés (${aiSettings.provider})`);
  });

  $("btn-ai-run").addEventListener("click", async () => {
    if (!currentReportId) return;
    const btn = $("btn-ai-run");
    btn.disabled = true;
    btn.textContent = "Analyse IA...";
    try {
      const res = await fetch(`/api/runs/${currentReportId}/ai`, { method: "POST" }).then((r) => r.json());
      if (res.report) renderReport(res.report);
      showToast(res.warning || "Coaching IA généré !");
    } catch {
      showToast("Erreur lors de l'appel au Coach IA");
    } finally {
      btn.disabled = false;
      btn.textContent = "✦ Analyser avec l'IA";
    }
  });

  $("btn-ai-session").addEventListener("click", async () => {
    const btn = $("btn-ai-session");
    btn.disabled = true;
    btn.textContent = "Synthèse IA...";
    try {
      const idx = Number($("session-select").value || 0);
      const inc = $("chk-include-sim").checked;
      const res = await fetch(`/api/session/recap/ai?session_index=${idx}&include_simulation=${inc}`, { method: "POST" }).then((r) => r.json());
      if (res.recap) renderSessionRecap(res.recap);
      showToast(res.warning || "Bilan de session IA généré !");
    } catch {
      showToast("Erreur lors de la synthèse IA");
    } finally {
      btn.disabled = false;
      btn.textContent = "✦ Synthèse IA de la session";
    }
  });

  // Interactions Playfield & Replay de Miss
  $("pf-mode-switch")?.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      pfMode = btn.dataset.pf;
      syncPfModeButtons();
      if (currentReport) {
        if (pfMode === "replay") animateMissReplay(currentReport);
        else drawPlayfieldCanvas(currentReport);
      }
    });
  });

  $("btn-miss-prev")?.addEventListener("click", () => {
    const misses = currentReport?.mechanical_diagnosis?.miss_details || [];
    if (!misses.length) return;
    selectedMissIdx = (selectedMissIdx - 1 + misses.length) % misses.length;
    pfMode = "replay";
    syncPfModeButtons();
    updateMissSelectionUI(currentReport);
    animateMissReplay(currentReport);
  });

  $("btn-miss-next")?.addEventListener("click", () => {
    const misses = currentReport?.mechanical_diagnosis?.miss_details || [];
    if (!misses.length) return;
    selectedMissIdx = (selectedMissIdx + 1) % misses.length;
    pfMode = "replay";
    syncPfModeButtons();
    updateMissSelectionUI(currentReport);
    animateMissReplay(currentReport);
  });

  $("btn-open-full-replay")?.addEventListener("click", () => {
    if (!currentReportId || !window.OsuReplayPlayer) return;
    window.OsuReplayPlayer.openForRun(currentReportId);
  });

  $("btn-pf-open-replay")?.addEventListener("click", () => {
    if (!currentReportId || !window.OsuReplayPlayer) return;
    window.OsuReplayPlayer.openForRun(currentReportId);
  });

  $("btn-miss-jump-full-replay")?.addEventListener("click", () => {
    if (!currentReportId || !window.OsuReplayPlayer) return;
    const misses = currentReport?.mechanical_diagnosis?.miss_details || [];
    const m = misses[selectedMissIdx];
    window.OsuReplayPlayer.openForRun(currentReportId, m?.time_ms ?? null);
  });

  $("btn-miss-animate")?.addEventListener("click", () => {
    if (!currentReport) return;
    pfMode = "replay";
    syncPfModeButtons();
    animateMissReplay(currentReport);
  });

  $("pf-zoom-switch")?.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      pfZoomMode = btn.dataset.pfz;
      pfMode = "replay";
      syncPfModeButtons();
      if (currentReport) drawPlayfieldCanvas(currentReport);
    });
  });

  $("pf-grid-switch")?.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      pfGridRes = btn.dataset.pfg;
      pfDrillCell = null;
      pfHoverCell = null;
      syncPfModeButtons();
      if (currentReport) drawPlayfieldCanvas(currentReport);
    });
  });

  $("btn-pf-drill-back")?.addEventListener("click", () => {
    pfDrillCell = null;
    pfHoverCell = null;
    syncPfModeButtons();
    if (currentReport) drawPlayfieldCanvas(currentReport);
  });

  const pfCanvasEl = $("playfield-canvas");
  if (pfCanvasEl) {
    pfCanvasEl.addEventListener("mousemove", (ev) => {
      if (pfMode !== "heatmap" || !currentReport) {
        pfCanvasEl.style.cursor = "default";
        return;
      }
      const rect = pfCanvasEl.getBoundingClientRect();
      const mx = ((ev.clientX - rect.left) / Math.max(1, rect.width)) * 560;
      const my = ((ev.clientY - rect.top) / Math.max(1, rect.height)) * 420;

      const hitDot = pfMissHitDots.find((d) => Math.hypot(mx - d.x, my - d.y) <= d.r);
      if (hitDot) {
        pfCanvasEl.style.cursor = "pointer";
        return;
      }
      if (!pfDrillCell && pfHeatmapHitBoxes.length) {
        const hitCell = pfHeatmapHitBoxes.find((b) => mx >= b.x && mx <= b.x + b.w && my >= b.y && my <= b.y + b.h);
        pfCanvasEl.style.cursor = hitCell ? "pointer" : "default";
        const changed = (hitCell?.row !== pfHoverCell?.row) || (hitCell?.col !== pfHoverCell?.col);
        if (changed) {
          pfHoverCell = hitCell ? { row: hitCell.row, col: hitCell.col } : null;
          drawPlayfieldCanvas(currentReport);
        }
      } else {
        pfCanvasEl.style.cursor = "default";
      }
    });

    pfCanvasEl.addEventListener("mouseleave", () => {
      if (pfHoverCell && currentReport) {
        pfHoverCell = null;
        drawPlayfieldCanvas(currentReport);
      }
    });

    pfCanvasEl.addEventListener("click", (ev) => {
      if (pfMode !== "heatmap" || !currentReport) return;
      const rect = pfCanvasEl.getBoundingClientRect();
      const mx = ((ev.clientX - rect.left) / Math.max(1, rect.width)) * 560;
      const my = ((ev.clientY - rect.top) / Math.max(1, rect.height)) * 420;

      // 1) Clic sur un point de Miss -> ouvre directement son Replay !
      const hitDot = pfMissHitDots.find((d) => Math.hypot(mx - d.x, my - d.y) <= d.r);
      if (hitDot) {
        selectedMissIdx = hitDot.missIdx;
        pfMode = "replay";
        syncPfModeButtons();
        updateMissSelectionUI(currentReport);
        animateMissReplay(currentReport);
        return;
      }

      // 2) Clic sur une case 3x3 -> zoom & division en 9 sous-zones !
      if (!pfDrillCell && pfHeatmapHitBoxes.length) {
        const hitCell = pfHeatmapHitBoxes.find((b) => mx >= b.x && mx <= b.x + b.w && my >= b.y && my <= b.y + b.h);
        if (hitCell) {
          pfDrillCell = { row: hitCell.row, col: hitCell.col, label: hitCell.label };
          pfHoverCell = null;
          syncPfModeButtons();
          drawPlayfieldCanvas(currentReport);
        }
      }
    });
  }

  // Interactions Zones de Confort
  $("comfort-axis-switch")?.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      comfortAxis = btn.dataset.axis;
      $("comfort-axis-switch").querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      renderComfortBadgesAndInsight();
      drawComfortChart();
    });
  });

  const comfortCanvas = $("comfort-canvas");
  const comfortTip = $("comfort-tooltip");
  if (comfortCanvas && comfortTip) {
    let lastComfortHover = -1;
    comfortCanvas.addEventListener("mousemove", (ev) => {
      if (!comfortHitCache.length) return;
      const rect = comfortCanvas.getBoundingClientRect();
      const mx = ev.clientX - rect.left;
      let best = -1;
      let bestDx = Infinity;
      comfortHitCache.forEach((c, idx) => {
        const dx = Math.abs(c.x - mx);
        if (dx < c.w * 0.52 && dx < bestDx) {
          bestDx = dx;
          best = idx;
        }
      });
      if (best !== lastComfortHover) {
        lastComfortHover = best;
        drawComfortChart(best);
      }
      if (best < 0) {
        comfortTip.classList.add("hidden");
        return;
      }
      const hit = comfortHitCache[best];
      const b = hit.b;
      const statusTxt = b.status === "comfort" ? "Zone de confort" : (b.status === "wall" ? "Plafond / Mur" : "Zone de progression");
      comfortTip.innerHTML = `
        <div class="tt-title">${escapeHtml(b.label)} · ${statusTxt}</div>
        <div class="tt-row"><span>Runs analysées</span><b>${b.runs}</b></div>
        <div class="tt-row"><span>Accuracy moy.</span><b class="tone-early">${b.avg_acc.toFixed(2)}%</b></div>
        <div class="tt-row"><span>UR moyen</span><b class="tone-accent">${b.avg_ur > 0 ? b.avg_ur.toFixed(1) : "—"}</b></div>
        <div class="tt-row"><span>Miss / Offset</span><b>${b.avg_misses}m · ${b.avg_offset >= 0 ? "+" : ""}${b.avg_offset.toFixed(1)} ms</b></div>
      `;
      comfortTip.classList.remove("hidden");
      positionTooltip(comfortTip, comfortCanvas.parentElement, hit.x, hit.y);
    });
    comfortCanvas.addEventListener("mouseleave", () => {
      lastComfortHover = -1;
      comfortTip.classList.add("hidden");
      drawComfortChart(-1);
    });
  }

  // Interactions Objectifs de Session
  $("btn-goals-toggle-form")?.addEventListener("click", () => {
    $("goal-add-form")?.classList.toggle("hidden");
  });

  $("goal-type-select")?.addEventListener("change", (e) => {
    const t = e.target.value;
    const inp = $("goal-threshold-input");
    if (!inp) return;
    if (t === "ur_under") { inp.classList.remove("hidden"); inp.value = "150"; inp.placeholder = "UR max"; }
    else if (t === "acc_over") { inp.classList.remove("hidden"); inp.value = "93.0"; inp.placeholder = "Acc % min"; }
    else if (t === "max_misses") { inp.classList.remove("hidden"); inp.value = "2"; inp.placeholder = "Miss max"; }
    else { inp.classList.add("hidden"); inp.value = "0"; }
  });

  $("goal-add-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const idx = Number($("session-select")?.value || 0);
    const inc = Boolean($("chk-include-sim")?.checked);
    const res = await fetch("/api/goals", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        type: $("goal-type-select").value,
        threshold: Number($("goal-threshold-input").value || 0),
        target_count: Number($("goal-count-input").value || 1),
        session_index: idx,
        include_simulation: inc,
      }),
    }).then((r) => r.json());
    renderSessionGoals(res);
    $("goal-add-form").classList.add("hidden");
    showToast("Objectif ajouté à la session !");
  });

  $("btn-goals-regen")?.addEventListener("click", async () => {
    const idx = Number($("session-select")?.value || 0);
    const inc = Boolean($("chk-include-sim")?.checked);
    const res = await fetch(`/api/goals/generate?session_index=${idx}&include_simulation=${inc}`, {
      method: "POST",
    }).then((r) => r.json());
    renderSessionGoals(res);
    showToast("Nouveaux objectifs générés selon ton niveau !");
  });

  // Interactions Chat Coach (Run + Session)
  $("run-ask-form")?.addEventListener("submit", (e) => {
    e.preventDefault();
    sendAskCoach("run", $("run-ask-input")?.value);
  });
  $("run-ask-chips")?.querySelectorAll(".quick-q-chip").forEach((btn) => {
    btn.addEventListener("click", () => sendAskCoach("run", btn.dataset.q));
  });
  $("session-ask-form")?.addEventListener("submit", (e) => {
    e.preventDefault();
    sendAskCoach("session", $("session-ask-input")?.value);
  });
  $("session-ask-chips")?.querySelectorAll(".quick-q-chip").forEach((btn) => {
    btn.addEventListener("click", () => sendAskCoach("session", btn.dataset.q));
  });

  // ==================== ACTIONS GÉNÉRALES & RACCOURCIS ====================
  async function triggerSim(instant) {
    try {
      const url = instant ? "/api/simulate/start?instant=true" : "/api/simulate/start?duration=14";
      await fetch(url, { method: "POST" });
      showToast(instant ? "Exemple instantané généré !" : "Simulation lancée (14s) !");
    } catch {
      showToast("Erreur simulation");
    }
  }

  $("btn-sim-live").addEventListener("click", () => triggerSim(false));
  $("btn-sim-instant-side")?.addEventListener("click", () => triggerSim(true));
  $("btn-sim-instant")?.addEventListener("click", () => triggerSim(true));
  $("btn-empty-sim")?.addEventListener("click", () => triggerSim(false));
  $("btn-empty-instant")?.addEventListener("click", () => triggerSim(true));
  $("btn-cockpit-sim")?.addEventListener("click", () => triggerSim(false));

  $("session-select").addEventListener("change", () => loadSessionRecap());
  $("chk-include-sim").addEventListener("change", () => loadSessionRecap(0));
  $("btn-refresh-session").addEventListener("click", () => loadSessionRecap());
  $("history-search").addEventListener("input", () => renderRunsTable(allRunsCache));

  $("btn-copy-obs").addEventListener("click", async () => {
    const url = `${window.location.origin}/overlay`;
    try {
      await navigator.clipboard.writeText(url);
      showToast(`URL Overlay OBS copiée : ${url}`);
    } catch {
      showToast(`URL Overlay : ${url}`);
    }
  });

  // Raccourcis clavier discrets (hors saisie texte)
  window.addEventListener("keydown", (e) => {
    if (window.OsuReplayPlayer?.open) return;
    if (e.key === "Escape") {
      $("ai-modal").classList.add("hidden");
      closeTimelineModal();
      setSidebarOpen(false);
      return;
    }
    if (tlModal.open) return;
    if (["INPUT", "SELECT", "TEXTAREA"].includes(document.activeElement?.tagName)) return;
    if (e.key === "1") switchTab("run");
    else if (e.key === "2") switchTab("session");
    else if (e.key === "3") switchTab("history");
    else if (e.key === "4") switchTab("maps");
    else if (e.key === "5") switchTab("live");
    else if (e.key === "6") switchTab("wiki");
  });

  window.addEventListener("resize", () => {
    if (tlModal.open && currentReport) {
      drawModalTimeline();
    }
    if (currentTab === "run" && currentReport) {
      drawSkillRadar(currentReport.skill_scores || {});
      drawTimeline(currentReport);
      drawHistogram(currentReport);
      drawPlayfieldCanvas(currentReport);
    }
    if (currentTab === "session" && currentRecap && !currentRecap.empty) {
      drawSessionChart(currentRecap.series || []);
    }
    if (currentTab === "history") {
      if (progressionData) drawProgressionChart(progressionData.series || []);
      if (comfortData) drawComfortChart();
    }
    if (currentTab === "maps" && currentMapHistory && !currentMapHistory.empty) {
      drawMapHistoryChart(currentMapHistory);
    }
    if (currentTab === "live" && lastLiveSnap) {
      drawHitErrorBar($("cockpit-heb-canvas"), lastLiveSnap, 88);
    }
  });

  // ==================== AUTO-UPDATE & VERSION ====================
  let initialAppVersion = null;
  let lastUpdateToastState = null;

  async function syncAppVersionAndUpdate(isReconnect = false) {
    try {
      const st = await fetch("/api/status").then((r) => r.json());
      const ver = st.version || null;
      if (ver) {
        const lbl = $("app-version-label");
        if (lbl) lbl.textContent = `osu!lazer · v${ver}`;
        if (initialAppVersion === null) {
          initialAppVersion = ver;
        } else if (isReconnect && ver !== initialAppVersion) {
          showToast(`OsuCoach mis à jour vers v${ver} — rechargement...`);
          setTimeout(() => window.location.reload(), 900);
          return;
        }
      }
      const upd = st.update;
      if (!upd) return;
      if (upd.just_updated_to && !sessionStorage.getItem("osucoach_updated_toast_" + upd.just_updated_to)) {
        sessionStorage.setItem("osucoach_updated_toast_" + upd.just_updated_to, "1");
        showToast(`OsuCoach mis à jour automatiquement vers v${upd.just_updated_to} !`);
      }
      if (upd.state && upd.state !== lastUpdateToastState) {
        if (upd.state === "downloading") {
          showToast(`Mise à jour v${upd.latest_version || ""} en cours de téléchargement...`);
          lastUpdateToastState = upd.state;
        } else if (upd.state === "waiting_for_idle") {
          showToast(`Mise à jour v${upd.latest_version || ""} prête (redémarrage à la fin de la map).`);
          lastUpdateToastState = upd.state;
        } else if (upd.state === "installing") {
          showToast(`Installation d'OsuCoach v${upd.latest_version || ""}...`);
          lastUpdateToastState = upd.state;
        }
      }
    } catch {
      // Ignore pendant un redémarrage
    }
  }

  // ==================== INIT ====================
  async function init() {
    renderWiki();
    await loadAiSettings();
    syncAppVersionAndUpdate(false);
    setInterval(() => syncAppVersionAndUpdate(false), 15000);
    const latestRes = await fetch("/api/runs/latest").then((r) => r.json());
    if (latestRes.report) {
      renderReport(latestRes.report);
    }
    await refreshHistoryAndSkills();

    new window.OsuCoachSocket({
      onLive: renderLive,
      onReport: async (report) => {
        renderReport(report);
        await refreshHistoryAndSkills();
        if (currentTab === "session") await loadSessionRecap(0);
        if (currentTab === "maps" && currentMapHistory?.map?.title) {
          await loadMapHistory(currentMapHistory.map.title, currentMapHistory.map.version || "");
        }
        showToast("Nouveau bilan Post-Map disponible !");
      },
      onConnectionChange: (ok) => {
        if (!ok) {
          $("conn-pill").dataset.state = "offline";
          $("conn-label").textContent = "Reconnexion...";
        } else {
          syncAppVersionAndUpdate(true);
        }
      },
    });
  }

  init();
})();
