from __future__ import annotations

import json
import os
import pty
import subprocess

import pytest

from bin.tests.conftest import BIN_DIR, marker_mocks


def tailscale_status(peers: dict | None = None, backend_state: str = "Running") -> str:
    return json.dumps({
        "BackendState": backend_state,
        "Peer": peers if peers is not None else {},
    })


SAMPLE_PEERS = {
    "peer-ch": {
        "HostName": "vpn-exit-ch-1",
        "DNSName": "vpn-exit-ch-1.example.ts.net.",
        "ExitNodeOption": True,
        "ExitNode": True,
        "Online": True,
    },
    "peer-bd": {
        "HostName": "vpn-exit-bd-1",
        "DNSName": "vpn-exit-bd-1.example.ts.net.",
        "ExitNodeOption": True,
        "ExitNode": False,
        "Online": True,
    },
    "peer-office": {
        "HostName": "office-exit",
        "DNSName": "",
        "ExitNodeOption": True,
        "ExitNode": False,
        "Online": False,
    },
    "peer-plain": {
        "HostName": "plain-server",
        "DNSName": "plain-server.example.ts.net.",
        "ExitNodeOption": False,
        "ExitNode": False,
        "Online": True,
    },
}


def tailscale_mock(tmp_path, status_json: str) -> str:
    status_file = tmp_path / "status.json"
    status_file.write_text(status_json)
    calls_file = tmp_path / "calls"
    return (
        'case "$1" in\n'
        f'  status) cat "{status_file}" ;;\n'
        f'  *) printf "tailscale %s\\n" "$*" >> "{calls_file}" ;;\n'
        'esac'
    )


def calls(tmp_path) -> list[str]:
    calls_file = tmp_path / "calls"
    return calls_file.read_text().splitlines() if calls_file.exists() else []


def run_on_terminal(tmp_path, args: list[str], mocks: dict[str, str]) -> subprocess.CompletedProcess:
    mock_dir = tmp_path / "mock_bin"
    mock_dir.mkdir(exist_ok=True)
    for name, body in mocks.items():
        script = mock_dir / name
        script.write_text(f"#!/bin/bash\n{body}\n")
        script.chmod(0o755)
    env = {**os.environ, "PATH": f"{mock_dir}:{BIN_DIR}:{os.environ['PATH']}"}
    leader, follower = pty.openpty()
    try:
        return subprocess.run(
            [str(BIN_DIR / "exnd"), *args],
            stdin=follower,
            stdout=follower,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            timeout=15,
        )
    finally:
        os.close(leader)
        os.close(follower)


class TestHelpAndArgs:
    @pytest.mark.parametrize("flag", ["-h", "--help"])
    def should_print_usage_without_calling_tailscale(self, run_cli, tmp_path, flag):
        mocks = marker_mocks(tmp_path, "tailscale", "jq")

        result = run_cli("exnd", [flag], mock_bins=mocks, isolate_path=True)

        assert result.returncode == 0
        assert "--list" in result.stdout
        assert not (tmp_path / "calls").exists()

    def should_reject_unknown_option_with_exit_2(self, run_cli, tmp_path):
        mocks = marker_mocks(tmp_path, "tailscale")

        result = run_cli("exnd", ["--bogus"], mock_bins=mocks, isolate_path=True)

        assert result.returncode == 2
        assert "Unknown option" in result.stderr
        assert not (tmp_path / "calls").exists()

    def should_reject_extra_arguments_after_off(self, run_cli, tmp_path):
        mocks = marker_mocks(tmp_path, "tailscale")

        result = run_cli("exnd", ["off", "extra"], mock_bins=mocks, isolate_path=True)

        assert result.returncode == 2
        assert not (tmp_path / "calls").exists()


