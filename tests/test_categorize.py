import http.client
import json

import pytest
from fastapi.testclient import TestClient

from personal_finance import categorize, cli, llm, service
from personal_finance.store import connect
from personal_finance.web import auth
from personal_finance.web.app import app

import synth

OWNER = "owner@gmail.com"
RUN = {"categories": [service.NO_CATEGORY]}


class Fake:
    """Answers every operation with the same invented category."""

    def __init__(self, category="Vie quotidienne", confidence=0.9):
        self.category, self.confidence, self.prompts = category, confidence, []

    def ask(self, system, user, name, schema):
        self.prompts.append(user)
        ops = json.loads(user)["operations"]
        return {"operations": [{"id": o["id"], "category": self.category, "subcategory": "", "confidence": self.confidence}
                               for o in ops] + [{"id": 10**6, "category": "X", "subcategory": "", "confidence": 1}]}


@pytest.fixture
def data(monkeypatch, tmp_path):
    monkeypatch.setenv("PERSONAL_FINANCE_DATA", str(tmp_path))
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "invented-client-id")
    monkeypatch.setenv("ALLOWED_EMAIL", OWNER)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    return tmp_path


@pytest.fixture
def ledger(data):
    conn = connect()
    conn.execute("INSERT INTO accounts (label, kind) VALUES ('main', 'checking')")
    rows = [
        ("BOULANGERIE EXEMPLE 01/01", -500, "Courses", "banque", 0),
        ("BOULANGERIE EXEMPLE 02/01", -600, None, None, 0),
        ("LIBRAIRIE INVENTEE REF AB123456", -900, None, None, 0),
        ("LIBRAIRIE INVENTEE REF CD999999", -950, None, None, 0),
        ("RELEVE CARTE", -1000, None, None, 1),
    ]
    for label, cents, category, source, internal in rows:
        conn.execute("INSERT INTO transactions (account_id, date, label, amount_cents, category, category_source, is_internal)"
                     " VALUES (1, '2026-01-05', ?, ?, ?, ?, ?)", (label, cents, category, source, internal))
    conn.commit()
    return conn


def categories(conn):
    return {r["label"]: (r["category"], r["category_source"]) for r in conn.execute("SELECT * FROM transactions")}


@pytest.mark.parametrize("secret", ["FR00 1234 5678 9012 3456 78", "XXXXXXXXXXXX0001", "a.person@example.org", "REF12345", "987654321"])
def test_scrub(secret):
    assert secret not in categorize.scrub(f"VIR {secret} EXEMPLE")
    assert categorize.scrub(f"VIR {secret} EXEMPLE").endswith("EXEMPLE")


def test_rules_first_then_llm_once_per_label(ledger):
    fake = Fake()
    assert categorize.propose(ledger, fake) == {"targets": 3, "regle": 1, "llm": 2, "confirmed": 0, "left": 0}
    sent = json.loads(fake.prompts[0])
    assert len(sent["operations"]) == 1 and "123456" not in fake.prompts[0] and "main" not in fake.prompts[0]
    assert "RELEVE" not in fake.prompts[0] and "2026" not in fake.prompts[0]
    assert categorize.count_pending(ledger) == 3
    assert all(c is None for label, (c, _) in categories(ledger).items() if "LIBRAIRIE" in label)
    assert categorize.propose(ledger, fake) == {"targets": 0, "regle": 0, "llm": 0, "confirmed": 0, "left": 0} and len(fake.prompts) == 1


def test_accept_reject_and_manual_wins(ledger):
    categorize.propose(ledger, Fake("Loisirs"))
    a, b, c = [p["id"] for p in categorize.pending(ledger)]
    service.set_category(ledger, a, "A la main")
    assert categorize.accept(ledger, [a, b, 10**9]) == 1
    assert categorize.reject(ledger, [c]) == 1
    assert categorize.accept(ledger, [c]) == 0
    assert categorize.count_pending(ledger) == 0
    assert service.get_transaction(ledger, a)["category"] == "A la main"
    assert service.get_transaction(ledger, b)["category_source"] == "manuel"
    assert categorize.propose(ledger, Fake())["llm"] == 0  # the rejected one is not asked again


