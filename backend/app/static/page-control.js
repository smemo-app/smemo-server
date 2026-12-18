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
      tlsStatus.textContent = "Ablauf: " + (data.not_after || "unbekannt") + " · Ablage: " + data.certs_dir;
      if (tlsRenew) tlsRenew.disabled = !data.renew_allowed;
      if (tlsHint) tlsHint.textContent = data.renew_allowed ? "" : "Deaktiviert (SMEMO_ALLOW_TLS_RENEW=false).";
    } catch (error) {
      tlsStatus.textContent = "Status nicht verfügbar: " + error.message;
    }
  }

  async function loadToken() {
    try {
      const data = await S.api("/api/system/share-token");
      const state = data.rotated ? "rotiert" : "Umgebungs-Token";
      tokenStatus.textContent = "Aktueller Zugang: " + state +
        (data.set_at ? " (seit " + String(data.set_at).replace("T", " ").slice(0, 16) + ")" : "");
      if (tokenRotate) tokenRotate.disabled = !data.rotation_allowed;
    } catch (error) {
      tokenStatus.textContent = "Status nicht verfügbar: " + error.message;
    }
  }

  if (tlsRenew) tlsRenew.addEventListener("click", async function () {
    if (!window.confirm("Zertifikat wirklich erneuern? Der Proxy wird neu geladen.")) return;
    try {
      const data = await S.jsonPost("/api/system/tls/renew");
      S.toast("Zertifikat erneuert" + (data.reloaded ? " und Proxy neu geladen." : "."), "ok");
      await loadTls();
      if (tlsHint) tlsHint.textContent = data.detail || "";
    } catch (error) {
      S.toast(error.message, "error");
    }
  });

  if (tokenRotate) tokenRotate.addEventListener("click", async function () {
    if (!window.confirm("Neuen Share-Token erzeugen? Alle Nutzer müssen ihn neu eingeben.")) return;
    try {
      const data = await S.jsonPost("/api/system/share-token/rotate");
      tokenValue.textContent = data.token || "";
      tokenResult.classList.remove("hidden");
      S.toast("Neuer Token erzeugt.", "ok");
      await loadToken();
    } catch (error) {
      S.toast(error.message, "error");
    }
  });

  loadTls();
  loadToken();
})();
