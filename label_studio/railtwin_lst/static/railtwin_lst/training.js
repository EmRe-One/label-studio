(function () {
  "use strict";

  const TASK_LABELS = { plan: "Plan", table: "Tabelle", qa: "Fragen" };
  const MODEL_LABELS = { base: "Basismodell", adapter: "Mit Adapter" };

  let runsCache = [];
  let selectedRun = "";
  let currentDetail = null;
  let busy = false;
  let modelInitialized = false;
  let pollTimer = null;

  function switchTab(tabName) {
    document.querySelectorAll(".rt-tab").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.tab === tabName);
    });
    document.getElementById("tr-tab-summary").style.display = tabName === "summary" ? "block" : "none";
    document.getElementById("tr-tab-answers").style.display = tabName === "answers" ? "block" : "none";
    document.getElementById("tr-tab-log").style.display = tabName === "log" ? "block" : "none";
  }

  document.querySelectorAll(".rt-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  function renderReadiness(r) {
    const banner = document.getElementById("tr-readiness-banner");
    const text = document.getElementById("tr-readiness-text");
    const btn = document.getElementById("tr-assign-test-btn");
    if (!r) return;
    banner.className = "rt-banner " + (r.ready ? "ok" : "warn");
    text.textContent = (r.ready ? "✓ " : "⚠ ") + r.message;
    btn.style.display = r.can_assign_test ? "inline-flex" : "none";
    document.getElementById("tr-start-btn").disabled = busy || !r.ready;
  }

  function formatSignalSummary(scores) {
    const lines = [];
    for (const [key, s] of Object.entries(scores || {})) {
      if (!s || !s.signals) continue;
      const modelLabel = MODEL_LABELS[key] || key;
      const parts = [];
      for (const [metric, label] of [
        ["base_type", "Grundtyp"],
        ["addon", "Zusatzzeichen"],
        ["association", "Zuordnung"],
      ]) {
        const sc = s.signals[metric];
        if (!sc) continue;
        if (!sc.cases) {
          parts.push(`<strong>${label}</strong>: keine Testbelege`);
        } else if (sc.expected || sc.predicted) {
          parts.push(
            `<strong>${label}</strong>: ${sc.correct}/${sc.expected} gefunden, ${sc.correct}/${sc.predicted} Vorschläge korrekt`
          );
        } else {
          parts.push(`<strong>${label}</strong>: keine Treffer erwartet/ausgegeben`);
        }
      }
      if (parts.length) {
        lines.push(`<div><strong>${window.RT.esc(modelLabel)}</strong> · ${parts.join(" &nbsp;|&nbsp; ")}</div>`);
      }
    }
    return lines.join("");
  }

  function renderScores(detail) {
    const body = document.getElementById("tr-scores-body");
    const note = document.getElementById("tr-note");
    const sigBox = document.getElementById("tr-signal-summary");
    const artWrap = document.getElementById("tr-artifacts-wrap");
    const artList = document.getElementById("tr-artifacts-list");

    const scores = detail.scores || {};
    const keys = Object.keys(scores);

    if (detail.error) {
      note.textContent = "Fehler: " + detail.error;
      note.style.color = "#b91c1c";
    } else if (!keys.length) {
      note.textContent = "Für diesen Lauf liegen noch keine Auswertungs-Kennzahlen vor.";
      note.style.color = "";
    } else {
      note.textContent = "";
      note.style.color = "";
    }

    if (!keys.length) {
      body.innerHTML = '<tr><td colspan="6" class="rt-muted">Noch keine Ergebnisse.</td></tr>';
      sigBox.style.display = "none";
    } else {
      const rowsHtml = [];
      for (const key of keys) {
        const s = scores[key];
        const model = MODEL_LABELS[key] || key;
        const byTask = s.by_task || {};
        const taskVals = Object.values(byTask);
        const exactContent = taskVals.length
          ? taskVals.reduce((acc, sc) => acc + (sc.content_exact || 0), 0)
          : "–";
        rowsHtml.push(`
          <tr style="background:#f8fbfa;font-weight:700;">
            <td>${window.RT.esc(model)}</td>
            <td>Gesamt</td>
            <td>${s.count ?? "–"}</td>
            <td>${s.valid ?? "–"}</td>
            <td>${exactContent}</td>
            <td>${s.exact ?? "–"}</td>
          </tr>`);
        for (const [task, sc] of Object.entries(byTask)) {
          rowsHtml.push(`
            <tr>
              <td class="rt-muted">${window.RT.esc(model)}</td>
              <td>${window.RT.esc(TASK_LABELS[task] || task)}</td>
              <td>${sc.count ?? "–"}</td>
              <td>–</td>
              <td>${sc.content_exact ?? "–"}</td>
              <td>${sc.exact_with_evidence ?? "–"}</td>
            </tr>`);
        }
      }
      body.innerHTML = rowsHtml.join("");

      const sigHtml = formatSignalSummary(scores);
      if (sigHtml) {
        sigBox.innerHTML = sigHtml;
        sigBox.style.display = "block";
      } else {
        sigBox.style.display = "none";
      }
    }

    const artifacts = detail.artifacts || [];
    if (artifacts.length) {
      artWrap.style.display = "block";
      artList.innerHTML = artifacts
        .map(
          (a, i) => `
        <div class="tr-artifact-row">
          <span class="tr-artifact-label">${window.RT.esc(a.label)}</span>
          <input id="tr-art-path-${i}" type="text" class="rt-input tr-artifact-path" readonly value="${window.RT.esc(a.path)}"/>
          <button type="button" class="rt-btn rt-btn-sm tr-copy-btn" data-copy-idx="${i}">📋 Kopieren</button>
        </div>`
        )
        .join("");
      artList.querySelectorAll(".tr-copy-btn").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const inp = document.getElementById("tr-art-path-" + btn.dataset.copyIdx);
          if (!inp) return;
          try {
            await navigator.clipboard.writeText(inp.value);
            window.RT.toast("✓ Pfad in Zwischenablage kopiert.");
          } catch {
            inp.select();
            document.execCommand("copy");
            window.RT.toast("✓ Pfad kopiert.");
          }
        });
      });
    } else {
      artWrap.style.display = "none";
    }
  }

  function formatEntry(entry) {
    if (!entry) return "— Keine Ausgabe gespeichert —";
    if (entry.parsed != null) return JSON.stringify(entry.parsed, null, 2);
    if (entry.raw != null) return String(entry.raw);
    return JSON.stringify(entry, null, 2);
  }

  function entryBadge(entry) {
    if (!entry) return { text: "Fehlt", cls: "rt-badge" };
    if (entry.exact) return { text: "✓ Beleg exakt", cls: "rt-badge rt-badge-ok" };
    if (entry.content_exact) return { text: "✓ Inhalt exakt", cls: "rt-badge rt-badge-plan" };
    if (entry.valid === false) return { text: "✗ Ungültiges JSON", cls: "rt-badge rt-badge-review" };
    return { text: "≠ Abweichung", cls: "rt-badge rt-badge-qa" };
  }

  function renderCaseSelection() {
    const answers = (currentDetail && currentDetail.answers) || {};
    const ids = Object.keys(answers);
    const sel = document.getElementById("tr-case-select");
    const prev = sel.value;
    sel.innerHTML = ids.map((id) => `<option value="${window.RT.esc(id)}">${window.RT.esc(id)}</option>`).join("");
    if (prev && answers[prev]) {
      sel.value = prev;
    } else if (ids.length) {
      sel.value = ids[0];
    }
    showSelectedCase();
  }

  function showSelectedCase() {
    const answers = (currentDetail && currentDetail.answers) || {};
    const id = document.getElementById("tr-case-select").value;
    const empty = document.getElementById("tr-diff-empty");
    const grid = document.getElementById("tr-diff-grid");
    const link = document.getElementById("tr-open-case-ls");

    if (!id || !answers[id]) {
      empty.style.display = "block";
      grid.style.display = "none";
      link.style.display = "none";
      return;
    }
    empty.style.display = "none";
    grid.style.display = "grid";

    const pair = answers[id];
    const refEntry = pair.adapter || pair.base || {};
    const expected = refEntry.expected != null ? JSON.stringify(refEntry.expected, null, 2) : "—";
    document.getElementById("tr-diff-expected").textContent = expected;
    document.getElementById("tr-diff-base").textContent = formatEntry(pair.base);
    document.getElementById("tr-diff-adapter").textContent = formatEntry(pair.adapter);

    const bBadge = entryBadge(pair.base);
    const bEl = document.getElementById("tr-diff-base-badge");
    bEl.textContent = bBadge.text;
    bEl.className = bBadge.cls;

    const aBadge = entryBadge(pair.adapter);
    const aEl = document.getElementById("tr-diff-adapter-badge");
    aEl.textContent = aBadge.text;
    aEl.className = aBadge.cls;

    const lsUrl = currentDetail && currentDetail.ls_links && currentDetail.ls_links[id];
    if (lsUrl) {
      link.href = lsUrl;
      link.style.display = "inline-flex";
    } else {
      link.style.display = "none";
    }
  }

  async function loadRunDetail(name) {
    if (!name) {
      currentDetail = null;
      document.getElementById("tr-phase-badge").innerHTML = '<span class="tr-phase-dot"></span>Kein Lauf vorhanden';
      document.getElementById("tr-manifest-match").textContent = "";
      document.getElementById("tr-cancel-btn").style.display = "none";
      document.getElementById("tr-log-pre").textContent = "Noch kein Trainingslauf gestartet.";
      renderScores({ scores: {}, artifacts: [] });
      renderCaseSelection();
      return;
    }
    const detail = await window.RT.api(`/lst/api/runs/${encodeURIComponent(name)}/`);
    currentDetail = detail;

    const dotCls = detail.live
      ? "live"
      : detail.phase === "failed"
        ? "failed"
        : detail.phase === "finished"
          ? "finished"
          : "";
    document.getElementById("tr-phase-badge").innerHTML =
      `<span class="tr-phase-dot ${dotCls}"></span>${window.RT.esc(detail.phase_label || detail.phase)}`;
    document.getElementById("tr-manifest-match").textContent = detail.matches_manifest
      ? "✓ Gehört zum aktuellen Datensatz-Stand"
      : "Historischer Datensatz-Stand";
    document.getElementById("tr-cancel-btn").style.display = detail.live ? "inline-flex" : "none";
    document.getElementById("tr-log-pre").textContent = detail.log || "Noch keine Protokollausgabe.";

    renderScores(detail);
    renderCaseSelection();
  }

  async function refreshAll() {
    const [st, data] = await Promise.all([
      window.RT.api("/lst/api/state/"),
      window.RT.api("/lst/api/runs/"),
    ]);
    window.RT.updateTopbar(st);
    busy = !!data.busy;
    renderReadiness(data.readiness);

    const cropNote = document.getElementById("tr-pending-crops-note");
    if (cropNote) {
      const pending = data.pending_crops || 0;
      if (pending > 0) {
        cropNote.style.display = "block";
        cropNote.textContent = `✂ ${pending} geänderte(r) Trainingsausschnitt(e) werden beim Trainingsstart automatisch hochaufgelöst aus den Original-PDFs geschnitten.`;
      } else {
        cropNote.style.display = "none";
      }
    }

    if (!modelInitialized && data.default_model_dir) {
      document.getElementById("tr-model-input").value = data.default_model_dir;
      modelInitialized = true;
    }

    runsCache = data.runs || [];
    const sel = document.getElementById("tr-run-select");
    const prev = selectedRun || sel.value;
    sel.innerHTML = runsCache.length
      ? runsCache
          .map(
            (r) =>
              `<option value="${window.RT.esc(r.name)}">${window.RT.esc(r.name)} · ${window.RT.esc(r.phase_label)}</option>`
          )
          .join("")
      : '<option value="">— Noch kein Trainingslauf —</option>';

    if (prev && runsCache.some((r) => r.name === prev)) {
      selectedRun = prev;
      sel.value = prev;
    } else if (runsCache.length) {
      selectedRun = runsCache[0].name;
      sel.value = selectedRun;
    } else {
      selectedRun = "";
    }

    await loadRunDetail(selectedRun);
    schedulePoll();
  }

  function schedulePoll() {
    clearTimeout(pollTimer);
    if (busy || (currentDetail && currentDetail.live)) {
      pollTimer = setTimeout(() => {
        refreshAll().catch(() => {});
      }, 2200);
    }
  }

  document.getElementById("tr-run-select").addEventListener("change", (ev) => {
    selectedRun = ev.target.value;
    loadRunDetail(selectedRun).catch((e) => window.RT.toast(e.message, true));
  });
  document.getElementById("tr-case-select").addEventListener("change", showSelectedCase);
  document.getElementById("tr-refresh-btn").addEventListener("click", () => {
    refreshAll().catch((e) => window.RT.toast(e.message, true));
  });

  document.getElementById("tr-assign-test-btn").addEventListener("click", async () => {
    try {
      const res = await window.RT.api("/lst/api/split/assign-last-test/", { method: "POST" });
      window.RT.toast(`✓ Quellgruppe »${res.group}« (${res.count} Beispiel(e)) auf Test gesetzt.`);
      await refreshAll();
    } catch (e) {
      window.RT.toast(e.message, true);
    }
  });

  document.getElementById("tr-start-btn").addEventListener("click", async () => {
    const model = document.getElementById("tr-model-input").value.trim();
    const maxSteps = document.getElementById("tr-steps-input").value.trim();
    const startBtn = document.getElementById("tr-start-btn");
    startBtn.disabled = true;
    startBtn.textContent = "✂ Schneide Ausschnitte & starte…";
    try {
      const res = await window.RT.api("/lst/api/runs/start/", {
        method: "POST",
        body: JSON.stringify({ model, max_steps: maxSteps || null }),
      });
      selectedRun = res.name;
      const cutMsg = res.materialized_crops ? ` (${res.materialized_crops} Ausschnitte frisch aus Original-PDFs geschnitten)` : "";
      window.RT.toast(`🚀 Trainingslauf ${res.name} gestartet${cutMsg}.`);
      switchTab("log");
      await refreshAll();
    } catch (e) {
      window.RT.toast(e.message, true);
    } finally {
      startBtn.textContent = "▶ Training starten";
      startBtn.disabled = busy;
    }
  });

  document.getElementById("tr-cancel-btn").addEventListener("click", async () => {
    if (!selectedRun) return;
    try {
      await window.RT.api(`/lst/api/runs/${encodeURIComponent(selectedRun)}/cancel/`, { method: "POST" });
      window.RT.toast("⏹ Abbruchsignal an Trainingslauf gesendet.");
      await refreshAll();
    } catch (e) {
      window.RT.toast(e.message, true);
    }
  });

  window.onRtStateUpdated = () => {
    refreshAll().catch(() => {});
  };

  refreshAll().catch((e) => window.RT.toast(e.message, true));
})();
