const savedMode = localStorage.getItem("sayad_mode");
const savedApiKey = localStorage.getItem("sayad_api_key") || "";
const state = {
  items: [],
  mode: savedMode === "ai" && savedApiKey ? "ai" : "local",
  provider: localStorage.getItem("sayad_provider") || "gemini",
  apiKey: savedApiKey,
  model: localStorage.getItem("sayad_model") || "",
  baseUrl: localStorage.getItem("sayad_base_url") || "",
  search: "",
  filter: "all", // all | pending | registered | review
  previewModeById: {}, // id -> 'zoom' | 'full'
  health: null,
};

const els = {
  statusPills: document.getElementById("statusPills"),
  segBtns: Array.from(document.querySelectorAll(".seg-btn")),
  toggleSettingsBtn: document.getElementById("toggleSettingsBtn"),
  aiSettings: document.getElementById("aiSettings"),
  providerSelect: document.getElementById("providerSelect"),
  apiKeyInput: document.getElementById("apiKeyInput"),
  modelInput: document.getElementById("modelInput"),
  baseUrlField: document.getElementById("baseUrlField"),
  baseUrlInput: document.getElementById("baseUrlInput"),
  dropzone: document.getElementById("dropzone"),
  fileInput: document.getElementById("fileInput"),
  progressWrap: document.getElementById("progressWrap"),
  progressText: document.getElementById("progressText"),
  progressFill: document.getElementById("progressFill"),
  searchInput: document.getElementById("searchInput"),
  filterBtns: Array.from(document.querySelectorAll(".filter-btn")),
  cntAll: document.getElementById("cntAll"),
  cntPending: document.getElementById("cntPending"),
  cntRegistered: document.getElementById("cntRegistered"),
  cntReview: document.getElementById("cntReview"),
  clearAllBtn: document.getElementById("clearAllBtn"),
  checksList: document.getElementById("checksList"),
  imageModal: document.getElementById("imageModal"),
  modalBackdrop: document.getElementById("modalBackdrop"),
  modalClose: document.getElementById("modalClose"),
  modalImg: document.getElementById("modalImg"),
  modalCaption: document.getElementById("modalCaption"),
  toast: document.getElementById("toast"),
};

let toastTimer = null;
function showToast(msg) {
  els.toast.textContent = msg;
  els.toast.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => els.toast.classList.add("hidden"), 2600);
}

