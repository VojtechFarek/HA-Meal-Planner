// Minimal client helpers. HTMX does the rest.
(function () {
  "use strict";

  function toast(message, kind) {
    var box = document.getElementById("toasts");
    if (!box) return;
    var el = document.createElement("div");
    el.className = "pointer-events-auto rounded-lg px-4 py-2 text-sm text-white shadow-lg " +
      (kind === "error" ? "bg-red-600" : "bg-emerald-600");
    el.setAttribute("role", kind === "error" ? "alert" : "status");
    el.textContent = message; // never innerHTML
    box.appendChild(el);
    setTimeout(function () { el.remove(); }, 4000);
  }
  window.mpToast = toast;

  document.addEventListener("htmx:responseError", function () {
    toast("Něco se nepovedlo. Zkuste to prosím znovu.", "error");
  });
  document.addEventListener("htmx:sendError", function () {
    toast("Server je nedostupný.", "error");
  });
  // The server can trigger toasts with: HX-Trigger: {"toast": {"message": "...", "kind": "error"}}
  document.addEventListener("toast", function (e) {
    var d = e.detail || {};
    toast(d.message || d.value || "", d.kind);
  });
})();
