"""Static PWA asset routes shared by the full app and the first-boot setup app."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles


def install_pwa_static_routes(
    app: FastAPI,
    *,
    dist_path: Path,
    models_path: Path,
    public_fallback_dir: Path | None = None,
) -> None:
    """Mount static shell assets, PWA manifest/icons, and no-store Service Worker."""
    if (dist_path / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=dist_path / "assets"))
    icons_dir = dist_path / "icons"
    if not icons_dir.is_dir() and public_fallback_dir is not None:
        icons_dir = public_fallback_dir / "icons"
    if icons_dir.is_dir():
        app.mount("/icons", StaticFiles(directory=icons_dir))
    if models_path.is_dir():
        app.mount("/models", StaticFiles(directory=models_path))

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

    if (dist_path / "index.html").is_file():

        @app.get("/{path:path}")
        async def shell(path: str):
            if path.startswith(("api/", "health/")):
                from starlette.exceptions import HTTPException

                raise HTTPException(404)
            return FileResponse(
                dist_path / "index.html",
                headers={"Cache-Control": "no-cache"},
            )
