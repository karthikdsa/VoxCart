import os

import pytest
from langgraph.types import Command

from voxcart.graph import build
from voxcart.store import Store


@pytest.fixture
def store(request, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    db = Store(
        os.getenv("VOXCART_TEST_URL")
        or str(request.getfixturevalue("tmp_path") / "test.sqlite")
    )
    if db.pg and not db.url.endswith("/voxcart_test"):
        pytest.fail("Use a dedicated voxcart_test database")
    db.setup()
    if db.pg:
        assert db.url.endswith("/voxcart_test")
        with db.transaction() as run:
            run("DELETE FROM vc_orders")
        db.setup()
    return db


def turn(db, tid, text=None, approve=None):
    config = {"configurable": {"thread_id": tid}}
    with db.saver() as saver:
        graph = build(db, saver)
        if text:
            return graph.invoke({"customer": "C1", "text": text}, config)
        state = graph.get_state(config)
        if approve is None:
            return state.values
        return graph.invoke(
            Command(resume={"id": state.values["proposal"]["id"], "approve": approve}),
            config,
        )


@pytest.mark.parametrize(
    "query,follow,status",
    [
        ("Return my order", "#1001", "Return requested"),
        ("Exchange #1001", "L", "Exchange requested"),
        ("Refund #1001", None, "Refunded"),
        ("Cancel order 1002", None, "Cancelled"),
        ("Change address #1002", "72 Park Avenue", "Processing"),
    ],
)
def test_restart(store, query, follow, status):
    tid = store.create("C1", query)
    assert tid not in store.threads("C2")
    original = store.orders("C1")
    result = turn(store, tid, query)
    if follow:
        assert result["pending"]
        result = turn(store, tid, follow)
    assert result["__interrupt__"]
    assert store.orders("C1") == original
    proposal = turn(store, tid)["proposal"]
    assert proposal["order"]["status"] == status
    output = turn(store, tid, approve=True)
    assert "Completed" in output["history"][-1][1]
    assert store.apply("C1", proposal)
    order = store.orders("C1")[proposal["order"]["id"]]
    assert order["version"] == 1
    if follow == "L":
        assert order["size"] == "L"
    if status == "Processing":
        assert order["address"] == follow


def test_guards(store):
    tid = store.create("C1", "checks")
    for query, phrase in [
        ("return #1004", "closed"),
        ("cancel #1003", "Shipped"),
        ("track #1005", "couldn't find"),
        ("return policy", "30"),
        ("track 1001", "cotton"),
    ]:
        result = turn(store, tid, query)
        assert not result["proposal"] and phrase in result["history"][-1][1]
    turn(store, tid, "refund it")
    assert "Declined" in turn(store, tid, approve=False)["history"][-1][1]
    assert store.orders("C1")["1001"]["version"] == 0


def test_conflict(store):
    a, b = [store.create("C1", "review") for _ in range(2)]
    turn(store, a, "return 1001")
    turn(store, b, "refund 1001")
    turn(store, a, approve=True)
    assert "changed" in turn(store, b, approve=True)["history"][-1][1]
