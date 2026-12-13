/* پرینت‌بریج — منطق صفحه‌ی موبایل */
"use strict";

const $ = (id) => document.getElementById(id);

const STATUS_FA = {
  queued: "در صف",
  printing: "در حال چاپ",
  done: "چاپ شد ✓",
  error: "خطا",
  canceled: "لغو شد",
  held: "در انتظار سند",
};

let selectedPrinter = "";
let activeTab = "file";
let jobsTimer = null;

/* ---------- عمومی ---------- */

function showMsg(text, ok) {
  const el = $("printMsg");
  el.hidden = false;
  el.textContent = text;
  el.className = "msg " + (ok ? "ok" : "err");
}

function timeAgo(ts) {
  const s = Math.max(0, Math.floor(Date.now() / 1000 - ts));
  if (s < 60) return "چند لحظه پیش";
  if (s < 3600) return Math.floor(s / 60) + " دقیقه پیش";
  return Math.floor(s / 3600) + " ساعت پیش";
}

/* ---------- وضعیت ---------- */

async function loadStatus() {
  try {
    const r = await fetch("/api/status");
    const st = await r.json();
    $("statusDot").className = "dot on";
    $("statusText").textContent =
      st.jobs_active > 0 ? st.jobs_active + " کار در صف" : "آمادهٔ چاپ";
    $("version").textContent = st.version;
    $("ippUri").textContent = "IPP: " + st.ipp_uri;
    $("maxUpload").textContent = "۱۰۰ مگابایت";

    const m = st.mdns || {};
    if (!m.enabled) {
      $("mdnsLine").textContent = "کشف خودکار (mDNS): غیرفعال";
    } else if (m.available) {
      $("mdnsLine").textContent =
        "کشف خودکار (mDNS): ✓ فعال — پرس‌وجوهای دریافتی: " +
        (m.queries_seen || 0);
    } else {
      $("mdnsLine").textContent =
        "کشف خودکار (mDNS): ✗ در دسترس نیست — " + (m.error || "نامشخص");
    }

    const ul = $("urlList");
    ul.innerHTML = "";
    (st.urls || []).forEach((u) => {
      const li = document.createElement("li");
      const a = document.createElement("a");
      a.href = u;
      a.textContent = u;
      const btn = document.createElement("button");
      btn.className = "copy-btn";
      btn.textContent = "کپی";
      btn.onclick = () => navigator.clipboard && navigator.clipboard.writeText(u);
      li.appendChild(a);
      li.appendChild(btn);
      ul.appendChild(li);
    });
    if (!st.urls || !st.urls.length) {
      ul.innerHTML = '<li class="muted">آدرسی پیدا نشد</li>';
    }
  } catch (e) {
    $("statusDot").className = "dot";
    $("statusText").textContent = "قطع است";
  }
}

/* ---------- پرینترها ---------- */

async function loadPrinters() {
  try {
    const r = await fetch("/api/printers");
    const data = await r.json();
    const box = $("printers");
    box.innerHTML = "";
    $("printerCount").textContent = data.printers.length + " عدد";

    if (!data.printers.length) {
      box.innerHTML = '<p class="muted">پرینتری نصب نیست.</p>';
      updatePrintButton();
      return;
    }

    if (!selectedPrinter || !data.printers.some((p) => p.name === selectedPrinter)) {
      const def = data.printers.find((p) => p.is_default) || data.printers[0];
      selectedPrinter = def.name;
    }

    data.printers.forEach((p) => {
      const label = document.createElement("label");
      label.className = "printer" + (p.name === selectedPrinter ? " selected" : "");
      const radio = document.createElement("input");
      radio.type = "radio";
      radio.name = "printer";
      radio.value = p.name;
      radio.checked = p.name === selectedPrinter;
      radio.onchange = () => {
        selectedPrinter = p.name;
        document
          .querySelectorAll(".printer")
          .forEach((el) => el.classList.remove("selected"));
        label.classList.add("selected");
        updatePrintButton();
      };

      const info = document.createElement("div");
      info.className = "p-info";
      const name = document.createElement("div");
      name.className = "p-name";
      name.textContent = p.name;
      const status = document.createElement("div");
      status.className = "p-status";
      const statusMap = { ready: "آماده", busy: "مشغول", offline: "آفلاین", error: "خطا" };
      status.textContent = statusMap[p.status] || p.status;
      info.appendChild(name);
      info.appendChild(status);

      const tags = document.createElement("div");
      if (p.is_default) {
        const t = document.createElement("span");
        t.className = "tag default";
        t.textContent = "پیش‌فرض";
        tags.appendChild(t);
      }
      const t2 = document.createElement("span");
      t2.className = "tag " + (p.status === "ready" ? "ready" : p.status === "offline" ? "offline" : "error");
      t2.textContent = statusMap[p.status] || p.status;
      tags.appendChild(t2);

      label.appendChild(radio);
      label.appendChild(info);
      label.appendChild(tags);
      box.appendChild(label);
    });
    updatePrintButton();
  } catch (e) {
    $("printers").innerHTML = '<p class="muted">خطا در دریافت پرینترها</p>';
  }
}

/* ---------- چاپ ---------- */

