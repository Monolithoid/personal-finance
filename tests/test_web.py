from fastapi.testclient import TestClient

from personal_finance.web.app import app

client = TestClient(app)


def test_healthz_is_minimal_and_leaks_nothing(monkeypatch, tmp_path):
    monkeypatch.setenv("PERSONAL_FINANCE_DATA", str(tmp_path))
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json() == {"status": "ok"}
    assert str(tmp_path) not in r.text


def test_healthz_fails_when_data_folder_is_missing(monkeypatch, tmp_path):
    monkeypatch.setenv("PERSONAL_FINANCE_DATA", str(tmp_path / "missing"))
    r = client.get("/healthz")
    assert r.status_code == 503 and r.json() == {"status": "unavailable"}
    assert "missing" not in r.text


def test_healthz_ok_without_data_dir_in_development(monkeypatch):
    monkeypatch.delenv("PERSONAL_FINANCE_DATA", raising=False)
    assert client.get("/healthz").status_code == 200


def test_docs_are_not_exposed():
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 401
    assert app.docs_url is app.redoc_url is app.openapi_url is None
