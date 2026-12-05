// Minimal client helpers. HTMX does the rest. Never use innerHTML with server text.
(function () {
  "use strict";

  // --- Toasts ---------------------------------------------------------------
  function toast(message, kind) {
    var box = document.getElementById("toasts");
    if (!box || !message) return;
    var el = document.createElement("div");
    // HA-style snackbar: inverse colours; errors in the error colour.
    el.className = "pointer-events-auto max-w-md rounded-lg px-4 py-3 text-sm shadow-lg " +
      (kind === "error" ? "bg-error text-white" : "bg-fg text-bg");
    el.setAttribute("role", kind === "error" ? "alert" : "status");
    el.textContent = message;
    box.appendChild(el);
    setTimeout(function () { el.remove(); }, kind === "error" ? 7000 : 4000);
  }
  window.mpToast = toast;

  document.addEventListener("htmx:responseError", function () {
    toast("Něco se nepovedlo. Zkuste to prosím znovu.", "error");
  });
  document.addEventListener("htmx:sendError", function () {
    toast("Server je nedostupný.", "error");
  });
  // Server: HX-Trigger: {"toast": {"message": "...", "kind": "error"}}
  document.addEventListener("toast", function (e) {
    var d = e.detail || {};
    toast(d.message || d.value || "", d.kind);
  });

  // --- Modal (#modal holds server-rendered dialogs) ----------------------------
  function closeModal() {
    var modal = document.getElementById("modal");
    if (modal) modal.replaceChildren();
  }
  document.addEventListener("click", function (e) {
    if (e.target.closest("[data-close-modal]")) { closeModal(); return; }
    if (e.target.matches && e.target.matches("[data-modal]")) closeModal(); // backdrop
  });
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") { closeModal(); closeConfirm(); }
  });

  // Close open action menus (<details>) when clicking elsewhere or choosing an item.
  document.addEventListener("click", function (e) {
    document.querySelectorAll("details.slot-menu[open]").forEach(function (menu) {
      if (!menu.contains(e.target) || e.target.closest(".menu-item:not(label)")) menu.removeAttribute("open");
    });
  });

  // --- Confirm dialog (replaces window.confirm, which some webviews block) -------
  var confirmEl = null;
  function closeConfirm() {
    if (confirmEl) { confirmEl.remove(); confirmEl = null; }
  }
  function showConfirm(question, onOk) {
    closeConfirm();
    confirmEl = document.createElement("div");
    confirmEl.className = "fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4";
    var box = document.createElement("div");
    box.className = "w-full max-w-sm rounded-2xl bg-surface p-4 shadow-xl";
    box.setAttribute("role", "alertdialog");
    var text = document.createElement("p");
    text.className = "mb-4 text-sm text-fg";
    text.textContent = question;
    var row = document.createElement("div");
    row.className = "flex justify-end gap-2";
    var cancel = document.createElement("button");
    cancel.type = "button";
    cancel.className = "btn-secondary";
    cancel.textContent = "Zrušit";
    cancel.addEventListener("click", closeConfirm);
    var ok = document.createElement("button");
    ok.type = "button";
    ok.className = "btn-primary";
    ok.textContent = "Pokračovat";
    ok.addEventListener("click", function () { closeConfirm(); onOk(); });
    row.append(cancel, ok);
    box.append(text, row);
    confirmEl.appendChild(box);
    confirmEl.addEventListener("click", function (e) { if (e.target === confirmEl) closeConfirm(); });
    document.body.appendChild(confirmEl);
    ok.focus();
  }
  document.addEventListener("htmx:confirm", function (e) {
    if (!e.detail.question) return;
    e.preventDefault();
    showConfirm(e.detail.question, function () { e.detail.issueRequest(true); });
  });

  // --- Editor rows (ingredients, advance prep) ------------------------------------
  document.addEventListener("click", function (e) {
    var add = e.target.closest("[data-add-row]");
    if (add) {
      var kind = add.getAttribute("data-add-row");
      var tpl = document.getElementById(kind + "-row-template");
      var list = document.querySelector('[data-rows="' + kind + '"]');
      if (tpl && list) {
        list.appendChild(tpl.content.cloneNode(true));
        var inputs = list.querySelectorAll(".editor-row:last-child input");
        if (inputs.length) inputs[0].focus();
      }
      return;
    }
    var btn = e.target.closest("[data-row-action]");
    if (!btn) return;
    var rowEl = btn.closest(".editor-row");
    var action = btn.getAttribute("data-row-action");
    if (action === "remove") rowEl.remove();
    if (action === "up" && rowEl.previousElementSibling) rowEl.parentNode.insertBefore(rowEl, rowEl.previousElementSibling);
    if (action === "down" && rowEl.nextElementSibling) rowEl.parentNode.insertBefore(rowEl.nextElementSibling, rowEl);
  });

  // --- Appearance (per device, see theme.js) -------------------------------------------
  function markThemeChoice() {
    if (!window.mpTheme) return;
    var current = window.mpTheme.get();
    document.querySelectorAll("[data-theme-choice]").forEach(function (el) {
      var active = el.getAttribute("data-theme-choice") === current;
      el.classList.toggle("chip-active", active);
      el.setAttribute("aria-checked", active ? "true" : "false");
    });
  }
  document.addEventListener("click", function (e) {
    var btn = e.target.closest("[data-theme-choice]");
    if (!btn || !window.mpTheme) return;
    window.mpTheme.set(btn.getAttribute("data-theme-choice"));
    markThemeChoice();
  });
  document.addEventListener("DOMContentLoaded", markThemeChoice);
  document.addEventListener("htmx:afterSettle", markThemeChoice);

  // --- Copy for Rohlik -------------------------------------------------------------
  // HA is often served over plain HTTP (and the panel lives in an iframe), where
  // navigator.clipboard is missing or blocked. Fall back to execCommand, then to
  // a visible, pre-selected textarea for manual copying.
  function copyWithExecCommand(text) {
    var ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.top = "0";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    ta.setSelectionRange(0, text.length);
    var ok = false;
    try { ok = document.execCommand("copy"); } catch (err) { ok = false; }
    ta.remove();
    return ok;
  }

  function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      return navigator.clipboard.writeText(text).catch(function () {
        if (!copyWithExecCommand(text)) throw new Error("copy failed");
      });
    }
    return copyWithExecCommand(text) ? Promise.resolve() : Promise.reject(new Error("copy failed"));
  }

  document.addEventListener("click", function (e) {
    var btn = e.target.closest("[data-copy]");
    if (!btn) return;
    var source = document.getElementById(btn.getAttribute("data-copy"));
    if (!source) return;
    var text = source.value;
    var markOrdered = document.getElementById("mark-ordered");
    var fallback = document.getElementById("copy-fallback");
    copyText(text).then(function () {
      if (fallback) fallback.classList.add("hidden");
      toast("Zkopírováno. Vložte to do AI asistenta na Rohlik.cz.");
    }).catch(function () {
      if (fallback) {
        fallback.classList.remove("hidden");
        var area = fallback.querySelector("textarea");
        if (area) { area.focus(); area.select(); }
      }
      toast("Automatické kopírování nejde, zkopírujte text ručně.", "error");
    }).then(function () {
      if (markOrdered) markOrdered.classList.remove("hidden");
    });
  });

  // --- Recipe photo upload: shrink in the browser, then POST ------------------------
  var PHOTO_MAX_PX = 1280;

  function shrinkPhoto(file) {
    return createImageBitmap(file).then(function (bitmap) {
      var scale = Math.min(1, PHOTO_MAX_PX / Math.max(bitmap.width, bitmap.height));
      var canvas = document.createElement("canvas");
      canvas.width = Math.round(bitmap.width * scale);
      canvas.height = Math.round(bitmap.height * scale);
      canvas.getContext("2d").drawImage(bitmap, 0, 0, canvas.width, canvas.height);
      return new Promise(function (resolve, reject) {
        canvas.toBlob(function (blob) { blob ? resolve(blob) : reject(new Error("toBlob")); }, "image/jpeg", 0.82);
      });
    });
  }

  document.addEventListener("change", function (e) {
    var input = e.target.closest && e.target.closest("input[data-photo-upload]");
    if (!input || !input.files || !input.files.length) return;
    var url = input.getAttribute("data-photo-upload");
    var file = input.files[0];
    var busy = input.closest("div").querySelector(".photo-busy");
    if (busy) busy.classList.remove("hidden");
    shrinkPhoto(file).catch(function () { return file; }).then(function (blob) {
      var body = new FormData();
      body.append("photo", blob, "foto.jpg");
      return fetch(url, { method: "POST", body: body, headers: { "HX-Request": "true" }, credentials: "same-origin" });
    }).then(function (resp) {
      if (resp.ok) { window.location.reload(); return; }
      toast("Fotku se nepodařilo nahrát (podporované jsou JPEG, PNG a WebP).", "error");
    }).catch(function () {
      toast("Fotku se nepodařilo nahrát.", "error");
    }).then(function () {
      if (busy) busy.classList.add("hidden");
      input.value = "";
    });
  });

  // --- Printable week ------------------------------------------------------------------
  document.addEventListener("click", function (e) {
    if (e.target.closest("[data-print]")) window.print();
  });

  // --- Planner: one day at a time on mobile ----------------------------------------
  function applyDay() {
    var week = document.getElementById("week");
    if (!week) return;
    var days = Array.prototype.map.call(week.querySelectorAll(".day-col"), function (el) {
      return el.getAttribute("data-day");
    });
    if (!days.length) return;
    var stored = sessionStorage.getItem("mp-day");
    var today = week.getAttribute("data-today");
    var day = days.indexOf(stored) >= 0 ? stored : (days.indexOf(today) >= 0 ? today : days[0]);
    week.querySelectorAll(".day-col").forEach(function (el) {
      el.classList.toggle("max-md:hidden", el.getAttribute("data-day") !== day);
    });
    week.querySelectorAll("[data-day-tab]").forEach(function (el) {
      var active = el.getAttribute("data-day-tab") === day;
      el.classList.toggle("day-tab-active", active);
      el.setAttribute("aria-selected", active ? "true" : "false");
    });
  }
  function showDay(day) {
    sessionStorage.setItem("mp-day", day);
    applyDay();
    var tab = document.querySelector('[data-day-tab="' + day + '"]');
    if (tab && tab.scrollIntoView) tab.scrollIntoView({ block: "nearest", inline: "nearest" });
  }
  document.addEventListener("click", function (e) {
    var tab = e.target.closest("[data-day-tab]");
    if (tab) showDay(tab.getAttribute("data-day-tab"));
  });

  // Swipe left/right on the day (phone) moves to the next/previous day. Touches that start
  // near the screen edge are left alone (system back gestures), as are mostly vertical ones.
  var swipe = null;
  document.addEventListener("touchstart", function (e) {
    var area = e.target.closest && e.target.closest(".day-swipe");
    var t = e.touches[0];
    swipe = (area && e.touches.length === 1 && t.clientX > 24 && t.clientX < window.innerWidth - 24)
      ? { x: t.clientX, y: t.clientY } : null;
  }, { passive: true });
  document.addEventListener("touchend", function (e) {
    if (!swipe || window.matchMedia("(min-width: 48rem)").matches) { swipe = null; return; }
    var t = e.changedTouches[0];
    var dx = t.clientX - swipe.x, dy = t.clientY - swipe.y;
    swipe = null;
    if (Math.abs(dx) < 60 || Math.abs(dx) < Math.abs(dy) * 1.5) return;
    var tabs = Array.prototype.slice.call(document.querySelectorAll("[data-day-tab]"));
    var i = tabs.findIndex(function (el) { return el.classList.contains("day-tab-active"); });
    var next = tabs[i + (dx < 0 ? 1 : -1)];
    if (i >= 0 && next) showDay(next.getAttribute("data-day-tab"));
  }, { passive: true });
  document.addEventListener("DOMContentLoaded", applyDay);
  document.addEventListener("htmx:afterSettle", applyDay);
})();
