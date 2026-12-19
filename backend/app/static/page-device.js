/* Geräte-Anmeldung (RFC 8628): Code aus der App bestätigen oder ablehnen. */
(function () {
  "use strict";
  const S = window.Smemo;
  const form = document.getElementById("device-form");
  if (!form) return;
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

  function showSuccess(message) {
    if (errorLine) errorLine.classList.add("hidden");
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
