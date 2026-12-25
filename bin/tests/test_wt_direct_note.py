import json
import subprocess

import pytest

QUESTION = {"note": "Tell the build to run again.", "now": 1, "sessions": ["Fix the\nlogin", "Build"]}


@pytest.fixture
def direct_note(load_script):
    return load_script("wt-direct-note")


def fake_claude(tmp_path, reply: str, code: int = 0) -> dict[str, str]:
    return {"claude": f"cat > \"{tmp_path / 'stdin'}\"\nprintf '%s' '{reply}'\nexit {code}"}


class TestDirectNote:
    def should_name_the_session_claude_chose_for_the_note(self, run_cli, tmp_path):
        reply = 'Here it is: {"session": 2, "verdict": "sure"}'

        result = run_cli("wt-direct-note", stdin=json.dumps(QUESTION), mock_bins=fake_claude(tmp_path, reply), isolate_path=True)

        assert (result.returncode, json.loads(result.stdout)) == (0, {"session": 2, "verdict": "sure"})
        assert (tmp_path / "stdin").read_text() == (
            "Sessions:\n1. Fix the login (the note would go here now)\n2. Build\n\nNote:\nTell the build to run again.\n"
        )

    @pytest.mark.parametrize("reply,answer", [
        ('{"session": 2, "verdict": "ask"}', {"session": 2, "verdict": "ask"}),
        ('{"session": null, "verdict": "stay"}', {"session": None, "verdict": "stay"}),
        ('{"session": 2, "verdict": "stay"}', {"session": None, "verdict": "stay"}),
        ('{"session": 1, "verdict": "sure"}', None),
        ('{"session": 3, "verdict": "sure"}', None),
        ('{"session": true, "verdict": "sure"}', None),
        ('{"session": 2, "verdict": "maybe"}', None),
        ('{"session": 2', None),
        ("Session 2", None),
    ])
    def should_take_only_another_session_of_the_list(self, direct_note, reply, answer):
        assert direct_note.answer_in(reply, 1, 2) == answer

    @pytest.mark.parametrize("reply,code", [("", 0), ("{}", 0), ('{"session": 2, "verdict": "sure"}', 1)])
    def should_fail_and_print_nothing_when_claude_gives_no_answer(self, run_cli, tmp_path, reply, code):
        result = run_cli("wt-direct-note", stdin=json.dumps(QUESTION), mock_bins=fake_claude(tmp_path, reply, code), isolate_path=True)

        assert (result.returncode, result.stdout) == (1, "")

    @pytest.mark.parametrize("stdin", ["", "[]", "{}", '{"note": 1, "now": 1, "sessions": []}', '{"note": "a", "now": 1, "sessions": [1]}'])
    def should_exit_at_once_without_asking_claude_when_stdin_holds_no_question(self, run_cli, tmp_path, stdin):
        result = run_cli("wt-direct-note", stdin=stdin, mock_bins=fake_claude(tmp_path, "never"), isolate_path=True)

        assert (result.returncode, result.stdout, (tmp_path / "stdin").exists()) == (2, "", False)

    def should_give_up_before_the_terminal_stops_waiting(self, direct_note, monkeypatch):
        limits: list[float] = []

        def late(*_args, timeout: float, **_kwargs):
            limits.append(timeout)
            raise subprocess.TimeoutExpired("claude", timeout)

        monkeypatch.setattr("claude_print.run", late)

        assert (direct_note.ask_claude("prompt", "note", direct_note.TIMEOUT_SECONDS), limits) == (None, [9])
