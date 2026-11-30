import io
import json
import os
import re
import signal
import subprocess
import time

import pytest

from bin.tests.conftest import BIN_DIR

SESSION = "4a015f0f-199b-4270-9c06-fecc5d85b976"
QUESTIONS = [{"question": "Tea or coffee?", "header": "Drink", "multiSelect": False,
              "options": [{"label": "Tea", "description": "green"}, {"label": "Coffee", "description": "black"}]}]
ASKED = {"hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion", "tool_use_id": "toolu_01Abc",
         "tool_input": {"questions": QUESTIONS}}


def hook_env(tmp_path, wait="0", poll="0.01", heartbeat="5"):
    return {"CLAUDE_CONFIG_DIR": str(tmp_path / "claude"), "CLAUDE_QUESTION_WAIT_S": wait, "CLAUDE_QUESTION_POLL_S": poll,
            "CLAUDE_QUESTION_HEARTBEAT_S": heartbeat}


def hook_input(event):
    return json.dumps({"session_id": SESSION, "cwd": "/workspace", **event}, indent=2)


INTERACTIVE = 'echo "1 claude --resume 4a015f0f"'


def hook(run_cli, tmp_path, event, wait="0"):
    return run_cli("claude-question", env_extra=hook_env(tmp_path, wait), mock_bins={"ps": INTERACTIVE},
                   stdin=hook_input(event))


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


BUILD = {"tool": "Bash", "input": {"command": "make build"}, "agent": None, "suggestions": []}
SUBAGENT_TEST = {"tool": "Bash", "input": {"command": "make test"}, "agent": SUBAGENT, "suggestions": []}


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
    stale.write_text('{"tool": "Bash", "input": {}, "agent": null, "suggestions": []}')
    two_days_ago = time.time() - 2 * 24 * 60 * 60
    os.utime(stale, (two_days_ago, two_days_ago))

    hook(run_cli, tmp_path, permission({"command": "make test"}))

    assert (ended.exists(), requests(tmp_path)) == (False, [BUILD, {**BUILD, "input": {"command": "make test"}}])


ADD_DIRECTORY = {"type": "addDirectories", "directories": ["/w/other"], "destination": "session"}
ACCEPT_EDITS = {"type": "setMode", "mode": "acceptEdits", "destination": "session"}
RULE = {"type": "addRules", "rules": [{"toolName": "Bash", "ruleContent": "make build"}], "behavior": "allow",
        "destination": "localSettings"}
DENIED = "The owner denied this in the web terminal."
DEADLINE_S = 10


def decision(behavior):
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": behavior}},
                      separators=(",", ":")) + "\n"


def asking(suggestions):
    return {**permission({"command": "make build"}), "permission_suggestions": suggestions}


def folder(tmp_path):
    return tmp_path / "claude" / "permissions" / SESSION


def start(tmp_path, event, poll="0.01", ps=INTERACTIVE, heartbeat="5"):
    """Start the hook in the background with Claude Code's full wait, so only an answer or a signal ends it.

    The ps it finds first stands in for the real one, which would show the processes running the tests."""
    mock_bin = tmp_path / "mock_bin"
    mock_bin.mkdir(exist_ok=True)
    (mock_bin / "ps").write_text(f"#!/bin/bash\n{ps}\n")
    (mock_bin / "ps").chmod(0o755)
    environment = {**os.environ, **hook_env(tmp_path, wait="590", poll=poll, heartbeat=heartbeat),
                   "PATH": f"{mock_bin}:{os.environ['PATH']}"}
    process = subprocess.Popen([str(BIN_DIR / "claude-question")], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, env=environment)
    process.stdin.write(hook_input(event))
    process.stdin.close()
    return process


def until(condition):
    deadline = time.monotonic() + DEADLINE_S
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)


def waiting(tmp_path):
    """The .waiting file of the one pending request, once the hook has written it."""
    until(lambda: list(folder(tmp_path).glob("*.waiting")))
    return next(folder(tmp_path).glob("*.waiting"))


