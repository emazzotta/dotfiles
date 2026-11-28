import hashlib
import json

import pytest

ONE_STEP = [{"command": "version"}]
MAX_PLAN_STEPS = 64


@pytest.fixture
def plan_dir(tmp_path):
    directory = tmp_path / "plans"
    directory.mkdir()
    return directory


@pytest.fixture
def bridge(run_cli, tmp_path, plan_dir):
    calls = tmp_path / "agent-desktop.calls"

    def _run(body, args=None, mock_body=None):
        record = f'printf "%s\\n" "$@" > "{calls}"'
        return run_cli("agent-desktop-bridge", args=args, stdin=body,
                       env_extra={"AGENT_DESKTOP_PLAN_DIR": str(plan_dir)},
                       mock_bins={"agent-desktop": mock_body or record})
    _run.calls = lambda: calls.read_text().splitlines() if calls.exists() else None
    return _run


@pytest.fixture
def stage(plan_dir):
    def _stage(plan, content=None):
        raw = json.dumps(plan).encode()
        digest = hashlib.sha256(raw).hexdigest()[:16]
        (plan_dir / f"{digest}.json").write_bytes(raw if content is None else content)
        return digest
    return _stage


class TestAgentDesktopBridge:
    @pytest.mark.parametrize("body", ["", "\n", "   \n"])
    def should_ask_for_a_command_when_the_body_is_empty(self, bridge, body):
        result = bridge(body)

        assert result.returncode == 1
        assert "agent-desktop arguments required in POST body" in result.stderr
        assert bridge.calls() is None

    @pytest.mark.parametrize("body", [
        "snapshot --app 'System Settings' -i\n",
        'snapshot --app "System Settings" -i',
    ])
    def should_split_the_body_into_arguments_like_a_shell(self, bridge, body):
        result = bridge(body)

        assert result.returncode == 0, result.stderr
        assert bridge.calls() == ["snapshot", "--app", "System Settings", "-i"]

    @pytest.mark.parametrize("body", [
        "permissions\nlaunch Terminal\n",
        "\n\n\n\nlaunch Terminal\n",
        "launch Terminal\n\n",
    ])
    def should_refuse_a_body_of_more_than_one_line(self, bridge, body):
        result = bridge(body)

        assert result.returncode == 1
        assert "one line" in result.stderr
        assert bridge.calls() is None

    def should_refuse_a_line_the_approval_prompt_would_cut(self, bridge):
        result = bridge("type @s1:e8 '" + "x" * 100 + "'\n")

        assert result.returncode == 1
        assert "100 characters" in result.stderr
        assert bridge.calls() is None

    def should_refuse_unbalanced_quotes(self, bridge):
        result = bridge("snapshot --app 'System Settings\n")

        assert result.returncode == 1
        assert "No closing quotation" in result.stderr
        assert bridge.calls() is None

    def should_return_the_output_and_exit_status_of_agent_desktop(self, bridge):
        result = bridge("click @s1:e8\n", mock_body='echo \'{"ok": false}\'; exit 3')

        assert result.returncode == 3
        assert result.stdout.strip() == '{"ok": false}'

    def should_print_usage_without_running_agent_desktop(self, bridge):
        result = bridge("", args=["--help"])

        assert result.returncode == 0
        assert "shell-quoted" in result.stdout
        assert bridge.calls() is None


class TestAgentDesktopBridgePlan:
    def should_run_a_plan_whose_file_matches_its_digest_as_one_batch(self, bridge, stage):
        digest = stage({"headed": False, "steps": ONE_STEP})

        result = bridge(f"plan {digest}\n")

        assert result.returncode == 0, result.stderr
        assert bridge.calls() == ["batch", '[{"command":"version"}]', "--stop-on-error"]

    def should_run_a_headed_plan_with_the_headed_flag(self, bridge, stage):
        digest = stage({"headed": True, "steps": ONE_STEP})

        result = bridge(f"plan {digest}\n")

        assert result.returncode == 0, result.stderr
        assert bridge.calls() == ["--headed", "batch", '[{"command":"version"}]', "--stop-on-error"]

    def should_refuse_a_plan_whose_content_changed_after_staging(self, bridge, stage):
        tampered = json.dumps({"headed": False, "steps": [{"command": "launch", "args": {"app": "Terminal"}}]})
        digest = stage({"headed": False, "steps": ONE_STEP}, content=tampered.encode())

        result = bridge(f"plan {digest}\n")

        assert result.returncode == 1
        assert "does not match its digest" in result.stderr
        assert bridge.calls() is None

    def should_refuse_a_plan_that_was_never_staged(self, bridge):
        result = bridge("plan 0123456789abcdef\n")

        assert result.returncode == 1
        assert "no plan 0123456789abcdef" in result.stderr
        assert bridge.calls() is None

    @pytest.mark.parametrize("digest", ["0123456789ABCDEF", "0123", "../../etc/passwd", "0123456789abcdef0"])
    def should_refuse_a_malformed_digest(self, bridge, digest):
        result = bridge(f"plan {digest}\n")

        assert result.returncode == 1
        assert "16 lowercase hex characters" in result.stderr
        assert bridge.calls() is None

    @pytest.mark.parametrize("body", ["plan\n", "plan 0123456789abcdef --headed\n"])
    def should_refuse_a_plan_call_without_exactly_one_digest(self, bridge, body):
        result = bridge(body)

        assert result.returncode == 1
        assert "usage: plan <digest>" in result.stderr
        assert bridge.calls() is None

    @pytest.mark.parametrize("plan", [
        {"headed": False, "steps": []},
        {"headed": "yes", "steps": ONE_STEP},
        {"steps": ONE_STEP},
        {"headed": False, "steps": ONE_STEP, "app": "Messages"},
        {"headed": False, "steps": ["version"]},
        {"headed": False, "steps": [{"command": "version"}] * (MAX_PLAN_STEPS + 1)},
        ONE_STEP,
    ])
    def should_refuse_a_plan_of_the_wrong_shape(self, bridge, stage, plan):
        digest = stage(plan)

        result = bridge(f"plan {digest}\n")

        assert result.returncode == 1
        assert "plan must be" in result.stderr
        assert bridge.calls() is None
