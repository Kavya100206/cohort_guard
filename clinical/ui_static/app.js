(function () {
  "use strict";

  const page = document.body.dataset.page || "";

  function clearNode(node) {
    while (node && node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function makeEl(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function formatNumber(n) {
    return typeof n === "number" ? n.toLocaleString("en-US") : String(n);
  }

  function makeShieldSvg(onSage) {
    const NS = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(NS, "svg");
    svg.setAttribute("viewBox", "0 0 64 64");
    svg.setAttribute("class", "shield-svg");
    svg.setAttribute("aria-hidden", "true");

    const path = document.createElementNS(NS, "path");
    path.setAttribute("d", "M32 6 L54 14 V31 C54 44.5 44.5 53.5 32 58 C19.5 53.5 10 44.5 10 31 V14 Z");
    path.setAttribute("fill", onSage ? "#2F2A26" : "#B5C2A8");
    svg.appendChild(path);

    const check = document.createElementNS(NS, "path");
    check.setAttribute("d", "M22 32 L29 39 L43 24");
    check.setAttribute("fill", "none");
    check.setAttribute("stroke", onSage ? "#B5C2A8" : "#2F2A26");
    check.setAttribute("stroke-width", "5");
    check.setAttribute("stroke-linecap", "square");
    svg.appendChild(check);
    return svg;
  }

  async function fetchInfo() {
    const resp = await fetch("/api/info", { method: "GET" });
    if (!resp.ok) return null;
    const data = await resp.json();
    return data.status === "ok" ? data : null;
  }

  /* ---------------- HOME ---------------- */
  function initHome() {
    const canvas = document.getElementById("hero-canvas");
    const toggleBtn = document.getElementById("toggle-hero-motion");
    const homeCount = document.getElementById("home-patient-count");
    const reducedMotion =
      window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

    let targetCount = null;
    let paused = Boolean(reducedMotion);
    let rafId = null;
    let startTime = null;
    let elapsedBeforePause = 0;
    let countStartElapsed = null;
    let lastWidth = 0;
    let lastHeight = 0;

    // Deterministic seeded PRNG for balanced, organic dot placement.
    let seed = 42019;
    function rand() {
      seed = (seed * 1664525 + 1013904223) >>> 0;
      return seed / 4294967296;
    }

    const DOT_COUNT = 280;
    const palette = [
      "rgba(227, 183, 176, 0.92)", // dusty pink
      "rgba(227, 183, 176, 0.68)",
      "rgba(181, 194, 168, 0.88)", // sage
      "rgba(47, 42, 38, 0.42)",    // dark brown muted
      "rgba(95, 107, 71, 0.58)",   // olive detail
    ];

    const dots = [];
    for (let i = 0; i < DOT_COUNT; i++) {
      const yNorm = 0.14 + rand() * 0.72;
      dots.push({
        baseX: 0.04 + rand() * 0.36,
        baseY: yNorm,
        gateY: 0.24 + yNorm * 0.52 + (rand() - 0.5) * 0.08,
        r: 2.1 + rand() * 3.1,
        speed: 0.12 + rand() * 0.14,
        phase: rand(),
        wobbleAmp: 0.012 + rand() * 0.022,
        wobbleFreq: 1.4 + rand() * 2.1,
        color: palette[Math.floor(rand() * palette.length)],
        orbitAngle: rand() * Math.PI * 2,
        orbitRadius: rand() * 0.82,
      });
    }

    const ripples = [0, 0.5];

    function easeOutCubic(x) {
      return 1 - Math.pow(1 - x, 3);
    }

    function sizeCanvas() {
      if (!canvas) return null;
      const rect = canvas.getBoundingClientRect();
      const w = Math.max(300, Math.round(rect.width || 600));
      const h = Math.max(220, Math.round(rect.height || 440));
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      if (w !== lastWidth || h !== lastHeight || canvas.width !== Math.round(w * dpr)) {
        canvas.width = Math.round(w * dpr);
        canvas.height = Math.round(h * dpr);
        lastWidth = w;
        lastHeight = h;
      }
      const ctx = canvas.getContext("2d");
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      return { ctx: ctx, w: w, h: h };
    }

    function drawFrame(elapsedSec, isStaticFinal) {
      const sized = sizeCanvas();
      if (!sized) return;
      const ctx = sized.ctx;
      const w = sized.w;
      const h = sized.h;

      // Subtle warm card background.
      ctx.fillStyle = "#FFFFFF";
      ctx.fillRect(0, 0, w, h);

      // Soft dusty-pink ambient shape behind the left dot field.
      const leftGlow = ctx.createRadialGradient(w * 0.22, h * 0.5, 10, w * 0.22, h * 0.5, w * 0.34);
      leftGlow.addColorStop(0, "rgba(227, 183, 176, 0.26)");
      leftGlow.addColorStop(1, "rgba(227, 183, 176, 0)");
      ctx.fillStyle = leftGlow;
      ctx.fillRect(0, 0, w, h);

      const gateX = w * 0.49;
      const circleX = w * 0.765;
      const circleY = h * 0.5;
      const circleR = Math.min(w * 0.165, h * 0.255);

      // Subtle guide curve lines toward the gate.
      ctx.strokeStyle = "rgba(95, 107, 71, 0.10)";
      ctx.lineWidth = 1;
      for (let g = 0; g < 5; g++) {
        const sy = h * (0.2 + g * 0.15);
        const gy = h * (0.3 + g * 0.1);
        ctx.beginPath();
        ctx.moveTo(w * 0.05, sy);
        ctx.bezierCurveTo(w * 0.28, sy, w * 0.38, gy, gateX, gy);
        ctx.bezierCurveTo(gateX + w * 0.08, gy, circleX - circleR * 1.15, circleY, circleX, circleY);
        ctx.stroke();
      }

      // Soft vertical audit gate glow + crisp olive rule.
      ctx.fillStyle = "rgba(227, 183, 176, 0.32)";
      ctx.fillRect(gateX - 10, h * 0.11, 20, h * 0.76);
      ctx.fillStyle = "rgba(181, 194, 168, 0.42)";
      ctx.fillRect(gateX - 3, h * 0.11, 6, h * 0.76);
      ctx.fillStyle = "#5F6B47";
      ctx.fillRect(gateX - 0.75, h * 0.11, 1.5, h * 0.76);

      // Draw drifting & flowing dots.
      const tFlow = isStaticFinal ? 1.8 : elapsedSec;
      for (let i = 0; i < dots.length; i++) {
        const d = dots[i];
        const p = (d.phase + tFlow * d.speed) % 1;
        let x;
        let y;
        let alpha = 1;
        let r = d.r;
        let fill = d.color;

        if (p < 0.48) {
          // Drift across the left side into the audit gate.
          const u = p / 0.48;
          const ease = u * u * (3 - 2 * u);
          x = (d.baseX * (1 - ease) + 0.49 * ease) * w;
          const wobble = Math.sin(tFlow * d.wobbleFreq + i * 0.7) * d.wobbleAmp * (1 - ease * 0.8);
          y = (d.baseY * (1 - ease) + d.gateY * ease + wobble) * h;
          alpha = u < 0.12 ? u / 0.12 : 1;
        } else if (p < 0.86) {
          // Passed through the audit gate: shift to sage and curve into the aggregate circle.
          const u = (p - 0.48) / 0.38;
          const ease = easeOutCubic(u);
          x = gateX + (circleX - gateX) * ease;
          const startY = d.gateY * h;
          const endY = circleY + Math.sin(d.orbitAngle) * circleR * d.orbitRadius * 0.55;
          const curve = Math.sin(u * Math.PI) * (d.baseY - 0.5) * h * 0.12;
          y = startY + (endY - startY) * ease + curve;
          fill = "#8EA37C";
          alpha = u > 0.72 ? Math.max(0, 1 - (u - 0.72) / 0.28) : 0.92;
          r = d.r * (1 - u * 0.35);
        } else {
          // Brief pause inside the circle before cycling again.
          continue;
        }

        ctx.globalAlpha = alpha;
        ctx.fillStyle = fill;
        ctx.beginPath();
        ctx.arc(x, y, r, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.globalAlpha = 1;

      // Subtle ripple rings around the sage aggregate circle.
      if (!isStaticFinal) {
        for (let k = 0; k < ripples.length; k++) {
          const rp = (elapsedSec * 0.42 + ripples[k]) % 1;
          const rr = circleR + rp * Math.min(w, h) * 0.085;
          ctx.strokeStyle = "rgba(181, 194, 168, " + (0.55 * (1 - rp)).toFixed(3) + ")";
          ctx.lineWidth = 2;
          ctx.beginPath();
          ctx.arc(circleX, circleY, rr, 0, Math.PI * 2);
          ctx.stroke();
        }
      }

      // Big sage circle + crisp inner hairline ring.
      const pulse = isStaticFinal ? 1 : 1 + Math.sin(elapsedSec * 2.2) * 0.015;
      const drawR = circleR * pulse;

      ctx.fillStyle = "rgba(181, 194, 168, 0.28)";
      ctx.beginPath();
      ctx.arc(circleX, circleY, drawR + 12, 0, Math.PI * 2);
      ctx.fill();

      ctx.fillStyle = "#B5C2A8";
      ctx.beginPath();
      ctx.arc(circleX, circleY, drawR, 0, Math.PI * 2);
      ctx.fill();

      ctx.strokeStyle = "rgba(47, 42, 38, 0.16)";
      ctx.lineWidth = 1.75;
      ctx.beginPath();
      ctx.arc(circleX, circleY, drawR - 9, 0, Math.PI * 2);
      ctx.stroke();

      // Rising count inside the circle.
      let countLabel = "…";
      if (targetCount !== null) {
        if (isStaticFinal) {
          countLabel = formatNumber(targetCount);
        } else {
          if (countStartElapsed === null) countStartElapsed = elapsedSec;
          const prog = Math.min(1, Math.max(0, (elapsedSec - countStartElapsed) / 2.6));
          const shown = Math.round(targetCount * easeOutCubic(prog));
          countLabel = formatNumber(shown);
        }
      }

      const fontSize = Math.max(26, Math.round(drawR * 0.48));
      ctx.fillStyle = "#2F2A26";
      ctx.font = "800 " + fontSize + "px ui-sans-serif, -apple-system, BlinkMacSystemFont, \"Segoe UI\", sans-serif";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(countLabel, circleX, circleY - drawR * 0.08);

      const subSize = Math.max(9, Math.round(drawR * 0.13));
      ctx.font = "800 " + subSize + "px ui-sans-serif, -apple-system, BlinkMacSystemFont, \"Segoe UI\", sans-serif";
      ctx.fillStyle = "rgba(47, 42, 38, 0.85)";
      ctx.fillText("SAFE COUNT", circleX, circleY + drawR * 0.30);

      // Minimal captions aligned cleanly below/above zones.
      const capSize = Math.max(9.5, Math.min(11, Math.round(w * 0.019)));
      ctx.font = "700 " + capSize + "px ui-sans-serif, -apple-system, BlinkMacSystemFont, \"Segoe UI\", sans-serif";
      ctx.fillStyle = "#5F6B47";
      ctx.textAlign = "center";
      ctx.fillText("AUDIT GATE", gateX, h * 0.068);
      ctx.fillStyle = "rgba(47, 42, 38, 0.72)";
      ctx.fillText("INDIVIDUAL RECORDS", w * 0.23, h * 0.925);
      ctx.fillText("ONE AGGREGATE", circleX, h * 0.925);

      if (targetCount !== null) {
        canvas.dataset.count = formatNumber(targetCount);
        canvas.dataset.shownCount = countLabel;
      }
    }

    function stopLoop() {
      if (rafId !== null) {
        window.cancelAnimationFrame(rafId);
        rafId = null;
      }
    }

    function tick(now) {
      if (paused) return;
      if (startTime === null) startTime = now;
      const elapsedSec = elapsedBeforePause + (now - startTime) / 1000;
      drawFrame(elapsedSec, false);
      rafId = window.requestAnimationFrame(tick);
    }

    function updateToggleLabel() {
      if (toggleBtn) {
        toggleBtn.textContent = paused ? "Play animation" : "Pause animation";
      }
    }

    if (canvas) {
      window.addEventListener("resize", function () {
        drawFrame(elapsedBeforePause, paused && reducedMotion);
      });
      if (paused) {
        drawFrame(0, true);
      } else {
        rafId = window.requestAnimationFrame(tick);
      }
    }
    updateToggleLabel();

    if (toggleBtn && canvas) {
      toggleBtn.addEventListener("click", function () {
        if (paused) {
          paused = false;
          startTime = null;
          updateToggleLabel();
          rafId = window.requestAnimationFrame(tick);
        } else {
          if (startTime !== null) {
            elapsedBeforePause += (performance.now() - startTime) / 1000;
            startTime = null;
          }
          paused = true;
          stopLoop();
          updateToggleLabel();
          drawFrame(elapsedBeforePause, false);
        }
      });
    }

    fetchInfo()
      .then(function (info) {
        if (!info) return;
        targetCount = info.patient_count;
        const formatted = formatNumber(targetCount);
        if (homeCount) homeCount.textContent = formatted;
        if (canvas) {
          canvas.setAttribute(
            "aria-label",
            "Hundreds of patient dots flow through the audit gate and gather into one safe count of " +
              formatted +
              "."
          );
          if (paused) drawFrame(elapsedBeforePause, true);
        }
      })
      .catch(function () {
        if (canvas) drawFrame(elapsedBeforePause, true);
      });
  }

  /* ---------------- ASK ---------------- */
  function initAsk() {
    const form = document.getElementById("query-form");
    const useDx = document.getElementById("use-dx");
    const dxCode = document.getElementById("dx-code");
    const useDrug = document.getElementById("use-drug");
    const drugName = document.getElementById("drug-name");
    const minAge = document.getElementById("min-age");
    const useLab = document.getElementById("use-lab");
    const labCode = document.getElementById("lab-code");
    const labOp = document.getElementById("lab-op");
    const labValue = document.getElementById("lab-value");
    const labAfter = document.getElementById("lab-after-drug");
    const segDx = document.getElementById("seg-dx");
    const segDrug = document.getElementById("seg-drug");
    const segLab = document.getElementById("seg-lab");
    const afterWrap = document.getElementById("after-wrap");
    const runBtn = document.getElementById("run-query-btn");
    const resetBtn = document.getElementById("reset-research-btn");
    const formError = document.getElementById("form-error");
    const resultPanel = document.getElementById("query-result");

    function syncVisibility() {
      segDx.classList.toggle("is-disabled", !useDx.checked);
      segDrug.classList.toggle("is-disabled", !useDrug.checked);
      segLab.classList.toggle("is-disabled", !useLab.checked);
      afterWrap.hidden = !useDrug.checked;
      if (!useDrug.checked) labAfter.checked = false;
    }

    function showError(msg) {
      if (!msg) {
        formError.textContent = "";
        formError.hidden = true;
        return;
      }
      formError.textContent = msg;
      formError.hidden = false;
    }

    function renderIdle(eyebrow, big, caption) {
      resultPanel.className = "result-slab state-idle";
      clearNode(resultPanel);
      resultPanel.appendChild(makeEl("p", "result-eyebrow", eyebrow));
      resultPanel.appendChild(makeEl("p", "result-big", big));
      resultPanel.appendChild(makeEl("p", "result-caption", caption));
    }

    function renderAllowed(count) {
      resultPanel.className = "result-slab state-allowed";
      clearNode(resultPanel);
      resultPanel.appendChild(makeEl("p", "result-eyebrow", "Allowed"));
      resultPanel.appendChild(makeEl("p", "result-big", formatNumber(count)));
      resultPanel.appendChild(makeEl("p", "result-caption", "patients match this query"));
      resultPanel.appendChild(
        makeEl(
          "p",
          "result-sub",
          "Passed minimum-cell suppression (< 10), complement protection, and the always-on linear-algebra auditor."
        )
      );
    }

    function renderRefused(reason) {
      resultPanel.className = "result-slab state-refused";
      clearNode(resultPanel);
      resultPanel.appendChild(makeEl("p", "result-eyebrow", "Refused"));
      resultPanel.appendChild(makeEl("p", "result-refused-head", "Count withheld"));
      resultPanel.appendChild(makeEl("p", "result-caption", reason));
      resultPanel.appendChild(
        makeEl("p", "result-sub", "No patient records or suppressed counts were returned.")
      );
    }

    function buildSpec() {
      const filters = [];
      if (useDx.checked) {
        filters.push({ type: "diagnosis", code: dxCode.value.trim() });
      }
      if (useDrug.checked) {
        const drug = drugName.value.trim();
        const rawAge = minAge.value.trim();
        if (rawAge === "") {
          filters.push({ type: "drug", ingredient: drug });
        } else {
          const age = Number(rawAge);
          if (!Number.isInteger(age) || age < 0 || age > 90) {
            minAge.setAttribute("aria-invalid", "true");
            minAge.focus();
            return { error: "Minimum age must be a whole number between 0 and 90." };
          }
          minAge.removeAttribute("aria-invalid");
          filters.push({ type: "min_age_at_first_drug", drug: drug, years: age });
        }
      }
      if (useLab.checked) {
        const rawVal = labValue.value.trim();
        const numVal = Number(rawVal);
        if (rawVal === "" || !Number.isFinite(numVal)) {
          labValue.setAttribute("aria-invalid", "true");
          labValue.focus();
          return { error: "Enter a finite numeric lab threshold." };
        }
        labValue.removeAttribute("aria-invalid");
        const flt = { type: "lab", loinc: labCode.value.trim(), op: labOp.value, value: numVal };
        if (labAfter.checked && useDrug.checked) {
          flt.after_first_drug = drugName.value.trim();
        }
        filters.push(flt);
      }
      if (filters.length === 0) {
        return { error: "Keep at least one criterion enabled." };
      }
      return { spec: { filters: filters } };
    }

    function populateSelect(sel, items, valueKey, labelFn, preferred) {
      if (!Array.isArray(items) || items.length === 0) return;
      clearNode(sel);
      items.forEach(function (item) {
        const opt = document.createElement("option");
        const val = valueKey ? item[valueKey] : item;
        opt.value = val;
        opt.textContent = labelFn(item);
        if (val === preferred) opt.selected = true;
        sel.appendChild(opt);
      });
    }

    form.addEventListener("submit", async function (event) {
      event.preventDefault();
      showError("");
      const built = buildSpec();
      if (built.error) {
        showError(built.error);
        return;
      }
      runBtn.disabled = true;
      renderIdle("Checking", "…", "Running query through the disclosure auditor…");
      try {
        const resp = await fetch("/api/query", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(built.spec),
        });
        const data = await resp.json();
        if (data.status === "ok" && typeof data.count === "number") {
          renderAllowed(data.count);
        } else {
          renderRefused(data.reason || "This query could not be answered safely.");
        }
      } catch (_err) {
        renderRefused("Could not reach the local server.");
      } finally {
        runBtn.disabled = false;
      }
    });

    resetBtn.addEventListener("click", function () {
      showError("");
      useDx.checked = true;
      dxCode.value = "44054006";
      useDrug.checked = true;
      drugName.value = "metformin";
      minAge.value = "18";
      useLab.checked = true;
      labCode.value = "4548-4";
      labOp.value = ">";
      labValue.value = "5.7";
      labAfter.checked = true;
      minAge.removeAttribute("aria-invalid");
      labValue.removeAttribute("aria-invalid");
      syncVisibility();
    });

    useDx.addEventListener("change", syncVisibility);
    useDrug.addEventListener("change", syncVisibility);
    useLab.addEventListener("change", syncVisibility);
    minAge.addEventListener("input", function () {
      minAge.removeAttribute("aria-invalid");
      showError("");
    });
    labValue.addEventListener("input", function () {
      labValue.removeAttribute("aria-invalid");
      showError("");
    });

    syncVisibility();
    fetchInfo()
      .then(function (info) {
        if (!info || !info.catalog) return;
        populateSelect(
          dxCode,
          info.catalog.diagnoses,
          "code",
          function (d) {
            return d.description + " (" + d.code + ")";
          },
          "44054006"
        );
        populateSelect(drugName, info.catalog.drugs, null, function (n) {
          return n;
        }, "metformin");
        populateSelect(
          labCode,
          info.catalog.labs,
          "code",
          function (l) {
            return l.description + " (" + l.code + (l.unit ? ", " + l.unit : "") + ")";
          },
          "4548-4"
        );
      })
      .catch(function () {});
  }

  /* ---------------- ATTACK ---------------- */
  function initAttack() {
    const playBtn = document.getElementById("attack-play-btn");
    const prevBtn = document.getElementById("attack-prev-btn");
    const nextBtn = document.getElementById("attack-next-btn");
    const replayBtn = document.getElementById("attack-replay-btn");
    const statusEl = document.getElementById("attack-status");
    const progressLabel = document.getElementById("story-progress-label");
    const meterFill = document.getElementById("story-meter-fill");
    const stageEl = document.getElementById("story-stage");
    const compareOffEl = document.getElementById("compare-off");
    const compareOnEl = document.getElementById("compare-on");
    const postBarEl = document.getElementById("post-attack-check");
    const postValEl = document.getElementById("post-attack-result");
    const railItems = Array.from(document.querySelectorAll("#story-rail .rail-item"));

    let beats = [];
    let currentIndex = -1;
    let timerId = null;
    let attackInFlight = false;

    function renderComparePanel(panel, className, kicker, heading, bigText, detailText) {
      if (!panel) return;
      panel.className = "compare-panel " + className;
      clearNode(panel);
      panel.appendChild(makeEl("p", "compare-kicker", kicker));
      const h2 = makeEl("h2", "", heading);
      h2.id = panel.id + "-heading";
      panel.appendChild(h2);
      panel.appendChild(makeEl("p", "compare-big", bigText));
      panel.appendChild(makeEl("p", "compare-detail", detailText));
    }

    function renderComparison(data) {
      const off = data.without_auditor || {};
      const on = data.with_auditor || {};
      const post = data.post_attack_research_query || {};

      if (off.status === "leaked") {
        const base = off.base_counts || [];
        const diffText = base.length === 2 ? String(base[0] - base[1]) : "?";
        renderComparePanel(
          compareOffEl,
          "compare-off",
          "Auditor OFF (demo copy only)",
          diffText + " patient isolated",
          base.length === 2 ? base[0] + " − " + base[1] + " = " + diffText : "Exposed",
          "Diagnosis " +
            off.target_diagnosis_code +
            " learned: " +
            String(off.isolated_patient_has_diagnosis).toUpperCase() +
            " in " +
            formatNumber(off.queries_sent) +
            " legal queries."
        );
      } else {
        renderComparePanel(
          compareOffEl,
          "compare-idle",
          "Auditor OFF (demo copy only)",
          "Status: " + (off.status || "unknown"),
          formatNumber(off.queries_sent || 0) + " queries",
          off.reason || "No differencing pair found in this sweep."
        );
      }

      if (on.status === "blocked") {
        renderComparePanel(
          compareOnEl,
          "compare-on",
          "Auditor ON (demo copy only)",
          "Blocked — no patient isolated",
          "Query #" + formatNumber(on.queries_sent || 0),
          "Auditor refusals: " +
            formatNumber(on.auditor_refusals || 0) +
            " · Suppressed (< 10): " +
            formatNumber(on.suppressed_refusals || 0) +
            ". " +
            (on.reason || "")
        );
      } else {
        renderComparePanel(
          compareOnEl,
          "compare-off",
          "Auditor ON (demo copy only)",
          "Status: " + (on.status || "unknown"),
          formatNumber(on.queries_sent || 0) + " queries",
          on.reason || "Guarded attack did not report a block."
        );
      }

      if (postBarEl && postValEl) {
        postBarEl.classList.remove("is-ok", "is-refused");
        if (post.status === "ok" && typeof post.count === "number") {
          postBarEl.classList.add("is-ok");
          postValEl.textContent =
            "Allowed — " + formatNumber(post.count) + " patients (live audited query after attack)";
        } else {
          postBarEl.classList.add("is-refused");
          postValEl.textContent =
            "Refused/error — " + (post.reason || "Research query could not be answered.");
        }
      }
    }

    function stopAutoplay() {
      if (timerId !== null) {
        window.clearInterval(timerId);
        timerId = null;
      }
    }

    function buildBeats(data) {
      const off = data.without_auditor || {};
      const on = data.with_auditor || {};
      const list = [];

      list.push({
        theme: "indigo",
        kicker: "Step 1 of 6 · Setup",
        title: "An attacker has only the count API",
        body: "No direct database access. No patient IDs. Every query must obey under-10 suppression.",
        big: ">= 10",
        eq: "Sweeping HbA1c thresholds across a temporary copy",
      });

      if (off.status === "leaked") {
        const pair = off.threshold_pair || [0, 0];
        const base = off.base_counts || [0, 0];
        const dx = off.diagnosis_counts || [0, 0];

        list.push({
          theme: "paper",
          kicker: "Step 2 of 6 · First legal count",
          title: "Query 1 passes suppression",
          body: "Without the auditor, the API happily answers the first threshold.",
          big: formatNumber(base[0]),
          eq: "HbA1c (" + off.loinc + ") > " + pair[0] + "  ->  " + base[0] + " patients",
        });

        list.push({
          theme: "paper",
          kicker: "Step 3 of 6 · Second legal count",
          title: "Query 2 passes suppression too",
          body: "One small bump to the threshold gives another completely legal count.",
          big: formatNumber(base[1]),
          eq: "HbA1c (" + off.loinc + ") > " + pair[1] + "  ->  " + base[1] + " patients",
        });

        list.push({
          theme: "amber",
          danger: true,
          kicker: "Step 4 of 6 · Exposed",
          title: "Subtracting two legal answers isolates 1 person",
          body:
            "Repeating the pair with diagnosis " +
            off.target_diagnosis_code +
            " reveals the person has that diagnosis: " +
            String(off.isolated_patient_has_diagnosis).toUpperCase() +
            ". Total queries sent: " +
            off.queries_sent +
            ".",
          big: base[0] + " − " + base[1] + " = " + (base[0] - base[1]),
          eq: "Diagnosis check: " + dx[0] + " − " + dx[1] + " = " + (dx[0] - dx[1]) + "  ->  " + String(off.isolated_patient_has_diagnosis).toUpperCase(),
        });
      } else {
        list.push({
          theme: "paper",
          kicker: "Step 2 of 6 · Threshold sweep",
          title: "No legal pair differing by 1",
          body: off.reason || "The sweep found no differencing pair on this dataset.",
          big: String(off.queries_sent || 0),
          eq: "queries sent without auditor",
        });
        list.push({
          theme: "paper",
          kicker: "Step 3 of 6 · Subtraction attempt",
          title: "Could not isolate a single patient",
          body: "This dataset did not produce two legal counts differing by 1.",
          big: "0",
          eq: "patients exposed",
        });
        list.push({
          theme: "amber",
          kicker: "Step 4 of 6 · Result without auditor",
          title: "No leak found in this sweep",
          body: "Other datasets or thresholds can still leak under suppression alone.",
          big: "—",
          eq: "status: " + (off.status || "no_pair_found"),
        });
      }

      list.push({
        theme: "indigo",
        shield: true,
        kicker: "Step 5 of 6 · Auditor shield enabled",
        title: "Same attack replayed against the guarded copy",
        body: "Every answered query becomes a 0/1 vector inside an orthonormal basis Q (double Gram-Schmidt). The auditor checks whether the next query solves any row of Q.",
        big: String(on.queries_sent || 0),
        eq: "queries sent before the shield acted",
      });

      list.push({
        theme: on.status === "blocked" ? "teal" : "amber",
        safe: on.status === "blocked",
        danger: on.status !== "blocked",
        shield: on.status === "blocked",
        kicker: "Step 6 of 6 · " + (on.status === "blocked" ? "Blocked" : "Finished"),
        title: on.status === "blocked" ? "Stopped before one person could be isolated" : "Status: " + (on.status || "unknown"),
        body: on.reason || "The disclosure auditor refused the query before any single patient became solvable.",
        big: "#" + (on.queries_sent || 0),
        eq: "Auditor refusals: " + (on.auditor_refusals || 0) + "  ·  Suppressed (< 10): " + (on.suppressed_refusals || 0),
      });

      return list;
    }

    function renderBeat(idx) {
      if (idx < 0 || idx >= beats.length) return;
      currentIndex = idx;
      const beat = beats[idx];

      clearNode(stageEl);
      const slab = makeEl("div", "story-slab story-slab-" + beat.theme + " is-entering");
      slab.appendChild(makeEl("p", "slab-kicker", beat.kicker));

      if (beat.shield) {
        const row = makeEl("div", "shield-row");
        row.appendChild(makeShieldSvg(beat.theme === "teal"));
        const textWrap = makeEl("div");
        textWrap.appendChild(makeEl("h2", "", beat.title));
        row.appendChild(textWrap);
        slab.appendChild(row);
      } else {
        slab.appendChild(makeEl("h2", "", beat.title));
      }

      const numRow = makeEl("div", "story-number-row");
      numRow.appendChild(makeEl("span", "story-huge", beat.big));
      numRow.appendChild(makeEl("span", "story-eq", beat.eq));
      slab.appendChild(numRow);
      slab.appendChild(makeEl("p", "", beat.body));
      stageEl.appendChild(slab);

      progressLabel.textContent = "Step " + (idx + 1) + " of " + beats.length;
      const pct = Math.round(((idx + 1) / beats.length) * 100);
      meterFill.style.inlineSize = pct + "%";
      meterFill.classList.toggle("is-danger", Boolean(beat.danger));

      railItems.forEach(function (item, i) {
        item.classList.remove("is-active", "is-danger", "is-safe");
        if (i === idx) {
          if (beat.danger) item.classList.add("is-danger");
          else if (beat.safe) item.classList.add("is-safe");
          else item.classList.add("is-active");
        }
      });

      prevBtn.disabled = idx <= 0;
      nextBtn.disabled = idx >= beats.length - 1;
      replayBtn.disabled = false;
    }

    function startAutoplayFrom(startIdx) {
      stopAutoplay();
      renderBeat(startIdx);
      const reduced =
        window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      if (reduced) return;
      timerId = window.setInterval(function () {
        if (currentIndex >= beats.length - 1) {
          stopAutoplay();
          return;
        }
        renderBeat(currentIndex + 1);
      }, 1900);
    }

    playBtn.addEventListener("click", async function () {
      if (attackInFlight) return;
      stopAutoplay();
      if (beats.length > 0 && currentIndex < beats.length - 1) {
        startAutoplayFrom(currentIndex + 1);
        return;
      }
      if (beats.length > 0) {
        startAutoplayFrom(0);
        return;
      }

      attackInFlight = true;
      playBtn.disabled = true;
      prevBtn.disabled = true;
      nextBtn.disabled = true;
      replayBtn.disabled = true;
      statusEl.textContent = "Running real differencing attacker against two temporary copies…";
      progressLabel.textContent = "Running…";
      renderComparePanel(
        compareOffEl,
        "compare-idle",
        "Auditor OFF (demo copy only)",
        "Running sweep…",
        "…",
        "Sending public count queries with suppression only."
      );
      renderComparePanel(
        compareOnEl,
        "compare-idle",
        "Auditor ON (demo copy only)",
        "Running guarded sweep…",
        "…",
        "Replaying against Audit Expert on a separate temporary copy."
      );
      if (postBarEl && postValEl) {
        postBarEl.classList.remove("is-ok", "is-refused");
        postValEl.textContent = "Checking research question after the guarded attack completes…";
      }
      try {
        const resp = await fetch("/api/attack", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({}),
        });
        const data = await resp.json();
        if (data.status !== "ok") {
          statusEl.textContent = data.reason || "Attack demo failed.";
          progressLabel.textContent = "Error";
          renderComparePanel(
            compareOffEl,
            "compare-off",
            "Auditor OFF (demo copy only)",
            "Could not run",
            "Error",
            data.reason || "Attack demo failed."
          );
          renderComparePanel(
            compareOnEl,
            "compare-off",
            "Auditor ON (demo copy only)",
            "Could not run",
            "Error",
            data.reason || "Attack demo failed."
          );
          if (postBarEl && postValEl) {
            postBarEl.classList.add("is-refused");
            postValEl.textContent = data.reason || "Post-attack check did not run.";
          }
          return;
        }
        renderComparison(data);
        beats = buildBeats(data);
        statusEl.textContent = "Done on isolated temporary copies. Your real audit history is unchanged.";
        startAutoplayFrom(0);
      } catch (_err) {
        statusEl.textContent = "Could not reach the local CohortGuard server.";
        progressLabel.textContent = "Error";
        renderComparePanel(
          compareOffEl,
          "compare-off",
          "Auditor OFF (demo copy only)",
          "Connection error",
          "Error",
          "Could not reach the local CohortGuard server."
        );
        renderComparePanel(
          compareOnEl,
          "compare-off",
          "Auditor ON (demo copy only)",
          "Connection error",
          "Error",
          "Could not reach the local CohortGuard server."
        );
        if (postBarEl && postValEl) {
          postBarEl.classList.add("is-refused");
          postValEl.textContent = "Could not reach the local CohortGuard server.";
        }
      } finally {
        attackInFlight = false;
        playBtn.disabled = false;
      }
    });

    prevBtn.addEventListener("click", function () {
      stopAutoplay();
      if (currentIndex > 0) renderBeat(currentIndex - 1);
    });

    nextBtn.addEventListener("click", function () {
      stopAutoplay();
      if (currentIndex < beats.length - 1) renderBeat(currentIndex + 1);
    });

    replayBtn.addEventListener("click", function () {
      if (beats.length > 0) startAutoplayFrom(0);
    });
  }

  /* ---------------- HOW IT WORKS ---------------- */
  function initHow() {
    const summaryEl = document.getElementById("dataset-summary");
    const tbody = document.getElementById("accounting-tbody");
    const dialog = document.getElementById("stage-dialog");
    const dKicker = document.getElementById("stage-dialog-kicker");
    const dTitle = document.getElementById("stage-dialog-title");
    const dDesc = document.getElementById("stage-dialog-desc");
    const dExample = document.getElementById("stage-dialog-example");
    const dCounts = document.getElementById("stage-dialog-counts");

    let stageInfo = {};

    // Light-dismiss fallback for browsers without <dialog closedby="any">.
    if (dialog && !("closedBy" in HTMLDialogElement.prototype)) {
      let pressedOutside = false;
      const isOutside = function (e) {
        const r = dialog.getBoundingClientRect();
        return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
      };
      dialog.addEventListener("pointerdown", function (e) {
        pressedOutside = isOutside(e);
      });
      dialog.addEventListener("pointerup", function (e) {
        if (pressedOutside && isOutside(e)) dialog.close();
      });
    }

    function openStage(key) {
      const s = stageInfo[key];
      if (!s || !dialog) return;
      dKicker.textContent = s.kicker;
      dTitle.textContent = s.title;
      dDesc.textContent = s.desc;
      dExample.textContent = s.example;
      clearNode(dCounts);
      s.counts.forEach(function (line) {
        dCounts.appendChild(makeEl("li", "", line));
      });
      dialog.showModal();
    }

    function buildStages(info) {
      const files = (info && info.run_report && info.run_report.files) || {};
      const order = ["patients.csv", "conditions.csv", "medications.csv", "observations.csv"];
      let totalRead = 0;
      let totalKept = 0;
      let totalRej = 0;
      let totalDedup = 0;
      let totalFlags = 0;
      let stopBeforeStart = 0;
      let afterDeath = 0;
      let implausible = 0;

      order.forEach(function (f) {
        const st = files[f];
        if (!st) return;
        totalRead += st.rows_read || 0;
        totalKept += st.kept || 0;
        totalRej += st.rejected || 0;
        totalDedup += st.deduplicated || 0;
        const fm = st.flagged_by_reason || {};
        stopBeforeStart += fm.STOP_BEFORE_START || 0;
        afterDeath += fm.AFTER_DEATH || 0;
        implausible += fm.IMPLAUSIBLE_VALUE || 0;
        Object.keys(fm).forEach(function (k) {
          totalFlags += fm[k] || 0;
        });
      });

      const unmapped =
        info &&
        info.run_report &&
        typeof info.run_report.unmapped_drug_description_count === "number"
          ? info.run_report.unmapped_drug_description_count
          : 0;
      const multiUnits =
        info && info.run_report && info.run_report.multi_unit_loinc_codes
          ? Object.keys(info.run_report.multi_unit_loinc_codes)
          : [];
      const patientCount = info ? info.patient_count : 0;

      const subRaw = document.getElementById("flow-sub-raw");
      const subIngest = document.getElementById("flow-sub-ingest");
      const subNorm = document.getElementById("flow-sub-normalize");
      const subPriv = document.getElementById("flow-sub-privacy");
      const subDb = document.getElementById("flow-sub-duckdb");
      if (subRaw) subRaw.textContent = formatNumber(totalRead) + " rows read";
      if (subIngest) subIngest.textContent = formatNumber(totalDedup) + " dupes removed";
      if (subNorm) subNorm.textContent = formatNumber(totalFlags) + " flagged";
      if (subPriv) subPriv.textContent = formatNumber(patientCount) + " pseudonymised";
      if (subDb) subDb.textContent = formatNumber(totalKept) + " rows kept";

      return {
        raw: {
          kicker: "Stage 01 · Input",
          title: "Raw CSV files",
          desc: "CohortGuard accepts any folder containing patients.csv, conditions.csv, medications.csv, and observations.csv. Every field is read as plain text first so codes keep leading zeros.",
          example: "syn-0001,1970-01-10,,TestOne,Synthetic,1 Main St\nsyn-0001,4548-4,Hemoglobin A1c,48,mmol/mol",
          counts: order
            .filter(function (f) { return files[f]; })
            .map(function (f) { return f + ": " + formatNumber(files[f].rows_read) + " rows read"; }),
        },
        ingest: {
          kicker: "Stage 02 · In-memory staging",
          title: "Ingest and deduplicate",
          desc: "Required files and columns are checked strictly. Exact duplicate raw rows are removed first and recorded as line numbers and reason codes only — never raw patient values.",
          example: "rejects.csv:\nfile,line_number,reason_code\nobservations.csv,3,EXACT_DUPLICATE",
          counts: [
            "Total read: " + formatNumber(totalRead),
            "Exact duplicates removed: " + formatNumber(totalDedup),
            "Rejected at ingest/normalize: " + formatNumber(totalRej),
          ],
        },
        normalize: {
          kicker: "Stage 03 · Cleaning rules",
          title: "Normalize dates, drugs, and units",
          desc: "Validates full ISO dates and timestamps without timezone shifts, rejects NaN/inf lab values, maps drug brands and combinations to generic ingredients, and converts tabled units (HbA1c mmol/mol to %). Unusual rows are kept and flagged.",
          example: "48 mmol/mol  ->  6.54 % (HbA1c)\n2018-02-30  ->  rejected (INVALID_DATE)\nGlucophage XR  ->  metformin",
          counts: [
            "STOP before START flagged: " + formatNumber(stopBeforeStart),
            "Events after death flagged: " + formatNumber(afterDeath),
            "Implausible numeric values flagged: " + formatNumber(implausible),
            "Unmapped drug descriptions: " + formatNumber(unmapped),
            "Multi-unit LOINC codes kept unguessed: " + (multiUnits.length ? multiUnits.join(", ") : "0"),
          ],
        },
        privacy: {
          kicker: "Stage 04 · De-identification",
          title: "Pseudonymise and drop identifiers",
          desc: "Patient IDs are hashed with HMAC-SHA256 using a local gitignored salt. Names, SSNs, licenses, passports, addresses, fine geography, birth dates, and death dates are dropped. Ages at first drug use are precomputed and capped at 90+.",
          example: "syn-0001 (age 94)  ->  pt_a8f29c... (age 90+)\nname, SSN, address, birth_date  ->  dropped",
          counts: [
            "Pseudonymised patients: " + formatNumber(patientCount),
            "Date shifted: " + (info && info.date_shifted ? "yes" : "no"),
          ],
        },
        duckdb: {
          kicker: "Stage 05 · Storage",
          title: "Clean DuckDB store",
          desc: "Only already-pseudonymised rows are loaded into clean.duckdb across six clean tables: patients, conditions, medications, first_drug_use, observations, and metadata.",
          example: "SELECT COUNT(DISTINCT patient_id) ...\nNo names, SSNs, addresses, or birth dates exist in the schema.",
          counts: order
            .filter(function (f) { return files[f]; })
            .map(function (f) { return f + ": " + formatNumber(files[f].kept) + " rows kept"; }),
        },
        audit: {
          kicker: "Stage 06 · Output gate",
          title: "Suppressed & audited safe answer",
          desc: "The query API returns counts only. Cells under 10 and complements of 1–9 are refused. Every legal answer joins a file-locked orthonormal basis (Audit Expert) so no linear combination solves one patient.",
          example: "Single patient query  ->  Refused (< 10)\nPair differencing attack  ->  Blocked by auditor",
          counts: [
            "Minimum allowed count: 10",
            "Research count (with flagged): " +
              (info && info.run_report && info.run_report.research_question_comparison
                ? String(info.run_report.research_question_comparison.with_flagged_rows)
                : "—"),
          ],
        },
      };
    }

    document.querySelectorAll(".flow-node").forEach(function (btn) {
      btn.addEventListener("click", function () {
        openStage(btn.dataset.stage);
      });
    });

    fetchInfo()
      .then(function (info) {
        if (!info) return;
        summaryEl.textContent =
          "This clean store holds " +
          formatNumber(info.patient_count) +
          " pseudonymised patients. Click any stage to inspect its rules, a made-up example, and real row counts.";
        stageInfo = buildStages(info);

        const files = (info.run_report && info.run_report.files) || {};
        clearNode(tbody);
        ["patients.csv", "conditions.csv", "medications.csv", "observations.csv"].forEach(function (f) {
          const st = files[f];
          if (!st) return;
          const fm = st.flagged_by_reason || {};
          const flags = Object.keys(fm)
            .filter(function (k) { return fm[k] > 0; })
            .map(function (k) { return k + ": " + formatNumber(fm[k]); });
          const tr = document.createElement("tr");
          const th = makeEl("th", "", f);
          th.setAttribute("scope", "row");
          tr.appendChild(th);
          tr.appendChild(makeEl("td", "", formatNumber(st.rows_read)));
          tr.appendChild(makeEl("td", "", formatNumber(st.kept)));
          tr.appendChild(makeEl("td", "", formatNumber(st.rejected)));
          tr.appendChild(makeEl("td", "", formatNumber(st.deduplicated)));
          tr.appendChild(makeEl("td", "", flags.length ? flags.join(", ") : "0"));
          tbody.appendChild(tr);
        });
      })
      .catch(function () {
        summaryEl.textContent = "Could not load pipeline summary from the local server.";
      });
  }

  if (page === "home") initHome();
  else if (page === "ask") initAsk();
  else if (page === "attack") initAttack();
  else if (page === "how") initHow();
})();
