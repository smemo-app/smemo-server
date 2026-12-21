"""FastAPI-Anwendung: Wiring, Security-Header, Maintenance, UI.

Start (lokal):   ``uvicorn app.main:create_app --factory --app-dir backend --host 127.0.0.1 --port 8080``
Start (Docker):  siehe ``Dockerfile`` / ``docker-compose.yml``
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .api import (
    routes_analysis,
    routes_batch,
    routes_capture,
    routes_chat,
    routes_folders,
    routes_people,
    routes_profiles,
    routes_rag,
    routes_sessions,
    routes_system,
    routes_tags,
    routes_tasks,
    routes_ui,
    routes_uploads,
    routes_users,
)
from .api.deps import AppContext
from . import repository as repo
from .auth import AuthService
from .config import Settings, __version__ as app_version, get_settings
from .crypto.audit import AuditLog
from .crypto.owners import KeyService
from .crypto import Keyring
from .db import Database
from .db_crypto import FieldCodec
from .engines import build_engines
from .i18n import LANGUAGE_COOKIE, language_from_header, normalize_language
from .llm import build_llm_router
from .logs import configure_logging
from .pipeline import (
    AnalysisService,
    ChatJobManager,
    ChatService,
    JobScheduler,
    LiveTranscriber,
    PipelineRunner,
    PipelineWorker,
    RAGService,
    TaskDispatcher,
)
from .llm import TaskConfig, TaskRouter
from .ratelimit import RateLimiter
from .security import require_token
from .storage import Storage
from .uiprefs import THEME_COOKIE, normalize_theme
from .utils import utcnow
from .vault import FileVault

logger = logging.getLogger("smemo")

BASE_DIR = Path(__file__).parent
TEMPLATES_DIR = BASE_DIR / "templates"
STATIC_DIR = BASE_DIR / "static"

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Permissions-Policy": (
        "camera=(), microphone=(self), display-capture=(self), geolocation=()"
    ),
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "media-src 'self'; connect-src 'self'; font-src 'self'; base-uri 'none'; "
        "form-action 'self'; frame-ancestors 'none'"
    ),
}


def _asset_version() -> str:
    """Cache-Busting-Token für ``/static`` (ändert sich bei jedem Image-Neubau).

    Ohne Token liefern Browser nach einem Update u. U. die alte ``app.js`` bzw.
    ``page-session.js`` aus dem Cache – neue UI-Funktionen blieben dann unsichtbar.
    """
    newest = 0.0
    for directory in (TEMPLATES_DIR, STATIC_DIR):
        for path in directory.rglob("*"):
            try:
                newest = max(newest, path.stat().st_mtime)
            except OSError:
                continue
    return f"{app_version}-{int(newest)}"


def validate_settings(settings: Settings) -> None:
    """Nur noch Warnungen (kein Shared-Token mehr): unsichere Netzwerkbindung."""
    _warn_unsafe_network(settings)


def _warn_unsafe_network(settings: Settings) -> None:
    """Nicht-Loopback-Bindung ohne TLS ist ein Fehlkonfigurationsrisiko."""
    host = (settings.host or "").strip().lower()
    if host in {"127.0.0.1", "localhost", "::1", "[::1]", ""}:
        return
    if settings.https_enabled:
        return
    logger.warning(
        "SMEMO_HOST=%s bindet die API außerhalb von Loopback, aber es ist kein "
        "TLS/public_origin konfiguriert. Die Oberfläche nur über den TLS-Proxy "
        "erreichbar machen (Caddy) – unverschlüsseltes LAN vermeiden.",
        settings.host,
    )


def _origin_matches(request: Request, origin: str) -> bool:
    """Origin-Host muss zum Host der Anfrage passen (Same-Origin-Policy)."""
    parsed = urlparse(origin)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    hostname = (request.url.hostname or "").lower()
    return bool(hostname) and parsed.hostname.lower() == hostname


def _recover_interrupted_sessions(db: Database) -> None:
    """Nach einem Neustart hängen gebliebene Jobs sichtbar als Fehler markieren."""
    rows = db.query(
        "SELECT id FROM sessions WHERE status IN "
        "('queued','preparing','transcribing','diarizing','analyzing')"
    )
    for row in rows:
        db.execute(
            "UPDATE sessions SET status = 'failed', stage_message = '', error = ?, updated_at = ? "
            "WHERE id = ?",
            (
                "Verarbeitung durch Serverneustart unterbrochen – "
                "bitte 'Neu verarbeiten' auslösen.",
                utcnow().isoformat(timespec="seconds"),
                row["id"],
            ),
        )
    # Wartende/laufende Auswertungen gingen beim Neustart verloren (kein Job mehr).
    analyses = db.query("SELECT id FROM analyses WHERE status IN ('queued', 'running')")
    for row in analyses:
        db.execute(
            "UPDATE analyses SET status = 'failed', error = ?, started_at = NULL WHERE id = ?",
            (
                "Durch Serverneustart unterbrochen – bitte erneut starten.",
                row["id"],
            ),
        )
    # Chat-Antworten laufen im Speicher; nach einem Neustart gibt es keinen Job
    # mehr. Hängende „streaming“-Nachrichten als unterbrochen markieren.
    messages = db.query("SELECT id FROM chat_messages WHERE status = 'streaming'")
    for row in messages:
        db.execute(
            "UPDATE chat_messages SET status = 'failed', error = ? WHERE id = ?",
            (
                "Durch Serverneustart unterbrochen – bitte erneut senden.",
                row["id"],
            ),
        )


def _cleanup_once(context: AppContext) -> None:
    """Abgelaufene Capture-Sessions, Anmeldungen und temporäre Dateien aufräumen."""
    from . import repository as repo

    settings = context.settings
    try:
        context.auth.purge_expired()
    except Exception:  # noqa: BLE001 - Wartung darf nie den Server beenden
        logger.debug("Aufräumen abgelaufener Anmeldungen fehlgeschlagen", exc_info=True)
    now = utcnow()
    cutoff = now - timedelta(minutes=settings.capture_session_ttl_minutes)
    for row in context.db.query("SELECT id, created_at FROM sessions WHERE status = 'capturing'"):
        try:
            created_at = datetime.fromisoformat(str(row["created_at"]).replace("Z", "+00:00"))
        except (ValueError, AttributeError):
            created_at = now
        if created_at < cutoff:
            repo.update_session(
                context.db,
                row["id"],
                status="failed",
                stage_message="",
                error=(
                    "Aufnahme abgebrochen: keine Chunks mehr empfangen "
                    f"(TTL {settings.capture_session_ttl_minutes} min)."
                ),
            )
            repo.add_event(
                context.db, row["id"], "Capture-Session wegen Timeout beendet.", "warning"
            )

    tmp_cutoff = (now - timedelta(minutes=settings.temp_ttl_minutes)).timestamp()
    for path in context.storage.tmp_dir.glob("*"):
        try:
            if path.is_file() and path.stat().st_mtime < tmp_cutoff:
                path.unlink(missing_ok=True)
        except OSError:
            continue


async def _maintenance_loop(context: AppContext, interval_seconds: float = 300.0) -> None:
    while True:
        try:
            await asyncio.sleep(interval_seconds)
            await asyncio.to_thread(_cleanup_once, context)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - Wartung darf nie den Server beenden
            logger.exception("Wartungsdurchlauf fehlgeschlagen")


def _warn_orphaned_files(storage: Storage) -> None:
    """Warnt, wenn ein NEUER Master-Key erzeugt wurde, aber verschlüsselte Dateien existieren.

    Dann fehlt ``data/keys/master.key`` (verloren/nie gesichert) und die Dateien
    aus Stufe 2 sind ohne den alten Key nicht mehr entschlüsselbar.
    """
    from .crypto.files import is_sealed_file

    checked = 0
    for base in ("raw", "work", "profiles"):
        folder = storage.root / base
        if not folder.is_dir():
            continue
        for path in folder.rglob("*"):
            if not path.is_file():
                continue
            checked += 1
            if is_sealed_file(path):
                logger.error(
                    "Neuer Master-Key erzeugt, aber verschlüsselte Dateien gefunden "
                    "(z. B. %s): Ohne den ALTEN data/keys/master.key sind diese Dateien "
                    "nicht lesbar. Backup einspielen oder Aufnahmen neu hochladen.",
                    path,
                )
                return
            if checked >= 200:
                return


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings)
    validate_settings(settings)
    settings.ensure_directories()

    database = Database(settings.db_path)
    database.init_schema()
    # Envelope-Verschlüsselung: Master-Key (versioniert) + separater Admin-KEK.
    keyring = Keyring(settings.keyring_path)
    admin_keyring = Keyring(settings.admin_key_path, info_prefix="smemo/admin-kek")
    audit_log = AuditLog(database, keyring)
    keys = KeyService(database, keyring, admin_keyring, audit_log)
    keys.ensure_all()
    # Stufe 3: inhaltliche DB-Texte versiegeln (pro Wert ein eigener DEK).
    database.codec = FieldCodec(
        keyring.db_key,
        key_id=keyring.key_id,
        enabled=settings.encrypt_fields,
        keys=keys,
    )
    storage = Storage(settings)
    storage.attach_vault(
        FileVault(
            key=keyring.file_key,
            root=storage.root,
            tmp_dir=storage.tmp_dir,
            key_id=keyring.key_id,
            enabled=settings.encrypt_files,
            keys=keys,
            owner_for=lambda relative: repo.owner_for_path(database, relative),
        )
    )
    engines = build_engines(settings)
    llm = build_llm_router(settings)
    if keyring.created:
        _warn_orphaned_files(storage)
    # Zentrale Prioritäts-Warteschlange: ein Arbeits-Thread für alle schweren
    # Schritte, LLM-Aufgaben drosseln ihn (statt ihn abzubrechen).
    worker = PipelineWorker(
        keep_free_cores=settings.pipeline_cpu_cores_reserved,
        low_priority=settings.pipeline_low_priority,
    )
    scheduler = JobScheduler(
        aging_seconds=settings.queue_aging_seconds,
        on_throttle=worker.set_throttled,
    )
    analysis = AnalysisService(settings, database, llm, scheduler=scheduler)
    rag = RAGService(settings, database, llm)
    task_config = TaskConfig(settings)
    task_dispatcher = TaskDispatcher(settings=settings, llm=llm, task_config=task_config)
    task_router = TaskRouter(settings=settings, llm=llm, task_config=task_config)
    chat = ChatService(
        settings,
        database,
        storage,
        llm,
        rag=rag,
        scheduler=scheduler,
        task_dispatcher=task_dispatcher,
        task_router=task_router,
    )
    chat_jobs = ChatJobManager(chat)
    auth = AuthService(settings, database, keyring, keys=keys)
    runner = PipelineRunner(
        settings,
        storage,
        database,
        engines,
        analysis,
        worker=worker,
        rag=rag,
        llm=llm,
        scheduler=scheduler,
    )
    live = LiveTranscriber(settings, storage, database, engines, worker=worker)
    context = AppContext(
        settings=settings,
        storage=storage,
        db=database,
        engines=engines,
        llm=llm,
        analysis=analysis,
        chat=chat,
        chat_jobs=chat_jobs,
        rag=rag,
        runner=runner,
        live=live,
        worker=worker,
        scheduler=scheduler,
        task_dispatcher=task_dispatcher,
        keyring=keyring,
        keys=keys,
        audit=audit_log,
        auth=auth,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        # Uvicorn setzt seine Logger nach dem App-Import neu – Datei-Handler hier
        # erneut anhängen, damit auch Uvicorn-Zeilen in der Logdatei (/logs) landen.
        configure_logging(settings)
        maintenance = asyncio.create_task(_maintenance_loop(context))
        logger.info(
            "Smemo %s bereit (data=%s, stt=%s, diarization=%s, llm=%s, worker=%s, "
            "multi_user=%s)",
            app_version,
            settings.data_root,
            engines.stt.name,
            engines.diarization.name,
            llm.default_provider,
            worker.describe(),
            settings.multi_user,
        )
        try:
            yield
        finally:
            maintenance.cancel()
            try:
                await maintenance
            except asyncio.CancelledError:
                pass
            await llm.aclose()
            worker.shutdown()

    app = FastAPI(
        title="Smemo",
        version=app_version,
        description="Lokale Audio-Transkription, Sprechererkennung und LLM-Auswertung.",
        lifespan=lifespan,
        docs_url="/api/docs" if settings.enable_docs else None,
        redoc_url=None,
        openapi_url="/api/openapi.json" if settings.enable_docs else None,
    )
    app.state.settings = settings
    app.state.context = context
    # Rate-Limit für Login: Fehlversuche je Client-IP und Zeitfenster.
    app.state.auth_limiter = RateLimiter(
        attempts=max(1, settings.auth_rate_limit_attempts),
        window_seconds=max(10.0, float(settings.auth_rate_limit_window_seconds)),
    )
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    templates.env.globals["asset_version"] = _asset_version()
    app.state.templates = templates
    # Hintergrund-Download von Ollama-Modellen (Admin-UI, /api/llm/models/pull).
    app.state.model_pull = {
        "model": "",
        "provider": "",
        "status": "idle",
        "step": "",
        "detail": "",
        "completed": 0,
        "total": 0,
        "started_at": "",
        "finished_at": "",
    }
    app.state.model_pull_task = None

    # Host-Header prüfen (DNS-Rebinding) – Loopback und public_origin sind erlaubt.
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=list(settings.allowed_host_list)
    )

    # Globales DDoS-Rate-Limit (pro Client-IP). Statik/Health bleiben frei.
    request_limiter = (
        RateLimiter(
            attempts=settings.request_rate_limit_attempts,
            window_seconds=float(settings.request_rate_limit_window_seconds),
        )
        if settings.request_rate_limit_attempts > 0
        else None
    )

    @app.middleware("http")
    async def guard(request: Request, call_next):
        # 0) Request-ID für Audit-Einträge (Dedupe je Anfrage).
        request.state.request_id = secrets.token_hex(8)
        # Sprache aus Cookie (oder Accept-Language) ermitteln.
        cookie_lang = request.cookies.get(LANGUAGE_COOKIE)
        request.state.lang = (
            normalize_language(cookie_lang)
            if cookie_lang
            else language_from_header(request.headers.get("accept-language", ""))
        )
        # Farbschema aus Cookie (system = Standard, folgt prefers-color-scheme).
        request.state.theme = normalize_theme(request.cookies.get(THEME_COOKIE))
        # 1) DDoS-Schutz: zu viele Anfragen je IP in kurzer Zeit -> 429.
        path = request.url.path
        if (
            request_limiter is not None
            and not path.startswith("/static/")
            and path != "/api/health"
        ):
            client_ip = request.client.host if request.client else ""
            if client_ip:
                allowed, retry_after = request_limiter.check("req:" + client_ip)
                if not allowed:
                    return PlainTextResponse(
                        "Zu viele Anfragen – bitte kurz warten.",
                        status_code=429,
                        headers={"Retry-After": str(max(1, int(retry_after)))},
                    )
                request_limiter.register("req:" + client_ip)
        # 2) Cross-Origin-Schreibzugriffe ablehnen (auch ohne CORS-Konfiguration).
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = (request.headers.get("origin") or "").strip()
            if origin and not _origin_matches(request, origin):
                return PlainTextResponse("Cross-Origin nicht erlaubt.", status_code=403)
        response = await call_next(request)
        for header, value in SECURITY_HEADERS.items():
            response.headers.setdefault(header, value)
        if settings.https_enabled and settings.hsts_seconds > 0:
            response.headers.setdefault(
                "Strict-Transport-Security", f"max-age={int(settings.hsts_seconds)}"
            )
        return response

    protected = [Depends(require_token)]
    app.include_router(routes_system.public_router)
    app.include_router(routes_sessions.router, dependencies=protected)
    app.include_router(routes_capture.router, dependencies=protected)
    app.include_router(routes_analysis.router, dependencies=protected)
    app.include_router(routes_chat.router, dependencies=protected)
    app.include_router(routes_folders.router, dependencies=protected)
    app.include_router(routes_tags.router, dependencies=protected)
    app.include_router(routes_batch.router, dependencies=protected)
    app.include_router(routes_uploads.router, dependencies=protected)
    app.include_router(routes_people.router, dependencies=protected)
    app.include_router(routes_people.session_router, dependencies=protected)
    app.include_router(routes_rag.router, dependencies=protected)
    app.include_router(routes_profiles.router, dependencies=protected)
    app.include_router(routes_users.router, dependencies=protected)
    app.include_router(routes_system.router, dependencies=protected)
    app.include_router(routes_tasks.router, dependencies=protected)
    app.include_router(routes_ui.router)

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    if settings.multi_user:
        auth.bootstrap_admin()
        # Der Bootstrap legt ggf. den Admin an – KEK dafür nachziehen.
        keys.ensure_all()
    logger.info(
        "Schlüssel: Master %s (aktiv, %d Version(en)), Admin-KEK %s",
        keyring.active_version,
        len(keyring.versions),
        admin_keyring.active_version,
    )
    _recover_interrupted_sessions(database)
    return app