@pytest.mark.parametrize("bad", ["", "x" * 61, "(none)", "a\x00"])
def test_unusable_answers_are_dropped(ledger, bad):
    assert categorize.propose(ledger, Fake(bad))["llm"] == 0


def test_evaluate(ledger):
    for i in range(20):
        ledger.execute("INSERT INTO transactions (account_id, date, label, amount_cents, category, category_source)"
                       " VALUES (1, '2026-02-01', 'BOULANGERIE EXEMPLE', -100, 'Courses', 'banque')")
    fake = Fake("Courses")
    scores = categorize.evaluate(ledger, fake, sample=10)
    assert [s.name for s in scores] == ["rules", "llm", "llm + examples", "rules, then llm + examples"]
    assert all(s.total == 10 and s.correct == 10 for s in scores)
    assert json.loads(fake.prompts[1])["examples"] == []


def test_evaluate_needs_history(data):
    with pytest.raises(ValueError):
        categorize.evaluate(connect())


def test_cli_evaluate_without_key_sends_nothing(ledger, capsys):
    ledger.execute("INSERT INTO transactions (account_id, date, label, amount_cents, category) VALUES (1, '2026-02-01', 'X', -1, 'C')")
    ledger.commit()
    assert cli.main(["evaluate"]) == 0 and "nothing is sent" in capsys.readouterr().out


def reply(text, status="completed"):
    return {"status": status, "usage": {"input_tokens": 3, "output_tokens": 2},
            "output": [{"type": "reasoning"}, {"type": "message", "content": [{"type": "output_text", "text": text}]}]}


def test_openai_request_and_answer(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "invented-key")
    monkeypatch.delenv("LLM_MODEL", raising=False)
    sent = []

    class Response:
        def __enter__(self):
            return __import__("io").BytesIO(json.dumps(reply('{"operations": []}')).encode())

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(llm.urllib.request, "urlopen", lambda request, timeout: sent.append(request) or Response())
    client = llm.OpenAI()
    assert client.ask("s", "u", "n", {}) == {"operations": []}
    body = json.loads(sent[0].data)
    assert body["model"] == "gpt-6-luna" and body["store"] is False and body["text"]["format"]["strict"] is True
    assert (client.input_tokens, client.output_tokens) == (3, 2)


@pytest.mark.parametrize("payload", [reply("not json"), reply("{}", "incomplete"), {"output": None}, reply("[1]")])
def test_openai_unusable_answer(monkeypatch, payload):
    monkeypatch.setenv("LLM_API_KEY", "invented-key")
    with pytest.raises(llm.LLMError) as error:
        llm.OpenAI()._read(payload)
    assert "invented-key" not in str(error.value)


@pytest.fixture
def client(data):
    c = TestClient(app, base_url="https://testserver")
    c.cookies.set(auth.SESSION_COOKIE, auth._signer("session").sign(OWNER).decode())
    return c


def seen(conn, *ids):
    """What the list sends back about the proposals it showed."""
    return [f'{p["id"]}:{categorize.fingerprint(p)}' for p in categorize.compared(conn, -1, list(ids))]


def test_site_without_key_uses_rules_only(client, ledger):
    assert "Conseiller IA non configuré" in client.get("/proposals").text
    r = client.post("/proposals/run", data=RUN)
    assert "1 par les règles, 0 par le Conseiller IA" in r.text and "BOULANGERIE EXEMPLE 02/01" in r.text
    number = categorize.pending(ledger)[0]["id"]
    assert "1 propositions validées" in client.post("/proposals", data={"action": "accept", "ids": [str(number)], "seen": seen(ledger, number)}).text
    assert service.get_transaction(ledger, number)["category"] == "Courses"
    assert client.post("/proposals", data={"action": "delete"}).status_code == 400


