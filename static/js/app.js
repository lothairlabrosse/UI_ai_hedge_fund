/* Comportements du shell : bascule de thème (bouton `[data-theme-toggle]`).
 * Les graphiques écouteront `themechange` sur `document` pour se re-rendre (PRD §7.5). */
(function () {
  var STORAGE_KEY = "hf-theme";

  function currentTheme() {
    return document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark";
  }

  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    try {
      window.localStorage.setItem(STORAGE_KEY, theme);
    } catch (error) {
      /* stockage indisponible (navigation privée) : le thème reste valable pour la page */
    }
    document.dispatchEvent(new CustomEvent("themechange", { detail: { theme: theme } }));
  }

  document.addEventListener("click", function (event) {
    var trigger = event.target.closest("[data-theme-toggle]");
    if (!trigger) {
      return;
    }
    applyTheme(currentTheme() === "dark" ? "light" : "dark");
  });
})();
