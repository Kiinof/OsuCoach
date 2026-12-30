/* Lecteur de Replay Complet osu!lazer 60 FPS + Timeline scrollable avec marqueurs de Miss/Erreurs */
(() => {
  const COMBO_COLORS = ["#ff66aa", "#66ccff", "#88dd55", "#b48aff"];
  const $ = (id) => document.getElementById(id);

  function fmtTimeMs(ms, tenths = false) {
    const sTotal = Math.max(0, ms / 1000);
    const m = Math.floor(sTotal / 60);
    const s = Math.floor(sTotal % 60);
    if (tenths) {
      const t = Math.floor((sTotal - Math.floor(sTotal)) * 10);
      return `${m}:${String(s).padStart(2, "0")}.${t}`;
    }
    return `${m}:${String(s).padStart(2, "0")}`;
  }

  function causeFr(c) {
    if (c === "under_aim") return "Under-aim";
    if (c === "over_aim") return "Over-aim";
    if (c === "off_axis") return "Hors-axe";
    if (c === "notelock") return "Notelock";
    if (c === "early") return "Tapping (tôt)";
    if (c === "late") return "Tapping (tard)";
    return "Miss";
  }

  class OsuReplayPlayer {
    constructor() {
      this.open = false;
      this.currentRunId = null;
      this.data = null;
      this.objects = [];
      this.cursor = { t: [], x: [], y: [], n: 0 };
      this.keys = [];
      this.hits = [];
      this.markers = [];
      this.failMarkers = [];
      this.strainCurve = [];

      // Mode Ghost (2e essai superposé sur la même map)
      this.ghost = null; // { id, label, cursor, hits, failMarkers }

      // Audio réel synchronisé de la map
      this.audioEl = new Audio();
      this.audioEl.preload = "auto";
      this.audioReady = false;
      this.hasAudio = false;
      this.musicEnabled = true;
      this.musicVolume = 0.45;

      this.timeMs = 0;
      this.playing = false;
      this.speed = 1.0;
      this.showCoachHud = true;
      this.soundEnabled = false;
      this.lastFrameWall = 0;
      this.rafId = null;
      this.lastHitPlayedIdx = -1;

      this.scrubbing = false;
      this.audioCtx = null;

      this._bindUI();
    }

    _ensureAudio() {
      if (!this.audioCtx) {
        const AC = window.AudioContext || window.webkitAudioContext;
        if (AC) this.audioCtx = new AC();
      }
      if (this.audioCtx && this.audioCtx.state === "suspended") {
        this.audioCtx.resume().catch(() => {});
      }
    }

    _playHitSound(jCode) {
      if (!this.soundEnabled) return;
      this._ensureAudio();
      if (!this.audioCtx) return;
      try {
        const now = this.audioCtx.currentTime;
        const osc = this.audioCtx.createOscillator();
        const gain = this.audioCtx.createGain();
        if (jCode === 3 || jCode === 4) {
          // Miss / SB : petit bruit sourd bas
          osc.type = "triangle";
          osc.frequency.setValueAtTime(145, now);
          osc.frequency.exponentialRampToValueAtTime(65, now + 0.08);
          gain.gain.setValueAtTime(0.11, now);
          gain.gain.exponentialRampToValueAtTime(0.001, now + 0.09);
        } else {
          // Hit normal : soft tick osu!
          osc.type = "sine";
          osc.frequency.setValueAtTime(jCode === 0 ? 780 : 540, now);
          osc.frequency.exponentialRampToValueAtTime(220, now + 0.032);
          gain.gain.setValueAtTime(0.09, now);
          gain.gain.exponentialRampToValueAtTime(0.001, now + 0.038);
        }
        osc.connect(gain);
        gain.connect(this.audioCtx.destination);
        osc.start(now);
        osc.stop(now + 0.1);
      } catch {
        // Ignore audio errors
      }
    }

    _bindUI() {
      $("btn-close-replay")?.addEventListener("click", () => this.close());
      $("replay-modal")?.addEventListener("click", (e) => {
        if (e.target === $("replay-modal")) this.close();
      });

      $("btn-rp-play")?.addEventListener("click", () => this.togglePlay());
      $("btn-rp-prev-miss")?.addEventListener("click", () => this.jumpFail(-1));
      $("btn-rp-next-miss")?.addEventListener("click", () => this.jumpFail(1));
      $("btn-rp-step-back")?.addEventListener("click", () => this.stepMs(-50));
      $("btn-rp-step-fwd")?.addEventListener("click", () => this.stepMs(50));

      $("rp-speed-switch")?.querySelectorAll(".seg-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          this.speed = Number(btn.dataset.spd || 1);
          $("rp-speed-switch").querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
          this._syncMusicRate();
        });
      });

      $("rp-toggle-music")?.addEventListener("change", (e) => {
        this.musicEnabled = Boolean(e.target.checked);
        this._syncMusicPlayback();
      });

      $("rp-music-vol")?.addEventListener("input", (e) => {
        this.musicVolume = Math.max(0, Math.min(1, Number(e.target.value || 45) / 100));
        this.audioEl.volume = this.musicVolume;
      });

      $("rp-ghost-select")?.addEventListener("change", async (e) => {
        const gid = Number(e.target.value || 0);
        if (!gid) {
          this.ghost = null;
          $("rp-legend-ghost")?.classList.add("hidden");
          this.renderFrame();
          this.drawTimeline();
          return;
        }
        await this.loadGhost(gid);
      });

      $("rp-toggle-hud")?.addEventListener("change", (e) => {
        this.showCoachHud = Boolean(e.target.checked);
        this.renderFrame();
      });
      $("rp-toggle-sound")?.addEventListener("change", (e) => {
        this.soundEnabled = Boolean(e.target.checked);
        if (this.soundEnabled) this._ensureAudio();
      });

      // Scrubbing + molette sur la barre Timeline
      const tlCanvas = $("replay-timeline-canvas");
      const tlTip = $("replay-timeline-tooltip");
      if (tlCanvas) {
        const timeFromClientX = (clientX) => {
          const rect = tlCanvas.getBoundingClientRect();
          const frac = Math.max(0, Math.min(1, (clientX - rect.left) / Math.max(1, rect.width)));
          const meta = this.data?.meta;
          if (!meta) return 0;
          return meta.start_ms + frac * (meta.end_ms - meta.start_ms);
        };

        tlCanvas.addEventListener("mousedown", (ev) => {
          if (!this.data) return;
          this.scrubbing = true;
          this.seek(timeFromClientX(ev.clientX));
        });

        window.addEventListener("mousemove", (ev) => {
          if (!this.open || !this.scrubbing || !this.data) return;
          this.seek(timeFromClientX(ev.clientX));
        });

        window.addEventListener("mouseup", () => {
          this.scrubbing = false;
        });

        tlCanvas.addEventListener("mousemove", (ev) => {
          if (!this.data || !tlTip) return;
          const rect = tlCanvas.getBoundingClientRect();
          const mx = ev.clientX - rect.left;
          const tHover = timeFromClientX(ev.clientX);
          const meta = this.data.meta;

          // Cherche un marqueur proche (±1.5% de la durée ou ±1200ms)
          const tol = Math.max(600, (meta.end_ms - meta.start_ms) * 0.015);
          let nearest = null;
          let bestDt = tol;
          for (const mk of this.markers) {
            const dt = Math.abs(mk.t - tHover);
            // Priorité aux Miss/SB sur les 100
            const weight = (mk.j === "miss" || mk.j === "sb") ? dt * 0.45 : dt;
            if (weight < bestDt) {
              bestDt = weight;
              nearest = mk;
            }
          }

          const relHover = Math.max(0, tHover - meta.start_ms);
          let extra = "";
          if (nearest) {
            const jLbl = nearest.j === "miss"
              ? `Miss (${causeFr(nearest.cause)})`
              : (nearest.j === "sb" ? "Sliderbreak" : `${nearest.j}${nearest.off != null ? ` (${nearest.off >= 0 ? "+" : ""}${nearest.off} ms)` : ""}`);
            extra = `<div class="tt-row"><span>Événement</span><b class="${nearest.j === "miss" || nearest.j === "sb" ? "tone-alert" : (nearest.j === "50" ? "tone-late" : "tone-sync")}">${jLbl}</b></div>`;
          }
          tlTip.innerHTML = `<div class="tt-title">${fmtTimeMs(relHover, true)}</div>${extra}`;
          tlTip.classList.remove("hidden");
          const tipW = tlTip.offsetWidth || 130;
          const left = Math.max(6, Math.min(rect.width - tipW - 6, mx - tipW / 2));
          tlTip.style.left = `${left}px`;
          tlTip.style.top = "-48px";
        });

        tlCanvas.addEventListener("mouseleave", () => {
          tlTip?.classList.add("hidden");
        });

        // Molette pour scroller dans le temps sur la timeline ET sur le canvas replay
        const onWheelScroll = (ev) => {
          if (!this.open || !this.data) return;
          ev.preventDefault();
          const step = ev.shiftKey ? 40 : 280;
          const dir = ev.deltaY > 0 ? 1 : -1;
          this.seek(this.timeMs + dir * step);
        };
        tlCanvas.addEventListener("wheel", onWheelScroll, { passive: false });
        $("replay-stage-canvas")?.addEventListener("wheel", onWheelScroll, { passive: false });
      }

      // Clic sur le canvas replay = play/pause
      $("replay-stage-canvas")?.addEventListener("click", () => {
        if (this.open && this.data) this.togglePlay();
      });

      // Raccourcis clavier quand la modale replay est ouverte
      window.addEventListener("keydown", (e) => {
        if (!this.open) return;
        if (e.key === "Escape") {
          e.preventDefault();
          this.close();
        } else if (e.key === " ") {
          e.preventDefault();
          this.togglePlay();
        } else if (e.key === "ArrowLeft") {
          e.preventDefault();
          this.stepMs(e.shiftKey ? -50 : -500);
        } else if (e.key === "ArrowRight") {
          e.preventDefault();
          this.stepMs(e.shiftKey ? 50 : 500);
        } else if (e.key === "n" || e.key === "N") {
          this.jumpFail(1);
        } else if (e.key === "p" || e.key === "P") {
          this.jumpFail(-1);
        }
      });

      window.addEventListener("resize", () => {
        if (this.open && this.data) {
          this.renderFrame();
          this.drawTimeline();
        }
      });
    }

    _syncMusicRate() {
      if (!this.hasAudio || !this.data) return;
      const rate = Math.max(0.25, Math.min(2.0, this.speed * Number(this.data.meta?.clock_rate || 1.0)));
      try {
        this.audioEl.preservesPitch = true;
        this.audioEl.playbackRate = rate;
      } catch {
        // Ignore unsupported playbackRate
      }
    }

    _syncMusicPlayback(forceSeek = false) {
      if (!this.hasAudio || !this.data) {
        this.audioEl.pause();
        return;
      }
      if (!this.musicEnabled || !this.playing || this.scrubbing || !this.open) {
        this.audioEl.pause();
        return;
      }
      const targetSec = Math.max(0, this.timeMs / 1000.0);
      this._syncMusicRate();
      this.audioEl.volume = this.musicVolume;
      if (forceSeek || Math.abs((this.audioEl.currentTime || 0) - targetSec) > 0.085) {
        try {
          if (Number.isFinite(this.audioEl.duration) && targetSec < this.audioEl.duration) {
            this.audioEl.currentTime = targetSec;
          } else if (!Number.isFinite(this.audioEl.duration)) {
            this.audioEl.currentTime = targetSec;
          }
        } catch {
          // Audio not seekable yet
        }
      }
      if (this.audioEl.paused) {
        this.audioEl.play().catch(() => {});
      }
    }

    _decodeCursorDeltas(deltas) {
      const nPts = Math.floor((deltas || []).length / 3);
      const ct = new Float64Array(nPts);
      const cx = new Float32Array(nPts);
      const cy = new Float32Array(nPts);
      let at = 0, ax = 0, ay = 0;
      for (let i = 0; i < nPts; i++) {
        at += deltas[i * 3];
        ax += deltas[i * 3 + 1];
        ay += deltas[i * 3 + 2];
        ct[i] = at;
        cx[i] = ax * 0.5;
        cy[i] = ay * 0.5;
      }
      return { t: ct, x: cx, y: cy, n: nPts };
    }

    async loadGhost(ghostRunId) {
      try {
        const resp = await fetch(`/api/runs/${ghostRunId}/replay`);
        if (!resp.ok) return;
        const gData = await resp.json();
        const sel = $("rp-ghost-select");
        const opt = sel?.querySelector(`option[value="${ghostRunId}"]`);
        this.ghost = {
          id: ghostRunId,
          label: opt ? opt.textContent : `Run #${ghostRunId}`,
          cursor: this._decodeCursorDeltas(gData.cursor_deltas || []),
          hits: gData.hits || [],
          failMarkers: (gData.markers || []).filter((m) => m.j === "miss" || m.j === "sb"),
        };
        if (sel) sel.value = String(ghostRunId);
        $("rp-legend-ghost")?.classList.remove("hidden");
        this.renderFrame();
        this.drawTimeline();
      } catch {
        // Ignore ghost load error
      }
    }

    async openForRun(runId, jumpToMs = null, ghostRunId = null) {
      try {
        const [resp, sibResp] = await Promise.all([
          fetch(`/api/runs/${runId}/replay`),
          fetch(`/api/runs/${runId}/siblings`).catch(() => null),
        ]);
        if (!resp.ok) {
          const err = await resp.json().catch(() => ({}));
          if (window.osucoachToast) {
            window.osucoachToast(err.detail || "Replay complet indisponible pour cette ancienne run.");
          }
          return false;
        }
        const data = await resp.json();
        const sibJson = sibResp && sibResp.ok ? await sibResp.json() : { siblings: [] };
        this.currentRunId = runId;
        this.ghost = null;
        $("rp-legend-ghost")?.classList.add("hidden");
        this._loadData(data, sibJson.siblings || []);
        this.open = true;
        $("replay-modal")?.classList.remove("hidden");
        document.body.style.overflow = "hidden";

        if (ghostRunId) {
          await this.loadGhost(ghostRunId);
        }

        const meta = this.data.meta;
        if (jumpToMs != null && Number.isFinite(jumpToMs)) {
          this.seek(Math.max(meta.start_ms, jumpToMs - 1200));
        } else {
          this.seek(meta.start_ms);
        }
        this.playing = true;
        this._syncPlayButton();
        this._syncMusicPlayback(true);
        this._startLoop();
        return true;
      } catch {
        if (window.osucoachToast) window.osucoachToast("Erreur lors du chargement du replay.");
        return false;
      }
    }

    close() {
      this.open = false;
      this.playing = false;
      this.scrubbing = false;
      this.audioEl.pause();
      if (this.rafId) {
        cancelAnimationFrame(this.rafId);
        this.rafId = null;
      }
      $("replay-modal")?.classList.add("hidden");
      document.body.style.overflow = "";
    }

    _loadData(data, siblings = []) {
      this.data = data;
      const meta = data.meta || {};

      // Dépaquette les objets
      this.objects = (data.objects || []).map((o, idx) => ({
        idx,
        x: o[0],
        y: o[1],
        t: o[2],
        end: o[3],
        type: o[4], // 0=circle, 1=slider, 2=spinner
        slides: o[5] || 1,
        comboNum: o[6] || 1,
        comboIdx: o[7] || 0,
        curve: o[8] || null,
      }));

      this.cursor = this._decodeCursorDeltas(data.cursor_deltas || []);
      this.keys = data.keys || [];
      this.hits = data.hits || [];
      this.markers = data.markers || [];
      this.failMarkers = this.markers.filter((m) => m.j === "miss" || m.j === "sb");
      this.strainCurve = Array.isArray(data.strain_curve) ? data.strain_curve : [];

      // Configure l'audio réel de la map si disponible
      this.hasAudio = Boolean(meta.has_audio && this.currentRunId);
      this.audioEl.pause();
      if (this.hasAudio) {
        this.audioEl.src = `/api/runs/${this.currentRunId}/audio`;
        this.audioEl.volume = this.musicVolume;
        this.audioEl.load();
      } else {
        this.audioEl.removeAttribute("src");
      }
      const mChk = $("rp-toggle-music");
      const mLbl = $("rp-music-label");
      const mVol = $("rp-music-vol");
      if (mChk) {
        mChk.disabled = !this.hasAudio;
        mChk.checked = this.hasAudio && this.musicEnabled;
      }
      if (mLbl) mLbl.textContent = this.hasAudio ? "Musique" : "Audio N/A";
      if (mVol) mVol.classList.toggle("hidden", !this.hasAudio);

      // Remplit le sélecteur Ghost (autres essais avec replay sur la même map)
      const gSel = $("rp-ghost-select");
      if (gSel) {
        if (!siblings.length) {
          gSel.innerHTML = '<option value="">Ghost : Aucun autre essai</option>';
          gSel.disabled = true;
        } else {
          gSel.disabled = false;
          gSel.innerHTML = '<option value="">Ghost : Aucun</option>' + siblings.map((s) => (
            `<option value="${s.id}">Ghost #${s.attempt} · ${s.accuracy.toFixed(1)}% · ${s.count_miss}m (${s.rank})</option>`
          )).join("");
        }
      }

      // Met à jour l'en-tête modale
      const titleEl = $("rp-modal-title");
      if (titleEl) titleEl.textContent = `${meta.artist ? meta.artist + " — " : ""}${meta.title || "Replay"}`;
      const subEl = $("rp-modal-sub");
      if (subEl) {
        subEl.textContent = `[${meta.version || ""}] · ${meta.mods || "NM"} · ★${Number(meta.stars || 0).toFixed(2)} · AR ${meta.ar} · CS ${meta.cs} · ${Math.round(meta.bpm || 0)} BPM · ${data.size_kb || 0} Ko`;
      }

      // Chips cliquables pour sauter directement à chaque Miss / Sliderbreak
      const chipsWrap = $("replay-miss-chips");
      if (chipsWrap) {
        if (!this.failMarkers.length) {
          chipsWrap.innerHTML = '<span class="pill pill-emerald">0 Miss / 0 Sliderbreak sur cette run !</span>';
        } else {
          chipsWrap.innerHTML = this.failMarkers.map((mk, i) => {
            const rel = Math.max(0, mk.t - meta.start_ms);
            const lbl = mk.j === "sb" ? "SB" : causeFr(mk.cause);
            return `<button type="button" class="rp-miss-chip tabular" data-jump-ms="${mk.t}">#${i + 1} · ${fmtTimeMs(rel)} · ${lbl}</button>`;
          }).join("");
          chipsWrap.querySelectorAll(".rp-miss-chip").forEach((btn) => {
            btn.addEventListener("click", () => {
              const target = Number(btn.dataset.jumpMs || 0);
              this.seek(Math.max(meta.start_ms, target - 1200));
              if (!this.playing) this.togglePlay();
            });
          });
        }
      }
    }

    togglePlay() {
      if (!this.data) return;
      const meta = this.data.meta;
      if (!this.playing && this.timeMs >= meta.end_ms - 50) {
        this.seek(meta.start_ms);
      }
      this.playing = !this.playing;
      this._syncPlayButton();
      this._syncMusicPlayback(true);
      if (this.playing) {
        this.lastFrameWall = performance.now();
        this._startLoop();
      }
    }

    _syncPlayButton() {
      const btn = $("btn-rp-play");
      if (btn) btn.textContent = this.playing ? "❚❚ Pause" : "▶ Play";
    }

    seek(targetMs) {
      if (!this.data) return;
      const meta = this.data.meta;
      this.timeMs = Math.max(meta.start_ms, Math.min(meta.end_ms, targetMs));
      this.lastHitPlayedIdx = this._bisectHits(this.timeMs);
      this._syncMusicPlayback(true);
      this.renderFrame();
      this.drawTimeline();
    }

    stepMs(delta) {
      if (!this.data) return;
      this.playing = false;
      this._syncPlayButton();
      this.seek(this.timeMs + delta);
    }

    jumpFail(dir) {
      if (!this.data || !this.failMarkers.length) return;
      const meta = this.data.meta;
      // On ajoute un léger décalage pour ne pas rester bloqué sur le même miss
      if (dir > 0) {
        const next = this.failMarkers.find((m) => m.t > this.timeMs + 1350);
        const chosen = next || this.failMarkers[0];
        this.seek(Math.max(meta.start_ms, chosen.t - 1200));
      } else {
        let prev = null;
        for (let i = this.failMarkers.length - 1; i >= 0; i--) {
          if (this.failMarkers[i].t < this.timeMs + 600) {
            prev = this.failMarkers[i];
            break;
          }
        }
        const chosen = prev || this.failMarkers[this.failMarkers.length - 1];
        this.seek(Math.max(meta.start_ms, chosen.t - 1200));
      }
    }

    _bisectHitsArr(arr, tMs) {
      let lo = 0, hi = arr.length;
      while (lo < hi) {
        const mid = (lo + hi) >> 1;
        if (arr[mid][0] <= tMs) lo = mid + 1;
        else hi = mid;
      }
      return lo - 1;
    }

    _bisectHits(tMs) {
      return this._bisectHitsArr(this.hits, tMs);
    }

    _bisectCursorArr(cur, tMs) {
      const ct = cur.t;
      let lo = 0, hi = cur.n;
      while (lo < hi) {
        const mid = (lo + hi) >> 1;
        if (ct[mid] <= tMs) lo = mid + 1;
        else hi = mid;
      }
      return lo;
    }

    _bisectCursor(tMs) {
      return this._bisectCursorArr(this.cursor, tMs);
    }

    _cursorAtArr(cur, tMs) {
      const n = cur.n;
      if (n === 0) return null;
      const idx = this._bisectCursorArr(cur, tMs);
      if (idx <= 0) return [cur.x[0], cur.y[0]];
      if (idx >= n) return [cur.x[n - 1], cur.y[n - 1]];
      const t0 = cur.t[idx - 1];
      const t1 = cur.t[idx];
      const span = t1 - t0;
      if (span <= 0) return [cur.x[idx], cur.y[idx]];
      const u = Math.max(0, Math.min(1, (tMs - t0) / span));
      return [
        cur.x[idx - 1] + (cur.x[idx] - cur.x[idx - 1]) * u,
        cur.y[idx - 1] + (cur.y[idx] - cur.y[idx - 1]) * u,
      ];
    }

    _cursorAt(tMs) {
      return this._cursorAtArr(this.cursor, tMs);
    }

    _sliderBallPos(obj, frac) {
      const pts = obj.curve;
      if (!pts || pts.length < 2) return [obj.x, obj.y];
      const slides = Math.max(1, obj.slides || 1);
      const raw = Math.max(0, Math.min(1, frac)) * slides;
      let sIdx = Math.floor(raw);
      let u = raw - sIdx;
      if (sIdx >= slides) {
        sIdx = slides - 1;
        u = 1.0;
      }
      if (sIdx % 2 === 1) u = 1.0 - u;

      // Échantillonnage linéaire par longueur d'arc
      const n = pts.length;
      const pos = u * (n - 1);
      const i0 = Math.floor(pos);
      const i1 = Math.min(n - 1, i0 + 1);
      const f = pos - i0;
      return [
        pts[i0][0] + (pts[i1][0] - pts[i0][0]) * f,
        pts[i0][1] + (pts[i1][1] - pts[i0][1]) * f,
      ];
    }

    _startLoop() {
      if (this.rafId) cancelAnimationFrame(this.rafId);
      this.lastFrameWall = performance.now();
      const tick = (now) => {
        if (!this.open || !this.data) {
          this.rafId = null;
          return;
        }
        const dtWall = Math.min(80, Math.max(0, now - this.lastFrameWall));
        this.lastFrameWall = now;

        if (this.playing && !this.scrubbing) {
          const meta = this.data.meta;
          const rate = Number(meta.clock_rate || 1.0);
          this.timeMs += dtWall * this.speed * rate;

          // Joue les hitsounds pour les hits franchis
          const curHitIdx = this._bisectHits(this.timeMs);
          if (curHitIdx > this.lastHitPlayedIdx && curHitIdx - this.lastHitPlayedIdx <= 5) {
            for (let k = this.lastHitPlayedIdx + 1; k <= curHitIdx; k++) {
              this._playHitSound(this.hits[k][2]);
            }
          }
          this.lastHitPlayedIdx = curHitIdx;

          if (this.timeMs >= meta.end_ms) {
            this.timeMs = meta.end_ms;
            this.playing = false;
            this._syncPlayButton();
            this.audioEl.pause();
          } else if (this.hasAudio && this.musicEnabled) {
            this._syncMusicPlayback(false);
          }
        }

        this.renderFrame();
        this.drawTimeline();

        if (this.playing) {
          this.rafId = requestAnimationFrame(tick);
        } else {
          this.rafId = null;
        }
      };
      this.rafId = requestAnimationFrame(tick);
    }

    renderFrame() {
      const canvas = $("replay-stage-canvas");
      if (!canvas || !this.data) return;
      const meta = this.data.meta;
      const dpr = window.devicePixelRatio || 1;
      const wrap = canvas.parentElement;
      const cw = Math.max(480, Math.round(wrap ? wrap.clientWidth : 854));
      const ch = Math.max(270, Math.round(wrap ? wrap.clientHeight : 480));
      if (canvas.width !== Math.round(cw * dpr) || canvas.height !== Math.round(ch * dpr)) {
        canvas.width = Math.round(cw * dpr);
        canvas.height = Math.round(ch * dpr);
        canvas.style.width = `${cw}px`;
        canvas.style.height = `${ch}px`;
      }
      const ctx = canvas.getContext("2d");
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

      // Fond écran osu!lazer 16:9 : zone de jeu réelle 640×480 (centres 512×384 + marge 64px G/D et 48px H/B)
      ctx.fillStyle = "#110d1e";
      ctx.fillRect(0, 0, cw, ch);

      const virtW = 920;
      const virtH = 532;
      const scale = Math.min(cw / virtW, ch / virtH);
      // Centre le 512×384 dans le cadre 640×480, lui-même centré avec marge haute/basse pour la Hit Error Bar
      const ox = (cw - 512 * scale) / 2;
      const oy = (ch - 384 * scale) / 2 - 4 * scale;
      const sx = (x) => ox + x * scale;
      const sy = (y) => oy + y * scale;
      const sr = (r) => r * scale;

      // Vraie zone de jeu osu! 640×480 ([-64..576] × [-48..432]) : toutes les notes & sliders restent dedans
      const pfX = sx(-64);
      const pfY = sy(-48);
      const pfW = sr(640);
      const pfH = sr(480);
      ctx.fillStyle = "#181228";
      ctx.fillRect(pfX, pfY, pfW, pfH);
      ctx.strokeStyle = "rgba(255, 102, 170, 0.34)";
      ctx.lineWidth = 1.5;
      ctx.strokeRect(pfX, pfY, pfW, pfH);

      // Repère très discret de la zone des centres 512×384 (uniquement quand Coach HUD est actif)
      if (this.showCoachHud) {
        ctx.save();
        ctx.setLineDash([4, 6]);
        ctx.strokeStyle = "rgba(255, 255, 255, 0.08)";
        ctx.lineWidth = 1;
        ctx.strokeRect(sx(0), sy(0), sr(512), sr(384));
        ctx.restore();
      }

      const t = this.timeMs;
      const preempt = Number(meta.preempt_ms || 600);
      const fadeIn = Number(meta.fade_in_ms || 400);
      const cr = Number(meta.circle_radius || 36.5);
      const rHit = sr(cr);
      const rVis = Math.max(4, rHit * 0.92);

      // 1) Collecte les objets visibles à l'instant t (dessinés du plus futur au plus ancien)
      const visible = [];
      for (let i = 0; i < this.objects.length; i++) {
        const obj = this.objects[i];
        if (obj.t - preempt > t) break;
        if (obj.end + 220 < t) continue;
        visible.push(obj);
      }

      for (let i = visible.length - 1; i >= 0; i--) {
        const obj = visible[i];
        const dtStart = obj.t - t; // >0 avant hit, <0 après hit
        const dtEnd = obj.end - t;
        let alpha = 1.0;
        if (dtStart > preempt - fadeIn) {
          alpha = Math.max(0, Math.min(1, (preempt - dtStart) / Math.max(1, fadeIn)));
        } else if (dtEnd < 0) {
          alpha = Math.max(0, 1 + dtEnd / 180);
        }
        if (alpha <= 0.01) continue;

        const col = COMBO_COLORS[obj.comboIdx % COMBO_COLORS.length];
        ctx.save();
        ctx.globalAlpha = alpha;

        if (obj.type === 2) {
          // Spinner
          const dur = Math.max(1, obj.end - obj.t);
          const prog = Math.max(0, Math.min(1, (t - obj.t) / dur));
          const rad = sr(165 * (1 - prog * 0.78));
          ctx.beginPath();
          ctx.arc(sx(256), sy(192), rad, 0, Math.PI * 2);
          ctx.strokeStyle = "#66ccff";
          ctx.lineWidth = 3;
          ctx.stroke();
          ctx.beginPath();
          ctx.arc(sx(256), sy(192), sr(16), 0, Math.PI * 2);
          ctx.fillStyle = "rgba(255, 102, 170, 0.35)";
          ctx.fill();
          ctx.restore();
          continue;
        }

        // Corps du Slider
        if (obj.type === 1 && obj.curve && obj.curve.length >= 2) {
          ctx.lineCap = "round";
          ctx.lineJoin = "round";
          ctx.beginPath();
          ctx.moveTo(sx(obj.curve[0][0]), sy(obj.curve[0][1]));
          for (let p = 1; p < obj.curve.length; p++) {
            ctx.lineTo(sx(obj.curve[p][0]), sy(obj.curve[p][1]));
          }
          // Bordure extérieure blanche
          ctx.strokeStyle = "rgba(255, 255, 255, 0.78)";
          ctx.lineWidth = rVis * 2;
          ctx.stroke();
          // Intérieur sombre teinté combo
          ctx.strokeStyle = "#241b3a";
          ctx.lineWidth = Math.max(2, rVis * 1.82);
          ctx.stroke();
          ctx.strokeStyle = col;
          ctx.globalAlpha = alpha * 0.24;
          ctx.lineWidth = Math.max(2, rVis * 1.72);
          ctx.stroke();
          ctx.globalAlpha = alpha;

          // Flèche de reverse si aller-retour (slides >= 2)
          if (obj.slides >= 2) {
            const last = obj.curve[obj.curve.length - 1];
            ctx.fillStyle = "#ffffff";
            ctx.font = `900 ${Math.max(10, Math.round(rVis * 0.65))}px 'Exo 2', sans-serif`;
            ctx.textAlign = "center";
            ctx.textBaseline = "middle";
            ctx.fillText("↺", sx(last[0]), sy(last[1]));
          }
        }

        // Tête du cercle / slider (visible jusqu'au moment du hit + court fondu)
        if (t <= obj.t + 140) {
          const headAlpha = t > obj.t ? Math.max(0, 1 - (t - obj.t) / 140) : 1;
          ctx.globalAlpha = alpha * headAlpha;

          if (this.showCoachHud) {
            ctx.save();
            ctx.setLineDash([3, 3]);
            ctx.beginPath();
            ctx.arc(sx(obj.x), sy(obj.y), rHit, 0, Math.PI * 2);
            ctx.strokeStyle = "rgba(255, 255, 255, 0.25)";
            ctx.lineWidth = 1;
            ctx.stroke();
            ctx.restore();
          }

          // Remplissage cercle + contour blanc osu!
          ctx.beginPath();
          ctx.arc(sx(obj.x), sy(obj.y), rVis, 0, Math.PI * 2);
          ctx.fillStyle = col;
          ctx.fill();
          ctx.lineWidth = Math.max(2, sr(3.2));
          ctx.strokeStyle = "#ffffff";
          ctx.stroke();

          // Numéro de combo
          ctx.fillStyle = "#ffffff";
          ctx.font = `900 ${Math.max(11, Math.round(rVis * 0.78))}px 'Exo 2', sans-serif`;
          ctx.textAlign = "center";
          ctx.textBaseline = "middle";
          ctx.fillText(String(obj.comboNum), sx(obj.x), sy(obj.y) + 1);

          // Cercle d'approche (AR exact !)
          if (dtStart > 0 && dtStart <= preempt) {
            const frac = dtStart / preempt; // 1 -> 0
            const appR = rVis * (1 + frac * 2.1);
            ctx.beginPath();
            ctx.arc(sx(obj.x), sy(obj.y), appR, 0, Math.PI * 2);
            ctx.strokeStyle = col;
            ctx.lineWidth = Math.max(1.8, sr(2.4));
            ctx.globalAlpha = alpha * Math.min(0.95, (1 - frac * 0.5));
            ctx.stroke();
          }
        }

        // Sliderball animée pendant la glisse
        if (obj.type === 1 && t >= obj.t && t <= obj.end) {
          const frac = (t - obj.t) / Math.max(1, obj.end - obj.t);
          const [bx, by] = this._sliderBallPos(obj, frac);
          ctx.globalAlpha = 1;
          ctx.beginPath();
          ctx.arc(sx(bx), sy(by), rVis * 1.55, 0, Math.PI * 2);
          ctx.strokeStyle = "rgba(255, 255, 255, 0.35)";
          ctx.lineWidth = 2;
          ctx.stroke();

          ctx.beginPath();
          ctx.arc(sx(bx), sy(by), rVis * 0.86, 0, Math.PI * 2);
          ctx.fillStyle = "rgba(255, 255, 255, 0.22)";
          ctx.fill();
          ctx.lineWidth = 2.6;
          ctx.strokeStyle = "#ffffff";
          ctx.stroke();
        }

        ctx.restore();
      }

      // 2) Pop-ups de jugements (100 / 50 / Miss / SB) pendant 480 ms
      const hitEndIdx = this._bisectHits(t);
      for (let k = hitEndIdx; k >= 0; k--) {
        const h = this.hits[k];
        const age = t - h[0];
        if (age > 480) break;
        const jCode = h[2];
        if (jCode === 0) continue; // Garde l'écran propre (affiche 100/50/Miss/SB)
        const obj = h[1] >= 0 && h[1] < this.objects.length ? this.objects[h[1]] : null;
        if (!obj) continue;
        const pAlpha = Math.max(0, 1 - age / 480);
        const rise = (age / 480) * 14;
        const label = jCode === 1 ? "100" : (jCode === 2 ? "50" : (jCode === 4 ? "SB" : "✕"));
        const color = jCode === 1 ? "#88dd55" : (jCode === 2 ? "#ffaa33" : "#ff5566");

        ctx.save();
        ctx.globalAlpha = pAlpha;
        ctx.font = `900 ${Math.max(14, Math.round(rVis * 0.85))}px 'Exo 2', sans-serif`;
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillStyle = color;
        ctx.shadowColor = "rgba(0,0,0,0.75)";
        ctx.shadowBlur = 6;
        ctx.fillText(label, sx(obj.x), sy(obj.y) - rise);
        ctx.restore();
      }

      // 3a) Traînée + Curseur Ghost (cyan) si comparateur actif
      if (this.ghost && this.ghost.cursor.n > 0) {
        const gCur = this.ghost.cursor;
        const gPos = this._cursorAtArr(gCur, t);
        const gStart = t - 135;
        const gEndI = this._bisectCursorArr(gCur, t);
        const gTrail = [];
        for (let i = Math.max(0, gEndI - 24); i < gEndI; i++) {
          if (gCur.t[i] >= gStart) {
            gTrail.push([gCur.x[i], gCur.y[i], (gCur.t[i] - gStart) / 135]);
          }
        }
        if (gPos) gTrail.push([gPos[0], gPos[1], 1.0]);

        for (let i = 1; i < gTrail.length; i++) {
          const p0 = gTrail[i - 1];
          const p1 = gTrail[i];
          ctx.beginPath();
          ctx.moveTo(sx(p0[0]), sy(p0[1]));
          ctx.lineTo(sx(p1[0]), sy(p1[1]));
          ctx.strokeStyle = `rgba(102, 204, 255, ${0.10 + p1[2] * 0.52})`;
          ctx.lineWidth = Math.max(2, sr(2.0 + p1[2] * 4.2));
          ctx.lineCap = "round";
          ctx.stroke();
        }
        if (gPos) {
          const gxp = sx(gPos[0]);
          const gyp = sy(gPos[1]);
          ctx.beginPath();
          ctx.arc(gxp, gyp, Math.max(5, sr(7.5)), 0, Math.PI * 2);
          ctx.fillStyle = "rgba(102, 204, 255, 0.82)";
          ctx.fill();
          ctx.lineWidth = 2;
          ctx.strokeStyle = "#ffffff";
          ctx.stroke();

          ctx.fillStyle = "#99ddff";
          ctx.font = "800 9.5px 'JetBrains Mono', monospace";
          ctx.textAlign = "center";
          ctx.fillText("GHOST", gxp, gyp - Math.max(10, sr(11)));
        }
      }

      // 3b) Traînée + Curseur joueur principal (rose)
      if (this.cursor.n > 0) {
        const curPos = this._cursorAt(t);
        const trailStart = t - 135;
        const endI = this._bisectCursor(t);
        const trailPts = [];
        for (let i = Math.max(0, endI - 24); i < endI; i++) {
          if (this.cursor.t[i] >= trailStart) {
            trailPts.push([this.cursor.x[i], this.cursor.y[i], (this.cursor.t[i] - trailStart) / 135]);
          }
        }
        if (curPos) trailPts.push([curPos[0], curPos[1], 1.0]);

        for (let i = 1; i < trailPts.length; i++) {
          const p0 = trailPts[i - 1];
          const p1 = trailPts[i];
          ctx.beginPath();
          ctx.moveTo(sx(p0[0]), sy(p0[1]));
          ctx.lineTo(sx(p1[0]), sy(p1[1]));
          ctx.strokeStyle = `rgba(255, 102, 170, ${0.12 + p1[2] * 0.65})`;
          ctx.lineWidth = Math.max(2, sr(2.2 + p1[2] * 5.0));
          ctx.lineCap = "round";
          ctx.stroke();
        }

        if (curPos) {
          const cxp = sx(curPos[0]);
          const cyp = sy(curPos[1]);
          ctx.beginPath();
          ctx.arc(cxp, cyp, Math.max(5.5, sr(8.5)), 0, Math.PI * 2);
          ctx.fillStyle = "#ffffff";
          ctx.shadowColor = "#ff66aa";
          ctx.shadowBlur = 12;
          ctx.fill();
          ctx.shadowBlur = 0;
          ctx.lineWidth = 2.5;
          ctx.strokeStyle = "#ff66aa";
          ctx.stroke();
        }
      }

      // 4) Coach HUD (compteurs live, K1/K2, Hit Error Bar)
      if (this.showCoachHud) {
        this._drawCoachHud(ctx, cw, ch, t, hitEndIdx, meta);
      }

      // Horloge sous le lecteur
      const timeLabel = $("rp-time-display");
      if (timeLabel) {
        const relCur = Math.max(0, t - meta.start_ms);
        const relTot = Math.max(1, meta.end_ms - meta.start_ms);
        timeLabel.textContent = `${fmtTimeMs(relCur, true)} / ${fmtTimeMs(relTot)}`;
      }
    }

    _drawCoachHud(ctx, cw, ch, t, hitEndIdx, meta) {
      // Compteurs live (300/100/50/Miss + Acc + Combo)
      let c300 = 0, c100 = 0, c50 = 0, cMiss = 0, combo = 0;
      const recentErrs = [];
      for (let i = 0; i <= hitEndIdx; i++) {
        const h = this.hits[i];
        const jc = h[2];
        if (jc === 0) { c300++; combo++; }
        else if (jc === 1) { c100++; combo++; }
        else if (jc === 2) { c50++; combo++; }
        else { cMiss++; combo = 0; }
        if (h[3] != null && i > hitEndIdx - 28) {
          recentErrs.push([h[3], t - h[0]]);
        }
      }
      const tot = c300 + c100 + c50 + cMiss;
      const acc = tot > 0 ? ((300 * c300 + 100 * c100 + 50 * c50) / (300 * tot)) * 100 : 100;

      // Coin haut droit : Acc & Combo
      ctx.save();
      ctx.textAlign = "right";
      ctx.fillStyle = "#ffffff";
      ctx.font = "900 22px 'Exo 2', sans-serif";
      ctx.fillText(`${acc.toFixed(2)}%`, cw - 16, 30);
      ctx.fillStyle = "#ff99cc";
      ctx.font = "800 13px 'JetBrains Mono', monospace";
      ctx.fillText(`${combo}x`, cw - 16, 49);
      ctx.fillStyle = "rgba(255,255,255,0.62)";
      ctx.font = "700 11px 'JetBrains Mono', monospace";
      ctx.fillText(`${c300} · ${c100} · ${c50} · ${cMiss}m`, cw - 16, 66);

      // Comparatif live Ghost sous les compteurs principaux
      if (this.ghost && this.ghost.hits.length) {
        const gEnd = this._bisectHitsArr(this.ghost.hits, t);
        let g300 = 0, g100 = 0, g50 = 0, gMiss = 0, gCombo = 0;
        for (let i = 0; i <= gEnd; i++) {
          const jc = this.ghost.hits[i][2];
          if (jc === 0) { g300++; gCombo++; }
          else if (jc === 1) { g100++; gCombo++; }
          else if (jc === 2) { g50++; gCombo++; }
          else { gMiss++; gCombo = 0; }
        }
        const gTot = g300 + g100 + g50 + gMiss;
        const gAcc = gTot > 0 ? ((300 * g300 + 100 * g100 + 50 * g50) / (300 * gTot)) * 100 : 100;
        ctx.fillStyle = "#66ccff";
        ctx.font = "800 11.5px 'JetBrains Mono', monospace";
        ctx.fillText(`GHOST ${gAcc.toFixed(2)}% · ${gCombo}x · ${gMiss}m`, cw - 16, 86);
      }

      // Touches K1 / K2 actives sur le bord droit
      let k1Down = false, k2Down = false;
      for (let i = 0; i < this.keys.length; i++) {
        const ke = this.keys[i];
        if (ke[0] > t) break;
        if (t <= ke[0] + ke[2]) {
          if (ke[1] === 0 || ke[1] === 2) k1Down = true;
          if (ke[1] === 1 || ke[1] === 3) k2Down = true;
        }
      }
      const kx = cw - 52;
      const ky = ch / 2 - 36;
      [
        { lbl: "K1", down: k1Down, y: ky, col: "#ff66aa" },
        { lbl: "K2", down: k2Down, y: ky + 42, col: "#66ccff" },
      ].forEach((k) => {
        ctx.fillStyle = k.down ? k.col : "rgba(24, 18, 40, 0.8)";
        ctx.strokeStyle = k.down ? "#ffffff" : "rgba(255,255,255,0.22)";
        ctx.lineWidth = 1.6;
        ctx.beginPath();
        ctx.roundRect(kx, k.y, 38, 34, 8);
        ctx.fill();
        ctx.stroke();
        ctx.fillStyle = "#ffffff";
        ctx.textAlign = "center";
        ctx.font = "900 12px 'Exo 2', sans-serif";
        ctx.fillText(k.lbl, kx + 19, k.y + 21);
      });

      // Barre Hit Error Live en bas centre (±60 ms)
      const bw = Math.min(280, cw * 0.44);
      const bx = (cw - bw) / 2;
      const by = ch - 22;
      const hw300 = Number(meta.hw_300 || 35);
      const maxMs = 65;

      ctx.fillStyle = "rgba(16, 12, 27, 0.72)";
      ctx.beginPath();
      ctx.roundRect(bx - 6, by - 10, bw + 12, 20, 9);
      ctx.fill();

      // Zone 100 (vert) + Zone 300 (bleu)
      ctx.fillStyle = "rgba(136, 221, 85, 0.45)";
      ctx.fillRect(bx, by - 2, bw, 4);
      const w300 = Math.min(bw, (hw300 / maxMs) * bw);
      ctx.fillStyle = "rgba(102, 204, 255, 0.85)";
      ctx.fillRect(cw / 2 - w300 / 2, by - 2.5, w300, 5);

      // Repère 0 ms
      ctx.fillStyle = "#ffffff";
      ctx.fillRect(cw / 2 - 1, by - 7, 2, 14);

      // Ticks récents
      recentErrs.forEach(([off, age]) => {
        const clamped = Math.max(-maxMs, Math.min(maxMs, off));
        const tx = cw / 2 + (clamped / maxMs) * (bw / 2);
        const a = Math.max(0.18, 1 - age / 4500);
        ctx.fillStyle = Math.abs(off) <= hw300
          ? `rgba(102, 204, 255, ${a})`
          : `rgba(255, 170, 51, ${a})`;
        ctx.fillRect(tx - 1, by - 6, 2.2, 12);
      });

      ctx.restore();
    }

    drawTimeline() {
      const canvas = $("replay-timeline-canvas");
      if (!canvas || !this.data) return;
      const meta = this.data.meta;
      const dpr = window.devicePixelRatio || 1;
      const wrap = canvas.parentElement;
      const w = Math.max(260, Math.round(wrap ? wrap.clientWidth : 800));
      const h = 58;
      if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
        canvas.width = Math.round(w * dpr);
        canvas.height = Math.round(h * dpr);
        canvas.style.width = `${w}px`;
        canvas.style.height = `${h}px`;
      }
      const ctx = canvas.getContext("2d");
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

      ctx.fillStyle = "#161124";
      ctx.fillRect(0, 0, w, h);

      const start = meta.start_ms;
      const span = Math.max(1, meta.end_ms - start);
      const xOf = (tMs) => Math.max(2, Math.min(w - 2, ((tMs - start) / span) * w));

      // Bande de progression déjà lue
      const playX = xOf(this.timeMs);
      ctx.fillStyle = "rgba(255, 102, 170, 0.14)";
      ctx.fillRect(0, 0, playX, h);

      // Courbe de difficulté (Diffspikes / Strain) en arrière-plan de la timeline
      if (this.strainCurve.length >= 2) {
        ctx.beginPath();
        let firstX = xOf(this.strainCurve[0][0] * 1000);
        ctx.moveTo(firstX, h);
        let lastX = firstX;
        for (const [stSec, stVal] of this.strainCurve) {
          const px = xOf(stSec * 1000);
          const py = h - (Math.max(0, Math.min(100, stVal)) / 100) * (h * 0.62);
          ctx.lineTo(px, py);
          lastX = px;
        }
        ctx.lineTo(lastX, h);
        ctx.closePath();
        ctx.fillStyle = "rgba(180, 138, 255, 0.22)";
        ctx.fill();
      }

      // Ligne centrale
      ctx.strokeStyle = "rgba(255,255,255,0.10)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(0, h / 2);
      ctx.lineTo(w, h / 2);
      ctx.stroke();

      // Marqueurs 100 (vert), 50 (orange), puis Miss/SB (rouge vif avec pastille en haut)
      for (const mk of this.markers) {
        if (mk.j === "100") {
          const x = xOf(mk.t);
          ctx.fillStyle = "rgba(136, 221, 85, 0.65)";
          ctx.fillRect(x - 0.8, h * 0.56, 1.8, h * 0.34);
        } else if (mk.j === "50") {
          const x = xOf(mk.t);
          ctx.fillStyle = "rgba(255, 170, 51, 0.9)";
          ctx.fillRect(x - 1, h * 0.36, 2.2, h * 0.54);
        }
      }

      for (const mk of this.failMarkers) {
        const x = xOf(mk.t);
        ctx.fillStyle = "#ff5566";
        ctx.fillRect(x - 1.5, 10, 3, h - 14);
        ctx.beginPath();
        ctx.arc(x, 10, 4.5, 0, Math.PI * 2);
        ctx.fillStyle = "#ff5566";
        ctx.fill();
        ctx.strokeStyle = "#ffffff";
        ctx.lineWidth = 1.4;
        ctx.stroke();
      }

      // Marqueurs Miss du Ghost en cyan en bas de la timeline
      if (this.ghost && this.ghost.failMarkers.length) {
        for (const mk of this.ghost.failMarkers) {
          const x = xOf(mk.t);
          ctx.beginPath();
          ctx.arc(x, h - 8, 3.8, 0, Math.PI * 2);
          ctx.fillStyle = "#66ccff";
          ctx.fill();
          ctx.strokeStyle = "#110d1e";
          ctx.lineWidth = 1.2;
          ctx.stroke();
        }
      }

      // Tête de lecture (playhead)
      ctx.fillStyle = "#ffffff";
      ctx.fillRect(playX - 1.2, 0, 2.4, h);
      ctx.beginPath();
      ctx.arc(playX, h / 2, 5.5, 0, Math.PI * 2);
      ctx.fillStyle = "#ff66aa";
      ctx.fill();
      ctx.strokeStyle = "#ffffff";
      ctx.lineWidth = 2;
      ctx.stroke();
    }
  }

  window.OsuReplayPlayer = new OsuReplayPlayer();
})();
