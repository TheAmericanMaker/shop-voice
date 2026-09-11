"""Unused capability expiry uses a trusted monotonic clock, not payload age."""

import threading
from concurrent.futures import ThreadPoolExecutor

from test_approval_contract import post, server_at
from test_http_stop import request, reserve

from shop_voice import web


def test_unused_expiry_capacity_and_lookup(tmp_path, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(web, "monotonic", lambda: clock[0], raising=False)
    payload = {"text": "caps"}
    with server_at(tmp_path) as address:
        tokens = [reserve(address, "/api/start", payload) for _ in range(256)]
        clock[0] = 10000.0
        assert request(address, "/api/start", payload, tokens[0])[0] == 409
        assert post(address, "/api/stop", {"operation_id": tokens[1]})[0] == 409
        fresh = reserve(address, "/api/start", payload)
        assert fresh not in tokens
        assert post(address, "/api/stop", {"operation_id": tokens[-1]})[0] == 409
        assert post(address, "/api/stop", {"operation_id": fresh})[0] == 200


def test_active_survives_reservation_age(tmp_path, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(web, "monotonic", lambda: clock[0], raising=False)
    entered = threading.Event()

    def hold(self, payload):
        entered.set()
        assert self.operation["cancel"].wait(5)
        self._json({"error": "controlled delay"}, 500)

    monkeypatch.setattr(web.Handler, "_handle_start", hold)
    with server_at(tmp_path) as address, ThreadPoolExecutor() as pool:
        token = reserve(address, "/api/start", {"text": "caps"})
        pending = pool.submit(request, address, "/api/start", {"text": "caps"}, token)
        assert entered.wait(3)
        clock[0] = 10000.0
        reserve(address, "/api/start", {"text": "other"})
        stop = pool.submit(post, address, "/api/stop", {"operation_id": token})
        assert pending.result()[0] == 500
        assert stop.result()[0] == 200
