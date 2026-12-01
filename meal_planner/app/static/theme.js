// Theme bridge: make the panel look like the surrounding Home Assistant UI.
// Loaded synchronously in <head> (an external file, so the CSP needs no inline script),
// so the right colours are applied before the first paint.
//
// Inside the HA panel the page is framed by the HA frontend on the same origin
// (ingress), so HA's theme variables can be read from the parent document. Outside
// HA (dev, a separate tab) the phone/OS light/dark setting is used.
// Per-device choice, stored in localStorage: "auto" (follow HA) | "light" | "dark".
(function () {
  "use strict";

  var KEY = "mp-theme";
  var root = document.documentElement;

  // Our variable -> HA variables (first non-empty wins).
  var SURFACES = {
    "--mp-bg": ["--primary-background-color"],
    "--mp-surface": ["--ha-card-background", "--card-background-color"],
    "--mp-surface-2": ["--secondary-background-color"],
    "--mp-text": ["--primary-text-color"],
    "--mp-muted": ["--secondary-text-color"],
    "--mp-border": ["--divider-color"]
  };
  // Brand colours are taken from HA even when light/dark is forced.
  var BRAND = {
    "--mp-primary": ["--primary-color"],
    "--mp-on-primary": ["--text-primary-color"],
    "--mp-accent": ["--accent-color"],
    "--mp-success": ["--success-color"],
    "--mp-warning": ["--warning-color"],
    "--mp-error": ["--error-color"],
    "--mp-info": ["--info-color"],
    "--mp-radius": ["--ha-card-border-radius"]
  };

  function choice() {
    try {
      var value = localStorage.getItem(KEY);
      return value === "light" || value === "dark" ? value : "auto";
    } catch (e) {
      return "auto";
    }
  }

  function haRoot() {
    try {
      if (window.parent && window.parent !== window && window.parent.document) {
        return window.parent.document.documentElement;
      }
    } catch (e) { /* not same origin: not inside HA */ }
    return null;
  }

  function read(style, names) {
    for (var i = 0; i < names.length; i++) {
      var value = style.getPropertyValue(names[i]).trim();
      if (value) return value;
    }
    return "";
  }

  // Relative luminance of any CSS colour (canvas normalises it to #rrggbb).
  var ctx = null;
  function luminance(color) {
    try {
      ctx = ctx || document.createElement("canvas").getContext("2d");
      ctx.fillStyle = "#000";
      ctx.fillStyle = color;
      var hex = ctx.fillStyle;
      if (hex.charAt(0) !== "#" || hex.length !== 7) return null;
      var rgb = [1, 3, 5].map(function (i) {
        var c = parseInt(hex.substr(i, 2), 16) / 255;
        return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
      });
      return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2];
    } catch (e) {
      return null;
    }
  }

  function copy(map, style) {
    Object.keys(map).forEach(function (ours) {
      var value = style ? read(style, map[ours]) : "";
      if (value) root.style.setProperty(ours, value);
      else root.style.removeProperty(ours);
    });
  }

  function systemDark() {
    return !!(window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches);
  }

  function apply() {
    var mode = choice();
    var ha = haRoot();
    var style = ha ? window.parent.getComputedStyle(ha) : null;
    var dark;
    copy(BRAND, style);
    if (mode === "auto" && style) {
      copy(SURFACES, style);
      var lum = luminance(read(style, ["--primary-background-color"]));
      dark = lum !== null ? lum < 0.35 : systemDark();
    } else {
      copy(SURFACES, null); // our own light/dark palette
      dark = mode === "dark" || (mode === "auto" && systemDark());
    }
    root.setAttribute("data-theme", dark ? "dark" : "light");
    root.setAttribute("data-theme-source", mode === "auto" && style ? "ha" : mode);
  }

  apply();

  // Follow HA live: HA applies themes as inline styles on its <html> element.
  var ha = haRoot();
  if (ha && window.MutationObserver) {
    try {
      new MutationObserver(apply).observe(ha, { attributes: true, attributeFilter: ["style", "class"] });
    } catch (e) { /* ignore */ }
  }
  if (window.matchMedia) {
    var mq = window.matchMedia("(prefers-color-scheme: dark)");
    if (mq.addEventListener) mq.addEventListener("change", apply);
  }
  window.addEventListener("storage", function (e) {
    if (e.key === KEY) apply();
  });

  window.mpTheme = {
    get: choice,
    set: function (mode) {
      try {
        if (mode === "light" || mode === "dark") localStorage.setItem(KEY, mode);
        else localStorage.removeItem(KEY);
      } catch (e) { /* private mode: applies for this page only */ }
      apply();
    }
  };
})();
