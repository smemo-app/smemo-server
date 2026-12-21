"""API-Router (alle Endpunkte unter ``/api``)."""

from . import (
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

__all__ = [
    "routes_analysis",
    "routes_batch",
    "routes_capture",
    "routes_chat",
    "routes_folders",
    "routes_people",
    "routes_profiles",
    "routes_rag",
    "routes_sessions",
    "routes_system",
    "routes_tags",
    "routes_tasks",
    "routes_ui",
    "routes_uploads",
    "routes_users",
]