def test_site_with_llm_escapes_and_survives_failure(client, ledger, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "invented-key")
    monkeypatch.setattr(llm, "OpenAI", lambda: Fake("<i>new"))
    r = client.post("/proposals/run", data=RUN)
    assert "&lt;i&gt;new" in r.text and "<i>new" not in r.text and "nouvelle catégorie" in r.text
    ledger.execute("DELETE FROM proposals")
    ledger.commit()

    class Broken:
        def ask(self, *a):
            raise llm.LLMError("boom")

    monkeypatch.setattr(llm, "OpenAI", Broken)
    r = client.post("/proposals/run", data=RUN)
    assert r.status_code == 502 and categorize.count_pending(ledger) == 1  # the rule's proposal is kept
    assert client.post("/proposals/run", data=RUN).status_code == 502  # the lock was released


def test_proposals_are_closed_to_visitors(data):
    anonymous = TestClient(app, base_url="https://testserver")
    assert anonymous.get("/proposals", follow_redirects=False).status_code == 303
    assert anonymous.post("/proposals/run").status_code == 401
    assert anonymous.post("/proposals", data={"action": "accept"}).status_code == 401


def add(conn, label, category, source="banque"):
    cur = conn.execute("INSERT INTO transactions (account_id, date, label, amount_cents, category, category_source)"
                       " VALUES (1, '2026-03-01', ?, -100, ?, ?)", (label, category, source))
    conn.commit()
    return cur.lastrowid


@pytest.mark.parametrize("name", ["A catégoriser", "À CATÉGORISER", "a  categoriser", "Non catégorisé"])
def test_bank_placeholder_is_not_a_category(ledger, name):
    waiting = add(ledger, "MYSTERE EXEMPLE", name)
    add(ledger, "MYSTERE EXEMPLE", name)
    assert all(t["category"] != name for t in categorize.labelled(ledger))
    fake = Fake("Loisirs")
    categorize.propose(ledger, fake)  # default selection: none and placeholders
    assert name not in fake.prompts[0]
    assert waiting in [p["id"] for p in categorize.pending(ledger)]
    assert categorize.accept(ledger, [waiting]) == 1
    assert service.get_transaction(ledger, waiting)["category"] == "Loisirs"


def test_recheck_a_chosen_category(ledger):
    agrees = add(ledger, "CINEMA INVENTE", "Loisirs")
    wrong = add(ledger, "GARAGE INVENTE", "Divers")
    mine = add(ledger, "AUTRE INVENTE", "Divers", "manuel")
    fake = Fake("Loisirs")
    counts = categorize.propose(ledger, fake, categories={"Loisirs", "Divers"})
    assert (counts["targets"], counts["llm"], counts["confirmed"]) == (3, 2, 1)
    sent = json.loads(fake.prompts[0])
    assert not any("CINEMA" in e["label"] or "GARAGE" in e["label"] for e in sent["examples"])  # no answer leaked
    assert {p["id"] for p in categorize.pending(ledger)} == {wrong, mine}  # choices made by hand too
    assert all(p["current"] == "Divers" and p["differs"] for p in categorize.pending(ledger))
    assert categorize.propose(ledger, fake, categories={"Loisirs", "Divers"})["targets"] == 0
    categorize.reject(ledger, [wrong])
    assert categorize.propose(ledger, fake, categories={"Loisirs", "Divers"}, again=True)["targets"] == 3  # waiting ones are asked again
    assert {p["id"] for p in categorize.pending(ledger)} == {wrong, mine}
    assert categorize.accept(ledger, [wrong, agrees, mine]) == 2
    assert service.get_transaction(ledger, mine)["category_source"] == "manuel"
    assert service.get_transaction(ledger, wrong)["category"] == "Loisirs"


