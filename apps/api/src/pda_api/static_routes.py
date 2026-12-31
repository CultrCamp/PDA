"""Static PWA asset routes shared by the full app and the first-boot setup app."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Response
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.types import Scope

_BOOTSTRAP_META = '    <meta name="pda-bootstrap" content="true" />\n  </head>'
_IMMUTABLE_CACHE_CONTROL = "public, max-age=31536000, immutable"
_STATIC_CACHE_CONTROL = "public, max-age=86400"


class _CacheControlledStaticFiles(StaticFiles):
    """StaticFiles that attaches a Cache-Control header to served files."""

    def __init__(self, *, directory: Path, cache_control: str) -> None:
        super().__init__(directory=directory)
        self.cache_control = cache_control

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        if response.status_code in (200, 304):
            response.headers.setdefault("Cache-Control", self.cache_control)
        return response


def _resolve_static_dir(
    dist_path: Path, name: str, public_fallback_dir: Path | None
) -> Path:
    directory = dist_path / name
    if not directory.is_dir() and public_fallback_dir is not None:
        return public_fallback_dir / name
    return directory


def _mount_static(
    app: FastAPI,
    prefix: str,
    directory: Path,
    *,
    cache_control: str,
) -> None:
    if directory.is_dir():
        app.mount(
            prefix,
            _CacheControlledStaticFiles(
                directory=directory, cache_control=cache_control
            ),
        )


def install_pwa_static_routes(
    app: FastAPI,
    *,
    dist_path: Path,
    models_path: Path,
    public_fallback_dir: Path | None = None,
    bootstrap_shell: bool = False,
) -> None:
    """Mount static shell assets, PWA manifest/icons/fonts, models, and no-store Service Worker."""
    _mount_static(
        app,
        "/assets",
        dist_path / "assets",
        cache_control=_IMMUTABLE_CACHE_CONTROL,
    )
    _mount_static(
        app,
        "/icons",
        _resolve_static_dir(dist_path, "icons", public_fallback_dir),
        cache_control=_STATIC_CACHE_CONTROL,
    )
    _mount_static(
        app,
        "/fonts",
        _resolve_static_dir(dist_path, "fonts", public_fallback_dir),
        cache_control=_STATIC_CACHE_CONTROL,
    )
    _mount_static(app, "/models", models_path, cache_control=_STATIC_CACHE_CONTROL)

    def resolve_static(filename: str) -> Path:
        candidate = dist_path / filename
        if not candidate.is_file() and public_fallback_dir is not None:
            candidate = public_fallback_dir / filename
        if not candidate.is_file():
            from starlette.exceptions import HTTPException

            raise HTTPException(404)
        return candidate

    @app.get("/manifest.webmanifest")
    async def webmanifest():
        return FileResponse(
            resolve_static("manifest.webmanifest"),
            media_type="application/manifest+json; charset=utf-8",
            headers={"Cache-Control": "no-cache"},
        )

    @app.get("/sw.js")
    async def service_worker():
        return FileResponse(
            resolve_static("sw.js"),
            media_type="application/javascript; charset=utf-8",
            headers={"Cache-Control": "no-store", "Service-Worker-Allowed": "/"},
        )

    index_path = dist_path / "index.html"
    if index_path.is_file():
        bootstrap_html: str | None = None
        if bootstrap_shell:
            index_html = index_path.read_text(encoding="utf-8")
            bootstrap_html = (
                index_html.replace("</head>", _BOOTSTRAP_META, 1)
                if "</head>" in index_html
                else index_html
            )

        @app.get("/{path:path}")
        async def shell(path: str):
            if path.startswith(("api/", "health/")):
                from starlette.exceptions import HTTPException

                raise HTTPException(404)
            if bootstrap_html is not None:
                return HTMLResponse(
                    bootstrap_html,
                    headers={"Cache-Control": "no-cache"},
                )
            return FileResponse(
                index_path,
                headers={"Cache-Control": "no-cache"},
            )
