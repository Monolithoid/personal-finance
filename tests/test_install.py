import json

from fastapi.testclient import TestClient

from personal_finance.web.app import app

client = TestClient(app)


def test_the_site_can_be_installed_without_signing_in():
    page = client.get("/signin").text
    assert 'rel="manifest" href="/static/app.webmanifest?v=' in page
    assert 'rel="apple-touch-icon" href="/static/apple-touch-icon.png?v=' in page
    reply = client.get("/static/app.webmanifest")
    assert reply.status_code == 200 and reply.headers["content-type"].startswith("application/manifest+json")
    manifest = json.loads(reply.text)
    assert manifest["display"] == "standalone" and manifest["start_url"] == "/"
    for icon in manifest["icons"]:
        got = client.get(icon["src"])
        assert got.status_code == 200 and got.content.startswith(b"\x89PNG")
        width, height = (int.from_bytes(got.content[n:n + 4], "big") for n in (16, 20))
        assert f"{width}x{height}" == icon["sizes"]
