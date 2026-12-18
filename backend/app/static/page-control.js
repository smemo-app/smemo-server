/* Steuerung: Zertifikat erneuern (Plan 10). */
(function () {
  "use strict";
  const S = window.Smemo;
  const tlsStatus = document.getElementById("tls-status");
  const tlsRenew = document.getElementById("tls-renew");
  const tlsHint = document.getElementById("tls-hint");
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

  loadTls();
})();
