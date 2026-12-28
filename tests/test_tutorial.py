import pytest
from fastapi.testclient import TestClient

from personal_finance.store import connect
from personal_finance.web import auth
from personal_finance.web.app import app

OWNER = "owner@gmail.com"


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.setenv("PERSONAL_FINANCE_DATA", str(tmp_path))
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "invented-client-id")
    monkeypatch.setenv("ALLOWED_EMAIL", OWNER)
    c = TestClient(app, base_url="https://testserver")
    c.cookies.set(auth.SESSION_COOKIE, auth._signer("session").sign(OWNER).decode())
    return c


def test_the_tutorial_is_laid_over_the_home_page_until_it_is_closed(client):
    home = client.get("/").text
    assert 'class="overlay"' in home and "Conseiller IA" in home and "OFX" in home and "J’ai compris" in home
    assert 'class="overlay"' not in client.get("/settings").text  # only the home page
    done = client.post("/tutorial/done", follow_redirects=False)
    assert done.headers["location"] == "/"
    assert 'class="overlay"' not in client.get("/").text


def test_the_tutorial_comes_back_from_the_profile(client):
    client.post("/tutorial/done")
    assert "/?tutorial=1" in client.get("/settings").text
    again = client.get("/", params={"tutorial": "1"}).text
    assert 'class="overlay"' in again and "Fermer" in again and "J’ai compris" not in again


def test_data_page_lists_one_row_per_account_then_import_and_backup_steps(client):
    conn = connect()
    conn.execute("INSERT INTO accounts (label, kind) VALUES ('courant', 'checking'), ('epargne', 'savings')")
    conn.commit()
    conn.close()
    text = client.get("/settings").text
    assert text.count("<tr><td>") == 2
    assert 'action="/accounts/rename"' in text and "/accounts/delete?account=courant" in text
    assert text.index('id="import"') < text.index('id="backup"')
    assert text.count('class="step"') + text.count('class="step" ') >= 3
    assert client.get("/import", follow_redirects=False).headers["location"] == "/settings#import"


def test_the_profile_can_be_deleted_from_the_bottom_of_its_page(client):
    from personal_finance import service

    conn = connect()
    service.set_profile(conn, "a text")
    conn.close()
    page = client.get("/settings").text
    assert page.index('action="/profile"') < page.index('action="/profile/clear"')
    assert page.index('action="/profile/margin"') < page.index('id="clear"')
    client.post("/profile/clear", data={})
    assert "a text" in client.get("/settings").text  # not confirmed: nothing changes
    client.post("/profile/clear", data={"sure": "1"})
    conn = connect()
    assert service.get_profile(conn) == ""
    conn.close()


def test_the_tutorial_text_comes_from_its_markdown_file():
    from personal_finance.web import markdown_lite

    html = markdown_lite.render("# T\n\nintro\n\n## A <b>\n\n- one **x**\n- [go](/settings#import)\n\n1. first\n2. second\n")
    assert '<h2 id="tutorial-title">T</h2>' in html and '<p class="muted">intro</p>' in html
    assert '<section class="tuto"><h2>A &lt;b&gt;</h2>' in html and html.endswith("</section>")
    assert "<li>one <strong>x</strong></li>" in html and '<a href="/settings#import">go</a>' in html
    assert "<ol><li>first</li><li>second</li></ol>" in html
    assert "<a" not in markdown_lite.render("## s\n\n[x](javascript:alert(1))")