class TestListAndOff:
    @pytest.mark.parametrize("args", [["-l"], ["--list"], []])
    def should_list_only_exit_nodes_marking_active_and_offline(self, run_cli, tmp_path, args):
        mocks = {"tailscale": tailscale_mock(tmp_path, tailscale_status(SAMPLE_PEERS))}

        result = run_cli("exnd", args, mock_bins=mocks, isolate_path=True, stdin="")

        assert result.returncode == 0, result.stderr
        assert "plain-server" not in result.stdout
        assert "* vpn-exit-ch-1" in result.stdout
        assert "  vpn-exit-bd-1" in result.stdout
        assert "  office-exit (offline)" in result.stdout

    def should_report_when_no_exit_nodes_are_available(self, run_cli, tmp_path):
        mocks = {"tailscale": tailscale_mock(tmp_path, tailscale_status({}))}

        result = run_cli("exnd", ["--list"], mock_bins=mocks, isolate_path=True)

        assert result.returncode == 0
        assert "No exit nodes available" in result.stdout

    def should_clear_exit_node_on_off(self, run_cli, tmp_path):
        mocks = {"tailscale": tailscale_mock(tmp_path, tailscale_status(SAMPLE_PEERS))}

        result = run_cli("exnd", ["off"], mock_bins=mocks, isolate_path=True)

        assert result.returncode == 0, result.stderr
        assert calls(tmp_path) == ["tailscale set --exit-node="]
        assert "Exit node cleared" in result.stdout

    def should_fail_when_tailscale_is_not_running(self, run_cli, tmp_path):
        mocks = {"tailscale": tailscale_mock(tmp_path, tailscale_status({}, backend_state="Stopped"))}

        result = run_cli("exnd", ["--list"], mock_bins=mocks, isolate_path=True)

        assert result.returncode == 1
        assert "not connected" in result.stderr


class TestQuerySelection:
    @pytest.mark.parametrize("query, expected", [
        (["bd"], "vpn-exit-bd-1"),
        (["BD"], "vpn-exit-bd-1"),
        (["vpn", "ch"], "vpn-exit-ch-1"),
        (["office"], "office-exit"),
    ])
    def should_set_unique_substring_match(self, run_cli, tmp_path, query, expected):
        mocks = {"tailscale": tailscale_mock(tmp_path, tailscale_status(SAMPLE_PEERS))}

        result = run_cli("exnd", query, mock_bins=mocks, isolate_path=True, stdin="")

        assert result.returncode == 0, result.stderr
        assert calls(tmp_path) == [f"tailscale set --exit-node={expected}"]

    def should_prefer_exact_match_over_longer_prefix(self, run_cli, tmp_path):
        peers = {
            "a": {"HostName": "ch", "DNSName": "ch.example.ts.net.", "ExitNodeOption": True, "ExitNode": False, "Online": True},
            "b": {"HostName": "ch-2", "DNSName": "ch-2.example.ts.net.", "ExitNodeOption": True, "ExitNode": False, "Online": True},
        }
        mocks = {"tailscale": tailscale_mock(tmp_path, tailscale_status(peers))}

        result = run_cli("exnd", ["ch"], mock_bins=mocks, isolate_path=True, stdin="")

        assert result.returncode == 0, result.stderr
        assert calls(tmp_path) == ["tailscale set --exit-node=ch"]

    def should_treat_query_literally_without_regex_metacharacters(self, run_cli, tmp_path):
        mocks = {"tailscale": tailscale_mock(tmp_path, tailscale_status(SAMPLE_PEERS))}

        result = run_cli("exnd", ["bd.1"], mock_bins=mocks, isolate_path=True, stdin="")

        assert result.returncode == 1
        assert "No exit node matching 'bd.1'" in result.stderr
        assert not (tmp_path / "calls").exists()

    def should_fail_when_multiple_nodes_match_non_interactively(self, run_cli, tmp_path):
        mocks = {"tailscale": tailscale_mock(tmp_path, tailscale_status(SAMPLE_PEERS))}

        result = run_cli("exnd", ["vpn"], mock_bins=mocks, isolate_path=True, stdin="")

        assert result.returncode == 1
        assert "Multiple exit nodes match 'vpn'" in result.stderr
        assert "vpn-exit-bd-1" in result.stderr
        assert "vpn-exit-ch-1" in result.stderr
        assert not (tmp_path / "calls").exists()

    def should_list_available_nodes_when_no_node_matches(self, run_cli, tmp_path):
        mocks = {"tailscale": tailscale_mock(tmp_path, tailscale_status(SAMPLE_PEERS))}

        result = run_cli("exnd", ["nonexistent"], mock_bins=mocks, isolate_path=True, stdin="")

        assert result.returncode == 1
        assert "No exit node matching 'nonexistent'" in result.stderr
        assert "vpn-exit-bd-1" in result.stderr


