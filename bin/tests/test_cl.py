import argparse
import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from bin.tests.conftest import BIN_DIR

CLAUDE_SESSION_ID = "7f4d8b0f-8a6d-4e20-aade-ca033d3074dd"
OPENCODE_SESSION_ID = "ses_06f4ce24cffeAOOJ6OWziGgkml"
ELSEWHERE = Path("/Users/someone/Desktop")
COMPOSE_LOST_THE_DAEMON = 125


@pytest.fixture
def cl(load_script):
    return load_script("cl")


@pytest.fixture(autouse=True)
def _no_transcript_sync(cl, tmp_path, monkeypatch):
    """Without this every --resume test pays a real reachability probe against the dev box."""
    monkeypatch.setattr(cl, "CLAUDE_SYNC", tmp_path / "nonexistent")


@pytest.fixture(autouse=True)
def _assume_a_host_with_the_project(cl, tmp_path, monkeypatch):
    """Most tests exercise the container path; that needs a Mac with an opencode project present."""
    root = tmp_path / "opencode-root"
    root.mkdir(exist_ok=True)
    monkeypatch.setattr(cl, "OPENCODE_ROOT", root)
    monkeypatch.setattr(cl, "IS_DARWIN", True)


@pytest.fixture(autouse=True)
def session_store(cl, tmp_path, monkeypatch):
    store = tmp_path / "session-store"
    store.mkdir()
    monkeypatch.setattr(cl, "CLAUDE_SESSION_STORE", store)
    return store


@pytest.fixture(autouse=True)
def session_registry_dir(cl, tmp_path, monkeypatch):
    """Keeps records and Claude's process files out of the real home, and the launch out of any real tmux."""
    registry = tmp_path / "registry"
    monkeypatch.setattr(cl, "SESSION_REGISTRY", registry)
    monkeypatch.setattr(cl, "CLAUDE_PROCESSES", tmp_path / "claude-processes")
    monkeypatch.delenv("TMUX", raising=False)
    monkeypatch.delenv("TMUX_PANE", raising=False)
    return registry


class FakeProcess:
    """Stands in for Popen so no test ever starts the real claude."""

    launched: list[list[str]] = []
    returncode = 0
    while_running = staticmethod(lambda: None)

    def __init__(self, command, **_kwargs):
        FakeProcess.launched.append(command)
        self.pid = 4242

    def wait(self):
        FakeProcess.while_running()
        return FakeProcess.returncode


@pytest.fixture
def fake_popen(cl, monkeypatch):
    FakeProcess.launched = []
    FakeProcess.returncode = 0
    FakeProcess.while_running = staticmethod(lambda: None)
    monkeypatch.setattr(cl, "Popen", FakeProcess)
    return FakeProcess


class TestRunInPlace:
    def test_should_exec_a_tool_that_has_no_claude_session(self, cl, monkeypatch):
        execed = {}
        monkeypatch.setattr(cl.shutil, "which", lambda _: "/usr/bin/opencode")
        monkeypatch.setattr(cl.os, "execvp", lambda f, a: execed.update(file=f, argv=a))

        cl.run_in_place("opencode", [], ["--session", "abc"])

        assert execed["file"] == "opencode"
        assert execed["argv"] == ["opencode", "--session", "abc"]

    def test_should_run_claude_and_then_note_a_session_left_without_a_prompt(
        self, cl, monkeypatch, capsys, fake_popen
    ):
        monkeypatch.setattr(cl.shutil, "which", lambda _: "/usr/bin/claude")
        fake_popen.returncode = 3

        with pytest.raises(SystemExit) as exit_info:
            cl.run_in_place("claude", ["--plugin-dir", "/p"], ["--session-id", CLAUDE_SESSION_ID])

        assert fake_popen.launched == [["claude", "--plugin-dir", "/p", "--session-id", CLAUDE_SESSION_ID]]
        assert exit_info.value.code == 3
        assert "nothing to resume" in capsys.readouterr().err

    def test_should_exit_when_the_entrypoint_is_not_installed(self, cl, monkeypatch):
        monkeypatch.setattr(cl.shutil, "which", lambda _: None)
        with pytest.raises(SystemExit) as exit_info:
            cl.run_in_place("claude", [], [])
        assert exit_info.value.code == 1

    def test_should_start_in_the_container_workspace_compose_would_have_used(self, cl, monkeypatch, tmp_path):
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        monkeypatch.setattr(cl, "CONTAINER_WORKSPACE", workspace)
        monkeypatch.setattr(cl.shutil, "which", lambda _: "/usr/bin/opencode-resume")
        monkeypatch.setattr(cl.os, "execvp", lambda _file, _argv: None)
        visited = []
        monkeypatch.setattr(cl.os, "chdir", visited.append)

        cl.run_in_place("opencode-resume", [], [])

        assert visited == [workspace]

    def test_should_stay_put_when_there_is_no_container_workspace(self, cl, monkeypatch, tmp_path):
        monkeypatch.setattr(cl, "CONTAINER_WORKSPACE", tmp_path / "absent")
        monkeypatch.setattr(cl.shutil, "which", lambda _: "/usr/bin/opencode")
        monkeypatch.setattr(cl.os, "execvp", lambda _file, _argv: None)
        visited = []
        monkeypatch.setattr(cl.os, "chdir", visited.append)

        cl.run_in_place("opencode", [], [])

        assert visited == []

    def test_should_run_the_resume_picker_as_a_tracked_child(self, cl, monkeypatch, fake_popen):
        monkeypatch.setattr(cl.shutil, "which", lambda _: "/usr/bin/claude-resume")
        monkeypatch.setattr(cl.os, "execvp", lambda *_: pytest.fail("the picker must not replace cl"))

        with pytest.raises(SystemExit):
            cl.run_in_place("claude-resume", [], ["deploy"])

        assert fake_popen.launched == [["claude-resume", "deploy"]]

    def test_should_hold_a_record_while_claude_runs_and_drop_it_after_a_clean_exit(
        self, cl, monkeypatch, fake_popen, session_registry_dir, tmp_path
    ):
        seen_while_running = []
        monkeypatch.setattr(cl.shutil, "which", lambda _: "/usr/bin/claude")
        fake_popen.while_running = staticmethod(lambda: seen_while_running.extend(session_registry_dir.glob("*.json")))
        record = cl.session_registry.SessionRecord(None, tmp_path, (), None, cl.datetime.now(cl.timezone.utc))

        with pytest.raises(SystemExit):
            cl.run_in_place("claude", [], [], record)

        assert len(seen_while_running) == 1
        assert not list(session_registry_dir.glob("*.json"))


class TestNoteWhenNothingToResume:
    def test_should_say_so_when_the_session_was_left_without_a_prompt(self, cl, capsys):
        cl.note_when_nothing_to_resume("claude", ["--session-id", CLAUDE_SESSION_ID])

        assert f"Session {CLAUDE_SESSION_ID} ended before its first prompt" in capsys.readouterr().err

    def test_should_leave_the_resume_hint_to_claude_when_there_is_a_transcript(self, cl, session_store, capsys):
        (session_store / f"{CLAUDE_SESSION_ID}.jsonl").write_text("{}\n")

        cl.note_when_nothing_to_resume("claude", ["--session-id", CLAUDE_SESSION_ID])

        assert capsys.readouterr().err == ""

    @pytest.mark.parametrize("entrypoint", ["claude-resume", "opencode"])
    def test_should_stay_silent_for_other_tools(self, cl, capsys, entrypoint):
        cl.note_when_nothing_to_resume(entrypoint, ["--session-id", CLAUDE_SESSION_ID])

        assert capsys.readouterr().err == ""


class TestBuildSessionIdArgs:
    def test_should_give_a_new_session_its_own_id(self, cl):
        flag, session_id = cl.build_session_id_args([])

        assert flag == "--session-id"
        assert cl.CLAUDE_SESSION_ID.fullmatch(session_id)

    @pytest.mark.parametrize("claude_args", [
        ["--session-id", CLAUDE_SESSION_ID], [f"--session-id={CLAUDE_SESSION_ID}"], ["--continue"], ["-c"],
    ])
    def test_should_leave_the_choice_to_flags_that_already_pick_a_session(self, cl, claude_args):
        assert cl.build_session_id_args(claude_args) == []


class TestBuildEntrypointInvocation:
    @staticmethod
    def args(**overrides):
        defaults = dict(
            rm=None, convert=False, opencode=False, agy=False, hermes=False, resume=None,
            no_skip=False, skip=False, all_projects=False, paths=[], opt_in=[],
        )
        return argparse.Namespace(**(defaults | overrides))

    @pytest.fixture
    def leonardo_repo(self, cl, tmp_path, monkeypatch):
        projects = tmp_path / "leo-productions"
        repo = projects / "leonardo-saas"
        repo.mkdir(parents=True)
        monkeypatch.setattr(cl, "LEONARDO_PROJECTS", projects)
        return repo

    @staticmethod
    def enabled_plugins(args):
        return json.loads(args[args.index("--settings") + 1])["enabledPlugins"]

    @staticmethod
    def picker_args(entrypoint_args):
        """Everything before the separator - what the picker itself parses."""
        return entrypoint_args[:entrypoint_args.index("--")] if "--" in entrypoint_args else entrypoint_args

    def test_should_default_to_claude(self, cl):
        entrypoint, _plugin_args, _entrypoint_args = cl.build_entrypoint_invocation(self.args(), [], ELSEWHERE)
        assert entrypoint == "claude"

    def test_should_pick_opencode_when_asked(self, cl):
        entrypoint, _plugin_args, _entrypoint_args = cl.build_entrypoint_invocation(self.args(opencode=True), [], ELSEWHERE)
        assert entrypoint == "opencode"

    def test_should_forward_session_and_args_to_opencode_without_port(self, cl):
        _entrypoint, _plugin_args, entrypoint_args = cl.build_entrypoint_invocation(
            self.args(opencode=True, resume=OPENCODE_SESSION_ID), ["--model", "big"], ELSEWHERE)
        assert entrypoint_args == ["--session", OPENCODE_SESSION_ID, "--model", "big"]

    @pytest.mark.parametrize(("claude_args", "expected"), [
        ([], ["deploy"]),
        (["-f", "--", "--model", "big"], ["deploy", "-f", "--", "--model", "big"]),
    ], ids=["alone", "with-forwarded-args"])
    def test_should_pass_search_and_args_through_the_opencode_picker(self, cl, claude_args, expected):
        entrypoint, _plugin_args, entrypoint_args = cl.build_entrypoint_invocation(
            self.args(opencode=True, resume="deploy"), claude_args, ELSEWHERE)
        assert (entrypoint, entrypoint_args) == ("opencode-resume", expected)

    def test_should_open_the_picker_across_every_project_when_all_is_the_only_flag(self, cl):
        entrypoint, _plugin_args, entrypoint_args = cl.build_entrypoint_invocation(self.args(all_projects=True), [], ELSEWHERE)
        assert entrypoint == "claude-resume"
        assert self.picker_args(entrypoint_args) == ["-a"]

    def test_should_scope_the_picker_to_the_current_project_without_all(self, cl):
        _entrypoint, _plugin_args, entrypoint_args = cl.build_entrypoint_invocation(self.args(resume=""), [], ELSEWHERE)
        assert self.picker_args(entrypoint_args) == []

    def test_should_widen_the_removal_picker_when_all_is_given(self, cl):
        entrypoint, _plugin_args, entrypoint_args = cl.build_entrypoint_invocation(self.args(rm="", all_projects=True), [], ELSEWHERE)
        assert entrypoint == "claude-rm"
        assert entrypoint_args == ["-a"]

    def test_should_keep_all_ahead_of_the_forwarded_claude_args(self, cl):
        _entrypoint, _plugin_args, entrypoint_args = cl.build_entrypoint_invocation(
            self.args(resume="oauth", all_projects=True), ["--effort", "high"], ELSEWHERE)
        assert entrypoint_args[:3] == ["oauth", "-a", "--"]

    def test_should_open_a_named_session_directly_even_when_all_is_given(self, cl):
        entrypoint, _plugin_args, _entrypoint_args = cl.build_entrypoint_invocation(
            self.args(resume=CLAUDE_SESSION_ID, all_projects=True), [], ELSEWHERE)
        assert entrypoint == "claude"

    def test_should_enable_the_leonardo_plugins_when_launched_from_a_leonardo_repo(self, cl, leonardo_repo):
        _entrypoint, plugin_args, _entrypoint_args = cl.build_entrypoint_invocation(self.args(), [], leonardo_repo)
        assert self.enabled_plugins(plugin_args) == dict.fromkeys(cl.LEONARDO_ONLY_PLUGINS, True)

    def test_should_forward_the_leonardo_plugins_through_the_resume_picker(self, cl, leonardo_repo):
        _entrypoint, _plugin_args, entrypoint_args = cl.build_entrypoint_invocation(
            self.args(resume=""), [], leonardo_repo)
        forwarded = entrypoint_args[entrypoint_args.index("--") + 1:]
        assert self.enabled_plugins(forwarded) == dict.fromkeys(cl.LEONARDO_ONLY_PLUGINS, True)

    def test_should_judge_by_the_mounted_paths_when_paths_are_given(self, cl, leonardo_repo):
        _entrypoint, plugin_args, _entrypoint_args = cl.build_entrypoint_invocation(
            self.args(paths=[leonardo_repo]), [], ELSEWHERE)
        assert self.enabled_plugins(plugin_args) == dict.fromkeys(cl.LEONARDO_ONLY_PLUGINS, True)

    def test_should_leave_the_leonardo_plugins_off_outside_leonardo(self, cl, leonardo_repo, tmp_path):
        _entrypoint, plugin_args, _entrypoint_args = cl.build_entrypoint_invocation(
            self.args(), [], tmp_path / "Desktop")
        assert "--settings" not in plugin_args

    def test_should_enable_the_synced_claude_ai_skills_when_asked(self, cl):
        _entrypoint, plugin_args, _entrypoint_args = cl.build_entrypoint_invocation(
            self.args(opt_in=["claudeai"]), [], ELSEWHERE)
        assert json.loads(plugin_args[plugin_args.index("--settings") + 1]) == {"syncClaudeAiSkills": True}

    def test_should_share_one_settings_flag_between_the_leonardo_plugins_and_the_asked_sets(self, cl, leonardo_repo):
        _entrypoint, plugin_args, _entrypoint_args = cl.build_entrypoint_invocation(
            self.args(opt_in=["claudeai"]), [], leonardo_repo)
        assert plugin_args.count("--settings") == 1
        assert json.loads(plugin_args[plugin_args.index("--settings") + 1]) == {
            "enabledPlugins": dict.fromkeys(cl.LEONARDO_ONLY_PLUGINS, True), "syncClaudeAiSkills": True,
        }

    def test_should_forward_the_asked_sets_through_the_resume_picker(self, cl):
        _entrypoint, _plugin_args, entrypoint_args = cl.build_entrypoint_invocation(
            self.args(resume="", opt_in=["claudeai"]), [], ELSEWHERE)
        forwarded = entrypoint_args[entrypoint_args.index("--") + 1:]
        assert json.loads(forwarded[forwarded.index("--settings") + 1]) == {"syncClaudeAiSkills": True}

    def test_should_split_comma_separated_sets(self, cl):
        assert cl.parse_opt_in("claudeai,claudeai") == ["claudeai", "claudeai"]

    def test_should_reject_an_unknown_set(self, cl):
        with pytest.raises(argparse.ArgumentTypeError, match="unknown set nope"):
            cl.parse_opt_in("claudeai,nope")

    @pytest.mark.parametrize(("value", "expected"), [
        ("auto", "auto"), (" AUTO ", "auto"), ("100000", "100000"), ("500000", "500000"),
        ("500k", "500000"), ("500K", "500000"), ("0.5m", "500000"), ("1m", "1000000"),
        ("100", "100000"), ("500", "500000"), ("1000", "1000000"),
    ])
    def test_should_accept_an_autocompact_window_claude_accepts(self, cl, value, expected):
        assert cl.parse_autocompact(value) == expected

    @pytest.mark.parametrize("value", ["99999", "99k", "99", "1001", "", "lots", "500kb", "-500000", "5e5"])
    def test_should_reject_an_autocompact_window_below_100k_or_not_a_size(self, cl, value):
        with pytest.raises(argparse.ArgumentTypeError, match="at least 100k tokens"):
            cl.parse_autocompact(value)

    def test_should_hand_claude_the_autocompact_window(self, cl):
        entrypoint, plugin_args, _entrypoint_args = cl.build_entrypoint_invocation(
            self.args(autocompact="500000"), [], ELSEWHERE)
        assert (entrypoint, plugin_args) == ("claude", ["--autocompact", "500000"])

    def test_should_keep_the_autocompact_window_beside_the_session_settings(self, cl, leonardo_repo):
        _entrypoint, plugin_args, _entrypoint_args = cl.build_entrypoint_invocation(
            self.args(autocompact="500000"), [], leonardo_repo)
        assert plugin_args.count("--settings") == 1
        assert plugin_args[-2:] == ["--autocompact", "500000"]

    def test_should_hand_the_autocompact_window_to_a_resumed_session(self, cl):
        entrypoint, plugin_args, entrypoint_args = cl.build_entrypoint_invocation(
            self.args(resume=CLAUDE_SESSION_ID, autocompact="500000"), [], ELSEWHERE)
        assert (entrypoint, plugin_args) == ("claude", ["--autocompact", "500000"])
        assert entrypoint_args[:2] == ["--resume", CLAUDE_SESSION_ID]

    def test_should_forward_the_autocompact_window_through_the_resume_picker(self, cl):
        _entrypoint, _plugin_args, entrypoint_args = cl.build_entrypoint_invocation(
            self.args(resume="", autocompact="auto"), [], ELSEWHERE)
        assert entrypoint_args == ["--", "--autocompact", "auto"]

    def test_should_not_hand_claude_settings_to_opencode(self, cl, leonardo_repo):
        _entrypoint, plugin_args, entrypoint_args = cl.build_entrypoint_invocation(
            self.args(opencode=True, opt_in=["claudeai"]), [], leonardo_repo)
        assert "--settings" not in [*plugin_args, *entrypoint_args]

    def test_should_pick_agy_when_asked(self, cl):
        entrypoint, plugin_args, entrypoint_args = cl.build_entrypoint_invocation(
            self.args(agy=True), [], ELSEWHERE)
        assert (entrypoint, plugin_args, entrypoint_args) == ("agy", [], [])

    def test_should_forward_dangerously_skip_permissions_to_agy(self, cl):
        _entrypoint, _plugin_args, entrypoint_args = cl.build_entrypoint_invocation(
            self.args(agy=True, skip=True), [], ELSEWHERE)
        assert entrypoint_args == ["--dangerously-skip-permissions"]

    def test_should_forward_no_skip_as_mode_accept_edits_to_agy(self, cl):
        _entrypoint, _plugin_args, entrypoint_args = cl.build_entrypoint_invocation(
            self.args(agy=True, no_skip=True), [], ELSEWHERE)
        assert entrypoint_args == ["--mode", "accept-edits"]

    def test_should_open_the_agy_picker_when_resume_names_no_conversation(self, cl):
        entrypoint, plugin_args, entrypoint_args = cl.build_entrypoint_invocation(
            self.args(agy=True, resume=""), [], ELSEWHERE)
        assert (entrypoint, plugin_args, entrypoint_args) == ("agy-resume", [], [])

    def test_should_prefilter_the_agy_picker_with_the_text_resume_was_given(self, cl):
        entrypoint, _plugin_args, entrypoint_args = cl.build_entrypoint_invocation(
            self.args(agy=True, resume="deploy"), [], ELSEWHERE)
        assert (entrypoint, entrypoint_args) == ("agy-resume", ["deploy"])

    def test_should_span_every_project_in_the_agy_picker_when_all_is_set(self, cl):
        entrypoint, _plugin_args, entrypoint_args = cl.build_entrypoint_invocation(
            self.args(agy=True, all_projects=True), [], ELSEWHERE)
        assert (entrypoint, entrypoint_args) == ("agy-resume", ["-a"])

    def test_should_hand_the_permission_flags_to_the_conversation_the_agy_picker_opens(self, cl):
        _entrypoint, _plugin_args, entrypoint_args = cl.build_entrypoint_invocation(
            self.args(agy=True, resume="", skip=True), ["--model", "flash"], ELSEWHERE)
        assert entrypoint_args == ["--", "--dangerously-skip-permissions", "--model", "flash"]

    def test_should_open_the_named_agy_conversation_directly_instead_of_the_picker(self, cl):
        entrypoint, _plugin_args, entrypoint_args = cl.build_entrypoint_invocation(
            self.args(agy=True, resume=CLAUDE_SESSION_ID), [], ELSEWHERE)
        assert (entrypoint, entrypoint_args) == ("agy", ["--conversation", CLAUDE_SESSION_ID])

    def test_should_leave_agy_to_continue_its_latest_conversation_when_it_is_given_the_flag(self, cl):
        entrypoint, _plugin_args, entrypoint_args = cl.build_entrypoint_invocation(
            self.args(agy=True), ["--continue"], ELSEWHERE)
        assert (entrypoint, entrypoint_args) == ("agy", ["--continue"])

    def test_should_not_hand_claude_settings_to_agy(self, cl, leonardo_repo):
        _entrypoint, plugin_args, entrypoint_args = cl.build_entrypoint_invocation(
            self.args(agy=True), [], leonardo_repo)
        assert "--settings" not in [*plugin_args, *entrypoint_args]


