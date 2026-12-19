import json
from pathlib import Path

import pytest

TOKEN = "ha-token-value"


def request(text: str = "how warm is the living room", conversation_id: str | None = "c1", **extra) -> str:
    return json.dumps({"text": text, "conversation_id": conversation_id, "language": "en",
                       "home_assistant_token": TOKEN, **extra})


def fake_claude(tmp_path: Path, result: str = "It is 21 degrees.", session: str = "s1", code: int = 0,
                is_error: bool = False) -> dict[str, str]:
    """A claude that notes its arguments, stdin, folder and environment, then prints a JSON result."""
    reply = json.dumps({"type": "result", "is_error": is_error, "result": result, "session_id": session})
    return {"claude": (
        f'for arg; do printf "<%s>" "$arg"; done > "{tmp_path / "args"}"\n'
        f'cat > "{tmp_path / "stdin"}"\n'
        f'pwd > "{tmp_path / "cwd"}"\n'
        f'printf "%s|%s" "$HOME_ASSISTANT_ASSIST_TOKEN" "${{ANTHROPIC_API_KEY:-none}}" > "{tmp_path / "env"}"\n'
        f"printf '%s' '{reply}'\n"
        f"exit {code}"
    )}


def arguments(tmp_path: Path) -> list[str]:
    return (tmp_path / "args").read_text()[1:-1].split("><")


@pytest.fixture
def converse(run_cli, tmp_path):
    cache = tmp_path / "cache"

    def _run(stdin: str, **fake):
        return run_cli("assist-converse", stdin=stdin, mock_bins=fake_claude(tmp_path, **fake), isolate_path=True,
                       env_extra={"XDG_CACHE_HOME": str(cache), "ANTHROPIC_API_KEY": "sk-should-not-pass"})
    return _run


class TestAssistConverse:
    def should_speak_claudes_answer_for_the_sentence_on_stdin(self, converse, tmp_path):
        result = converse(request())

        args = arguments(tmp_path)
        assert (result.returncode, result.stdout) == (0, "It is 21 degrees.\n")
        assert (tmp_path / "stdin").read_text() == "how warm is the living room"
        assert args[args.index("--model") + 1] == "sonnet"
        assert args[args.index("--allowedTools") + 1] == "mcp__home-assistant"
        assert "--resume" not in args

    def should_hand_the_token_to_claude_only_through_its_environment(self, converse, tmp_path):
        converse(request())

        args = arguments(tmp_path)
        mcp_config = Path(args[args.index("--mcp-config") + 1]).read_text()
        assert (tmp_path / "env").read_text() == f"{TOKEN}|none"
        assert TOKEN not in "".join(args) and TOKEN not in mcp_config
        assert "${HOME_ASSISTANT_ASSIST_TOKEN}" in mcp_config

    def should_continue_the_claude_session_of_a_follow_up_in_the_same_conversation(self, converse, tmp_path):
        converse(request(), session="s1")
        converse(request("and the kitchen?"), session="s1")

        args = arguments(tmp_path)
        assert args[args.index("--resume") + 1] == "s1"

    def should_start_a_new_session_for_another_conversation(self, converse, tmp_path):
        converse(request(conversation_id="c1"))
        converse(request(conversation_id="c2"))

        assert "--resume" not in arguments(tmp_path)

    def should_start_a_new_session_once_the_follow_up_window_has_passed(self, converse, tmp_path):
        converse(request())
        sessions_file = tmp_path / "cache" / "assist-converse" / "sessions.json"
        sessions_file.write_text(json.dumps({"c1": {"session": "s1", "at": 0}}))

        converse(request())

        assert "--resume" not in arguments(tmp_path)

    @pytest.mark.parametrize("stdin", ["", "not json", "[]", request(text="  "), request(home_assistant_token="")])
    def should_refuse_input_without_text_or_token_before_asking_claude(self, converse, tmp_path, stdin):
        result = converse(stdin)

        assert (result.returncode, result.stdout, (tmp_path / "args").exists()) == (2, "", False)

    @pytest.mark.parametrize("fake", [{"code": 1}, {"is_error": True}, {"result": "  "}])
    def should_fail_with_nothing_to_speak_when_claude_gives_no_answer(self, converse, fake):
        result = converse(request(), **fake)

        assert (result.returncode, result.stdout) == (1, "")