function toPersianDigits(num) {
  return String(num).replace(/\d/g, (d) => "۰۱۲۳۴۵۶۷۸۹"[Number(d)]);
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function hasServerEnvKey() {
  if (!state.health) return false;
  return state.provider === "openai"
    ? state.health.env_openai_configured
    : state.health.env_gemini_configured;
}

function syncSettingsUI() {
  els.segBtns.forEach((b) => {
    b.classList.toggle("active", b.dataset.mode === state.mode);
  });
  els.providerSelect.value = state.provider;
  els.apiKeyInput.value = state.apiKey;
  els.modelInput.value = state.model;
  els.modelInput.placeholder = state.provider === "openai" ? "gpt-4o-mini" : "gemini-2.5-flash";
  els.baseUrlInput.value = state.baseUrl;
  els.baseUrlField.classList.toggle("hidden", state.provider !== "openai");
  if (state.mode === "ai" && !state.apiKey && !hasServerEnvKey()) {
    els.aiSettings.classList.remove("hidden");
  }
}

async function fetchHealth() {
  try {
    const res = await fetch("/api/health");
    state.health = await res.json();
    const pills = [];
    if (state.health.local_ocr_available) {
      pills.push('<span class="pill pill-ok">موتور آفلاین Vision + QR آماده</span>');
    } else {
      pills.push('<span class="pill pill-warn">موتور آفلاین یافت نشد</span>');
    }
    if (state.health.env_gemini_configured || state.health.env_openai_configured || state.apiKey) {
      pills.push('<span class="pill pill-ok">هوش مصنوعی آماده</span>');
    }
    els.statusPills.innerHTML = pills.join("");
  } catch {
    els.statusPills.innerHTML = '<span class="pill pill-warn">خطا در ارتباط با سرور</span>';
  }
}

async function fetchChecks() {
  const res = await fetch("/api/checks");
  const data = await res.json();
  state.items = data.items || [];
  renderChecks();
}

function needsReview(item) {
  const v = item.validations || {};
  return !(v.sayyad_id_valid && v.serial_valid && v.series_valid) || item.confidence !== "high";
}

function fieldStateClass(valid, confidence) {
  if (!valid || confidence === "low") return "field-error";
  if (confidence === "medium") return "field-warn";
  return "";
}

function renderFieldBadge(valid, value, confidence) {
  if (!value) return '<span class="badge badge-error">خالی</span>';
  if (!valid) return '<span class="badge badge-error">نامعتبر</span>';
  if (confidence === "low") return '<span class="badge badge-error">اطمینان پایین</span>';
  if (confidence === "medium") return '<span class="badge badge-warn">بازبینی شود</span>';
  return '<span class="badge badge-ok">معتبر</span>';
}

function renderConfidencePill(conf) {
  if (conf === "high") return '<span class="pill pill-ok">اطمینان: بالا</span>';
  if (conf === "medium") return '<span class="pill pill-warn">اطمینان: متوسط</span>';
  return '<span class="pill pill-danger">اطمینان: پایین</span>';
}

function fieldBox(item, key, label, validKey, placeholder) {
  const val = item[key] || "";
  const valid = Boolean(item.validations && item.validations[validKey]);
  const conf = item.confidence || "medium";
  const stateCls = fieldStateClass(valid, conf);
  return `
    <div class="extract-field ${stateCls}">
      <div class="extract-field-head">
        <label>${label}</label>
        ${renderFieldBadge(valid, val, conf)}
      </div>
      <div class="input-row">
        <input
          type="text"
          dir="ltr"
          data-id="${item.id}"
          data-field="${key}"
          value="${escapeHtml(val)}"
          placeholder="${placeholder}"
        />
        <button type="button" class="icon-btn copy-btn" data-copy="${escapeHtml(val)}" title="کپی سریع">کپی</button>
      </div>
    </div>
  `;
}

function drawZoomedHeader(canvas, imageUrl, headerBox) {
  if (!canvas || !imageUrl) return;
  const img = new Image();
  img.onload = () => {
    const iw = img.naturalWidth || img.width;
    const ih = img.naturalHeight || img.height;
    if (!iw || !ih) return;

    const box = headerBox && headerBox.w > 0 && headerBox.h > 0
      ? headerBox
      : { x: 0.02, y: 0.03, w: 0.56, h: 0.40 };

    const sx = Math.max(0, Math.floor(box.x * iw));
    const sy = Math.max(0, Math.floor(box.y * ih));
    const sw = Math.max(20, Math.min(iw - sx, Math.ceil(box.w * iw)));
    const sh = Math.max(20, Math.min(ih - sy, Math.ceil(box.h * ih)));

    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const targetW = 720 * dpr;
    const targetH = 284 * dpr;
    canvas.width = targetW;
    canvas.height = targetH;
    const ctx = canvas.getContext("2d");
    ctx.fillStyle = "#f8fafc";
    ctx.fillRect(0, 0, targetW, targetH);

    const scale = Math.min(targetW / sw, targetH / sh);
    const dw = sw * scale;
    const dh = sh * scale;
    const dx = (targetW - dw) / 2;
    const dy = (targetH - dh) / 2;
    ctx.drawImage(img, sx, sy, sw, sh, dx, dy, dw, dh);
  };
  img.src = imageUrl;
}

function renderChecks() {
  const totalCount = state.items.length;
  const pendingCount = state.items.filter((it) => (it.status || "pending") !== "registered").length;
  const registeredCount = state.items.filter((it) => it.status === "registered").length;
  const reviewCount = state.items.filter(needsReview).length;

  els.cntAll.textContent = toPersianDigits(totalCount);
  els.cntPending.textContent = toPersianDigits(pendingCount);
  els.cntRegistered.textContent = toPersianDigits(registeredCount);
  els.cntReview.textContent = toPersianDigits(reviewCount);

  els.filterBtns.forEach((b) => {
    b.classList.toggle("active", b.dataset.filter === state.filter);
  });

  const q = state.search.trim().toLowerCase();
  const filtered = state.items.filter((it) => {
    if (state.filter === "pending" && it.status === "registered") return false;
    if (state.filter === "registered" && it.status !== "registered") return false;
    if (state.filter === "review" && !needsReview(it)) return false;
    if (!q) return true;
    return [it.sayyad_id, it.serial, it.series, it.filename]
      .join(" ")
      .toLowerCase()
      .includes(q);
  });

  if (filtered.length === 0) {
    els.checksList.innerHTML = `
      <div class="empty-state">
        موردی برای نمایش وجود ندارد. می‌توانید ۱۰ تا ۲۰ عکس چک صیادی یا ته‌برگ چک را یکجا آپلود کنید.
      </div>
    `;
    return;
  }

  els.checksList.innerHTML = filtered
    .map((item) => {
      const v = item.validations || {};
      const allFormatValid = Boolean(v.sayyad_id_valid && v.serial_valid && v.series_valid);
      let cardSeverity = "";
      if (!allFormatValid || item.confidence === "low") {
        cardSeverity = "card-error";
      } else if (item.confidence === "medium") {
        cardSeverity = "card-warn";
      }

      const isReg = item.status === "registered";
      const previewMode = state.previewModeById[item.id] || "zoom";
      const previewEl = previewMode === "full"
        ? `<img src="${escapeHtml(item.image_url)}" alt="${escapeHtml(item.filename)}" loading="lazy" /><span class="zoom-tag">نمای کامل</span>`
        : `<canvas class="zoom-canvas" id="zoom-${item.id}"></canvas><span class="zoom-tag">زوم بخش بالایی</span>`;

      return `
        <article class="check-card ${cardSeverity}" data-card-id="${item.id}">
          <div class="check-preview">
            <div class="zoom-frame" role="button" tabindex="0" data-zoom-src="${escapeHtml(item.image_url)}" data-zoom-caption="${escapeHtml(item.filename)}" title="کلیک برای بزرگ‌نمایی کامل">
              ${previewEl}
            </div>
            <div class="preview-actions">
              <span title="${escapeHtml(item.filename)}">${escapeHtml(item.filename)}</span>
              <button type="button" class="btn btn-ghost btn-sm toggle-preview-btn" data-id="${item.id}">
                ${previewMode === "full" ? "زوم بخش بالایی" : "نمای کامل"}
              </button>
            </div>
          </div>
          <div>
            <div class="fields-grid">
              ${fieldBox(item, "sayyad_id", "شناسه صیادی (۱۶ رقمی)", "sayyad_id_valid", "۱۶ رقم")}
              ${fieldBox(item, "serial", "شماره سریال چک", "serial_valid", "مثلاً 751472")}
              ${fieldBox(item, "series", "سری چک", "series_valid", "مثلاً 14-1460 یا 12/34")}
            </div>
            <div class="card-footer">
              <div class="meta-badges">
                <button type="button" class="status-toggle-btn ${isReg ? "is-registered" : ""}" data-id="${item.id}" data-next-status="${isReg ? "pending" : "registered"}">
                  ${isReg ? "ثبت شده ✓" : "در انتظار ثبت (تایید ثبت)"}
                </button>
                ${renderConfidencePill(item.confidence)}
                ${String(item.method || "").includes("+prep") ? '<span class="pill pill-ok">پیش‌پردازش چرخش و کنتراست ✓</span>' : ""}
                <span>${escapeHtml(item.method || "")}</span>
              </div>
              <div style="display:flex; gap:8px; flex-wrap:wrap;">
                <button type="button" class="btn btn-ghost btn-sm toggle-raw-btn" data-id="${item.id}">متن خام</button>
                <button type="button" class="btn btn-secondary btn-sm copy-json-btn" data-id="${item.id}">کپی JSON</button>
                <button type="button" class="btn btn-danger-ghost btn-sm delete-btn" data-id="${item.id}">حذف</button>
              </div>
            </div>
            <pre class="raw-box hidden" id="raw-${item.id}">${escapeHtml(item.raw_text || "متنی موجود نیست.")}</pre>
          </div>
        </article>
      `;
    })
    .join("");

  filtered.forEach((item) => {
    if ((state.previewModeById[item.id] || "zoom") === "zoom") {
      const canvas = document.getElementById(`zoom-${item.id}`);
      drawZoomedHeader(canvas, item.image_url, item.header_box);
    }
  });
}

function fileToBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(new Error("خطا در خواندن فایل تصویر"));
    reader.readAsDataURL(file);
  });
}