def test_site_lets_the_owner_choose_what_to_check(client, ledger):
    add(ledger, "MYSTERE EXEMPLE", "A catégoriser")
    add(ledger, "CINEMA INVENTE", "<b>Loisirs")
    page = client.get("/proposals").text
    assert 'value="A catégoriser" checked' in page and 'value="(none)" checked' in page
    assert 'value="&lt;b&gt;Loisirs">' in page and "<b>Loisirs" not in page
    assert client.post("/proposals/run").status_code == 400
    r = client.post("/proposals/run", data={"categories": ["<b>Loisirs"]})
    assert "1 opérations examinées" in r.text


def test_existing_category_is_checked_blind_even_when_a_rule_exists(ledger):
    add(ledger, "BOULANGERIE EXEMPLE 09/09", "Divers")  # a rule says "Courses" for this label
    fake = Fake("Loisirs")
    counts = categorize.propose(ledger, fake, categories={"Divers"})
    assert (counts["regle"], counts["llm"]) == (0, 1)
    assert "Divers" not in [e["category"] for e in json.loads(fake.prompts[0])["examples"]]
    assert categorize.propose(ledger, categories={"Divers"}, again=True)["regle"] == 0


def test_comparison_marks_disagreements_in_red(client, ledger):
    add(ledger, "CINEMA INVENTE", "Loisirs")
    wrong = add(ledger, "GARAGE INVENTE", "Divers")
    categorize.propose(ledger, Fake("Loisirs"), categories={"Loisirs", "Divers", service.NO_CATEGORY})
    rows = {r["label"]: r for r in categorize.compared(ledger)}
    assert rows["GARAGE INVENTE"]["differs"] and not rows["CINEMA INVENTE"]["differs"]
    assert not rows["LIBRAIRIE INVENTEE REF AB123456"]["differs"]  # nothing to disagree with
    page = client.get("/transactions").text
    assert page.count('<tr class="differs">') == 1 and "CINEMA INVENTE" in page and ">Moi</th>" in page
    assert f'value="{wrong}" aria-label="Choisir">' in page  # not ticked in advance
    assert client.get("/transactions", params={"page": 99, "opinion": "waiting"}).status_code == 200


def test_another_subcategory_is_not_a_disagreement(ledger):
    add(ledger, "CINEMA INVENTE", "Loisirs")

    class Sub(Fake):
        def ask(self, *a):
            answer = super().ask(*a)
            for item in answer["operations"]:
                item["subcategory"] = "Autre"
            return answer

    assert categorize.propose(ledger, Sub("Loisirs"), categories={"Loisirs"})["confirmed"] == 1


def test_a_choice_by_hand_closes_proposals(ledger):
    categorize.propose(ledger, Fake("Loisirs"))
    a = categorize.pending(ledger)[0]["id"]
    service.set_category(ledger, a, "A la main")
    assert a not in [r["id"] for r in categorize.compared(ledger)]
    assert categorize.accept(ledger, [a]) == 0
    assert categorize.propose(ledger, Fake("Loisirs"), categories={"A la main"})["llm"] == 1  # asked on demand


def proposed(conn, number, category="Loisirs", source="llm"):
    conn.execute("INSERT INTO proposals (transaction_id, category, source, confidence) VALUES (?, ?, ?, 0.95)",
                 (number, category, source))
    return number


def test_accepted_proposals_are_not_used_as_truth(ledger):
    for i in range(10):
        categorize.accept(ledger, [proposed(ledger, add(ledger, f"ACHAT {i}", None, None))])
    with pytest.raises(ValueError):
        categorize.evaluate(ledger)  # only one operation comes from the bank


