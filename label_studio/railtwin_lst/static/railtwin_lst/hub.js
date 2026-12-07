(function () {
  "use strict";
  const { api, esc, toast, updateTopbar } = window.RT;
  let state = null;
  let catalogEntries = [];
  const selectedCatalog = new Set();

  function openModal(id) {
    document.getElementById(id)?.classList.add("open");
  }
  function closeModal(id) {
    document.getElementById(id)?.classList.remove("open");
  }
  document.querySelectorAll("[data-close-modal]").forEach((btn) => {
    btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
  });

  function renderState(st) {
    state = st;
    updateTopbar(st);

    const rd = st.readiness || {};
    const banner = document.getElementById("hub-readiness-banner");
    banner.className = "rt-banner " + (rd.ready ? "ok" : "warn");
    document.getElementById("hub-readiness-text").textContent =
      (rd.ready ? "✓ " : "⚠ ") + (rd.message || "");
    const assignBtn = document.getElementById("hub-assign-test-btn");
    assignBtn.style.display = rd.can_assign_test ? "inline-flex" : "none";

    document.getElementById("hub-manifest-path").textContent = st.manifest_path;
    const planPid = st.projects?.plan;
    if (planPid) {
      document.getElementById("hub-open-ls-plan").href = `/projects/${planPid}/data`;
    }

    const sel = document.getElementById("hub-dataset-select");
    sel.innerHTML = (st.datasets || [])
      .map(
        (d) =>
          `<option value="${esc(d.path)}" ${d.active ? "selected" : ""}>${esc(d.display)} (${d.count})</option>`
      )
      .join("");

    document.getElementById("hub-catalog-btn").disabled = !st.catalog_count;
    document.getElementById("hub-catalog-btn").textContent =
      st.catalog_count ? `📚 Wissensdatenbank (${st.catalog_count})…` : "📚 Wissensdatenbank (leer)";
    document.getElementById("hub-project-btn").disabled = !st.helper_available;

    const statsEl = document.getElementById("hub-stats");
    const taskCounts = { plan: 0, table: 0, qa: 0 };
    (st.rows || []).forEach((r) => {
      taskCounts[r.task] = (taskCounts[r.task] || 0) + 1;
    });
    statsEl.innerHTML = `
      <div class="rt-stat"><div class="rt-stat-label">Beispiele gesamt</div><div class="rt-stat-value">${rd.total || 0}</div></div>
      <div class="rt-stat"><div class="rt-stat-label">Training</div><div class="rt-stat-value">${rd.train || 0}</div></div>
      <div class="rt-stat"><div class="rt-stat-label">Validierung</div><div class="rt-stat-value">${rd.validation || 0}</div></div>
      <div class="rt-stat"><div class="rt-stat-label">Test</div><div class="rt-stat-value">${rd.test || 0}</div></div>
      <div class="rt-stat"><div class="rt-stat-label">Entwürfe (Prüfung)</div><div class="rt-stat-value">${rd.drafts || 0}</div></div>
      <div class="rt-stat"><div class="rt-stat-label">Plan / Tab. / QA</div><div class="rt-stat-value" style="font-size:17px;">${taskCounts.plan} / ${taskCounts.table} / ${taskCounts.qa}</div></div>
    `;

    renderRows();
  }

  function renderRows() {
    if (!state) return;
    const q = (document.getElementById("hub-search").value || "").trim().toLowerCase();
    const fTask = document.getElementById("hub-filter-task").value;
    const fSplit = document.getElementById("hub-filter-split").value;
    const fDrafts = document.getElementById("hub-filter-drafts").checked;

    const filtered = (state.rows || []).filter((r) => {
      if (fTask && r.task !== fTask) return false;
      if (fSplit && r.split !== fSplit) return false;
      if (fDrafts && !r.needs_review) return false;
      if (q) {
        const hay = `${r.id} ${r.group} ${r.task_label} ${r.split_label} ${r.catalog_title || ""} ${r.question || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    document.getElementById("hub-filtered-count").textContent = String(filtered.length);
    const tbody = document.getElementById("hub-examples-tbody");
    if (!filtered.length) {
      tbody.innerHTML = `<tr><td colspan="8" class="rt-muted" style="padding:20px;text-align:center;">Keine Beispiele für diesen Filter. Klicke oben auf <strong>📄 + Aus PDF / Bild (Snipping)</strong> oder wähle einen anderen Datensatz.</td></tr>`;
      return;
    }

    tbody.innerHTML = filtered
      .map((r) => {
        const badgeClass =
          r.task === "plan" ? "rt-badge-plan" : r.task === "table" ? "rt-badge-table" : "rt-badge-qa";
        return `
          <tr>
            <td>${r.thumb_url ? `<a href="${esc(r.ls_url)}"><img class="rt-thumb" src="${esc(r.thumb_url)}" loading="lazy" alt=""/></a>` : "—"}</td>
            <td>
              <a href="${esc(r.ls_url)}" style="font-weight:700;color:#143834;text-decoration:none;">${esc(r.id)}</a>
              ${r.catalog_title ? `<div class="rt-muted">📚 ${esc(r.catalog_title)}</div>` : ""}
              ${r.question ? `<div class="rt-muted">❓ ${esc(r.question.slice(0, 72))}</div>` : ""}
            </td>
            <td><span class="rt-badge ${badgeClass}">${esc(r.task_label)}</span></td>
            <td class="rt-mono" style="font-size:12px;">${esc(r.group)}</td>
            <td>
              <select class="rt-select row-split-sel" data-id="${esc(r.id)}" style="padding:3px 7px;font-size:12px;">
                <option value="train" ${r.split === "train" ? "selected" : ""}>Training</option>
                <option value="validation" ${r.split === "validation" ? "selected" : ""}>Validierung</option>
                <option value="test" ${r.split === "test" ? "selected" : ""}>Test</option>
              </select>
            </td>
            <td><strong>${r.annotation_count}</strong> <span class="rt-muted">(${r.image_count} Bild${r.image_count === 1 ? "" : "er"})</span></td>
            <td>
              ${
                r.needs_review
                  ? `<span class="rt-badge rt-badge-review">Entwurf</span> <button class="rt-btn rt-btn-sm row-approve-btn" data-id="${esc(r.id)}" type="button">✓ Freigeben</button>`
                  : `<span class="rt-badge rt-badge-ok">Geprüft</span>`
              }
            </td>
            <td style="text-align:right;white-space:nowrap;">
              <a class="rt-btn rt-btn-sm rt-btn-primary" href="${esc(r.ls_url)}">🏷 Label Studio</a>
              <a class="rt-btn rt-btn-sm" href="/lst/snipping/?example=${encodeURIComponent(r.id)}&mode=replace" title="Bildausschnitt zuschneiden">✂</a>
              <button class="rt-btn rt-btn-sm rt-btn-danger row-delete-btn" data-id="${esc(r.id)}" type="button" title="Beispiel löschen">🗑</button>
            </td>
          </tr>
        `;
      })
      .join("");

    tbody.querySelectorAll(".row-split-sel").forEach((sel) => {
      sel.addEventListener("change", async () => {
        const id = sel.dataset.id;
        try {
          const res = await api(`/lst/api/examples/${encodeURIComponent(id)}/`, {
            method: "PATCH",
            body: JSON.stringify({ split: sel.value, sync_group_split: true }),
          });
          const synced = (res.synced_split_ids || []).length;
          toast(
            synced
              ? `✓ Aufteilung gespeichert (+ ${synced} weitere Beispiele derselben Quelle synchronisiert).`
              : "✓ Aufteilung gespeichert."
          );
          await loadState();
        } catch (e) {
          toast(e.message, true);
          await loadState();
        }
      });
    });

    tbody.querySelectorAll(".row-approve-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await api(`/lst/api/examples/${encodeURIComponent(btn.dataset.id)}/approve/`, { method: "POST" });
          toast("✓ Beispiel als geprüft freigegeben.");
          await loadState();
        } catch (e) {
          toast(e.message, true);
        }
      });
    });

    tbody.querySelectorAll(".row-delete-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const id = btn.dataset.id;
        if (!confirm(`Beispiel »${id}« wirklich aus dem Datensatz entfernen?`)) return;
        try {
          const st = await api(`/lst/api/examples/${encodeURIComponent(id)}/`, { method: "DELETE" });
          renderState(st);
          toast(`Beispiel »${id}« entfernt.`);
        } catch (e) {
          toast(e.message, true);
        }
      });
    });
  }

  async function loadState() {
    try {
      const st = await api("/lst/api/state/");
      renderState(st);
    } catch (e) {
      toast(e.message, true);
    }
  }

  window.onRtStateUpdated = renderState;

  document.getElementById("hub-dataset-select").addEventListener("change", async (e) => {
    try {
      toast("Wechsle Datensatz & synchronisiere mit Label Studio…");
      const st = await api("/lst/api/manifest/open/", {
        method: "POST",
        body: JSON.stringify({ path: e.target.value, create: false }),
      });
      renderState(st);
      toast(`✓ Datensatz »${st.manifest_name}« geladen.`);
    } catch (err) {
      toast(err.message, true);
      loadState();
    }
  });

  document.getElementById("hub-open-path-btn").addEventListener("click", () => {
    document.getElementById("manifest-path-input").value = "";
    document.getElementById("manifest-create-check").checked = false;
    openModal("modal-manifest");
  });

  document.getElementById("manifest-submit-btn").addEventListener("click", async () => {
    const path = document.getElementById("manifest-path-input").value.trim();
    const create = document.getElementById("manifest-create-check").checked;
    try {
      const st = await api("/lst/api/manifest/open/", {
        method: "POST",
        body: JSON.stringify({ path, create }),
      });
      closeModal("modal-manifest");
      renderState(st);
      toast(`✓ Datensatz »${st.manifest_name}« geöffnet.`);
    } catch (e) {
      toast(e.message, true);
    }
  });

  document.getElementById("hub-assign-test-btn").addEventListener("click", async () => {
    try {
      const res = await api("/lst/api/split/assign-last-test/", { method: "POST" });
      toast(`✓ ${res.moved_count} Beispiel(e) der letzten Quellgruppe auf »Test« gesetzt.`);
      await loadState();
    } catch (e) {
      toast(e.message, true);
    }
  });

  // Search / filters
  ["hub-search", "hub-filter-task", "hub-filter-split", "hub-filter-drafts"].forEach((id) => {
    document.getElementById(id).addEventListener("input", renderRows);
    document.getElementById(id).addEventListener("change", renderRows);
  });

  // Catalog modal
  function renderCatalog() {
    const q = (document.getElementById("catalog-search").value || "").trim().toLowerCase();
    const tbody = document.getElementById("catalog-tbody");
    const rows = catalogEntries.filter((it) => {
      if (!q) return true;
      return `${it.title} ${it.edition} ${it.id}`.toLowerCase().includes(q);
    });
    tbody.innerHTML = rows
      .map((it) => {
        const checked = selectedCatalog.has(it.index) ? "checked" : "";
        const status = (it.verified ? "Geprüft" : "Ungeprüft") + (it.enabled ? "" : " · inaktiv");
        return `
          <tr>
            <td><input type="checkbox" class="cat-cb" data-idx="${it.index}" ${checked}/></td>
            <td><strong>${esc(it.title)}</strong><div class="rt-muted rt-mono">${esc(it.id)}</div></td>
            <td>${esc(it.edition)} · PDF S. ${it.page + 1}</td>
            <td><span class="rt-badge ${it.verified ? "rt-badge-ok" : "rt-badge-review"}">${esc(status)}</span></td>
          </tr>
        `;
      })
      .join("");
    tbody.querySelectorAll(".cat-cb").forEach((cb) => {
      cb.addEventListener("change", () => {
        const idx = parseInt(cb.dataset.idx, 10);
        if (cb.checked) selectedCatalog.add(idx);
        else selectedCatalog.delete(idx);
        document.getElementById("catalog-selected-info").textContent = `${selectedCatalog.size} ausgewählt`;
      });
    });
    document.getElementById("catalog-selected-info").textContent = `${selectedCatalog.size} ausgewählt`;
  }

  document.getElementById("hub-catalog-btn").addEventListener("click", async () => {
    openModal("modal-catalog");
    try {
      const res = await api("/lst/api/catalog/");
      catalogEntries = res.entries || [];
      selectedCatalog.clear();
      renderCatalog();
    } catch (e) {
      toast(e.message, true);
    }
  });
  document.getElementById("catalog-search").addEventListener("input", renderCatalog);
  document.getElementById("catalog-select-verified").addEventListener("click", () => {
    selectedCatalog.clear();
    catalogEntries.forEach((it) => {
      if (it.verified && it.enabled) selectedCatalog.add(it.index);
    });
    renderCatalog();
  });
  document.getElementById("catalog-select-none").addEventListener("click", () => {
    selectedCatalog.clear();
    renderCatalog();
  });
  document.getElementById("catalog-import-submit").addEventListener("click", async () => {
    try {
      const res = await api("/lst/api/catalog/import/", {
        method: "POST",
        body: JSON.stringify({ indices: Array.from(selectedCatalog) }),
      });
      closeModal("modal-catalog");
      renderState(res.state);
      toast(`✓ ${res.imported} Signale importiert (${res.drafts} zur Prüfung).`);
      if (res.warnings && res.warnings.length) {
        alert("Importhinweise:\n" + res.warnings.slice(0, 12).join("\n"));
      }
    } catch (e) {
      toast(e.message, true);
    }
  });

  // Project (.rtlst) modal
  document.getElementById("hub-project-btn").addEventListener("click", () => openModal("modal-project"));
  document.getElementById("project-import-submit").addEventListener("click", async () => {
    const path = document.getElementById("project-path-input").value.trim();
    const include_drafts = document.getElementById("project-include-drafts").checked;
    try {
      toast("Lese RailTwin-Projekt (.rtlst)…");
      const res = await api("/lst/api/project/import/", {
        method: "POST",
        body: JSON.stringify({ path, include_drafts }),
      });
      closeModal("modal-project");
      renderState(res.state);
      toast(`✓ ${res.imported} Beispiele aus Projekt importiert (${res.drafts} Entwürfe).`);
      if (res.warnings && res.warnings.length) {
        alert("Importhinweise:\n" + res.warnings.slice(0, 12).join("\n"));
      }
    } catch (e) {
      toast(e.message, true);
    }
  });

  loadState();
})();