async function processFiles(fileList) {
  const files = Array.from(fileList || []).filter(
    (f) => f.type.startsWith("image/") || /\.(heic|jpg|jpeg|png|webp|bmp|tiff?)$/i.test(f.name)
  );
  if (!files.length) {
    showToast("لطفاً فقط فایل تصویر انتخاب کنید.");
    return;
  }

  if (state.mode === "ai" && !state.apiKey && !hasServerEnvKey()) {
    els.aiSettings.classList.remove("hidden");
    showToast("برای حالت هوش مصنوعی کلید API را وارد کنید یا حالت آفلاین را بزنید.");
    return;
  }

  els.progressWrap.classList.remove("hidden");
  let completed = 0;
  let successCount = 0;
  let errorCount = 0;
  const total = files.length;
  const concurrency = state.mode === "ai" ? 3 : 2;
  let cursor = 0;

  const updateProgress = (currentName) => {
    const pct = Math.round((completed / total) * 100);
    els.progressFill.style.width = `${Math.max(pct, 5)}%`;
    els.progressText.textContent = `پردازش دسته‌جمعی: ${toPersianDigits(completed)} از ${toPersianDigits(total)} چک (${currentName})`;
  };

  updateProgress(files[0].name);

  async function worker() {
    while (cursor < total) {
      const idx = cursor++;
      const file = files[idx];
      try {
        const dataUrl = await fileToBase64(file);
        const res = await fetch("/api/extract", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            filename: file.name,
            mime_type: file.type || "image/jpeg",
            data_base64: dataUrl,
            mode: state.mode,
            provider: state.provider,
            api_key: state.apiKey,
            model: state.model,
            base_url: state.baseUrl,
          }),
        });
        const data = await res.json();
        if (!res.ok) {
          throw new Error(data.error || "خطای پردازش تصویر");
        }
        state.items.unshift(data.item);
        successCount++;
        renderChecks();
      } catch (err) {
        errorCount++;
        showToast(`خطا در ${file.name}: ${err.message}`);
      } finally {
        completed++;
        updateProgress(file.name);
      }
    }
  }

  await Promise.all(Array.from({ length: Math.min(concurrency, total) }, () => worker()));

  setTimeout(() => {
    els.progressWrap.classList.add("hidden");
    els.progressFill.style.width = "0%";
  }, 600);

  if (successCount > 0) {
    const msg = errorCount > 0
      ? `${toPersianDigits(successCount)} چک پردازش شد (${toPersianDigits(errorCount)} خطا).`
      : `${toPersianDigits(successCount)} چک با موفقیت استخراج شد.`;
    showToast(msg);
  }
}

