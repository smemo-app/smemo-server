/* Steuerung: Zertifikat erneuern & Share-Token rotieren (Plan 10). */
(function () {
  "use strict";
  const S = window.Smemo;
  const tlsStatus = document.getElementById("tls-status");
  const tlsRenew = document.getElementById("tls-renew");
  const tlsHint = document.getElementById("tls-hint");
  const tokenStatus = document.getElementById("token-status");
  const tokenRotate = document.getElementById("token-rotate");
  const tokenResult = document.getElementById("token-result");
  const tokenValue = document.getElementById("token-value");
  if (!tlsStatus) return;

  async function loadTls() {
    try {
      const data = await S.api("/api/system/tls");
      tlsStatus.textContent = S.t("control.expiry") + " " + (data.not_after || S.t("settings.unknown")) + " · " + S.t("control.location") + " " + data.certs_dir;
      if (tlsRenew) tlsRenew.disabled = !data.renew_allowed;
      if (tlsHint) tlsHint.textContent = data.renew_allowed ? "" : S.t("control.disabled");
    } catch (error) {
      tlsStatus.textContent = S.t("control.status_unavailable") + ": " + error.message;
    }
  }

  async function loadToken() {
    try {
      const data = await S.api("/api/system/share-token");
      const state = data.rotated ? S.t("control.rotated") : S.t("control.env_token");
      tokenStatus.textContent = S.t("control.current_access") + " " + state +
        (data.set_at ? " (" + S.t("users.since") + " " + String(data.set_at).replace("T", " ").slice(0, 16) + ")" : "");
      if (tokenRotate) tokenRotate.disabled = !data.rotation_allowed;
    } catch (error) {
      tokenStatus.textContent = S.t("control.status_unavailable") + ": " + error.message;
    }
  }

  if (tlsRenew) tlsRenew.addEventListener("click", async function () {
    if (!window.confirm(S.t("control.confirm_renew"))) return;
    try {
      const data = await S.jsonPost("/api/system/tls/renew");
      S.toast(S.t("control.cert_renewed") + (data.reloaded ? S.t("control.cert_renewed_reload") : "."), "ok");
      await loadTls();
      if (tlsHint) tlsHint.textContent = data.detail || "";
    } catch (error) {
      S.toast(error.message, "error");
    }
  });

  if (tokenRotate) tokenRotate.addEventListener("click", async function () {
    if (!window.confirm(S.t("control.confirm_rotate"))) return;
    try {
      const data = await S.jsonPost("/api/system/share-token/rotate");
      tokenValue.textContent = data.token || "";
      tokenResult.classList.remove("hidden");
      S.toast(S.t("control.token_created"), "ok");
      await loadToken();
    } catch (error) {
      S.toast(error.message, "error");
    }
  });

  loadTls();
  loadToken();
})();