function updatePrintButton() {
  const hasPrinter = !!selectedPrinter;
  let ready = false;
  if (activeTab === "file") {
    ready = $("fileInput").files && $("fileInput").files.length > 0;
  } else {
    ready = $("textInput").value.trim().length > 0;
  }
  $("printBtn").disabled = !(hasPrinter && ready);
}

async function doPrint() {
  const btn = $("printBtn");
  btn.disabled = true;
  btn.textContent = "در حال ارسال…";
  try {
    if (activeTab === "file") {
      const file = $("fileInput").files[0];
      if (!file) throw new Error("فایلی انتخاب نشده است");
      const q = new URLSearchParams({
        printer: selectedPrinter,
        filename: file.name,
        quality: $("quality").value,
      });
      const r = await fetch("/api/print?" + q.toString(), {
        method: "POST",
        headers: { "Content-Type": file.type || "application/octet-stream" },
        body: file,
      });
      const data = await r.json();
      if (!r.ok) throw new Error(data.error || "خطا در ارسال");
      showMsg("✓ کار چاپ #" + data.job_id + " ثبت شد", true);
    } else {
      const r = await fetch("/api/print-text", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          printer: selectedPrinter,
          text: $("textInput").value,
          quality: $("quality").value,
        }),
      });
      const data = await r.json();
      if (!r.ok) throw new Error(data.error || "خطا در ارسال");
      showMsg("✓ کار چاپ #" + data.job_id + " ثبت شد", true);
      $("textInput").value = "";
    }
    await loadJobs();
    await loadStatus();
  } catch (e) {
    showMsg("✗ " + e.message, false);
  } finally {
    btn.textContent = "چاپ";
    updatePrintButton();
  }
}

/* ---------- کارها ---------- */

async function loadJobs() {
  try {
    const r = await fetch("/api/jobs");
    const data = await r.json();
    const box = $("jobs");
    box.innerHTML = "";
    if (!data.jobs.length) {
      box.innerHTML = '<p class="muted">هنوز کاری ثبت نشده است.</p>';
      return;
    }
    data.jobs.forEach((j) => {
      const row = document.createElement("div");
      row.className = "job";

      const main = document.createElement("div");
      main.className = "j-main";
      const name = document.createElement("div");
      name.className = "j-name";
      name.textContent = j.job_name || j.filename;
      const sub = document.createElement("div");
      sub.className = "j-sub";
      let subText = j.printer + " · " + timeAgo(j.created_at);
      if (j.pages_total > 0) {
        subText += " · صفحه " + j.pages_done + "/" + j.pages_total;
      } else if (j.status === "done" && j.pages_done > 0) {
        subText += " · " + j.pages_done + " صفحه";
      }
      sub.textContent = subText;
      main.appendChild(name);
      main.appendChild(sub);
      if (j.error) {
        const err = document.createElement("div");
        err.className = "j-err";
        err.textContent = j.error;
        main.appendChild(err);
      }

      const chip = document.createElement("span");
      chip.className = "chip " + j.status;
      chip.textContent = STATUS_FA[j.status] || j.status;

      row.appendChild(main);
      row.appendChild(chip);

      if (j.status === "queued" || j.status === "printing" || j.status === "held") {
        const cancel = document.createElement("button");
        cancel.className = "btn danger";
        cancel.textContent = "لغو";
        cancel.onclick = async () => {
          await fetch("/api/jobs/" + j.id + "/cancel", { method: "POST" });
          loadJobs();
        };
        row.appendChild(cancel);
      }
      box.appendChild(row);
    });
  } catch (e) {
    /* بی‌صدا */
  }
}

/* ---------- رخدادها ---------- */

function setupTabs() {
  document.querySelectorAll(".tab").forEach((tab) => {
    tab.onclick = () => {
      activeTab = tab.dataset.tab;
      document.querySelectorAll(".tab").forEach((t) => t.classList.remove("active"));
      tab.classList.add("active");
      $("tab-file").hidden = activeTab !== "file";
      $("tab-text").hidden = activeTab !== "text";
      updatePrintButton();
    };
  });
}

function setupFile() {
  $("fileInput").addEventListener("change", () => {
    const f = $("fileInput").files[0];
    const box = $("fileInput").closest(".file-box");
    if (f) {
      $("fileTitle").textContent = f.name;
      box.classList.add("has-file");
      const mb = (f.size / 1024 / 1024).toFixed(1);
      box.querySelector(".file-hint").textContent = mb + " مگابایت";
    } else {
      $("fileTitle").textContent = "انتخاب فایل";
      box.classList.remove("has-file");
    }
    updatePrintButton();
  });
  $("textInput").addEventListener("input", updatePrintButton);
}

function init() {
  setupTabs();
  setupFile();
  $("printBtn").onclick = doPrint;
  $("refreshBtn").onclick = () => {
    loadPrinters();
    loadJobs();
    loadStatus();
  };
  loadStatus();
  loadPrinters();
  loadJobs();
  jobsTimer = setInterval(() => {
    loadJobs();
    loadStatus();
  }, 2500);
  setInterval(loadPrinters, 15000);
  // اندروید تایمرها را در پس‌زمینه متوقف می‌کند — با بازگشت به صفحه تازه کن
  const refreshAll = () => {
    loadJobs();
    loadStatus();
    loadPrinters();
  };
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) refreshAll();
  });
  window.addEventListener("focus", refreshAll);
}

document.addEventListener("DOMContentLoaded", init);
