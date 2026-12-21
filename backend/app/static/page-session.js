/* Session-Detail: Status, Player, Speaker, Transkript, Auswertung, Verlauf. */
(function () {
  "use strict";
  const S = window.Smemo;
  const root = document.getElementById("session-root");
  if (!root) return;
  const sessionId = root.dataset.sessionId;
  const player = document.getElementById("audio-player");
  const trackSelect = document.getElementById("audio-track");
  const speakerInput = document.getElementById("speaker-hint");
  const languageInput = document.getElementById("language-input");
  // Merkt sich, ob der Nutzer die Sprachauswahl selbst geändert hat – dann darf
  // das Polling die Auswahl nicht zurücksetzen (bis „Neu verarbeiten“).
  let languageTouched = false;
  let pollTimer = null;
  let promptsLoaded = false;
  let playingUntil = null;
  let playingRow = null;
  let currentSource = "";
  let sourceReady = null;
  let sourceOk = false;
  let lastData = null;
  let transcriptQuery = "";
  const reprocessButton = document.getElementById("reprocess-button");
  const wizardButton = document.getElementById("voice-wizard-button");
  const variantBar = document.getElementById("variant-bar");
  const variantSwitcher = document.getElementById("variant-switcher");
  const variantBadge = document.getElementById("variant-badge");
  // Neu verarbeiten ist nur sinnvoll, wenn sich Sprache oder Sprecherzahl
  // gegenüber dem letzten Durchlauf geändert haben – Eingabe live prüfen.
  if (speakerInput) {
    speakerInput.addEventListener("input", function () {
      if (lastData) updateActionButtons(lastData);
    });
  }
  // Ein-/Ausklappen bleibt auch nach einem Neuladen erhalten – pro Aufnahme
  // als Cookie (wie Sprache/Theme), siehe ``S.getCollapse``.
  const COLLAPSE_KEY = "transcript:" + sessionId;
  let transcriptCollapsed = false;
  try {
    transcriptCollapsed = S.getCollapse(COLLAPSE_KEY);
  } catch (error) {
    /* blockierte Cookies – Zustand bleibt nur im Speicher */
  }

  const ROLE_LABELS = {
    microphone: "Mikrofon (ich)",
    system: "System (andere)",
    mixed: "Mix-Spur",
    upload: "Datei",
  };

  function roleLabel(role) {
    return ROLE_LABELS[role] || (role || "Spur");
  }

  // Lautstärke: globaler Master (Standard 50 %) und je Sprecher (Standard 50 %).
  const VOLUME_KEY = "smemo:volume:" + sessionId;
  let masterVolume = 0.5;
  let speakerVolumes = {};
  try {
    const stored = JSON.parse(window.localStorage.getItem(VOLUME_KEY) || "{}");
    if (typeof stored.master === "number") masterVolume = Math.min(1, Math.max(0, stored.master));
    if (stored.bySpeaker && typeof stored.bySpeaker === "object") speakerVolumes = stored.bySpeaker;
  } catch (error) {
    /* Privatmodus/blockierter Speicher – Standardwerte bleiben */
  }

  function persistVolume() {
    try {
      window.localStorage.setItem(
        VOLUME_KEY,
        JSON.stringify({ master: masterVolume, bySpeaker: speakerVolumes })
      );
    } catch (error) {
      /* kein Fehler für die Seite */
    }
  }

  function volumeFor(speakerKey) {
    const value = speakerKey && speakerVolumes[speakerKey];
    return typeof value === "number" ? value : masterVolume;
  }

  function applyVolume(speakerKey) {
    player.volume = Math.min(1, Math.max(0, volumeFor(speakerKey)));
  }

  function playAt(seconds) {
    return ensureSource().then(function (ready) {
      if (!ready) return false;
      try {
        player.currentTime = Math.max(0, seconds);
      } catch (error) {
        /* Metadaten noch nicht bereit – play() startet danach */
      }
      return player.play().then(function () {
        return true;
      }).catch(function () {
        S.toast(S.t("session.playback_blocked"), "error");
        return false;
      });
    });
  }

  function seek(ms) {
    if (!currentSource) return;
    playingUntil = null;
    applyVolume();
    highlightPlaying();
    playAt(ms / 1000);
  }

  // Wechselt die Audiospur und wartet, bis sie abspielbar ist. Wichtig: Das
  // Element hat preload="none" – ohne load() lädt der Browser die neue Spur
  // nicht, "loadedmetadata" bleibt aus und die Wiedergabe bliebe stumm. Genau
  // das passierte beim Springen aus dem Transkript (mehrere Spuren).
  function setSource(value) {
    if (!value) return Promise.resolve(false);
    // Bereits geladene und funktionierende Quelle: Promise wiederverwenden.
    if (value === currentSource && sourceReady && sourceOk) return sourceReady;
    currentSource = value;
    sourceOk = false;
    sourceReady = new Promise(function (resolve) {
      function cleanup() {
        player.removeEventListener("loadedmetadata", onReady);
        player.removeEventListener("canplay", onReady);
        player.removeEventListener("error", onFail);
      }
      function onReady() {
        cleanup();
        sourceOk = true;
        resolve(true);
      }
      function onFail() {
        cleanup();
        resolve(false);
      }
      player.addEventListener("loadedmetadata", onReady);
      player.addEventListener("canplay", onReady);
      player.addEventListener("error", onFail);
      if (player.preload !== "auto") player.preload = "auto";
      player.src = "/api/sessions/" + sessionId + "/audio?track=" + encodeURIComponent(value);
      player.load();
    });
    return sourceReady;
  }

  function ensureSource() {
    if (!currentSource) return Promise.resolve(false);
    return setSource(currentSource);
  }

  function stopPlayback() {
    if (!player.paused) player.pause();
    playingUntil = null;
    highlightPlaying();
  }

  function isPlayingRow(row) {
    return Boolean(row) && row === playingRow && playingUntil !== null;
  }

  function speakerHintValue() {
    const raw = Number(speakerInput ? speakerInput.value : 0);
    if (!Number.isFinite(raw) || raw <= 0) return 0;
    return Math.min(20, Math.round(raw));
  }

  async function playRange(startMs, endMs, row, trackId, speakerKey) {
    if (!currentSource) { S.toast(S.t("session.no_audio"), "error"); return; }
    // Zweiter Klick auf denselben Abschnitt stoppt die Wiedergabe.
    if (isPlayingRow(row)) { stopPlayback(); return; }
    // Lautstärke des Sprechers dieses Abschnitts anwenden.
    applyVolume(speakerKey);
    // Mix bleibt Mix (beide Stimmen), sonst auf die Spur des Abschnitts wechseln.
    const target = trackId && currentSource !== "mix" ? trackId : currentSource;
    if (target !== currentSource) {
      // Auswahl im Player an die Spur des Abschnitts anpassen (falls vorhanden).
      if (trackSelect) {
        const known = Array.from(trackSelect.options).some(function (option) {
          return option.value === target;
        });
        if (known) trackSelect.value = target;
      }
      let ready = await setSource(target);
      if (!ready && trackSelect && trackSelect.querySelector('option[value="mix"]')) {
        // Spur nicht ladbar (z. B. Datei fehlt) -> auf den Mix ausweichen.
        trackSelect.value = "mix";
        ready = await setSource("mix");
      }
      if (!ready) {
        S.toast(S.t("session.audio_load_failed"), "error");
        return;
      }
    }
    playingUntil = Math.max(startMs / 1000 + 0.2, endMs / 1000);
    if (playingRow) playingRow.classList.remove("playing");
    playingRow = row || null;
    highlightPlaying();
    if (!(await playAt(startMs / 1000))) stopPlayback();
  }

  function highlightPlaying() {
    document.querySelectorAll("#transcript .transcript-row").forEach(function (row) {
      const active = Boolean(playingUntil) && row === playingRow;
      row.classList.toggle("playing", active);
      const button = row.querySelector(".play-button");
      if (button) {
        button.textContent = active ? "■" : "▶";
        button.title = active ? "Abschnitt stoppen" : "Abschnitt abspielen";
        button.classList.toggle("is-playing", active);
      }
    });
    if (!playingUntil && playingRow) {
      playingRow.classList.remove("playing");
      playingRow = null;
    }
  }

  player.addEventListener("timeupdate", function () {
    if (playingUntil !== null && player.currentTime >= playingUntil) {
      playingUntil = null;
      player.pause();
      highlightPlaying();
    }
  });
  player.addEventListener("pause", function () {
    if (playingUntil !== null) {
      playingUntil = null;
      highlightPlaying();
    }
  });
  player.addEventListener("ended", stopPlayback);

  // Globaler Lautstärkeregler (Standard 50 %). Setzt die Lautstärke für alle
  // Sprecher; einzelne Sprecher lassen sich im Sprecher-Panel feinjustieren.
  const volumeSlider = document.getElementById("speaker-volume");
  const volumeValue = document.getElementById("speaker-volume-value");

  function renderVolumeLabel() {
    const percent = Math.round(masterVolume * 100);
    if (volumeValue) volumeValue.textContent = percent + "%";
    if (volumeSlider) volumeSlider.value = String(percent);
  }

  player.volume = masterVolume;
  renderVolumeLabel();
  if (volumeSlider) {
    volumeSlider.addEventListener("input", function () {
      masterVolume = Math.min(1, Math.max(0, Number(volumeSlider.value) / 100));
      Object.keys(speakerVolumes).forEach(function (key) { speakerVolumes[key] = masterVolume; });
      player.volume = masterVolume;
      renderVolumeLabel();
      persistVolume();
      // Offene Sprecher-Regler angleichen.
      document.querySelectorAll('.speaker-card input[type="range"]').forEach(function (input) {
        input.value = String(Math.round(masterVolume * 100));
        const label = input.parentElement && input.parentElement.querySelector(".volume-value");
        if (label) label.textContent = Math.round(masterVolume * 100) + "%";
      });
    });
  }

  function renderTrackSelect(data) {
    const tracks = (data.tracks || []).filter(function (track) { return track.has_wav; });
    const previous = trackSelect.value || currentSource;
    const options = [];
    if (tracks.length > 1) options.push({ value: "mix", text: S.t("session.all_tracks_mix") });
    tracks.forEach(function (track) {
      options.push({ value: track.id, text: roleLabel(track.role) });
    });
    trackSelect.replaceChildren();
    options.forEach(function (option) {
      trackSelect.appendChild(S.el("option", { value: option.value, text: option.text }));
    });
    trackSelect.disabled = options.length <= 1;
    const fallback = tracks.length > 1 ? "mix" : (tracks[0] ? tracks[0].id : "");
    const wanted = options.some(function (item) { return item.value === previous; })
      ? previous
      : fallback;
    if (wanted) trackSelect.value = wanted;
    if (wanted && wanted !== currentSource) {
      setSource(wanted).then(function (ready) {
        if (ready || wanted !== "mix" || !tracks.length) return;
        // Mix nicht ladbar -> erste echte Spur versuchen.
        trackSelect.value = tracks[0].id;
        setSource(tracks[0].id);
      });
    }
    player.classList.toggle("hidden", !tracks.length);
  }

  trackSelect.addEventListener("change", function () {
    stopPlayback();
    setSource(trackSelect.value).then(function (ready) {
      if (!ready) S.toast(S.t("session.track_load_failed"), "error");
    });
  });

  // Transkript: Suche und Ein-/Ausklappen (Zustand bleibt beim Polling erhalten).
  function persistCollapsed() {
    try {
      S.setCollapse(COLLAPSE_KEY, transcriptCollapsed);
    } catch (error) {
      /* blockierte Cookies – kein Fehler für die Seite */
    }
  }

  const transcriptSearch = document.getElementById("transcript-search");
  if (transcriptSearch) {
    transcriptSearch.addEventListener("input", function () {
      transcriptQuery = transcriptSearch.value.trim();
      // Beim Suchen automatisch ausklappen – sonst sieht man keine Treffer.
      if (transcriptQuery && transcriptCollapsed) {
        transcriptCollapsed = false;
        persistCollapsed();
      }
      if (lastData) renderTranscript(lastData);
      else updateTranscriptUi(0, 0);
    });
  }

  const transcriptToggle = document.getElementById("transcript-toggle");
  if (transcriptToggle) {
    transcriptToggle.addEventListener("click", function () {
      transcriptCollapsed = !transcriptCollapsed;
      persistCollapsed();
      if (lastData) renderTranscript(lastData);
      else updateTranscriptUi(0, 0);
    });
  }

  const LANGUAGE_FLAGS = {
    de: "🇩🇪", gsw: "🇨🇭", en: "🇬🇧", fr: "🇫🇷", it: "🇮🇹", es: "🇪🇸",
    pt: "🇵🇹", nl: "🇳🇱", pl: "🇵🇱", tr: "🇹🇷", ru: "🇷🇺", uk: "🇺🇦",
    zh: "🇨🇳", ja: "🇯🇵", ar: "🇸🇦",
  };

  // Feste Sprachen für das Bestätigungs-Modal (gleiche Liste wie auf der Übersicht).
  const FIXED_LANGUAGES = [
    { code: "de", flag: "🇩🇪", label: "Deutsch" },
    { code: "gsw", flag: "🇨🇭", label: "Schweizerdeutsch (Mundart)" },
    { code: "en", flag: "🇬🇧", label: "Englisch" },
    { code: "fr", flag: "🇫🇷", label: "Französisch" },
    { code: "it", flag: "🇮🇹", label: "Italienisch" },
    { code: "es", flag: "🇪🇸", label: "Spanisch" },
    { code: "pt", flag: "🇵🇹", label: "Portugiesisch" },
    { code: "nl", flag: "🇳🇱", label: "Niederländisch" },
    { code: "pl", flag: "🇵🇱", label: "Polnisch" },
    { code: "tr", flag: "🇹🇷", label: "Türkisch" },
    { code: "ru", flag: "🇷🇺", label: "Russisch" },
    { code: "uk", flag: "🇺🇦", label: "Ukrainisch" },
    { code: "zh", flag: "🇨🇳", label: "Chinesisch" },
    { code: "ja", flag: "🇯🇵", label: "Japanisch" },
    { code: "ar", flag: "🇸🇦", label: "Arabisch" },
  ];

  // Select-Wert -> Backend-Felder (feste Codes sind immer einsprachig).
  function parseLanguage(value) {
    const text = String(value || "");
    if (text === "auto:multi") return { language: "", mode: "multi" };
    if (text.indexOf("auto:") === 0) return { language: "", mode: "single" };
    return { language: text, mode: "single" };
  }

  // Wert der Auswahl aus der Session ableiten (Code hat Vorrang vor dem Modus).
  function languageValueFromSession(session) {
    const code = String((session && session.language) || "").trim().toLowerCase();
    if (code) return code;
    return (session && session.language_mode === "multi") ? "auto:multi" : "auto:single";
  }

  function selectedLanguage() {
    return parseLanguage(languageInput ? languageInput.value : "");
  }

  // -- Erweiterte STT-Vorgabe (Debug/Test) ----------------------------------
  // Alle Regler stehen auf „auto“; nur explizit gewählte Werte werden gesendet.
  let sttTouched = false;
  const STT_CONTROL_IDS = [
    "stt-quality", "stt-model", "stt-device", "stt-compute", "stt-beam",
    "stt-words", "stt-parallel", "stt-refine", "stt-postprocess",
    "stt-postprocess-provider", "stt-postprocess-model",
    "stt-postprocess-confidence",
  ];

  function collectSessionStt() {
    const value = function (id) {
      const element = document.getElementById(id);
      return element ? element.value : "auto";
    };
    const stt = {};
    const quality = value("stt-quality");
    if (quality && quality !== "auto") stt.quality = quality;
    const model = value("stt-model");
    if (model && model !== "auto") stt.model = model;
    const device = value("stt-device");
    if (device && device !== "auto") stt.device = device;
    const compute = value("stt-compute");
    if (compute && compute !== "auto") stt.compute_type = compute;
    const beam = value("stt-beam");
    if (beam && beam !== "auto") stt.beam_size = Number(beam);
    const words = value("stt-words");
    if (words === "true") stt.word_timestamps = true;
    else if (words === "false") stt.word_timestamps = false;
    const parallel = document.getElementById("stt-parallel");
    if (parallel && parallel.checked) stt.parallel_tracks = true;
    const refine = document.getElementById("stt-refine");
    if (refine && refine.checked) stt.refine = true;
    // Ein Häkchen „KI-Nachbearbeitung“ steuert Text-Korrektur UND Sprecher-Nachbearbeitung.
    const postprocess = document.getElementById("stt-postprocess");
    if (postprocess) {
      stt.postprocess = postprocess.checked;
      stt.postprocess_speakers = postprocess.checked;
    }
    const postprocessProvider = value("stt-postprocess-provider");
    if (postprocessProvider) stt.postprocess_provider = postprocessProvider;
    const postprocessModel = value("stt-postprocess-model");
    if (postprocessModel) stt.postprocess_model = postprocessModel;
    const postprocessConfidence = value("stt-postprocess-confidence");
    if (postprocessConfidence !== "" && postprocessConfidence != null) {
      const number = Number(postprocessConfidence);
      if (!Number.isNaN(number)) stt.postprocess_min_confidence = number;
    }
    return stt;
  }

  function applySessionStt(stt, defaults) {
    const data = stt || {};
    const fallback = defaults || {};
    const set = function (id, value) {
      const element = document.getElementById(id);
      if (element) element.value = value;
    };
    const setSelect = function (id, value) {
      const element = document.getElementById(id);
      if (!element) return;
      const text = value || "";
      if (text && !Array.from(element.options).some(function (option) { return option.value === text; })) {
        element.appendChild(S.el("option", { value: text, text: text }));
      }
      element.value = text;
    };
    set("stt-quality", data.quality || "auto");
    set("stt-model", data.model || "auto");
    set("stt-device", data.device || "auto");
    set("stt-compute", data.compute_type || "auto");
    set("stt-beam", data.beam_size ? String(data.beam_size) : "auto");
    set("stt-words", data.word_timestamps === true ? "true"
      : data.word_timestamps === false ? "false" : "auto");
    const parallel = document.getElementById("stt-parallel");
    if (parallel) parallel.checked = !!data.parallel_tracks;
    const refine = document.getElementById("stt-refine");
    if (refine) refine.checked = !!data.refine;
    const postprocess = document.getElementById("stt-postprocess");
    if (postprocess) {
      // Vorgabe, sonst effektiver Standard (ein Häkchen für Text + Sprecher).
      const on = data.postprocess !== undefined ? data.postprocess
        : data.postprocess_speakers !== undefined ? data.postprocess_speakers
        : (fallback.postprocess || fallback.postprocess_speakers);
      postprocess.checked = !!on;
    }
    setSelect("stt-postprocess-provider", data.postprocess_provider || "");
    setSelect("stt-postprocess-model", data.postprocess_model || "");
    const confidence = document.getElementById("stt-postprocess-confidence");
    if (confidence) {
      confidence.value = data.postprocess_min_confidence != null
        ? String(data.postprocess_min_confidence) : "";
    }
  }

  STT_CONTROL_IDS.forEach(function (id) {
    const element = document.getElementById(id);
    if (!element) return;
    element.addEventListener("change", function () {
      sttTouched = true;
      if (lastData) updateActionButtons(lastData);
    });
  });

  // Kleines Sprach-Chip pro Abschnitt (nur im mehrsprachigen Modus sinnvoll).
  function languageChip(code) {
    const key = String(code || "").trim().toLowerCase();
    if (!key) return null;
    const flag = LANGUAGE_FLAGS[key] || "";
    return S.el("span", {
      class: "badge",
      title: key.toUpperCase(),
      text: (flag ? flag + " " : "") + key.toUpperCase(),
    });
  }

  // Bestätigungs-Modal: Beim Umschalten auf „automatisch“ kann die Sprache
  // direkt festgelegt werden (schneller). Ohne Auswahl bleibt es automatisch.
  let languageModal = null;
  let languageModalSelect = null;

  function buildLanguageModal() {
    if (languageModal) return;
    languageModalSelect = S.el("select", {});
    languageModalSelect.appendChild(S.el("option", {
      value: "", text: S.t("lang.confirm_default", "Automatisch lassen"),
    }));
    FIXED_LANGUAGES.forEach(function (item) {
      languageModalSelect.appendChild(S.el("option", {
        value: item.code, text: item.flag + " " + item.label,
      }));
    });
    const card = S.el("div", { class: "modal-card" },
      S.el("header", { class: "modal-head" },
        S.el("strong", { text: S.t("lang.confirm_title") })
      ),
      S.el("p", { class: "muted", text: S.t("lang.confirm_hint") }),
      S.el("label", {}, S.t("session.language_label", "Sprache"), languageModalSelect),
      S.el("div", { class: "row wrap mt-12" },
        S.el("button", {
          type: "button", class: "button primary", text: S.t("lang.confirm_use"),
          onclick: function () {
            const value = languageModalSelect.value;
            if (value && languageInput) {
              languageInput.value = value;
              languageTouched = true;
              if (lastData) updateActionButtons(lastData);
            }
            closeLanguageModal();
          },
        }),
        S.el("button", {
          type: "button", class: "button ghost", text: S.t("lang.confirm_keep"),
          onclick: closeLanguageModal,
        })
      )
    );
    languageModal = S.el("div", {
      class: "modal hidden", role: "dialog", "aria-modal": "true",
    }, card);
    languageModal.addEventListener("mousedown", function (event) {
      if (event.target === languageModal) closeLanguageModal();
    });
    document.body.appendChild(languageModal);
  }

  function openLanguageModal() {
    buildLanguageModal();
    if (languageModalSelect) languageModalSelect.value = "";
    languageModal.classList.remove("hidden");
  }

  function closeLanguageModal() {
    if (languageModal) languageModal.classList.add("hidden");
  }

  if (languageInput) {
    languageInput.addEventListener("change", function () {
      languageTouched = true;
      if (String(languageInput.value).indexOf("auto:") === 0) openLanguageModal();
      if (lastData) updateActionButtons(lastData);
    });
  }
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && languageModal && !languageModal.classList.contains("hidden")) {
      closeLanguageModal();
    }
  });

  function describeLanguage(session, report) {
    const info = report || {};
    const detected = session.detected_language || info.resolved || "";
    if (!detected) {
      const requested = session.language || "";
      if (!requested) {
        const key = session.language_mode === "multi" ? "lang.auto_multi" : "lang.auto_single";
        return "🌐 " + S.t(key, S.t("lang.auto"));
      }
      return (LANGUAGE_FLAGS[requested] ? LANGUAGE_FLAGS[requested] + " " : "") + requested.toUpperCase();
    }
    let text = (LANGUAGE_FLAGS[detected] ? LANGUAGE_FLAGS[detected] + " " : "") + (info.label || detected.toUpperCase());
    if (info.dialect && info.dialect.swiss) text += " (Mundart erkannt)";
    const top = (info.languages || [])
      .slice(0, 3)
      .map(function (item) {
        const share = Math.round((item.probability || 0) * 100);
        return item.label + (share ? " " + share + "%" : "");
      });
    if (top.length) text += " – " + top.join(", ");
    return text;
  }

  // KI-Titelvorschlag unter dem Titel anzeigen (Übernehmen/Ablehnen).
  function renderTitleSuggestion(session) {
    const box = document.getElementById("title-suggestion");
    if (!box) return;
    const suggested = (session && session.suggested_title) || "";
    const show = !!suggested && suggested !== (session && session.title);
    box.classList.toggle("hidden", !show);
    const value = document.getElementById("title-suggestion-value");
    if (value && show) value.textContent = suggested;
  }

  function renderMeta(data) {
    const session = data.session;
    document.getElementById("session-title").textContent = session.title || S.t("index.untitled");
    renderTitleSuggestion(session);
    const badge = document.getElementById("session-status");
    badge.className = S.badgeClass(session.status);
    badge.textContent = S.statusLabel(session.status);
    document.getElementById("session-meta").textContent = [
      "Dauer: " + S.formatDuration(session.duration_ms),
      "Sprache: " + describeLanguage(session, data.language_report),
      "Quelle: " + (session.source === "capture" ? "Aufnahme (" + session.capture_source + ")" : "Upload"),
      "Sprechertrennung: " + (session.diarization_used ? "aktiv" : "inaktiv"),
      "Sprecher-Vorgabe: " + (session.speaker_count ? session.speaker_count : "automatisch"),
      "Erstellt: " + (session.created_at || "").replace("T", " ").slice(0, 16),
    ].join(" · ");

    // Vorgabe nur setzen, wenn der Nutzer gerade nicht tippt.
    if (speakerInput && document.activeElement !== speakerInput) {
      speakerInput.value = session.speaker_count ? String(session.speaker_count) : "";
    }

    // Sprachauswahl nur setzen, solange der Nutzer sie nicht selbst geändert hat.
    if (languageInput && !languageTouched) {
      languageInput.value = languageValueFromSession(session);
    }

    // STT-Regler nur setzen, solange der Nutzer sie nicht selbst geändert hat.
    if (!sttTouched) {
      applySessionStt(
        (data.stt && data.stt.configured) || {},
        (data.stt && data.stt.effective) || {}
      );
    }
    const sttInfo = document.getElementById("stt-session-info");
    if (sttInfo) {
      const info = data.stt || {};
      const parts = [];
      const eff = info.effective || {};
      if (eff.model) {
        parts.push(S.t("stt.effective") + ": " + eff.model + " · " + eff.device + "/" + eff.compute_type);
      }
      if (info.configured && Object.keys(info.configured).length) {
        parts.push(S.t("stt.configured") + ": " + Object.keys(info.configured).join(", "));
      }
      sttInfo.textContent = parts.join(" · ");
    }

    const stageLine = document.getElementById("stage-line");
    if (stageLine) {
      stageLine.textContent = session.stage_message || "";
      stageLine.classList.toggle("hidden", !session.stage_message);
    }

    const errorLine = document.getElementById("error-line");
    errorLine.textContent = session.error || "";
    errorLine.classList.toggle("hidden", !session.error);
    renderProgress(data);
    renderTrackSelect(data);

    document.querySelectorAll("a.export-link").forEach(function (link) {
      link.href = "/api/sessions/" + sessionId + "/export?format=" + link.dataset.format;
    });
    document.getElementById("segment-count").textContent = (data.segments || []).length + " " + S.t("index.table_segments");
    updateActionButtons(data);
  }

  const STAGE_ORDER = ["preparing", "transcribing", "diarizing", "analyzing", "completed"];

  function renderProgress(data) {
    const session = data.session;
    const analyses = data.analyses || [];
    const runningAnalysis = analyses.filter(function (item) {
      return item.status === "running" || item.status === "queued";
    }).slice(-1)[0];
    const panel = document.getElementById("progress-panel");
    if (!panel) return;

    const cancelButton = document.getElementById("cancel-analysis");
    if (cancelButton) {
      cancelButton.classList.toggle("hidden", !runningAnalysis);
      cancelButton.onclick = runningAnalysis
        ? function () { cancelAnalysis(runningAnalysis); }
        : null;
    }

    const status = session.status;
    const busyStatuses = ["uploaded", "queued", "preparing", "transcribing", "diarizing", "capturing"];
    const active = busyStatuses.indexOf(status) !== -1 || Boolean(runningAnalysis);
    if (!active) {
      panel.classList.add("hidden");
      return;
    }
    panel.classList.remove("hidden");

    const progress = Number(session.progress || 0);
    const fill = document.getElementById("progress-fill");
    const bar = document.getElementById("progress-bar");
    const percent = document.getElementById("progress-percent");
    const title = document.getElementById("progress-title");
    const detail = document.getElementById("progress-detail");

    let step = "preparing";
    let headline = S.t("session.processing");
    let subline = session.stage_message || "";

    if (status === "capturing") {
      step = "transcribing";
      headline = S.t("session.capturing_live");
      subline = S.t("session.capturing_sub");
    } else if (status === "uploaded" || status === "queued") {
      step = "preparing";
      const queue = data.queue;
      if (queue && queue.waiting) {
        if (queue.paused) {
          headline = S.t("session.queue_paused");
        } else if (queue.position) {
          headline = S.t("session.queue_position").replace("{position}", queue.position);
        } else {
          headline = S.t("session.in_queue");
        }
        if (queue.priority) {
          subline = S.t("session.queue_priority").replace("{priority}", queue.priority);
        }
      } else {
        headline = S.t("session.in_queue");
      }
    } else if (status === "preparing") {
      step = "preparing";
      headline = S.t("session.preparing_audio");
    } else if (status === "transcribing") {
      step = "transcribing";
      headline = S.t("session.transcribing_live");
      subline = subline || "Audio: " + S.formatDuration(session.duration_ms);
    } else if (status === "diarizing") {
      step = "diarizing";
      headline = S.t("session.diarizing_live");
      subline = subline || S.t("session.diarizing_sub");
    } else if (status === "completed" && runningAnalysis) {
      step = "analyzing";
      headline = runningAnalysis.status === "queued"
        ? S.t("session.in_queue")
        : S.t("session.analyzing_live");
      subline = runningAnalysis.title || runningAnalysis.template_key || "";
    }

    title.textContent = headline;
    detail.textContent = subline;
    // Diarisierung läuft jetzt parallel zur Transkription und hat keinen echten
    // Prozentwert – daher animierter Balken + „…“ statt einer festen Zahl.
    const indeterminate = step === "analyzing" || step === "diarizing" || status === "capturing";
    percent.textContent = indeterminate ? "…" : progress + " %";

    if (indeterminate) {
      bar.classList.add("indeterminate");
      fill.style.width = "100%";
    } else {
      bar.classList.remove("indeterminate");
      fill.style.width = Math.max(2, Math.min(100, progress)) + "%";
    }

    const currentIndex = STAGE_ORDER.indexOf(step);
    const allDone = status === "completed" && !runningAnalysis;
    document.querySelectorAll("#progress-steps li").forEach(function (item) {
      const index = STAGE_ORDER.indexOf(item.dataset.step);
      item.classList.toggle("done", allDone || index < currentIndex);
      item.classList.toggle("active", !allDone && index === currentIndex);
    });
  }

  function speakerIndex(data) {
    // Cluster werden je Person (cluster_key) gruppiert: eine Zeile pro Spur.
    // Verwaiste Stimmen (kein Abschnitt mehr, z. B. nach dem Umhängen im
    // Transkript) bleiben ohne Eintrag – sonst zeigt der Assistent dieselbe
    // Person erneut.
    const spoken = new Set(
      (data.segments || []).map(function (segment) { return segment.speaker_key; }).filter(Boolean)
    );
    const byKey = new Map();
    (data.clusters || []).forEach(function (cluster) {
      if (spoken.size && !spoken.has(cluster.cluster_key)) return;
      const entry = byKey.get(cluster.cluster_key) || {
        key: cluster.cluster_key,
        label: cluster.label,
        clusterId: cluster.id,
        profileId: cluster.profile_id,
        personId: cluster.person_id,
        suggestion: cluster.suggested_profile_id,
        sampleMs: cluster.voice_sample_ms,
        duration: 0,
        segments: 0,
        hasEmbedding: false,
        tracks: 0,
      };
      entry.duration += cluster.duration_ms || 0;
      entry.segments += cluster.segment_count || 0;
      entry.tracks += 1;
      entry.hasEmbedding = entry.hasEmbedding || Boolean(cluster.embedding_path);
      byKey.set(cluster.cluster_key, entry);
    });
    return Array.from(byKey.values());
  }

  function renderSpeakers(data) {
    const container = document.getElementById("speaker-list");
    container.replaceChildren();
    const speakers = speakerIndex(data);
    if (!speakers.length) {
      container.appendChild(S.el("p", { class: "muted", text: S.t("session.no_speaker_profiles") }));
      return;
    }
    const suggestions = speakers.some(s => s.suggestion)
      ? S.api("/api/profiles").then(data => data.profiles || []).catch(() => [])
      : null;
    speakers.forEach(function (speaker) {
      const input = S.el("input", { type: "text", value: speaker.label || "", maxlength: "80" });
      const remember = S.el("input", { type: "checkbox" });
      remember.disabled = !speaker.hasEmbedding || (speaker.sampleMs != null && speaker.sampleMs < 1500);
      let selected = speaker.profileId || null;
      input.addEventListener("input", function () {
        selected = null;
        remember.checked = false;
      });
      const hint = S.el("button", { type: "button", class: "button ghost hidden" });
      if (speaker.suggestion && suggestions) {
        suggestions.then(function (profiles) {
          const profile = profiles.find(p => p.id === speaker.suggestion);
          if (!profile) return;
          hint.textContent = S.t("session.voice_suggestion") + " " + profile.name;
          hint.classList.remove("hidden");
          hint.onclick = function () {
            input.value = profile.name;
            remember.checked = false;
            selected = profile.id;
            input.focus();
          };
        });
      }

      const save = S.el("button", {
        class: "button primary", type: "button", text: S.t("session.save_name"),
        onclick: async function () {
          const name = input.value.trim();
          if (!name) { S.toast(S.t("session.name_required"), "error"); return; }
          try {
            const learn = remember.checked;
            const updated = await S.jsonPost("/api/sessions/" + sessionId + "/speakers/" + speaker.clusterId,
              { label: name, remember: learn, profile_id: learn ? null : selected }, "PATCH");
            const saved = updated.clusters.find(c => c.id === speaker.clusterId);
            if (learn && !saved?.profile_id) S.toast(S.t("session.voice_unavailable"), "error");
            else S.toast(S.t(learn ? "session.name_saved" : "session.name_saved_plain"), "ok");
            load();
          } catch (error) { S.toast(error.message, "error"); }
        },
      });

      const others = speakers.filter(function (item) { return item.key !== speaker.key; });
      const mergeSelect = S.el("select", { class: "speaker-select" });
      others.forEach(function (other) {
        mergeSelect.appendChild(S.el("option", { value: other.clusterId, text: "… " + other.label }));
      });
      const mergeButton = S.el("button", {
        class: "button ghost", type: "button", text: S.t("session.merge"),
        disabled: others.length ? null : "disabled",
        onclick: async function () {
          if (!mergeSelect.value) return;
          try {
            await S.jsonPost("/api/sessions/" + sessionId + "/speakers/merge",
              { source_cluster_id: speaker.clusterId, target_cluster_id: mergeSelect.value });
            S.toast(S.t("session.merged"), "ok");
            load();
          } catch (error) { S.toast(error.message, "error"); }
        },
      });

      const volPercent = Math.round(volumeFor(speaker.key) * 100);
      const volValue = S.el("span", { class: "muted volume-value", text: volPercent + "%" });
      const volInput = S.el("input", {
        type: "range", min: "0", max: "100", step: "1", value: String(volPercent),
        "aria-label": S.t("session.volume"),
        oninput: function () {
          const value = Math.min(1, Math.max(0, Number(volInput.value) / 100));
          speakerVolumes[speaker.key] = value;
          volValue.textContent = Math.round(value * 100) + "%";
          persistVolume();
        },
      });
      const volLabel = S.el("label", { class: "inline-check volume-control", title: S.t("session.volume") },
        S.el("span", { text: "🔊", "aria-hidden": "true" }), volInput, volValue);

      container.appendChild(S.el("div", { class: "speaker-card" },
        input,
        hint,
        S.el("label", { class: "inline-check" }, remember, S.el("span", { text: S.t("session.remember_voice") })),
        save,
        mergeSelect,
        mergeButton,
        volLabel,
        S.el("span", {
          class: "muted",
          text: S.formatDuration(speaker.duration) + " · " + speaker.segments + " " + S.t("session.segments_word")
            + (speaker.tracks > 1 ? " · " + speaker.tracks + " " + S.t("session.tracks") : "")
            + (speaker.profileId ? " · " + S.t("session.profile_linked") : ""),
        })
      ));
    });
  }

  function confidenceBadge(value) {
    const percent = Math.max(0, Math.min(100, Math.round(Number(value) || 0)));
    return S.el("span", {
      class: "badge",
      text: S.t("session.ai_confidence") + " " + percent + "%",
    });
  }

  // KI-Vorschläge (Name/Rolle + Zusammenführen) unterhalb der Sicherheitsschwelle.
  function renderSuggestions(data) {
    const panel = document.getElementById("ai-suggestions");
    const container = document.getElementById("ai-suggestion-list");
    if (!panel || !container) return;
    const byKey = new Map(speakerIndex(data || {}).map(function (s) { return [s.key, s]; }));
    const rows = [];
    (data.clusters || []).forEach(function (cluster) {
      const key = cluster.cluster_key;
      if (!byKey.has(key)) return;
      if (rows.some(function (row) { return row.kind === "name" && row.key === key; })) return;
      if (!cluster.suggested_label && !cluster.suggested_role) return;
      rows.push({
        kind: "name", key: key, clusterId: cluster.id,
        name: cluster.suggested_label || "", role: cluster.suggested_role || "",
        confidence: cluster.suggestion_confidence, label: byKey.get(key).label || key,
      });
    });
    (data.merge_suggestions || []).forEach(function (item) {
      const source = byKey.get(item.source_key);
      const target = byKey.get(item.target_key);
      if (!source || !target) return;
      rows.push({ kind: "merge", id: item.id, source: source, target: target, confidence: item.confidence });
    });
    const segmentsById = new Map((data.segments || []).map(function (s) { return [s.id, s]; }));
    (data.segment_suggestions || []).forEach(function (item) {
      const segment = segmentsById.get(item.segment_id);
      const target = byKey.get(item.target_key);
      if (!segment || !target) return;
      rows.push({
        kind: "segment", id: item.id, segment: segment, target: target,
        confidence: item.confidence,
      });
    });
    if (!rows.length) {
      panel.classList.add("hidden");
      container.replaceChildren();
      return;
    }
    panel.classList.remove("hidden");
    container.replaceChildren();
    rows.forEach(function (row) {
      let text;
      let apply;
      let dismiss;
      if (row.kind === "name") {
        text = row.label + " → " + (row.name || row.label) + (row.role ? " (" + row.role + ")" : "");
        apply = S.el("button", {
          class: "button primary", type: "button", text: S.t("session.ai_apply"),
          onclick: async function () {
            try {
              await S.jsonPost("/api/sessions/" + sessionId + "/speakers/" + row.clusterId,
                { label: row.name || row.label, role: row.role || null }, "PATCH");
              S.toast(S.t("session.ai_applied"), "ok");
              load();
            } catch (error) { S.toast(error.message, "error"); }
          },
        });
        dismiss = S.el("button", {
          class: "button ghost", type: "button", text: S.t("session.ai_dismiss"),
          onclick: async function () {
            try {
              await S.api("/api/sessions/" + sessionId + "/speakers/" + row.clusterId + "/suggestion",
                { method: "DELETE" });
              S.toast(S.t("session.ai_dismissed"), "ok");
              load();
            } catch (error) { S.toast(error.message, "error"); }
          },
        });
      } else if (row.kind === "merge") {
        text = row.source.label + " " + S.t("session.ai_suggestion_merge") + " " + row.target.label;
        apply = S.el("button", {
          class: "button primary", type: "button", text: S.t("session.ai_apply"),
          onclick: async function () {
            try {
              await S.jsonPost("/api/sessions/" + sessionId + "/speakers/merge",
                { source_cluster_id: row.source.clusterId, target_cluster_id: row.target.clusterId });
              S.toast(S.t("session.merged"), "ok");
              load();
            } catch (error) { S.toast(error.message, "error"); }
          },
        });
        dismiss = S.el("button", {
          class: "button ghost", type: "button", text: S.t("session.ai_dismiss"),
          onclick: async function () {
            try {
              await S.api("/api/sessions/" + sessionId + "/speaker-merge-suggestions/" + row.id,
                { method: "DELETE" });
              S.toast(S.t("session.ai_dismissed"), "ok");
              load();
            } catch (error) { S.toast(error.message, "error"); }
          },
        });
      } else {
        const snippet = String(row.segment.text || "").slice(0, 60);
        text = S.t("session.ai_reassign") + ": „" + snippet + "“ → " + row.target.label;
        apply = S.el("button", {
          class: "button primary", type: "button", text: S.t("session.ai_apply"),
          onclick: async function () {
            try {
              await S.jsonPost("/api/sessions/" + sessionId + "/segments/" + row.segment.id,
                { cluster_id: row.target.clusterId }, "PATCH");
              S.toast(S.t("session.ai_reassigned"), "ok");
              load();
            } catch (error) { S.toast(error.message, "error"); }
          },
        });
        dismiss = S.el("button", {
          class: "button ghost", type: "button", text: S.t("session.ai_dismiss"),
          onclick: async function () {
            try {
              await S.api("/api/sessions/" + sessionId + "/segment-suggestions/" + row.id,
                { method: "DELETE" });
              S.toast(S.t("session.ai_dismissed"), "ok");
              load();
            } catch (error) { S.toast(error.message, "error"); }
          },
        });
      }
      container.appendChild(S.el("div", { class: "ai-suggestion" },
        S.el("span", { text: text }),
        confidenceBadge(row.confidence),
        apply,
        dismiss
      ));
    });
  }

  function segmentMatches(segment) {
    if (!transcriptQuery) return true;
    const haystack = ((segment.text || "") + " " + (segment.speaker_label || "")).toLowerCase();
    return haystack.indexOf(transcriptQuery.toLowerCase()) !== -1;
  }

  // Treffer im Text hervorheben (CSP-konform über DOM-Knoten, kein innerHTML).
  function highlightedText(text) {
    const span = S.el("span", { class: "transcript-text" });
    const source = String(text || "");
    const needle = transcriptQuery.toLowerCase();
    if (!needle) {
      span.textContent = source;
      return span;
    }
    const lower = source.toLowerCase();
    let position = 0;
    let index = lower.indexOf(needle, position);
    while (index !== -1) {
      if (index > position) {
        span.appendChild(document.createTextNode(source.slice(position, index)));
      }
      span.appendChild(S.el("mark", { text: source.slice(index, index + needle.length) }));
      position = index + needle.length;
      index = lower.indexOf(needle, position);
    }
    if (position < source.length) {
      span.appendChild(document.createTextNode(source.slice(position)));
    }
    return span;
  }

  function updateTranscriptUi(total, shown) {
    const toggle = document.getElementById("transcript-toggle");
    if (toggle) {
      toggle.textContent = transcriptCollapsed ? "Ausklappen" : "Einklappen";
      toggle.setAttribute("aria-expanded", transcriptCollapsed ? "false" : "true");
    }
    const counter = document.getElementById("transcript-match-count");
    if (counter) {
      counter.textContent = transcriptQuery ? shown + " von " + total + " Abschnitten" : "";
    }
    const container = document.getElementById("transcript");
    if (container) container.classList.toggle("hidden", transcriptCollapsed);
  }

  function sourceTimestamp() {
    const match = /^#t=(\d+)$/.exec(window.location.hash);
    const ms = match ? Number(match[1]) : null;
    return Number.isSafeInteger(ms) ? ms : null;
  }

  let pendingJump = sourceTimestamp() !== null;
  window.addEventListener("hashchange", function () {
    pendingJump = sourceTimestamp() !== null;
    if (lastData) renderTranscript(lastData);
  });

  function sourceSegment(segments, ms) {
    if (ms === null) return null;
    // Prefer the precise start, then the containing or closest speech interval.
    let best = null;
    let distance = Infinity;
    for (const segment of segments) {
      if (segment.start_ms === ms) return segment;
      const gap = Math.max(segment.start_ms - ms, ms - (segment.end_ms ?? segment.start_ms), 0);
      if (gap < distance || (gap === distance && segment.start_ms > best.start_ms)) {
        best = segment;
        distance = gap;
      }
    }
    return segments.some(segment => segment.end_ms >= ms) ? best : null;
  }

  function renderTranscript(data) {
    const container = document.getElementById("transcript");
    if (!container) return;
    container.replaceChildren();
    const segments = data.segments || [];
    const speakers = speakerIndex(data);
    if (!segments.length) {
      container.appendChild(S.el("p", { class: "muted", text: "Noch kein Transkript vorhanden." }));
      updateTranscriptUi(0, 0);
      return;
    }
    const target = sourceSegment(segments, sourceTimestamp());
    if (pendingJump && target) {
      transcriptCollapsed = false;
      transcriptQuery = "";
      if (transcriptSearch) transcriptSearch.value = "";
    }
    const visible = segments.filter(segmentMatches);
    if (!visible.length) {
      container.appendChild(S.el("p", {
        class: "transcript-empty",
        text: S.t("session.no_transcript_match") + " \u201e" + transcriptQuery + "\u201c.",
      }));
      updateTranscriptUi(segments.length, 0);
      return;
    }
    visible.forEach(function (segment) {
      const row = S.el("div", {
        class: "transcript-row" + (segment.is_partial ? " partial" : ""),
        dataset: { segmentId: String(segment.id) },
      });

      // Abschnitt direkt abhören: springt zum Start, stoppt am Segmentende;
      // erneuter Klick auf denselben Abschnitt hält die Wiedergabe an.
      const playButton = S.el("button", {
        class: "play-button", type: "button", title: S.t("session.play_segment"),
        text: "▶",
        onclick: function () {
          playRange(segment.start_ms, segment.end_ms, row, segment.track_id, segment.speaker_key);
        },
      });

      const time = S.el("button", {
        class: "transcript-time", type: "button", title: S.t("session.play_from"),
        text: S.formatTimestamp(segment.start_ms),
        onclick: function () { seek(segment.start_ms); },
      });

      // Sprecher pro Abschnitt korrigieren (falls jemand anderes gesprochen hat).
      const select = S.el("select", { class: "speaker-select", title: S.t("session.speaker_of_segment") });
      speakers.forEach(function (speaker) {
        const option = S.el("option", { value: speaker.clusterId, text: speaker.label });
        if (speaker.key === segment.speaker_key) option.selected = true;
        select.appendChild(option);
      });
      if (!select.value) {
        select.insertBefore(
          S.el("option", { value: "", text: segment.speaker_label || "…" }),
          select.firstChild
        );
        select.value = "";
      }
      select.addEventListener("change", async function () {
        if (!select.value) return;
        try {
          await S.jsonPost("/api/sessions/" + sessionId + "/segments/" + segment.id,
            { cluster_id: select.value }, "PATCH");
          S.toast("Abschnitt neu zugeordnet.", "ok");
          load();
        } catch (error) { S.toast(error.message, "error"); }
      });

      row.append(playButton, time, select);
      // Im mehrsprachigen Modus die erkannte Sprache je Abschnitt zeigen.
      if (data.session.language_mode === "multi" && segment.language) {
        const chip = languageChip(segment.language);
        if (chip) row.appendChild(chip);
      }
      row.append(highlightedText(segment.text));
      if (segment === target) row.classList.add("source-target");
      container.appendChild(row);
    });
    highlightPlaying();
    updateTranscriptUi(segments.length, visible.length);
    if (pendingJump && target) {
      pendingJump = false;
      window.requestAnimationFrame(function () {
        const row = container.querySelector(".source-target");
        if (!row) return;
        row.tabIndex = -1;
        row.focus({ preventScroll: true });
        row.scrollIntoView({ block: "center" });
      });
    }
  }

  function renderAnalyses(data) {
    const container = document.getElementById("analysis-list");
    container.replaceChildren();
    const analyses = (data.analyses || []).slice().reverse();
    if (!analyses.length) {
      container.appendChild(S.el("p", { class: "muted", text: S.t("session.no_analysis") }));
      return;
    }
    analyses.forEach(function (analysis) {
      const done = analysis.status === "completed";
      const pendingLabel = analysis.status === "queued"
        ? S.t("dashboard.queue_waiting")
        : S.t("session.analysis_running");
      const header = S.el("header", {},
        S.el("strong", { text: analysis.title || analysis.template_key }),
        S.el("span", {
          class: done ? "badge badge-ok" : analysis.status === "failed" ? "badge badge-error" : "badge badge-warn",
          text: done ? S.t("status.completed") : analysis.status === "failed" ? S.t("common.error") : pendingLabel,
        })
      );
      const card = S.el("div", { class: "analysis-card" }, header);
      if (done && analysis.content) card.appendChild(S.renderMarkdown(analysis.content));
      else if (analysis.error) card.appendChild(S.el("p", { class: "error-line", text: analysis.error }));
      card.appendChild(analysisActions(analysis));
      card.appendChild(S.el("div", {
        class: "muted",
        text: S.t("session.provider") + ": " + (analysis.provider || "–")
          + " · " + S.t("session.model") + ": " + (analysis.model || "–")
          + " · " + S.formatDuration(analysis.duration_ms),
      }));
      container.appendChild(card);
      S.makeCollapsible(card, header);
    });
  }

  // Laufende Auswertung abbrechen – mit Sicherheitsabfrage vor dem Abbruch.
  async function cancelAnalysis(analysis) {
    const title = analysis.title || analysis.template_key || "KI-Auswertung";
    if (!window.confirm(S.t("session.confirm_abort_analysis") + " \u201e" + title + "\u201c?")) return;
    try {
      await S.jsonPost("/api/analyses/" + analysis.id + "/cancel", {});
      S.toast(S.t("session.analysis_cancelled"), "ok");
    } catch (error) {
      S.toast(S.t("session.analysis_cancel_failed") + ": " + error.message, "error");
    }
    load();
  }

  // Einzelne Auswertung löschen – mit Sicherheitsabfrage.
  async function deleteAnalysis(analysis) {
    const title = analysis.title || analysis.template_key || "KI-Auswertung";
    const question = analysis.status === "running"
      ? S.t("session.confirm_cancel_analysis") + " \u201e" + title + "\u201c?"
      : S.t("session.confirm_delete_analysis") + " \u201e" + title + "\u201c?";
    if (!window.confirm(question)) return;
    try {
      await S.jsonPost("/api/analyses/" + analysis.id, {}, "DELETE");
      S.toast(S.t("session.analysis_deleted"), "ok");
    } catch (error) {
      S.toast(S.t("session.delete_failed") + ": " + error.message, "error");
    }
    load();
  }

  // Aktionen einer Auswertung: Kopieren/Export, Abbrechen, Löschen.
  function analysisActions(analysis) {
    const actions = S.el("div", { class: "analysis-actions" });
    if (analysis.status === "completed" && analysis.content) {
      const copyButton = S.el("button", {
        class: "button ghost", type: "button", text: S.t("session.copy"),
        title: S.t("session.copy_title"),
        onclick: function () { copyAnalysis(analysis, copyButton); },
      });
      actions.appendChild(copyButton);
      const base = "/api/sessions/" + sessionId + "/analyses/" + analysis.id + "/export?format=";
      [
        { format: "pdf", text: "PDF", label: S.t("session.pdf_export") },
        { format: "docx", text: "Word", label: S.t("session.docx_export") },
      ].forEach(function (item) {
        actions.appendChild(S.el("a", {
          class: "button ghost",
          text: item.text,
          title: item.label,
          href: base + item.format,
        }));
      });
    }
    if (analysis.status === "running") {
      actions.appendChild(S.el("button", {
        class: "button danger", type: "button", text: S.t("session.analysis_cancel"),
        title: S.t("session.cancel_this_analysis"),
        onclick: function () { cancelAnalysis(analysis); },
      }));
    }
    actions.appendChild(S.el("button", {
      class: "button ghost", type: "button", text: S.t("common.delete"),
      title: S.t("session.analysis_delete_title"),
      onclick: function () { deleteAnalysis(analysis); },
    }));
    return actions;
  }

  async function copyAnalysis(analysis, button) {
    const title = analysis.title || analysis.template_key || S.t("session.analysis");
    const text = title + "\n\n" + (analysis.content || "");
    const label = button.textContent;
    try {
      await copyText(text);
      button.textContent = S.t("session.copied");
      S.toast(S.t("session.copy_ok"), "ok");
      window.setTimeout(function () { button.textContent = label; }, 1800);
    } catch (error) {
      S.toast(S.t("session.copy_failed") + ": " + error.message, "error");
    }
  }

  async function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return;
    }
    // Fallback für Browser ohne Clipboard-API (ältere Versionen, http://LAN).
    const helper = S.el("textarea", { class: "clipboard-helper", readonly: "" });
    helper.value = text;
    document.body.appendChild(helper);
    helper.select();
    const copied = document.execCommand && document.execCommand("copy");
    document.body.removeChild(helper);
    if (!copied) throw new Error(S.t("session.clipboard_unavailable"));
  }

  async function loadEvents() {
    try {
      const data = await S.api("/api/sessions/" + sessionId + "/events");
      const list = document.getElementById("event-list");
      list.replaceChildren();
      const events = data.events || [];
      if (!events.length) {
        list.appendChild(S.el("li", { class: "muted", text: S.t("session.no_events") }));
        return;
      }
      events.slice(0, 25).forEach(function (event) {
        const level = event.level === "error" ? "error" : event.level === "warning" ? "warn" : "";
        list.appendChild(S.el("li", { class: level },
          (event.created_at || "").replace("T", " ").slice(11, 19) + " – " + event.message));
      });
    } catch (error) { /* Verlauf ist optional */ }
  }

  let promptTemplates = [];
  let providers = [];

  async function loadProviders() {
    const providerSelect = document.getElementById("analysis-provider");
    try {
      const data = await S.api("/api/llm/providers");
      providers = data.providers || [];
      providerSelect.replaceChildren();
      providers.forEach(function (provider) {
        providerSelect.appendChild(S.el("option", {
          value: provider.name,
          text: provider.name + " (" + provider.type + ")"
            + (provider.available ? "" : " – " + S.t("settings.offline")),
        }));
      });
      if (data.default_provider) providerSelect.value = data.default_provider;
      await loadModels(providerSelect.value);
    } catch (error) {
      providerSelect.replaceChildren(S.el("option", { value: "", text: S.t("session.no_provider") }));
      document.getElementById("analysis-hint").textContent =
        S.t("session.providers_failed") + ": " + error.message;
    }
  }

  async function loadModels(providerName) {
    const modelSelect = document.getElementById("analysis-model");
    modelSelect.replaceChildren();
    const provider = providers.find(function (item) { return item.name === providerName; });
    const models = (provider && provider.models) || [];
    models.forEach(function (model) {
      modelSelect.appendChild(S.el("option", {
        value: model.id,
        text: model.id
          + (model.strength && model.strength !== "unbekannt" ? " · " + model.strength : "")
          + (model.installed === false ? " · Vorschlag (nicht installiert)" : ""),
      }));
    });
    const fallback = provider && provider.default_model;
    if (fallback && !models.some(function (item) { return item.id === fallback; })) {
      modelSelect.appendChild(S.el("option", { value: fallback, text: fallback + " (Standard)" }));
    }
    if (fallback) modelSelect.value = fallback;
  }

  // Modell/Provider für die KI-Nachbearbeitung (Debug) aus den geladenen Modellen.
  function fillPostprocessModels(providerSelect, modelSelect, providers, providerName, selected) {
    modelSelect.replaceChildren(
      S.el("option", { value: "", text: S.t("stt.postprocess_standard") })
    );
    const provider = providers.find(function (item) { return item.name === providerName; });
    ((provider && provider.models) || []).forEach(function (model) {
      modelSelect.appendChild(S.el("option", {
        value: model.id,
        text: model.id + (model.installed === false ? " · " + S.t("settings.suggestion_not_installed") : ""),
      }));
    });
    if (selected && !Array.from(modelSelect.options).some(function (o) { return o.value === selected; })) {
      modelSelect.appendChild(S.el("option", { value: selected, text: selected }));
    }
    modelSelect.value = selected || "";
  }

  async function loadPostprocessModels() {
    const providerSelect = document.getElementById("stt-postprocess-provider");
    const modelSelect = document.getElementById("stt-postprocess-model");
    if (!providerSelect || !modelSelect) return;
    try {
      const data = await S.api("/api/llm/providers");
      const providers = data.providers || [];
      providerSelect.replaceChildren(
        S.el("option", { value: "", text: S.t("stt.postprocess_standard") })
      );
      providers.forEach(function (provider) {
        providerSelect.appendChild(S.el("option", {
          value: provider.name,
          text: provider.name + " (" + provider.type + ")"
            + (provider.available ? "" : " – " + S.t("settings.offline")),
        }));
      });
      const preferred = data.default_provider || "";
      providerSelect.value = preferred;
      fillPostprocessModels(providerSelect, modelSelect, providers, preferred, "");
      providerSelect.addEventListener("change", function () {
        fillPostprocessModels(providerSelect, modelSelect, providers, providerSelect.value, "");
      });
      if (!sttTouched && lastData && lastData.stt) {
        applySessionStt(lastData.stt.configured || {}, lastData.stt.effective || {});
      }
    } catch (error) {
      /* Auswahl ist optional */
    }
  }

  async function loadPrompts() {
    if (promptsLoaded) return;
    try {
      const data = await S.api("/api/prompts");
      const select = document.getElementById("analysis-template");
      select.replaceChildren();
      promptTemplates = data.prompts || [];
      promptTemplates.forEach(function (prompt) {
        const suffix = prompt.source === "custom" ? " (eigen)" : "";
        select.appendChild(S.el("option", { value: prompt.key, text: prompt.title + suffix }));
      });
      select.addEventListener("change", async function () {
        const template = promptTemplates.find(function (item) { return item.key === select.value; });
        if (!template) return;
        if (template.provider) {
          const providerSelect = document.getElementById("analysis-provider");
          if (providers.some(function (item) { return item.name === template.provider; })) {
            providerSelect.value = template.provider;
            await loadModels(template.provider);
          }
        }
        if (template.model) {
          const modelSelect = document.getElementById("analysis-model");
          if (!Array.from(modelSelect.options).some(function (item) { return item.value === template.model; })) {
            modelSelect.appendChild(S.el("option", {
              value: template.model,
              text: template.model + " (Template)",
            }));
          }
          modelSelect.value = template.model;
        }
        const categories = template.categories || [];
        document.getElementById("analysis-hint").textContent = categories.length
          ? "Kategorien: " + categories.join(", ")
          : "";
      });
      promptsLoaded = true;
    } catch (error) {
      document.getElementById("analysis-hint").textContent = S.t("session.templates_failed");
    }
  }

  async function load() {
    if (pollTimer) { window.clearTimeout(pollTimer); pollTimer = null; }
    try {
      const data = await S.api("/api/sessions/" + sessionId);
      lastData = data;
      renderMeta(data);
      renderSpeakers(data);
      renderSuggestions(data);
      renderTranscript(data);
      renderAnalyses(data);
      loadEvents();
      const runningAnalysis = (data.analyses || []).some(function (item) {
        return item.status === "running" || item.status === "queued";
      });
      if (S.isActive(data.session.status) || runningAnalysis) pollTimer = window.setTimeout(load, 1500);
    } catch (error) {
      S.toast(error.message, "error");
      document.getElementById("transcript").replaceChildren(S.el("p", { class: "error-line", text: error.message }));
    }
  }

  // --- Verbesserte Sprechererkennung: Aktionen, Varianten, Assistent -------

  function normalizeLang(value) {
    return String(value || "").trim().toLowerCase();
  }

  // Zwei Aktionen: „Neu verarbeiten“ (inkl. STT) nur bei geänderter
  // Sprache/Sprecherzahl im Kopf, der Assistent „Stimmen erkennen“ im
  // Sprecher-Panel. Zustände hängen von den geladenen Daten ab.
  function updateActionButtons(data) {
    const session = (data && data.session) || {};
    const active = S.isActive(session.status);
    const speakers = speakerIndex(data || {});
    const processedSpeakers = Number(session.processed_speaker_count || 0);
    const currentSpeakers = speakerHintValue();
    const chosen = selectedLanguage();
    const processedMode = session.processed_language_mode || "single";
    const langChanged = normalizeLang(chosen.language) !== normalizeLang(session.processed_language);
    const modeChanged = chosen.mode !== processedMode;
    const speakersChanged = currentSpeakers !== processedSpeakers;
    const changed = langChanged || modeChanged || speakersChanged || sttTouched;

    if (reprocessButton) {
      reprocessButton.disabled = !changed || active;
      reprocessButton.title = changed
        ? S.t("session.reprocess_title")
        : S.t("session.reprocess_unchanged");
    }

    // Der Bereich „Sprache, Neu verarbeiten & Chat“ ist während einer laufenden
    // Verarbeitung gesperrt – abbrechen ist dann über den eigenen Button möglich.
    const chatButton = document.getElementById("chat-ask");
    [languageInput, speakerInput, chatButton].forEach(function (element) {
      if (element) element.disabled = active;
    });
    const sttDetails = document.getElementById("stt-details");
    if (sttDetails) {
      sttDetails.querySelectorAll("select, input").forEach(function (element) {
        element.disabled = active;
      });
    }
    const cancelButton = document.getElementById("cancel-processing");
    if (cancelButton) cancelButton.classList.toggle("hidden", !active);

    if (wizardButton) {
      wizardButton.disabled = speakers.length === 0;
    }

    renderVariantSwitcher(data);
  }

  // Umschalter „Schnell“ / „Wort-genau“ – nur sichtbar, wenn beide Varianten
  // vorliegen. Das Umschalten ändert ausschließlich die Anzeige.
  function renderVariantSwitcher(data) {
    if (!variantBar || !variantSwitcher) return;
    const variants = (data && data.variants) || [];
    const hasBoth = variants.indexOf("fast") !== -1 && variants.indexOf("word") !== -1;
    variantBar.classList.toggle("hidden", !hasBoth);
    if (!hasBoth) return;
    const active = (data.session && data.session.active_variant) || "fast";
    variantSwitcher.replaceChildren();
    [
      { value: "fast", label: S.t("session.variant_fast") },
      { value: "word", label: S.t("session.variant_word") },
    ].forEach(function (item) {
      const button = S.el("button", {
        type: "button",
        class: "button " + (item.value === active ? "primary" : "ghost"),
        text: item.label,
        onclick: function () { switchVariant(item.value); },
      });
      button.disabled = item.value === active;
      variantSwitcher.appendChild(button);
    });
    if (variantBadge) {
      const mode = active === "word" ? S.t("session.variant_word") : S.t("session.variant_fast");
      variantBadge.textContent = S.t("session.variant_mode").replace("{mode}", mode);
    }
  }

  async function switchVariant(variant) {
    if (!lastData) return;
    const current = (lastData.session && lastData.session.active_variant) || "fast";
    if (variant === current) return;
    try {
      await S.jsonPost("/api/sessions/" + sessionId, { active_variant: variant }, "PATCH");
      S.toast(S.t("session.variant_switched"), "ok");
      load();
    } catch (error) {
      S.toast(error.message, "error");
    }
  }

  // --- Assistent „Stimmen erkennen“ ---------------------------------------

  let wizardNode = null;
  let wizardBody = null;
  let wizardProgress = null;
  let wizardBack = null;
  let wizardNext = null;
  let wizardOpen = false;
  let wizardStep = "speaker";
  let wizardIndex = 0;
  let wizardSpeakers = [];
  let wizardProfiles = [];
  let wizardPeople = null;
  let wizardFields = {};
  let wizardNamedKeys = {};

  function buildWizard() {
    if (wizardNode) return;
    const closeButton = S.el("button", {
      type: "button", class: "button ghost", text: S.t("common.close"),
      onclick: closeWizard,
    });
    wizardProgress = S.el("p", { class: "muted" });
    wizardBody = S.el("div", { class: "form" });
    wizardBack = S.el("button", {
      type: "button", class: "button ghost", text: S.t("common.back"),
      onclick: wizardGoBack,
    });
    wizardNext = S.el("button", {
      type: "button", class: "button primary", text: S.t("common.next"),
      onclick: wizardGoNext,
    });
    const card = S.el("div", { class: "modal-card" },
      S.el("header", { class: "modal-head" },
        S.el("strong", { id: "voice-wizard-title", text: S.t("session.wizard_title") }),
        closeButton
      ),
      S.el("p", { class: "muted", text: S.t("session.wizard_hint") }),
      wizardProgress,
      wizardBody,
      S.el("div", { class: "row wrap mt-12" }, wizardBack, wizardNext)
    );
    wizardNode = S.el("div", {
      class: "modal hidden",
      id: "voice-wizard",
      role: "dialog",
      "aria-modal": "true",
      "aria-labelledby": "voice-wizard-title",
    }, card);
    // Klick auf den Hintergrund schließt den Assistenten.
    wizardNode.addEventListener("mousedown", function (event) {
      if (event.target === wizardNode) closeWizard();
    });
    document.body.appendChild(wizardNode);
  }

  async function openWizard() {
    buildWizard();
    if (!lastData) return;
    if (!speakerIndex(lastData).length) {
      S.toast(S.t("session.wizard_none"), "error");
      return;
    }
    wizardOpen = true;
    wizardStep = "speaker";
    wizardIndex = 0;
    wizardNamedKeys = {};
    wizardFields = {};
    wizardNode.classList.remove("hidden");
    wizardProgress.textContent = "";
    wizardBody.replaceChildren(S.el("p", { class: "muted", text: S.t("common.loading") }));
    wizardBack.disabled = true;
    wizardNext.disabled = true;
    // Profile und Personen sind optional; bei fehlenden Rechten (Personen sind
    // admin-only) wird das jeweilige Feld einfach weggelassen.
    try {
      const profilesData = await S.api("/api/profiles");
      wizardProfiles = profilesData.profiles || [];
    } catch (error) {
      wizardProfiles = [];
    }
    try {
      const peopleData = await S.api("/api/people");
      wizardPeople = peopleData.people || [];
    } catch (error) {
      wizardPeople = null;
    }
    wizardNext.disabled = false;
    if (wizardOpen) renderWizard();
  }

  function closeWizard() {
    if (!wizardOpen && wizardNode && wizardNode.classList.contains("hidden")) return;
    wizardOpen = false;
    wizardStep = "speaker";
    stopPlayback();
    if (wizardNode) wizardNode.classList.add("hidden");
    if (wizardBody) wizardBody.replaceChildren();
  }

  function renderWizard() {
    if (!wizardOpen) return;
    wizardStep = "speaker";
    wizardSpeakers = speakerIndex(lastData || {});
    if (!wizardSpeakers.length) {
      showWizardSummary();
      return;
    }
    if (wizardIndex >= wizardSpeakers.length) wizardIndex = wizardSpeakers.length - 1;
    if (wizardIndex < 0) wizardIndex = 0;
    const speaker = wizardSpeakers[wizardIndex];
    wizardProgress.textContent = S.t("session.wizard_progress")
      .replace("{index}", wizardIndex + 1)
      .replace("{total}", wizardSpeakers.length);
    const nodes = buildWizardFields(speaker);
    wizardBody.replaceChildren();
    nodes.forEach(function (node) { wizardBody.appendChild(node); });
    wizardBack.disabled = wizardIndex <= 0;
    wizardNext.textContent = S.t("common.next");
  }

  function buildWizardFields(speaker) {
    wizardFields = {};

    const nameInput = S.el("input", {
      type: "text", value: speaker.label || "", maxlength: "80",
      placeholder: S.t("session.wizard_name_placeholder"),
    });
    wizardFields.name = nameInput;

    const profileSelect = S.el("select", {});
    profileSelect.appendChild(S.el("option", { value: "", text: S.t("session.wizard_profile_none") }));
    wizardProfiles.forEach(function (profile) {
      profileSelect.appendChild(S.el("option", { value: profile.id, text: profile.name }));
    });
    if (speaker.profileId) profileSelect.value = speaker.profileId;
    wizardFields.profile = profileSelect;

    const nodes = [
      S.el("label", {}, S.t("session.wizard_name_label"), nameInput),
      S.el("label", {}, S.t("session.wizard_profile_label"), profileSelect),
    ];

    // Personenzuordnung nur, wenn die Personen-API erreichbar ist (admin-only).
    if (wizardPeople) {
      const personSelect = S.el("select", {});
      personSelect.appendChild(S.el("option", { value: "", text: S.t("session.wizard_person_none") }));
      wizardPeople.forEach(function (person) {
        personSelect.appendChild(S.el("option", {
          value: person.id, text: person.name || S.t("people.unnamed"),
        }));
      });
      if (speaker.personId) personSelect.value = speaker.personId;
      wizardFields.person = personSelect;
      nodes.push(S.el("label", {}, S.t("session.wizard_person_label"), personSelect));
    }

    const remember = S.el("input", { type: "checkbox" });
    remember.disabled = !speaker.hasEmbedding || (speaker.sampleMs != null && speaker.sampleMs < 1500);
    wizardFields.remember = remember;
    nodes.push(S.el("label", { class: "checkbox-label" },
      remember, S.el("span", { text: S.t("session.wizard_remember") })));

    const others = wizardSpeakers.filter(function (item) { return item.key !== speaker.key; });
    const mergeSelect = S.el("select", {});
    mergeSelect.appendChild(S.el("option", { value: "", text: S.t("session.wizard_merge_none") }));
    others.forEach(function (other) {
      mergeSelect.appendChild(S.el("option", {
        value: other.clusterId, text: "… " + (other.label || ""),
      }));
    });
    mergeSelect.disabled = others.length === 0;
    wizardFields.merge = mergeSelect;
    nodes.push(S.el("label", {}, S.t("session.wizard_merge_label"), mergeSelect));

    const playButton = S.el("button", {
      type: "button", class: "button ghost", text: "▶ " + S.t("session.wizard_play"),
      onclick: function () { playSpeakerSample(speaker, playButton); },
    });
    nodes.unshift(playButton);

    return nodes;
  }

  function playSpeakerSample(speaker, button) {
    const segments = (lastData && lastData.segments) || [];
    let best = null;
    segments.forEach(function (segment) {
      if (segment.speaker_key !== speaker.key) return;
      const length = (segment.end_ms || segment.start_ms) - segment.start_ms;
      if (!best || length > best.length) best = { segment: segment, length: length };
    });
    if (!best) {
      S.toast(S.t("session.wizard_no_sample"), "error");
      return;
    }
    playRange(best.segment.start_ms, best.segment.end_ms, button, best.segment.track_id, speaker.key);
  }

  function readWizardFields() {
    return {
      name: wizardFields.name ? wizardFields.name.value.trim() : "",
      remember: wizardFields.remember ? wizardFields.remember.checked : false,
      profileId: wizardFields.profile && wizardFields.profile.value ? wizardFields.profile.value : null,
      personId: wizardFields.person && wizardFields.person.value ? wizardFields.person.value : null,
      mergeId: wizardFields.merge && wizardFields.merge.value ? wizardFields.merge.value : null,
    };
  }

  async function wizardGoNext() {
    if (wizardStep === "summary") {
      closeWizard();
      load();
      return;
    }
    const speaker = wizardSpeakers[wizardIndex];
    if (!speaker) {
      showWizardSummary();
      return;
    }
    const fields = readWizardFields();

    // Zusammenführen hat Vorrang: Quellstimme verschwindet danach.
    if (fields.mergeId) {
      const target = wizardSpeakers.filter(function (item) { return item.clusterId === fields.mergeId; })[0];
      if (target && window.confirm(S.t("session.wizard_merge_confirm").replace("{name}", target.label || ""))) {
        try {
          await S.jsonPost("/api/sessions/" + sessionId + "/speakers/merge", {
            source_cluster_id: speaker.clusterId,
            target_cluster_id: target.clusterId,
          });
          S.toast(S.t("session.merged"), "ok");
          await load();
          renderWizard();
        } catch (error) {
          S.toast(error.message, "error");
        }
      }
      return;
    }

    // Namen speichern (leere Eingabe wird übersprungen).
    let changed = false;
    if (fields.name) {
      try {
        await S.jsonPost("/api/sessions/" + sessionId + "/speakers/" + speaker.clusterId, {
          label: fields.name,
          remember: fields.remember,
          profile_id: fields.profileId,
        }, "PATCH");
        wizardNamedKeys[speaker.key] = true;
        changed = true;
      } catch (error) {
        S.toast(error.message, "error");
        return;
      }
    }

    // Personen-Zuordnung über den eigenen Endpunkt (nutzt den cluster_key).
    if (wizardPeople && fields.personId !== (speaker.personId || null)) {
      try {
        await S.jsonPost(
          "/api/sessions/" + sessionId + "/clusters/" + encodeURIComponent(speaker.key) + "/person",
          { person_id: fields.personId }
        );
        changed = true;
      } catch (error) {
        S.toast(error.message, "error");
      }
    }

    // Nach jeder Änderung die Seite nachladen (Zustand konsistent halten).
    if (changed) await load();
    wizardSpeakers = speakerIndex(lastData || {});
    wizardIndex += 1;
    if (wizardIndex >= wizardSpeakers.length) showWizardSummary();
    else renderWizard();
  }

  function wizardGoBack() {
    if (wizardStep === "summary") {
      wizardStep = "speaker";
      wizardIndex = Math.max(0, wizardSpeakers.length - 1);
      renderWizard();
      return;
    }
    if (wizardIndex > 0) {
      wizardIndex -= 1;
      renderWizard();
    }
  }

  function showWizardSummary() {
    wizardStep = "summary";
    const named = Object.keys(wizardNamedKeys).length;
    wizardProgress.textContent = "";
    wizardBody.replaceChildren(
      S.el("p", { class: "muted", text: S.t("session.wizard_summary").replace("{count}", named) })
    );
    wizardBack.disabled = wizardSpeakers.length === 0;
    wizardNext.textContent = S.t("session.wizard_done");
  }

  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && wizardOpen) closeWizard();
  });

  if (wizardButton) wizardButton.addEventListener("click", openWizard);

  document.getElementById("analysis-form").addEventListener("submit", async function (event) {
    event.preventDefault();
    const select = document.getElementById("analysis-template");
    const button = document.getElementById("analysis-button");
    if (!select.value) { S.toast(S.t("session.analysis_no_template"), "error"); return; }
    button.disabled = true;
    try {
      await S.jsonPost("/api/sessions/" + sessionId + "/analyses", {
        template_key: select.value,
        provider: document.getElementById("analysis-provider").value || null,
        model: document.getElementById("analysis-model").value || null,
        language: (document.getElementById("analysis-language") || {}).value || null,
      });
      S.toast(S.t("session.analysis_started"), "ok");
      load();
    } catch (error) {
      S.toast(error.message, "error");
    } finally {
      button.disabled = false;
    }
  });

  const titleAccept = document.getElementById("title-suggestion-accept");
  if (titleAccept) titleAccept.addEventListener("click", async function () {
    try {
      await S.jsonPost("/api/sessions/" + sessionId + "/title-suggestion/accept", {});
      S.toast(S.t("session.title_accepted"), "ok");
      load();
    } catch (error) { S.toast(error.message, "error"); }
  });
  const titleReject = document.getElementById("title-suggestion-reject");
  if (titleReject) titleReject.addEventListener("click", async function () {
    try {
      await S.jsonPost("/api/sessions/" + sessionId + "/title-suggestion/reject", {});
      load();
    } catch (error) { S.toast(error.message, "error"); }
  });

  reprocessButton.addEventListener("click", async function () {
    const speakers = speakerHintValue();
    const chosen = selectedLanguage();
    const question = speakers > 0
      ? S.t("session.reprocess_confirm_count").replace("{count}", speakers)
      : S.t("session.reprocess_confirm_auto");
    if (!window.confirm(question)) return;
    try {
      await S.jsonPost("/api/sessions/" + sessionId + "/reprocess", {
        speakers: speakers,
        language: chosen.language,
        language_mode: chosen.mode,
        stt: collectSessionStt(),
      });
      // Auswahl ist verarbeitet – die Anzeige folgt wieder dem Server.
      languageTouched = false;
      sttTouched = false;
      S.toast(S.t("session.reprocess_started"), "ok");
      load();
    } catch (error) { S.toast(error.message, "error"); }
  });

  // Eigene laufende (Neu-)Verarbeitung abbrechen – die Aufnahme bleibt erhalten.
  const cancelProcessing = document.getElementById("cancel-processing");
  if (cancelProcessing) cancelProcessing.addEventListener("click", async function () {
    if (!window.confirm(S.t("session.cancel_processing_confirm"))) return;
    try {
      await S.jsonPost("/api/sessions/" + sessionId + "/cancel", {});
      S.toast(S.t("session.processing_cancelled"), "ok");
      load();
    } catch (error) { S.toast(error.message, "error"); }
  });

  // Titel direkt neben der Überschrift umbenennen. Ein eigener Titel verdrängt
  // serverseitig den KI-Titelvorschlag (der Hinweis verschwindet danach).
  const titleRename = document.getElementById("title-rename");
  if (titleRename) titleRename.addEventListener("click", async function () {
    const session = (lastData && lastData.session) || {};
    const current = session.title || "";
    const name = window.prompt(S.t("session.rename_prompt"), current);
    if (name === null) return;
    const trimmed = name.trim();
    if (!trimmed || trimmed === current) return;
    try {
      await S.jsonPost("/api/sessions/" + sessionId, { title: trimmed }, "PATCH");
      S.toast(S.t("session.renamed"), "ok");
      load();
    } catch (error) { S.toast(error.message, "error"); }
  });

  document.getElementById("delete-button").addEventListener("click", async function () {
    if (!window.confirm(S.t("index.confirm_delete"))) return;
    try {
      await S.api("/api/sessions/" + sessionId, { method: "DELETE" });
      window.location.href = "/";
    } catch (error) { S.toast(error.message, "error"); }
  });

  loadProviders();
  loadPrompts();
  loadPostprocessModels();
  load();
})();


