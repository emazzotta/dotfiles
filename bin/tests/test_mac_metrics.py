import os
import plistlib

import pytest

from bin.tests.conftest import BIN_DIR

LABEL = "com.emazzotta.mac-metrics"
URL = "https://metrics.example/api/v1/import/prometheus"
TOKEN = "s3cret"
KEPT = [
    'node_cpu_seconds_total{cpu="0",mode="idle"} 5',
    "node_memory_total_bytes 3.4e+10",
    'node_filesystem_avail_bytes{device="/dev/disk3s5",mountpoint="/System/Volumes/Data"} 9',
    'node_thermal_temperature_celsius{sensor="die"} 51',
]
DROPPED = [
    "# HELP node_memory_total_bytes Memory",
    "node_memory_swap_used_bytes 1",
    'node_filesystem_avail_bytes{device="/dev/disk9",mountpoint="/Volumes/Private"} 9',
]


@pytest.fixture
def mac_metrics(run_bash, tmp_path):
    calls = tmp_path / "calls"
    sent = tmp_path / "sent"
    config = tmp_path / "config"
    loaded = tmp_path / "loaded"
    page = tmp_path / "page"
    page.write_text("\n".join(KEPT + DROPPED) + "\n")
    mocks = {
        "uname": "echo Darwin",
        "plutil": f'[ "$1" = -extract ] && echo "{URL}"; true',
        "sleep": "true",
        "node_exporter": f'echo "node_exporter $*" >> "{calls}"; exec /bin/sleep 1',
        "security": f'if [ "$1" = -i ]; then cat >> "{tmp_path}/keychain"; else [ -e "{tmp_path}/keychain" ] && echo {TOKEN}; fi',
        "launchctl": (
            f'echo "launchctl $*" >> "{calls}"\n'
            'case "$1" in\n'
            f'  print) [ -e "{loaded}" ] ;;\n'
            f'  bootstrap) touch "{loaded}" ;;\n'
            f'  bootout) rm -f "{loaded}" ;;\n'
            "esac"
        ),
        "curl": (
            f'echo "curl $*" >> "{calls}"\n'
            f'case "$*" in *127.0.0.1*) cat "{page}"; exit ;; esac\n'
            f'while [ $# -gt 0 ]; do [ "$1" = -K ] && cat "$2" >| "{config}"; shift; done\n'
            f'cat >| "{sent}"'
        ),
    }

    def _run(*args):
        result = run_bash("mac-metrics", list(args), env_extra={"HOME": str(tmp_path)}, mock_bins=mocks, isolate_path=True)
        return result, calls.read_text() if calls.exists() else ""

    _run.sent, _run.config, _run.loaded = sent, config, loaded
    _run.keychain = tmp_path / "keychain"
    _run.plist = tmp_path / "Library" / "LaunchAgents" / f"{LABEL}.plist"
    return _run


class TestPush:
    def should_send_only_the_listed_series(self, mac_metrics):
        mac_metrics.loaded.touch()
        mac_metrics.keychain.touch()

        result, _ = mac_metrics("status")

        assert result.returncode == 0, result.stderr
        assert mac_metrics.sent.read_text().splitlines() == KEPT

    def should_keep_the_token_out_of_the_process_list(self, mac_metrics):
        mac_metrics.loaded.touch()
        mac_metrics.keychain.touch()

        _, calls = mac_metrics("status")

        assert TOKEN not in calls
        assert mac_metrics.config.read_text() == f'header = "Authorization: Bearer {TOKEN}"\n'

    def should_fail_without_a_stored_token(self, mac_metrics):
        mac_metrics.loaded.touch()

        result, _ = mac_metrics("status")

        assert result.returncode == 1
        assert not mac_metrics.sent.exists()


class TestServe:
    def should_let_the_exporter_listen_on_the_loopback_address_only(self, mac_metrics):
        _, calls = mac_metrics("serve", URL)

        assert "--web.listen-address=127.0.0.1:19100" in calls


class TestInstall:
    @pytest.mark.parametrize("url", ["", "http://metrics.example/x", "https://metrics.example/x?<y>"])
    def should_refuse_a_url_that_is_not_plain_https(self, mac_metrics, url):
        result, calls = mac_metrics("install", url)

        assert result.returncode == 2
        assert calls == ""

    def should_run_serve_from_a_launch_agent_that_holds_no_token(self, mac_metrics, tmp_path, monkeypatch):
        monkeypatch.setenv("MACBOOK_METRICS_PUSH_TOKEN", TOKEN)

        result, calls = mac_metrics("install", URL)

        assert result.returncode == 0, result.stderr
        spec = plistlib.loads(mac_metrics.plist.read_bytes())
        assert spec["ProgramArguments"] == ["/bin/zsh", "-c", 'exec "$0" serve "$1"', str((BIN_DIR / "mac-metrics").resolve()), URL]
        assert TOKEN not in mac_metrics.plist.read_text()
        assert TOKEN in mac_metrics.keychain.read_text()
        assert f"launchctl bootstrap gui/{os.getuid()} {mac_metrics.plist}" in calls


class TestUninstall:
    def should_remove_the_agent(self, mac_metrics):
        mac_metrics.loaded.touch()
        mac_metrics.plist.parent.mkdir(parents=True)
        mac_metrics.plist.touch()

        result, _ = mac_metrics("uninstall")

        assert result.returncode == 0
        assert not mac_metrics.plist.exists()
        assert not mac_metrics.loaded.exists()
