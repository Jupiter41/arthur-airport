"""The integration gate must reject unavailable coverage, not report green."""

import os
from pathlib import Path
import subprocess
import sys


def test_required_integration_skips_fail_the_process(tmp_path):
    test_file = tmp_path / "test_unavailable.py"
    test_file.write_text("import pytest\ndef test_live():\n    pytest.skip('service absent')\n")
    root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [sys.executable, "-m", "pytest", str(test_file), "-q", "-p", "tests.integration.live_required"],
        cwd=root, env={**os.environ, "REQUIRE_LIVE_STACK": "1"},
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Live-stack validation failed: 1 skipped checks" in result.stdout


def test_stack_gate_requires_seed_transactions_and_records_all_results(monkeypatch):
    from scripts import validate_stack

    monkeypatch.delenv("RC7_NEO4J_URI", raising=False)
    monkeypatch.setenv("NEO4J_URI", "bolt://localhost:17687")
    monkeypatch.setattr(sys, "argv", ["validate_stack.py"])
    monkeypatch.setattr(validate_stack, "readiness", lambda: {"owner": {"ready": True}})
    captured = {}

    def run(command, **kwargs):
        captured.update(command=command, **kwargs)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(validate_stack.subprocess, "run", run)
    assert validate_stack.main() == 0
    assert captured["env"]["REQUIRE_LIVE_STACK"] == "1"
    assert captured["env"]["RC7_NEO4J_URI"] == "bolt://localhost:17687"
    assert "--junitxml=integration.xml" in captured["command"]
    assert "--maxfail=1" not in captured["command"]