async function patchCheck(id, bodyObj, toastMsg) {
  try {
    const res = await fetch(`/api/checks/${id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(bodyObj),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "خطا در ذخیره");
    const idx = state.items.findIndex((it) => it.id === id);
    if (idx !== -1) {
      state.items[idx] = data.item;
      renderChecks();
    }
    if (toastMsg) showToast(toastMsg);
  } catch (err) {
    showToast(err.message);
  }
}

// Event bindings
els.segBtns.forEach((btn) => {
  btn.addEventListener("click", () => {
    state.mode = btn.dataset.mode;
    localStorage.setItem("sayad_mode", state.mode);
    syncSettingsUI();
  });
});

els.toggleSettingsBtn.addEventListener("click", () => {
  els.aiSettings.classList.toggle("hidden");
});

els.providerSelect.addEventListener("change", () => {
  state.provider = els.providerSelect.value;
  localStorage.setItem("sayad_provider", state.provider);
  syncSettingsUI();
});

els.apiKeyInput.addEventListener("input", () => {
  state.apiKey = els.apiKeyInput.value.trim();
  localStorage.setItem("sayad_api_key", state.apiKey);
  fetchHealth();
});

els.modelInput.addEventListener("input", () => {
  state.model = els.modelInput.value.trim();
  localStorage.setItem("sayad_model", state.model);
});

els.baseUrlInput.addEventListener("input", () => {
  state.baseUrl = els.baseUrlInput.value.trim();
  localStorage.setItem("sayad_base_url", state.baseUrl);
});

els.dropzone.addEventListener("click", () => els.fileInput.click());
els.dropzone.addEventListener("keydown", (e) => {
  if (e.key === "Enter" || e.key === " ") {
    e.preventDefault();
    els.fileInput.click();
  }
});

els.fileInput.addEventListener("change", (e) => {
  if (e.target.files.length) {
    processFiles(e.target.files);
    els.fileInput.value = "";
  }
});

["dragenter", "dragover"].forEach((ev) => {
  els.dropzone.addEventListener(ev, (e) => {
    e.preventDefault();
    els.dropzone.classList.add("dragover");
  });
});

["dragleave", "drop"].forEach((ev) => {
  els.dropzone.addEventListener(ev, (e) => {
    e.preventDefault();
    els.dropzone.classList.remove("dragover");
  });
});

els.dropzone.addEventListener("drop", (e) => {
  if (e.dataTransfer && e.dataTransfer.files.length) {
    processFiles(e.dataTransfer.files);
  }
});

document.addEventListener("paste", (e) => {
  if (!e.clipboardData || !e.clipboardData.files || !e.clipboardData.files.length) return;
  processFiles(e.clipboardData.files);
});

els.searchInput.addEventListener("input", () => {
  state.search = els.searchInput.value;
  renderChecks();
});

els.filterBtns.forEach((btn) => {
  btn.addEventListener("click", () => {
    state.filter = btn.dataset.filter;
    renderChecks();
  });
});

els.clearAllBtn.addEventListener("click", async () => {
  if (!state.items.length) return;
  await fetch("/api/checks/clear", { method: "POST" });
  state.items = [];
  renderChecks();
  showToast("همه موارد پاک شدند.");
});

els.checksList.addEventListener("change", (e) => {
  const input = e.target.closest("input[data-id][data-field]");
  if (!input) return;
  patchCheck(input.dataset.id, { [input.dataset.field]: input.value, confidence: "high" }, "اصلاح ذخیره و اعتبارسنجی شد.");
});

els.checksList.addEventListener("click", async (e) => {
  const statusBtn = e.target.closest(".status-toggle-btn");
  if (statusBtn) {
    const nextStatus = statusBtn.dataset.nextStatus;
    patchCheck(
      statusBtn.dataset.id,
      { status: nextStatus },
      nextStatus === "registered" ? "وضعیت به «ثبت شده» تغییر کرد." : "وضعیت به «در انتظار ثبت» برگشت."
    );
    return;
  }

  const copyBtn = e.target.closest(".copy-btn");
  if (copyBtn) {
    const val = copyBtn.dataset.copy || "";
    if (!val) {
      showToast("مقداری برای کپی وجود ندارد.");
      return;
    }
    await navigator.clipboard.writeText(val);
    copyBtn.textContent = "کپی شد ✓";
    copyBtn.classList.add("copied");
    setTimeout(() => {
      copyBtn.textContent = "کپی";
      copyBtn.classList.remove("copied");
    }, 1200);
    return;
  }

  const togglePrev = e.target.closest(".toggle-preview-btn");
  if (togglePrev) {
    const id = togglePrev.dataset.id;
    state.previewModeById[id] = (state.previewModeById[id] || "zoom") === "zoom" ? "full" : "zoom";
    renderChecks();
    return;
  }

  const rawBtn = e.target.closest(".toggle-raw-btn");
  if (rawBtn) {
    const box = document.getElementById(`raw-${rawBtn.dataset.id}`);
    if (box) box.classList.toggle("hidden");
    return;
  }

  const jsonBtn = e.target.closest(".copy-json-btn");
  if (jsonBtn) {
    const item = state.items.find((it) => it.id === jsonBtn.dataset.id);
    if (item) {
      const payload = {
        sayyad_id: item.sayyad_id,
        serial: item.serial,
        series: item.series,
        confidence: item.confidence,
      };
      await navigator.clipboard.writeText(JSON.stringify(payload, null, 2));
      showToast("JSON کپی شد.");
    }
    return;
  }

  const delBtn = e.target.closest(".delete-btn");
  if (delBtn) {
    const id = delBtn.dataset.id;
    const res = await fetch(`/api/checks/${id}`, { method: "DELETE" });
    if (res.ok) {
      state.items = state.items.filter((it) => it.id !== id);
      renderChecks();
      showToast("چک حذف شد.");
    }
    return;
  }

  const zoomFrame = e.target.closest(".zoom-frame");
  if (zoomFrame) {
    els.modalImg.src = zoomFrame.dataset.zoomSrc;
    els.modalCaption.textContent = zoomFrame.dataset.zoomCaption || "";
    els.imageModal.classList.remove("hidden");
  }
});

[els.modalBackdrop, els.modalClose].forEach((el) => {
  el.addEventListener("click", () => els.imageModal.classList.add("hidden"));
});

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") els.imageModal.classList.add("hidden");
});

syncSettingsUI();
fetchHealth();
fetchChecks();
