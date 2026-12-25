from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

GITCONFIG = Path(__file__).parents[2] / "git" / ".gitconfig"


def hook_setting(name: str) -> str:
    return subprocess.run(
        ["git", "config", "--file", str(GITCONFIG), f"hook.secret-scan.{name}"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()


@pytest.fixture
def run_hook(tmp_path):
    def _run(gitleaks: str | None) -> subprocess.CompletedProcess:
        if gitleaks is not None:
            stub = tmp_path / "gitleaks"
            stub.write_text(f"#!/bin/sh\n{gitleaks}\n")
            stub.chmod(0o755)
        command = hook_setting("command").replace("/opt/homebrew/bin", str(tmp_path / "none"))
        return subprocess.run(
            ["/bin/sh", "-c", command], env={**os.environ, "PATH": str(tmp_path)}, capture_output=True, text=True,
        )
    return _run


class TestSecretScanHook:
    def test_should_run_before_each_commit(self):
        assert hook_setting("event") == "pre-commit"

    def test_should_scan_the_staged_changes_with_secrets_redacted(self, run_hook):
        result = run_hook('echo "$@"')

        assert result.returncode == 0
        assert result.stdout.split()[:4] == ["git", "--pre-commit", "--staged", "--redact"]
        assert result.stderr == ""

    @pytest.mark.parametrize("gitleaks", ["exit 1", None], ids=["finding", "gitleaks missing"])
    def test_should_stop_the_commit_and_say_how_to_go_on(self, run_hook, gitleaks):
        result = run_hook(gitleaks)

        assert result.returncode == 1
        assert "gitleaks:allow" in result.stderr
        assert "--no-verify" in result.stderr
