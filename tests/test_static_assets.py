"""Static assets the install page depends on must be served with the right type.

An APK served as text/plain is refused by some Android browsers, which reads to
the user as "the download does nothing".
"""
from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app


def test_apk_is_served_as_an_android_package():
    client = TestClient(create_app())
    resp = client.get("/ui/downloads/yemeni-legal-ai.apk")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith(
        "application/vnd.android.package-archive"
    )
    assert resp.content[:2] == b"PK", "an APK is a zip archive"


def test_install_page_links_the_apk():
    client = TestClient(create_app())
    html = client.get("/ui/install.html").text
    assert "/ui/downloads/yemeni-legal-ai.apk" in html


def test_statute_index_is_served_precompressed():
    """The 3.8 MB offline index must not be re-gzipped on every request.

    Compressing it per request cost ~0.5 s of CPU on the event loop and
    serialised concurrent visitors, so the server hands over the pre-built
    ``.gz`` instead.
    """
    client = TestClient(create_app())
    resp = client.get("/ui/legal-index.json", headers={"Accept-Encoding": "gzip"})
    assert resp.status_code == 200
    assert resp.headers["content-encoding"] == "gzip"
    assert resp.headers["cache-control"] == "public, max-age=86400"
    # CORS appends Origin, so assert membership rather than equality.
    assert "Accept-Encoding" in resp.headers["vary"]
    # The declared length is the compressed size, far below the raw JSON.
    assert int(resp.headers["content-length"]) < 1_000_000
    # httpx transparently decompresses, so the body is the usable index.
    assert resp.json()["count"] > 0


def test_statute_index_falls_back_to_plain_json_without_gzip():
    client = TestClient(create_app())
    resp = client.get("/ui/legal-index.json", headers={"Accept-Encoding": "identity"})
    assert resp.status_code == 200
    assert "content-encoding" not in resp.headers
    assert resp.headers["cache-control"] == "public, max-age=86400"
    assert resp.content[:1] == b"{"


def test_immutable_assets_are_cached_for_a_year():
    """Icons and fonts must not be re-fetched on every page load.

    Starlette's default ``max-age=0, must-revalidate`` made the browser (and
    Vercel's edge) re-request every icon and script on every navigation, which
    turns a page load into a cold start per asset.
    """
    client = TestClient(create_app())
    for path in ("/ui/icons/icon-192.png", "/ui/icons/icon-512.png"):
        resp = client.get(path)
        assert resp.status_code == 200, path
        assert resp.headers["cache-control"] == "public, max-age=31536000, immutable", path


def test_scripts_and_stylesheets_are_cached_at_the_edge():
    """Scripts and stylesheets must be served from the CDN, not the function.

    They keep their filename across deploys, so the browser still revalidates
    them; ``s-maxage`` lets the edge answer that revalidation instead of waking
    the serverless function on every visit.
    """
    client = TestClient(create_app())
    for path in ("/ui/portal.js", "/ui/portal.css", "/ui/statute-search.js"):
        resp = client.get(path)
        assert resp.status_code == 200, path
        cache_control = resp.headers["cache-control"]
        assert "s-maxage=" in cache_control, (path, cache_control)
        assert "max-age=0" in cache_control, (path, cache_control)


def test_html_pages_stay_revalidated():
    """A page must never be served stale from cache after a deploy."""
    client = TestClient(create_app())
    for path in ("/", "/ui/admin.html"):
        resp = client.get(path)
        assert resp.status_code == 200, path
        assert "must-revalidate" in resp.headers["cache-control"], path


def test_landing_page_defers_the_offline_index():
    """The 3.9 MB index must not be fetched during the first paint.

    Warming it synchronously blocked the landing page's first render; it is now
    deferred to an idle callback while the first search still loads it on demand.
    """
    client = TestClient(create_app())
    html = client.get("/").text
    assert "requestIdleCallback" in html
    assert "loadIndex()" in html


def test_landing_page_shows_the_official_owner_and_contact_details():
    """The public front door must carry the official owner and contact channels.

    The landing page is the only page a visitor sees before signing up, so the
    person responsible for the platform and the two ways to reach them have to be
    on it, and the links must actually dial out (``mailto:`` / ``wa.me``) rather
    than print a string a user has to copy by hand.
    """
    client = TestClient(create_app())
    html = client.get("/").text
    assert "صفوت البريهي" in html, "the owner's name must appear on the landing page"
    assert 'href="mailto:Safwt771754091s@gmail.com"' in html
    assert "Safwt771754091s@gmail.com" in html
    assert "https://wa.me/967783482882" in html, "WhatsApp must link via wa.me"
    assert "+967 783 482 882" in html, "the number must be readable as well as linked"
    assert 'id="contact"' in html, "the contact section must be addressable from the nav"
    assert 'href="#contact"' in html


def test_intake_spinner_cleanup_uses_the_existing_element():
    """The intake finally block must not throw while clearing the loading state."""
    html = (Path(__file__).resolve().parents[1] / "app" / "static" / "intake.html").read_text(encoding="utf-8")
    assert 'id="spin"' in html
    assert '$("spinner")' not in html
    assert '$("spin").classList.remove("on")' in html
    assert 'const raw = await r.text()' in html
    assert 'r.status === 413' in html