def test_corriger_takes_the_proposal_of_that_line_only(client, ledger):
    first = add(ledger, "GARAGE INVENTE", "Divers")
    second = add(ledger, "CINEMA INVENTE", "Divers")
    categorize.propose(ledger, Fake("Loisirs"), categories={"Divers"})
    page = client.get("/transactions").text
    assert f'<button class="yes" name="one" value="{first}" title="Corriger' in page
    assert f'<button class="no" name="keep" value="{first}" title="Garder ma catégorie"' in page
    # the browser sends the ticked boxes too: they must be left alone
    r = client.post("/proposals", data={"one": str(first), "ids": [str(second)], "seen": seen(ledger, first, second)})
    assert "1 propositions validées" in r.text
    assert service.get_transaction(ledger, first)["category"] == "Loisirs"
    assert service.get_transaction(ledger, second)["category"] == "Divers"
    row = {x["id"]: x for x in categorize.compared(ledger)}[first]
    assert row["current"] == row["category"] == "Loisirs" and not row["waiting"]
    assert f'name="one" value="{first}"' not in r.text


def test_keep_button_rejects_that_line_only(client, ledger):
    first = add(ledger, "GARAGE INVENTE", "Divers")
    second = add(ledger, "CINEMA INVENTE", "Divers")
    categorize.propose(ledger, Fake("Loisirs"), categories={"Divers"})
    r = client.post("/proposals", data={"keep": str(first), "ids": [str(second)], "seen": seen(ledger, first, second)})
    assert "1 propositions rejetées" in r.text
    assert service.get_transaction(ledger, first)["category"] == "Divers"
    assert service.get_transaction(ledger, second)["category"] == "Divers"
    assert f'name="keep" value="{first}"' not in r.text
    assert f'name="keep" value="{second}"' in r.text


def test_enter_key_changes_nothing(client, ledger):
    number = add(ledger, "GARAGE INVENTE", "Divers")
    categorize.propose(ledger, Fake("Loisirs"), categories={"Divers"})
    assert client.post("/proposals", data={"action": "show", "ids": [str(number)]}).status_code == 200
    assert service.get_transaction(ledger, number)["category"] == "Divers"


def test_one_single_view(client, ledger):
    number = add(ledger, "GARAGE INVENTE", "Divers")
    add(ledger, "AUTRE INVENTE", "Courses")
    categorize.propose(ledger, Fake("Loisirs"), categories={"Divers"})
    page = client.get("/transactions").text
    assert "À valider" not in page and ">Moi</th>" in page and "Demander l’avis du Conseiller IA" in page
    only = client.get("/transactions", params={"opinion": "waiting"}).text
    assert "GARAGE INVENTE" in only and "AUTRE INVENTE" not in only and "à corriger (1)" in only
    old = client.get("/proposals", follow_redirects=False)
    assert old.headers["location"] == "/transactions?opinion=waiting"
    r = client.post("/proposals", data={"one": str(number), "seen": seen(ledger, number), "back": "q=GARAGE&page=1&next=//evil"},
                    follow_redirects=False)
    assert r.headers["location"] == "/transactions?q=GARAGE&page=1&did=accept&done=1"
    assert "1 propositions validées" in client.get(r.headers["location"]).text
    assert "<b>" not in client.get("/transactions", params={"did": "<b>", "done": "<b>"}).text


def test_llm_may_suggest_a_better_filing_and_keeps_to_its_names(ledger):
    for i in range(categorize.BATCH + 1):
        add(ledger, "MARQUE" + "".join(chr(65 + int(d)) for d in f"{i:02d}"), "Divers")
    systems = []

    class Free(Fake):
        def ask(self, system, *a):
            systems.append(system)
            return super().ask(system, *a)

    fake = Free("Maison connectée")
    categorize.propose(ledger, fake, categories={"Divers"})
    assert "not bound" in systems[0] and len(fake.prompts) == 2
    assert json.loads(fake.prompts[0])["already_proposed"] == []
    assert json.loads(fake.prompts[1])["already_proposed"] == [{"category": "Maison connectée", "subcategory": ""}]
    assert categorize.pending(ledger)[0]["new"]
    categorize.evaluate(ledger, fake, sample=5)
    assert systems[-1] == categorize.SYSTEM_LISTED


