/* Anmeldung mit Benutzername und Passwort (optional 2FA). */
(function () {
  "use strict";
  const S = window.Smemo;
  const form = document.getElementById("login-form");
  const errorLine = document.getElementById("login-error");
  const hint = document.getElementById("login-hint");
  const totpField = document.getElementById("totp-field");
  const totpInput = document.getElementById("totp-input");
  const webauthnHint = document.getElementById("webauthn-hint");
  const passkeyButton = document.getElementById("passkey-login");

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
  const submitButton = form.querySelector('button[type="submit"]');
  // Server-rendered labels are available before the shared dictionary loads.
  const labels = form.dataset;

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

  form.addEventListener("submit", async function (event) {
    event.preventDefault();
    const username = document.getElementById("username-input").value.trim();
    const password = document.getElementById("password-input").value;
    if (!username || !password) {
      showError(labels.required);
      return;
    }
    clearError();
    if (submitButton) {
      submitButton.disabled = true;
      submitButton.dataset.label = submitButton.textContent;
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
        submitButton.textContent = submitButton.dataset.label;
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
    passkeyButton.addEventListener("click", async function () {
      clearError();
      if (!window.PublicKeyCredential || !navigator.credentials) {
        showError(S.t("login.passkey_unsupported"));
        return;
      }
      const username = document.getElementById("username-input").value.trim();
      passkeyButton.disabled = true;
      try {
        const started = await S.api("/api/auth/webauthn/passwordless/begin", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ username: username || null }),
        });
        if (started && started.multi_user === false) {
          finishLogin({});
          return;
        }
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
        passkeyButton.disabled = false;
      }
    });
  }

  configure();
})();