def nonce_of(waiting_file):
    return json.loads(waiting_file.read_text())["nonce"]


def write_answer(waiting_file, content):
    """Write the answer as the web terminal does: a temporary file in the same folder, then a rename."""
    temporary = waiting_file.with_name(f".{waiting_file.name}.tmp")
    if isinstance(content, bytes):
        temporary.write_bytes(content)
    else:
        temporary.write_text(content)
    temporary.replace(waiting_file.with_suffix(".answer.json"))


def answer(waiting_file, **fields):
    write_answer(waiting_file, json.dumps({"nonce": nonce_of(waiting_file), **fields}))


def finished(process):
    process.wait(timeout=DEADLINE_S)
    return process.returncode, process.stdout.read()


def left(tmp_path):
    return sorted(path.name.split(".", 1)[1] for path in folder(tmp_path).iterdir())


def should_save_the_permission_suggestions_with_the_request(run_cli, tmp_path):
    hook(run_cli, tmp_path, asking([ADD_DIRECTORY, ACCEPT_EDITS]))

    assert requests(tmp_path) == [{**BUILD, "suggestions": [ADD_DIRECTORY, ACCEPT_EDITS]}]


def should_wait_with_a_fresh_nonce_and_its_pid_for_each_request(tmp_path):
    nonces = []
    for _ in range(2):
        process = start(tmp_path, asking([]))
        mark = json.loads(waiting(tmp_path).read_text())
        process.terminate()
        finished(process)
        nonces.append(mark["nonce"])

        assert (set(mark), mark["pid"], bool(re.fullmatch("[0-9a-f]{32}", mark["nonce"]))) == (
            {"nonce", "pid"}, process.pid, True)
    assert nonces[0] != nonces[1]


@pytest.mark.parametrize("suggestions,reply,expected", [
    ([ADD_DIRECTORY], {"answer": "once"}, {"behavior": "allow"}),
    ([ADD_DIRECTORY, ACCEPT_EDITS, RULE], {"answer": "always"},
     {"behavior": "allow", "updatedPermissions": [ADD_DIRECTORY, RULE]}),
    ([ACCEPT_EDITS], {"answer": "always"}, {"behavior": "allow"}),
    ([], {"answer": "always"}, {"behavior": "allow"}),
    ([ADD_DIRECTORY], {"answer": "deny", "message": "Use make test instead."},
     {"behavior": "deny", "message": "Use make test instead."}),
    ([ADD_DIRECTORY], {"answer": "deny"}, {"behavior": "deny", "message": DENIED}),
], ids=["once", "always", "always-only-set-mode", "always-without-suggestions", "deny", "deny-default-message"])
def should_print_the_decision_the_web_terminal_answered_and_clean_up(tmp_path, suggestions, reply, expected):
    process = start(tmp_path, asking(suggestions))

    answer(waiting(tmp_path), **reply)

    assert (finished(process), left(tmp_path)) == ((0, decision(expected)), ["json"])


@pytest.mark.parametrize("written", [
    lambda nonce: {"nonce": "0" * 32, "answer": "once"},
    lambda nonce: {"answer": "once"},
    lambda nonce: {"nonce": nonce, "answer": "sometimes"},
    lambda nonce: {"nonce": nonce, "answer": ["once"]},
    lambda nonce: {"nonce": nonce, "answer": "deny", "message": "x" * 4001},
    lambda nonce: {"nonce": nonce, "answer": "deny", "message": 7},
    lambda nonce: [nonce, "once"],
    lambda nonce: "{not json",
    lambda nonce: b'{"nonce": "\xff"}',
], ids=["wrong-nonce", "no-nonce", "unknown-answer", "answer-not-text", "message-too-long", "message-not-text", "not-an-object",
        "not-json", "not-utf8"])