def test_filters_to_correct_and_disagreements(client, ledger):
    add(ledger, "GARAGE INVENTE", "Divers")
    add(ledger, "CINEMA INVENTE", "Loisirs")
    categorize.propose(ledger, Fake("Loisirs"), categories={"Divers", "Loisirs", service.NO_CATEGORY})
    to_fix = client.get("/transactions", params={"opinion": "waiting"}).text
    assert "GARAGE" in to_fix and "LIBRAIRIE" in to_fix and "CINEMA" not in to_fix
    red = client.get("/transactions", params={"opinion": "differs"}).text
    assert "GARAGE" in red and "LIBRAIRIE" not in red and "CINEMA" not in red
    assert "en désaccord, en rouge (1)" in red and "1 opérations, page 1 sur 1" in red
    categorize.accept(ledger, categorize.differing_ids(ledger))
    assert "Aucune opération ne correspond" in client.get("/transactions", params={"opinion": "differs"}).text


def test_profile_is_saved_escaped_and_sent(client, ledger, monkeypatch):
    text = "Deux enfants </textarea><b>x\r\nVoiture inventée, courses chez Magasin Exemple\r\na.person@example.org"
    assert client.post("/profile", data={"profile": text}, follow_redirects=False).headers["location"] == "/settings?saved=1"
    page = client.get("/settings", params={"saved": "1"}).text
    assert "Réglages enregistrés" in page and "Deux enfants &lt;/textarea&gt;" in page and "</textarea><b>" not in page
    fake = Fake()
    categorize.propose(ledger, fake)
    sent = json.loads(fake.prompts[0])["owner_context"]
    assert "Magasin Exemple\n" in sent and "example.org" not in sent
    add(ledger, "AUTRE INVENTE", "Divers")
    categorize.evaluate(ledger, fake, sample=1)
    assert "Magasin Exemple" in fake.prompts[-1]
    assert client.post("/profile", data={"profile": "x" * 2001}).status_code == 400
    assert client.post("/profile", data={"profile": "a\x07"}).status_code == 400
    assert service.get_profile(ledger).startswith("Deux enfants")
    client.post("/profile", data={"profile": ""})
    assert service.get_profile(ledger) == ""


def test_profile_is_closed_to_visitors(data):
    anonymous = TestClient(app, base_url="https://testserver")
    assert anonymous.post("/profile", data={"profile": "x"}).status_code == 401
    assert anonymous.get("/settings", follow_redirects=False).headers["location"] == "/signin"


def test_profile_has_its_own_tab(client, ledger):
    assert '<a href="/settings">Réglages</a>' in client.get("/transactions").text
    assert "<textarea" not in client.get("/transactions").text
    assert '<a href="/settings" aria-current="page">Réglages</a>' in client.get("/settings").text


def test_pages_are_numbered_above_and_below(client, ledger):
    for i in range(500):
        ledger.execute("INSERT INTO transactions (account_id, date, label, amount_cents) VALUES (1, '2026-01-01', 'LIGNE', -1)")
    ledger.commit()
    page = client.get("/transactions", params={"q": "LIGNE", "page": 5}).text
    assert page.count('<nav class="pager"') == 2
    pager = page.split('<nav class="pager"')[1].split("</nav>")[0]
    for n in (1, 3, 4, 6, 7):
        assert f"page={n}\">{n}</a>" in pager
    assert '<span aria-current="page">5</span>' in pager and "…" in pager and "page=10\">Dernière (10)</a>" in pager
    assert "page=4\">Précédent</a>" in pager and "page=6\">Suivant</a>" in pager and "page=8\"" not in pager
    last = client.get("/transactions", params={"q": "LIGNE", "page": 10}).text
    assert '<span aria-current="page">Dernière (10)</span>' in last and "<span>Suivant</span>" in last
    single = client.get("/transactions", params={"q": "LIBRAIRIE"}).text
    assert "page 1 sur 1" in single


