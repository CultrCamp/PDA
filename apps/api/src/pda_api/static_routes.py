"""Static PWA asset routes shared by the full app and the first-boot setup app."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

_BOOTSTRAP_META = '    <meta name="pda-bootstrap" content="true" />\n  </head>'


def install_pwa_static_routes(
    app: FastAPI,
    *,
    dist_path: Path,
    models_path: Path,
    public_fallback_dir: Path | None = None,
    bootstrap_shell: bool = False,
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
