(function () {
  "use strict";

  const el = {
    form: document.getElementById("query-form"),
    useDx: document.getElementById("use-dx"),
    dxCode: document.getElementById("dx-code"),
    useDrug: document.getElementById("use-drug"),
    drugName: document.getElementById("drug-name"),
    minAge: document.getElementById("min-age"),
    useLab: document.getElementById("use-lab"),
    labCode: document.getElementById("lab-code"),
    labOp: document.getElementById("lab-op"),
    labValue: document.getElementById("lab-value"),
    labAfterDrug: document.getElementById("lab-after-drug"),
    runQueryBtn: document.getElementById("run-query-btn"),
    resetBtn: document.getElementById("reset-research-btn"),
    formError: document.getElementById("form-error"),
    queryResult: document.getElementById("query-result"),
    runAttackBtn: document.getElementById("run-attack-btn"),
    attackStatus: document.getElementById("attack-status"),
    attackOffSteps: document.getElementById("attack-off-steps"),
    attackOffVerdict: document.getElementById("attack-off-verdict"),
    attackOnSteps: document.getElementById("attack-on-steps"),
    attackOnVerdict: document.getElementById("attack-on-verdict"),
    datasetSummary: document.getElementById("dataset-summary"),
    accountingBody: document.getElementById("accounting-tbody"),
    stepIngest: document.getElementById("step-ingest-text"),
    stepNormalize: document.getElementById("step-normalize-text"),
    stepPrivacy: document.getElementById("step-privacy-text"),
  };

  let attackRunId = 0;

  function clearNode(node) {
    while (node.firstChild) {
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

  function syncControlAvailability() {
    el.dxCode.disabled = !el.useDx.checked;
    el.drugName.disabled = !el.useDrug.checked;
    el.minAge.disabled = !el.useDrug.checked;
    el.labCode.disabled = !el.useLab.checked;
    el.labOp.disabled = !el.useLab.checked;
    el.labValue.disabled = !el.useLab.checked;
    el.labAfterDrug.disabled = !el.useLab.checked || !el.useDrug.checked;
    if (!el.useDrug.checked) {
      el.labAfterDrug.checked = false;
    }
  }

  function showFormError(message) {
    if (!message) {
      el.formError.textContent = "";
      el.formError.hidden = true;
      return;
    }
    el.formError.textContent = message;
    el.formError.hidden = false;
  }

  function renderResultLoading() {
    el.queryResult.className = "result-panel state-loading";
    clearNode(el.queryResult);
    el.queryResult.appendChild(makeEl("p", "result-eyebrow", "Result"));
    el.queryResult.appendChild(makeEl("p", "result-placeholder", "Running audited query…"));
  }

  function renderResultAllowed(count) {
    el.queryResult.className = "result-panel state-allowed";
    clearNode(el.queryResult);
    el.queryResult.appendChild(makeEl("p", "result-eyebrow", "Allowed"));
    el.queryResult.appendChild(makeEl("p", "result-count", formatNumber(count)));
    el.queryResult.appendChild(makeEl("p", "result-count-label", "patients match this query"));
    el.queryResult.appendChild(
      makeEl(
        "p",
        "result-meta",
        "Checked against small-cell suppression (< 10), complement protection, and the persistent linear-algebra auditor."
      )
    );
  }

  function renderResultRefused(reason) {
    el.queryResult.className = "result-panel state-refused";
    clearNode(el.queryResult);
    el.queryResult.appendChild(makeEl("p", "result-eyebrow", "Refused"));
    el.queryResult.appendChild(makeEl("p", "result-refused-title", "Count withheld"));
    el.queryResult.appendChild(makeEl("p", "result-detail", reason));
    el.queryResult.appendChild(
      makeEl(
        "p",
        "result-meta",
        "No patient records or suppressed counts were returned."
      )
    );
  }

  function buildSpec() {
    const filters = [];

    if (el.useDx.checked) {
      const code = el.dxCode.value.trim();
      if (!code) {
        return { error: "Choose a diagnosis code before running the query." };
      }
      filters.push({ type: "diagnosis", code: code });
    }

    if (el.useDrug.checked) {
      const drug = el.drugName.value.trim();
      if (!drug) {
        return { error: "Choose a drug before running the query." };
      }
      const rawAge = el.minAge.value.trim();
      if (rawAge === "") {
        filters.push({ type: "drug", ingredient: drug });
      } else {
        const ageNum = Number(rawAge);
        if (!Number.isInteger(ageNum) || ageNum < 0 || ageNum > 90) {
          el.minAge.setAttribute("aria-invalid", "true");
          el.minAge.focus();
          return { error: "Minimum age must be a whole number from 0 to 90." };
        }
        el.minAge.removeAttribute("aria-invalid");
        filters.push({ type: "min_age_at_first_drug", drug: drug, years: ageNum });
      }
    }

    if (el.useLab.checked) {
      const loinc = el.labCode.value.trim();
      const op = el.labOp.value;
      const rawVal = el.labValue.value.trim();
      if (!loinc || rawVal === "") {
        el.labValue.setAttribute("aria-invalid", "true");
        el.labValue.focus();
        return { error: "Enter a numeric lab threshold before running the query." };
      }
      const numVal = Number(rawVal);
      if (!Number.isFinite(numVal)) {
        el.labValue.setAttribute("aria-invalid", "true");
        el.labValue.focus();
        return { error: "Lab threshold must be a finite number." };
      }
      el.labValue.removeAttribute("aria-invalid");
      const labFilter = { type: "lab", loinc: loinc, op: op, value: numVal };
      if (el.labAfterDrug.checked && el.useDrug.checked) {
        labFilter.after_first_drug = el.drugName.value.trim();
      }
      filters.push(labFilter);
    }

    if (filters.length === 0) {
      return { error: "Select at least one criterion (diagnosis, drug, or lab)." };
    }

    return { spec: { filters: filters } };
  }

  async function handleQuerySubmit(event) {
    event.preventDefault();
    showFormError("");
    const built = buildSpec();
    if (built.error) {
      showFormError(built.error);
      return;
    }

    el.runQueryBtn.disabled = true;
    renderResultLoading();
    try {
      const resp = await fetch("/api/query", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(built.spec),
      });
      const data = await resp.json();
      if (data.status === "ok" && typeof data.count === "number") {
        renderResultAllowed(data.count);
      } else {
        renderResultRefused(data.reason || "This query could not be answered safely.");
      }
    } catch (_err) {
      renderResultRefused("Could not reach the local CohortGuard server. Check that it is still running.");
    } finally {
      el.runQueryBtn.disabled = false;
    }
  }

  function resetToResearchQuestion() {
    showFormError("");
    el.minAge.removeAttribute("aria-invalid");
    el.labValue.removeAttribute("aria-invalid");
    el.useDx.checked = true;
    el.dxCode.value = "44054006";
    el.useDrug.checked = true;
    el.drugName.value = "metformin";
    el.minAge.value = "18";
    el.useLab.checked = true;
    el.labCode.value = "4548-4";
    el.labOp.value = ">";
    el.labValue.value = "5.7";
    el.labAfterDrug.checked = true;
    syncControlAvailability();
  }

  function appendStep(listEl, label, equationText, emphasize) {
    const li = makeEl("li", "attack-step");
    li.appendChild(makeEl("span", "step-label", label));
    const eq = makeEl("p", emphasize ? "step-equation step-emphasis" : "step-equation", equationText);
    li.appendChild(eq);
    listEl.appendChild(li);
    return li;
  }

  function showVerdict(node, isExposed, kicker, mainText, subText) {
    node.className = "attack-verdict " + (isExposed ? "verdict-exposed" : "verdict-blocked");
    clearNode(node);
    node.appendChild(makeEl("p", "verdict-kicker", kicker));
    node.appendChild(makeEl("p", "verdict-main", mainText));
    node.appendChild(makeEl("p", "verdict-sub", subText));
    node.hidden = false;
  }

  function revealSequentially(items, runId) {
    const prefersReduced =
      window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (prefersReduced) {
      items.forEach(function (item) {
        item.classList.add("is-visible");
      });
      return;
    }
    items.forEach(function (item, index) {
      window.setTimeout(function () {
        if (runId !== attackRunId) return;
        item.classList.add("is-visible");
      }, index * 320 + 60);
    });
  }

  async function handleAttackRun() {
    attackRunId += 1;
    const currentRun = attackRunId;

    el.runAttackBtn.disabled = true;
    el.attackStatus.textContent = "Running real differencing attacker against two temporary copies…";
    clearNode(el.attackOffSteps);
    clearNode(el.attackOnSteps);
    el.attackOffVerdict.hidden = true;
    el.attackOnVerdict.hidden = true;
    el.attackOffSteps.appendChild(makeEl("li", "attack-step-empty", "Sweeping thresholds without auditor…"));
    el.attackOnSteps.appendChild(makeEl("li", "attack-step-empty", "Replaying sweep with auditor enabled…"));

    try {
      const resp = await fetch("/api/attack", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      const data = await resp.json();
      if (currentRun !== attackRunId) return;

      if (data.status !== "ok") {
        el.attackStatus.textContent = data.reason || "Attack demo failed.";
        return;
      }

      clearNode(el.attackOffSteps);
      clearNode(el.attackOnSteps);

      const off = data.without_auditor || {};
      const on = data.with_auditor || {};
      const revealItems = [];

      if (off.status === "leaked") {
        const pair = off.threshold_pair || [0, 0];
        const base = off.base_counts || [0, 0];
        const dx = off.diagnosis_counts || [0, 0];
        const diffBase = base[0] - base[1];
        const diffDx = dx[0] - dx[1];

        revealItems.push(
          appendStep(
            el.attackOffSteps,
            "Query 1 (legal, >= 10)",
            "HbA1c (" + off.loinc + ") > " + pair[0] + "  ->  " + base[0] + " patients",
            false
          )
        );
        revealItems.push(
          appendStep(
            el.attackOffSteps,
            "Query 2 (legal, >= 10)",
            "HbA1c (" + off.loinc + ") > " + pair[1] + "  ->  " + base[1] + " patients",
            false
          )
        );
        revealItems.push(
          appendStep(
            el.attackOffSteps,
            "Subtract to isolate one person",
            base[0] + " - " + base[1] + "  =  " + diffBase + " patient",
            true
          )
        );
        revealItems.push(
          appendStep(
            el.attackOffSteps,
            "Repeat with diagnosis " + off.target_diagnosis_code,
            dx[0] + " - " + dx[1] + "  =  " + diffDx + "  ->  has diagnosis: " + String(off.isolated_patient_has_diagnosis).toUpperCase(),
            true
          )
        );
        showVerdict(
          el.attackOffVerdict,
          true,
          "Exposed",
          "1 patient learned in " + off.queries_sent + " legal queries",
          "Every individual query satisfied the minimum count of 10, yet subtraction revealed the diagnosis."
        );
        revealItems.push(el.attackOffVerdict);
      } else {
        revealItems.push(
          appendStep(
            el.attackOffSteps,
            "Sweep completed",
            off.reason || "No legal pair isolating one patient was found.",
            false
          )
        );
        showVerdict(
          el.attackOffVerdict,
          false,
          "No pair found",
          off.queries_sent + " queries sent",
          "This dataset did not yield a legal threshold pair differing by 1."
        );
        revealItems.push(el.attackOffVerdict);
      }

      revealItems.push(
        appendStep(
          el.attackOnSteps,
          "Same threshold sweep",
          on.queries_sent + " queries sent to guarded copy",
          false
        )
      );
      revealItems.push(
        appendStep(
          el.attackOnSteps,
          "Auditor check",
          "Auditor refusals: " + on.auditor_refusals + "  ·  Suppressed (< 10): " + on.suppressed_refusals,
          true
        )
      );
      if (on.status === "blocked") {
        showVerdict(
          el.attackOnVerdict,
          false,
          "Blocked",
          "Stopped at query #" + on.queries_sent,
          on.reason || "The linear-algebra auditor stopped the attack before any single patient could be solved."
        );
      } else {
        showVerdict(
          el.attackOnVerdict,
          on.status === "leaked",
          on.status === "leaked" ? "Exposed" : "Result",
          "Status: " + (on.status || "unknown"),
          on.reason || "Attack completed."
        );
      }
      revealItems.push(el.attackOnVerdict);

      el.attackStatus.textContent = "Completed on isolated temporary copies. Your real audit history is unchanged.";
      revealSequentially(revealItems, currentRun);
    } catch (_err) {
      el.attackStatus.textContent = "Could not run the attack demo. Check that the local server is running.";
    } finally {
      el.runAttackBtn.disabled = false;
    }
  }

  function populateSelect(selectEl, items, valueKey, labelFn, preferredValue) {
    if (!Array.isArray(items) || items.length === 0) return;
    clearNode(selectEl);
    items.forEach(function (item) {
      const opt = document.createElement("option");
      const val = valueKey ? item[valueKey] : item;
      opt.value = val;
      opt.textContent = labelFn(item);
      if (val === preferredValue) opt.selected = true;
      selectEl.appendChild(opt);
    });
  }

  function populateHowItWorks(info) {
    const report = info.run_report;
    const totalPatients = formatNumber(info.patient_count);
    el.datasetSummary.textContent =
      "This clean DuckDB store holds " +
      totalPatients +
      " pseudonymised patients" +
      (info.date_shifted ? " with per-patient HMAC date shifting enabled." : ".");

    if (!report || !report.files) {
      clearNode(el.accountingBody);
      const tr = document.createElement("tr");
      tr.appendChild(makeEl("th", "", "run_report.json missing"));
      for (let i = 0; i < 5; i += 1) {
        tr.appendChild(makeEl("td", "", "—"));
      }
      el.accountingBody.appendChild(tr);
      return;
    }

    const files = report.files;
    const order = ["patients.csv", "conditions.csv", "medications.csv", "observations.csv"];
    clearNode(el.accountingBody);

    let totalRead = 0;
    let totalDedup = 0;
    let totalRej = 0;
    let totalFlags = 0;

    order.forEach(function (fname) {
      const stats = files[fname];
      if (!stats) return;
      totalRead += stats.rows_read || 0;
      totalDedup += stats.deduplicated || 0;
      totalRej += stats.rejected || 0;

      const flagMap = stats.flagged_by_reason || {};
      const flagParts = Object.keys(flagMap)
        .filter(function (k) {
          return flagMap[k] > 0;
        })
        .map(function (k) {
          totalFlags += flagMap[k];
          return k + ": " + formatNumber(flagMap[k]);
        });

      const tr = document.createElement("tr");
      const th = makeEl("th", "", fname);
      th.setAttribute("scope", "row");
      tr.appendChild(th);
      tr.appendChild(makeEl("td", "", formatNumber(stats.rows_read)));
      tr.appendChild(makeEl("td", "", formatNumber(stats.kept)));
      tr.appendChild(makeEl("td", "", formatNumber(stats.rejected)));
      tr.appendChild(makeEl("td", "", formatNumber(stats.deduplicated)));
      tr.appendChild(makeEl("td", "", flagParts.length ? flagParts.join(", ") : "0"));
      el.accountingBody.appendChild(tr);
    });

    const unmappedCount = Array.isArray(report.unmapped_drug_descriptions)
      ? report.unmapped_drug_descriptions.length
      : 0;
    const multiUnitCodes = report.multi_unit_loinc_codes
      ? Object.keys(report.multi_unit_loinc_codes)
      : [];

    el.stepIngest.textContent =
      "Read " +
      formatNumber(totalRead) +
      " rows across four CSVs in memory, removed " +
      formatNumber(totalDedup) +
      " exact duplicates, and rejected " +
      formatNumber(totalRej) +
      " invalid rows into rejects.csv (line numbers and reason codes only).";

    el.stepNormalize.textContent =
      "Validated full ISO dates without timezone shifts, flagged " +
      formatNumber(totalFlags) +
      " unusual rows without dropping them, reported " +
      formatNumber(unmappedCount) +
      " unmapped drug descriptions, and left " +
      (multiUnitCodes.length
        ? multiUnitCodes.length + " multi-unit LOINC code(s) unguessed (" + multiUnitCodes.join(", ") + ")."
        : "0 multi-unit LOINC codes.");

    el.stepPrivacy.textContent =
      "Replaced IDs for " +
      totalPatients +
      " patients using HMAC-SHA256. Dropped names, addresses, SSNs, fine geography, birth dates, and death dates; capped stored ages at 90+.";
  }

  async function loadInfo() {
    try {
      const resp = await fetch("/api/info", { method: "GET" });
      if (!resp.ok) {
        el.datasetSummary.textContent = "Could not load database summary.";
        return;
      }
      const info = await resp.json();
      if (info.status !== "ok") {
        el.datasetSummary.textContent = info.reason || "Database summary unavailable.";
        return;
      }
      const cat = info.catalog || {};
      populateSelect(
        el.dxCode,
        cat.diagnoses,
        "code",
        function (d) {
          return d.description + " (SNOMED " + d.code + ")";
        },
        "44054006"
      );
      populateSelect(
        el.drugName,
        cat.drugs,
        null,
        function (name) {
          return name;
        },
        "metformin"
      );
      populateSelect(
        el.labCode,
        cat.labs,
        "code",
        function (l) {
          return l.description + " (" + l.code + (l.unit ? ", " + l.unit : "") + ")";
        },
        "4548-4"
      );
      populateHowItWorks(info);
    } catch (_err) {
      el.datasetSummary.textContent = "Could not connect to the local CohortGuard server.";
    }
  }

  el.useDx.addEventListener("change", syncControlAvailability);
  el.useDrug.addEventListener("change", syncControlAvailability);
  el.useLab.addEventListener("change", syncControlAvailability);
  el.minAge.addEventListener("input", function () {
    el.minAge.removeAttribute("aria-invalid");
    showFormError("");
  });
  el.labValue.addEventListener("input", function () {
    el.labValue.removeAttribute("aria-invalid");
    showFormError("");
  });
  el.form.addEventListener("submit", handleQuerySubmit);
  el.resetBtn.addEventListener("click", resetToResearchQuestion);
  el.runAttackBtn.addEventListener("click", handleAttackRun);

  syncControlAvailability();
  loadInfo();
})();
