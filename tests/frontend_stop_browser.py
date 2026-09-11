"""Optional Chromium Stop proof; controlled worker delay, real backend outcomes.

Host Python needs existing Playwright. No dependencies installed. All temporary
servers/workers are terminated. Output is fresh JSON/screenshots outside the repo.
"""

import argparse
import json
import os
import selectors
import subprocess
import sys
import tempfile
from pathlib import Path


def serve(runtime):
    from http.server import ThreadingHTTPServer

    from shop_voice import web
    from shop_voice.provider import ProviderConfig
    from shop_voice.runtime_provider import bind_runtime_provider

    bind_runtime_provider(runtime, ProviderConfig())

    actual = web.supervise

    def controlled(args, **kwargs):
        arm = runtime / "arm"
        if arm.exists():
            mode = arm.read_text()
            arm.unlink()
            script = f"""
import os, signal, time
from pathlib import Path
from shop_voice import workflow, resume_cli
def hang(*a, **kw):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    Path({str(runtime / "pid")!r}).write_text(str(os.getpid()))
    time.sleep(30)
    Path({str(runtime / "late")!r}).write_text('late')
workflow.Agent.__call__ = hang
{"resume_cli.main()" if mode == "committed" else "hang()"}
"""
            return actual([sys.executable, "-c", script, *args[3:]], **kwargs)
        return actual(args, **kwargs)

    web.supervise = controlled
    server = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    server.runtime_dir = runtime
    print(f"http://127.0.0.1:{server.server_port}", flush=True)
    server.serve_forever()


def run(args):
    from playwright.sync_api import expect, sync_playwright

    repo = Path(__file__).resolve().parents[1]
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=False)
    results = []
    with tempfile.TemporaryDirectory() as temporary, sync_playwright() as pw:
        runtime = Path(temporary)
        with tempfile.TemporaryFile() as log:
            process = subprocess.Popen(
                [args.server_python, str(Path(__file__).resolve()), "--serve", temporary],
                cwd=repo,
                stdout=subprocess.PIPE,
                stderr=log,
                text=True,
            )
            browser = None
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(process.stdout, selectors.EVENT_READ)
                    assert selector.select(15), "Server startup timeout"
                    url = process.stdout.readline().strip()
                assert url.startswith("http://127.0.0.1:"), url
                browser = pw.chromium.launch(executable_path=args.chromium, headless=True)
                for mode in ("stopped", "committed", "new"):
                    context = browser.new_context(viewport={"width": 1100, "height": 1000})
                    page = context.new_page()
                    errors = []
                    page.on("pageerror", lambda error, errors=errors: errors.append(str(error)))
                    page.goto(url)
                    page.locator("#mute").check()
                    if mode == "committed":
                        page.locator("#typed").fill("Create an order for 12 polos by Tuesday")
                        page.locator("#send").click()
                        expect(page.locator("#approve")).to_be_enabled(timeout=30000)
                    (runtime / "pid").unlink(missing_ok=True)
                    (runtime / "arm").write_text(mode)
                    if mode == "committed":
                        page.locator("#approve").click()
                    else:
                        page.locator("#typed").fill("Create an order for 12 polos by Tuesday")
                        page.locator("#send").click()
                    expect(page.locator("#stop")).to_be_enabled()
                    # Poll through Playwright so the real browser continues processing.
                    for _ in range(200):
                        if (runtime / "pid").exists():
                            break
                        page.wait_for_timeout(25)
                    assert (runtime / "pid").exists(), "Controlled worker did not start"
                    exact = page.evaluate("JSON.stringify(pendingOperation)")
                    evidence = {"scenario": mode, "fault": "SIGTERM-ignoring worker delay"}

                    def stop_response(route, request, evidence=evidence, page=page, mode=mode):
                        response = route.fetch(timeout=15000)
                        assert response.ok, response.text()
                        evidence["stop"] = response.json()
                        pid = int((runtime / "pid").read_text())
                        try:
                            os.kill(pid, 0)
                        except ProcessLookupError:
                            evidence["reaped_before_confirmation"] = True
                        else:
                            raise AssertionError("Worker remains alive")
                        page.wait_for_function("!busy")
                        evidence["original_first"] = True
                        if mode == "new":
                            page.locator("#new").click()
                        route.fulfill(response=response)

                    page.route("**/api/stop", stop_response)
                    page.locator("#stop").click()
                    if mode == "new":
                        expect(page.locator("#status")).to_contain_text("New conversation")
                        expect(page.locator("#stop-status")).to_be_hidden()
                    elif mode == "committed":
                        expect(page.locator("#stop-status")).to_contain_text("did not undo")
                        expect(page.locator("#receipt")).to_contain_text('"status":"applied"')
                        assert evidence["stop"]["status"] == "completed"
                    else:
                        expect(page.locator("#stop-status")).to_contain_text("Stopped execution")
                        assert page.evaluate("JSON.stringify(pendingOperation)") == exact
                        with page.expect_request("**/api/start") as retry:
                            page.locator("#retry").click()
                        assert retry.value.post_data == exact
                        expect(page.locator("#approve")).to_be_enabled(timeout=30000)
                        evidence["exact_retry_real_success"] = True
                    assert not (runtime / "late").exists()
                    assert not errors, errors
                    assert page.evaluate(
                        "document.documentElement.scrollWidth <= window.innerWidth"
                    ), "Receipt/audit must not overflow the viewport"
                    evidence["page_errors"] = errors
                    page.screenshot(path=str(output / f"{mode}.png"), full_page=True)
                    results.append(evidence)
                    context.close()
            finally:
                try:
                    if browser:
                        browser.close()
                finally:
                    process.terminate()
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=10)
                    (output / "results.json").write_text(json.dumps(results, indent=2))
    assert len(results) == 3
    print(json.dumps({"passed": len(results), "output": str(output)}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--serve")
    parser.add_argument("--server-python")
    parser.add_argument("--chromium", default="/usr/bin/chromium-browser")
    parser.add_argument("--output")
    arguments = parser.parse_args()
    if arguments.serve:
        serve(Path(arguments.serve))
    else:
        run(arguments)
