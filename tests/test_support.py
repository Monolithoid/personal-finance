import json

from personal_finance import support
from personal_finance.service import list_transactions
from personal_finance.store import connect

from test_budget import load, row
from test_pages import client, data  # noqa: F401 - fixtures

SUPPORT = [  # newest first, invented
    row("07/04/2026", "VIR PENSION ENFANT EXEMPLE", "-100,00"),
    row("06/03/2026", "VIR VERS A EXEMPLE", "-100,01"),
    row("05/02/2026", "VIR VERS A EXEMPLE", "-100,00"),
    row("20/01/2026", "COMMERCE EXEMPLE", "-40,00"),
    row("05/01/2026", "VIR VERS A EXEMPLE", "-100,00"),
    row("05/12/2025", "VIR VERS A EXEMPLE", "-100,00"),
]


def ids(conn, label):
    return [r["id"] for r in conn.execute("SELECT id FROM transactions WHERE label = ? ORDER BY date", (label,))]


def two_children(conn):
    assert support.add_child(conn, " Alice ") is None and support.add_child(conn, "Bob") is None
    assert support.add_child(conn, "alice") is None  # another name: names are compared as written
    return {c["name"]: c["id"] for c in support.children(conn)}


def test_children(conn):
    assert support.add_child(conn, "  ") == "empty" and support.add_child(conn, "x" * 41) == "long"
    assert support.add_child(conn, "Alice") is None and support.add_child(conn, "Alice") == "taken"
    assert support.remove_child(conn, 99) == "unknown"
    assert support.remove_child(conn, support.children(conn)[0]["id"]) is None and not support.children(conn)


def test_only_confirmed_operations_are_added_up(conn, tmp_path):
    load(conn, tmp_path, SUPPORT)
    kids = two_children(conn)
    transfers = ids(conn, "VIR VERS A EXEMPLE")  # 12/2025, 01, 02 and 03/2026
    for tx in transfers[:3]:
        assert support.assign(conn, tx, [kids["Alice"]])
    assert not support.assign(conn, 999, [kids["Alice"]]) and not support.assign(conn, transfers[0], [999])
    income = conn.execute("SELECT id FROM transactions WHERE amount_cents > 0").fetchone()
    assert income is None or not support.assign(conn, income["id"], [kids["Alice"]])
    recap = {c.name: c for c in support.recap(conn, 2026)}
    assert recap["Alice"].total_cents == 20000 and len(recap["Alice"].items) == 2  # the 2025 one is another year
    assert support.recap(conn, 2025)[0].total_cents == 10000
    assert support.remove_child(conn, kids["Alice"]) == "used"
    support.release(conn, transfers[1])
    assert {c.name: c.total_cents for c in support.recap(conn, 2026)}["Alice"] == 10000


def test_a_shared_operation_is_split_without_losing_a_cent(conn, tmp_path):
    load(conn, tmp_path, SUPPORT)
    kids = two_children(conn)
    odd = ids(conn, "VIR VERS A EXEMPLE")[3]  # -100,01
    assert not support.assign(conn, odd, []) and support.assign(conn, odd, kids.values())
    shares = sorted(c.total_cents for c in support.recap(conn, 2026) if c.items)
    assert sum(shares) == 10001 and len(shares) == 3 and shares[-1] - shares[0] <= 1


def test_only_the_ticked_children_share(conn, tmp_path):
    load(conn, tmp_path, SUPPORT)
    kids = two_children(conn)
    odd = ids(conn, "VIR VERS A EXEMPLE")[3]
    assert support.assign(conn, odd, [kids["Bob"], kids["Alice"]])
    assert {c.name: c.total_cents for c in support.recap(conn, 2026)} == {"Alice": 5001, "Bob": 5000, "alice": 0}


def test_candidates(conn, tmp_path):
    load(conn, tmp_path, SUPPORT)
    kids = two_children(conn)
    assert [r["label"] for r in support.candidates(conn, 2026)] == ["VIR PENSION ENFANT EXEMPLE"]  # a support word
    support.assign(conn, ids(conn, "VIR VERS A EXEMPLE")[2], [kids["Bob"]])  # 05/02
    found = support.candidates(conn, 2026)  # now the other transfers of the payee look alike
    assert [r["date"] for r in found] == ["2026-01-05", "2026-03-06", "2026-04-07"]
    assert [r["label"] for r in support.candidates(conn, 2026, "commerce")] == ["COMMERCE EXEMPLE"]


class Fake:
    """Proposes, by date, the operations of the answer: numbers in a request depend on what is undecided."""

    def __init__(self, proposals, boxes=()):
        self.proposals = proposals
        self.boxes = list(boxes)

    def ask(self, system, user, name, schema):
        self.sent = json.loads(user)
        self.schema = schema
        number = {o["date"]: o["id"] for o in self.sent["operations"]}
        return {"proposals": [{**p, "id": number.get(p["id"], 99) if isinstance(p["id"], str) else p["id"]} for p in self.proposals],
                "boxes": self.boxes}


