// ScreenSnap website: theme button, enlarging screenshots, and the light/dark comparison.
// The page works without it; this only adds conveniences.
(function () {
  "use strict";
  var root = document.documentElement;
  var systemDark = window.matchMedia("(prefers-color-scheme: dark)");

  // ---------------------------------------------------------------- theme
  var toggle = document.querySelector(".theme-toggle");

  function isDark() {
    var picked = root.dataset.theme;
    return picked ? picked === "dark" : systemDark.matches;
  }

  function label() {
    if (!toggle) return;
    var next = isDark() ? "light" : "dark";
    toggle.setAttribute("aria-label", "Switch to " + next + " theme");
    toggle.title = "Switch to " + next + " theme";
  }

  if (toggle) {
    toggle.addEventListener("click", function () {
      var next = isDark() ? "light" : "dark";
      if ((next === "dark") === systemDark.matches) {
        delete root.dataset.theme;          // back to following the system
      } else {
        root.dataset.theme = next;
      }
      try {
        if (root.dataset.theme) localStorage.setItem("screensnap-theme", root.dataset.theme);
        else localStorage.removeItem("screensnap-theme");
      } catch (e) {}
      label();
    });
    systemDark.addEventListener("change", label);
    label();
  }

  // ---------------------------------------------------------------- lightbox
  var box = document.querySelector("dialog.lightbox");
  if (box && typeof box.showModal === "function") {
    var big = box.querySelector("img");
    document.addEventListener("click", function (e) {
      var link = e.target.closest("a.zoom");
      if (!link || e.ctrlKey || e.metaKey || e.shiftKey) return;
      e.preventDefault();
      var img = link.querySelector("img");
      big.src = link.getAttribute("href");
      big.alt = img ? img.alt : "";
      box.showModal();
    });
    box.addEventListener("click", function () { box.close(); });
    box.addEventListener("close", function () { big.removeAttribute("src"); });
  }

  // ---------------------------------------------------------------- light/dark compare
  document.querySelectorAll(".compare").forEach(function (cmp) {
    var range = cmp.querySelector("input[type=range]");
    if (!range) return;
    var show = function () { cmp.style.setProperty("--pos", range.value + "%"); };
    range.addEventListener("input", show);
    show();
  });
})();
