"""Product RED tests through real HTTP, not a replacement workflow.

Every server uses an isolated SQLite/session directory and an ephemeral
loopback port. The production handler's default provider is offline.
"""

import json
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from threading import Thread

import pytest

from shop_voice.domain import initial_state
from shop_voice.store import ShopStore
from shop_voice.web import Handler


@contextmanager
def running_shop(runtime_dir):
    runtime_dir.mkdir()
    store = ShopStore(runtime_dir / "shop.db")
    store.initialize(initial_state())
    from shop_voice.provider import ProviderConfig
    from shop_voice.runtime_provider import bind_runtime_provider

    bind_runtime_provider(runtime_dir, ProviderConfig())
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.runtime_dir = str(runtime_dir)  # type: ignore[attr-defined]
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    try:
        yield server.server_address, store
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        assert not thread.is_alive(), "HTTP server did not shut down"


def post(address, payload):
    connection = HTTPConnection(*address, timeout=30)
    try:
        connection.request(
            "POST", "/api/start", json.dumps(payload), {"Content-Type": "application/json"}
        )
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


def test_distinct_texts_change_intake_fields(tmp_path):
    actual = []
    # Fresh shops isolate input handling from the separate shared-session bug.
    for index, text in enumerate(
        ("Create an order for 90 caps by Friday", "Create an order for 12 polos by Tuesday")
    ):
        with running_shop(tmp_path / str(index)) as (address, store):
            before = store.load_state()
            status, body = post(address, {"text": text})
            assert status == 200, body
            after = store.load_state()
            added = [order for oid, order in after.orders.items() if oid not in before.orders]
            assert len(added) == 1, added
            order = added[0]
            # Compare calendar meaning, not legacy weekday vs canonical ISO spelling.
            matching_days = [
                day for day in before.calendar if order.requested_day in {day.day, day.date}
            ]
            assert len(matching_days) == 1, order.requested_day
            actual.append((order.product_code, order.quantity, matching_days[0].day))
    assert actual == [("CAP-EMB", 90, "Friday"), ("POLO-EMB", 12, "Tuesday")]


def test_cancellation_creates_no_order(tmp_path):
    with running_shop(tmp_path / "cancel") as (address, store):
        before = store.load_state()
        status, body = post(address, {"text": "Cancel that request. Do not create an order."})
        assert 200 <= status < 500, body
        after = store.load_state()
        assert after.orders == before.orders, "Cancellation must not create intake orders"
        assert after.schedule == before.schedule
        assert after.inventory == before.inventory


@pytest.mark.parametrize(
    "payload",
    [{}, {"text": ""}, {"text": "   "}],
    ids=[
        "missing",
        "empty",
        "whitespace",
    ],
)
def test_missing_input_is_rejected_without_intake(tmp_path, payload):
    with running_shop(tmp_path / "missing") as (address, store):
        before = store.load_state()
        status, body = post(address, payload)
        assert 400 <= status < 500, (status, body)
        assert body.get("error"), body
        assert store.load_state() == before