/* Organisation (Plan 02): Tags + Favorit beim Titel, Notizen unter dem Export. */
(function () {
  "use strict";
  const S = window.Smemo;
  const root = document.getElementById("session-root");
  const editor = document.getElementById("tag-editor");
  if (!root || !editor) return;
  const sessionId = root.dataset.sessionId;
  const tagInput = document.getElementById("tag-input");
  const tagSuggestions = document.getElementById("tag-suggestions");
  const tagSuggest = document.getElementById("tag-suggest");
  const tagAdd = document.getElementById("tag-add");
  const favButton = document.getElementById("session-favorite");
  const notesBox = document.getElementById("session-notes");
  let currentTags = [];
  let availableTags = [];

  async function loadTagSuggestions() {
    try {
      const data = await S.api("/api/tags");
      availableTags = (data.tags || []).map(function (tag) { return tag.label; });
      if (tagSuggestions) {
        tagSuggestions.replaceChildren();
        availableTags.forEach(function (label) {
          tagSuggestions.appendChild(S.el("option", { value: label }));
        });
      }
    } catch (error) { availableTags = []; }
    renderTagSuggest();
  }

  // Vorschläge: bereits verwendete Tags, die hier noch fehlen.
  function renderTagSuggest() {
    if (!tagSuggest) return;
    const chosen = new Set(currentTags.map(function (t) { return t.label.toLowerCase(); }));
    const suggestions = availableTags.filter(function (label) {
      return !chosen.has(label.toLowerCase());
    });
    tagSuggest.replaceChildren();
    if (!suggestions.length) return;
    suggestions.forEach(function (label) {
      tagSuggest.appendChild(S.el("button", {
        type: "button", class: "tag tag-suggest-item", text: label,
        onclick: function () { addTag(label); },
      }));
    });
  }

  function renderTags() {
    editor.replaceChildren();
    if (!currentTags.length) {
      editor.appendChild(S.el("span", { class: "muted", text: S.t("session.tag_none") }));
      renderTagSuggest();
      return;
    }
    currentTags.forEach(function (tag, index) {
      editor.appendChild(S.el("span", {
        class: "tag",
      }, tag.label, S.el("button", {
        type: "button", class: "chat-chip-remove", text: "×", title: S.t("session.tag_remove"),
        onclick: function () { currentTags.splice(index, 1); renderTags(); saveTags(); },
      })));
    });
    renderTagSuggest();
  }

  async function saveTags() {
    try {
      await S.jsonPost("/api/sessions/" + sessionId + "/tags", { tags: currentTags }, "PUT");
    } catch (error) { S.toast(error.message, "error"); }
  }

  function addTag(value) {
    const label = (value || "").trim();
    if (!label) return;
    if (!currentTags.some(function (t) { return t.label.toLowerCase() === label.toLowerCase(); })) {
      currentTags.push({ label: label });
    }
    if (tagInput) tagInput.value = "";
    renderTags();
    saveTags();
  }

  if (tagAdd) tagAdd.addEventListener("click", function () { addTag(tagInput && tagInput.value); });
  if (tagInput) tagInput.addEventListener("keydown", function (event) {
    if (event.key === "Enter") { event.preventDefault(); addTag(tagInput.value); }
  });

  function setFavorite(active) {
    if (!favButton) return;
    favButton.classList.toggle("active", !!active);
    favButton.setAttribute("aria-pressed", active ? "true" : "false");
    favButton.textContent = active ? "★" : "☆";
  }
  if (favButton) favButton.addEventListener("click", async function () {
    const active = favButton.getAttribute("aria-pressed") !== "true";
    setFavorite(active);
    try { await S.jsonPost("/api/sessions/" + sessionId, { favorite: active }, "PATCH"); }
    catch (error) { setFavorite(!active); S.toast(error.message, "error"); }
  });

  let notesTimer = null;
  if (notesBox) notesBox.addEventListener("input", function () {
    if (notesTimer) window.clearTimeout(notesTimer);
    notesTimer = window.setTimeout(async function () {
      try { await S.jsonPost("/api/sessions/" + sessionId, { notes: notesBox.value }, "PATCH"); }
      catch (error) { S.toast(error.message, "error"); }
    }, 800);
  });

  (async function loadOrg() {
    try {
      const data = await S.api("/api/sessions/" + sessionId);
      currentTags = (data.tags || []).map(function (t) { return { label: t.label }; });
      renderTags();
      setFavorite(!!(data.session && data.session.favorite));
      if (notesBox) notesBox.value = (data.session && data.session.notes) || "";
    } catch (error) { /* Organisation ist optional */ }
  })();
  loadTagSuggestions();
})();

/* „Im Chat fragen" (Plan 03): neuer Chat mit dieser Aufnahme als Kontext. */
(function () {
  "use strict";
  const S = window.Smemo;
  const root = document.getElementById("session-root");
  const button = document.getElementById("chat-ask");
  if (!root || !button) return;
  const sessionId = root.dataset.sessionId;
  button.addEventListener("click", async function () {
    try {
      const data = await S.jsonPost("/api/chats", { context_session_ids: [sessionId] });
      window.location.href = "/chat?chat=" + encodeURIComponent(data.chat.id);
    } catch (error) {
      S.toast(error.message, "error");
    }
  });
})();
