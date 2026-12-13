"""Dialog des Setup-Assistenten: Voraussetzungen, Netzwerk/TLS, Modelle, Datenbank."""

from __future__ import annotations

import json
import queue
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Any, Callable

from . import hardware
from .config import generate_token, read_env
from .database import (
    DRIVER_HINTS,
    ENGINE_LABELS,
    ENGINES,
    SERVER_ENGINES,
    DatabaseSettings,
    check_connection,
    create_database,
    default_port,
    driver_available,
    normalize_engine,
)
from .wizard import (
    DEFAULT_LAN_HOST,
    DEFAULT_PFX_PASSWORD,
    DEFAULT_TLS_PORT,
    MIN_ADMIN_PASSWORD_LENGTH,
    MIN_PFX_PASSWORD_LENGTH,
    AccessSettings,
    LanSettings,
    WizardResult,
    apply_access_settings,
    apply_database_settings,
    apply_lan_settings,
    apply_model_values,
    current_token,
    validate_admin_password,
    validate_hostname,
    validate_ip_list,
    validate_pfx_password,
    validate_port,
)

PASSWORD_MASK = "\u2022"
DRIVER_TARGET_THIS = "Dieses Python (Test/Anlegen)"
DRIVER_TARGET_BACKEND = "Backend-Umgebung (.venv, Betrieb)"


