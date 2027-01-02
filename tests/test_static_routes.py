from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from pda_api.main import create_app
from pda_api.static_routes import install_pwa_static_routes


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _dist(tmp_path: Path) -> Path:
    dist = tmp_path / "dist"
    _write(
        dist / "index.html",
        "<!doctype html><html><head></head><body></body></html>",
    )
    _write(dist / "assets" / "app-abc123.js", "console.log('app');")
    _write(dist / "fonts" / "Pretendard" / "pretendard.css", "@font-face {}")
    _write(dist / "icons" / "icon.svg", "<svg />")
    _write(dist / "models" / "rig.json", "{}")
    _write(dist / "manifest.webmanifest", "{}")
    _write(dist / "sw.js", "self.addEventListener('fetch', () => {});")
    return dist


def test_static_assets_are_served_with_cache_headers(tmp_path: Path) -> None:
    dist = _dist(tmp_path)
    app = FastAPI()
    install_pwa_static_routes(app, dist_path=dist, models_path=dist / "models")

    with TestClient(app) as client:
        asset = client.get("/assets/app-abc123.js")
        assert asset.status_code == 200
        assert asset.headers["cache-control"] == "public, max-age=31536000, immutable"
        etag = asset.headers["etag"]
        revalidated = client.get(
            "/assets/app-abc123.js", headers={"If-None-Match": etag}
        )
        assert revalidated.status_code == 304
        assert (
            revalidated.headers["cache-control"]
            == "public, max-age=31536000, immutable"
        )

        font = client.get("/fonts/Pretendard/pretendard.css")
        assert font.status_code == 200
        assert font.text == "@font-face {}"
        assert font.headers["cache-control"] == "public, max-age=86400"

        icon = client.get("/icons/icon.svg")
        assert icon.status_code == 200
        assert icon.headers["cache-control"] == "public, max-age=86400"

        model = client.get("/models/rig.json")
        assert model.status_code == 200
        assert model.headers["cache-control"] == "public, max-age=86400"

        manifest = client.get("/manifest.webmanifest")
        assert manifest.headers["cache-control"] == "no-store"
        worker = client.get("/sw.js")
        assert worker.headers["cache-control"] == "no-store"
        shell = client.get("/")
        assert shell.headers["cache-control"] == "no-cache"


def test_fonts_fall_back_to_public_dir_when_dist_has_no_fonts(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    _write(
        dist / "index.html",
        "<!doctype html><html><head></head><body></body></html>",
    )
    public = tmp_path / "public"
    _write(public / "fonts" / "Pretendard" / "pretendard.css", "@font-face {}")
    app = FastAPI()
    install_pwa_static_routes(
        app,
        dist_path=dist,
        models_path=tmp_path / "models",
        public_fallback_dir=public,
    )

    with TestClient(app) as client:
        response = client.get("/fonts/Pretendard/pretendard.css")

    assert response.status_code == 200
    assert response.text == "@font-face {}"
    assert response.headers["cache-control"] == "public, max-age=86400"


def test_full_app_keeps_static_cache_headers_and_api_no_store(tmp_path: Path) -> None:
    dist = _dist(tmp_path)
    app = create_app(origin="https://testserver", models_path=dist / "models")
    install_pwa_static_routes(app, dist_path=dist, models_path=dist / "models")

    with TestClient(app) as client:
        font = client.get("/fonts/Pretendard/pretendard.css")
        assert font.status_code == 200
        assert font.headers["cache-control"] == "public, max-age=86400"
        asset = client.get("/assets/app-abc123.js")
        assert asset.status_code == 200
        assert asset.headers["cache-control"] == "public, max-age=31536000, immutable"
        live = client.get("/health/live")
        assert live.headers["cache-control"] == "no-store"
