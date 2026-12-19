/* Anmeldung: Passwort (+ optional 2FA), Passkey (passwortlos) oder Recovery-Code. */
(function () {
  "use strict";
  const S = window.Smemo;
  const form = document.getElementById("login-form");
  const errorLine = document.getElementById("login-error");
  const hint = document.getElementById("login-hint");
  const labels = form.dataset;

  const usernameInput = document.getElementById("username-input");
  const usernameError = document.getElementById("username-error");
  const passwordField = document.getElementById("password-field");
  const passwordInput = document.getElementById("password-input");
  const totpField = document.getElementById("totp-field");
  const totpInput = document.getElementById("totp-input");
  const recoveryField = document.getElementById("recovery-field");
  const recoveryInput = document.getElementById("recovery-input");
  const webauthnHint = document.getElementById("webauthn-hint");
  const passkeyHint = document.getElementById("passkey-hint");
  const recoveryHint = document.getElementById("recovery-hint");
  const submitButton = document.getElementById("submit-button");
  const passkeyButton = document.getElementById("passkey-login");
  const passkeyConfirm = document.getElementById("passkey-confirm");
  const recoveryToggle = document.getElementById("recovery-toggle");
  const backButton = document.getElementById("back-to-password");

  const submitDefaultLabel = submitButton ? submitButton.textContent : "";

  const params = new URLSearchParams(window.location.search);
  // Nach erfolgreicher Anmeldung niemals zurück auf /login (sonst wirkt der
  // Login wie eine Endlosschleife, z. B. nach einem 401-Redirect).
  function safeNext(value) {
    const candidate = String(value || "").trim();
    if (!candidate || candidate.charAt(0) !== "/" || candidate.startsWith("//")) {
      return "/";
    }
    if (candidate === "/login" || candidate.startsWith("/login?")) return "/";
    return candidate;
  }
  const next = safeNext(params.get("next") || "/");
  let mode = "password";
  let recoveryNeedsPassword = false;

  function show(el) { if (el) el.classList.remove("hidden"); }
  function hide(el) { if (el) el.classList.add("hidden"); }

  function friendlyError(message) {
    const text = String(message || "").trim();
    if (!text) return labels.failed;
    if (text.indexOf("2FA-Code erforderlich") !== -1) {
      return labels.totp;
    }
    if (text.indexOf("Serverfehler") !== -1) return text;
    if (text.indexOf("Fehlversuche") !== -1) return text;
    return labels.failed;
  }

  function showError(message) {
    errorLine.textContent = message;
    errorLine.classList.remove("hidden");
  }

  function showLoginError(message) {
    showError(friendlyError(message));
    // 2FA-Feld erst nach dem Hinweis anzeigen (das Passwort war dann korrekt).
    if (totpField && String(message || "").indexOf("2FA") !== -1) {
      totpField.classList.remove("hidden");
      if (totpInput) totpInput.focus();
    }
  }

  function clearError() {
    errorLine.classList.add("hidden");
    errorLine.textContent = "";
  }

  function markUsernameRequired() {
    if (usernameError) {
      usernameError.textContent = labels.usernameRequired;
      usernameError.classList.remove("hidden");
    }
    if (usernameInput) {
      usernameInput.classList.add("input-error");
      usernameInput.focus();
    }
  }

  function clearUsernameMark() {
    if (usernameError) {
      usernameError.classList.add("hidden");
      usernameError.textContent = "";
    }
    if (usernameInput) usernameInput.classList.remove("input-error");
  }

  // --- Modus-Umschaltung (Passwort / Passkey / Recovery) -------------------
  function setMode(value) {
    mode = value;
    recoveryNeedsPassword = false;
    clearUsernameMark();
    clearError();
    hide(totpField);
    hide(webauthnHint);
    hide(passkeyHint);
    hide(recoveryHint);
    hide(recoveryField);
    hide(passkeyConfirm);
    hide(backButton);
    show(passwordField);
    show(submitButton);
    show(passkeyButton);
    show(recoveryToggle);
    if (submitButton) submitButton.textContent = submitDefaultLabel;
    if (value === "passkey") {
      // Passwortfeld verschwindet; nur Benutzername + Passkey-Bestätigung.
      hide(passwordField);
      hide(submitButton);
      hide(passkeyButton);
      hide(recoveryToggle);
      show(passkeyHint);
      show(passkeyConfirm);
      show(backButton);
    } else if (value === "recovery") {
      hide(passkeyButton);
      hide(recoveryToggle);
      show(recoveryField);
      show(recoveryHint);
      show(backButton);
      if (submitButton) submitButton.textContent = labels.recoverySubmit || submitDefaultLabel;
      if (recoveryInput) recoveryInput.focus();
    }
  }

  // --- Hardware-Schlüssel (FIDO2/WebAuthn) ---------------------------------
  function b64urlToBytes(value) {
    const text = String(value || "").replace(/-/g, "+").replace(/_/g, "/");
    const pad = text.length % 4 ? "=".repeat(4 - (text.length % 4)) : "";
    const binary = window.atob(text + pad);
    const bytes = new Uint8Array(binary.length);
    for (let index = 0; index < binary.length; index += 1) {
      bytes[index] = binary.charCodeAt(index);
    }
    return bytes;
  }

  function bytesToB64url(buffer) {
    const bytes = new Uint8Array(buffer);
    let binary = "";
    for (let index = 0; index < bytes.length; index += 1) {
      binary += String.fromCharCode(bytes[index]);
    }
    return window.btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }

  function publicKeyToJson(credential) {
    const response = credential.response || {};
    const result = {
      id: credential.id,
      rawId: bytesToB64url(credential.rawId),
      type: credential.type || "public-key",
      response: {},
    };
    ["clientDataJSON", "attestationObject", "authenticatorData", "signature"].forEach(function (name) {
      if (response[name]) result.response[name] = bytesToB64url(response[name]);
    });
    if (response.userHandle) result.response.userHandle = bytesToB64url(response.userHandle);
    return result;
  }

  function requestOptions(publicKey) {
    const options = {
      challenge: b64urlToBytes(publicKey.challenge),
      rpId: publicKey.rpId,
      timeout: publicKey.timeout || 60000,
    };
    if (publicKey.userVerification) options.userVerification = publicKey.userVerification;
    if (publicKey.allowCredentials) {
      options.allowCredentials = publicKey.allowCredentials.map(function (item) {
        const descriptor = { type: item.type || "public-key", id: b64urlToBytes(item.id) };
        if (item.transports) descriptor.transports = item.transports;
        return descriptor;
      });
    }
    return options;
  }

  function finishLogin(user) {
    if (user && user.must_change_password) {
      window.location.href = "/users";
      return;
    }
    window.location.href = next;
  }

  // Zweiter Faktor nach korrektem Passwort (Hardware-Schlüssel).
  async function runWebAuthn(started) {
    if (!window.PublicKeyCredential || !navigator.credentials) {
      throw new Error(labels.webauthn);
    }
    if (webauthnHint) webauthnHint.classList.remove("hidden");
    const publicKey = (started.options && started.options.publicKey) || {};
    let credential;
    try {
      credential = await navigator.credentials.get({ publicKey: requestOptions(publicKey) });
    } catch (error) {
      throw new Error(labels.webauthn);
    }
    const result = await S.jsonPost("/api/auth/login/webauthn", {
      challenge_id: started.challenge_id,
      credential: publicKeyToJson(credential),
    });
    finishLogin(result && result.user);
  }

  // Passwortloser Login (Passkey). Benutzername ist Pflicht.
  async function runPasskey() {
    clearError();
    if (!window.PublicKeyCredential || !navigator.credentials) {
      showError(S.t("login.passkey_unsupported"));
      return;
    }
    const username = usernameInput.value.trim();
    if (!username) {
      markUsernameRequired();
      return;
    }
    clearUsernameMark();
    if (passkeyConfirm) passkeyConfirm.disabled = true;
    if (passkeyButton) passkeyButton.disabled = true;
    try {
      const started = await S.api("/api/auth/webauthn/passwordless/begin", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username: username }),
      });
      const publicKey = (started.options && started.options.publicKey) || {};
      let credential;
      try {
        credential = await navigator.credentials.get({ publicKey: requestOptions(publicKey) });
      } catch (error) {
        throw new Error(S.t("login.passkey_failed"));
      }
      const result = await S.jsonPost("/api/auth/webauthn/passwordless/finish", {
        challenge_id: started.challenge_id,
        credential: publicKeyToJson(credential),
      });
      finishLogin(result && result.user);
    } catch (error) {
      showError(
        error && error.name === "NotAllowedError"
          ? S.t("login.passkey_failed")
          : error.message || S.t("login.passkey_failed")
      );
    } finally {
      if (passkeyConfirm) passkeyConfirm.disabled = false;
      if (passkeyButton) passkeyButton.disabled = false;
    }
  }

  async function submitRecovery() {
    const username = usernameInput.value.trim();
    const code = recoveryInput ? recoveryInput.value.trim() : "";
    if (!username) {
      markUsernameRequired();
      return;
    }
    clearUsernameMark();
    if (!code) {
      showError(labels.recoveryFailed);
      return;
    }
    const payload = { username: username, code: code };
    if (recoveryNeedsPassword) {
      const password = passwordInput.value;
      if (!password) {
        showError(labels.recoveryPasswordHint);
        return;
      }
      payload.password = password;
    }
    clearError();
    if (submitButton) submitButton.disabled = true;
    try {
      const response = await S.api("/api/auth/login/recovery", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (response && response.next === "password") {
        // Konto mit Passwort: jetzt das Passwortfeld einblenden.
        recoveryNeedsPassword = true;
        show(passwordField);
        showError(labels.recoveryPasswordHint);
        if (passwordInput) passwordInput.focus();
        return;
      }
      finishLogin(response && response.user);
    } catch (error) {
      showError(labels.recoveryFailed);
    } finally {
      if (submitButton) submitButton.disabled = false;
    }
  }

  form.addEventListener("submit", async function (event) {
    event.preventDefault();
    if (mode === "recovery") {
      await submitRecovery();
      return;
    }
    if (mode === "passkey") {
      await runPasskey();
      return;
    }
    // Passwort-Modus
    const username = usernameInput.value.trim();
    const password = passwordInput.value;
    if (!username || !password) {
      showError(labels.required);
      return;
    }
    clearError();
    clearUsernameMark();
    if (submitButton) {
      submitButton.disabled = true;
      submitButton.textContent = labels.submitting;
    }
    try {
      const totp = totpInput ? totpInput.value.trim() : "";
      const payload = { username: username, password: password };
      if (totp) payload.totp = totp;
      const response = await S.api("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (response && response.next === "webauthn") {
        await runWebAuthn(response);
        return;
      }
      finishLogin(response && response.user);
    } catch (error) {
      showLoginError(error.message);
    } finally {
      if (submitButton) {
        submitButton.disabled = false;
        submitButton.textContent = submitDefaultLabel;
      }
    }
  });

  async function configure() {
    try {
      await S.api("/api/auth/status");
    } catch (error) {
      hint.textContent = labels.unavailable + ": " + error.message;
    }
  }

  if (passkeyButton) {
    passkeyButton.addEventListener("click", function () {
      // Passwortfeld verschwindet sofort; fehlt der Benutzername, wird er markiert.
      setMode("passkey");
      if (!usernameInput.value.trim()) {
        markUsernameRequired();
        return;
      }
      void runPasskey();
    });
  }
  if (passkeyConfirm) passkeyConfirm.addEventListener("click", function () { void runPasskey(); });
  if (recoveryToggle) recoveryToggle.addEventListener("click", function () { setMode("recovery"); });
  if (backButton) backButton.addEventListener("click", function () { setMode("password"); });

  configure();
})();