class TestIsGitCryptRepo:
    def test_gpg_user_flow_detected_via_dot_git_crypt(self, cl, tmp_path):
        (tmp_path / ".git-crypt").mkdir()
        assert cl._is_git_crypt_repo(tmp_path) is True

    def test_single_user_flow_detected_via_dot_git_git_crypt(self, cl, tmp_path):
        (tmp_path / ".git" / "git-crypt").mkdir(parents=True)
        assert cl._is_git_crypt_repo(tmp_path) is True

    def test_plain_git_repo_not_detected(self, cl, tmp_path):
        (tmp_path / ".git").mkdir()
        assert cl._is_git_crypt_repo(tmp_path) is False

    def test_empty_dir_not_detected(self, cl, tmp_path):
        assert cl._is_git_crypt_repo(tmp_path) is False

    def test_dot_git_crypt_as_file_not_detected(self, cl, tmp_path):
        (tmp_path / ".git-crypt").write_text("not a directory")
        assert cl._is_git_crypt_repo(tmp_path) is False


class TestFindGitCryptRoot:
    def test_returns_same_dir_when_git_crypt_present(self, cl, tmp_path):
        (tmp_path / ".git-crypt").mkdir()
        assert cl._find_git_crypt_root(tmp_path) == tmp_path

    def test_walks_up_to_find_root(self, cl, tmp_path):
        (tmp_path / ".git-crypt").mkdir()
        subdir = tmp_path / "src" / "main" / "deep"
        subdir.mkdir(parents=True)
        assert cl._find_git_crypt_root(subdir) == tmp_path

    def test_returns_none_when_absent(self, cl, tmp_path):
        subdir = tmp_path / "no-crypt"
        subdir.mkdir()
        assert cl._find_git_crypt_root(subdir) is None

    def test_finds_nearest_root(self, cl, tmp_path):
        (tmp_path / ".git-crypt").mkdir()
        inner = tmp_path / "inner"
        inner.mkdir()
        (inner / ".git-crypt").mkdir()
        subdir = inner / "child"
        subdir.mkdir()
        assert cl._find_git_crypt_root(subdir) == inner

    def test_detects_single_user_flow_via_dot_git_git_crypt(self, cl, tmp_path):
        (tmp_path / ".git" / "git-crypt").mkdir(parents=True)
        subdir = tmp_path / "src"
        subdir.mkdir()
        assert cl._find_git_crypt_root(subdir) == tmp_path


class TestFindGitCryptRootsDescending:
    def test_finds_gpg_flow_repo_under_root(self, cl, tmp_path):
        repo = tmp_path / "repo"
        (repo / ".git-crypt").mkdir(parents=True)
        (repo / ".git").mkdir()
        assert cl._find_git_crypt_roots_descending(tmp_path) == [repo]

    def test_finds_single_user_flow_repo_under_root(self, cl, tmp_path):
        repo = tmp_path / "repo"
        (repo / ".git" / "git-crypt").mkdir(parents=True)
        assert cl._find_git_crypt_roots_descending(tmp_path) == [repo]

    def test_ignores_plain_git_repo(self, cl, tmp_path):
        plain = tmp_path / "plain"
        (plain / ".git").mkdir(parents=True)
        assert cl._find_git_crypt_roots_descending(tmp_path) == []

    def test_skips_nonexistent_root(self, cl, tmp_path):
        assert cl._find_git_crypt_roots_descending(tmp_path / "nope") == []

    def test_respects_maxdepth(self, cl, tmp_path):
        deep = tmp_path / "a" / "b" / "c" / "d" / "repo"
        (deep / ".git-crypt").mkdir(parents=True)
        (deep / ".git").mkdir()
        assert cl._find_git_crypt_roots_descending(tmp_path, maxdepth=2) == []

    def test_skips_hidden_and_build_dirs(self, cl, tmp_path):
        for name in (".hidden", "node_modules", "target", "build", "dist", "vendor"):
            repo = tmp_path / name / "repo"
            (repo / ".git-crypt").mkdir(parents=True)
            (repo / ".git").mkdir()
        assert cl._find_git_crypt_roots_descending(tmp_path) == []


class TestLockGitCrypt:
    @pytest.fixture(autouse=True)
    def _mock_which(self, cl):
        with patch.object(cl.shutil, "which", return_value="/usr/bin/git-crypt"):
            yield

    def test_skips_when_no_git_crypt_dir(self, cl, tmp_path):
        with patch.object(cl, "run") as mock_run:
            cl.lock_git_crypt(tmp_path)
        mock_run.assert_not_called()

    def test_locks_when_git_crypt_dir_exists(self, cl, tmp_path):
        (tmp_path / ".git").mkdir()
        (tmp_path / ".git-crypt").mkdir()
        with patch.object(cl, "run") as mock_run:
            mock_run.return_value = type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
            cl.lock_git_crypt(tmp_path)
        lock_calls = [c for c in mock_run.call_args_list if c[0][0][:2] == ["git-crypt", "lock"]]
        assert len(lock_calls) == 1

    def should_say_nothing_when_the_repo_was_already_locked(self, cl, tmp_path, capsys):
        (tmp_path / ".git-crypt").mkdir()
        with patch.object(cl, "run") as mock_run:
            mock_run.return_value = type("R", (), {"returncode": 1, "stdout": "", "stderr": "already locked"})()
            cl.lock_git_crypt(tmp_path)
        assert capsys.readouterr() == ("", "")

    def should_report_a_repo_it_just_locked(self, cl, tmp_path, capsys):
        (tmp_path / ".git-crypt").mkdir()
        with patch.object(cl, "run") as mock_run:
            mock_run.return_value = type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
            cl.lock_git_crypt(tmp_path)
        assert f"git-crypt locked {tmp_path.name}" in capsys.readouterr().err

    def test_locks_at_repo_root_from_subdir(self, cl, tmp_path):
        (tmp_path / ".git-crypt").mkdir()
        subdir = tmp_path / "src" / "main"
        subdir.mkdir(parents=True)
        with patch.object(cl, "run") as mock_run:
            mock_run.return_value = type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
            cl.lock_git_crypt(subdir)
        lock_calls = [c for c in mock_run.call_args_list if c[0][0][:2] == ["git-crypt", "lock"]]
        assert len(lock_calls) == 1
        assert lock_calls[0][1]["cwd"] == tmp_path


    def test_should_normalize_filters_before_locking(self, cl, tmp_path):
        (tmp_path / ".git").mkdir()
        (tmp_path / ".git-crypt").mkdir()
        with patch.object(cl, "_normalize_git_crypt_filters") as mock_normalize, patch.object(cl, "run") as mock_run:
            mock_run.return_value = type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
            cl.lock_git_crypt(tmp_path)
        mock_normalize.assert_called_once_with(tmp_path)


class TestNormalizeGitCryptFilters:
    @pytest.fixture
    def repo(self, tmp_path):
        repo = tmp_path / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", str(repo)], capture_output=True, check=True)
        return repo

    @pytest.fixture
    def local_binary(self, tmp_path):
        binary = tmp_path / "bin" / "git-crypt"
        binary.parent.mkdir()
        binary.write_text("#!/bin/sh\n")
        binary.chmod(0o755)
        return binary

    @staticmethod
    def _set_filter(repo, key, value):
        subprocess.run(["git", "-C", str(repo), "config", key, value], capture_output=True, check=True)

    @staticmethod
    def _filter_value(repo, key):
        result = subprocess.run(["git", "-C", str(repo), "config", "--get", key], capture_output=True, text=True)
        return result.stdout.strip()

    def test_should_repoint_every_filter_when_recorded_binary_is_missing(self, cl, repo, local_binary):
        for key, subcommand in (
            ("filter.git-crypt.smudge", "smudge"),
            ("filter.git-crypt.clean", "clean"),
            ("diff.git-crypt.textconv", "diff"),
        ):
            self._set_filter(repo, key, f'"/nonexistent/git-crypt" {subcommand}')

        with patch.object(cl.shutil, "which", return_value=str(local_binary)):
            cl._normalize_git_crypt_filters(repo)

        assert self._filter_value(repo, "filter.git-crypt.smudge") == f'"{local_binary}" smudge'
        assert self._filter_value(repo, "filter.git-crypt.clean") == f'"{local_binary}" clean'
        assert self._filter_value(repo, "diff.git-crypt.textconv") == f'"{local_binary}" diff'

    def test_should_keep_filter_when_recorded_binary_is_executable(self, cl, repo, local_binary):
        self._set_filter(repo, "filter.git-crypt.clean", '"/bin/sh" clean')

        with patch.object(cl.shutil, "which", return_value=str(local_binary)):
            cl._normalize_git_crypt_filters(repo)

        assert self._filter_value(repo, "filter.git-crypt.clean") == '"/bin/sh" clean'

    def test_should_preserve_key_name_argument(self, cl, repo, local_binary):
        self._set_filter(repo, "filter.git-crypt-work.clean", '"/nonexistent/git-crypt" clean --key-name=work')

        with patch.object(cl.shutil, "which", return_value=str(local_binary)):
            cl._normalize_git_crypt_filters(repo)

        assert self._filter_value(repo, "filter.git-crypt-work.clean") == f'"{local_binary}" clean --key-name=work'

    def test_should_keep_filter_when_git_crypt_is_not_installed(self, cl, repo):
        self._set_filter(repo, "filter.git-crypt.clean", '"/nonexistent/git-crypt" clean')

        with patch.object(cl.shutil, "which", return_value=None):
            cl._normalize_git_crypt_filters(repo)

        assert self._filter_value(repo, "filter.git-crypt.clean") == '"/nonexistent/git-crypt" clean'


class TestLockGitCryptMultiplePaths:
    @pytest.fixture(autouse=True)
    def _mock_which(self, cl):
        with patch.object(cl.shutil, "which", return_value="/usr/bin/git-crypt"):
            yield

    @pytest.fixture(autouse=True)
    def _no_leonardo_commons(self, cl, monkeypatch, tmp_path):
        monkeypatch.setattr(cl, "LEONARDO_COMMONS", tmp_path / "nonexistent")
        monkeypatch.setattr(cl, "LEONARDO_AI", tmp_path / "nonexistent")

    @pytest.fixture
    def mock_cl_run(self, cl, monkeypatch):
        captured = []
        def mock_run(cmd, **kwargs):
            captured.append((cmd, kwargs.get("cwd")))
            return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
        monkeypatch.setattr(cl, "run", mock_run)
        return captured

    def test_no_paths_locks_pwd(self, cl, monkeypatch, mock_cl_run, tmp_path):
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".git-crypt").mkdir()
        monkeypatch.setattr(sys, "argv", ["cl"])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        lock_calls = [c for c in mock_cl_run if c[0][:2] == ["git-crypt", "lock"]]
        assert len(lock_calls) == 1
        assert lock_calls[0][1] == tmp_path

    def test_paths_lock_each_repo(self, cl, monkeypatch, mock_cl_run, tmp_path):
        dir1, dir2 = tmp_path / "dir1", tmp_path / "dir2"
        for d in (dir1, dir2):
            d.mkdir()
            (d / ".git-crypt").mkdir()
        monkeypatch.setattr(sys, "argv", ["cl", "-p", str(dir1), "-p", str(dir2)])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        lock_calls = [c for c in mock_cl_run if c[0][:2] == ["git-crypt", "lock"]]
        locked_dirs = {c[1] for c in lock_calls}
        assert locked_dirs == {dir1, dir2}

    def test_paths_without_git_crypt_skipped(self, cl, monkeypatch, mock_cl_run, tmp_path):
        dir1 = tmp_path / "dir1"
        dir2 = tmp_path / "dir2"
        dir1.mkdir()
        dir2.mkdir()
        (dir1 / ".git-crypt").mkdir()
        monkeypatch.setattr(sys, "argv", ["cl", "-p", str(dir1), "-p", str(dir2)])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        lock_calls = [c for c in mock_cl_run if c[0][:2] == ["git-crypt", "lock"]]
        assert len(lock_calls) == 1
        assert lock_calls[0][1] == dir1

    def test_subdirs_of_same_repo_lock_once(self, cl, monkeypatch, mock_cl_run, tmp_path):
        repo = tmp_path / "repo"
        repo.mkdir()
        (repo / ".git-crypt").mkdir()
        sub1 = repo / "src" / "main"
        sub2 = repo / "src" / "test"
        sub1.mkdir(parents=True)
        sub2.mkdir(parents=True)
        monkeypatch.setattr(sys, "argv", ["cl", "-p", str(sub1), "-p", str(sub2)])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        lock_calls = [c for c in mock_cl_run if c[0][:2] == ["git-crypt", "lock"]]
        assert len(lock_calls) == 1
        assert lock_calls[0][1] == repo

    def test_subdirs_of_different_repos_lock_each(self, cl, monkeypatch, mock_cl_run, tmp_path):
        repo1 = tmp_path / "repo1"
        repo2 = tmp_path / "repo2"
        for r in (repo1, repo2):
            r.mkdir()
            (r / ".git-crypt").mkdir()
        sub1 = repo1 / "src"
        sub2 = repo2 / "src"
        sub1.mkdir()
        sub2.mkdir()
        monkeypatch.setattr(sys, "argv", ["cl", "-p", str(sub1), "-p", str(sub2)])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        lock_calls = [c for c in mock_cl_run if c[0][:2] == ["git-crypt", "lock"]]
        locked_dirs = {c[1] for c in lock_calls}
        assert locked_dirs == {repo1, repo2}


class TestLockGitCryptRoots:
    @pytest.fixture(autouse=True)
    def _mock_which(self, cl):
        with patch.object(cl.shutil, "which", return_value="/usr/bin/git-crypt"):
            yield

    @pytest.fixture
    def mock_cl_run(self, cl, monkeypatch):
        captured = []
        def mock_run(cmd, **kwargs):
            captured.append((cmd, kwargs.get("cwd")))
            return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
        monkeypatch.setattr(cl, "run", mock_run)
        return captured

    def test_empty_targets_locks_nothing(self, cl, mock_cl_run):
        assert cl._lock_git_crypt_roots([]) == set()
        assert mock_cl_run == []

    def test_walk_up_discovers_ancestor_root(self, cl, tmp_path, mock_cl_run):
        repo = tmp_path / "repo"
        (repo / ".git-crypt").mkdir(parents=True)
        sub = repo / "src" / "main"
        sub.mkdir(parents=True)
        assert cl._lock_git_crypt_roots([sub]) == {repo}

    def test_descend_discovers_nested_roots(self, cl, tmp_path, mock_cl_run):
        r1 = tmp_path / "a" / "repo"
        r2 = tmp_path / "b" / "repo"
        for r in (r1, r2):
            (r / ".git-crypt").mkdir(parents=True)
            (r / ".git").mkdir()
        assert cl._lock_git_crypt_roots([tmp_path]) == {r1, r2}

    def test_deduplicates_across_targets(self, cl, tmp_path, mock_cl_run):
        repo = tmp_path / "repo"
        (repo / ".git-crypt").mkdir(parents=True)
        sub1 = repo / "src"
        sub2 = repo / "tests"
        sub1.mkdir()
        sub2.mkdir()
        assert cl._lock_git_crypt_roots([sub1, sub2]) == {repo}
        lock_calls = [c for c in mock_cl_run if c[0][:2] == ["git-crypt", "lock"]]
        assert len(lock_calls) == 1

    def test_single_user_flow_is_locked(self, cl, tmp_path, mock_cl_run):
        repo = tmp_path / "repo"
        (repo / ".git" / "git-crypt").mkdir(parents=True)
        assert cl._lock_git_crypt_roots([repo]) == {repo}
        lock_calls = [c for c in mock_cl_run if c[0][:2] == ["git-crypt", "lock"]]
        assert [c[1] for c in lock_calls] == [repo]


