/* Konto erstellen (Selbst-Registrierung mit Zugangs-Token). */
(function () {
  "use strict";
  const S = window.Smemo;
  const form = document.getElementById("register-form");
  const errorLine = document.getElementById("register-error");

  function showError(message) {
    errorLine.textContent = message;
    errorLine.classList.remove("hidden");
  }

  function clearError() {
    errorLine.classList.add("hidden");
    errorLine.textContent = "";
  }

  form.addEventListener("submit", async function (event) {
    event.preventDefault();
    clearError();
    const username = document.getElementById("register-username").value.trim();
    const password = document.getElementById("register-password").value;
    const confirm = document.getElementById("register-password2").value;
    if (!username || username.length < 3) {
      showError("Bitte einen Benutzernamen mit mindestens 3 Zeichen eingeben.");
      return;
    }
    if (!password || password.length < 10) {
      showError("Das Passwort muss mindestens 10 Zeichen haben.");
      return;
    }
    if (password !== confirm) {
      showError("Die beiden Passwörter stimmen nicht überein.");
      return;
    }
    try {
      await S.api("/api/auth/register", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username: username, password: password }),
      });
      // Registrierung meldet direkt an; das Konto sieht nur eigene Aufnahmen.
      window.location.href = "/";
    } catch (error) {
      const message = String(error.message || error);
      if (message.indexOf("Zugangs-Token") !== -1) {
        window.location.href = "/gate?next=" + encodeURIComponent("/register");
        return;
      }
      showError(message);
    }
  });
})();
