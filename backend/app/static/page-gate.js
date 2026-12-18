/* Zugangsseite: gemeinsamer Token (Gate) vor der Anmeldung. */
(function () {
  "use strict";
  const S = window.Smemo;
  const form = document.getElementById("gate-form");
  const input = document.getElementById("gate-token");
  const errorLine = document.getElementById("gate-error");

  const params = new URLSearchParams(window.location.search);
  let next = params.get("next") || "/";
  if (!next.startsWith("/") || next.startsWith("//")) next = "/";

  function showError(message) {
    errorLine.textContent = message;
    errorLine.classList.remove("hidden");
  }

  form.addEventListener("submit", async function (event) {
    event.preventDefault();
    const token = input.value.trim();
    if (!token) { showError(S.t("gate.token_required")); return; }
    errorLine.classList.add("hidden");
    try {
      await S.api("/api/auth/gate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token: token }),
      });
      window.location.href = next;
    } catch (error) {
      showError(error.message);
      input.select();
    }
  });

  if (input) input.focus();
})();