def should_remove_and_ignore_an_answer_that_is_not_for_this_wait(tmp_path, written):
    process = start(tmp_path, asking([]))
    waiting_file = waiting(tmp_path)
    content = written(nonce_of(waiting_file))
    write_answer(waiting_file, content if isinstance(content, (str, bytes)) else json.dumps(content))
    until(lambda: not waiting_file.with_suffix(".answer.json").exists())
    still_waiting = (process.poll(), waiting_file.exists())

    answer(waiting_file, answer="once")

    assert (still_waiting, finished(process)) == ((None, True), (0, decision({"behavior": "allow"})))


def should_never_answer_a_request_from_the_answer_an_earlier_wait_left(load_script, tmp_path, monkeypatch, capsys):
    module = load_script("claude-question")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("CLAUDE_QUESTION_WAIT_S", "0")
    monkeypatch.setattr(module.secrets, "token_hex", lambda _size: "ab" * 16)
    monkeypatch.setattr(module, "interactive_claude", lambda: True)
    event = {"session_id": SESSION, **asking([])}
    earlier = module.request_file(module.UUID(SESSION), module.requested(event)).with_suffix(".answer.json")
    earlier.parent.mkdir(parents=True)
    earlier.write_text(json.dumps({"nonce": "ab" * 16, "answer": "once"}))
    monkeypatch.setattr(module.sys, "stdin", io.StringIO(json.dumps(event)))

    code = module.main([])

    assert (code, capsys.readouterr().out, earlier.exists(), signal.getsignal(signal.SIGTERM)) == (
        0, "", False, signal.SIG_DFL)


def should_print_nothing_and_clean_up_when_no_answer_comes_in_time(run_cli, tmp_path):
    result = hook(run_cli, tmp_path, asking([ADD_DIRECTORY]), wait="0.2")

    assert (result.returncode, result.stdout, left(tmp_path)) == (0, "", ["json"])


@pytest.mark.parametrize("stop", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP], ids=["TERM", "INT", "HUP"])
def should_print_nothing_and_clean_up_when_the_terminal_answers_and_claude_stops_it(tmp_path, stop):
    process = start(tmp_path, asking([]), poll="30")
    waiting_file = waiting(tmp_path)
    time.sleep(0.2)  # past the hook's first look, so the answer below waits for a poll 30 s away
    answer(waiting_file, answer="once")

    process.send_signal(stop)

    assert (finished(process), left(tmp_path)) == ((0, ""), ["json"])


def should_print_nothing_when_the_answer_cannot_be_read(tmp_path):
    process = start(tmp_path, asking([]))
    waiting_file = waiting(tmp_path)

    waiting_file.with_suffix(".answer.json").mkdir()

    assert finished(process) == (0, "")


def ancestors(tmp_path, args, depth):
    """A ps that shows a shell for each ancestor up to depth, and Claude Code with args at depth."""
    calls = tmp_path / "ps-calls"
    return (f'echo "$*" >> "{calls}"; if [ "$(wc -l < "{calls}")" -ge {depth} ]; '
            f'then echo "1 {args}"; else echo "4242 /bin/zsh -l"; fi')


@pytest.mark.parametrize("args,depth", [
    ("claude --resume 4a015f0f", 1),
    ("/home/opencode/.local/share/claude/versions/2.1.332 --continue", 1),
    ("node /usr/local/lib/node_modules/@anthropic-ai/claude-code/cli.js", 1),
    ("/usr/local/bin/claude --permission-mode plan", 5),
], ids=["claude", "versions-binary", "cli-js", "fifth-ancestor"])
def should_wait_for_an_answer_in_a_claude_session_with_a_dialog(tmp_path, args, depth):
    process = start(tmp_path, asking([]), ps=ancestors(tmp_path, args, depth))

    waiting(tmp_path)
    process.terminate()

    assert finished(process) == (0, "")