class TestInteractivePicker:
    def should_place_off_first_when_active_and_apply_picked_node(self, tmp_path):
        menu_capture = tmp_path / "menu.txt"
        mocks = {
            "tailscale": tailscale_mock(tmp_path, tailscale_status(SAMPLE_PEERS)),
            "picker": f'cat > "{menu_capture}"; echo "vpn-exit-bd-1"',
        }

        result = run_on_terminal(tmp_path, [], mocks)

        assert result.returncode == 0, result.stderr
        lines = menu_capture.read_text().splitlines()
        assert lines[0].startswith("off ")
        assert "vpn-exit-ch-1  [active]" in lines
        assert "office-exit  [offline]" in lines
        assert calls(tmp_path) == ["tailscale set --exit-node=vpn-exit-bd-1"]

    def should_clear_exit_node_when_off_is_picked(self, tmp_path):
        mocks = {
            "tailscale": tailscale_mock(tmp_path, tailscale_status(SAMPLE_PEERS)),
            "picker": 'cat >/dev/null; echo "off  [clear exit node]"',
        }

        result = run_on_terminal(tmp_path, [], mocks)

        assert result.returncode == 0, result.stderr
        assert calls(tmp_path) == ["tailscale set --exit-node="]

    def should_do_nothing_when_picker_is_cancelled(self, tmp_path):
        mocks = {
            "tailscale": tailscale_mock(tmp_path, tailscale_status(SAMPLE_PEERS)),
            "picker": "cat >/dev/null; exit 1",
        }

        result = run_on_terminal(tmp_path, [], mocks)

        assert result.returncode == 0, result.stderr
        assert calls(tmp_path) == []

    def should_disambiguate_multiple_query_matches_through_picker(self, tmp_path):
        menu_capture = tmp_path / "menu.txt"
        mocks = {
            "tailscale": tailscale_mock(tmp_path, tailscale_status(SAMPLE_PEERS)),
            "picker": f'cat > "{menu_capture}"; echo "vpn-exit-bd-1"',
        }

        result = run_on_terminal(tmp_path, ["vpn"], mocks)

        assert result.returncode == 0, result.stderr
        lines = menu_capture.read_text().splitlines()
        assert len(lines) == 2
        assert all("vpn-exit" in line for line in lines)
        assert calls(tmp_path) == ["tailscale set --exit-node=vpn-exit-bd-1"]


class TestComplete:
    def should_complete_off_and_exit_nodes_for_first_argument(self, run_cli, tmp_path):
        mocks = {"tailscale": tailscale_mock(tmp_path, tailscale_status(SAMPLE_PEERS))}

        result = run_cli("exnd", ["--complete"], mock_bins=mocks, isolate_path=True)

        assert result.returncode == 0
        assert result.stdout.splitlines() == [
            "off",
            "office-exit",
            "vpn-exit-bd-1",
            "vpn-exit-ch-1",
        ]

    def should_print_nothing_for_subsequent_arguments(self, run_cli, tmp_path):
        mocks = {"tailscale": tailscale_mock(tmp_path, tailscale_status(SAMPLE_PEERS))}

        result = run_cli("exnd", ["--complete", "bd"], mock_bins=mocks, isolate_path=True)

        assert result.returncode == 0
        assert result.stdout == ""

    def should_exit_zero_silently_when_tailscale_is_stopped(self, run_cli, tmp_path):
        mocks = {"tailscale": tailscale_mock(tmp_path, tailscale_status({}, backend_state="Stopped"))}

        result = run_cli("exnd", ["--complete"], mock_bins=mocks, isolate_path=True)

        assert result.returncode == 0
        assert result.stdout == ""
        assert result.stderr == ""