def test_the_llm_proposes_and_the_owner_decides(conn, tmp_path):
    load(conn, tmp_path, SUPPORT)
    kids = two_children(conn)
    transfers = ids(conn, "VIR VERS A EXEMPLE")
    support.assign(conn, transfers[2], [kids["Alice"]])
    fake = Fake([])
    support.ask(conn, fake, 2026)
    items = fake.schema["properties"]["proposals"]["items"]["properties"]
    assert items["children"]["items"]["enum"] == ["Alice", "Bob", "alice"]
    sent = fake.sent["operations"]
    assert len(sent) == 4 and all(not any(c.isdigit() for c in o["label"]) for o in sent)
    assert fake.sent["confirmed"] == [{"children": ["Alice"], "date": "2026-02-05", "label": "VIR VERS A EXEMPLE", "amount": -100.0}]
    march = "2026-03-06"
    answer = [{"id": march, "children": ["Alice"], "reason": "<même bénéficiaire>"}, {"id": march, "children": ["Bob"], "reason": "x"},
              {"id": 99, "children": ["Alice"], "reason": "x"}, {"id": 0, "children": ["Alice", "Zoé"], "reason": "x"}]
    assert support.ask(conn, Fake(answer), 2026) == 1
    alice = next(c for c in support.recap(conn, 2026) if c.name == "Alice")
    assert alice.total_cents == 10000 and [i.cents for i in alice.proposed] == [10001]  # proposals are not counted
    assert support.ask(conn, Fake([]), 2026) == 0 and not next(c for c in support.recap(conn, 2026) if c.name == "Alice").proposed
    support.ask(conn, Fake(answer), 2026)
    tx = ids(conn, "VIR VERS A EXEMPLE")[3]
    assert support.decide(conn, tx, False) and not support.decide(conn, tx, False)
    assert tx not in [r["id"] for r in support.candidates(conn, 2026, "vers")]  # rejected: not suggested again
    support.ask(conn, Fake(answer), 2026)  # nor proposed again
    assert not next(c for c in support.recap(conn, 2026) if c.name == "Alice").proposed


def test_the_owner_may_correct_whom_a_proposal_concerns(conn, tmp_path):
    load(conn, tmp_path, SUPPORT)
    kids = two_children(conn)
    answer = [{"id": "2026-03-06", "children": ["Alice", "Bob"], "reason": "x"}]
    assert support.ask(conn, Fake(answer), 2026) == 1
    tx = ids(conn, "VIR VERS A EXEMPLE")[3]
    assert not support.decide(conn, tx, True, []) and support.decide(conn, tx, True, [kids["Bob"]])
    assert {c.name: c.total_cents for c in support.recap(conn, 2026)}["Bob"] == 10001


def test_boxes_are_kept_per_year(conn, tmp_path):
    load(conn, tmp_path, SUPPORT)
    two_children(conn)
    boxes = [{"child": "Alice", "box": "6GU", "reason": "mineure"}, {"child": "Bob", "box": "9ZZ", "reason": "x"},
             {"child": "Zoé", "box": "6EL", "reason": "x"}]
    support.ask(conn, Fake([], boxes), 2026)
    assert [(c.box, c.box_reason) for c in support.recap(conn, 2026)] == [("6GU", "mineure"), (None, None), (None, None)]
    assert support.recap(conn, 2025)[0].box is None
    support.ask(conn, Fake([]), 2026)
    assert support.recap(conn, 2026)[0].box is None


def test_support_page(client, data, tmp_path):
    load(connect(data / "finance.sqlite"), tmp_path, SUPPORT)
    assert "Aucun enfant" in client.get("/support").text and "Impôts" in client.get("/").text
    assert client.post("/support/children", data={"name": "<Alice>", "year": "2026"}, follow_redirects=False).status_code == 303
    assert client.post("/support/children", data={"name": "<Alice>"}).status_code == 400
    page = client.get("/support", params={"year": "2026"}).text
    assert "&lt;Alice&gt;" in page and "<Alice>" not in page and "VIR PENSION ENFANT EXEMPLE" in page
    tx = ids(connect(data / "finance.sqlite"), "VIR PENSION ENFANT EXEMPLE")[0]
    assert client.post("/support/assign", data={"tx": tx, "child": "1", "year": "2026"}, follow_redirects=False).status_code == 303
    assert "100,00" in client.get("/support", params={"year": "2026"}).text and "Total 2026" in client.get("/support").text
    assert client.post("/support/assign", data={"tx": 999, "child": "1"}).status_code == 400
    assert client.post("/support/assign", data={"tx": tx, "child": ["1"]}, follow_redirects=False).status_code == 303
    assert client.post("/support/assign", data={"tx": tx}).status_code == 400  # nobody ticked
    assert client.post("/support/decide", data={"tx": tx, "do": "assign", "child": ["1"]}, follow_redirects=False).status_code == 303
    assert client.post("/support/decide", data={"tx": tx, "do": "release"}, follow_redirects=False).status_code == 303
    assert client.post("/support/decide", data={"tx": tx, "do": "accept"}).status_code == 400
    assert client.post("/support/children/remove", data={"child": "1"}, follow_redirects=False).status_code == 303
    assert client.get("/support", params={"year": "<x>", "q": "<b>"}).status_code == 200
    assert client.post("/support/ask", data={"year": "2026"}).status_code == 400  # no key


