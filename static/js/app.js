/* Comportements du shell : bascule de thème (bouton `[data-theme-toggle]`) et modales
 * natives `<dialog>` (`[data-dialog-open]` / `[data-dialog-close]`, ex. la halte d'un fonds).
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

  /* Modales : `<dialog>` natif, donc focus piégé, Échap et `::backdrop` sans dépendance.
   * Le fragment HTMX de la carte « Actions » réinjecte la modale : l'écoute est déléguée. */
  document.addEventListener("click", function (event) {
    var opener = event.target.closest("[data-dialog-open]");
    if (opener) {
      var dialog = document.getElementById(opener.getAttribute("data-dialog-open"));
      if (dialog && typeof dialog.showModal === "function") {
        dialog.showModal();
        var field = dialog.querySelector("input, textarea, select");
        if (field) {
          field.focus();
        }
      }
      return;
    }
    var closer = event.target.closest("[data-dialog-close]");
    if (closer) {
      var open = closer.closest("dialog");
      if (open) {
        open.close();
      }
    }
  });
})();
