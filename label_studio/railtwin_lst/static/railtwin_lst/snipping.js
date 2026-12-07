(function () {
  "use strict";

  const root = document.getElementById("snip-root");
  if (!root) return;

  const initialExampleId = (root.dataset.exampleId || "").trim();
  const initialImageIndex = parseInt(root.dataset.imageIndex || "0", 10) || 0;
  const initialMode = (root.dataset.mode || "new").trim();

  const canvas = document.getElementById("snip-canvas");
  const ctx = canvas.getContext("2d");
  const previewCanvas = document.getElementById("snip-preview-canvas");
  const pctx = previewCanvas.getContext("2d");
  const viewport = document.getElementById("snip-viewport");
  const dropzone = document.getElementById("snip-dropzone");
  const fileInput = document.getElementById("snip-file-input");
  const hud = document.getElementById("snip-hud");

  const state = {
    sourceId: null,
    filename: "",
    isPdf: false,
    pages: 1,
    page: 0,
    pageW: 0,
    pageH: 0,
    baseImg: null,
    detailImg: null,
    detailBox: null, // [l, t, r, b] in page coords
    detailTimer: null,
    detailReqSeq: 0,
    // Viewport transform: screenX = offsetX + pageX * scale
    scale: 1,
    offsetX: 0,
    offsetY: 0,
    // Crop rectangle in page coordinates: [l, t, r, b]
    rect: null,
    tool: "crop", // "crop" | "pan"
    spaceHeld: false,
    drag: null,
    exampleId: initialExampleId || null,
    imageIndex: initialImageIndex,
    exampleDetail: null,
    savedItems: [],
  };

  const HANDLE_SIZE = 9;

  function setBusy(busy) {
    const btns = [
      "snip-save-open-btn",
      "snip-save-stay-btn",
      "snip-replace-btn",
      "snip-add-image-btn",
      "snip-save-as-new-btn",
      "snip-reset-full-btn",
    ];
    for (const id of btns) {
      const el = document.getElementById(id);
      if (el) el.disabled = busy || !state.sourceId || !hasValidRect();
    }
  }

  function hasValidRect() {
    if (!state.rect) return false;
    const [l, t, r, b] = state.rect;
    return r - l >= 4 && b - t >= 4;
  }

  function clamp(v, lo, hi) {
    return Math.max(lo, Math.min(hi, v));
  }

  function pageToScreen(px, py) {
    return [state.offsetX + px * state.scale, state.offsetY + py * state.scale];
  }

  function screenToPage(sx, sy) {
    return [(sx - state.offsetX) / state.scale, (sy - state.offsetY) / state.scale];
  }

  function resizeCanvas() {
    const dpr = window.devicePixelRatio || 1;
    const w = Math.max(200, viewport.clientWidth);
    const h = Math.max(200, viewport.clientHeight);
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    render();
  }

  function fitToViewport() {
    if (!state.pageW || !state.pageH) return;
    const vw = viewport.clientWidth;
    const vh = viewport.clientHeight;
    const pad = 28;
    const sx = (vw - pad * 2) / state.pageW;
    const sy = (vh - pad * 2) / state.pageH;
    state.scale = Math.max(0.02, Math.min(sx, sy));
    state.offsetX = (vw - state.pageW * state.scale) / 2;
    state.offsetY = (vh - state.pageH * state.scale) / 2;
    render();
    schedulePdfDetail();
  }

  function zoomAt(factor, sx, sy) {
    if (!state.pageW) return;
    const [px, py] = screenToPage(sx, sy);
    const next = clamp(state.scale * factor, 0.02, 48);
    state.scale = next;
    state.offsetX = sx - px * state.scale;
    state.offsetY = sy - py * state.scale;
    render();
    schedulePdfDetail();
  }

  function schedulePdfDetail() {
    if (!state.isPdf || !state.sourceId || !state.pageW || !state.baseImg) return;
    clearTimeout(state.detailTimer);
    // Only fetch vector detail when zoomed in significantly past base image resolution
    const baseScale = state.baseImg.naturalWidth / state.pageW;
    if (state.scale <= baseScale * 1.15) {
      state.detailImg = null;
      state.detailBox = null;
      return;
    }
    state.detailTimer = setTimeout(() => {
      const vw = viewport.clientWidth;
      const vh = viewport.clientHeight;
      const [l0, t0] = screenToPage(0, 0);
      const [r0, b0] = screenToPage(vw, vh);
      const l = clamp(l0, 0, state.pageW);
      const t = clamp(t0, 0, state.pageH);
      const r = clamp(r0, 0, state.pageW);
      const b = clamp(b0, 0, state.pageH);
      if (r - l < 8 || b - t < 8) return;
      const seq = ++state.detailReqSeq;
      const box = [l, t, r, b];
      const maxSide = Math.min(2600, Math.max(1200, Math.round(Math.max(vw, vh) * (window.devicePixelRatio || 1))));
      const url = `/lst/api/source/${encodeURIComponent(state.sourceId)}/page/${state.page}/?box=${box.map((v) => v.toFixed(2)).join(",")}&max_side=${maxSide}`;
      const img = new Image();
      img.onload = () => {
        if (seq !== state.detailReqSeq) return;
        state.detailImg = img;
        state.detailBox = box;
        render();
      };
      img.src = url;
    }, 180);
  }

  function getHandlePositions(rect) {
    const [l, t, r, b] = rect;
    const [x0, y0] = pageToScreen(l, t);
    const [x1, y1] = pageToScreen(r, b);
    const xm = (x0 + x1) / 2;
    const ym = (y0 + y1) / 2;
    return [
      { id: "nw", x: x0, y: y0, cursor: "nwse-resize" },
      { id: "n", x: xm, y: y0, cursor: "ns-resize" },
      { id: "ne", x: x1, y: y0, cursor: "nesw-resize" },
      { id: "e", x: x1, y: ym, cursor: "ew-resize" },
      { id: "se", x: x1, y: y1, cursor: "nwse-resize" },
      { id: "s", x: xm, y: y1, cursor: "ns-resize" },
      { id: "sw", x: x0, y: y1, cursor: "nesw-resize" },
      { id: "w", x: x0, y: ym, cursor: "ew-resize" },
    ];
  }

  function hitTest(sx, sy) {
    if (!state.rect) return null;
    for (const h of getHandlePositions(state.rect)) {
      if (Math.abs(sx - h.x) <= HANDLE_SIZE && Math.abs(sy - h.y) <= HANDLE_SIZE) {
        return h;
      }
    }
    const [l, t, r, b] = state.rect;
    const [x0, y0] = pageToScreen(l, t);
    const [x1, y1] = pageToScreen(r, b);
    if (sx >= x0 && sx <= x1 && sy >= y0 && sy <= y1) {
      return { id: "move", cursor: "move" };
    }
    return null;
  }

  function render() {
    const vw = viewport.clientWidth;
    const vh = viewport.clientHeight;
    ctx.clearRect(0, 0, vw, vh);
    ctx.fillStyle = "#172725";
    ctx.fillRect(0, 0, vw, vh);

    if (!state.baseImg || !state.pageW || !state.pageH) {
      renderPreview();
      return;
    }

    const [px0, py0] = pageToScreen(0, 0);
    const pw = state.pageW * state.scale;
    const ph = state.pageH * state.scale;

    // Paper backdrop
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(px0, py0, pw, ph);
    ctx.drawImage(state.baseImg, px0, py0, pw, ph);

    // High-res PDF vector overlay if zoomed in
    if (state.detailImg && state.detailBox) {
      const [dl, dt, dr, db] = state.detailBox;
      const [dx0, dy0] = pageToScreen(dl, dt);
      const dw = (dr - dl) * state.scale;
      const dh = (db - dt) * state.scale;
      ctx.drawImage(state.detailImg, dx0, dy0, dw, dh);
    }

    // Crop mask & handles
    if (state.rect) {
      const [l, t, r, b] = state.rect;
      const [x0, y0] = pageToScreen(l, t);
      const [x1, y1] = pageToScreen(r, b);
      const rw = x1 - x0;
      const rh = y1 - y0;

      ctx.save();
      ctx.fillStyle = "rgba(8, 26, 23, 0.46)";
      ctx.beginPath();
      ctx.rect(px0, py0, pw, ph);
      ctx.rect(x0, y0, rw, rh);
      ctx.fill("evenodd");

      ctx.strokeStyle = "#14b8a6";
      ctx.lineWidth = 2;
      ctx.setLineDash([6, 4]);
      ctx.strokeRect(x0, y0, rw, rh);
      ctx.setLineDash([]);

      for (const h of getHandlePositions(state.rect)) {
        ctx.fillStyle = "#ffffff";
        ctx.strokeStyle = "#0a6e63";
        ctx.lineWidth = 2;
        ctx.fillRect(h.x - 4.5, h.y - 4.5, 9, 9);
        ctx.strokeRect(h.x - 4.5, h.y - 4.5, 9, 9);
      }
      ctx.restore();
    }

    const pct = Math.round(state.scale * 100);
    hud.textContent =
      `${state.filename} · Seite ${state.page + 1}/${state.pages} · Zoom ${pct}%` +
      (state.isPdf ? " · Vektor-PDF" : "");

    renderPreview();
    updateRectInfo();
  }

  function renderPreview() {
    const pw = previewCanvas.width;
    const ph = previewCanvas.height;
    pctx.clearRect(0, 0, pw, ph);
    pctx.fillStyle = "#edf3f2";
    pctx.fillRect(0, 0, pw, ph);

    if (!state.baseImg || !hasValidRect()) return;
    const [l, t, r, b] = state.rect;
    const scaleX = state.baseImg.naturalWidth / state.pageW;
    const scaleY = state.baseImg.naturalHeight / state.pageH;
    const sx = l * scaleX;
    const sy = t * scaleY;
    const sw = Math.max(1, (r - l) * scaleX);
    const sh = Math.max(1, (b - t) * scaleY);

    const fit = Math.min((pw - 8) / sw, (ph - 8) / sh);
    const dw = sw * fit;
    const dh = sh * fit;
    const dx = (pw - dw) / 2;
    const dy = (ph - dh) / 2;
    pctx.drawImage(state.baseImg, sx, sy, sw, sh, dx, dy, dw, dh);
  }

  function updateRectInfo() {
    const el = document.getElementById("snip-rect-info");
    if (!state.sourceId) {
      el.textContent = "Noch keine PDF oder Bilddatei geladen.";
      setBusy(false);
      return;
    }
    if (!hasValidRect()) {
      el.textContent = "Ziehe mit der Maus einen Rahmen auf der Seite (oder klicke »Ganze Seite«).";
      setBusy(false);
      return;
    }
    const [l, t, r, b] = state.rect;
    const unit = state.isPdf ? "pt" : "px";
    el.textContent =
      `Ausschnitt: (${Math.round(l)}, ${Math.round(t)}) → (${Math.round(r)}, ${Math.round(b)}) · ` +
      `${Math.round(r - l)} × ${Math.round(b - t)} ${unit}`;
    setBusy(false);
  }

  async function loadPage(pageIdx, initialRect) {
    if (!state.sourceId) return;
    const clampedPage = clamp(pageIdx, 0, Math.max(0, state.pages - 1));
    const info = await window.RT.api(
      `/lst/api/source/${encodeURIComponent(state.sourceId)}/info/?page=${clampedPage}`
    );
    state.page = info.page;
    state.pages = info.pages;
    state.pageW = info.page_size[0];
    state.pageH = info.page_size[1];
    state.isPdf = !!info.is_pdf;
    state.filename = info.filename;
    state.detailImg = null;
    state.detailBox = null;

    document.getElementById("snip-filename").textContent = info.filename;
    const pc = document.getElementById("snip-page-controls");
    pc.style.display = state.pages > 1 ? "flex" : "none";
    document.getElementById("snip-page-input").value = String(state.page + 1);
    document.getElementById("snip-page-input").max = String(state.pages);
    document.getElementById("snip-page-total").textContent = `/ ${state.pages}`;

    const imgUrl = `/lst/api/source/${encodeURIComponent(state.sourceId)}/page/${state.page}/?max_side=1800`;
    await new Promise((resolve, reject) => {
      const img = new Image();
      img.onload = () => {
        state.baseImg = img;
        resolve();
      };
      img.onerror = () => reject(new Error("Seite konnte nicht gerendert werden."));
      img.src = imgUrl;
    });

    dropzone.classList.add("hidden");
    if (Array.isArray(initialRect) && initialRect.length === 4) {
      state.rect = [
        clamp(Number(initialRect[0]), 0, state.pageW),
        clamp(Number(initialRect[1]), 0, state.pageH),
        clamp(Number(initialRect[2]), 0, state.pageW),
        clamp(Number(initialRect[3]), 0, state.pageH),
      ];
    } else {
      // Default to comfortable centered selection or full page if small image
      if (state.isPdf) {
        state.rect = [state.pageW * 0.15, state.pageH * 0.15, state.pageW * 0.85, state.pageH * 0.85];
      } else {
        state.rect = [0, 0, state.pageW, state.pageH];
      }
    }
    fitToViewport();
    setBusy(false);
  }

  async function uploadFile(file) {
    if (!file) return;
    hud.textContent = `Lade ${file.name}…`;
    const form = new FormData();
    form.append("file", file);
    const res = await window.RT.api("/lst/api/upload/", { method: "POST", body: form });
    state.sourceId = res.source_id;
    state.pages = res.pages;
    state.isPdf = res.is_pdf;
    state.filename = res.filename;

    // Suggest clean source group from filename if empty
    const groupInput = document.getElementById("snip-group");
    if (groupInput && !groupInput.value.trim()) {
      const stem = (res.filename || "quelle").replace(/\.[^.]+$/, "").toLowerCase().replace(/[^a-z0-9_-]+/g, "-").replace(/^-|-$/g, "");
      groupInput.value = stem || "quelle";
    }
    await loadPage(0);
    window.RT.toast(`✓ ${res.filename} geladen (${res.pages} Seite${res.pages === 1 ? "" : "n"}).`);
  }

  async function loadExistingExample(exId) {
    const detail = await window.RT.api(`/lst/api/examples/${encodeURIComponent(exId)}/`);
    state.exampleDetail = detail;
    state.exampleId = detail.row.id;

    const banner = document.getElementById("snip-context-banner");
    banner.style.display = "flex";
    const imgInfo = (detail.images_info || [])[state.imageIndex] || (detail.images_info || [])[0];
    document.getElementById("snip-context-text").innerHTML =
      `<strong>Beispiel bearbeiten:</strong> <span class="rt-mono">${window.RT.esc(detail.row.id)}</span>` +
      ` · Aufgabe <strong>${window.RT.esc(detail.row.target.task)}</strong>` +
      ` · Bild #${(imgInfo ? imgInfo.index : 0) + 1}`;
    document.getElementById("snip-open-ls-link").href = detail.ls_url || "/projects/";
    document.getElementById("snip-reset-full-btn").style.display = imgInfo && imgInfo.has_original ? "inline-flex" : "none";

    document.getElementById("snip-task").value = detail.row.target.task || "plan";
    document.getElementById("snip-group").value = detail.row.group || "";
    document.getElementById("snip-split").value = detail.row.split || "train";
    if (detail.row.question) {
      document.getElementById("snip-question").value = detail.row.question;
    }
    toggleQuestionField();

    document.getElementById("snip-actions-new").style.display = "none";
    document.getElementById("snip-actions-existing").style.display = "flex";

    if (imgInfo && imgInfo.source_id) {
      state.sourceId = imgInfo.source_id;
      await loadPage(imgInfo.original_page || 0, imgInfo.original_rect || null);
    }
  }

  function toggleQuestionField() {
    const task = document.getElementById("snip-task").value;
    document.getElementById("snip-question-wrap").style.display = task === "qa" ? "flex" : "none";
  }

  function setTool(tool) {
    state.tool = tool;
    document.getElementById("snip-tool-crop").classList.toggle("rt-btn-primary", tool === "crop");
    document.getElementById("snip-tool-pan").classList.toggle("rt-btn-primary", tool === "pan");
    canvas.style.cursor = tool === "pan" ? "grab" : "crosshair";
  }

  async function submitSnip(mode, openAfter) {
    if (!state.sourceId || !hasValidRect()) return;
    setBusy(true);
    try {
      const payload = {
        source_id: state.sourceId,
        page: state.page,
        rect: state.rect.map((v) => Number(v.toFixed(3))),
        mode: mode,
        example_id:
          mode === "new"
            ? (document.getElementById("snip-example-id").value.trim() || null)
            : state.exampleId,
        image_index: state.imageIndex,
        task: document.getElementById("snip-task").value,
        group: document.getElementById("snip-group").value.trim() || null,
        split: document.getElementById("snip-split").value,
        question: document.getElementById("snip-question").value.trim(),
      };
      const res = await window.RT.api("/lst/api/snip/", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      if (mode === "new") {
        // Clear explicit ID so next snip auto-increments
        document.getElementById("snip-example-id").value = "";
        state.savedItems.unshift({ id: res.row.id, ls_url: res.ls_url, task: res.row.target.task });
        renderSavedItems();
      }
      window.RT.toast(`✓ Gespeichert: ${res.row.id}`);
      if (openAfter && res.ls_url) {
        window.location.href = res.ls_url;
        return;
      }
      // Refresh topbar count
      const st = await window.RT.api("/lst/api/state/");
      window.RT.updateTopbar(st);
    } catch (e) {
      window.RT.toast(e.message, true);
    } finally {
      setBusy(false);
    }
  }

  function renderSavedItems() {
    const wrap = document.getElementById("snip-saved-wrap");
    const list = document.getElementById("snip-saved-list");
    if (!state.savedItems.length) {
      wrap.style.display = "none";
      return;
    }
    wrap.style.display = "block";
    list.innerHTML = state.savedItems
      .map(
        (it) => `
      <div class="snip-saved-item">
        <span class="rt-mono"><strong>${window.RT.esc(it.id)}</strong> (${window.RT.esc(it.task)})</span>
        <a class="rt-btn rt-btn-sm rt-btn-primary" href="${window.RT.esc(it.ls_url)}">Label Studio ↗</a>
      </div>`
      )
      .join("");
  }

  // Pointer interactions on canvas
  function getLocalPos(ev) {
    const box = canvas.getBoundingClientRect();
    return [ev.clientX - box.left, ev.clientY - box.top];
  }

  canvas.addEventListener("pointerdown", (ev) => {
    if (!state.baseImg) return;
    canvas.setPointerCapture(ev.pointerId);
    const [sx, sy] = getLocalPos(ev);

    // Middle/right button or pan mode or Space held -> pan
    if (ev.button === 1 || ev.button === 2 || state.tool === "pan" || state.spaceHeld) {
      state.drag = {
        type: "pan",
        startSx: sx,
        startSy: sy,
        origOffX: state.offsetX,
        origOffY: state.offsetY,
      };
      canvas.style.cursor = "grabbing";
      return;
    }

    const hit = hitTest(sx, sy);
    const [px, py] = screenToPage(sx, sy);
    if (hit) {
      state.drag = {
        type: hit.id,
        startPx: px,
        startPy: py,
        origRect: [...state.rect],
      };
    } else {
      const cx = clamp(px, 0, state.pageW);
      const cy = clamp(py, 0, state.pageH);
      state.rect = [cx, cy, cx, cy];
      state.drag = { type: "draw", startPx: cx, startPy: cy };
      render();
    }
  });

  canvas.addEventListener("pointermove", (ev) => {
    if (!state.baseImg) return;
    const [sx, sy] = getLocalPos(ev);

    if (!state.drag) {
      if (state.tool === "pan" || state.spaceHeld) {
        canvas.style.cursor = "grab";
        return;
      }
      const hit = hitTest(sx, sy);
      canvas.style.cursor = hit ? hit.cursor : "crosshair";
      return;
    }

    if (state.drag.type === "pan") {
      state.offsetX = state.drag.origOffX + (sx - state.drag.startSx);
      state.offsetY = state.drag.origOffY + (sy - state.drag.startSy);
      render();
      return;
    }

    const [pxRaw, pyRaw] = screenToPage(sx, sy);
    const px = clamp(pxRaw, 0, state.pageW);
    const py = clamp(pyRaw, 0, state.pageH);

    if (state.drag.type === "draw") {
      state.rect = [
        Math.min(state.drag.startPx, px),
        Math.min(state.drag.startPy, py),
        Math.max(state.drag.startPx, px),
        Math.max(state.drag.startPy, py),
      ];
      render();
      return;
    }

    let [l, t, r, b] = state.drag.origRect;
    const dx = px - state.drag.startPx;
    const dy = py - state.drag.startPy;

    if (state.drag.type === "move") {
      const w = r - l;
      const h = b - t;
      l = clamp(l + dx, 0, state.pageW - w);
      t = clamp(t + dy, 0, state.pageH - h);
      r = l + w;
      b = t + h;
    } else {
      if (state.drag.type.includes("w")) l = clamp(l + dx, 0, r - 6);
      if (state.drag.type.includes("e")) r = clamp(r + dx, l + 6, state.pageW);
      if (state.drag.type.includes("n")) t = clamp(t + dy, 0, b - 6);
      if (state.drag.type.includes("s")) b = clamp(b + dy, t + 6, state.pageH);
    }
    state.rect = [l, t, r, b];
    render();
  });

  canvas.addEventListener("pointerup", () => {
    if (!state.drag) return;
    const wasPan = state.drag.type === "pan";
    state.drag = null;
    canvas.style.cursor = state.tool === "pan" ? "grab" : "crosshair";
    if (wasPan) schedulePdfDetail();
    render();
  });

  canvas.addEventListener("contextmenu", (ev) => ev.preventDefault());

  viewport.addEventListener(
    "wheel",
    (ev) => {
      if (!state.baseImg) return;
      ev.preventDefault();
      const [sx, sy] = getLocalPos(ev);
      const factor = ev.deltaY < 0 ? 1.2 : 1 / 1.2;
      zoomAt(factor, sx, sy);
    },
    { passive: false }
  );

  // Drag & Drop upload
  function wireDrop(el) {
    el.addEventListener("dragover", (ev) => {
      ev.preventDefault();
      dropzone.classList.add("dragover");
    });
    el.addEventListener("dragleave", () => {
      dropzone.classList.remove("dragover");
    });
    el.addEventListener("drop", async (ev) => {
      ev.preventDefault();
      dropzone.classList.remove("dragover");
      const file = ev.dataTransfer?.files?.[0];
      if (file) {
        try {
          await uploadFile(file);
        } catch (e) {
          window.RT.toast(e.message, true);
        }
      }
    });
  }
  wireDrop(viewport);

  // Controls wiring
  document.getElementById("snip-upload-btn").addEventListener("click", () => fileInput.click());
  document.getElementById("snip-drop-btn").addEventListener("click", (ev) => {
    ev.stopPropagation();
    fileInput.click();
  });
  dropzone.addEventListener("click", () => fileInput.click());
  fileInput.addEventListener("change", async () => {
    const file = fileInput.files?.[0];
    if (!file) return;
    try {
      await uploadFile(file);
    } catch (e) {
      window.RT.toast(e.message, true);
    } finally {
      fileInput.value = "";
    }
  });

  document.getElementById("snip-prev-page").addEventListener("click", () => loadPage(state.page - 1));
  document.getElementById("snip-next-page").addEventListener("click", () => loadPage(state.page + 1));
  document.getElementById("snip-page-input").addEventListener("change", (ev) => {
    const p = parseInt(ev.target.value, 10);
    if (!Number.isNaN(p)) loadPage(p - 1);
  });

  document.getElementById("snip-tool-crop").addEventListener("click", () => setTool("crop"));
  document.getElementById("snip-tool-pan").addEventListener("click", () => setTool("pan"));
  document.getElementById("snip-zoom-in").addEventListener("click", () =>
    zoomAt(1.3, viewport.clientWidth / 2, viewport.clientHeight / 2)
  );
  document.getElementById("snip-zoom-out").addEventListener("click", () =>
    zoomAt(1 / 1.3, viewport.clientWidth / 2, viewport.clientHeight / 2)
  );
  document.getElementById("snip-zoom-fit").addEventListener("click", () => fitToViewport());
  document.getElementById("snip-select-all").addEventListener("click", () => {
    if (!state.pageW) return;
    state.rect = [0, 0, state.pageW, state.pageH];
    render();
  });

  document.getElementById("snip-task").addEventListener("change", toggleQuestionField);

  document.getElementById("snip-save-open-btn").addEventListener("click", () => submitSnip("new", true));
  document.getElementById("snip-save-stay-btn").addEventListener("click", () => submitSnip("new", false));
  document.getElementById("snip-replace-btn").addEventListener("click", () => submitSnip("replace", true));
  document.getElementById("snip-add-image-btn").addEventListener("click", () => submitSnip("add_image", true));
  document.getElementById("snip-save-as-new-btn").addEventListener("click", () => submitSnip("new", false));

  document.getElementById("snip-reset-full-btn").addEventListener("click", async () => {
    if (!state.exampleId) return;
    try {
      const res = await window.RT.api(`/lst/api/examples/${encodeURIComponent(state.exampleId)}/reset-full-page/`, {
        method: "POST",
        body: JSON.stringify({ image_index: state.imageIndex }),
      });
      window.RT.toast("✓ Ganze Original-Seite wiederhergestellt.");
      if (res.ls_url) window.location.href = res.ls_url;
    } catch (e) {
      window.RT.toast(e.message, true);
    }
  });

  window.addEventListener("keydown", (ev) => {
    if (["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)) return;
    if (ev.code === "Space") {
      state.spaceHeld = true;
      canvas.style.cursor = "grab";
    } else if (ev.key === "c" || ev.key === "C") {
      setTool("crop");
    } else if (ev.key === "h" || ev.key === "H") {
      setTool("pan");
    } else if (ev.key === "+" || ev.key === "=") {
      zoomAt(1.25, viewport.clientWidth / 2, viewport.clientHeight / 2);
    } else if (ev.key === "-") {
      zoomAt(1 / 1.25, viewport.clientWidth / 2, viewport.clientHeight / 2);
    } else if (ev.key === "0") {
      fitToViewport();
    }
  });

  window.addEventListener("keyup", (ev) => {
    if (ev.code === "Space") {
      state.spaceHeld = false;
      canvas.style.cursor = state.tool === "pan" ? "grab" : "crosshair";
    }
  });

  window.addEventListener("resize", resizeCanvas);

  async function init() {
    resizeCanvas();
    try {
      const st = await window.RT.api("/lst/api/state/");
      window.RT.updateTopbar(st);
      if (state.exampleId) {
        await loadExistingExample(state.exampleId);
      } else if (initialMode === "add_image" && state.exampleId) {
        await loadExistingExample(state.exampleId);
      }
    } catch (e) {
      window.RT.toast(e.message, true);
    }
  }

  init();
})();
