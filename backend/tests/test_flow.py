"""End-to-end tests of the pay flow through the HTTP API, using the mock reader."""

import time

import pytest
from fastapi.testclient import TestClient

from app.config import Beer, Config, GlassSize
from app.main import create_app

ALICE = "04A1B2C3"  # seeded with 20.00
BOB = "04D4E5F6"    # seeded with 3.00


def make_config(tmp_path, **overrides) -> Config:
    cfg = Config(
        sizes=[GlassSize("small", "Pequeña", 250), GlassSize("large", "Grande", 500)],
        beers=[
            Beer("rubia", "Rubia", {"small": 250, "large": 550}),
            Beer("negra", "Negra", {"small": 320, "large": 580}),
        ],
        db_path=tmp_path / "test.db",
        session_timeout_s=5,
        unknown_card_display_s=0.3,
        done_display_s=0.3,
        pour_duration_s=0.25,
    )
    for key, value in overrides.items():
        setattr(cfg, key, value)
    cfg.validate()
    return cfg


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(make_config(tmp_path))) as c:
        yield c


def state(client):
    return client.get("/api/state").json()


def pour(client, session_id, size_id, beer_id="rubia"):
    return client.post(
        "/api/pour", json={"session_id": session_id, "beer_id": beer_id, "size_id": size_id}
    )


def tap(client, uid):
    r = client.post("/api/mock/tap", json={"uid": uid})
    assert r.status_code == 200
    return r.json()