class TestRemoveSubmounts:
    def test_removes_file_within_directory(self, cl, tmp_path):
        directory = tmp_path / "leonardo-commons"
        volume_args = ["-v", f"{directory}/pom.xml:/workspace/code/leonardo-commons/pom.xml"]
        result = cl._remove_submounts(volume_args, directory)
        assert result == []

    def test_removes_nested_file_within_directory(self, cl, tmp_path):
        directory = tmp_path / "leonardo-commons"
        volume_args = [
            "-v", f"{directory}/java-commons/pom.xml:/workspace/code/leonardo-commons/java-commons/pom.xml",
        ]
        result = cl._remove_submounts(volume_args, directory)
        assert result == []

    def test_removes_multiple_subpath_mounts(self, cl, tmp_path):
        directory = tmp_path / "leonardo-commons"
        volume_args = [
            "-v", f"{directory}/pom.xml:/workspace/code/leonardo-commons/pom.xml",
            "-v", f"{directory}/.gitlab-ci.yml:/workspace/code/leonardo-commons/.gitlab-ci.yml",
            "-v", f"{directory}/java-commons/pom.xml:/workspace/code/leonardo-commons/java-commons/pom.xml",
        ]
        result = cl._remove_submounts(volume_args, directory)
        assert result == []

    def test_preserves_mounts_outside_directory(self, cl, tmp_path):
        directory = tmp_path / "leonardo-commons"
        other = tmp_path / "capitalisatorx"
        volume_args = [
            "-v", f"{other}/pom.xml:/workspace/code/capitalisatorx/pom.xml",
            "-v", f"{directory}/pom.xml:/workspace/code/leonardo-commons/pom.xml",
        ]
        result = cl._remove_submounts(volume_args, directory)
        assert result == ["-v", f"{other}/pom.xml:/workspace/code/capitalisatorx/pom.xml"]

    def test_preserves_sibling_directory_with_same_prefix(self, cl, tmp_path):
        directory = tmp_path / "leonardo-commons"
        sibling = tmp_path / "leonardo-commons-fork"
        volume_args = ["-v", f"{sibling}/pom.xml:/workspace/code/leonardo-commons-fork/pom.xml"]
        result = cl._remove_submounts(volume_args, directory)
        assert result == volume_args

    def test_empty_volume_args(self, cl, tmp_path):
        directory = tmp_path / "leonardo-commons"
        assert cl._remove_submounts([], directory) == []


class TestIsPathMounted:
    def test_true_when_path_is_mount_source(self, cl, tmp_path):
        host = tmp_path / "leonardo-commons"
        volume_args = ["-v", f"{host}:/workspace/code/leonardo-commons"]
        assert cl._is_path_mounted(volume_args, host) is True

    def test_false_on_sibling_name_prefix(self, cl, tmp_path):
        host = tmp_path / "leonardo-commons"
        sibling = tmp_path / "leonardo-commons-fork"
        volume_args = ["-v", f"{sibling}:/workspace/code/leonardo-commons-fork"]
        assert cl._is_path_mounted(volume_args, host) is False

    def test_false_when_path_absent(self, cl, tmp_path):
        host = tmp_path / "leonardo-commons"
        assert cl._is_path_mounted([], host) is False

    def test_ignores_container_target_matches(self, cl, tmp_path):
        host = tmp_path / "leonardo-commons"
        other = tmp_path / "other"
        volume_args = ["-v", f"{other}:/workspace/code/leonardo-commons"]
        assert cl._is_path_mounted(volume_args, host) is False


class TestContainerPath:
    def test_path_within_pwd(self, cl, tmp_path):
        pwd = tmp_path / "workspace"
        subdir = pwd / "repo" / "src" / "main"
        subdir.mkdir(parents=True)
        assert cl._container_path(subdir, pwd) == "repo/src/main"

    def test_path_is_pwd_uses_name(self, cl, tmp_path):
        assert cl._container_path(tmp_path, tmp_path) == tmp_path.name

    def test_path_outside_pwd_falls_back_to_name(self, cl, tmp_path):
        outside = tmp_path / "other" / "project"
        outside.mkdir(parents=True)
        pwd = tmp_path / "workspace"
        pwd.mkdir()
        assert cl._container_path(outside, pwd) == "project"


class TestParsePath:
    def test_success(self, cl, tmp_path):
        test_dir = tmp_path / "testdir"
        test_dir.mkdir()
        assert cl.parse_path(str(test_dir)) == test_dir.resolve()

    def test_nonexistent_raises(self, cl, tmp_path):
        with pytest.raises(argparse.ArgumentTypeError):
            cl.parse_path(str(tmp_path / "nonexistent"))

    def test_file_raises(self, cl, tmp_path):
        test_file = tmp_path / "file.txt"
        test_file.write_text("content")
        with pytest.raises(argparse.ArgumentTypeError):
            cl.parse_path(str(test_file))

    def test_resolves_relative(self, cl, tmp_path, monkeypatch):
        test_dir = tmp_path / "testdir"
        test_dir.mkdir()
        monkeypatch.chdir(tmp_path)
        assert cl.parse_path("testdir") == test_dir


class TestValidateFileInPwd:
    @pytest.mark.parametrize("relative_path", ["file.txt", "subdir/file.txt", "."])
    def test_success(self, cl, relative_path, tmp_path):
        pwd = tmp_path / "workspace"
        pwd.mkdir()
        file_path = pwd / relative_path if relative_path != "." else pwd
        if relative_path != ".":
            file_path.parent.mkdir(parents=True, exist_ok=True)
        from pathlib import Path
        assert cl.validate_file_in_pwd(file_path, pwd, relative_path) == Path(relative_path)

    def test_outside_exits(self, cl, tmp_path):
        pwd = tmp_path / "workspace"
        pwd.mkdir()
        with pytest.raises(SystemExit, match="1"):
            cl.validate_file_in_pwd(tmp_path / "outside.txt", pwd, "../outside.txt")


class TestBuildVolumeArgs:
    def test_no_args(self, cl, tmp_path):
        pwd = tmp_path / "workspace"
        pwd.mkdir()
        assert cl.build_volume_args([], [], pwd) == ["-v", f"{pwd}:/workspace/code/{pwd.name}"]

    def test_with_files(self, cl, tmp_path):
        pwd = tmp_path / "workspace"
        pwd.mkdir()
        for name in ("file1.txt", "file2.txt"):
            (pwd / name).write_text("content")
        result = cl.build_volume_args(["file1.txt", "file2.txt"], [], pwd)
        assert result[:2] == ["-v", f"{pwd}:/workspace/code/{pwd.name}"]
        mounts = " ".join(result)
        assert f"{pwd / 'file1.txt'}:/workspace/code/file1.txt" in mounts
        assert f"{pwd / 'file2.txt'}:/workspace/code/file2.txt" in mounts

    @pytest.mark.parametrize("files", [[], ["notes.txt"]], ids=["no-files", "files-only"])
    def should_refuse_the_home_folder_as_the_project(self, cl, monkeypatch, tmp_path, capsys, files):
        monkeypatch.setenv("HOME", str(tmp_path))

        with pytest.raises(SystemExit) as ended:
            cl.build_volume_args(files, [], tmp_path)

        assert ended.value.code == 1
        assert "Refusing to mount home directory" in capsys.readouterr().err

    def should_include_full_pwd_mount_when_files_only(self, cl, tmp_path):
        pwd = tmp_path / "myproject"
        pwd.mkdir()
        (pwd / "pom.xml").write_text("<project/>")
        result = cl.build_volume_args(["pom.xml"], [], pwd)
        assert result[:2] == ["-v", f"{pwd}:/workspace/code/myproject"]

    def should_not_include_full_pwd_mount_when_paths_and_files_combined(self, cl, tmp_path):
        pwd = tmp_path / "myproject"
        pwd.mkdir()
        (pwd / "pom.xml").write_text("<project/>")
        extra = tmp_path / "capitalisator-core"
        extra.mkdir()
        result = cl.build_volume_args(["pom.xml"], [extra], pwd)
        assert f"{pwd}:/workspace/code/myproject" not in " ".join(result)
        assert f"{extra}:/workspace/code/capitalisator-core" in " ".join(result)

    @pytest.mark.parametrize("file_path,expected_container_path", [
        ("subdir/file.txt", "subdir/file.txt"),
        ("./file.txt", "file.txt"),
        ("a/b/c/file.txt", "a/b/c/file.txt"),
    ])
    def test_nested_paths(self, cl, file_path, expected_container_path, tmp_path):
        pwd = tmp_path / "workspace"
        pwd.mkdir()
        full_path = pwd / expected_container_path
        full_path.parent.mkdir(parents=True, exist_ok=True)
        full_path.write_text("content")
        result = cl.build_volume_args([file_path], [], pwd)
        assert result[:2] == ["-v", f"{pwd}:/workspace/code/{pwd.name}"]
        assert f"{pwd / expected_container_path}:/workspace/code/{expected_container_path}" in " ".join(result)

    def test_absolute_path(self, cl, tmp_path):
        pwd = tmp_path / "workspace"
        pwd.mkdir()
        test_file = pwd / "file.txt"
        test_file.write_text("content")
        result = cl.build_volume_args([str(test_file)], [], pwd)
        assert result[:2] == ["-v", f"{pwd}:/workspace/code/{pwd.name}"]
        assert f"{pwd / 'file.txt'}:/workspace/code/file.txt" in " ".join(result)

    def test_nonexistent_file_exits(self, cl, tmp_path):
        pwd = tmp_path / "workspace"
        pwd.mkdir()
        with pytest.raises(SystemExit, match="1"):
            cl.build_volume_args(["missing.txt"], [], pwd)

    def test_outside_pwd_exits(self, cl, tmp_path):
        pwd = tmp_path / "workspace"
        pwd.mkdir()
        (tmp_path / "outside.txt").write_text("content")
        with pytest.raises(SystemExit, match="1"):
            cl.build_volume_args(["../outside.txt"], [], pwd)

    def test_single_path_within_pwd(self, cl, tmp_path):
        path_a = tmp_path / "project_a"
        path_a.mkdir()
        result = cl.build_volume_args([], [path_a], tmp_path)
        assert result == ["-v", f"{path_a}:/workspace/code/project_a"]

    def test_single_path_outside_pwd(self, cl, tmp_path):
        pwd = tmp_path / "workspace"
        pwd.mkdir()
        path_a = tmp_path / "project_a"
        path_a.mkdir()
        result = cl.build_volume_args([], [path_a], pwd)
        assert result == ["-v", f"{path_a}:/workspace/code/{path_a.name}"]

    def test_multiple_paths(self, cl, tmp_path):
        path_a = tmp_path / "project_a"
        path_b = tmp_path / "project_b"
        path_a.mkdir()
        path_b.mkdir()
        result = cl.build_volume_args([], [path_a, path_b], tmp_path)
        assert len(result) == 4
        assert f"{path_a}:/workspace/code/project_a" in result[1]

    def test_mixed_files_and_paths(self, cl, tmp_path):
        pwd = tmp_path / "workspace"
        pwd.mkdir()
        path_a = tmp_path / "project_a"
        path_a.mkdir()
        test_file = pwd / "file.txt"
        test_file.write_text("content")
        result = cl.build_volume_args(["file.txt"], [path_a], pwd)
        assert f"{path_a}:/workspace/code/{path_a.name}" in " ".join(result)
        assert f"{test_file}:/workspace/code/file.txt" in " ".join(result)

    def test_same_leaf_names_preserve_relative_structure(self, cl, tmp_path):
        r1 = tmp_path / "repo1" / "src" / "mac-installer"
        r2 = tmp_path / "repo2" / "src" / "mac-installer"
        r3 = tmp_path / "repo3" / "pkg" / "mac-installer"
        for d in (r1, r2, r3):
            d.mkdir(parents=True)
        result = cl.build_volume_args([], [r1, r2, r3], tmp_path)
        container_paths = [v.split(":")[-1] for v in result if v.startswith("/")]
        assert "/workspace/code/repo1/src/mac-installer" in container_paths
        assert "/workspace/code/repo2/src/mac-installer" in container_paths
        assert "/workspace/code/repo3/pkg/mac-installer" in container_paths


class TestResolveSessionId:
    @pytest.mark.parametrize("value", [None, ""])
    def should_be_empty_when_resume_carries_no_value(self, cl, value):
        assert cl.resolve_session_id(value, opencode=False) == ""

    def should_accept_a_uuid_for_claude(self, cl):
        assert cl.resolve_session_id(CLAUDE_SESSION_ID, opencode=False) == CLAUDE_SESSION_ID

    def should_accept_an_uppercase_uuid_for_claude(self, cl):
        assert cl.resolve_session_id(CLAUDE_SESSION_ID.upper(), opencode=False) == CLAUDE_SESSION_ID.upper()

    def should_accept_a_ses_prefixed_id_for_opencode(self, cl):
        assert cl.resolve_session_id(OPENCODE_SESSION_ID, opencode=True) == OPENCODE_SESSION_ID

    @pytest.mark.parametrize("opencode", [True, False])
    @pytest.mark.parametrize("value", [
        "deploy",
        "fix the deploy",
        "7f4d8b0f",
        "7f4d8b0f-8a6d-4e20-aade-ca033d3074dd-extra",
        "ses_",
        "ses_abc def",
    ])
    def should_be_empty_for_anything_that_is_not_a_session_id(self, cl, value, opencode):
        assert cl.resolve_session_id(value, opencode=opencode) == ""

    def should_not_cross_the_two_id_formats(self, cl):
        assert cl.resolve_session_id(OPENCODE_SESSION_ID, opencode=False) == ""
        assert cl.resolve_session_id(CLAUDE_SESSION_ID, opencode=True) == ""