def test_birth_dates_split_the_boxes_at_majority(conn, tmp_path):
    load(conn, tmp_path, SUPPORT)
    assert support.add_child(conn, "Alice", "2008-03-01") is None and support.add_child(conn, "Bob") is None
    assert support.add_child(conn, "Zoé", "3000-01-01") == "date" and support.add_child(conn, "Zoé", "x") == "date"
    alice, bob = (c["id"] for c in support.children(conn))
    for tx in ids(conn, "VIR VERS A EXEMPLE")[1:]:  # 05/01, 05/02 and 06/03/2026
        assert support.assign(conn, tx, [alice])
    assert support.box_totals(support.recap(conn, 2026)) == {"6GU": 20000, "6EL": 10001}  # adult on 01/03
    assert support.set_birth_date(conn, alice, "") is None and support.box_totals(support.recap(conn, 2026)) == {}
    assert support.set_birth_date(conn, bob, "2015-05-05") is None and support.set_birth_date(conn, 99, "") == "unknown"
    assert support.set_birth_date(conn, bob, "05/05/2015") == "date"
    assert support.majority("2008-02-29") == "2026-03-01"


def test_spaces_count_in_a_search(conn, tmp_path):
    load(conn, tmp_path, [row("07/04/2026", "VIR PA EXEMPLE", "-10,00"), row("06/04/2026", "PAIEMENT EXEMPLE", "-10,00"),
                          row("05/04/2026", "VIR EXEMPLE PA", "-10,00")])
    for found in (support.candidates(conn, 2026, "PA "), list_transactions(conn, text="PA ")):
        assert sorted(r["label"] for r in found) == ["VIR EXEMPLE PA", "VIR PA EXEMPLE"]


def test_child_panels_fold(client, data, tmp_path):
    load(connect(data / "finance.sqlite"), tmp_path, SUPPORT)
    client.post("/support/children", data={"name": "Alice", "birth_date": "2000-01-01"})
    tx = ids(connect(data / "finance.sqlite"), "COMMERCE EXEMPLE")[0]
    client.post("/support/assign", data={"tx": tx, "child": ["1"]})
    page = client.get("/support", params={"year": "2026", "q": "PA "}).text
    assert 'value="PA "' in page and "Majeur toute l’année 2026" in page and "6EL" in page
    assert '<details class="panel"><summary>Alice' in page
    assert '<details class="panel" open><summary>Alice' in client.get("/support", params={"open": "1"}).text
    done = client.post("/support/decide", data={"tx": tx, "do": "assign", "child": ["1"], "open": "1"}, follow_redirects=False)
    assert "open=1" in done.headers["location"]
    assert client.post("/support/children/birth", data={"child": "1", "birth_date": "x"}).status_code == 400


def test_the_year_can_be_changed(client, data, tmp_path):
    load(connect(data / "finance.sqlite"), tmp_path, SUPPORT)
    page = client.get("/support", params={"year": "2025"}).text
    assert '<option value="2025" selected>' in page
    assert "<noscript>" not in page  # filters.js needs the button in the form, else nothing submits


def test_the_year_downloads_as_csv(client, data, tmp_path):
    load(connect(data / "finance.sqlite"), tmp_path, SUPPORT)
    conn = connect(data / "finance.sqlite")
    support.add_child(conn, "=Alice", "2008-03-01")
    for tx in ids(conn, "VIR VERS A EXEMPLE")[2:3]:  # 05/02, still a minor
        support.assign(conn, tx, [1])
    support.ask(conn, Fake([{"id": "2026-03-06", "children": ["=Alice"], "reason": "même bénéficiaire"}],
                           [{"child": "=Alice", "box": "6GU", "reason": "mineur en début d’année"}]), 2026)
    answer = client.get("/support/export.csv", params={"year": "2026"})
    assert answer.headers["content-disposition"] == 'attachment; filename="pensions-2026.csv"'
    lines = answer.content.decode("utf-8-sig").splitlines()
    assert "'=Alice;01/03/2008;100,00;6GU;mineur en début d’année" in lines and "6GU;100,00" in lines
    assert any(l.endswith("100,01;100,01;6EL;proposée, non comptée;même bénéficiaire") for l in lines)
    assert "/support/export.csv?year=2026" in client.get("/support").text