def test_a_hidden_spinner_waits_for_the_run(client, ledger):
    page = client.get("/transactions").text
    form = page.split('action="/proposals/run"')[1].split("</form>")[0]
    assert '<p class="wait" role="status" hidden><span class="spinner"' in form
    assert "data-wait" in form and ".wait" in client.get("/static/wait.js").text


def test_an_accepted_proposal_is_the_owners_choice_below_a_typed_one(ledger):
    for _ in range(3):
        add(ledger, "GARAGE INVENTE", "Divers")
    accepted = proposed(ledger, add(ledger, "GARAGE INVENTE", "Divers"), "Voiture")
    categorize.accept(ledger, [accepted])
    known = categorize.labelled(ledger)
    rule = categorize.key({"label": "GARAGE INVENTE", "amount_cents": -1})
    assert categorize.learn(known)[rule].category == "Voiture"
    assert categorize._examples(known)[0]["category"] == "Voiture"  # before more frequent labels of the bank
    typed = add(ledger, "GARAGE INVENTE", "Divers")
    assert service.get_transaction(ledger, typed)["same_label"] == 4
    service.set_category(ledger, typed, "Atelier", same_label=True)  # replaces the accepted one too
    row = ledger.execute("SELECT category, accepted_from FROM transactions WHERE id = ?", (accepted,)).fetchone()
    assert tuple(row) == ("Atelier", None)


def test_evaluation_on_the_owners_choices(ledger, capsys):
    for i in range(3):
        add(ledger, "CINEMA INVENTE", "Loisirs", "manuel")
        categorize.accept(ledger, [proposed(ledger, add(ledger, "GARAGE INVENTE", None, None), "Voiture")])
    for truth in ("typed", "accepted"):
        assert categorize.evaluate(ledger, Fake("Loisirs"), truth=truth)[0].total == 3
    assert cli.main(["evaluate", "--mine", "--no-llm"]) == 0
    out = capsys.readouterr().out
    assert "categories you typed:" in out and "proposals you accepted" in out


def test_only_rules_come_ticked(client, ledger):
    llm_one = proposed(ledger, add(ledger, "MYSTERE EXEMPLE", None, None))
    rule = proposed(ledger, add(ledger, "AUTRE EXEMPLE", None, None), source="regle")
    ledger.commit()
    page = client.get("/transactions").text
    assert f'value="{llm_one}" aria-label="Choisir">' in page and f'value="{rule}" aria-label="Choisir" checked>' in page


def test_review_replaces_waiting_proposals(client, ledger, monkeypatch):
    categorize.propose(ledger, Fake("Loisirs"))
    categorize.propose(ledger, Fake("Voiture"), again=True)
    assert {p["category"] for p in categorize.pending(ledger) if p["source"] == "llm"} == {"Voiture"}
    categorize.propose(ledger, again=True)  # without an LLM its proposals stay
    assert categorize.count_pending(ledger) == 3
    monkeypatch.setenv("LLM_API_KEY", "invented-key")
    monkeypatch.setattr(llm, "OpenAI", lambda: Fake("Loisirs"))
    page = client.post("/proposals/run", data={**RUN, "again": "1"}).text
    assert '<input type="checkbox" name="again" value="1" checked>' in page  # the next run goes on reviewing


def test_an_older_database_is_migrated(data):
    conn = connect()
    conn.execute("INSERT INTO accounts (label, kind) VALUES ('main', 'checking')")
    conn.execute("ALTER TABLE transactions DROP COLUMN accepted_from")
    conn.execute("ALTER TABLE proposals DROP COLUMN turn")
    number = add(conn, "ACHAT", "Loisirs", "llm")
    conn.close()
    row = connect().execute("SELECT category_source, accepted_from FROM transactions WHERE id = ?", (number,)).fetchone()
    assert tuple(row) == ("manuel", "llm")