class TestMain:
    @pytest.fixture(autouse=True)
    def _no_leonardo_commons(self, cl, monkeypatch, tmp_path):
        monkeypatch.setattr(cl, "LEONARDO_COMMONS", tmp_path / "nonexistent")
        monkeypatch.setattr(cl, "LEONARDO_AI", tmp_path / "nonexistent")

    @pytest.fixture
    def mock_cl_run(self, cl, monkeypatch):
        captured = []
        def mock_run(cmd, **kwargs):
            captured.append(cmd)
            return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
        monkeypatch.setattr(cl, "run", mock_run)
        return captured

    @pytest.mark.parametrize(
        ("is_darwin", "project_present"),
        [(False, True), (False, False), (True, False)],
        ids=["linux-with-project", "linux-without-project", "mac-without-project"],
    )
    def test_should_run_in_place_unless_this_is_a_mac_with_the_opencode_project(
        self, cl, monkeypatch, mock_cl_run, tmp_path, is_darwin, project_present
    ):
        in_place = []

        def stop_in_place(*invocation):
            in_place.append(invocation)
            raise SystemExit(0)

        monkeypatch.setattr(cl, "IS_DARWIN", is_darwin)
        if not project_present:
            monkeypatch.setattr(cl, "OPENCODE_ROOT", tmp_path / "absent")
        monkeypatch.setattr(cl, "run_in_place", stop_in_place)
        monkeypatch.setattr(sys, "argv", ["cl"])

        with pytest.raises(SystemExit):
            cl.main()

        assert len(in_place) == 1
        assert not any(command[:2] == ["docker", "compose"] for command in mock_cl_run)

    def test_custom_path_only(self, cl, monkeypatch, mock_cl_run, tmp_path):
        custom_dir = tmp_path / "custom"
        custom_dir.mkdir()
        monkeypatch.setattr(sys, "argv", ["cl", "-p", str(custom_dir)])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        assert f"{custom_dir}:/workspace/code/{custom_dir.name}" in mock_cl_run[-1]

    def test_custom_path_and_files(self, cl, monkeypatch, mock_cl_run, tmp_path):
        custom_dir = tmp_path / "custom"
        custom_dir.mkdir()
        test_file = custom_dir / "file.txt"
        test_file.write_text("content")
        monkeypatch.chdir(custom_dir)
        monkeypatch.setattr(sys, "argv", ["cl", "-p", str(custom_dir), "-f", "file.txt"])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert f"{custom_dir}:/workspace/code/{custom_dir.name}" in cmd
        assert f"{test_file}:/workspace/code/file.txt" in cmd

    def test_nonexistent_path_exits(self, cl, monkeypatch, tmp_path):
        monkeypatch.setattr(sys, "argv", ["cl", "-p", str(tmp_path / "nonexistent")])
        with pytest.raises(SystemExit, match="2"):
            cl.main()

    def test_missing_argument_exits(self, cl, monkeypatch):
        monkeypatch.setattr(sys, "argv", ["cl", "-p"])
        with pytest.raises(SystemExit, match="2"):
            cl.main()

    def test_passthrough_args(self, cl, monkeypatch, mock_cl_run):
        monkeypatch.setattr(sys, "argv", ["cl", "--model", "opus"])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert "--model" in cmd
        assert "opus" in cmd

    def should_leave_permission_mode_to_settings_by_default(self, cl, monkeypatch, mock_cl_run):
        monkeypatch.setattr(sys, "argv", ["cl"])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert "--permission-mode" not in cmd
        assert "--dangerously-skip-permissions" not in cmd

    def should_force_manual_permissions_when_no_skip_given(self, cl, monkeypatch, mock_cl_run):
        monkeypatch.setattr(sys, "argv", ["cl", "--no-skip"])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert cmd.index("--permission-mode") > cmd.index("claude")
        assert cmd[cmd.index("--permission-mode") + 1] == "manual"

    def should_skip_every_permission_prompt_when_skip_given(self, cl, monkeypatch, mock_cl_run):
        monkeypatch.setattr(sys, "argv", ["cl", "--skip"])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert cmd.index("--dangerously-skip-permissions") > cmd.index("claude")
        assert "--permission-mode" not in cmd

    def should_forward_skip_to_the_resume_picker(self, cl, monkeypatch, mock_cl_run):
        monkeypatch.setattr(sys, "argv", ["cl", "-s", "-r"])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert cmd.index("--") < cmd.index("--dangerously-skip-permissions")

    def should_reject_skip_together_with_no_skip(self, cl, monkeypatch):
        monkeypatch.setattr(sys, "argv", ["cl", "--skip", "--no-skip"])
        with pytest.raises(SystemExit, match="2"):
            cl.main()

    @staticmethod
    def docker_options(cmd, entrypoint):
        """The flag and value pairs docker compose run gets before the service name."""
        options = cmd[:cmd.index(entrypoint) - 1]
        return set(zip(options, options[1:]))

    def should_hand_the_convert_export_the_launch_folder_and_its_mac_path(self, cl, monkeypatch, mock_cl_run,
                                                                          tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        monkeypatch.chdir(project)
        monkeypatch.setattr(sys, "argv", ["cl", "--convert"])

        with pytest.raises(SystemExit, match="0"):
            cl.main()

        options = self.docker_options(mock_cl_run[-1], "session-convert")
        assert ("-v", f"{project}:/workspace/convert-output") in options
        assert ("-e", "SESSION_CONVERT_OUTPUT=/workspace/convert-output") in options
        assert ("-e", f"SESSION_CONVERT_HOST_OUTPUT={project}") in options

    def should_mount_no_export_folder_for_anything_but_convert(self, cl, monkeypatch, mock_cl_run, tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        monkeypatch.chdir(project)
        monkeypatch.setattr(sys, "argv", ["cl"])

        with pytest.raises(SystemExit, match="0"):
            cl.main()

        assert not any("convert-output" in arg or "SESSION_CONVERT" in arg for arg in mock_cl_run[-1])

    @pytest.fixture
    def launched_from_home(self, cl, monkeypatch, mock_cl_run, tmp_path):
        home, project = tmp_path / "home", tmp_path / "project"
        home.mkdir()
        project.mkdir()
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setattr(cl, "DESKTOP", home / "Desktop")
        monkeypatch.chdir(home)

        def launch(*desktop_folders, argv=None, exit_code=0):
            for folder in desktop_folders:
                (home / folder).mkdir(parents=True)
            monkeypatch.setattr(sys, "argv", ["cl", *(["--convert", "-p", str(project)] if argv is None else argv)])
            with pytest.raises(SystemExit) as ended:
                cl.main()
            assert ended.value.code == exit_code
            return mock_cl_run[-1] if mock_cl_run else []

        return SimpleNamespace(home=home, launch=launch)

    @pytest.mark.parametrize("desktop_folders", [(), ("Desktop",), ("Desktop", "Desktop/Next")],
                             ids=["no-desktop", "desktop", "desktop-and-next"])
    def should_never_mount_the_home_folder_for_the_convert_export(self, launched_from_home, desktop_folders):
        command = launched_from_home.launch(*desktop_folders)

        assert not any(arg.startswith(f"{launched_from_home.home}:") for arg in command)

    def should_export_to_desktop_next_from_the_home_folder_when_it_exists(self, launched_from_home):
        desktop_next = launched_from_home.home / "Desktop" / "Next"

        command = launched_from_home.launch("Desktop", "Desktop/Next")

        options = self.docker_options(command, "session-convert")
        assert ("-v", f"{desktop_next}:/workspace/convert-output") in options
        assert ("-e", "SESSION_CONVERT_OUTPUT=/workspace/convert-output") in options
        assert ("-e", f"SESSION_CONVERT_HOST_OUTPUT={desktop_next}") in options

    def should_export_to_the_desktop_from_the_home_folder_when_it_has_no_next_folder(self, launched_from_home):
        desktop = launched_from_home.home / "Desktop"

        command = launched_from_home.launch("Desktop")

        options = self.docker_options(command, "session-convert")
        assert ("-v", f"{desktop}:/workspace/convert-output") in options
        assert ("-e", f"SESSION_CONVERT_HOST_OUTPUT={desktop}") in options

    def should_mount_no_export_folder_from_the_home_folder_when_there_is_no_desktop(self, launched_from_home):
        command = launched_from_home.launch()

        assert not any("convert-output" in arg or "SESSION_CONVERT" in arg for arg in command)

    @pytest.mark.parametrize("desktop_folders,exported", [
        (("Desktop", "Desktop/Next"), "Desktop/Next"),
        (("Desktop",), "Desktop"),
    ], ids=["desktop-and-next", "desktop"])
    def should_convert_from_the_home_folder_without_a_project_and_export_to_the_desktop(
        self, launched_from_home, desktop_folders, exported
    ):
        home, output = launched_from_home.home, launched_from_home.home / exported

        command = launched_from_home.launch(*desktop_folders, argv=["--convert"])

        options = self.docker_options(command, "session-convert")
        assert ("-v", f"{output}:/workspace/convert-output") in options
        assert ("-e", "SESSION_CONVERT_OUTPUT=/workspace/convert-output") in options
        assert ("-e", f"SESSION_CONVERT_HOST_OUTPUT={output}") in options
        assert not any(arg.startswith(f"{home}:") for arg in command)
        assert not any(arg.endswith(f":/workspace/code/{home.name}") for arg in command)

    def should_still_refuse_a_plain_convert_from_the_home_folder_when_there_is_no_desktop(
        self, launched_from_home, capsys
    ):
        launched_from_home.launch(argv=["--convert"], exit_code=1)

        assert "Refusing to mount home directory" in capsys.readouterr().err

    def should_still_refuse_a_plain_launch_from_the_home_folder_even_with_a_desktop(
        self, launched_from_home, capsys
    ):
        launched_from_home.launch("Desktop", "Desktop/Next", argv=[], exit_code=1)

        assert "Refusing to mount home directory" in capsys.readouterr().err

    def should_lock_no_git_crypt_repository_when_it_refuses_the_home_folder(
        self, cl, launched_from_home, mock_cl_run
    ):
        for marker in (".git", ".git-crypt"):
            (launched_from_home.home / "secrets" / marker).mkdir(parents=True)

        with patch.object(cl.shutil, "which", return_value="/usr/bin/git-crypt"):
            launched_from_home.launch(argv=[], exit_code=1)

        assert ["git-crypt", "lock"] not in [command[:2] for command in mock_cl_run]

    def should_lock_no_repository_below_the_home_folder_for_a_plain_convert(self, launched_from_home, mock_cl_run):
        repository = launched_from_home.home / "notes"
        (repository / ".git").mkdir(parents=True)
        (repository / ".git-crypt").mkdir()

        launched_from_home.launch("Desktop", argv=["--convert"])

        assert ["git-crypt", "lock"] not in mock_cl_run

    def should_keep_the_launch_folder_for_the_export_outside_the_home_folder_even_with_a_desktop(
        self, cl, monkeypatch, mock_cl_run, tmp_path
    ):
        home, project = tmp_path / "home", tmp_path / "project"
        (home / "Desktop" / "Next").mkdir(parents=True)
        project.mkdir()
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setattr(cl, "DESKTOP", home / "Desktop")
        monkeypatch.chdir(project)
        monkeypatch.setattr(sys, "argv", ["cl", "--convert"])

        with pytest.raises(SystemExit, match="0"):
            cl.main()

        options = self.docker_options(mock_cl_run[-1], "session-convert")
        assert ("-v", f"{project}:/workspace/convert-output") in options
        assert ("-e", f"SESSION_CONVERT_HOST_OUTPUT={project}") in options

    def test_files_outside_cwd_exits(self, cl, monkeypatch, tmp_path):
        pwd = tmp_path / "pwd"
        pwd.mkdir()
        (tmp_path / "outside.txt").write_text("content")
        monkeypatch.chdir(pwd)
        monkeypatch.setattr(sys, "argv", ["cl", "-p", str(tmp_path / "custom"), "-f", "../outside.txt"])
        # -p with nonexistent dir fails at argparse
        with pytest.raises(SystemExit):
            cl.main()

    def test_multiple_paths(self, cl, monkeypatch, mock_cl_run, tmp_path):
        dir1, dir2 = tmp_path / "dir1", tmp_path / "dir2"
        dir1.mkdir()
        dir2.mkdir()
        monkeypatch.setattr(sys, "argv", ["cl", "-p", str(dir1), "-p", str(dir2)])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert f"{dir1}:/workspace/code/dir1" in cmd
        assert f"{dir2}:/workspace/code/dir2" in cmd

    def should_mount_full_pwd_when_files_only(self, cl, monkeypatch, mock_cl_run, tmp_path):
        pwd = tmp_path / "myproject"
        pwd.mkdir()
        (pwd / "pom.xml").write_text("<project/>")
        monkeypatch.chdir(pwd)
        monkeypatch.setattr(sys, "argv", ["cl", "-f", "pom.xml"])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert f"{pwd}:/workspace/code/myproject" in cmd

    def should_hand_a_prompt_after_a_file_to_claude(self, cl, monkeypatch, mock_cl_run, tmp_path):
        pwd = tmp_path / "myproject"
        pwd.mkdir()
        (pwd / "pom.xml").write_text("<project/>")
        monkeypatch.chdir(pwd)
        monkeypatch.setattr(sys, "argv", ["cl", "-f", "pom.xml", "fix the build"])

        with pytest.raises(SystemExit, match="0"):
            cl.main()

        assert mock_cl_run[-1][-1] == "fix the build"

    def should_pull_transcripts_before_the_picker_that_all_opens(self, cl, monkeypatch, mock_cl_run):
        resuming = []
        monkeypatch.setattr(cl, "sync_transcripts", resuming.append)
        monkeypatch.setattr(sys, "argv", ["cl", "-a"])

        with pytest.raises(SystemExit, match="0"):
            cl.main()

        assert resuming == [True]

    def should_launch_claude_without_effort_or_a_question_when_no_prompt_is_given(self, cl, monkeypatch, mock_cl_run):
        monkeypatch.setattr(sys, "argv", ["cl"])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert "--effort" not in cmd
        assert "claude" in cmd and "claude-route" not in cmd

    def should_route_by_the_prompt_when_one_is_given(self, cl, monkeypatch, mock_cl_run):
        monkeypatch.setattr(sys, "argv", ["cl", "fix the flaky test"])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert "claude-route" in cmd
        assert cmd[-1] == "fix the flaky test"

    @pytest.mark.parametrize("flag", ["-r", "--resume"])
    def should_open_the_given_session_directly_instead_of_the_picker(self, cl, monkeypatch, mock_cl_run, flag):
        monkeypatch.setattr(sys, "argv", ["cl", flag, CLAUDE_SESSION_ID])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert "claude-resume" not in cmd
        assert cmd[cmd.index("--resume") + 1] == CLAUDE_SESSION_ID
        assert cmd.index("--resume") > cmd.index("claude")

    def should_forward_claude_args_after_the_resumed_session_id(self, cl, monkeypatch, mock_cl_run):
        monkeypatch.setattr(sys, "argv", ["cl", "-r", CLAUDE_SESSION_ID, "--model", "opus"])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert cmd[cmd.index("--resume") + 1] == CLAUDE_SESSION_ID
        assert cmd[cmd.index("--model") + 1] == "opus"

    def should_still_open_the_picker_when_resume_is_followed_by_a_flag(self, cl, monkeypatch, mock_cl_run):
        monkeypatch.setattr(sys, "argv", ["cl", "-r", "--model", "opus"])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert "claude-resume" in cmd
        assert "--resume" not in cmd
        assert cmd.index("--") < cmd.index("--model")

    def should_prefilter_the_picker_when_resume_gets_free_text(self, cl, monkeypatch, mock_cl_run):
        monkeypatch.setattr(sys, "argv", ["cl", "-r", "deploy", "--model", "opus"])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert "--resume" not in cmd
        assert cmd[cmd.index("claude-resume") + 1] == "deploy"
        assert cmd.index("deploy") < cmd.index("--") < cmd.index("--model")

    def should_keep_a_multi_word_search_as_one_picker_query(self, cl, monkeypatch, mock_cl_run):
        monkeypatch.setattr(sys, "argv", ["cl", "-r", "fix the deploy"])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert cmd[cmd.index("claude-resume") + 1] == "fix the deploy"

    def should_prefilter_the_opencode_picker_when_resume_gets_free_text(self, cl, monkeypatch, mock_cl_run):
        monkeypatch.setattr(sys, "argv", ["cl", "-o", "-r", "deploy"])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert "--session" not in cmd
        assert cmd[cmd.index("opencode-resume") + 1] == "deploy"

    def should_treat_an_opencode_id_as_a_search_when_resuming_claude(self, cl, monkeypatch, mock_cl_run):
        monkeypatch.setattr(sys, "argv", ["cl", "-r", OPENCODE_SESSION_ID])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert "--resume" not in cmd
        assert cmd[cmd.index("claude-resume") + 1] == OPENCODE_SESSION_ID

    def should_treat_a_uuid_as_a_search_when_resuming_opencode(self, cl, monkeypatch, mock_cl_run):
        monkeypatch.setattr(sys, "argv", ["cl", "-o", "-r", CLAUDE_SESSION_ID])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert "--session" not in cmd
        assert cmd[cmd.index("opencode-resume") + 1] == CLAUDE_SESSION_ID

    def should_open_the_given_opencode_session_directly(self, cl, monkeypatch, mock_cl_run):
        monkeypatch.setattr(sys, "argv", ["cl", "-o", "-r", OPENCODE_SESSION_ID])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert "opencode-resume" not in cmd
        assert cmd[cmd.index("--session") + 1] == OPENCODE_SESSION_ID

    def should_open_the_opencode_picker_when_resume_has_no_session_id(self, cl, monkeypatch, mock_cl_run):
        monkeypatch.setattr(sys, "argv", ["cl", "-o", "-r"])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert "opencode-resume" in cmd
        assert "--session" not in cmd

    def should_launch_a_fresh_session_when_resume_is_absent(self, cl, monkeypatch, mock_cl_run):
        monkeypatch.setattr(sys, "argv", ["cl"])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert "--resume" not in cmd
        assert "claude-resume" not in cmd

    @pytest.mark.parametrize("flag", ["-a", "--all"])
    def should_open_the_picker_across_all_projects_when_all_is_the_only_flag(self, cl, monkeypatch, mock_cl_run, flag):
        monkeypatch.setattr(sys, "argv", ["cl", flag])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert cmd[cmd.index("claude-resume") + 1] == "-a"

    def should_reject_all_for_opencode_because_its_sessions_share_one_store(self, cl, monkeypatch, mock_cl_run, capsys):
        monkeypatch.setattr(sys, "argv", ["cl", "-o", "-a"])
        with pytest.raises(SystemExit) as exit_info:
            cl.main()
        assert exit_info.value.code == 2
        assert "--all" in capsys.readouterr().err

    @pytest.mark.parametrize("argv", [["-g", "-r"], ["-g", "-r", "deploy"], ["-g", "--resume"]])
    def should_open_the_agy_picker_when_resume_names_no_conversation(self, cl, monkeypatch, mock_cl_run, argv):
        monkeypatch.setattr(sys, "argv", ["cl", *argv])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert "agy-resume" in cmd
        assert "--conversation" not in cmd

    def should_open_the_agy_picker_across_all_projects_when_all_is_the_only_flag(self, cl, monkeypatch, mock_cl_run):
        monkeypatch.setattr(sys, "argv", ["cl", "-g", "-a"])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert cmd[cmd.index("agy-resume") + 1] == "-a"

    def should_open_the_given_agy_conversation_without_asking_whether_it_moved(self, cl, monkeypatch, mock_cl_run):
        monkeypatch.setattr(cl.session_move, "read_lease", lambda _session: pytest.fail("agy conversations never move"))
        monkeypatch.setattr(sys, "argv", ["cl", "-g", "-r", CLAUDE_SESSION_ID])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert cmd[cmd.index("--conversation") + 1] == CLAUDE_SESSION_ID
        assert cmd.index("--conversation") > cmd.index("agy")

    @pytest.mark.parametrize("argv", [["-g", "--rm"], ["-g", "--convert"]])
    def should_reject_session_removal_and_conversion_for_agy_because_they_know_only_claude_and_opencode(
        self, cl, monkeypatch, mock_cl_run, capsys, argv,
    ):
        monkeypatch.setattr(sys, "argv", ["cl", *argv])
        with pytest.raises(SystemExit) as exit_info:
            cl.main()
        assert exit_info.value.code == 2
        assert "agy" in capsys.readouterr().err

    def should_reject_opencode_and_agy_combined(self, cl, monkeypatch, mock_cl_run, capsys):
        monkeypatch.setattr(sys, "argv", ["cl", "-o", "-g"])
        with pytest.raises(SystemExit) as exit_info:
            cl.main()
        assert exit_info.value.code == 2
        assert "mutually exclusive" in capsys.readouterr().err

    def should_start_claude_with_the_autocompact_window_instead_of_routing_it_as_a_prompt(
        self, cl, monkeypatch, mock_cl_run,
    ):
        monkeypatch.setattr(sys, "argv", ["cl", "--autocompact", "500k"])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert "claude-route" not in cmd
        assert cmd[cmd.index("--autocompact") + 1] == "500000"

    def should_keep_the_opening_prompt_last_after_the_autocompact_window(self, cl, monkeypatch, mock_cl_run):
        monkeypatch.setattr(sys, "argv", ["cl", "--autocompact", "500k", "fix the build"])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert cmd[cmd.index("--autocompact") + 1] == "500000"
        assert cmd[-1] == "fix the build"

    def should_resume_a_named_session_with_the_autocompact_window(self, cl, monkeypatch, mock_cl_run):
        monkeypatch.setattr(sys, "argv", ["cl", "-r", CLAUDE_SESSION_ID, "--autocompact", "500k"])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert cmd[cmd.index("--resume") + 1] == CLAUDE_SESSION_ID
        assert cmd[cmd.index("--autocompact") + 1] == "500000"

    def should_refuse_an_autocompact_window_claude_would_reject_before_running_anything(
        self, cl, monkeypatch, mock_cl_run, capsys,
    ):
        monkeypatch.setattr(sys, "argv", ["cl", "--autocompact", "50k"])
        with pytest.raises(SystemExit) as exit_info:
            cl.main()
        assert exit_info.value.code == 2
        assert "at least 100k tokens" in capsys.readouterr().err
        assert mock_cl_run == []

    @pytest.mark.parametrize("agent", ["-o", "-g", "-m"])
    def should_refuse_the_autocompact_window_for_agents_other_than_claude(
        self, cl, monkeypatch, mock_cl_run, capsys, agent,
    ):
        monkeypatch.setattr(sys, "argv", ["cl", agent, "--autocompact", "500k"])
        with pytest.raises(SystemExit) as exit_info:
            cl.main()
        assert exit_info.value.code == 2
        assert "opencode, agy and hermes take none" in capsys.readouterr().err
        assert mock_cl_run == []

    @pytest.mark.parametrize("explicit", [["--effort", "high"], ["--effort=high"]])
    def should_keep_an_explicit_effort_instead_of_injecting_the_default(self, cl, monkeypatch, mock_cl_run, explicit):
        monkeypatch.setattr(sys, "argv", ["cl", *explicit])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        assert mock_cl_run[-1][-len(explicit):] == explicit

    def should_not_pass_effort_to_opencode(self, cl, monkeypatch, mock_cl_run):
        monkeypatch.setattr(sys, "argv", ["cl", "-o"])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        assert "--effort" not in mock_cl_run[-1]

    def should_not_mount_full_pwd_when_files_and_explicit_paths_combined(self, cl, monkeypatch, mock_cl_run, tmp_path):
        pwd = tmp_path / "myproject"
        pwd.mkdir()
        (pwd / "pom.xml").write_text("<project/>")
        monkeypatch.chdir(pwd)
        cap_core = tmp_path / "capitalisator-core"
        cap_core.mkdir()
        monkeypatch.setattr(sys, "argv", ["cl", "-f", "pom.xml", "-p", str(cap_core)])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert f"{pwd}:/workspace/code/myproject" not in cmd
        assert f"{cap_core}:/workspace/code/capitalisator-core" in cmd


class TestLeonardoCommonsAutoMount:
    @pytest.fixture(autouse=True)
    def _mock_which(self, cl):
        with patch.object(cl.shutil, "which", return_value="/usr/bin/git-crypt"):
            yield

    @pytest.fixture
    def mock_cl_run(self, cl, monkeypatch):
        captured = []
        def mock_run(cmd, **kwargs):
            captured.append(cmd)
            return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
        monkeypatch.setattr(cl, "run", mock_run)
        return captured

    def test_sibling_name_does_not_suppress_auto_mount(self, cl, monkeypatch, mock_cl_run, tmp_path):
        leonardo_commons = tmp_path / "leonardo-commons"
        leonardo_commons.mkdir()
        sibling = tmp_path / "leonardo-commons-fork"
        sibling.mkdir()
        monkeypatch.setattr(cl, "LEONARDO_COMMONS", leonardo_commons)
        monkeypatch.setattr(sys, "argv", ["cl", "-p", str(sibling)])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert f"{leonardo_commons}:/workspace/code/leonardo-commons" in cmd

    def should_remain_fully_mounted_when_files_only(self, cl, monkeypatch, mock_cl_run, tmp_path):
        leonardo_commons = tmp_path / "leonardo-commons"
        leonardo_commons.mkdir()
        monkeypatch.setattr(cl, "LEONARDO_COMMONS", leonardo_commons)
        pwd = tmp_path / "myproject"
        pwd.mkdir()
        (pwd / "pom.xml").write_text("<project/>")
        monkeypatch.chdir(pwd)
        monkeypatch.setattr(sys, "argv", ["cl", "-f", "pom.xml"])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert f"{leonardo_commons}:/workspace/code/leonardo-commons" in cmd

    def should_remain_fully_mounted_when_files_and_paths_combined(self, cl, monkeypatch, mock_cl_run, tmp_path):
        leonardo_commons = tmp_path / "leonardo-commons"
        leonardo_commons.mkdir()
        monkeypatch.setattr(cl, "LEONARDO_COMMONS", leonardo_commons)
        pwd = tmp_path / "myproject"
        pwd.mkdir()
        (pwd / "pom.xml").write_text("<project/>")
        monkeypatch.chdir(pwd)
        cap_core = tmp_path / "capitalisator-core"
        cap_core.mkdir()
        monkeypatch.setattr(sys, "argv", ["cl", "-f", "pom.xml", "-p", str(cap_core)])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert f"{leonardo_commons}:/workspace/code/leonardo-commons" in cmd

    def should_mount_commons_even_when_already_locked_by_parent_scan(self, cl, monkeypatch, mock_cl_run, tmp_path):
        # Reproduces the bug where running from a parent of leonardo-commons causes
        # _lock_git_crypt_roots to add it to locked_roots, which then skipped the mount entirely.
        parent = tmp_path / "leo-productions"
        parent.mkdir()
        leonardo_commons = parent / "leonardo-commons"
        leonardo_commons.mkdir()
        (leonardo_commons / ".git-crypt").mkdir()
        monkeypatch.setattr(cl, "LEONARDO_COMMONS", leonardo_commons)
        monkeypatch.chdir(parent)
        monkeypatch.setattr(sys, "argv", ["cl"])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert f"{leonardo_commons}:/workspace/code/leonardo-commons" in cmd

    def should_strip_commons_file_submounts_before_directory_mount(self, cl, monkeypatch, mock_cl_run, tmp_path):
        leonardo_commons = tmp_path / "leonardo-commons"
        leonardo_commons.mkdir()
        (leonardo_commons / "pom.xml").write_text("<project/>")
        (leonardo_commons / ".gitlab-ci.yml").write_text("stages: []")
        monkeypatch.setattr(cl, "LEONARDO_COMMONS", leonardo_commons)
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(sys, "argv", ["cl", "-f", "leonardo-commons/pom.xml", "-f", "leonardo-commons/.gitlab-ci.yml"])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        full_mount = f"{leonardo_commons}:/workspace/code/leonardo-commons"
        assert full_mount in cmd
        individual_pom = f"{leonardo_commons}/pom.xml:"
        assert not any(arg.startswith(individual_pom) for arg in cmd)

    def test_explicit_leonardo_commons_path_is_not_double_mounted(self, cl, monkeypatch, mock_cl_run, tmp_path):
        leonardo_commons = tmp_path / "leonardo-commons"
        leonardo_commons.mkdir()
        monkeypatch.setattr(cl, "LEONARDO_COMMONS", leonardo_commons)
        monkeypatch.setattr(sys, "argv", ["cl", "-p", str(leonardo_commons)])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        mount_spec = f"{leonardo_commons}:/workspace/code/leonardo-commons"
        assert cmd.count(mount_spec) == 1


class TestLeonardoAiAutoMount:
    @pytest.fixture(autouse=True)
    def _mock_which(self, cl):
        with patch.object(cl.shutil, "which", return_value="/usr/bin/git-crypt"):
            yield

    @pytest.fixture(autouse=True)
    def _no_leonardo_commons(self, cl, monkeypatch, tmp_path):
        monkeypatch.setattr(cl, "LEONARDO_COMMONS", tmp_path / "nonexistent")

    @pytest.fixture
    def mock_cl_run(self, cl, monkeypatch):
        captured = []
        def mock_run(cmd, **kwargs):
            captured.append(cmd)
            return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
        monkeypatch.setattr(cl, "run", mock_run)
        return captured

    @pytest.fixture
    def leonardo_ai(self, cl, monkeypatch, tmp_path):
        directory = tmp_path / "leonardo-ai"
        directory.mkdir()
        monkeypatch.setattr(cl, "LEONARDO_AI", directory)
        return directory

    def should_mount_leonardo_ai_when_running_from_an_unrelated_project(
        self, cl, monkeypatch, mock_cl_run, tmp_path, leonardo_ai,
    ):
        pwd = tmp_path / "myproject"
        pwd.mkdir()
        monkeypatch.chdir(pwd)
        monkeypatch.setattr(sys, "argv", ["cl"])

        with pytest.raises(SystemExit, match="0"):
            cl.main()

        assert f"{leonardo_ai}:/workspace/code/leonardo-ai" in mock_cl_run[-1]

    def should_not_double_mount_when_leonardo_ai_passed_explicitly(
        self, cl, monkeypatch, mock_cl_run, leonardo_ai,
    ):
        monkeypatch.setattr(sys, "argv", ["cl", "-p", str(leonardo_ai)])

        with pytest.raises(SystemExit, match="0"):
            cl.main()

        mount_spec = f"{leonardo_ai}:/workspace/code/leonardo-ai"
        assert mock_cl_run[-1].count(mount_spec) == 1

    def should_mount_leonardo_ai_even_when_already_locked_by_parent_scan(
        self, cl, monkeypatch, mock_cl_run, tmp_path,
    ):
        parent = tmp_path / "leo-productions"
        parent.mkdir()
        leonardo_ai = parent / "leonardo-ai"
        leonardo_ai.mkdir()
        (leonardo_ai / ".git-crypt").mkdir()
        monkeypatch.setattr(cl, "LEONARDO_AI", leonardo_ai)
        monkeypatch.chdir(parent)
        monkeypatch.setattr(sys, "argv", ["cl"])

        with pytest.raises(SystemExit, match="0"):
            cl.main()

        assert f"{leonardo_ai}:/workspace/code/leonardo-ai" in mock_cl_run[-1]

    def should_not_mount_leonardo_ai_when_directory_is_absent(
        self, cl, monkeypatch, mock_cl_run, tmp_path,
    ):
        monkeypatch.setattr(cl, "LEONARDO_AI", tmp_path / "nonexistent")
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(sys, "argv", ["cl"])

        with pytest.raises(SystemExit, match="0"):
            cl.main()

        assert not any("leonardo-ai" in arg for arg in mock_cl_run[-1])


class TestHomeFolderAutoMount:
    @pytest.fixture(autouse=True)
    def _no_leonardo_repos(self, cl, monkeypatch, tmp_path):
        monkeypatch.setattr(cl, "LEONARDO_COMMONS", tmp_path / "nonexistent")
        monkeypatch.setattr(cl, "LEONARDO_AI", tmp_path / "nonexistent")

    @pytest.fixture
    def mock_cl_run(self, cl, monkeypatch):
        captured = []
        def mock_run(cmd, **kwargs):
            captured.append(cmd)
            return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
        monkeypatch.setattr(cl, "run", mock_run)
        return captured

    @pytest.mark.parametrize("constant,folder", [("DESKTOP", "Desktop"), ("DOWNLOADS", "Downloads")])
    def should_mount_the_home_folder_whatever_the_project(
        self, cl, monkeypatch, mock_cl_run, tmp_path, constant, folder,
    ):
        home_folder = tmp_path / folder
        home_folder.mkdir()
        monkeypatch.setattr(cl, constant, home_folder)
        pwd = tmp_path / "myproject"
        pwd.mkdir()
        monkeypatch.chdir(pwd)
        monkeypatch.setattr(sys, "argv", ["cl"])

        with pytest.raises(SystemExit, match="0"):
            cl.main()

        assert f"{home_folder}:/workspace/code/{folder}" in mock_cl_run[-1]


class TestDeniedMountRetry:
    DAEMON_ERROR = (
        "Error response from daemon: error while creating mount source path "
        "'/host_mnt/Users/emanuelemazzotta/Downloads': mkdir "
        "/host_mnt/Users/emanuelemazzotta/Downloads: operation not permitted\n"
    )

    def should_name_the_auto_mount_docker_refused(self, cl):
        downloads = Path("/Users/emanuelemazzotta/Downloads")

        assert cl._denied_mount(self.DAEMON_ERROR, [downloads]) == downloads

    def should_ignore_a_refusal_for_a_mount_the_user_asked_for(self, cl, tmp_path):
        assert cl._denied_mount(self.DAEMON_ERROR, [tmp_path / "Downloads"]) is None

    def should_ignore_stderr_without_a_mount_refusal(self, cl):
        assert cl._denied_mount("claude exited with 1\n", [Path("/Users/me/Downloads")]) is None

    def should_drop_only_the_refused_mount(self, cl):
        args = ["-v", "/a:/workspace/code/a", "-v", "/b:/workspace/code/b"]

        assert cl._drop_mount(args, Path("/a")) == ["-v", "/b:/workspace/code/b"]

    def should_restart_the_session_without_the_refused_folder(self, cl, monkeypatch, tmp_path):
        downloads = tmp_path / "Downloads"
        downloads.mkdir()
        monkeypatch.setattr(cl, "DOWNLOADS", downloads)
        for absent in ("LEONARDO_COMMONS", "LEONARDO_AI", "KEYGUARD", "DESKTOP"):
            monkeypatch.setattr(cl, absent, tmp_path / "nonexistent")
        attempts = []
        removed = []
        monkeypatch.setattr(cl, "_remove_container", removed.append)
        results = [(1, self.DAEMON_ERROR.replace("/Users/emanuelemazzotta/Downloads", str(downloads))), (0, "")]

        def fake_run(command, optional_paths):
            attempts.append(command)
            return results[len(attempts) - 1]

        monkeypatch.setattr(cl, "_run_capturing_stderr", fake_run)
        pwd = tmp_path / "myproject"
        pwd.mkdir()
        monkeypatch.chdir(pwd)
        monkeypatch.setattr(sys, "argv", ["cl"])

        with pytest.raises(SystemExit, match="0"):
            cl.main()

        assert f"{downloads}:/workspace/code/Downloads" in attempts[0]
        assert not any(str(downloads) in arg for arg in attempts[1])
        assert removed == [attempts[0][attempts[0].index("--name") + 1]]

    def should_restart_without_each_refused_folder_in_turn(self, cl, monkeypatch, tmp_path):
        refused = {"DESKTOP": tmp_path / "Desktop", "DOWNLOADS": tmp_path / "Downloads"}
        for constant, folder in refused.items():
            folder.mkdir()
            monkeypatch.setattr(cl, constant, folder)
        for absent in ("LEONARDO_COMMONS", "LEONARDO_AI", "KEYGUARD"):
            monkeypatch.setattr(cl, absent, tmp_path / "nonexistent")
        monkeypatch.setattr(cl, "_remove_container", lambda _name: None)
        refusals = [self.DAEMON_ERROR.replace("/Users/emanuelemazzotta/Downloads", str(f)) for f in refused.values()]
        results = [(1, refusal) for refusal in refusals] + [(0, "")]
        attempts = []

        def fake_run(command, optional_paths):
            attempts.append(command)
            return results[len(attempts) - 1]

        monkeypatch.setattr(cl, "_run_capturing_stderr", fake_run)
        pwd = tmp_path / "myproject"
        pwd.mkdir()
        monkeypatch.chdir(pwd)
        monkeypatch.setattr(sys, "argv", ["cl"])

        with pytest.raises(SystemExit, match="0"):
            cl.main()

        assert len(attempts) == len(refused) + 1
        assert not any(str(folder) in arg for folder in refused.values() for arg in attempts[-1])

    def should_relay_stderr_while_capturing_it(self, cl, capfd):
        returncode, captured = cl._run_capturing_stderr(["sh", "-c", "echo boom >&2; exit 7"], [])

        assert returncode == 7
        assert "boom" in captured
        assert "boom" in capfd.readouterr().err

    def should_hide_compose_chatter_but_keep_it_in_the_capture(self, cl, capfd):
        chatter = "echo 'Container opencode-1 Created' >&2; echo boom >&2"

        _, captured = cl._run_capturing_stderr(["sh", "-c", chatter], [])

        assert "Container opencode-1 Created" in captured
        relayed = capfd.readouterr().err
        assert relayed.strip() == "boom"

    def should_hide_the_daemon_complaint_about_an_auto_mount(self, cl, tmp_path):
        denied = f"error while creating mount source path '/host_mnt{tmp_path}'"

        assert cl._is_startup_noise(denied, [tmp_path])
        assert not cl._is_startup_noise(denied, [tmp_path / "other"])

    def should_keep_lines_that_are_not_startup_chatter(self, cl):
        assert not cl._is_startup_noise("claude: something went wrong", [])


class TestParseExclude:
    def test_should_return_resolved_path_for_absolute_input(self, cl, tmp_path):
        result = cl.parse_exclude(str(tmp_path / "secrets"))
        assert isinstance(result, Path)
        assert result == tmp_path / "secrets"

    def test_should_expand_tilde_to_absolute_path(self, cl):
        result = cl.parse_exclude("~/some/path")
        assert isinstance(result, Path)
        assert result == Path.home() / "some" / "path"

    def test_should_return_string_for_name_only_pattern(self, cl):
        result = cl.parse_exclude("secrets")
        assert result == "secrets"
        assert isinstance(result, str)

    def test_should_return_string_for_glob_pattern(self, cl):
        result = cl.parse_exclude("*.env")
        assert result == "*.env"
        assert isinstance(result, str)

    def test_should_return_string_for_relative_path(self, cl):
        result = cl.parse_exclude("src/generated")
        assert result == "src/generated"
        assert isinstance(result, str)


class TestEntryIsIgnored:
    def test_should_match_absolute_path_ignore_exact(self, cl, tmp_path):
        target = tmp_path / "secrets"
        assert cl._entry_is_ignored("secrets", target, [target]) is True

    def test_should_match_absolute_path_ignore_child(self, cl, tmp_path):
        parent = tmp_path / "secrets"
        child = parent / "key.pem"
        assert cl._entry_is_ignored("secrets/key.pem", child, [parent]) is True

    def test_should_not_match_sibling_of_absolute_ignore(self, cl, tmp_path):
        secrets = tmp_path / "secrets"
        other = tmp_path / "src"
        assert cl._entry_is_ignored("src", other, [secrets]) is False

    def test_should_match_name_only_pattern_anywhere(self, cl, tmp_path):
        entry = tmp_path / "src" / "node_modules"
        entry.mkdir(parents=True)
        assert cl._entry_is_ignored("src/node_modules", entry, ["node_modules"]) is True

    def test_should_match_name_only_glob(self, cl, tmp_path):
        entry = tmp_path / "app.pyc"
        entry.write_text("")
        assert cl._entry_is_ignored("app.pyc", entry, ["*.pyc"]) is True

    def test_should_not_match_name_only_wrong_name(self, cl, tmp_path):
        entry = tmp_path / "src"
        entry.mkdir()
        assert cl._entry_is_ignored("src", entry, ["node_modules"]) is False

    def test_should_match_relative_path_pattern_exact(self, cl, tmp_path):
        entry = tmp_path / "src" / "generated"
        entry.mkdir(parents=True)
        assert cl._entry_is_ignored("src/generated", entry, ["src/generated"]) is True

    def test_should_match_relative_path_pattern_child(self, cl, tmp_path):
        entry = tmp_path / "src" / "generated" / "Foo.java"
        entry.parent.mkdir(parents=True)
        entry.write_text("")
        assert cl._entry_is_ignored("src/generated/Foo.java", entry, ["src/generated"]) is True

    def test_should_match_relative_path_glob(self, cl, tmp_path):
        entry = tmp_path / "src" / "test" / "Foo.java"
        entry.parent.mkdir(parents=True)
        entry.write_text("")
        assert cl._entry_is_ignored("src/test/Foo.java", entry, ["src/test/*.java"]) is True

    def test_should_return_false_with_empty_ignores(self, cl, tmp_path):
        entry = tmp_path / "anything"
        assert cl._entry_is_ignored("anything", entry, []) is False


class TestAnyIgnoreTargetsInside:
    def test_should_detect_absolute_path_inside_dir(self, cl, tmp_path):
        parent = tmp_path / "myproject"
        parent.mkdir()
        child_ignore = parent / "secrets"
        assert cl._any_ignore_targets_inside("myproject", parent, [child_ignore]) is True

    def test_should_not_match_absolute_ignore_outside(self, cl, tmp_path):
        parent = tmp_path / "myproject"
        parent.mkdir()
        other = tmp_path / "other" / "secrets"
        assert cl._any_ignore_targets_inside("myproject", parent, [other]) is False

    def test_should_detect_relative_path_with_slash_inside(self, cl, tmp_path):
        parent = tmp_path / "src"
        parent.mkdir()
        assert cl._any_ignore_targets_inside("src", parent, ["src/generated"]) is True

    def test_should_not_match_relative_path_of_different_subtree(self, cl, tmp_path):
        parent = tmp_path / "src"
        parent.mkdir()
        assert cl._any_ignore_targets_inside("src", parent, ["tests/fixtures"]) is False

    def test_should_not_match_name_only_patterns(self, cl, tmp_path):
        parent = tmp_path / "src"
        parent.mkdir()
        assert cl._any_ignore_targets_inside("src", parent, ["node_modules"]) is False


class TestHasNameOnlyIgnores:
    def test_should_return_true_for_name_only_string(self, cl):
        assert cl._has_name_only_ignores(["secrets"]) is True

    def test_should_return_true_for_glob_without_slash(self, cl):
        assert cl._has_name_only_ignores(["*.pyc"]) is True

    def test_should_return_false_for_path_with_slash(self, cl):
        assert cl._has_name_only_ignores(["src/generated"]) is False

    def test_should_return_false_for_absolute_path(self, cl, tmp_path):
        assert cl._has_name_only_ignores([tmp_path / "secrets"]) is False

    def test_should_return_false_for_empty_list(self, cl):
        assert cl._has_name_only_ignores([]) is False

    def test_should_return_true_when_mixed_and_any_name_only(self, cl, tmp_path):
        assert cl._has_name_only_ignores(["src/ok", "secrets"]) is True


class TestBuildIgnoreAwareVolumeArgs:
    def test_should_mount_all_entries_with_no_ignores(self, cl, tmp_path):
        (tmp_path / "src").mkdir()
        (tmp_path / "README.md").write_text("")
        result = cl.build_ignore_aware_volume_args(tmp_path, "/workspace/code/proj", [])
        mounts = {v.split(":")[1] for v in result if v.startswith("/")}
        assert "/workspace/code/proj/src" in mounts
        assert "/workspace/code/proj/README.md" in mounts

    def test_should_exclude_absolute_path_ignore(self, cl, tmp_path):
        secrets = tmp_path / "secrets"
        secrets.mkdir()
        (tmp_path / "src").mkdir()
        result = cl.build_ignore_aware_volume_args(tmp_path, "/workspace/code/proj", [secrets])
        mounts = {v.split(":")[1] for v in result if v.startswith("/")}
        assert "/workspace/code/proj/secrets" not in mounts
        assert "/workspace/code/proj/src" in mounts

    def test_should_exclude_name_only_pattern_at_any_depth(self, cl, tmp_path):
        (tmp_path / "src" / "node_modules").mkdir(parents=True)
        (tmp_path / "src" / "index.js").write_text("")
        result = cl.build_ignore_aware_volume_args(tmp_path, "/workspace/code/proj", ["node_modules"])
        container_paths = [v.split(":")[1] for v in result if v.startswith("/")]
        assert not any("node_modules" in p for p in container_paths)
        assert any("src/index.js" in p for p in container_paths)

    def test_should_exclude_nested_absolute_path(self, cl, tmp_path):
        secrets = tmp_path / "config" / "secrets"
        secrets.mkdir(parents=True)
        (tmp_path / "config" / "app.conf").write_text("")
        result = cl.build_ignore_aware_volume_args(tmp_path, "/workspace/code/proj", [secrets])
        container_paths = [v.split(":")[1] for v in result if v.startswith("/")]
        assert not any("secrets" in p for p in container_paths)
        assert any("app.conf" in p for p in container_paths)

    def test_should_mount_dir_whole_when_no_ignores_inside(self, cl, tmp_path):
        src = tmp_path / "src"
        src.mkdir()
        (src / "main.py").write_text("")
        secrets = tmp_path / "secrets"
        secrets.mkdir()
        result = cl.build_ignore_aware_volume_args(tmp_path, "/workspace/code/proj", [secrets])
        mounts = {v.split(":")[1] for v in result if v.startswith("/")}
        assert "/workspace/code/proj/src" in mounts
        assert "/workspace/code/proj/src/main.py" not in mounts

    def test_should_exclude_relative_path_pattern(self, cl, tmp_path):
        generated = tmp_path / "src" / "generated"
        generated.mkdir(parents=True)
        (tmp_path / "src" / "main.py").write_text("")
        result = cl.build_ignore_aware_volume_args(tmp_path, "/workspace/code/proj", ["src/generated"])
        container_paths = [v.split(":")[1] for v in result if v.startswith("/")]
        assert not any("generated" in p for p in container_paths)
        assert any("main.py" in p for p in container_paths)

    def test_should_exclude_glob_pattern(self, cl, tmp_path):
        (tmp_path / "secret.env").write_text("")
        (tmp_path / "app.py").write_text("")
        result = cl.build_ignore_aware_volume_args(tmp_path, "/workspace/code/proj", ["*.env"])
        container_paths = [v.split(":")[1] for v in result if v.startswith("/")]
        assert not any(".env" in p for p in container_paths)
        assert any("app.py" in p for p in container_paths)


class TestBuildVolumeArgsWithIgnores:
    def test_should_switch_to_ignore_walk_when_ignores_present(self, cl, tmp_path):
        pwd = tmp_path / "project"
        pwd.mkdir()
        secrets = pwd / "secrets"
        secrets.mkdir()
        (pwd / "src").mkdir()
        result = cl.build_volume_args([], [], pwd, ignores=[secrets])
        mounts = {v.split(":")[1] for v in result if v.startswith("/")}
        assert not any("secrets" in p for p in mounts)
        assert any("src" in p for p in mounts)

    def test_should_mount_whole_dir_with_no_ignores(self, cl, tmp_path):
        pwd = tmp_path / "project"
        pwd.mkdir()
        result = cl.build_volume_args([], [], pwd, ignores=[])
        assert result == ["-v", f"{pwd}:/workspace/code/project"]

    def test_should_skip_ignored_path_from_paths_list(self, cl, tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        secrets = tmp_path / "secrets"
        secrets.mkdir()
        result = cl.build_volume_args([], [project, secrets], tmp_path, ignores=[secrets])
        mounts = {v.split(":")[1] for v in result if v.startswith("/")}
        assert any("project" in p for p in mounts)
        assert not any("secrets" in p for p in mounts)

    def test_should_filter_ignored_files_from_file_list(self, cl, tmp_path):
        pwd = tmp_path / "project"
        pwd.mkdir()
        (pwd / "main.py").write_text("")
        (pwd / "secret.env").write_text("")
        result = cl.build_volume_args(["main.py", "secret.env"], [], pwd, ignores=["*.env"])
        mounts = {v for v in result if v.startswith("/")}
        assert any("main.py" in m for m in mounts)
        assert not any(".env" in m for m in mounts)

    def test_should_use_ignore_walk_for_path_with_nested_absolute_ignore(self, cl, tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        secrets = project / "secrets"
        secrets.mkdir()
        (project / "src").mkdir()
        result = cl.build_volume_args([], [project], tmp_path, ignores=[secrets])
        container_paths = [v.split(":")[1] for v in result if v.startswith("/")]
        assert not any("secrets" in p for p in container_paths)


class TestMainWithIgnores:
    @pytest.fixture(autouse=True)
    def _no_leonardo_commons(self, cl, monkeypatch, tmp_path):
        monkeypatch.setattr(cl, "LEONARDO_COMMONS", tmp_path / "nonexistent")
        monkeypatch.setattr(cl, "LEONARDO_AI", tmp_path / "nonexistent")

    @pytest.fixture
    def mock_cl_run(self, cl, monkeypatch):
        captured = []
        def mock_run(cmd, **kwargs):
            captured.append(cmd)
            return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
        monkeypatch.setattr(cl, "run", mock_run)
        return captured

    def test_should_exclude_path_via_x_flag(self, cl, monkeypatch, mock_cl_run, tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        secrets = project / "secrets"
        secrets.mkdir()
        (project / "src").mkdir()
        monkeypatch.chdir(project)
        monkeypatch.setattr(sys, "argv", ["cl", "-x", str(secrets)])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert not any("secrets" in arg for arg in cmd)
        assert any("src" in arg for arg in cmd)

    def test_should_exclude_file_pattern_via_x_flag(self, cl, monkeypatch, mock_cl_run, tmp_path):
        pwd = tmp_path / "project"
        pwd.mkdir()
        (pwd / "main.py").write_text("")
        (pwd / "secret.env").write_text("")
        monkeypatch.chdir(pwd)
        monkeypatch.setattr(sys, "argv", ["cl", "-f", "main.py", "-f", "secret.env", "-x", "*.env"])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert any("main.py" in arg for arg in cmd)
        assert not any(".env" in arg for arg in cmd)

    def test_should_support_multiple_x_flags(self, cl, monkeypatch, mock_cl_run, tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        src = project / "src"
        src.mkdir()
        (src / "main.py").write_text("")
        (project / "secrets").mkdir()
        (project / "build").mkdir()
        monkeypatch.chdir(project)
        monkeypatch.setattr(sys, "argv", ["cl", "-x", str(project / "secrets"), "-x", "build"])
        with pytest.raises(SystemExit, match="0"):
            cl.main()
        cmd = mock_cl_run[-1]
        assert not any("secrets" in arg for arg in cmd)
        assert not any("build" in arg for arg in cmd)
        assert any("src" in arg for arg in cmd)


def _container_name(docker_calls: list[str]) -> str:
    compose_call = next(call for call in docker_calls if call.startswith("compose"))
    return compose_call.split("--name ")[1].split()[0]


@pytest.fixture
def docker_run(cl, monkeypatch):
    """Record docker calls, replaying returncodes so retries can be driven."""
    def _install(returncodes=(0,)):
        calls = []
        codes = list(returncodes)

        def mock_run(cmd, **kwargs):
            calls.append(cmd)
            return type("R", (), {"returncode": codes.pop(0) if codes else 0})()

        monkeypatch.setattr(cl, "run", mock_run)
        monkeypatch.setattr(cl, "sleep", lambda _seconds: None)
        return calls
    return _install


class TestRemoveContainer:
    def test_should_force_remove_the_container_by_name(self, cl, docker_run):
        calls = docker_run([0])

        cl._remove_container("opencode-1787254728")

        assert calls == [["docker", "rm", "-f", "opencode-1787254728"]]

    def test_should_retry_when_the_container_does_not_exist_yet(self, cl, docker_run):
        calls = docker_run([1, 0])

        cl._remove_container("opencode-1787254728")

        assert len(calls) == 2

    def test_should_stop_retrying_after_the_last_attempt(self, cl, docker_run):
        calls = docker_run([1, 1, 1, 1])

        cl._remove_container("opencode-1787254728")

        assert len(calls) == cl.CONTAINER_REMOVE_ATTEMPTS


class TestOrphanGuard:
    GUARDED_SIGNALS = (signal.SIGHUP, signal.SIGTERM)

    @pytest.fixture(autouse=True)
    def restore_handlers(self):
        previous = {number: signal.getsignal(number) for number in self.GUARDED_SIGNALS}
        yield
        for number, handler in previous.items():
            signal.signal(number, handler)

    def test_should_guard_against_hangup_and_termination(self, cl):
        cl._install_exit_guard(cl.session_registry.UNTRACKED, "opencode-1787254728")

        handlers = {signal.getsignal(number) for number in self.GUARDED_SIGNALS}

        assert len(handlers) == 1
        assert callable(handlers.pop())

    def test_should_remove_the_container_when_the_signal_arrives(self, cl, docker_run):
        docker_calls = docker_run()
        cl._install_exit_guard(cl.session_registry.UNTRACKED, "opencode-1787254728")
        handler = signal.getsignal(signal.SIGHUP)

        with pytest.raises(SystemExit):
            handler(signal.SIGHUP, None)

        assert docker_calls == [["docker", "rm", "-f", "opencode-1787254728"]]

    def test_should_exit_with_the_status_of_the_signal(self, cl, docker_run):
        docker_run()
        cl._install_exit_guard(cl.session_registry.UNTRACKED, "opencode-1787254728")
        handler = signal.getsignal(signal.SIGTERM)

        with pytest.raises(SystemExit) as exit_info:
            handler(signal.SIGTERM, None)

        assert exit_info.value.code == 128 + signal.SIGTERM


class TestOrphanGuardEndToEnd:
    LOG_CALL = 'echo "$@" >> "$DOCKER_CALLS"'
    HANG_UP_ON_ATTACH = f'{LOG_CALL}\nif [ "$1" = compose ]; then kill -HUP "$PPID"; sleep 5; fi'

    @pytest.fixture
    def project(self, tmp_path):
        project = tmp_path / "project"
        project.mkdir()
        (project / "main.py").write_text("")
        (tmp_path / "home" / "Projects" / "private" / "opencode").mkdir(parents=True)
        return project

    @staticmethod
    def _as_a_mac(tmp_path):
        """macOS ping reads -W as milliseconds, Linux as seconds: callers stub ping as well."""
        site = tmp_path / "as-a-mac"
        site.mkdir()
        (site / "sitecustomize.py").write_text('import platform\nplatform.system = lambda: "Darwin"\n')
        return {"PYTHONPATH": str(site)}

    def _run_cl(self, run_cli, tmp_path, project, docker_mock):
        calls = tmp_path / "docker-calls.log"
        env = {"HOME": str(tmp_path / "home"), "DOCKER_CALLS": str(calls), **self._as_a_mac(tmp_path)}
        result = run_cli("cl", env_extra=env, mock_bins={"docker": docker_mock, "ping": "exit 0"}, cwd=project)
        return result, calls.read_text().splitlines()

    def test_should_remove_the_container_when_the_terminal_hangs_up(self, run_cli, tmp_path, project):
        result, docker_calls = self._run_cl(run_cli, tmp_path, project, self.HANG_UP_ON_ATTACH)

        assert f"rm -f {_container_name(docker_calls)}" in docker_calls
        assert result.returncode == 128 + signal.SIGHUP

    def test_should_leave_removal_to_compose_when_the_session_exits_cleanly(self, run_cli, tmp_path, project):
        result, docker_calls = self._run_cl(run_cli, tmp_path, project, self.LOG_CALL)

        assert not any(call.startswith("rm ") for call in docker_calls)
        assert result.returncode == 0



def cl_namespace(**overrides):
    defaults = dict(
        files=[], paths=[], excludes=[], no_skip=False, skip=False, git_ignore_mount=False, resume=None, all_projects=False,
    )
    return argparse.Namespace(**(defaults | overrides))


class TestRestoreArgs:
    def test_should_keep_mounts_permission_mode_and_claude_flags(self, cl, tmp_path):
        args = cl_namespace(files=["a.py"], paths=[tmp_path], excludes=["*.env"], skip=True, git_ignore_mount=True)

        result = cl.restore_args(args, ["--model", "opus"])

        assert result == ["-f", "a.py", "-p", str(tmp_path), "-x", "*.env", "-s", "--git-ignore-mount", "--model", "opus"]

    def test_should_drop_the_opening_prompt_and_how_the_session_was_picked(self, cl):
        claude_args = ["--session-id", CLAUDE_SESSION_ID, "--fork-session", "-c", "--model", "opus", "fix the bug"]

        assert cl.restore_args(cl_namespace(no_skip=True), claude_args) == ["-n", "--model", "opus"]

    def test_should_drop_a_session_id_given_inline(self, cl):
        assert cl.restore_args(cl_namespace(), [f"--session-id={CLAUDE_SESSION_ID}", "--verbose"]) == ["--verbose"]

    def test_should_reopen_the_session_with_its_autocompact_window(self, cl):
        args = cl_namespace(autocompact="500000")

        assert cl.restore_args(args, ["--model", "opus"]) == ["--autocompact", "500000", "--model", "opus"]


class TestBuildSessionRecord:
    def test_should_not_track_a_claude_that_only_prints(self, cl, tmp_path):
        assert cl.build_session_record(cl_namespace(), ["--print"], ("claude", [], ["--print"]), tmp_path) is None

    @pytest.mark.parametrize("entrypoint", ["opencode", "opencode-resume"])
    def test_should_record_an_opencode_run_for_web_terminal_without_a_session_to_restore(self, cl, tmp_path, entrypoint):
        record = cl.build_session_record(cl_namespace(), [], (entrypoint, [], ["--session", OPENCODE_SESSION_ID]), tmp_path)

        assert (record.agent, record.session_id) == (cl.session_registry.Agent.OPENCODE, None)

    def test_should_record_an_agy_run_for_web_terminal_without_a_session_to_restore(self, cl, tmp_path):
        record = cl.build_session_record(cl_namespace(), [], ("agy", [], []), tmp_path)

        assert (record.agent, record.session_id) == (cl.session_registry.Agent.AGY, None)

    def test_should_record_what_the_agy_picker_lists_in_the_folder_it_runs_in(self, cl, tmp_path, monkeypatch):
        monkeypatch.setattr(cl, "CONTAINER_WORKSPACE", tmp_path / "missing")
        args = cl_namespace(resume="deploy", all_projects=True, agy=True)

        record = cl.build_session_record(args, [], ("agy-resume", [], ["deploy", "-a"]), tmp_path)

        assert (record.agent, record.picker) == (
            cl.session_registry.Agent.AGY, cl.session_registry.Picker(tmp_path, True, "deploy"),
        )

    def test_should_record_the_container_the_run_lives_in(self, cl, tmp_path):
        container = cl.session_registry.Container("opencode-1787254728", Path("/usr/local/bin/docker"))

        record = cl.build_session_record(cl_namespace(), [], ("claude", [], []), tmp_path, container=container)

        assert (record.agent, record.container) == (cl.session_registry.Agent.CLAUDE, container)

    def test_should_record_the_session_cl_named_up_front(self, cl, tmp_path):
        invocation = ("claude", [], ["--session-id", CLAUDE_SESSION_ID, "--model", "opus"])

        record = cl.build_session_record(cl_namespace(skip=True), ["--model", "opus"], invocation, tmp_path)

        assert str(record.session_id) == CLAUDE_SESSION_ID
        assert record.cl_args == ("-s", "--model", "opus")
        assert record.cwd == tmp_path
        assert record.tmux_session is None

    def test_should_record_the_pane_cl_runs_in_and_its_own_pid(self, cl, tmp_path, monkeypatch):
        monkeypatch.setenv("TMUX", "/tmp/tmux-501/default,1,0")
        monkeypatch.setenv("TMUX_PANE", "%12")
        monkeypatch.setattr(cl.session_registry, "current_tmux_session", lambda: "work")

        record = cl.build_session_record(cl_namespace(), [], ("claude", [], []), tmp_path)

        assert (record.tmux_pane, record.tmux_session, record.pid) == ("%12", "work", os.getpid())

    def test_should_record_the_mounts_and_the_folder_of_claudes_pid_file(self, cl, tmp_path):
        mounts = (cl.session_registry.Mount(tmp_path, "/workspace/code/project"),)

        record = cl.build_session_record(cl_namespace(), [], ("claude", [], []), tmp_path, mounts, tmp_path / "run")

        assert (record.mounts, record.claude_sessions) == (mounts, tmp_path / "run")

    def test_should_leave_the_session_open_until_the_picker_chose_one(self, cl, tmp_path):
        record = cl.build_session_record(cl_namespace(resume="deploy"), [], ("claude-resume", [], ["deploy"]), tmp_path)

        assert record.session_id is None

    def test_should_record_what_the_picker_lists_in_the_folder_it_runs_in(self, cl, tmp_path, monkeypatch):
        monkeypatch.setattr(cl, "CONTAINER_WORKSPACE", tmp_path / "missing")
        args = cl_namespace(resume="deploy", all_projects=True)

        record = cl.build_session_record(args, [], ("claude-resume", [], ["deploy", "-a"]), tmp_path)

        assert record.picker == cl.session_registry.Picker(tmp_path, True, "deploy")

    def test_should_record_the_container_workspace_as_the_folder_of_a_picker_in_a_container(self, cl, tmp_path):
        container = cl.session_registry.Container("opencode-1", Path("/usr/local/bin/docker"))

        record = cl.build_session_record(cl_namespace(resume=""), [], ("claude-resume", [], []), tmp_path, container=container)

        assert record.picker == cl.session_registry.Picker(cl.CONTAINER_WORKSPACE, False, "")

    def test_should_record_that_the_opencode_picker_lists_every_folder(self, cl, tmp_path):
        record = cl.build_session_record(cl_namespace(resume=""), [], ("opencode-resume", [], ["--"]), tmp_path)

        assert (record.picker.all_projects, record.picker.search) == (True, "")

    def test_should_record_no_picker_for_a_run_that_starts_its_agent_at_once(self, cl, tmp_path):
        record = cl.build_session_record(cl_namespace(), [], ("claude", [], []), tmp_path)

        assert record.picker is None


class TestMountsOf:
    def test_should_pair_each_bind_mount_and_skip_anonymous_volumes_and_other_flags(self, cl):
        volume_args = [
            "-v", "/Users/me/web-terminal:/workspace/code/web-terminal",
            "-v", "/Users/me/dotfiles/bin:/home/opencode/dotfiles/bin:ro",
            "-v", "/workspace/code/web-terminal/node_modules",
            "--name", "opencode-1",
        ]

        assert cl.mounts_of(volume_args) == (
            cl.session_registry.Mount(Path("/Users/me/web-terminal"), "/workspace/code/web-terminal"),
            cl.session_registry.Mount(Path("/Users/me/dotfiles/bin"), "/home/opencode/dotfiles/bin"),
        )


class TestContainerOf:
    def test_should_name_the_container_and_the_docker_that_reaches_it(self, cl, monkeypatch):
        monkeypatch.setattr(cl.shutil, "which", lambda name: f"/opt/homebrew/bin/{name}")

        assert cl.container_of("opencode-1") == cl.session_registry.Container("opencode-1", Path("/opt/homebrew/bin/docker"))

    def test_should_record_no_container_without_a_docker_to_reach_it(self, cl, monkeypatch):
        monkeypatch.setattr(cl.shutil, "which", lambda _name: None)

        assert cl.container_of("opencode-1") is None


class TestClaudeRunDir:
    def test_should_give_each_run_a_new_folder(self, cl, tmp_path, monkeypatch):
        monkeypatch.setattr(cl, "CLAUDE_RUN_DIRS", tmp_path / "claude-sessions")

        first, second = cl.claude_run_dir(), cl.claude_run_dir()

        assert first != second and first.is_dir() and second.is_dir()


class TestRestoreFlag:
    def test_should_reopen_interrupted_sessions_instead_of_launching(self, cl, monkeypatch, fake_popen):
        restored = []
        monkeypatch.setattr(cl.session_registry.Registry, "restore", lambda registry: restored.append(registry) or 0)
        monkeypatch.setattr(sys, "argv", ["cl", "--restore"])

        with pytest.raises(SystemExit) as exit_info:
            cl.main()

        assert exit_info.value.code == 0
        assert restored[0].directory == cl.SESSION_REGISTRY
        assert not fake_popen.launched


class TestInterruptedFlag:
    def test_should_print_how_many_sessions_restore_would_reopen_instead_of_launching(self, cl, monkeypatch, capsys, fake_popen):
        monkeypatch.setattr(cl.session_registry.Registry, "count_interrupted", lambda _registry: 3)
        monkeypatch.setattr(sys, "argv", ["cl", "--interrupted"])

        with pytest.raises(SystemExit) as exit_info:
            cl.main()

        assert (exit_info.value.code, capsys.readouterr().out, fake_popen.launched) == (0, "3\n", [])


class TestInterruptedSessionsHint:
    @pytest.mark.parametrize(("count", "hint"), [
        (0, None),
        (1, "cl --restore reopens 1 interrupted session"),
        (3, "cl --restore reopens 3 interrupted sessions"),
    ])
    def test_should_mention_restore_when_sessions_are_waiting(self, cl, monkeypatch, capsys, count, hint):
        monkeypatch.setattr(cl.session_registry.Registry, "count_interrupted", lambda _registry: count)
        monkeypatch.setattr(cl, "IS_DARWIN", False)
        monkeypatch.setattr(cl, "run_in_place", lambda *_: sys.exit(0))
        monkeypatch.setattr(sys, "argv", ["cl"])

        with pytest.raises(SystemExit):
            cl.main()

        err = capsys.readouterr().err
        assert (hint in err) if hint else "--restore" not in err


class TestSessionTrackingEndToEnd:
    """Real cl, mock claude: what a pod kill and a closed tmux window leave behind."""

    CLEARED = "12628732-a407-4733-9384-f014ec3a4d00"
    SWITCH_TO_CLEARED_SESSION = (
        'mkdir -p "$HOME/.claude/sessions"\n'
        f'printf \'{{"pid":%s,"sessionId":"{CLEARED}","startedAt":%s000,"pidDomain":"d"}}\' "$$" "$(date +%s)"'
        ' > "$HOME/.claude/sessions/$$.json"\n'
        'exec >/dev/null 2>&1\n'
    )
    TMUX_ON = {"TMUX": "/tmp/tmux-test/default,1,0", "TMUX_PANE": "%1"}
    TMUX_OFF = {"TMUX": "", "TMUX_PANE": ""}

    @pytest.fixture
    def home(self, tmp_path):
        home = tmp_path / "home"
        home.mkdir()
        return home

    def _run_cl(self, run_cli, home, claude_mock, env):
        mocks = {"claude": claude_mock, "tmux": "echo work"}
        return run_cli("cl", args=["-s", "--model", "opus"], env_extra={"HOME": str(home), **env}, mock_bins=mocks)

    @staticmethod
    def _records(home):
        return [json.loads(path.read_text()) for path in (home / ".local/state/cl/sessions").glob("*.json")]

    @pytest.mark.slow
    def test_should_keep_the_current_session_of_a_killed_cl_for_restore(self, run_cli, home):
        kill_after_clear = self.SWITCH_TO_CLEARED_SESSION + 'sleep 3\nkill -KILL "$PPID"\n'

        result = self._run_cl(run_cli, home, kill_after_clear, self.TMUX_ON)

        assert result.returncode == -signal.SIGKILL
        [record] = self._records(home)
        assert record["sessionId"] == self.CLEARED
        assert record["clArgs"] == ["-s", "--model", "opus"]
        assert record["tmuxSession"] == "work"

    @pytest.mark.parametrize(("env", "kept"), [(TMUX_ON, False), (TMUX_OFF, True)], ids=["ctrl-q", "ssh-dropped"])
    def test_should_forget_a_closed_tmux_window_but_keep_a_dropped_connection(self, run_cli, home, env, kept):
        hang_up = 'exec >/dev/null 2>&1\nkill -HUP "$PPID"\nsleep 2\n'

        result = self._run_cl(run_cli, home, hang_up, env)

        assert result.returncode == 128 + signal.SIGHUP
        assert bool(self._records(home)) is kept

    def test_should_forget_a_session_that_exited_on_its_own(self, run_cli, home):
        result = self._run_cl(run_cli, home, "exit 0", self.TMUX_ON)

        assert result.returncode == 0
        assert not self._records(home)


class TestEndingSignal:
    @pytest.mark.parametrize(("returncode", "expected"), [
        (0, None),
        (1, None),
        (COMPOSE_LOST_THE_DAEMON, signal.SIGKILL),
        (128 + signal.SIGTERM, signal.SIGTERM),
    ], ids=["claude-exited", "claude-failed", "docker-cut-compose-off", "container-stopped"])
    def test_should_count_docker_cutting_compose_off_as_a_kill(self, cl, returncode, expected):
        assert cl._ending_signal(returncode) == expected


class TestDockerGoingAway:
    """Docker Desktop quitting or restarting cuts compose off before the container's own exit status arrives."""

    @pytest.fixture
    def compose_cut_off(self, cl, monkeypatch, tmp_path, session_store):
        monkeypatch.setattr(cl, "CLAUDE_RUN_DIRS", tmp_path / "claude-sessions")
        monkeypatch.setattr(cl, "CONVERSATION_LOG", tmp_path / "conversations.tsv")
        monkeypatch.setattr(cl, "LEONARDO_COMMONS", tmp_path / "nonexistent")
        monkeypatch.setattr(cl, "LEONARDO_AI", tmp_path / "nonexistent")
        monkeypatch.setattr(cl, "warn_if_offline", lambda: None)
        monkeypatch.setattr(sys, "argv", ["cl"])

        def _cut_off(after_first_prompt: bool) -> None:
            def fake_run(command, **_kwargs):
                if command[:2] != ["docker", "compose"]:
                    return subprocess.CompletedProcess(command, 0, "", "")
                if after_first_prompt:
                    session_id = command[command.index("--session-id") + 1]
                    (session_store / f"{session_id}.jsonl").write_text("{}\n")
                return subprocess.CompletedProcess(command, COMPOSE_LOST_THE_DAEMON, "", "")
            monkeypatch.setattr(cl, "run", fake_run)
        return _cut_off

    @pytest.mark.parametrize(
        ("after_first_prompt", "restorable"), [(True, 1), (False, 0)], ids=["docker-restarted", "start-failed"],
    )
    def test_should_leave_the_session_to_restore_when_docker_cut_it_off_after_its_first_prompt(
        self, cl, compose_cut_off, after_first_prompt, restorable
    ):
        """Every other docker call answers, as a restarting Docker still does."""
        compose_cut_off(after_first_prompt)

        with pytest.raises(SystemExit) as exit_info:
            cl.main()

        assert exit_info.value.code == COMPOSE_LOST_THE_DAEMON
        assert cl._session_registry().count_interrupted() == restorable


class TestTranscriptSync:
    @pytest.fixture
    def calls(self, cl, tmp_path, monkeypatch):
        recorded = {"blocking": [], "background": []}
        script = tmp_path / "claude-sync"
        script.write_text("")
        monkeypatch.setattr(cl, "CLAUDE_SYNC", script)
        monkeypatch.setattr(cl, "run", lambda argv, **kw: recorded["blocking"].append((argv, kw)))
        monkeypatch.setattr(cl, "Popen", lambda argv, **kw: recorded["background"].append(argv))
        monkeypatch.setattr(cl, "devbox_reachable", lambda: True)
        return recorded

    def should_block_on_a_pull_before_the_resume_picker(self, cl, calls):
        cl.sync_transcripts(resuming=True)

        argv, kwargs = calls["blocking"][0]
        assert argv[1] == "--pull"
        assert kwargs["timeout"] == cl.SYNC_PULL_TIMEOUT_SECONDS

    def should_push_in_the_background_after_a_resume_pull(self, cl, calls):
        cl.sync_transcripts(resuming=True)

        assert calls["background"][0][1] == "--push"

    def should_not_block_the_launch_when_not_resuming(self, cl, calls):
        cl.sync_transcripts(resuming=False)

        assert calls["blocking"] == []
        assert len(calls["background"]) == 1

    def should_do_nothing_when_the_sync_script_is_absent(self, cl, tmp_path, monkeypatch, calls):
        monkeypatch.setattr(cl, "CLAUDE_SYNC", tmp_path / "gone")

        cl.sync_transcripts(resuming=True)

        assert calls["blocking"] == []
        assert calls["background"] == []

    def should_never_fail_the_launch_when_the_sync_errors(self, cl, calls, monkeypatch):
        def explode(*_args, **_kwargs):
            raise OSError("no route to host")

        monkeypatch.setattr(cl, "run", explode)

        cl.sync_transcripts(resuming=True)

    def should_skip_the_blocking_pull_when_the_dev_box_is_unreachable(self, cl, calls, monkeypatch):
        monkeypatch.setattr(cl, "devbox_reachable", lambda: False)

        cl.sync_transcripts(resuming=True)

        assert calls["blocking"] == []
        assert calls["background"] == []

    def should_pull_when_the_dev_box_answers(self, cl, calls, monkeypatch):
        monkeypatch.setattr(cl, "devbox_reachable", lambda: True)

        cl.sync_transcripts(resuming=True)

        assert calls["blocking"][0][0][1] == "--pull"

    def should_not_probe_reachability_for_a_detached_sync(self, cl, calls, monkeypatch):
        probed = []
        monkeypatch.setattr(cl, "devbox_reachable", lambda: probed.append(True) or True)

        cl.sync_transcripts(resuming=False)

        assert probed == []
        assert len(calls["background"]) == 1


class TestRoutesByPrompt:
    @pytest.mark.parametrize("claude_args,expected", [
        (["fix the build"], "fix the build"),
        (["--verbose", "fix the build"], "fix the build"),
        (["--add-dir", "/tmp/x"], ""),
        (["--verbose"], ""),
        ([], ""),
    ])
    def should_find_the_trailing_prompt(self, cl, claude_args, expected):
        assert cl.launch_prompt(claude_args) == expected

    @pytest.mark.parametrize("override", [["--model", "opus"], ["--effort=high"], ["--print"]])
    def should_leave_the_choice_to_an_explicit_flag(self, cl, override):
        assert cl.routes_by_prompt([*override, "fix the build"]) is False

    def should_route_a_plain_prompt(self, cl):
        assert cl.routes_by_prompt(["fix the build"]) is True

    def should_not_route_when_resuming_a_named_session(self, cl):
        args = argparse.Namespace(no_skip=False, skip=False, resume=CLAUDE_SESSION_ID, all_projects=False,
                                  rm=None, convert=False, opencode=False, agy=False, hermes=False, paths=[])
        entrypoint, _plugin_args, _entrypoint_args = cl.build_entrypoint_invocation(args, ["continue"], ELSEWHERE)
        assert entrypoint == "claude"


class TestAgySessionRecord:
    def test_should_extract_conversation_id_from_agy_resume_args(self, cl):
        assert cl._named_session_id(["--conversation", CLAUDE_SESSION_ID]) == CLAUDE_SESSION_ID

    def test_should_include_gemini_compose_mount_when_present(self, cl, tmp_path, monkeypatch):
        gemini = tmp_path / "opencode" / "gemini"
        gemini.mkdir(parents=True)
        monkeypatch.setattr(cl, "OPENCODE_ROOT", tmp_path)

        assert cl.compose_mounts() == (cl.session_registry.Mount(gemini, "/home/opencode/.gemini"),)

    def test_should_omit_gemini_compose_mount_when_missing(self, cl, tmp_path, monkeypatch):
        monkeypatch.setattr(cl, "OPENCODE_ROOT", tmp_path)

        assert cl.compose_mounts() == ()


class TestSyncFailureWarning:
    HOST_KEY_FAILURE = ("2026-11-24 15:45:01 rsync exit 255 [/usr/sbin/cron, no-agent, home=/Users/someone]"
                        " -> devbox:/home/opencode/.claude/projects/: Host key verification failed.\n")
    LATER_FAILURE = ("2026-11-25 18:21:53 settings sync skipped: rsync exit 255:"
                     " Host key verification failed.\n")

    @pytest.fixture
    def claude_home(self, cl, tmp_path, monkeypatch):
        monkeypatch.setattr(cl, "CLAUDE_SYNC", BIN_DIR / "claude-sync")
        home = tmp_path / "claude"
        home.mkdir()
        monkeypatch.setenv("CLAUDE_HOME", str(home))
        return home

    def should_warn_when_claude_sync_has_kept_failing(self, cl, claude_home, capsys):
        (claude_home / "claude-sync.log").write_text(self.HOST_KEY_FAILURE + self.LATER_FAILURE)

        cl.warn_if_sync_failing()

        err = capsys.readouterr().err
        assert "claude-sync has failed since 24 Nov at 15:45" in err
        assert "Host key verification failed." in err

    def should_stay_silent_once_a_sync_reached_the_box(self, cl, claude_home, capsys):
        (claude_home / "claude-sync.log").write_text(self.HOST_KEY_FAILURE + self.LATER_FAILURE)
        (claude_home / "claude-sync.ok").touch()

        cl.warn_if_sync_failing()

        assert capsys.readouterr().err == ""

    def should_stay_silent_without_claude_sync(self, cl, capsys):
        cl.warn_if_sync_failing()

        assert capsys.readouterr().err == ""


class TestLocalModelEnv:
    @staticmethod
    def _write_config(tmp_path: Path, providers: dict) -> Path:
        config = tmp_path / "opencode" / "config" / "opencode" / "opencode.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps({"provider": providers}))
        return config

    def test_should_load_envify_token_once_for_reachable_unsloth_and_forward_flag_only(
        self, cl, tmp_path, monkeypatch
    ):
        config = self._write_config(tmp_path, {
            "unsloth": {
                "options": {
                    "baseURL": "http://host.docker.internal:8888/v1",
                    "apiKey": "{env:UNSLOTH_MAC_API}",
                },
            },
            "ollama-cloud": {
                "options": {
                    "baseURL": "https://ollama.com/v1",
                    "apiKey": "{env:OLLAMA_API_KEY}",
                },
            },
        })
        monkeypatch.delenv("UNSLOTH_MAC_API", raising=False)
        monkeypatch.setattr(cl, "_port_is_open", lambda host, port: (host, port) == ("127.0.0.1", 8888))
        calls = []
        monkeypatch.setattr(
            cl.envify, "values_via_shell",
            lambda keys, env: (calls.append(keys), {"UNSLOTH_MAC_API": "secret-token"})[1],
        )

        forward_args, merged_env = cl.load_local_model_env(config)

        assert calls == [("UNSLOTH_MAC_API",)]
        assert forward_args == ["-e", "UNSLOTH_MAC_API"]
        assert merged_env is not None
        assert merged_env["UNSLOTH_MAC_API"] == "secret-token"

    def test_should_load_magnitude_token_when_its_port_is_open(self, cl, tmp_path, monkeypatch):
        config = self._write_config(tmp_path, {
            "magnitude": {
                "options": {
                    "baseURL": "http://host.docker.internal:10100/inference/v1",
                    "apiKey": "{env:MAGNITUDE_MAC_API}",
                },
            },
        })
        monkeypatch.delenv("MAGNITUDE_MAC_API", raising=False)
        monkeypatch.setattr(cl, "_port_is_open", lambda host, port: (host, port) == ("127.0.0.1", 10100))
        monkeypatch.setattr(cl.envify, "values_via_shell", lambda _keys, _env: {"MAGNITUDE_MAC_API": "tok"})

        forward_args, _ = cl.load_local_model_env(config)

        assert forward_args == ["-e", "MAGNITUDE_MAC_API"]

    def test_should_skip_envify_when_unsloth_port_is_closed(self, cl, tmp_path, monkeypatch):
        config = self._write_config(tmp_path, {
            "unsloth": {
                "options": {
                    "baseURL": "http://host.docker.internal:8888/v1",
                    "apiKey": "{env:UNSLOTH_MAC_API}",
                },
            },
        })
        monkeypatch.delenv("UNSLOTH_MAC_API", raising=False)
        monkeypatch.setattr(cl, "_port_is_open", lambda _host, _port: False)
        monkeypatch.setattr(cl.envify, "values_via_shell", lambda *_: pytest.fail("envify must not run"))

        assert cl.load_local_model_env(config) == ([], None)

    def test_should_reuse_already_exported_token_without_calling_envify(self, cl, tmp_path, monkeypatch):
        config = self._write_config(tmp_path, {
            "unsloth": {
                "options": {
                    "baseURL": "http://host.docker.internal:8888/v1",
                    "apiKey": "{env:UNSLOTH_MAC_API}",
                },
            },
        })
        monkeypatch.setenv("UNSLOTH_MAC_API", "already-set")
        monkeypatch.setattr(cl, "_port_is_open", lambda _host, _port: True)
        monkeypatch.setattr(cl.envify, "values_via_shell", lambda *_: pytest.fail("envify must not run"))

        assert cl.load_local_model_env(config) == (["-e", "UNSLOTH_MAC_API"], None)

    def test_should_warn_and_continue_when_envify_fails(self, cl, tmp_path, monkeypatch, capsys):
        config = self._write_config(tmp_path, {
            "unsloth": {
                "options": {
                    "baseURL": "http://host.docker.internal:8888/v1",
                    "apiKey": "{env:UNSLOTH_MAC_API}",
                },
            },
        })
        monkeypatch.delenv("UNSLOTH_MAC_API", raising=False)
        monkeypatch.setattr(cl, "_port_is_open", lambda _host, _port: True)

        def fail(_keys, _env):
            raise cl.envify.EnvifyError("Touch ID cancelled")

        monkeypatch.setattr(cl.envify, "values_via_shell", fail)

        assert cl.load_local_model_env(config) == ([], None)
        err = capsys.readouterr().err
        assert "UNSLOTH_MAC_API" in err
        assert "Touch ID cancelled" in err

    def test_should_pass_loaded_env_to_sync_script_and_docker_compose(self, cl, tmp_path, monkeypatch):
        project = tmp_path / "proj"
        project.mkdir()
        root = cl.OPENCODE_ROOT
        sync_script = root / "opencode" / "workspace" / ".claude" / "scripts" / "sync-local-models"
        sync_script.parent.mkdir(parents=True)
        sync_script.write_text("#!/bin/sh\n")
        self._write_config(root, {
            "unsloth": {
                "options": {
                    "baseURL": "http://host.docker.internal:8888/v1",
                    "apiKey": "{env:UNSLOTH_MAC_API}",
                },
            },
        })
        monkeypatch.chdir(project)
        monkeypatch.delenv("UNSLOTH_MAC_API", raising=False)
        monkeypatch.setattr(cl, "_port_is_open", lambda host, port: (host, port) == ("127.0.0.1", 8888))
        monkeypatch.setattr(cl.envify, "values_via_shell", lambda _keys, _env: {"UNSLOTH_MAC_API": "tok"})
        monkeypatch.setattr(cl, "warn_if_offline", lambda: None)
        monkeypatch.setattr(cl, "warn_if_sync_failing", lambda: None)
        monkeypatch.setattr(cl, "build_dotfiles_volume_args", lambda: [])
        monkeypatch.setattr(cl, "LEONARDO_COMMONS", tmp_path / "absent1")
        monkeypatch.setattr(cl, "LEONARDO_AI", tmp_path / "absent2")
        monkeypatch.setattr(cl, "KEYGUARD", tmp_path / "absent3")
        monkeypatch.setattr(cl, "DESKTOP", tmp_path / "absent4")
        monkeypatch.setattr(cl, "DOWNLOADS", tmp_path / "absent5")
        monkeypatch.setattr(cl, "MAC_INBOX", tmp_path / "absent6")
        recorded = []

        def fake_run(cmd, **kwargs):
            recorded.append((cmd, kwargs.get("env")))
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        monkeypatch.setattr(cl, "run", fake_run)
        monkeypatch.setattr(sys, "argv", ["cl", "-o"])

        with pytest.raises(SystemExit, match="0"):
            cl.main()

        sync_calls = [(cmd, env) for cmd, env in recorded if cmd == [str(sync_script)]]
        compose_calls = [(cmd, env) for cmd, env in recorded if cmd[:2] == ["docker", "compose"]]
        assert len(sync_calls) == 1
        assert sync_calls[0][1]["UNSLOTH_MAC_API"] == "tok"
        assert len(compose_calls) == 1
        assert compose_calls[0][1]["UNSLOTH_MAC_API"] == "tok"
        compose_cmd = compose_calls[0][0]
        idx = compose_cmd.index("-e")
        assert compose_cmd[idx:idx + 2] == ["-e", "UNSLOTH_MAC_API"]
        assert "tok" not in compose_cmd


class TestOpenModelClaude:
    def _write_config(self, root: Path, providers: dict) -> Path:
        config = root / "opencode" / "config" / "opencode" / "opencode.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps({"provider": providers}))
        return config

    def _sample_providers(self) -> dict:
        return {
            "ollama": {
                "name": "Ollama (local)",
                "options": {"baseURL": "http://host.docker.internal:11434/v1"},
                "models": {"qwen3-coder": {"name": "Qwen 3 Coder"}},
            },
            "ollama-remote": {
                "name": "Ollama Remote",
                "options": {"baseURL": "http://192.168.0.61:11434/v1"},
                "models": {
                    "gemma4:e4b": {"name": "Gemma 4 (e4b 8B)"},
                    "gemma4:e2b": {"name": "Gemma 4 (e2b 5B)"},
                },
            },
            "lm-studio": {
                "name": "LM Studio (local)",
                "options": {"baseURL": "http://host.docker.internal:1234/v1"},
                "models": {"gemma-4-26b": {"name": "Gemma 4 26B"}},
            },
            "unsloth": {
                "name": "Unsloth (local)",
                "options": {
                    "baseURL": "http://host.docker.internal:8888/v1",
                    "apiKey": "{env:UNSLOTH_MAC_API}",
                },
                "models": {
                    "unsloth/Qwen4-35B": {
                        "name": "Qwen4 35B",
                        "limit": {"context": 200000, "output": 32768},
                    },
                },
            },
            "ollama-cloud": {
                "name": "Ollama Cloud",
                "options": {
                    "baseURL": "https://ollama.com/v1",
                    "apiKey": "{env:OLLAMA_API_KEY}",
                },
                "models": {"kimi-k2.5:cloud": {"name": "Kimi K2.5 (cloud)"}},
            },
        }

    def test_should_load_all_providers_and_strip_v1_from_base_url(self, cl, tmp_path):
        config = self._write_config(tmp_path, self._sample_providers())

        models = cl.load_open_models(config)
        by_spec = {m.spec: m for m in models}

        assert set(by_spec) == {
            "ollama/qwen3-coder",
            "ollama-remote/gemma4:e4b",
            "ollama-remote/gemma4:e2b",
            "lm-studio/gemma-4-26b",
            "unsloth/unsloth/Qwen4-35B",
            "ollama-cloud/kimi-k2.5:cloud",
        }
        assert by_spec["ollama/qwen3-coder"].base_url == "http://host.docker.internal:11434"
        assert by_spec["unsloth/unsloth/Qwen4-35B"].base_url == "http://host.docker.internal:8888"
        assert by_spec["unsloth/unsloth/Qwen4-35B"].api_key_env == "UNSLOTH_MAC_API"
        assert by_spec["unsloth/unsloth/Qwen4-35B"].context_limit == 200000
        assert by_spec["ollama-cloud/kimi-k2.5:cloud"].base_url == "https://ollama.com"
        assert by_spec["ollama-cloud/kimi-k2.5:cloud"].api_key_env == "OLLAMA_API_KEY"

    def test_should_select_unique_substring_without_fzf(self, cl, tmp_path, monkeypatch):
        models = cl.load_open_models(self._write_config(tmp_path, self._sample_providers()))
        monkeypatch.setattr(cl, "_pick_open_model_fzf", lambda *_: pytest.fail("fzf must not run"))

        choice = cl.select_open_model(models, "kimi")

        assert choice.provider == "ollama-cloud"
        assert choice.model_id == "kimi-k2.5:cloud"

    def test_should_open_fzf_with_query_when_multiple_models_match(self, cl, tmp_path, monkeypatch):
        models = cl.load_open_models(self._write_config(tmp_path, self._sample_providers()))
        seen = []

        def fake_run(cmd, **kwargs):
            seen.append((cmd, kwargs.get("input", "")))
            return SimpleNamespace(returncode=0, stdout="ollama-remote/gemma4:e4b\tGemma 4 (e4b 8B) (Ollama Remote)\n")

        monkeypatch.setattr(cl.shutil, "which", lambda name: "/usr/bin/fzf" if name == "fzf" else None)
        monkeypatch.setattr(cl, "run", fake_run)

        choice = cl.select_open_model(models, "gemma")

        assert choice.spec == "ollama-remote/gemma4:e4b"
        assert "--query" in seen[0][0]
        assert "gemma" in seen[0][0]
        assert "ollama/qwen3-coder" not in seen[0][1]

    def test_should_fail_listing_available_models_when_query_has_no_match(self, cl, tmp_path, capsys):
        models = cl.load_open_models(self._write_config(tmp_path, self._sample_providers()))

        with pytest.raises(SystemExit, match="1"):
            cl.select_open_model(models, "nonexistent")

        err = capsys.readouterr().err
        assert "nonexistent" in err
        assert "ollama/qwen3-coder" in err

    def test_should_build_open_model_env_without_envify_for_no_auth_provider(self, cl, tmp_path, monkeypatch):
        models = cl.load_open_models(self._write_config(tmp_path, self._sample_providers()))
        choice = next(m for m in models if m.provider == "lm-studio")
        monkeypatch.setattr(cl.envify, "values_via_shell", lambda *_: pytest.fail("envify must not run"))

        forward_args, env = cl.build_open_model_env(choice, {})

        assert env["ANTHROPIC_BASE_URL"] == "http://host.docker.internal:1234"
        assert env["ANTHROPIC_AUTH_TOKEN"] == "lm-studio"
        assert env["ANTHROPIC_API_KEY"] == ""
        assert env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] == "gemma-4-26b"
        assert env["ANTHROPIC_DEFAULT_SONNET_MODEL"] == "gemma-4-26b"
        assert env["ANTHROPIC_DEFAULT_OPUS_MODEL"] == "gemma-4-26b"
        assert env["CLAUDE_CODE_SUBAGENT_MODEL"] == "gemma-4-26b"
        assert env["CLAUDE_CODE_ATTRIBUTION_HEADER"] == "0"
        assert env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] == "1"
        assert "-e" in forward_args
        assert "ANTHROPIC_AUTH_TOKEN" in forward_args
        assert "lm-studio" not in forward_args

    def test_should_load_cloud_api_key_via_envify_only_when_selected(self, cl, tmp_path, monkeypatch):
        models = cl.load_open_models(self._write_config(tmp_path, self._sample_providers()))
        choice = next(m for m in models if m.provider == "ollama-cloud")
        calls = []
        monkeypatch.setattr(
            cl.envify, "values_via_shell",
            lambda keys, _env: (calls.append(keys), {"OLLAMA_API_KEY": "cloud-secret"})[1],
        )

        forward_args, env = cl.build_open_model_env(choice, {})

        assert calls == [("OLLAMA_API_KEY",)]
        assert env["ANTHROPIC_BASE_URL"] == "https://ollama.com"
        assert env["ANTHROPIC_AUTH_TOKEN"] == "cloud-secret"
        assert "cloud-secret" not in forward_args

    def test_should_default_to_skip_permissions_and_override_settings_for_open_model(self, cl, tmp_path):
        choice = cl.OpenModel(
            provider="unsloth",
            provider_name="Unsloth (local)",
            model_id="unsloth/Qwen4-35B",
            display_name="Qwen4 35B",
            base_url="http://host.docker.internal:8888",
            api_key_env="UNSLOTH_MAC_API",
            context_limit=200000,
        )
        args = SimpleNamespace(
            paths=[], files=[], excludes=[], no_skip=False, skip=False,
            opencode=False, agy=False, hermes=False, resume=None, all_projects=False,
            rm=None, convert=False, opt_in=[], autocompact=None, local=choice.spec,
        )

        entrypoint, plugin_args, entrypoint_args = cl.build_entrypoint_invocation(
            args, ["fix the bug"], tmp_path, local_model=choice,
        )

        assert entrypoint == "claude"
        assert "--dangerously-skip-permissions" in entrypoint_args
        assert "--model" in entrypoint_args
        assert entrypoint_args[entrypoint_args.index("--model") + 1] == "unsloth/Qwen4-35B"
        settings = json.loads(plugin_args[plugin_args.index("--settings") + 1])
        assert settings["advisorModel"] == ""
        assert settings["autoCompactWindow"] == 160000

    def test_should_allow_no_skip_to_override_open_model_default_permissions(self, cl, tmp_path):
        choice = cl.OpenModel(
            provider="ollama",
            provider_name="Ollama",
            model_id="qwen3-coder",
            display_name="Qwen 3 Coder",
            base_url="http://host.docker.internal:11434",
        )
        args = SimpleNamespace(
            paths=[], files=[], excludes=[], no_skip=True, skip=False,
            opencode=False, agy=False, hermes=False, resume=None, all_projects=False,
            rm=None, convert=False, opt_in=[], autocompact=None, local=choice.spec,
        )

        _entrypoint, _plugin_args, entrypoint_args = cl.build_entrypoint_invocation(
            args, [], tmp_path, local_model=choice,
        )

        assert "--permission-mode" in entrypoint_args
        assert "manual" in entrypoint_args
        assert "--dangerously-skip-permissions" not in entrypoint_args

    @pytest.mark.parametrize("bad_flag", ["-o", "-g", "-m", "--rm", "--convert"])
    def test_should_reject_local_combined_with_incompatible_flags(self, cl, monkeypatch, bad_flag):
        monkeypatch.setattr(sys, "argv", ["cl", "-l", bad_flag])

        with pytest.raises(SystemExit, match="2"):
            cl.main()

    def test_should_wire_open_model_into_docker_compose_without_leaking_token_in_argv(self, cl, tmp_path, monkeypatch):
        project = tmp_path / "proj"
        project.mkdir()
        root = cl.OPENCODE_ROOT
        sync_script = root / "opencode" / "workspace" / ".claude" / "scripts" / "sync-local-models"
        sync_script.parent.mkdir(parents=True)
        sync_script.write_text("#!/bin/sh\n")
        self._write_config(root, self._sample_providers())
        monkeypatch.chdir(project)
        monkeypatch.delenv("UNSLOTH_MAC_API", raising=False)
        monkeypatch.setattr(cl, "_port_is_open", lambda host, port: (host, port) == ("127.0.0.1", 8888))
        monkeypatch.setattr(cl.envify, "values_via_shell", lambda _keys, _env: {"UNSLOTH_MAC_API": "secret-tok"})
        monkeypatch.setattr(cl, "warn_if_offline", lambda: None)
        monkeypatch.setattr(cl, "warn_if_sync_failing", lambda: None)
        monkeypatch.setattr(cl, "build_dotfiles_volume_args", lambda: [])
        monkeypatch.setattr(cl, "LEONARDO_COMMONS", tmp_path / "absent1")
        monkeypatch.setattr(cl, "LEONARDO_AI", tmp_path / "absent2")
        monkeypatch.setattr(cl, "KEYGUARD", tmp_path / "absent3")
        monkeypatch.setattr(cl, "DESKTOP", tmp_path / "absent4")
        monkeypatch.setattr(cl, "DOWNLOADS", tmp_path / "absent5")
        monkeypatch.setattr(cl, "MAC_INBOX", tmp_path / "absent6")
        recorded = []

        def fake_run(cmd, **kwargs):
            recorded.append((cmd, kwargs.get("env")))
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        monkeypatch.setattr(cl, "run", fake_run)
        monkeypatch.setattr(sys, "argv", ["cl", "-l", "Qwen4-35B"])

        with pytest.raises(SystemExit, match="0"):
            cl.main()

        sync_calls = [(cmd, env) for cmd, env in recorded if cmd == [str(sync_script)]]
        compose_calls = [(cmd, env) for cmd, env in recorded if cmd[:2] == ["docker", "compose"]]
        assert len(sync_calls) == 1
        assert len(compose_calls) == 1
        compose_cmd, compose_env = compose_calls[0]
        assert compose_env["ANTHROPIC_BASE_URL"] == "http://host.docker.internal:8888"
        assert compose_env["ANTHROPIC_AUTH_TOKEN"] == "secret-tok"
        assert compose_env["ANTHROPIC_DEFAULT_SONNET_MODEL"] == "unsloth/Qwen4-35B"
        assert "secret-tok" not in compose_cmd
        assert "--dangerously-skip-permissions" in compose_cmd
        assert "claude" in compose_cmd
        assert "--model" in compose_cmd
        assert compose_cmd[compose_cmd.index("--model") + 1] == "unsloth/Qwen4-35B"

    def test_should_preserve_cwd_in_run_in_place_under_print_mode(self, cl, tmp_path, monkeypatch):
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        worktree = tmp_path / "worktree"
        worktree.mkdir()
        monkeypatch.chdir(worktree)
        monkeypatch.setattr(cl, "CONTAINER_WORKSPACE", workspace)
        monkeypatch.setattr(cl.shutil, "which", lambda _name: "/usr/bin/claude")
        seen_cwd = []

        def fake_tracked(_cmd, _record, env=None):
            seen_cwd.append(Path.cwd())
            return 0

        monkeypatch.setattr(cl, "_run_tracked", fake_tracked)
        monkeypatch.setattr(cl, "note_when_nothing_to_resume", lambda *_: None)

        with pytest.raises(SystemExit, match="0"):
            cl.run_in_place("claude", [], ["--print", "hello"])

        assert seen_cwd == [worktree]
