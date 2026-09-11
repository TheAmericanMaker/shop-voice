"""Optional real Chromium + production loopback HTTP smoke, no cloud services.

Run with a Python that already has Playwright installed; --server-python points
to this project's environment. No browser or dependency installation is done.
Network fault injection with route.fetch() always uses actual backend responses.
Artifacts are fresh screenshots and a JSON result, not historical evidence edits.
"""

from __future__ import annotations

import argparse
import json
import os
import selectors
import socket
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


@contextmanager
def server(python, repo):
    with (
        tempfile.TemporaryDirectory(prefix="shop-voice-browser-") as runtime,
        tempfile.TemporaryFile(mode="w+") as log,
    ):
        process = subprocess.Popen(
            [python, "-u", "-m", "shop_voice.web", "--runtime-dir", runtime],
            cwd=repo,
            env={**os.environ, "SHOP_VOICE_PORT": "0"},
            stdout=subprocess.PIPE,
            stderr=log,
            text=True,
        )
        address = None
        try:
            assert process.stdout is not None
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                assert selector.select(30), "Server did not announce its ephemeral port"
                line = process.stdout.readline().strip()
            assert line.startswith("Shop Voice demo on http://127.0.0.1:"), line
            address = line.split(" on ", 1)[1]
            yield address
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
            if address:
                with socket.socket() as probe:
                    assert probe.connect_ex(("127.0.0.1", int(address.rsplit(":", 1)[1]))) != 0
            print(f"Server exited ({process.returncode}); ephemeral port closed")


def idle(page):
    expect(page.locator("#send")).to_be_enabled(timeout=30000)


def send(page, text):
    page.locator("#typed").fill(text)
    page.locator("#send").click()
    idle(page)


def current(page):
    return page.evaluate("current")


def peer(browser, url, conversation_id, errors):
    context = browser.new_context(viewport={"width": 1024, "height": 1100})
    context.add_init_script(
        "localStorage.setItem('shop-voice-conversation', " + json.dumps(conversation_id) + ");"
    )
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(url)
    idle(page)
    return context, page


def lost_receipt(browser, url, output, outcome, errors):
    context = browser.new_context(viewport={"width": 1024, "height": 1100})
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(url)
    page.locator("#mute").check()
    lost = {}

    def drop_response(route):
        response = route.fetch()
        assert response.ok, response.text()
        lost["receipt"] = response.json()
        lost["payload"] = route.request.post_data
        route.abort("failed")

    page.route("**/api/start", drop_response)
    send(page, "Create an order for 12 polos by Tuesday")
    expect(page.locator("#pending-status")).to_contain_text("unknown")
    expect(page.locator("#proposal")).to_be_hidden()
    assert page.evaluate("localStorage.getItem('shop-voice-pending')") == lost["payload"]
    page.screenshot(path=str(output / f"unknown-{outcome}.png"), full_page=True)
    page.unroute("**/api/start", drop_response)
    other_context, other = peer(browser, url, lost["receipt"]["conversation_id"], errors)
    try:
        if outcome == "correction":
            send(other, "Actually make that 10")
        elif outcome == "cancelled":
            send(other, "cancel")
        else:
            other.locator("#mute").check()
            other.locator("#approve" if outcome == "approved" else "#reject").click()
            idle(other)
        latest = current(other)
        assert latest["revision"] > lost["receipt"]["revision"]
        with page.expect_request("**/api/start") as replay:
            page.locator("#retry").click()
        idle(page)
        assert replay.value.post_data == lost["payload"]
        assert current(page) == latest
        expect(page.locator("#receipt")).to_contain_text("historical, not authorization")
        if outcome == "correction":
            expect(page.locator("#current-draft")).to_be_visible()
            expect(page.locator("#current-draft")).to_contain_text("10 polos")
            expect(page.locator("#current-draft")).to_contain_text("2026-09-08")
            expect(page.locator("#approve")).to_be_enabled()
            assert page.locator(".tile p").evaluate_all(
                "nodes => nodes.every(p => p.scrollWidth <= p.clientWidth)"
            ), "Review identifiers must wrap inside their tiles, not clip"
            assert page.evaluate("reviewed") == other.evaluate("reviewed")
            assert (
                page.evaluate("reviewed.proposal_hash")
                != lost["receipt"]["proposal"]["proposal_hash"]
            )
        else:
            expect(page.locator("#status")).to_contain_text(outcome)
            expect(page.locator("#proposal")).to_be_hidden()
            expect(page.locator("#approve")).to_be_disabled()
        page.screenshot(path=str(output / f"reconciled-{outcome}.png"), full_page=True)
        return {"case": "lost-response-" + outcome, "passed": True, "latest": latest}
    finally:
        other_context.close()
        context.close()