def should_ask_ps_for_each_ancestor_from_its_parent_up(tmp_path):
    process = start(tmp_path, asking([]), ps=ancestors(tmp_path, "claude", 2))

    waiting(tmp_path)
    process.terminate()
    finished(process)

    assert (tmp_path / "ps-calls").read_text().splitlines() == [
        f"-o ppid=,args= -p {os.getpid()}", "-o ppid=,args= -p 4242"]


@pytest.mark.parametrize("ps", [
    lambda tmp_path: ancestors(tmp_path, "claude -p 'fix the build'", 1),
    lambda tmp_path: ancestors(tmp_path, "claude --print", 2),
    lambda tmp_path: ancestors(tmp_path, "claude --output-format stream-json --verbose", 1),
    lambda tmp_path: ancestors(tmp_path, "node /opt/claude-code/cli.js --input-format stream-json", 1),
    lambda tmp_path: ancestors(tmp_path, "claude --output-format=json", 1),
    lambda tmp_path: ancestors(tmp_path, "claude", 6),
    lambda tmp_path: 'echo "4242 /bin/zsh -l"',
    lambda tmp_path: 'echo "4242 /usr/bin/claude-sync --push"',
    lambda tmp_path: "exit 1",
    lambda tmp_path: "echo garbage",
], ids=["print-short", "print", "output-format", "input-format", "output-format-joined", "sixth-ancestor",
        "no-claude", "claude-lookalike", "ps-fails", "ps-unreadable"])
def should_save_the_request_and_return_at_once_when_no_dialog_can_be_answered(tmp_path, ps):
    process = start(tmp_path, asking([]), ps=ps(tmp_path))

    assert (finished(process), left(tmp_path)) == ((0, ""), ["json"])


def should_remove_a_waiting_mark_and_an_answer_left_over_a_day_and_their_session_folder(run_cli, tmp_path):
    ended = tmp_path / "claude" / "permissions" / "cccccccc-0000-4000-8000-000000000003"
    emptied = tmp_path / "claude" / "permissions" / "dddddddd-0000-4000-8000-000000000004"
    ended.mkdir(parents=True)
    emptied.mkdir()
    two_days_ago = time.time() - 2 * 24 * 60 * 60
    for leftover in (ended / "agent-0123456789abcdef.waiting", ended / "agent-0123456789abcdef.answer.json"):
        leftover.write_text("{}")
        os.utime(leftover, (two_days_ago, two_days_ago))
    for folder_path in (ended, emptied):
        os.utime(folder_path, (two_days_ago, two_days_ago))

    hook(run_cli, tmp_path, permission({"command": "make build"}))

    assert (ended.exists(), emptied.exists(), requests(tmp_path)) == (False, False, [BUILD])


def should_keep_a_fresh_empty_session_folder(run_cli, tmp_path):
    fresh = tmp_path / "claude" / "permissions" / "dddddddd-0000-4000-8000-000000000004"
    fresh.mkdir(parents=True)

    hook(run_cli, tmp_path, permission({"command": "make build"}))

    assert fresh.exists()


def should_refresh_the_waiting_marks_mtime_while_it_waits(tmp_path):
    process = start(tmp_path, asking([]), heartbeat="0.05")
    waiting_file = waiting(tmp_path)
    an_hour_ago = time.time() - 60 * 60
    os.utime(waiting_file, (an_hour_ago, an_hour_ago))

    until(lambda: waiting_file.stat().st_mtime > time.time() - 20)
    answer(waiting_file, answer="once")

    assert finished(process) == (0, decision({"behavior": "allow"}))


def should_keep_waiting_when_the_heartbeat_fails(tmp_path):
    process = start(tmp_path, asking([]), heartbeat="0.05")
    waiting_file = waiting(tmp_path)
    nonce = nonce_of(waiting_file)
    waiting_file.unlink()
    time.sleep(0.3)  # several heartbeats on the missing mark
    still_waiting = process.poll()

    write_answer(waiting_file, json.dumps({"nonce": nonce, "answer": "once"}))

    assert (still_waiting, finished(process)) == (None, (0, decision({"behavior": "allow"})))
