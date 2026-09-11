"""Run actual embedded JavaScript against a simulated DOM and controlled network.

Node is an optional test runtime, not an application dependency. These checks do
not claim rendered browser coverage; browser smoke is separate.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

from shop_voice.web import INDEX_HTML


@pytest.mark.parametrize(
    "scenario",
    [
        "stop-launch-prelaunch",
        "stop-launch-expired",
        "stop-original-completed",
        "stop-original-stopped",
        "stop-original-failure",
        "stop-wrong-cap",
        "stop-wrong-receipt",
        "stop-completed",
        "stop-stopped",
        "stop-lost",
        "stop-new",
        "stop-reserve-new",
        "receipt-awaiting_approval",
        "receipt-cancelled",
        "receipt-approved",
        "receipt-rejected",
        "restore-success",
        "restore-error",
        "restore-network",
        "revision-floor",
        "conflict",
        "unknown",
        "latest-restore-success",
        "latest-restore-error",
        "mismatched-restore",
        "post-race-success",
        "post-race-error",
        "restore-failed-send",
        "reconcile-superseded",
    ],
)
def test_embedded_js_interaction(scenario):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for simulated frontend interaction tests")
    result = subprocess.run(
        [node, str(Path(__file__).with_name("frontend_interactions.cjs")), scenario],
        input=INDEX_HTML,
        text=True,
        capture_output=True,
        timeout=20,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