def wait_for(client, wanted, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        s = state(client)
        if s["state"] == wanted:
            return s
        time.sleep(0.02)
    raise AssertionError(f"state never became {wanted!r}, last was {s['state']!r}")


def balance_of(client, uid):
    users = client.get("/api/admin/overview").json()["users"]
    return next(u["balance_cents"] for u in users if uid in u["cards"])


def test_starts_idle(client):
    s = state(client)
    assert s["state"] == "idle"
    assert s["user"] is None and s["session_id"] is None
    assert [b["id"] for b in s["beers"]] == ["rubia", "negra"]
    assert [z["id"] for z in s["beers"][0]["sizes"]] == ["small", "large"]


def test_tap_shows_balance_and_affordable_sizes(client):
    s = tap(client, BOB)
    assert s["state"] == "ready"
    assert s["user"] == {"name": "Bob", "balance_cents": 300}
    affordable = {(b["id"], z["id"]): z["affordable"] for b in s["beers"] for z in b["sizes"]}
    assert affordable == {
        ("rubia", "small"): True,
        ("rubia", "large"): False,
        ("negra", "small"): False,
        ("negra", "large"): False,
    }
    assert s["timeout"]["total_s"] == 5


def test_happy_path_deducts_records_and_pours(client):
    s = tap(client, ALICE)
    r = pour(client, s["session_id"], "large")
    assert r.status_code == 200
    s = r.json()
    assert s["state"] == "pouring"
    assert s["user"]["balance_cents"] == 2000 - 550
    assert (s["pour"]["beer_name"], s["pour"]["volume_ml"]) == ("Rubia", 500)

    s = wait_for(client, "done")
    assert s["pour"]["poured_ml"] == 500
    assert s["can_continue"] is True
    wait_for(client, "idle")

    txn = client.get("/api/admin/overview").json()["transactions"][0]
    assert (txn["kind"], txn["amount_cents"], txn["balance_after_cents"]) == ("pour", -550, 1450)
    assert (txn["beer_id"], txn["size_id"], txn["volume_ml"]) == ("rubia", "large", 500)
    assert txn["card_uid"] == ALICE


def test_unknown_card_then_back_to_idle(client):
    s = tap(client, "DEADBEEF")
    assert s["state"] == "unknown_card"
    assert s["card_uid"] == "DEADBEEF" and s["user"] is None
    assert pour(client, "x", "small").status_code == 409
    wait_for(client, "idle")


def test_insufficient_balance_keeps_session_and_charges_nothing(client):
    s = tap(client, BOB)
    r = pour(client, s["session_id"], "large")
    assert r.status_code == 402
    body = r.json()
    assert body["error"] == "insufficient_balance"
    assert (body["balance_cents"], body["price_cents"]) == (300, 550)
    assert state(client)["state"] == "ready"
    assert balance_of(client, BOB) == 300

    # The session is still usable for something the user can afford.
    r = pour(client, s["session_id"], "small")
    assert r.status_code == 200
    assert balance_of(client, BOB) == 50


def test_balance_cannot_go_negative_over_several_pours(client):
    codes = []
    for _ in range(3):  # 3.00 buys one small (2.50); the remaining 0.50 buys nothing
        s = tap(client, BOB)
        r = pour(client, s["session_id"], "small")
        codes.append(r.status_code)
        if r.status_code == 200:
            wait_for(client, "idle")
    assert codes == [200, 402, 402]
    assert balance_of(client, BOB) == 50


def test_card_removed_ends_session(client):
    s = tap(client, ALICE)
    client.post("/api/mock/remove")
    assert state(client)["state"] == "idle"
    r = pour(client, s["session_id"], "small")
    assert r.status_code == 409 and r.json()["error"] == "no_active_session"
    assert balance_of(client, ALICE) == 2000


def test_card_removed_during_pour_does_not_stop_it(client):
    s = tap(client, ALICE)
    pour(client, s["session_id"], "small")
    client.post("/api/mock/remove")
    assert state(client)["state"] in ("pouring", "done")
    wait_for(client, "idle")
    assert balance_of(client, ALICE) == 2000 - 250


def test_tap_and_go_keeps_session_after_removal(tmp_path):
    with TestClient(create_app(make_config(tmp_path, end_on_card_removal=False))) as client:
        tap(client, ALICE)
        client.post("/api/mock/remove")
        s = state(client)
        assert s["state"] == "ready" and s["card_present"] is False


def test_session_times_out(tmp_path):
    with TestClient(create_app(make_config(tmp_path, session_timeout_s=0.3))) as client:
        s = tap(client, ALICE)
        wait_for(client, "idle")
        r = pour(client, s["session_id"], "small")
        assert r.status_code == 409
        assert balance_of(client, ALICE) == 2000


def test_stale_session_id_cannot_spend_from_next_user(client):
    old = tap(client, ALICE)["session_id"]
    tap(client, BOB)  # Bob taps before Alice's stale screen sends its request
    r = pour(client, old, "small")
    assert r.status_code == 409
    assert balance_of(client, BOB) == 300 and balance_of(client, ALICE) == 2000


def test_second_pour_request_while_pouring_is_refused(client):
    s = tap(client, ALICE)
    assert pour(client, s["session_id"], "small").status_code == 200
    assert pour(client, s["session_id"], "small").status_code == 409
    assert balance_of(client, ALICE) == 2000 - 250


def test_price_comes_from_the_beer_not_the_request(client):
    s = tap(client, ALICE)
    assert pour(client, s["session_id"], "small", beer_id="negra").status_code == 200
    assert balance_of(client, ALICE) == 2000 - 320


def test_add_another_returns_to_ready_in_the_same_session(client):
    s = tap(client, ALICE)
    sid = s["session_id"]
    pour(client, sid, "small")
    wait_for(client, "done")
    r = client.post("/api/session/continue", json={"session_id": sid})
    assert r.status_code == 200
    s = r.json()
    assert (s["state"], s["session_id"], s["pour"]) == ("ready", sid, None)
    assert s["user"]["balance_cents"] == 2000 - 250

    assert pour(client, sid, "small", beer_id="negra").status_code == 200
    wait_for(client, "idle")
    assert balance_of(client, ALICE) == 2000 - 250 - 320


def test_add_another_refused_outside_done_and_after_card_removal(client):
    s = tap(client, ALICE)
    sid = s["session_id"]
    assert client.post("/api/session/continue", json={"session_id": sid}).status_code == 409
    pour(client, sid, "small")
    client.post("/api/mock/remove")
    s = wait_for(client, "done")
    assert s["can_continue"] is False
    r = client.post("/api/session/continue", json={"session_id": sid})
    assert r.status_code == 409 and r.json()["error"] == "card_removed"
    assert client.post("/api/session/continue", json={"session_id": "stale"}).status_code == 409


def test_end_screen_returns_to_idle_when_nothing_is_pressed(client):
    s = tap(client, ALICE)
    pour(client, s["session_id"], "small")
    s = wait_for(client, "done")
    assert s["timeout"]["total_s"] == 0.3
    s = wait_for(client, "idle")
    assert s["session_id"] is None and s["pour"] is None


def test_cancel_and_unknown_size(client):
    s = tap(client, ALICE)
    r = pour(client, s["session_id"], "bucket")
    assert r.status_code == 404 and r.json()["error"] == "unknown_size"
    r = pour(client, s["session_id"], "small", beer_id="agua")
    assert r.status_code == 404 and r.json()["error"] == "unknown_beer"
    assert balance_of(client, ALICE) == 2000
    r = client.post("/api/session/cancel", json={"session_id": s["session_id"]})
    assert r.status_code == 200 and r.json()["state"] == "idle"


def test_register_and_top_up(client):
    r = client.post("/api/admin/cards", json={"uid": "aa:bb:cc:dd", "name": "Carol", "balance_cents": 100})
    assert r.status_code == 200
    assert client.post("/api/admin/cards", json={"uid": "AABBCCDD", "name": "Dup"}).status_code == 409
    assert client.post("/api/admin/topup", json={"uid": "AABBCCDD", "amount_cents": 400}).status_code == 200
    assert client.post("/api/admin/topup", json={"uid": "01020304", "amount_cents": 400}).status_code == 404
    assert client.post("/api/admin/topup", json={"uid": "AABBCCDD", "amount_cents": -5}).status_code == 422
    assert client.post("/api/admin/cards", json={"uid": "xyz", "name": "Bad"}).status_code == 422

    s = tap(client, "AABBCCDD")
    assert s["user"] == {"name": "Carol", "balance_cents": 500}


def test_websocket_pushes_state_and_events(client):
    with client.websocket_connect("/ws") as ws:
        first = ws.receive_json()
        assert first["type"] == "state" and first["state"]["state"] == "idle"

        tap(client, ALICE)
        msg = ws.receive_json()
        assert msg["event"]["name"] == "card_tapped" and msg["state"]["user"]["name"] == "Alice"

        pour(client, msg["state"]["session_id"], "small")
        names = []
        while "session_ended" not in names:
            msg = ws.receive_json()
            if msg["event"]:
                names.append(msg["event"]["name"])
        assert names == ["pour_started", "pour_complete", "session_ended"]
        assert msg["state"]["state"] == "idle"


def test_mock_routes_absent_in_real_mode(tmp_path):
    # No reader library is installed here; the driver just keeps retrying in
    # its thread, and the server must still come up without the mock routes.
    cfg = make_config(tmp_path, nfc_mode="real", nfc_driver="rc522")
    with TestClient(create_app(cfg)) as client:
        assert state(client)["mode"] == "real"
        assert client.post("/api/mock/tap", json={"uid": ALICE}).status_code in (404, 405)
        assert client.get("/api/admin/overview").json()["users"] == []  # no demo cards


def test_mock_and_admin_routes_absent_when_disabled(tmp_path):
    cfg = make_config(tmp_path, admin_enabled=False)
    with TestClient(create_app(cfg)) as client:
        assert client.get("/api/admin/overview").status_code == 404
        assert client.post("/api/admin/topup", json={"uid": ALICE, "amount_cents": 1}).status_code in (404, 405)