@pytest.mark.parametrize("label", ["CB 12/03 X", "RETRAIT 12.03.26 X", "VIR 06 12 34 56 78 X", "VIR +33 6 12 34 56 78 X",
                                   "CHQ 123 X", "PRLV REF 123-456-789 X", "PRLV RUM ABCDEFGH X", "AB1 X"])
def test_no_digit_nor_announced_reference_leaves(label):
    clean = categorize.scrub(label)
    assert not any(c.isdigit() for c in clean) and "ABCDEFGH" not in clean and clean.endswith("X")


def test_a_failed_review_keeps_what_was_there(ledger):
    categorize.propose(ledger, Fake("Loisirs"))
    categorize.reject(ledger, [categorize.pending(ledger)[0]["id"]])
    before = [tuple(r) for r in ledger.execute("SELECT * FROM proposals ORDER BY 1")]

    class Broken:
        def ask(self, *a):
            raise llm.LLMError("boom")

    with pytest.raises(llm.LLMError):
        categorize.propose(ledger, Broken(), categories={service.NO_CATEGORY}, again=True)
    after = {r["transaction_id"]: (r["category"], r["source"]) for r in ledger.execute("SELECT * FROM proposals")}
    assert after == {r[0]: (r[1], r[3]) for r in before}


def test_successive_reviews_go_through_everything(ledger):
    for name in ("ALPHA", "BRAVO", "CHARLIE"):
        add(ledger, name, "Divers")
    categorize.propose(ledger, Fake("Loisirs"), categories={"Divers"})
    for _ in range(3):
        categorize.propose(ledger, Fake("Voiture"), categories={"Divers"}, again=True, max_labels=1)
    assert [p["category"] for p in categorize.pending(ledger)] == ["Voiture"] * 3


def test_an_alike_operation_does_not_show_the_category_judged(ledger):
    add(ledger, "BOUTIQUE INVENTEE", "Loisirs")
    categorize.propose(ledger, Fake("Loisirs"), categories={"Loisirs"})
    add(ledger, "BOUTIQUE INVENTEE", "Loisirs")
    fake = Fake("Divers")
    categorize.propose(ledger, fake, categories={"Loisirs"})
    assert "BOUTIQUE" not in json.dumps(json.loads(fake.prompts[0])["examples"])


def test_the_example_of_a_label_is_its_usual_filing(ledger):
    for category in ("Courses", "Courses", "Restaurants"):
        add(ledger, "ENSEIGNE INVENTEE", category)
    examples = categorize._examples(categorize.labelled(ledger))
    assert [e["category"] for e in examples if e["label"] == "ENSEIGNE INVENTEE"] == ["Courses"]


def test_a_stale_page_decides_nothing(client, ledger):
    number = add(ledger, "GARAGE INVENTE", "Divers")
    categorize.propose(ledger, Fake("Loisirs"), categories={"Divers"})
    old = seen(ledger, number)
    assert f'name="seen" value="{old[0]}"' in client.get("/transactions").text
    categorize.propose(ledger, Fake("Voiture"), categories={"Divers"}, again=True)
    for action in ("accept", "reject"):
        r = client.post("/proposals", data={"action": action, "ids": [str(number)], "seen": old})
        assert "0 propositions" in r.text and "1 laissées de côté" in r.text
    assert service.get_transaction(ledger, number)["category"] == "Divers" and categorize.count_pending(ledger) == 1


def test_profile_page_warns_above_the_text(client, ledger):
    page = client.get("/settings").text
    assert page.index("Rappel : ce profil est envoyé") < page.index("<textarea")


def test_a_broken_answer_from_the_network_is_an_llm_error(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "invented-key")

    def cut(request, timeout):
        raise http.client.IncompleteRead(b"")

    monkeypatch.setattr(llm.urllib.request, "urlopen", cut)
    with pytest.raises(llm.LLMError):
        llm.OpenAI().ask("s", "u", "n", {})
