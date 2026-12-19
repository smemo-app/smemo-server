/* Geräte-Anmeldung (RFC 8628): Code aus der App bestätigen oder ablehnen. */
(function () {
  "use strict";
  const S = window.Smemo;
  const form = document.getElementById("device-form");
  if (!form) return;

  // Sicherstellen, dass die Gerätebestätigung nie eingeklappt ist (auch wenn ein
  // alter Ein-/Ausklapp-Zustand aus dem Cookie stammt).
  const panel = form.closest(".panel");
  if (panel) {
    panel.classList.remove("collapsed", "collapsible");
    const collapseBody = panel.querySelector(".collapsible-body");
    if (collapseBody) {
      while (collapseBody.firstChild) panel.insertBefore(collapseBody.firstChild, collapseBody);
      collapseBody.remove();
    }
  }
  const labels = form.dataset;
  const input = document.getElementById("device-code-input");
  const errorLine = document.getElementById("device-error");
  const successLine = document.getElementById("device-success");
  const approveButton = document.getElementById("device-approve");
  const denyButton = document.getElementById("device-deny");

  function showError(message) {
    if (successLine) successLine.classList.add("hidden");
    if (!errorLine) return;
    errorLine.textContent = message;
    errorLine.classList.remove("hidden");
  }

  // Nach Bestätigung/Ablehnung bleibt nur noch die Abschlussmeldung stehen
  // („… Du kannst dieses Fenster nun schließen."); Code-Feld und Buttons
  // verschwinden, damit keine Aktion mehr möglich ist.
  function showSuccess(message) {
    if (errorLine) errorLine.classList.add("hidden");
    if (form) form.classList.add("hidden");
    const hint = document.getElementById("device-hint");
    if (hint) hint.classList.add("hidden");
    if (!successLine) return;
    successLine.textContent = message;
    successLine.classList.remove("hidden");
  }

  function currentCode() {
    return String((input && input.value) || "").trim();
  }

  async function submit(approve) {
    const code = currentCode();
    if (!code) {
      showError(labels.codeRequired);
      if (input) input.focus();
      return;
    }
    if (approveButton) approveButton.disabled = true;
    if (denyButton) denyButton.disabled = true;
    try {
      await S.jsonPost("/api/auth/device/approve", { user_code: code, approve: approve });
      showSuccess(approve ? labels.approved : labels.denied);
    } catch (error) {
      showError(error && error.message ? error.message : labels.invalid);
    } finally {
      if (approveButton) approveButton.disabled = false;
      if (denyButton) denyButton.disabled = false;
    }
  }

  form.addEventListener("submit", function (event) {
    event.preventDefault();
    void submit(true);
  });
  if (denyButton) {
    denyButton.addEventListener("click", function () {
      void submit(false);
    });
  }
  if (input && input.value) input.focus();
})();
