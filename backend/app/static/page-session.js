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
  let pollTimer = null;
  let promptsLoaded = false;
  let playingUntil = null;
  let playingRow = null;
  let currentSource = "";
  let sourceReady = null;
  let sourceOk = false;
  let lastData = null;
  let transcriptQuery = "";
  // Ein-/Ausklappen bleibt auch nach einem Neuladen erhalten (pro Aufnahme).
  const COLLAPSE_KEY = "smemo:transcript-collapsed:" + sessionId;
  let transcriptCollapsed = false;
  try {
    transcriptCollapsed = window.localStorage.getItem(COLLAPSE_KEY) === "1";
  } catch (error) {
    /* Privatmodus/blockierter Speicher – Zustand bleibt nur im Speicher */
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
      window.localStorage.setItem(COLLAPSE_KEY, transcriptCollapsed ? "1" : "0");
    } catch (error) {
      /* Privatmodus/blockierter Speicher – kein Fehler für die Seite */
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
    de: "🇩🇪", en: "🇬🇧", gsw: "🇨🇭", fr: "🇫🇷", es: "🇪🇸", it: "🇮🇹",
  };

  function describeLanguage(session, report) {
    const info = report || {};
    const detected = session.detected_language || info.resolved || "";
    if (!detected) {
      const requested = session.language || "";
      if (!requested) return "🌐 " + S.t("lang.auto");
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

  function renderMeta(data) {
    const session = data.session;
    document.getElementById("session-title").textContent = session.title || S.t("index.untitled");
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
  }

  const STAGE_ORDER = ["preparing", "transcribing", "diarizing", "analyzing", "completed"];

  function renderProgress(data) {
    const session = data.session;
    const analyses = data.analyses || [];
    const runningAnalysis = analyses.filter(function (item) {
      return item.status === "running";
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
      headline = S.t("session.in_queue");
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
      headline = S.t("session.analyzing_live");
      subline = runningAnalysis.title || runningAnalysis.template_key || "";
    }

    title.textContent = headline;
    detail.textContent = subline;
    percent.textContent = step === "analyzing" ? "…" : progress + " %";

    if (step === "analyzing" || status === "capturing") {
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
    const byKey = new Map();
    (data.clusters || []).forEach(function (cluster) {
      const entry = byKey.get(cluster.cluster_key) || {
        key: cluster.cluster_key,
        label: cluster.label,
        clusterId: cluster.id,
        profileId: cluster.profile_id,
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

      row.append(playButton, time, select, highlightedText(segment.text));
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
      const header = S.el("header", {},
        S.el("strong", { text: analysis.title || analysis.template_key }),
        S.el("span", {
          class: done ? "badge badge-ok" : analysis.status === "failed" ? "badge badge-error" : "badge badge-warn",
          text: done ? S.t("status.completed") : analysis.status === "failed" ? S.t("common.error") : S.t("session.analysis_running"),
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
      renderTranscript(data);
      renderAnalyses(data);
      loadEvents();
      const runningAnalysis = (data.analyses || []).some(function (item) { return item.status === "running"; });
      if (S.isActive(data.session.status) || runningAnalysis) pollTimer = window.setTimeout(load, 1500);
    } catch (error) {
      S.toast(error.message, "error");
      document.getElementById("transcript").replaceChildren(S.el("p", { class: "error-line", text: error.message }));
    }
  }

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

  document.getElementById("reprocess-button").addEventListener("click", async function () {
    const speakers = speakerHintValue();
    const question = speakers > 0
      ? S.t("session.reprocess_confirm_count").replace("{count}", speakers)
      : S.t("session.reprocess_confirm_auto");
    if (!window.confirm(question)) return;
    try {
      await S.jsonPost("/api/sessions/" + sessionId + "/reprocess", { speakers: speakers });
      S.toast(S.t("session.reprocess_started"), "ok");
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
  load();
})();


/* Organisation (Plan 02): Tags + Favorit + Notizen. */
(function () {
  "use strict";
  const S = window.Smemo;
  const root = document.getElementById("session-root");
  const editor = document.getElementById("tag-editor");
  if (!root || !editor) return;
  const sessionId = root.dataset.sessionId;
  const tagInput = document.getElementById("tag-input");
  const tagSuggestions = document.getElementById("tag-suggestions");
  const tagAdd = document.getElementById("tag-add");
  const favBox = document.getElementById("session-favorite");
  const notesBox = document.getElementById("session-notes");
  let currentTags = [];

  async function loadTagSuggestions() {
    if (!tagSuggestions) return;
    try {
      const data = await S.api("/api/tags");
      tagSuggestions.replaceChildren();
      (data.tags || []).forEach(function (tag) {
        tagSuggestions.appendChild(S.el("option", { value: tag.label }));
      });
    } catch (error) { /* Vorschläge sind optional */ }
  }

  function renderTags() {
    editor.replaceChildren();
    if (!currentTags.length) {
      editor.appendChild(S.el("span", { class: "muted", text: S.t("session.tag_none") }));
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
  }

  async function saveTags() {
    try {
      await S.jsonPost("/api/sessions/" + sessionId + "/tags", { tags: currentTags }, "PUT");
    } catch (error) { S.toast(error.message, "error"); }
  }

  if (tagAdd) {
    tagAdd.addEventListener("click", function () {
      const label = tagInput.value.trim();
      if (!label) return;
      if (!currentTags.some(function (t) { return t.label.toLowerCase() === label.toLowerCase(); })) {
        currentTags.push({ label: label });
      }
      tagInput.value = "";
      renderTags();
      saveTags();
      loadTagSuggestions();
    });
  }
  if (tagInput) tagInput.addEventListener("keydown", function (event) {
    if (event.key === "Enter") { event.preventDefault(); if (tagAdd) tagAdd.click(); }
  });
  if (favBox) favBox.addEventListener("change", async function () {
    try { await S.jsonPost("/api/sessions/" + sessionId, { favorite: favBox.checked }, "PATCH"); }
    catch (error) { S.toast(error.message, "error"); }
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
      if (favBox) favBox.checked = !!(data.session && data.session.favorite);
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
