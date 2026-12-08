"use strict";
(() => {
  const T = window.OCRIFY.token;
  const $ = (id) => document.getElementById(id);
  const ENGINE_NAMES = { llama: "Granite Docling V2 500M · llama.cpp", vlm: "Granite Docling V2 500M · PyTorch", fast: "Fast engine" };
  const OUT_LABELS = { full: "Printable PDF", summary: "Summary PDF", md: "Markdown", html: "HTML", json: "Docling JSON" };
  const BOOL_FIELDS = ["make_full", "make_summary", "export_md", "export_html", "export_json", "include_images",
    "include_tables", "toc", "justify", "keep_page_breaks", "grayscale_images", "vlm_fine_route", "force_ocr",
    "free_memory"];
  const VALUE_FIELDS = ["font_size", "font_style", "columns", "margins", "title", "vlm_dtype", "threads", "table_mode",
    "llama_device", "llama_quant"];

  const state = { info: null, upload: null, jobId: null, pollTimer: null, previewKind: null, lastRenderable: null };

  // ---------------------------------------------------------------- helpers
  async function api(path, { method = "GET", body } = {}) {
    const res = await fetch(path, {
      method,
      headers: { "X-OCRify-Token": T, ...(body ? { "Content-Type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
    let data = {};
    try { data = await res.json(); } catch (_) { /* empty */ }
    if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
    return data;
  }
  function toast(msg, ms = 3500) {
    const t = $("toast");
    t.textContent = msg; t.hidden = false;
    clearTimeout(toast._t); toast._t = setTimeout(() => (t.hidden = true), ms);
  }
  const fmtSize = (b) => b > 1e6 ? `${(b / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(b / 1e3))} KB`;
  function fmtTime(s) {
    if (s == null) return "";
    s = Math.round(s);
    if (s < 60) return `${s}s`;
    const m = Math.floor(s / 60), r = s % 60;
    if (m < 60) return `${m}m ${String(r).padStart(2, "0")}s`;
    return `${Math.floor(m / 60)}h ${String(m % 60).padStart(2, "0")}m`;
  }
  const fileUrl = (id, kind, download) => `/api/jobs/${id}/file/${kind}?t=${encodeURIComponent(T)}${download ? "&download=1" : ""}`;
  const el = (tag, attrs = {}, text) => {
    const e = document.createElement(tag);
    Object.entries(attrs).forEach(([k, v]) => (k === "class" ? (e.className = v) : e.setAttribute(k, v)));
    if (text != null) e.textContent = text;
    return e;
  };

  // ---------------------------------------------------------------- options
  function collectOptions() {
    const o = {};
    o.engine = document.querySelector("input[name=engine]:checked").value;
    BOOL_FIELDS.forEach((f) => (o[f] = $(f).checked));
    VALUE_FIELDS.forEach((f) => (o[f] = $(f).value));
    o.summary_ratio = Number($("summary_ratio").value) / 100;
    const range = document.querySelector("input[name=pagemode]:checked").value === "range";
    o.page_from = range ? Number($("pageFrom").value) || null : null;
    o.page_to = range ? Number($("pageTo").value) || null : null;
    return o;
  }
  function applyOptions(o) {
    if (!o) return;
    if (o.engine) document.querySelector(`input[name=engine][value=${o.engine}]`).checked = true;
    BOOL_FIELDS.forEach((f) => { if (typeof o[f] === "boolean") $(f).checked = o[f]; });
    VALUE_FIELDS.forEach((f) => {
      if (o[f] == null || f === "title") return;
      const v = String(o[f]);
      const node = $(f);
      if (node.tagName === "SELECT" && ![...node.options].some((x) => x.value === v)) return;
      node.value = v;
    });
    if (o.summary_ratio) $("summary_ratio").value = Math.round(o.summary_ratio * 100);
    syncControls();
  }
  function syncControls() {
    const range = document.querySelector("input[name=pagemode]:checked").value === "range";
    $("rangeBox").classList.toggle("disabled", !range);
    $("ratioRow").classList.toggle("disabled", !$("make_summary").checked);
    $("ratioLabel").textContent = `keep ≈${$("summary_ratio").value}%`;
    $("convertBtn").disabled = !state.upload || !($("make_full").checked || $("make_summary").checked);
    const engine = document.querySelector("input[name=engine]:checked").value;
    $("llamaOpts").hidden = engine !== "llama";
  }

  // ---------------------------------------------------------------- info / models
  async function loadInfo(applyLast) {
    try {
      state.info = await api("/api/info");
    } catch (e) { toast(e.message); return; }
    const info = state.info;
    $("outputDir").value = info.output_dir;
    $("threads").placeholder = `0 = all (${info.cpu_threads})`;
    if (applyLast) applyOptions({ ...info.defaults, ...info.last_options });
    const vlm = info.models.vlm.state;
    const ll = info.models.llama;
    const chip = $("modelChip");
    chip.className = "chip " + (ll.ready ? "ok" : "");
    chip.textContent = ll.ready ? "llama.cpp: ready" : !ll.server ? "llama.cpp: not installed" : "llama.cpp: model missing";
    $("modelText").textContent =
      `llama.cpp: ${!ll.server ? "llama-server not found (it ships in the Windows build)" : ll.ready ? `ready (${ll.quants.map((q) => q === "q8" ? "8-bit" : "4-bit").join(" + ")} model)` : "model files missing"}. ` +
      `PyTorch 500M: ${vlm === "missing" ? "downloads on first use (≈1.1 GB)" : vlm === "ready" ? "ready for offline use" : "downloaded"}. ` +
      `Fast engine: ${info.models.fast.state === "ready" ? "ready for offline use" : "downloads on first use (≈450 MB)"}.`;
    if (ll.ready && ll.quants.length === 1) $("llama_quant").value = ll.quants[0];
    const llamaRadio = document.querySelector("input[name=engine][value=llama]");
    if (!ll.ready && llamaRadio.checked) {
      document.querySelector("input[name=engine][value=vlm]").checked = true;  // llama.cpp unavailable here
      syncControls();
    }
  }

  // ---------------------------------------------------------------- upload
  function showFile(u) {
    document.querySelector(".drop-empty").hidden = !!u;
    document.querySelector(".drop-file").hidden = !u;
    document.querySelector(".drop-progress").hidden = true;
    if (!u) return;
    $("fileIcon").textContent = u.kind === "pdf" ? "PDF" : "IMG";
    $("fileName").textContent = u.filename;
    $("fileInfo").textContent = `${u.pages} page${u.pages === 1 ? "" : "s"} · ${fmtSize(u.size)}`;
    $("pageFrom").max = $("pageTo").max = u.pages;
    $("pageFrom").value = 1; $("pageTo").value = u.pages;
    $("pageOf").textContent = `of ${u.pages}`;
    if (!$("title").dataset.touched) $("title").value = "";
  }
  function uploadFile(file) {
    if (!file) return;
    document.querySelector(".drop-empty").hidden = true;
    document.querySelector(".drop-file").hidden = true;
    document.querySelector(".drop-progress").hidden = false;
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/upload");
    xhr.setRequestHeader("X-OCRify-Token", T);
    xhr.upload.onprogress = (e) => { if (e.lengthComputable) $("uploadBar").style.width = `${(100 * e.loaded) / e.total}%`; };
    xhr.onload = () => {
      let data = {};
      try { data = JSON.parse(xhr.responseText); } catch (_) { /* empty */ }
      if (xhr.status !== 200) { toast(data.error || "Upload failed"); showFile(state.upload); return; }
      state.upload = data;
      showFile(data);
      syncControls();
    };
    xhr.onerror = () => { toast("Upload failed"); showFile(state.upload); };
    const fd = new FormData();
    fd.append("file", file);
    xhr.send(fd);
  }

  // ---------------------------------------------------------------- jobs
  async function startConvert() {
    if (!state.upload) return;
    const o = collectOptions();
    if (o.engine !== "fast" && state.upload.pages > 20 && !o.page_from) {
      const ok = confirm(`This file has ${state.upload.pages} pages. The 500M model can take a while per dense page on a small PC. ` +
        "Continue with all pages? (Tip: try a page range first to see the speed, or use the Fast engine for long documents.)");
      if (!ok) return;
    }
    try {
      const { job } = await api("/api/jobs", { method: "POST", body: { upload_id: state.upload.upload_id, options: o } });
      showJob(job.id);
    } catch (e) { toast(e.message); }
  }
  async function rerender() {
    if (!state.lastRenderable) return;
    try {
      const { job } = await api(`/api/jobs/${state.lastRenderable}/rerender`, { method: "POST", body: { options: collectOptions() } });
      showJob(job.id);
    } catch (e) { toast(e.message); }
  }
  function showJob(id) {
    state.jobId = id;
    state.previewKind = null;
    clearTimeout(state.pollTimer);
    poll();
  }
  async function poll() {
    if (!state.jobId) return;
    let job;
    try { ({ job } = await api(`/api/jobs/${state.jobId}`)); } catch (e) {
      state.pollTimer = setTimeout(poll, 2000); return;
    }
    renderJob(job);
    if (job.state === "queued" || job.state === "running") {
      state.pollTimer = setTimeout(poll, 1000);
    } else {
      loadHistory();
      if (job.kind === "download") loadInfo(false);
    }
  }
  function renderJob(job) {
    $("empty").hidden = true;
    $("jobCard").hidden = false;
    const active = job.state === "queued" || job.state === "running";
    $("jobTitle").textContent = job.title || job.filename;
    const sub = [];
    if (job.kind === "convert") sub.push(ENGINE_NAMES[job.engine] || job.engine);
    if (job.kind === "render") sub.push("Re-layout (no model run)");
    if (job.kind === "download") sub.push("Model download");
    if (job.pages_total) sub.push(`${job.pages_total} page${job.pages_total === 1 ? "" : "s"}`);
    sub.push({ queued: "Waiting", running: "Working", done: "Finished", error: "Failed", cancelled: "Cancelled" }[job.state]);
    $("jobSub").textContent = sub.join(" · ");
    $("cancelBtn").hidden = !active || job.kind === "download";

    const bar = $("progBar");
    const indet = job.state === "running" && job.kind !== "render" && job.pages_done === 0;
    bar.parentElement.classList.toggle("indeterminate", indet);
    bar.style.width = `${Math.round((job.state === "done" ? 1 : job.progress) * 100)}%`;
    let msg = job.message || "";
    if (job.state === "running" && job.pages_total && job.pages_done) msg += ` (${job.pages_done}/${job.pages_total})`;
    $("jobMsg").textContent = msg;
    const times = [];
    if (job.elapsed) times.push(`elapsed ${fmtTime(job.elapsed)}`);
    if (active && job.eta != null) times.push(`≈${fmtTime(job.eta)} left`);
    if (job.speed) times.push(job.speed);
    $("jobTime").textContent = times.join(" · ");

    $("warnBox").hidden = !job.warnings.length;
    $("warnBox").textContent = job.warnings.join("\n");
    $("errBox").hidden = !job.error;
    $("errBox").textContent = job.error;
    const logText = (job.log || []).join("\n");
    if ($("jobLog").textContent !== logText) {
      $("jobLog").textContent = logText;
      $("jobLog").scrollTop = $("jobLog").scrollHeight;
    }

    // outputs
    const kinds = ["full", "summary", "md", "html", "json"].filter((k) => k in (job.outputs || {}));
    $("outBox").hidden = job.state !== "done" || !kinds.length;
    const buttons = $("outButtons");
    buttons.replaceChildren();
    if (job.state === "done" && kinds.length) {
      kinds.forEach((k) => {
        const a = el("a", { class: `btn ${k === "full" || (k === "summary" && !kinds.includes("full")) ? "primary" : "ghost"} small`,
          href: fileUrl(job.id, k, true), download: job.outputs[k] }, `⤓ ${OUT_LABELS[k] || k}`);
        if (job.out_pages && job.out_pages[k]) a.title = `${job.out_pages[k]} A4 pages`;
        buttons.append(a);
      });
      ["full", "summary"].filter((k) => kinds.includes(k)).forEach((k) => {
        const b = el("button", { class: "btn ghost small", type: "button" }, k === "full" ? "Print" : "Print summary");
        b.onclick = () => window.open(fileUrl(job.id, k, false), "_blank");
        buttons.append(b);
      });
      const f = el("button", { class: "btn ghost small", type: "button", title: job.out_dir }, "Open folder");
      f.onclick = () => api("/api/open-folder", { method: "POST", body: { job_id: job.id } })
        .then((r) => !r.ok && toast(`Saved in ${r.path}`)).catch((e) => toast(e.message));
      buttons.append(f);
    }
    if (job.can_rerender && job.state === "done") state.lastRenderable = job.id;
    $("rerenderBtn").hidden = !state.lastRenderable;

    // preview
    const pdfKinds = ["full", "summary"].filter((k) => kinds.includes(k));
    $("previewCard").hidden = job.state !== "done" || !pdfKinds.length;
    if (job.state === "done" && pdfKinds.length) {
      if (!pdfKinds.includes(state.previewKind)) state.previewKind = pdfKinds[0];
      const tabs = $("previewTabs");
      tabs.replaceChildren(...pdfKinds.map((k) => {
        const b = el("button", { type: "button", class: k === state.previewKind ? "active" : "" },
          `${k === "full" ? "Printable" : "Summary"} · ${job.out_pages[k] || "?"} pages`);
        b.onclick = () => { state.previewKind = k; renderJob(job); };
        return b;
      }));
      const src = fileUrl(job.id, state.previewKind, false) + `&v=${job.id}#view=FitH`;
      if ($("previewFrame").dataset.src !== src) {
        $("previewFrame").dataset.src = src;
        $("previewFrame").src = src;
      }
    }
    document.querySelectorAll("#historyList li").forEach((li) => li.classList.toggle("active", li.dataset.id === job.id));
  }
  async function loadHistory() {
    let jobs = [];
    try { ({ jobs } = await api("/api/jobs")); } catch (_) { return; }
    $("historyBox").hidden = jobs.length < 2;
    $("historyList").replaceChildren(...jobs.map((j) => {
      const li = el("li");
      li.dataset.id = j.id;
      li.append(el("span", {}, `${j.title || j.filename}${j.kind === "render" ? " (re-layout)" : ""}`),
        el("span", { class: `state ${j.state}` }, `${j.state}${j.elapsed ? " · " + fmtTime(j.elapsed) : ""}`));
      li.onclick = () => showJob(j.id);
      if (j.id === state.jobId) li.classList.add("active");
      return li;
    }));
    const renderable = jobs.find((j) => j.can_rerender && j.state === "done");
    if (renderable && !state.lastRenderable) state.lastRenderable = renderable.id;
  }

  // ---------------------------------------------------------------- wiring
  const drop = $("drop");
  drop.addEventListener("click", (e) => { if (!e.target.closest("button")) $("fileInput").click(); });
  drop.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("fileInput").click(); } });
  $("changeFile").addEventListener("click", () => $("fileInput").click());
  $("fileInput").addEventListener("change", (e) => { uploadFile(e.target.files[0]); e.target.value = ""; });
  ["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
  drop.addEventListener("drop", (e) => uploadFile(e.dataTransfer.files[0]));
  document.addEventListener("dragover", (e) => e.preventDefault());
  document.addEventListener("drop", (e) => { e.preventDefault(); if (!e.target.closest("#drop")) uploadFile(e.dataTransfer.files[0]); });

  document.querySelectorAll("input, select").forEach((n) => n.addEventListener("change", syncControls));
  $("summary_ratio").addEventListener("input", syncControls);
  $("title").addEventListener("input", () => ($("title").dataset.touched = "1"));
  $("convertBtn").addEventListener("click", startConvert);
  $("rerenderBtn").addEventListener("click", rerender);
  $("cancelBtn").addEventListener("click", () => state.jobId &&
    api(`/api/jobs/${state.jobId}/cancel`, { method: "POST" }).then(() => toast("Stopping after the current page…")));
  $("saveDir").addEventListener("click", () => api("/api/prefs", { method: "POST", body: { output_dir: $("outputDir").value } })
    .then((r) => toast(`Results will be saved in ${r.output_dir}`)).catch((e) => toast(e.message)));
  const download = (engines) => api("/api/models/download", { method: "POST", body: { engines } })
    .then(({ job }) => showJob(job.id)).catch((e) => toast(e.message));
  $("dlVlm").addEventListener("click", () => download(["vlm"]));
  $("dlLlama").addEventListener("click", () => download(["llama"]));
  $("freeNow").addEventListener("click", () => api("/api/free-memory", { method: "POST" })
    .then(() => { toast("Model memory freed"); pollStatus(); }).catch((e) => toast(e.message)));
  $("dlFast").addEventListener("click", () => download(["fast"]));
  $("quitBtn").addEventListener("click", async () => {
    if (!confirm("Quit OCR-ify? Any running conversion will stop.")) return;
    try { await api("/api/shutdown", { method: "POST" }); } catch (_) { /* server is gone */ }
    document.body.innerHTML = '<div class="empty"><h2>OCR-ify has stopped.</h2><p class="muted">You can close this window.</p></div>';
    setTimeout(() => window.close(), 500);
  });

  // ---------------------------------------------------------------- GPU + memory
  async function loadDevices() {
    try {
      const { devices, server } = await api("/api/llama/devices");
      const gpus = devices.filter((d) => d.gpu);
      if (!server) $("gpuInfo").textContent = "llama.cpp isn't installed here (it ships in the Windows build).";
      else if (gpus.length) $("gpuInfo").textContent = `GPU found: ${gpus.map((d) => `${d.description} (${d.name}, ${Math.round(d.total_mb / 1024 * 10) / 10} GB shared)`).join(", ")}`;
      else $("gpuInfo").textContent = "No Vulkan GPU found — llama.cpp will run on the CPU. Updating the Intel graphics driver usually fixes this.";
    } catch (_) { $("gpuInfo").textContent = ""; }
  }
  async function pollStatus() {
    try {
      const st = await api("/api/status");
      const m = st.memory;
      $("memChip").textContent = `RAM ${m.total.toLocaleString()} MB`;
      $("memChip").title = `OCR-ify: ${m.app.toLocaleString()} MB` + (m.llama ? ` · llama-server: ${m.llama.toLocaleString()} MB` : "") +
        (st.loaded ? " · model loaded" : " · no model loaded");
      $("memText").textContent = st.loaded ? `Model loaded (${m.total.toLocaleString()} MB in use)` : `No model loaded (${m.total.toLocaleString()} MB in use)`;
    } catch (_) { /* server busy or gone */ }
  }
  setInterval(pollStatus, 3000);
  pollStatus();
  loadDevices();

  loadInfo(true).then(loadHistory).then(() => {
    // resume a running job after a page reload
    api("/api/jobs").then(({ jobs }) => {
      const active = jobs.find((j) => j.state === "running" || j.state === "queued");
      if (active) showJob(active.id);
    }).catch(() => {});
  });
  syncControls();
})();