def conflict(browser, url, output, errors):
    context = browser.new_context(viewport={"width": 1024, "height": 1100})
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(url)
    send(page, "Create an order for 20 caps by Friday")
    original = current(page)
    other_context, other = peer(browser, url, original["conversation_id"], errors)
    try:
        send(other, "Actually make that 12")
        latest = current(other)
        with page.expect_response("**/api/start") as refused:
            send(page, "Actually make that 10")
        assert refused.value.status == 409
        expect(page.locator("#pending-status")).to_contain_text("Message refused")
        expect(page.locator("#discard")).to_be_enabled()
        expect(page.locator("#approve")).to_be_disabled()
        pending = page.evaluate("pendingOperation")
        assert pending["revision"] == original["revision"]
        assert current(page) == latest
        page.screenshot(path=str(output / "conflict-refused.png"), full_page=True)
        page.locator("#discard").click()
        assert current(page) == latest
        expect(page.locator("#typed")).to_have_value("Actually make that 10")
        with page.expect_request("**/api/start") as correction:
            send(page, "Actually make that 8")
        payload = correction.value.post_data_json
        assert payload["conversation_id"] == original["conversation_id"]
        assert payload["revision"] == latest["revision"]
        assert payload["operation_id"] != pending["operation_id"]
        expect(page.locator("#approve")).to_be_enabled()
        page.screenshot(path=str(output / "conflict-edited.png"), full_page=True)
        return {"case": "409-discard-edit-same-conversation", "passed": True}
    finally:
        other_context.close()
        context.close()


def restore_race(browser, url, output, errors):
    context = browser.new_context(viewport={"width": 1024, "height": 1100})
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(url)
    send(page, "Create an order for 20 caps by Friday")
    old_id = current(page)["conversation_id"]
    held = {}

    def hold_restore(route):
        held["restore"] = (route, route.fetch())
        page.evaluate("window.restoreHeld = true")

    def hold_send(route):
        held["send"] = (route, route.fetch())
        page.evaluate("window.sendHeld = true")

    page.route("**/api/conversation?conversation_id=" + old_id, hold_restore)
    page.reload(wait_until="domcontentloaded")
    page.wait_for_function("busy")
    # Wait for real backend responses before releasing the fault-injected routes.
    page.wait_for_function("window.restoreHeld === true")
    expect(page.locator("#send")).to_be_disabled()
    assert "restore" in held
    page.locator("#new").click()
    page.route("**/api/start", hold_send)
    page.locator("#typed").fill("Create an order for 12 polos by Tuesday")
    page.locator("#send").click()
    page.wait_for_function("window.sendHeld === true")
    expect(page.locator("#send")).to_be_disabled()
    assert "send" in held
    before = page.evaluate(
        "JSON.stringify({current, busy, reviewed, status: $('status').textContent, pendingOperation})"
    )
    route, response = held["restore"]
    with page.expect_request_finished(
        predicate=lambda request: "conversation_id=" + old_id in request.url
    ):
        route.fulfill(response=response)
    assert (
        page.evaluate(
            "JSON.stringify({current, busy, reviewed, status: $('status').textContent, pendingOperation})"
        )
        == before
    )
    route, response = held["send"]
    route.fulfill(response=response)
    idle(page)
    assert current(page)["conversation_id"] != old_id
    expect(page.locator("#approve")).to_be_enabled()
    page.screenshot(path=str(output / "restore-race-new-conversation.png"), full_page=True)
    context.close()
    return {"case": "delayed-startup-GET-after-New-and-new-send", "passed": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server-python", required=True)
    parser.add_argument("--browser", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    repo = Path(__file__).resolve().parents[1]
    errors = []
    results = []
    with server(args.server_python, repo) as url, sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, executable_path=args.browser)
        try:
            for outcome in ("correction", "cancelled", "approved", "rejected"):
                results.append(lost_receipt(browser, url, args.output, outcome, errors))
            results.append(conflict(browser, url, args.output, errors))
            results.append(restore_race(browser, url, args.output, errors))
            assert errors == [], errors
            report = {"browser": browser.version, "results": results, "page_errors": errors}
            (args.output / "result.json").write_text(json.dumps(report, indent=2) + "\n")
            print(json.dumps(report, indent=2))
        finally:
            browser.close()


if __name__ == "__main__":
    main()
