/* Pose le thème avant le premier rendu (dans <head>, synchrone) : pas de flash clair → sombre.
 * Préférence stockée (`localStorage`) sinon préférence système. La bascule vit dans app.js. */
(function () {
  var STORAGE_KEY = "hf-theme";
  var stored = null;
  try {
    stored = window.localStorage.getItem(STORAGE_KEY);
  } catch (error) {
    stored = null;
  }
  var prefersLight =
    window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches;
  var theme = stored === "light" || stored === "dark" ? stored : prefersLight ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", theme);
})();
