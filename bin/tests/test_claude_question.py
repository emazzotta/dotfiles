import json
import os
import time

import pytest

SESSION = "4a015f0f-199b-4270-9c06-fecc5d85b976"
QUESTIONS = [{"question": "Tea or coffee?", "header": "Drink", "multiSelect": False,
              "options": [{"label": "Tea", "description": "green"}, {"label": "Coffee", "description": "black"}]}]
ASKED = {"hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion", "tool_use_id": "toolu_01Abc",
         "tool_input": {"questions": QUESTIONS}}


def hook(run_cli, tmp_path, event):
    return run_cli("claude-question", env_extra={"CLAUDE_CONFIG_DIR": str(tmp_path / "claude")},
                   stdin=json.dumps({"session_id": SESSION, "cwd": "/workspace", **event}, indent=2))


def saved(tmp_path):
    return [json.loads(path.read_text()) for path in (tmp_path / "claude").glob("questions/*.json")]


def should_save_the_questions_and_their_step_under_the_session_when_claude_asks(run_cli, tmp_path):
    result = hook(run_cli, tmp_path, ASKED)

    assert (result.returncode, result.stdout, saved(tmp_path)) == (0, "", [{"id": "toolu_01Abc", "questions": QUESTIONS}])


@pytest.mark.parametrize("event", [
    {"hook_event_name": "PostToolUse", "tool_name": "AskUserQuestion", "tool_use_id": "toolu_01Abc"},
    {"hook_event_name": "PostToolUseFailure", "tool_name": "AskUserQuestion", "tool_use_id": "toolu_01Abc"},
    {"hook_event_name": "PermissionRequest", "tool_name": "Bash", "tool_input": {"command": "ls"}},
    {"hook_event_name": "UserPromptSubmit", "prompt": "hi"},
    {"hook_event_name": "Stop"},
    {"hook_event_name": "SessionEnd", "reason": "exit"},
])
def should_drop_the_questions_once_their_dialog_closes(run_cli, tmp_path, event):
    hook(run_cli, tmp_path, ASKED)

    result = hook(run_cli, tmp_path, event)

    assert (result.returncode, saved(tmp_path)) == (0, [])


@pytest.mark.parametrize("event", [
    {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "ls"}},
    {"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_use_id": "toolu_02Def"},
    {"hook_event_name": "PermissionRequest", "tool_name": "AskUserQuestion", "tool_input": {"questions": QUESTIONS}},
    {"hook_event_name": "PermissionRequest", "tool_name": "Bash", "agent_id": "a3f9c2e1b7d04e55"},
])
def should_keep_the_questions_while_their_dialog_stays_open(run_cli, tmp_path, event):
    hook(run_cli, tmp_path, ASKED)

    hook(run_cli, tmp_path, event)

    assert saved(tmp_path) == [{"id": "toolu_01Abc", "questions": QUESTIONS}]


@pytest.mark.parametrize("stdin", ["not json", "[]", json.dumps({**ASKED, "session_id": "../../escape"})])
def should_save_nothing_and_never_block_claude_when_the_event_is_not_one(run_cli, tmp_path, stdin):
    result = run_cli("claude-question", env_extra={"CLAUDE_CONFIG_DIR": str(tmp_path / "claude")}, stdin=stdin)

    assert (result.returncode, list((tmp_path / "claude").glob("**/*"))) == (0, [])


def should_print_its_usage_on_help(run_cli):
    result = run_cli("claude-question", ["--help"])

    assert (result.returncode, result.stdout.splitlines()[0]) == (0, "Usage: claude-question")


SUBAGENT = "a3f9c2e1b7d04e55"


def permission(tool_input, tool="Bash", agent=None):
    subagent = {} if agent is None else {"agent_id": agent, "agent_type": "general-purpose"}
    return {"hook_event_name": "PermissionRequest", "tool_name": tool, "tool_input": tool_input, **subagent}


def requests(tmp_path):
    """The requests saved for the session, in the order of their text, since their file names are hashes."""
    folder = tmp_path / "claude" / "permissions" / SESSION
    return sorted((json.loads(path.read_text()) for path in folder.glob("*.json")), key=json.dumps)


BUILD = {"tool": "Bash", "input": {"command": "make build"}, "agent": None}
SUBAGENT_TEST = {"tool": "Bash", "input": {"command": "make test"}, "agent": SUBAGENT}


def should_save_each_permission_request_with_its_tool_input_and_subagent_under_the_session(run_cli, tmp_path):
    hook(run_cli, tmp_path, permission({"command": "make build"}))
    result = hook(run_cli, tmp_path, permission({"command": "make test"}, agent=SUBAGENT))

    assert (result.returncode, result.stdout, requests(tmp_path)) == (0, "", [BUILD, SUBAGENT_TEST])


def should_keep_two_pending_requests_apart_and_one_asked_twice_once(run_cli, tmp_path):
    def edit(to):
        return permission({"file_path": "/w/b.txt", "old_string": "two", "new_string": to}, "Edit")

    for event in (edit("TWO"), edit("2"), edit("TWO")):
        hook(run_cli, tmp_path, event)

    assert len(requests(tmp_path)) == 2


@pytest.mark.parametrize("event", [{"hook_event_name": "UserPromptSubmit", "prompt": "hi"}, {"hook_event_name": "Stop"}])
def should_remove_only_the_main_threads_requests_when_its_turn_starts_or_ends(run_cli, tmp_path, event):
    hook(run_cli, tmp_path, permission({"command": "make build"}))
    hook(run_cli, tmp_path, permission({"command": "make test"}, agent=SUBAGENT))

    hook(run_cli, tmp_path, event)

    assert requests(tmp_path) == [SUBAGENT_TEST]


def should_remove_every_request_of_the_session_when_it_ends(run_cli, tmp_path):
    hook(run_cli, tmp_path, permission({"command": "make build"}))
    hook(run_cli, tmp_path, permission({"command": "make test"}, agent=SUBAGENT))

    hook(run_cli, tmp_path, {"hook_event_name": "SessionEnd", "reason": "exit"})

    assert not (tmp_path / "claude" / "permissions" / SESSION).exists()


def should_save_no_permission_request_for_ask_user_question(run_cli, tmp_path):
    hook(run_cli, tmp_path, permission({"questions": QUESTIONS}, "AskUserQuestion"))

    assert requests(tmp_path) == []


def should_remove_a_request_older_than_a_day_when_it_saves_another(run_cli, tmp_path):
    ended = tmp_path / "claude" / "permissions" / "cccccccc-0000-4000-8000-000000000003"
    hook(run_cli, tmp_path, permission({"command": "make build"}))
    ended.mkdir(parents=True)
    stale = ended / "main-0123456789abcdef.json"
    stale.write_text('{"tool": "Bash", "input": {}, "agent": null}')
    two_days_ago = time.time() - 2 * 24 * 60 * 60
    os.utime(stale, (two_days_ago, two_days_ago))

    hook(run_cli, tmp_path, permission({"command": "make test"}))

    assert (ended.exists(), requests(tmp_path)) == (False, [BUILD, {**BUILD, "input": {"command": "make test"}}])
