import subprocess
from pathlib import Path

import pytest

DIFF = "diff --git a/a.txt b/a.txt\n--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-one\n+two\n"
FLAGS = [
    "--model", "sonnet", "--tools", "", "--setting-sources", "", "--strict-mcp-config",
    "--disable-slash-commands", "--no-session-persistence", "--output-format", "text",
]


def fake_claude(tmp_path: Path, reply: str, code: int = 0) -> dict[str, str]:
    """A claude that notes its arguments, stdin and folder, then prints the reply."""
    return {"claude": (
        f'for arg; do printf "<%s>" "$arg"; done > "{tmp_path / "args"}"\n'
        f'cat > "{tmp_path / "stdin"}"\n'
        f'pwd > "{tmp_path / "cwd"}"\n'
        f"printf '%s' '{reply}'\n"
        f"exit {code}"
    )}


def arguments(tmp_path: Path) -> list[str]:
    return (tmp_path / "args").read_text()[1:-1].split("><")


@pytest.fixture
def commit_message(load_script):
    return load_script("commit-message")


class TestCommitMessage:
    def should_print_the_message_claude_writes_for_the_diff_on_stdin(self, run_cli, tmp_path):
        reply = "```\nChange a.txt to two\n\nThe second value reads better.\n\nCo-Authored-By: Claude <noreply@anthropic.com>\n```"

        result = run_cli("commit-message", stdin=DIFF, mock_bins=fake_claude(tmp_path, reply), isolate_path=True, cwd=tmp_path)

        args = arguments(tmp_path)
        assert (result.returncode, result.stdout) == (0, "Change a.txt to two\n\nThe second value reads better.\n")
        assert (args[0], args[2:], (tmp_path / "stdin").read_text()) == ("-p", FLAGS, DIFF)
        assert Path((tmp_path / "cwd").read_text().strip()) != tmp_path

    def should_name_the_session_title_in_the_prompt_even_when_it_starts_with_a_dash(self, run_cli, tmp_path):
        result = run_cli("commit-message", ["--title=-v fix the form"], stdin=DIFF, mock_bins=fake_claude(tmp_path, "Fix it"), isolate_path=True)

        assert (result.returncode, "-v fix the form" in arguments(tmp_path)[1]) == (0, True)

    def should_exit_at_once_without_asking_claude_when_stdin_holds_no_diff(self, run_cli, tmp_path):
        result = run_cli("commit-message", stdin="", mock_bins=fake_claude(tmp_path, "never"), isolate_path=True)

        assert (result.returncode, result.stdout, (tmp_path / "args").exists()) == (2, "", False)

    @pytest.mark.parametrize("reply,code", [
        ("Fix it", 1),
        ("", 0),
        ("  \n", 0),
        ("Co-Authored-By: Claude <noreply@anthropic.com>", 0),
    ])
    def should_fail_and_print_nothing_when_claude_writes_no_message(self, run_cli, tmp_path, reply, code):
        result = run_cli("commit-message", stdin=DIFF, mock_bins=fake_claude(tmp_path, reply, code), isolate_path=True)

        assert (result.returncode, result.stdout) == (1, "")

    def should_give_up_before_the_terminal_ends_it(self, commit_message, monkeypatch):
        limits: list[float] = []

        def late(*_args, timeout: float, **_kwargs):
            limits.append(timeout)
            raise subprocess.TimeoutExpired("claude", timeout)

        monkeypatch.setattr(commit_message, "run", late)

        assert (commit_message.write_message(DIFF, None), limits) == (None, [55])
