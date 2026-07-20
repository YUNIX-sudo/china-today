"""Admin panel (FastAPI + HTMX) for the editor — roadmap step 5.

Purpose: calibrate the pipeline without touching code or SSHing in.
- Dashboard: per-status counts + top L1 drop reasons + recent posts.
- Inspect filtered/passed posts (why each was dropped) to tune `filters.yaml`.
- Edit `filters.yaml` / `sources.yaml` / `llm.yaml` in the browser. Edits are
  VALIDATED against the pydantic schema before writing; a valid write lands on
  disk and the running workers hot-reload it via watchfiles (no restart).

Optional dep bundle: `pip install .[admin]`. Templates are Jinja2 (see
`templates/`, authored separately). Runs as its own container/process with its
own DB connection.
"""

from __future__ import annotations

from pathlib import Path

import structlog
import yaml
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ValidationError

from ..config import (
    ConfigStore,
    FiltersConfig,
    LLMConfig,
    Settings,
    SourcesConfig,
    get_settings,
)
from ..db import Database
from ..logging_setup import setup_logging
from ..models import Status

log = structlog.get_logger(__name__)

_TEMPLATES = Jinja2Templates(directory=str(Path(__file__).with_name("templates")))

# name -> (yaml filename, schema) — the three editable config files.
_CONFIG_FILES: dict[str, tuple[str, type[BaseModel]]] = {
    "filters": ("filters.yaml", FiltersConfig),
    "sources": ("sources.yaml", SourcesConfig),
    "llm": ("llm.yaml", LLMConfig),
}


def create_app(settings: Settings | None = None) -> FastAPI:
    setup_logging()
    settings = settings or get_settings()
    config = ConfigStore(settings)
    db = Database(settings.postgres_dsn)
    app = FastAPI(title="China Today — Admin")

    @app.on_event("startup")
    async def _startup() -> None:
        await db.connect()

    @app.on_event("shutdown")
    async def _shutdown() -> None:
        await db.close()

    # ---- dashboard -----------------------------------------------------

    @app.get("/", response_class=HTMLResponse)
    async def dashboard(request: Request) -> HTMLResponse:
        counts = await db.status_counts()
        reasons = await db.drop_reasons()
        posts = await db.recent_posts(limit=30)
        return _TEMPLATES.TemplateResponse(
            "dashboard.html",
            {
                "request": request,
                "counts": counts,
                "reasons": reasons,
                "posts": posts,
                "statuses": [s.value for s in Status],
            },
        )

    # ---- posts (HTMX partial, filterable by status) -------------------

    @app.get("/posts", response_class=HTMLResponse)
    async def posts(request: Request, status: str | None = None) -> HTMLResponse:
        st = None
        if status:
            try:
                st = Status(status)
            except ValueError as exc:
                raise HTTPException(400, f"unknown status: {status}") from exc
        rows = await db.recent_posts(status=st, limit=50)
        return _TEMPLATES.TemplateResponse(
            "_posts.html", {"request": request, "posts": rows}
        )

    # ---- config editors ------------------------------------------------

    @app.get("/config/{name}", response_class=HTMLResponse)
    async def config_get(request: Request, name: str) -> HTMLResponse:
        filename, _schema = _config_entry(name)
        path = settings.config_dir / filename
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        return _TEMPLATES.TemplateResponse(
            "config.html",
            {"request": request, "name": name, "filename": filename, "text": text,
             "error": None, "saved": False},
        )

    @app.post("/config/{name}", response_class=HTMLResponse)
    async def config_post(
        request: Request, name: str, content: str = Form(...)
    ) -> HTMLResponse:
        filename, schema = _config_entry(name)
        error = _validate(schema, content)
        saved = False
        if error is None:
            (settings.config_dir / filename).write_text(content, encoding="utf-8")
            config.reload_all()  # local view; workers reload via watchfiles
            saved = True
            log.info("admin.config_saved", name=name)
        return _TEMPLATES.TemplateResponse(
            "config.html",
            {"request": request, "name": name, "filename": filename,
             "text": content, "error": error, "saved": saved},
        )

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return app


def _config_entry(name: str) -> tuple[str, type[BaseModel]]:
    entry = _CONFIG_FILES.get(name)
    if entry is None:
        raise HTTPException(404, f"no such config: {name}")
    return entry


def _validate(schema: type[BaseModel], content: str) -> str | None:
    """Return an error string if the YAML is bad or fails schema, else None.

    Guards against a typo in the browser breaking the running pipeline: an
    invalid edit is never written to disk.
    """
    try:
        data = yaml.safe_load(content) or {}
    except yaml.YAMLError as exc:
        return f"YAML parse error: {exc}"
    if not isinstance(data, dict):
        return "Top-level YAML must be a mapping."
    try:
        schema(**data)
    except ValidationError as exc:
        return f"Schema error: {exc}"
    return None


# ASGI entrypoint (factory): `uvicorn china_today.admin.app:get_asgi_app --factory`
def get_asgi_app() -> FastAPI:
    return create_app()