class SetupWizardDialog(tk.Toplevel):
    """Führt durch Einrichtung, Netzwerk/TLS, Modellwahl und Datenbank."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        colors: dict[str, str],
        actions: Any,
        run_action: Callable[[str, Callable[[], Any]], None],
        on_saved: Callable[[WizardResult], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.colors = colors
        self.actions = actions
        self.run_action = run_action
        self.on_saved = on_saved
        self.result: WizardResult | None = None
        self._lan_entries: list[ttk.Entry] = []
        self._model_choices: list[tuple[str, dict[str, object]]] = []
        self._model_recommendation: hardware.ModelRecommendation | None = None
        self._model_var = tk.StringVar(value="")

        self.title("Smemo – Setup-Assistent")
        self.geometry("900x720")
        self.minsize(840, 640)
        try:
            self.configure(background=colors["bg"])
        except tk.TclError:  # pragma: no cover - Theme ohne bg
            pass
        self.transient(parent)
        self._dirty = False
        self._admin_saved = ""
        self._action_buttons: list[ttk.Button] = []
        # Ergebnisse aus Worker-Threads werden hier gesammelt und im GUI-Thread
        # abgearbeitet (Tk darf nicht aus fremden Threads angefasst werden).
        self._results: queue.Queue[Callable[[], None]] = queue.Queue()
        self._job_active = False
        self._poll_job: str | None = None
        self._build()
        self._load_access()
        self._load_database()
        # Frische Installation: Werte aus setup.json (Headless-Format) vorbelegen.
        if not (self._project_root() / ".env").is_file():
            self._load_setup_json()
        self._bind_dirty()
        self._refresh_summary()
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.bind("<Escape>", lambda _event: self._close())
        self._poll_job = self.after(80, self._drain_results)

    # -- Hintergrundarbeit ----------------------------------------------------
    def _action_button(
        self,
        parent: tk.Widget,
        text: str,
        command: Callable[[], Any],
        *,
        style: str = "",
        side: str = "left",
        padx: tuple[int, int] = (0, 0),
    ) -> ttk.Button:
        """Button, der während eines laufenden Hintergrund-Jobs gesperrt wird."""
        options: dict[str, Any] = {"text": text, "command": command}
        if style:
            options["style"] = style
        button = ttk.Button(parent, **options)
        button.pack(side=side, padx=padx)
        self._action_buttons.append(button)
        return button

    def _start_job(
        self,
        label: str,
        func: Callable[[], Any],
        *,
        on_done: Callable[[Any], None],
        on_error: Callable[[Exception], None] | None = None,
    ) -> bool:
        """Arbeit im Hintergrund ausführen – die Oberfläche bleibt bedienbar."""
        if self._job_active:
            messagebox.showinfo(
                "Läuft bereits",
                "Bitte warten, bis der laufende Schritt abgeschlossen ist.",
                parent=self,
            )
            return False
        self._job_active = True
        self._set_busy(True, label)

        def worker() -> None:
            try:
                result = func()
            except Exception as exc:  # noqa: BLE001 - Fehler im Dialog zeigen
                self._post(lambda exc=exc: self._job_finished(on_error, exc))
            else:
                self._post(lambda result=result: self._job_finished(on_done, result))

        threading.Thread(target=worker, daemon=True, name="smemo-wizard").start()
        return True

    def _post(self, callback: Callable[[], None]) -> None:
        """Callback aus dem Worker-Thread an den GUI-Thread übergeben."""
        self._results.put(callback)

    def _drain_results(self) -> None:
        """Gesammelte Ergebnisse im GUI-Thread ausführen (Polling alle 80 ms)."""
        try:
            while True:
                callback = self._results.get_nowait()
                callback()
        except queue.Empty:
            pass
        finally:
            try:
                self._poll_job = self.after(80, self._drain_results)
            except tk.TclError:
                self._poll_job = None

    def _job_finished(
        self, callback: Callable[[Any], None] | None, payload: Any
    ) -> None:
        self._job_active = False
        self._set_busy(False)
        if callback is None:
            return
        try:
            callback(payload)
        except Exception as exc:  # noqa: BLE001 - Callback-Fehler anzeigen
            messagebox.showerror(
                "Assistent", f"{type(exc).__name__}: {exc}", parent=self
            )

    def _set_busy(self, busy: bool, label: str = "") -> None:
        for button in self._action_buttons:
            try:
                button.configure(state="disabled" if busy else "normal")
            except tk.TclError:  # pragma: no cover - Widget schon zerstört
                pass
        if busy and label:
            self.status_label.configure(
                text=f"{label} …", foreground=self.colors["warn"]
            )
        elif not busy:
            self.status_label.configure(foreground=self.colors["muted"])

    def destroy(self) -> None:
        job = self._poll_job
        if job is not None:
            try:
                self.after_cancel(job)
            except tk.TclError:
                pass
            self._poll_job = None
        super().destroy()

    # -- Bausteine -----------------------------------------------------------
    def _page(self, notebook: ttk.Notebook, title: str) -> tk.Frame:
        page = tk.Frame(notebook, background=self.colors["bg"])
        notebook.add(page, text=title)
        wrap = tk.Frame(page, background=self.colors["bg"])
        wrap.pack(fill="both", expand=True, padx=14, pady=12)
        return wrap

    def _section(self, parent: tk.Widget, title: str, hint: str = "") -> tk.Frame:
        colors = self.colors
        card = tk.Frame(
            parent,
            background=colors["card"],
            highlightthickness=1,
            highlightbackground=colors["edge"],
            bd=0,
        )
        card.pack(fill="x", pady=(0, 10))
        inner = tk.Frame(card, background=colors["card"])
        inner.pack(fill="x", padx=14, pady=(10, 12))
        tk.Label(
            inner,
            text=title,
            background=colors["card"],
            foreground=colors["muted"],
            font=("Segoe UI Semibold", 9),
        ).pack(anchor="w")
        if hint:
            tk.Label(
                inner,
                text=hint,
                background=colors["card"],
                foreground=colors["muted"],
                font=("Segoe UI", 9),
                wraplength=760,
                justify="left",
                anchor="w",
            ).pack(fill="x", pady=(4, 0))
        return inner

    def _field(
        self,
        parent: tk.Widget,
        row: int,
        label: str,
        var: tk.Variable,
        *,
        show: str = "",
        track: bool = True,
    ) -> ttk.Entry:
        tk.Label(
            parent,
            text=label,
            background=self.colors["card"],
            foreground=self.colors["fg"],
            font=("Segoe UI", 9),
            anchor="w",
        ).grid(row=row, column=0, sticky="w", pady=3)
        entry = ttk.Entry(parent, textvariable=var, width=32, show=show)
        entry.grid(row=row, column=1, sticky="ew", padx=(10, 0), pady=3)
        if track:
            self._lan_entries.append(entry)
        return entry

    def _build(self) -> None:
        colors = self.colors
        wrap = tk.Frame(self, background=colors["bg"])
        wrap.pack(fill="both", expand=True, padx=16, pady=14)
        tk.Label(
            wrap,
            text="Setup-Assistent",
            background=colors["bg"],
            foreground=colors["fg"],
            font=("Segoe UI Semibold", 16),
        ).pack(anchor="w")
        tk.Label(
            wrap,
            text=(
                "1 Voraussetzungen · 2 Zugang · 3 Netzwerk & TLS · 4 Modelle · "
                "5 Datenbank · 6 Übersicht"
            ),
            background=colors["bg"],
            foreground=colors["muted"],
            font=("Segoe UI", 9),
        ).pack(anchor="w", pady=(2, 8))

        self.notebook = ttk.Notebook(wrap)
        self.notebook.pack(fill="both", expand=True)
        self._tab_prerequisites()
        self._tab_access()
        self._tab_network()
        self._tab_models()
        self._tab_database()
        self._tab_summary()
        self.summary_index = self.notebook.index("end") - 1
        self.notebook.bind(
            "<<NotebookTabChanged>>", lambda _event: self._refresh_summary()
        )

        footer = tk.Frame(wrap, background=colors["bg"])
        footer.pack(fill="x", pady=(10, 0))
        self.status_label = tk.Label(
            footer,
            text="",
            background=colors["bg"],
            foreground=colors["muted"],
            font=("Segoe UI", 9),
        )
        self.status_label.pack(side="left")
        self._action_button(
            footer,
            "Alles speichern",
            self._save_all,
            style="Accent.TButton",
            side="right",
        )
        ttk.Button(footer, text="Schließen", command=self._close).pack(
            side="right", padx=(0, 8)
        )
        self.restart_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            footer,
            text="Backend danach neu starten",
            variable=self.restart_var,
        ).pack(side="right", padx=(0, 16))

    # -- 1) Voraussetzungen --------------------------------------------------
    def _tab_prerequisites(self) -> None:
        page = self._page(self.notebook, "1 · Voraussetzungen")
        section = self._section(
            page,
            "VORAUSSETZUNGEN",
            "Docker (Backend + Ollama), Client-Umgebung und Modelle. Fehlt Docker, bitte "
            "Docker Desktop installieren und starten – der Assistent prüft danach erneut.",
        )
        row = tk.Frame(section, background=self.colors["card"])
        row.pack(fill="x", pady=(8, 0))
        self._action_button(row, "Voraussetzungen prüfen", self._run_checks)
        self._action_button(
            row,
            "Fehlendes installieren",
            self._install_missing,
            style="Accent.TButton",
            padx=(8, 0),
        )
        self.checks_frame = tk.Frame(section, background=self.colors["card"])
        self.checks_frame.pack(fill="x", pady=(8, 0))
        self.checks_hint = tk.Label(
            self.checks_frame,
            text="Noch nicht geprüft – „Voraussetzungen prüfen“ starten.",
            background=self.colors["card"],
            foreground=self.colors["muted"],
            font=("Segoe UI", 9),
            wraplength=760,
            justify="left",
            anchor="w",
        )
        self.checks_hint.pack(anchor="w")
        tk.Label(
            page,
            text=(
                "Die Prüfung läuft direkt hier und zeigt jede Zeile mit Symbol. Die "
                "Installation läuft im Hauptfenster (dort steht jeder Schritt im "
                "Protokoll); danach prüft der Assistent automatisch erneut."
            ),
            background=self.colors["bg"],
            foreground=self.colors["muted"],
            font=("Segoe UI", 9),
            wraplength=760,
            justify="left",
            anchor="w",
        ).pack(fill="x")

    # -- 2) Zugang ------------------------------------------------------------
    def _tab_access(self) -> None:
        """API-Token anzeigen/neu erzeugen und Startpasswort des Admin-Kontos setzen."""
        colors = self.colors
        page = self._page(self.notebook, "2 · Zugang")
        token_section = self._section(
            page,
            "ZUGANGS-TOKEN (PRE-SECRET)",
            "Der Token schützt die API. Aufnahme-Client und Mobile-App brauchen ihn bei "
            "der Einrichtung; nach einem neuen Token müssen sie neu verbunden werden. "
            "Ein fehlender Token wird beim Speichern bzw. beim Backend-Start erzeugt.",
        )
        self.token_var = tk.StringVar(value="")
        token_row = tk.Frame(token_section, background=colors["card"])
        token_row.pack(fill="x", pady=(8, 0))
        ttk.Entry(
            token_row, textvariable=self.token_var, width=52, state="readonly"
        ).pack(side="left", fill="x", expand=True)
        ttk.Button(token_row, text="Kopieren", command=self._copy_token).pack(
            side="left", padx=(8, 0)
        )
        ttk.Button(token_row, text="Neu erzeugen …", command=self._new_token).pack(
            side="left", padx=(8, 0)
        )
        self.token_status = tk.Label(
            token_section,
            text="",
            background=colors["card"],
            foreground=colors["muted"],
            font=("Segoe UI", 9),
            wraplength=760,
            justify="left",
            anchor="w",
        )
        self.token_status.pack(fill="x", pady=(6, 0))

        admin = self._section(
            page,
            "ADMIN-KONTO",
            "Startpasswort des Kontos „admin“. Es gilt nur beim ersten Start mit neuer, "
            "leerer Datenbank – ein bestehendes Konto bleibt unverändert. Leer = es wird "
            "ein zufälliges Passwort erzeugt und in <data>/initial-admin-password.txt "
            "abgelegt (Pfad im Startlog; nach dem ersten Login ändern).",
        )
        form = tk.Frame(admin, background=colors["card"])
        form.pack(fill="x", pady=(8, 0))
        form.columnconfigure(1, weight=1)
        self.admin_var = tk.StringVar(value="")
        self._field(
            form,
            0,
            f"Startpasswort (mind. {MIN_ADMIN_PASSWORD_LENGTH} Zeichen)",
            self.admin_var,
            show=PASSWORD_MASK,
            track=False,
        )
        row = tk.Frame(admin, background=colors["card"])
        row.pack(fill="x", pady=(10, 0))
        ttk.Button(row, text="Zugang speichern", command=self._save_access).pack(
            side="left"
        )
        self.access_status = tk.Label(
            row,
            text="",
            background=colors["card"],
            foreground=colors["muted"],
            font=("Segoe UI", 9),
            wraplength=520,
            justify="left",
        )
        self.access_status.pack(side="left", padx=(10, 0))

    # -- 3) Netzwerk & TLS ---------------------------------------------------
    def _tab_network(self) -> None:
        page = self._page(self.notebook, "2 · Netzwerk & TLS")
        network = self._section(
            page,
            "NETZWERK",
            "Nur lokal = ausschließlich dieser Rechner (http://127.0.0.1:8080). "
            "LAN mit TLS = im Netzwerk erreichbar, aber nur über HTTPS (Caddy).",
        )
        self.lan_var = tk.BooleanVar(value=False)
        toggle = tk.Frame(network, background=self.colors["card"])
        toggle.pack(fill="x", pady=(8, 0))
        ttk.Radiobutton(
            toggle,
            text="Nur lokal",
            value=False,
            variable=self.lan_var,
            command=self._sync_state,
        ).pack(side="left")
        ttk.Radiobutton(
            toggle,
            text="LAN mit TLS",
            value=True,
            variable=self.lan_var,
            command=self._sync_state,
        ).pack(side="left", padx=(16, 0))

        form = tk.Frame(network, background=self.colors["card"])
        form.pack(fill="x", pady=(8, 0))
        form.columnconfigure(1, weight=1)
        self.host_var = tk.StringVar(value=DEFAULT_LAN_HOST)
        self.ip_var = tk.StringVar(value="")
        self.port_var = tk.StringVar(value=str(DEFAULT_TLS_PORT))
        self.pfx_var = tk.StringVar(value=DEFAULT_PFX_PASSWORD)
        self.break_glass_var = tk.BooleanVar(value=True)
        self._field(form, 0, "Hostname (DNS-Name)", self.host_var)
        self._field(form, 1, "Weitere IP-Adressen (kommagetrennt)", self.ip_var)
        self._field(form, 2, "TLS-Port am Host", self.port_var)
        self._field(
            form, 3, "Passwort (PFX-Export)", self.pfx_var, show=PASSWORD_MASK
        )
        self.break_glass_check = ttk.Checkbutton(
            network,
            text="Break-Glass deaktivieren (Pre-Secret gewährt dann keine Adminrechte)",
            variable=self.break_glass_var,
            style="Card.TCheckbutton",
        )
        self.break_glass_check.pack(anchor="w", pady=(8, 0))
        self.pfx_hint = tk.Label(
            network,
            text=(
                "Hinweis: Das Standard-Passwort „smemo“ ist nur für Tests gedacht – "
                "für den Export bitte ein eigenes Passwort (mindestens "
                f"{MIN_PFX_PASSWORD_LENGTH} Zeichen) setzen."
            ),
            background=self.colors["card"],
            foreground=self.colors["muted"],
            font=("Segoe UI", 9),
            wraplength=760,
            justify="left",
            anchor="w",
        )
        self.pfx_hint.pack(fill="x", pady=(6, 0))
        self.pfx_var.trace_add("write", lambda *_args: self._sync_pfx_hint())
        self._sync_pfx_hint()

        certs = self._section(
            page,
            "ZERTIFIKAT & EXPORT",
            "Erzeugt eine lokale CA und ein Server-Zertifikat (server.crt/server.key für "
            "Caddy) sowie Exporte für Windows (PFX), Linux/macOS (PEM), Android/iOS (DER) "
            "und eine Anleitung unter certs/INSTALL.txt.",
        )
        cert_row = tk.Frame(certs, background=self.colors["card"])
        cert_row.pack(fill="x", pady=(8, 0))
        self._action_button(
            cert_row,
            "Zertifikat erzeugen",
            self._generate_certificates,
            style="Accent.TButton",
        )
        self.help_text = tk.Text(
            certs,
            height=6,
            wrap="word",
            relief="flat",
            bd=0,
            highlightthickness=0,
            background=self.colors["card"],
            foreground=self.colors["fg"],
            font=("Consolas", 9),
            state="disabled",
        )
        self.help_text.pack(fill="both", expand=True, pady=(8, 0))
        self._sync_state()
        self._show_help()

    # -- 4) Modelle ----------------------------------------------------------
    def _tab_models(self) -> None:
        colors = self.colors
        page = self._page(self.notebook, "3 · Modelle")
        section = self._section(
            page,
            "HARDWARE & MODELL-EMPFEHLUNG",
            "Der Assistent liest CPU-Kerne, Arbeitsspeicher und Grafikkarte und schlägt "
            "ein passendes lokales Whisper-Modell vor – starke Hardware bekommt ein "
            "größeres Modell, schwache ein kleineres. Alternativen bleiben wählbar.",
        )
        row = tk.Frame(section, background=colors["card"])
        row.pack(fill="x", pady=(8, 0))
        self._action_button(
            row,
            "Hardware erkennen & empfehlen",
            self._detect_hardware,
            style="Accent.TButton",
        )
        self.hardware_label = tk.Label(
            section,
            text="Noch nicht geprüft.",
            background=colors["card"],
            foreground=colors["muted"],
            font=("Segoe UI", 9),
            wraplength=760,
            justify="left",
            anchor="w",
        )
        self.hardware_label.pack(fill="x", pady=(8, 0))
        self.recommendation_label = tk.Label(
            section,
            text="",
            background=colors["card"],
            foreground=colors["fg"],
            font=("Segoe UI", 9),
            wraplength=760,
            justify="left",
            anchor="w",
        )
        self.recommendation_label.pack(fill="x", pady=(4, 0))
        self.model_choices_frame = tk.Frame(section, background=colors["card"])
        self.model_choices_frame.pack(fill="x", pady=(8, 0))
        apply_row = tk.Frame(section, background=colors["card"])
        apply_row.pack(fill="x", pady=(10, 0))
        ttk.Button(
            apply_row, text="Modell übernehmen", command=self._apply_models
        ).pack(side="left")
        self.model_status = tk.Label(
            apply_row,
            text="",
            background=colors["card"],
            foreground=colors["muted"],
            font=("Segoe UI", 9),
        )
        self.model_status.pack(side="left", padx=(10, 0))
        tk.Label(
            page,
            text=(
                "Gespeichert wird in config.json (whisper_model, whisper_device, "
                "whisper_compute_type, ollama_model). Danach das Backend neu starten."
            ),
            background=colors["bg"],
            foreground=colors["muted"],
            font=("Segoe UI", 9),
            wraplength=760,
            justify="left",
            anchor="w",
        ).pack(fill="x")

    def _detect_hardware(self) -> None:
        """Hardware im Hintergrund erkennen (nvidia-smi & Co. blockieren die UI nicht)."""
        self.model_status.configure(text="prüfe Hardware …")
        self._start_job(
            "Hardware erkennen",
            self._detect_profile,
            on_done=self._hardware_done,
            on_error=self._hardware_error,
        )

    @staticmethod
    def _detect_profile() -> tuple[Any, Any]:
        profile = hardware.detect()
        return profile, hardware.recommend(profile)

    def _hardware_error(self, exc: Exception) -> None:
        self.model_status.configure(text="")
        messagebox.showerror("Hardware-Erkennung", str(exc), parent=self)

    def _hardware_done(self, result: tuple[Any, Any]) -> None:
        profile, recommendation = result
        self._model_recommendation = recommendation
        summary = profile.summary()
        if profile.notes:
            summary += "\n" + "\n".join(profile.notes)
        self.hardware_label.configure(text=summary)
        self.recommendation_label.configure(
            text=f"Empfehlung: {recommendation.label} – {recommendation.reason}"
        )
        self._fill_model_choices(recommendation)
        self.model_status.configure(text="")

    def _fill_model_choices(self, recommendation: hardware.ModelRecommendation) -> None:
        for child in self.model_choices_frame.winfo_children():
            child.destroy()
        self._model_choices = [(f"Empfohlen: {recommendation.label}", recommendation.values)]
        self._model_choices.extend(recommendation.alternatives)
        self._model_var.set(self._model_choices[0][0])
        for label, values in self._model_choices:
            text = (
                f"{label}   ·   {values['whisper_model']} / {values['whisper_device']} / "
                f"{values['whisper_compute_type']}   ·   LLM {values['ollama_model']}"
            )
            ttk.Radiobutton(
                self.model_choices_frame,
                text=text,
                value=label,
                variable=self._model_var,
            ).pack(anchor="w")

    def _apply_models(self) -> None:
        if not self._model_choices:
            messagebox.showinfo(
                "Modell",
                "Bitte zuerst „Hardware erkennen & empfehlen“ ausführen.",
                parent=self,
            )
            return
        selected = self._model_var.get()
        values = next((v for label, v in self._model_choices if label == selected), None)
        if values is None:
            return
        try:
            path = apply_model_values(values, root=self._project_root())
        except Exception as exc:  # noqa: BLE001 - Fehler im Dialog zeigen
            messagebox.showerror("Speichern fehlgeschlagen", str(exc), parent=self)
            return
        self.model_status.configure(text=f"gespeichert: {path.name}")
        self._dirty = False
        self._refresh_summary()
        messagebox.showinfo(
            "Modell gespeichert",
            f"Whisper-Modell '{values['whisper_model']}' gespeichert.\n\n{path}\n\n"
            "Backend neu starten, damit die Änderung wirkt.",
            parent=self,
        )

    # -- 5) Datenbank --------------------------------------------------------
    def _tab_database(self) -> None:
        colors = self.colors
        page = self._page(self.notebook, "4 · Datenbank")
        section = self._section(
            page,
            "DATENBANK",
            "SQLite ist der aktive Standard (eine Datei unter data/). PostgreSQL, MariaDB "
            "und SQL Server lassen sich hier konfigurieren und testen – der Betrieb dieser "
            "Server-Datenbanken folgt (siehe docs/DATABASE.md).",
        )
        form = tk.Frame(section, background=colors["card"])
        form.pack(fill="x", pady=(8, 0))
        form.columnconfigure(1, weight=1)
        tk.Label(
            form,
            text="Datenbank",
            background=colors["card"],
            foreground=colors["fg"],
            font=("Segoe UI", 9),
            anchor="w",
        ).grid(row=0, column=0, sticky="w", pady=3)
        self.db_engine_var = tk.StringVar(value=ENGINE_LABELS["sqlite"])
        combo = ttk.Combobox(
            form,
            textvariable=self.db_engine_var,
            values=[ENGINE_LABELS[engine] for engine in ENGINES],
            state="readonly",
            width=44,
        )
        combo.grid(row=0, column=1, sticky="ew", padx=(10, 0), pady=3)
        combo.bind("<<ComboboxSelected>>", lambda _event: self._sync_db_fields())

        self.db_host_var = tk.StringVar(value="127.0.0.1")
        self.db_port_var = tk.StringVar(value="")
        self.db_name_var = tk.StringVar(value="smemo")
        self.db_user_var = tk.StringVar(value="smemo")
        self.db_password_var = tk.StringVar(value="")
        self._db_host = self._field(form, 1, "Host", self.db_host_var, track=False)
        self._db_port = self._field(form, 2, "Port", self.db_port_var, track=False)
        self._db_name = self._field(form, 3, "Datenbankname", self.db_name_var, track=False)
        self._db_user = self._field(form, 4, "Benutzer", self.db_user_var, track=False)
        self._db_password = self._field(
            form, 5, "Passwort", self.db_password_var, show=PASSWORD_MASK, track=False
        )

        driver_row = tk.Frame(section, background=colors["card"])
        driver_row.pack(fill="x", pady=(10, 0))
        tk.Label(
            driver_row,
            text="Treiber-Ziel:",
            background=colors["card"],
            foreground=colors["fg"],
            font=("Segoe UI", 9),
        ).pack(side="left")
        self.driver_target_var = tk.StringVar(value=DRIVER_TARGET_THIS)
        target_combo = ttk.Combobox(
            driver_row,
            textvariable=self.driver_target_var,
            values=(DRIVER_TARGET_THIS, DRIVER_TARGET_BACKEND),
            state="readonly",
            width=34,
        )
        target_combo.pack(side="left", padx=(8, 10))
        target_combo.bind("<<ComboboxSelected>>", lambda _event: self._sync_db_fields())
        self._action_button(driver_row, "Treiber installieren", self._install_driver)

        row = tk.Frame(section, background=colors["card"])
        row.pack(fill="x", pady=(10, 0))
        self._action_button(row, "Verbindung testen", self._test_db)
        self._action_button(row, "Datenbank anlegen", self._create_db, padx=(8, 0))
        self._action_button(
            row, "Speichern", self._save_db, style="Accent.TButton", padx=(8, 0)
        )
        self.db_status = tk.Label(
            row,
            text="",
            background=colors["card"],
            foreground=colors["muted"],
            font=("Segoe UI", 9),
            wraplength=420,
            justify="left",
        )
        self.db_status.pack(side="left", padx=(10, 0))
        self.db_hint = tk.Label(
            section,
            text="",
            background=colors["card"],
            foreground=colors["muted"],
            font=("Segoe UI", 9),
            wraplength=760,
            justify="left",
            anchor="w",
        )
        self.db_hint.pack(fill="x", pady=(8, 0))
        self._sync_db_fields()

    def _db_engine(self) -> str:
        label = self.db_engine_var.get()
        for engine in ENGINES:
            if ENGINE_LABELS[engine] == label:
                return engine
        return "sqlite"

    def _db_settings(self) -> DatabaseSettings:
        try:
            port = int(str(self.db_port_var.get()).strip() or 0)
        except ValueError:
            port = 0
        return DatabaseSettings(
            engine=self._db_engine(),
            host=self.db_host_var.get().strip(),
            port=port,
            name=self.db_name_var.get().strip(),
            user=self.db_user_var.get().strip(),
            password=self.db_password_var.get(),
        )

    def _sync_db_fields(self) -> None:
        engine = self._db_engine()
        is_sqlite = engine not in SERVER_ENGINES
        state = "disabled" if is_sqlite else "normal"
        for widget in (
            self._db_host,
            self._db_port,
            self._db_name,
            self._db_user,
            self._db_password,
        ):
            widget.configure(state=state)
        if is_sqlite:
            self.db_hint.configure(
                text="SQLite braucht keine Angaben: data/smemo.sqlite3 wird automatisch "
                "angelegt. Empfohlen für Einzelplatz-Installationen."
            )
        else:
            if not str(self.db_port_var.get()).strip():
                self.db_port_var.set(str(default_port(engine)))
            self.db_hint.configure(text=self._driver_hint(engine))
        self.db_status.configure(text="")

    def _driver_target(self) -> str:
        backend = self.driver_target_var.get() == DRIVER_TARGET_BACKEND
        return "backend" if backend else "this"

    def _target_python(self) -> Path | None:
        """Ziel-Python der Treiberprüfung (``None`` = laufender Prozess)."""
        if self._driver_target() != "backend":
            return None
        getter = getattr(self.actions, "backend_python", None)
        if not callable(getter):
            return None
        try:
            return getter()
        except Exception:  # noqa: BLE001 - Prüfung darf nicht scheitern
            return None

    def _driver_hint(self, engine: str) -> str:
        backend = self._driver_target() == "backend"
        target = "Backend-Umgebung (.venv)" if backend else "dieses Python"
        installed = driver_available(engine, python=self._target_python())
        text = (
            f"{ENGINE_LABELS[engine]} · Standardport {default_port(engine)} · "
            f"Treiber-Ziel: {target}. "
        )
        if installed:
            text += "Treiber installiert."
        else:
            text += (
                f"Treiber fehlt: {DRIVER_HINTS.get(engine, 'unbekannt')} – "
                "„Treiber installieren“ ausführen."
            )
        if backend:
            text += (
                " Test und Anlegen laufen im laufenden Python; für den Container den "
                "Treiber zusätzlich in backend/requirements.txt aufnehmen."
            )
        return text

    def _install_driver(self) -> None:
        """Installation anstoßen und auf die echte Fertigmeldung warten."""
        engine = self._db_engine()
        if engine not in SERVER_ENGINES:
            messagebox.showinfo("Treiber", "SQLite braucht keinen Treiber.", parent=self)
            return
        target = self._driver_target()
        target_python = self._target_python()
        self.db_status.configure(
            text="installiere Treiber … (Protokoll im Hauptfenster)",
            foreground=self.colors["muted"],
        )
        if not self._start_job(
            "Treiber prüfen",
            lambda: self._wait_for_driver(engine, target_python),
            on_done=self._driver_done,
        ):
            return
        self.run_action(
            "Datenbank-Treiber installieren",
            lambda: self.actions.install_database_driver(engine, target=target),
        )

    def _wait_for_driver(
        self, engine: str, python: Path | None, timeout: float = 120.0
    ) -> tuple[bool, str]:
        """Wartet, bis der Treiber importierbar ist (statt fester Versuchszahl)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if driver_available(engine, python=python):
                return True, "Treiber installiert."
            time.sleep(1.0)
        return False, "Treiber noch nicht gefunden – Protokoll im Hauptfenster prüfen."

    def _driver_done(self, result: tuple[bool, str]) -> None:
        ok, message = result
        self.db_status.configure(
            text=message, foreground=self.colors["ok"] if ok else self.colors["bad"]
        )
        if ok:
            self.db_hint.configure(text=self._driver_hint(self._db_engine()))

    def _create_db(self) -> None:
        settings = self._db_settings()
        root = self._project_root()
        self.db_status.configure(
            text="lege Datenbank an …", foreground=self.colors["muted"]
        )
        self._start_job(
            "Datenbank anlegen",
            lambda: create_database(settings, root=root),
            on_done=lambda result: self._db_done(result, settings.engine),
            on_error=self._db_error,
        )

    def _test_db(self) -> None:
        settings = self._db_settings()
        root = self._project_root()
        self.db_status.configure(text="prüfe …", foreground=self.colors["muted"])
        self._start_job(
            "Verbindung testen",
            lambda: check_connection(settings, root=root),
            on_done=self._db_tested,
            on_error=self._db_error,
        )

    def _db_error(self, exc: Exception) -> None:
        self.db_status.configure(
            text=f"{type(exc).__name__}: {exc}", foreground=self.colors["bad"]
        )

    def _db_tested(self, result: tuple[bool, str]) -> None:
        ok, message = result
        self.db_status.configure(
            text=message, foreground=self.colors["ok"] if ok else self.colors["bad"]
        )

    def _db_done(self, result: tuple[bool, str], engine: str) -> None:
        ok, message = result
        self.db_status.configure(
            text=message, foreground=self.colors["ok"] if ok else self.colors["bad"]
        )
        if ok:
            self.db_hint.configure(text=self._driver_hint(engine))

    def _save_db(self, *, quiet: bool = False) -> bool:
        settings = self._db_settings()
        try:
            path = apply_database_settings(settings, root=self._project_root())
        except Exception as exc:  # noqa: BLE001 - Fehler im Dialog zeigen
            messagebox.showerror("Speichern fehlgeschlagen", str(exc), parent=self)
            return False
        self.db_status.configure(
            text=f"gespeichert: {path.name}", foreground=self.colors["ok"]
        )
        self._dirty = False
        self._refresh_summary()
        if quiet:
            return True
        if settings.is_sqlite:
            messagebox.showinfo(
                "Datenbank gespeichert",
                "SQLite ist aktiv (data/smemo.sqlite3).\n\nDanach das Backend neu starten.",
                parent=self,
            )
        else:
            messagebox.showinfo(
                "Datenbank gespeichert",
                f"{settings.label}\n\nDie Zugangsdaten stehen in der .env. Der Betrieb "
                "dieser Server-Datenbank ist noch nicht implementiert – das Backend nutzt "
                "weiterhin SQLite (siehe docs/DATABASE.md).",
                parent=self,
            )
        return True

    # -- 6) Übersicht ---------------------------------------------------------
    def _tab_summary(self) -> None:
        colors = self.colors
        page = self._page(self.notebook, "6 · Übersicht")
        section = self._section(
            page,
            "ZUSAMMENFASSUNG",
            "Aktueller Stand aus .env, config.json und den Eingaben im Assistenten – plus "
            "die nächsten Schritte. „Alles speichern“ übernimmt Zugang, Netzwerk, "
            "Zertifikate und Datenbank in einem Schritt.",
        )
        self.summary_text = tk.Text(
            section,
            height=16,
            wrap="word",
            relief="flat",
            bd=0,
            highlightthickness=0,
            background=colors["card"],
            foreground=colors["fg"],
            font=("Consolas", 9),
            state="disabled",
        )
        self.summary_text.pack(fill="both", expand=True, pady=(8, 0))
        row = tk.Frame(section, background=colors["card"])
        row.pack(fill="x", pady=(10, 0))
        ttk.Button(row, text="Aktualisieren", command=self._refresh_summary).pack(
            side="left"
        )
        self._action_button(
            row, "Alles speichern", self._save_all, style="Accent.TButton", padx=(8, 0)
        )
        self._action_button(row, "setup.json laden", self._load_setup_json_button)
        self._action_button(
            row, "Als setup.json speichern", self._write_setup_json, padx=(8, 0)
        )

    def _summary_text(self) -> str:
        """Übersicht aus ``.env``, ``config.json`` und den aktuellen Eingaben."""
        root = self._project_root()
        env = read_env(root / ".env")
        port = (env.get("SMEMO_PORT") or "8080").strip() or "8080"
        lan = bool(self.lan_var.get())
        host = self.host_var.get().strip() or DEFAULT_LAN_HOST
        try:
            tls_port = str(validate_port(self.port_var.get()))
        except ValueError:
            tls_port = str(DEFAULT_TLS_PORT)
        token = self.token_var.get().strip() or (
            env.get("SMEMO_API_TOKEN") or ""
        ).strip()
        admin = (self.admin_var.get().strip() or self._admin_saved).strip()
        settings: dict[str, object] = {}
        loader = getattr(self.actions, "load_settings", None)
        if callable(loader):
            try:
                settings = dict(loader())
            except Exception:  # noqa: BLE001 - Anzeige darf nicht scheitern
                settings = {}
        whisper = str(settings.get("whisper_model", "unbekannt"))
        device = str(settings.get("whisper_device", "?"))
        compute = str(settings.get("whisper_compute_type", "?"))
        llm = str(settings.get("ollama_model", "") or "aus")
        engine = self._db_engine()
        certificate = (root / "certs" / "server.crt").is_file()

        lines = [
            "Smemo – Setup-Assistent · Übersicht",
            "",
            f"Lokal erreichbar     http://127.0.0.1:{port}",
            f"Netzwerk (Eingabe)   {'LAN mit TLS' if lan else 'nur lokal'}",
        ]
        if lan:
            lines.extend(
                [
                    f"Öffentliche Adresse  https://{host}:{tls_port}",
                    "Zertifikat           "
                    + (
                        "vorhanden (certs/server.crt)"
                        if certificate
                        else "noch nicht erzeugt"
                    ),
                ]
            )
        lines.extend(
            [
                "Zugangs-Token        "
                + (
                    f"gesetzt (endet auf …{token[-4:]})"
                    if token
                    else "fehlt – wird beim Speichern/Start erzeugt"
                ),
                "Admin-Startpasswort  "
                + (
                    "eigenes Passwort vorgemerkt"
                    if admin
                    else "zufälliges Startpasswort (Datei, 0600)"
                ),
                f"Whisper-Modell       {whisper} · {device} · {compute}",
                f"KI-Auswertung (LLM)  {llm}",
                f"Datenbank            {ENGINE_LABELS.get(engine, engine)}",
                "",
                "Nächste Schritte",
                "  1) „Alles speichern“ – Zugang, Netzwerk, Zertifikat, Datenbank",
                (
                    "  2) Backend neu starten (Häkchen unten erledigt das automatisch)"
                    if not self.restart_var.get()
                    else "  2) Backend wird nach dem Speichern neu gestartet"
                ),
            ]
        )
        if lan:
            lines.append("  3) CA auf den Geräten installieren: certs/INSTALL.txt")
            lines.append(f"  4) https://{host}:{tls_port} im Browser öffnen")
        else:
            lines.append(f"  3) http://127.0.0.1:{port} im Browser öffnen")
        return "\n".join(lines)

    def _refresh_summary(self) -> None:
        """Übersichtstext neu aufbauen (Tab-Wechsel, nach dem Speichern)."""
        widget = getattr(self, "summary_text", None)
        if widget is None:
            return
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("end", self._summary_text())
        widget.configure(state="disabled")

    # -- setup.json (Format des Headless-Setups) -----------------------------
    def _port_for_setup(self) -> int:
        env = read_env(self._project_root() / ".env")
        try:
            return validate_port(
                env.get("SMEMO_PORT"), default=8080, label="Der Port der Oberfläche"
            )
        except ValueError:
            return 8080

    def _write_setup_json(self) -> Path | None:
        """Aktuelle Werte als ``setup.json`` ablegen (Headless-Setup kann sie lesen)."""
        choices = self._validated_choices()
        if choices is None:
            return None
        database = self._db_settings()
        settings: dict[str, object] = {}
        loader = getattr(self.actions, "load_settings", None)
        if callable(loader):
            try:
                settings = dict(loader())
            except Exception:  # noqa: BLE001 - Export darf nicht scheitern
                settings = {}
        payload = {
            "port": self._port_for_setup(),
            "whisper_model": str(settings.get("whisper_model", "small")),
            "llm_model": str(settings.get("ollama_model", "")),
            "database": {
                "engine": database.engine,
                "host": database.host,
                "port": database.effective_port if not database.is_sqlite else 0,
                "name": database.name,
                "user": database.user,
                "password": database.password,
            },
            "lan": {
                "enabled": choices.enabled,
                "hostname": choices.hostname,
                "ip_addresses": list(choices.ip_addresses),
                "tls_port": choices.tls_port,
                "pfx_password": choices.pfx_password,
                "disable_break_glass": choices.disable_break_glass,
            },
            "admin_password": validate_admin_password(self.admin_var.get()),
        }
        target = self._project_root() / "setup.json"
        try:
            target.write_text(
                json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
        except OSError as exc:
            messagebox.showerror(
                "setup.json", f"Schreiben nicht möglich: {exc}", parent=self
            )
            return None
        self.status_label.configure(
            text=f"{target.name} geschrieben – enthält Zugangsdaten (nicht versionieren).",
            foreground=self.colors["ok"],
        )
        return target

    def _load_setup_json_button(self) -> None:
        self._load_setup_json(notify=True)

    def _load_setup_json(self, *, notify: bool = False) -> bool:
        """Werte aus ``setup.json`` übernehmen (Format des Headless-Setups)."""
        target = self._project_root() / "setup.json"
        if not target.is_file():
            if notify:
                messagebox.showinfo(
                    "setup.json",
                    f"Keine {target.name} in {target.parent} gefunden.",
                    parent=self,
                )
            return False
        try:
            payload = json.loads(target.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as exc:
            if notify:
                messagebox.showerror("setup.json", f"Nicht lesbar: {exc}", parent=self)
            return False
        if not isinstance(payload, dict):
            if notify:
                messagebox.showerror(
                    "setup.json", "Erwartet wird ein JSON-Objekt.", parent=self
                )
            return False
        try:
            self._apply_setup_payload(payload)
        except (TypeError, ValueError) as exc:
            if notify:
                messagebox.showerror("setup.json", str(exc), parent=self)
            return False
        self._dirty = False
        self._refresh_summary()
        if notify:
            self.status_label.configure(
                text=f"{target.name} geladen – Werte prüfen und speichern.",
                foreground=self.colors["warn"],
            )
        return True

    def _apply_setup_payload(self, payload: dict[str, Any]) -> None:
        """``setup.json``-Werte in die Eingaben übernehmen (defensiv geprüft)."""
        lan = payload.get("lan")
        if isinstance(lan, bool):
            self.lan_var.set(lan)
        elif isinstance(lan, dict):
            self.lan_var.set(bool(lan.get("enabled", False)))
            self.host_var.set(str(lan.get("hostname") or DEFAULT_LAN_HOST))
            raw_ips = lan.get("ip_addresses") or ()
            if isinstance(raw_ips, str):
                self.ip_var.set(raw_ips)
            elif isinstance(raw_ips, (list, tuple)):
                self.ip_var.set(", ".join(str(item) for item in raw_ips))
            self.port_var.set(str(lan.get("tls_port") or DEFAULT_TLS_PORT))
            self.pfx_var.set(str(lan.get("pfx_password") or DEFAULT_PFX_PASSWORD))
            self.break_glass_var.set(bool(lan.get("disable_break_glass", True)))

        database = payload.get("database")
        if isinstance(database, str):
            engine = normalize_engine(database)
            self.db_engine_var.set(ENGINE_LABELS.get(engine, ENGINE_LABELS["sqlite"]))
        elif isinstance(database, dict):
            engine = normalize_engine(str(database.get("engine") or "sqlite"))
            self.db_engine_var.set(ENGINE_LABELS.get(engine, ENGINE_LABELS["sqlite"]))
            self.db_host_var.set(str(database.get("host") or ""))
            self.db_port_var.set(str(database.get("port") or ""))
            self.db_name_var.set(str(database.get("name") or ""))
            self.db_user_var.set(str(database.get("user") or ""))
            self.db_password_var.set(str(database.get("password") or ""))

        admin_password = str(payload.get("admin_password") or "")
        if admin_password:
            self.admin_var.set(admin_password)

        self._sync_state()
        self._sync_db_fields()

    # -- Netzwerk: Zustand, Zertifikate, Speichern ---------------------------
    def _sync_state(self) -> None:
        state = "normal" if self.lan_var.get() else "disabled"
        for entry in self._lan_entries:
            entry.configure(state=state)
        # Break-Glass betrifft nur den LAN-Betrieb – lokal bleibt der Token gültig.
        self.break_glass_check.configure(state=state)

    def _sync_pfx_hint(self) -> None:
        """Schwaches PFX-Passwort kenntlich machen (Standard = nur für Tests)."""
        value = self.pfx_var.get().strip()
        weak = (
            not value
            or value == DEFAULT_PFX_PASSWORD
            or len(value) < MIN_PFX_PASSWORD_LENGTH
        )
        self.pfx_hint.configure(
            foreground=self.colors["warn"] if weak else self.colors["muted"]
        )

    def _show_help(self, text: str = "") -> None:
        if not text:
            text = (
                "Ablauf nach dem Speichern:\n"
                "1) Backend neu starten (Launcher -> „Backend starten“).\n"
                "2) Root-CA auf den Geräten installieren (siehe certs/INSTALL.txt).\n"
                "3) Smemo im Browser/App über https://<host>:<port> öffnen.\n\n"
                "Die CA bleibt lokal – ohne sie zeigt der Browser eine Warnung."
            )
        self.help_text.configure(state="normal")
        self.help_text.delete("1.0", "end")
        self.help_text.insert("end", text)
        self.help_text.configure(state="disabled")

    def _choices(self) -> LanSettings:
        enabled = bool(self.lan_var.get())
        # Nur im LAN-Modus prüfen – im lokalen Modus sind die Felder gesperrt
        # und ein alter Restwert darf das Speichern nicht blockieren.
        hostname = validate_hostname(self.host_var.get()) if enabled else DEFAULT_LAN_HOST
        ip_addresses = validate_ip_list(self.ip_var.get()) if enabled else ()
        tls_port = validate_port(self.port_var.get()) if enabled else DEFAULT_TLS_PORT
        pfx_password = (
            validate_pfx_password(self.pfx_var.get())
            if enabled
            else DEFAULT_PFX_PASSWORD
        )
        return LanSettings(
            enabled=enabled,
            hostname=hostname,
            ip_addresses=ip_addresses,
            tls_port=tls_port,
            pfx_password=pfx_password,
            disable_break_glass=bool(self.break_glass_var.get()),
        )

    def _validated_choices(self) -> LanSettings | None:
        try:
            return self._choices()
        except ValueError as exc:
            messagebox.showerror("Ungültige Eingabe", str(exc), parent=self)
            return None

    def _start_save(
        self,
        *,
        create_certs: bool,
        force_certs: bool,
        on_done: Callable[[WizardResult], None],
    ) -> None:
        """Speichern (inkl. Zertifikate) im Hintergrund – die UI bleibt bedienbar."""
        choices = self._validated_choices()
        if choices is None:
            return
        self.status_label.configure(text="Speichere Einstellungen …")
        self._start_job(
            "Einstellungen speichern",
            lambda: apply_lan_settings(
                choices,
                root=self._project_root(),
                create_certs=create_certs,
                force_certs=force_certs,
            ),
            on_done=on_done,
            on_error=self._save_failed,
        )

    def _save_failed(self, exc: Exception) -> None:
        self.status_label.configure(text="", foreground=self.colors["muted"])
        messagebox.showerror("Speichern fehlgeschlagen", str(exc), parent=self)

    def _store_result(self, result: WizardResult) -> None:
        """Ergebnis anzeigen, an den Launcher melden und Übersicht erneuern."""
        self.result = result
        if result.certificate_error:
            messagebox.showerror("Zertifikat", result.certificate_error, parent=self)
        self.status_label.configure(
            text="Einstellungen gespeichert."
            if result.ok
            else "Zertifikat fehlgeschlagen.",
            foreground=self.colors["ok"] if result.ok else self.colors["bad"],
        )
        if result.ok:
            self._dirty = False
        if self.on_saved is not None:
            self.on_saved(result)
        self._refresh_summary()

    def _certificates_done(self, result: WizardResult) -> None:
        self._store_result(result)
        instructions = result.instructions_path
        if instructions is not None and instructions.is_file():
            try:
                self._show_help(instructions.read_text(encoding="utf-8"))
            except OSError:
                self._show_help()

    def _generate_certificates(self) -> None:
        if not self.lan_var.get():
            messagebox.showinfo(
                "Nur lokal",
                "Zertifikate werden nur im LAN-Modus benötigt. Bitte „LAN mit TLS“ wählen.",
                parent=self,
            )
            return
        self._start_save(
            create_certs=True, force_certs=True, on_done=self._certificates_done
        )

    def _save_all(self) -> None:
        """Zugang, Netzwerk/Zertifikate und Datenbank in einem Schritt speichern."""
        self._start_save(
            create_certs=bool(self.lan_var.get()),
            force_certs=False,
            on_done=self._save_all_done,
        )

    def _save_all_done(self, result: WizardResult) -> None:
        self._store_result(result)
        access_ok = self._save_access(quiet=True) is not None
        db_ok = self._save_db(quiet=True)
        self._refresh_summary()
        self.notebook.select(self.summary_index)
        if not (result.ok and access_ok and db_ok):
            self.status_label.configure(
                text="Teilweise gespeichert – Details in den Tabs.",
                foreground=self.colors["bad"],
            )
            return
        self._dirty = False
        if self.restart_var.get():
            self.status_label.configure(
                text="Gespeichert – Backend wird neu gestartet.",
                foreground=self.colors["ok"],
            )
            self.run_action("Backend neu starten", self.actions.restart_backend)
        else:
            self.status_label.configure(
                text="Gespeichert – Backend bei Bedarf neu starten.",
                foreground=self.colors["ok"],
            )

    def _save_access(self, *, quiet: bool = False) -> Path | None:
        """Zugangs-Token und Admin-Startpasswort in die ``.env`` schreiben."""
        try:
            password = validate_admin_password(self.admin_var.get())
        except ValueError as exc:
            self.access_status.configure(text=str(exc), foreground=self.colors["bad"])
            if not quiet:
                messagebox.showerror("Ungültiges Passwort", str(exc), parent=self)
            return None
        try:
            path = apply_access_settings(
                AccessSettings(
                    admin_password=password, token=self.token_var.get().strip()
                ),
                root=self._project_root(),
            )
        except Exception as exc:  # noqa: BLE001 - Fehler im Dialog zeigen
            self.access_status.configure(
                text=f"Speichern fehlgeschlagen: {exc}", foreground=self.colors["bad"]
            )
            if not quiet:
                messagebox.showerror("Speichern fehlgeschlagen", str(exc), parent=self)
            return None
        if password:
            self._admin_saved = password
        # Der Token kann durch ensure_env neu entstanden sein – Feld aktualisieren.
        self.token_var.set(current_token(self._project_root()))
        self._update_token_status()
        self.access_status.configure(
            text=f"gespeichert: {path.name}", foreground=self.colors["ok"]
        )
        self._dirty = False
        self._refresh_summary()
        return path

    def _copy_token(self) -> None:
        """Token in die Zwischenablage legen (für Client/App-Einrichtung)."""
        token = self.token_var.get().strip()
        if not token:
            messagebox.showinfo(
                "Token",
                "Es ist noch kein Token gesetzt – bitte „Zugang speichern“ oder das "
                "Backend starten.",
                parent=self,
            )
            return
        self.clipboard_clear()
        self.clipboard_append(token)
        self.update_idletasks()
        self.token_status.configure(
            text="Token in die Zwischenablage kopiert.", foreground=self.colors["ok"]
        )

    def _new_token(self) -> None:
        """Neuen Token erzeugen (bricht bestehende Client-/App-Zugänge)."""
        if not messagebox.askyesno(
            "Neuen Token erzeugen?",
            "Der bisherige Token wird ungültig. Aufnahme-Client, Mobile-App und "
            "gespeicherte Skripte müssen danach neu eingerichtet werden.\n\n"
            "Neuen Token erzeugen?",
            parent=self,
        ):
            return
        self.token_var.set(generate_token())
        self._update_token_status()
        self.token_status.configure(
            text=(
                "Neuer Token erzeugt – mit „Alles speichern“ bzw. „Zugang speichern“ "
                "übernehmen und das Backend neu starten."
            ),
            foreground=self.colors["warn"],
        )

    def _update_token_status(self) -> None:
        token = self.token_var.get().strip()
        if token:
            self.token_status.configure(
                text=f"Token gesetzt ({len(token)} Zeichen, endet auf …{token[-4:]}).",
                foreground=self.colors["muted"],
            )
        else:
            self.token_status.configure(
                text=(
                    "Noch kein Token in der .env – er wird beim Speichern bzw. beim "
                    "Backend-Start erzeugt und erscheint danach hier."
                ),
                foreground=self.colors["warn"],
            )

    def _load_access(self) -> None:
        """Vorhandenen Token und Admin-Startwert aus der ``.env`` anzeigen."""
        root = self._project_root()
        self.token_var.set(current_token(root))
        self._admin_saved = (
            read_env(root / ".env").get("SMEMO_ADMIN_INITIAL_PASSWORD") or ""
        ).strip()
        self._update_token_status()

    def _project_root(self) -> Path:
        """Projektordner (Tests dürfen ``actions`` ohne ``root`` übergeben)."""
        return Path(getattr(self.actions, "root", "."))

    def _load_database(self) -> None:
        """Datenbank-Auswahl aus der ``.env`` übernehmen (nichts unbemerkt überschreiben)."""
        env = read_env(self._project_root() / ".env")
        engine = normalize_engine(env.get("SMEMO_DB_ENGINE") or "sqlite")
        self.db_engine_var.set(ENGINE_LABELS.get(engine, ENGINE_LABELS["sqlite"]))
        self.db_host_var.set(env.get("SMEMO_DB_HOST") or "127.0.0.1")
        port = (env.get("SMEMO_DB_PORT") or "").strip()
        if not port and engine in SERVER_ENGINES:
            port = str(default_port(engine))
        self.db_port_var.set(port)
        self.db_name_var.set(env.get("SMEMO_DB_NAME") or "smemo")
        self.db_user_var.set(env.get("SMEMO_DB_USER") or "smemo")
        self.db_password_var.set(env.get("SMEMO_DB_PASSWORD") or "")
        self._sync_db_fields()

    # -- Voraussetzungen: Prüfung im Dialog ----------------------------------
    def _install_missing(self) -> None:
        """Installation im Hauptfenster starten; danach hier erneut prüfen."""
        self.run_action(
            "Fehlendes installieren", lambda: self.actions.install(rebuild=False)
        )
        self.checks_hint.configure(
            text="Installation läuft im Hauptfenster – Prüfung folgt automatisch.",
            foreground=self.colors["muted"],
        )
        self.after(3000, self._run_checks)

    def _run_checks(self) -> None:
        """Voraussetzungen im Hintergrund prüfen und das Ergebnis hier anzeigen."""
        self._clear_checks()
        self.checks_hint.configure(
            text="prüfe Voraussetzungen …", foreground=self.colors["muted"]
        )
        self._start_job(
            "Voraussetzungen prüfen",
            self.actions.requirements,
            on_done=self._render_checks,
            on_error=self._check_error,
        )

    def _check_error(self, exc: Exception) -> None:
        self.checks_hint.configure(
            text=f"Prüfung fehlgeschlagen: {type(exc).__name__}: {exc}",
            foreground=self.colors["bad"],
        )

    def _clear_checks(self) -> None:
        for child in self.checks_frame.winfo_children():
            if child is self.checks_hint:
                continue
            child.destroy()

    def _render_checks(self, checks: list[Any]) -> None:
        """Prüfergebnisse mit Symbol, Detail und Hinweis im Tab anzeigen."""
        self._clear_checks()
        if not checks:
            self.checks_hint.configure(
                text="Keine Prüfungen verfügbar.", foreground=self.colors["muted"]
            )
            return
        ready = 0
        for check in checks:
            ok = bool(getattr(check, "ok", False))
            optional = bool(getattr(check, "optional", False))
            symbol = getattr(check, "symbol", "✓" if ok else ("–" if optional else "✗"))
            name = str(getattr(check, "name", "Prüfung"))
            detail = str(getattr(check, "detail", "") or "")
            hint = str(getattr(check, "hint", "") or "")
            if ok:
                ready += 1
                color = self.colors["ok"]
            elif optional:
                color = self.colors["muted"]
            else:
                color = self.colors["bad"]
            tk.Label(
                self.checks_frame,
                text=f"{symbol}  {name}" + (f" · {detail}" if detail else ""),
                background=self.colors["card"],
                foreground=color,
                font=("Segoe UI", 9),
                wraplength=760,
                justify="left",
                anchor="w",
            ).pack(fill="x", pady=(2, 0))
            if not ok and hint:
                tk.Label(
                    self.checks_frame,
                    text=f"      → {hint}",
                    background=self.colors["card"],
                    foreground=self.colors["muted"],
                    font=("Segoe UI", 8),
                    wraplength=740,
                    justify="left",
                    anchor="w",
                ).pack(fill="x")
        self.checks_hint.configure(
            text=f"{ready}/{len(checks)} erfüllt – Details siehe oben.",
            foreground=(
                self.colors["ok"] if ready == len(checks) else self.colors["warn"]
            ),
        )

    # -- Änderungen verfolgen ------------------------------------------------
    def _bind_dirty(self) -> None:
        """Eingaben verfolgen, um beim Schließen an Ungespeichertes zu erinnern."""
        for variable in (
            self.lan_var,
            self.host_var,
            self.ip_var,
            self.port_var,
            self.pfx_var,
            self.break_glass_var,
            self.admin_var,
            self.token_var,
            self.db_engine_var,
            self.db_host_var,
            self.db_port_var,
            self.db_name_var,
            self.db_user_var,
            self.db_password_var,
            self.driver_target_var,
            self._model_var,
            self.restart_var,
        ):
            variable.trace_add("write", self._mark_dirty)

    def _mark_dirty(self, *_args: Any) -> None:
        self._dirty = True

    def _close(self) -> None:
        """Dialog schließen – bei ungespeicherten Eingaben nachfragen."""
        if self._dirty and not messagebox.askyesno(
            "Schließen",
            "Einige Eingaben sind noch nicht gespeichert. Trotzdem schließen?",
            parent=self,
        ):
            return
        self.destroy()


__all__ = ["SetupWizardDialog"]
