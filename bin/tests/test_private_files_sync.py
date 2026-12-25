from __future__ import annotations

import hashlib
import os
import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

BIN_DIR = Path(__file__).parent.parent
SSH, RESOLVER, KRB5, POWERSHELL = (
    "PRIVATE_SSH_CONFIG", "PRIVATE_RESOLVER_LEONARDO", "PRIVATE_KRB5_CONF", "PRIVATE_POWERSHELL")
TRICKY = 'Host alpha\n  HostName "a b"\n  RemoteCommand echo $HOME \\n\n'

# Stands in for envify and the keyguard behind it: sourced to read, run to store.
FAKE_ENVIFY = r'''
if [[ "$1" == "--set" ]]; then
    echo "$*" >>"$FAKE_KEYGUARD/calls"
    if [[ -e "$FAKE_KEYGUARD/deny" ]]; then echo "Error: denied" >&2; exit 1; fi
    cat >"$FAKE_KEYGUARD/$2"
    echo "Stored $2" >&2
    exit 0
fi
echo "get $*" >>"$FAKE_KEYGUARD/calls"
[[ -e "$FAKE_KEYGUARD/deny" ]] && return 1
for name in "$@"; do
    [[ -f "$FAKE_KEYGUARD/$name" ]] || return 1
    export "$name=$(cat "$FAKE_KEYGUARD/$name")"
done
'''


@pytest.fixture
def mac(tmp_path, run_cli):
    home, keyguard, resolver_dir = tmp_path / "home", tmp_path / "keyguard", tmp_path / "resolver"
    files = {
        SSH: home / ".ssh" / "config.d" / "50-private.conf",
        RESOLVER: resolver_dir / "leonardo.local",
        KRB5: home / ".krb5.conf",
        POWERSHELL: home / "dotfiles" / "powershell" / ".config" / "powershell" / "modules" / "Private.ps1",
    }
    env = {"HOME": str(home), "DOTFILESPATH": str(home / "dotfiles"), "PRIVATE_RESOLVER_DIR": str(resolver_dir),
           "XDG_STATE_HOME": str(home / "state"), "FAKE_KEYGUARD": str(keyguard)}
    keyguard.mkdir()
    for name, path in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"content of {name}\n")
        (keyguard / name).write_text(f"content of {name}")
    calls = keyguard / "calls"

    def sync():
        calls.write_text("")
        return run_cli("private-files-sync", env_extra=env, mock_bins={"envify": FAKE_ENVIFY})

    return SimpleNamespace(files=files, keyguard=keyguard, env=env, sync=sync,
                           calls=lambda: calls.read_text().splitlines(),
                           state=home / "state" / "private-files-sync" / "hashes")


@pytest.fixture
def synced(mac):
    result = mac.sync()
    assert result.returncode == 0, result.stderr
    return mac


def recorded(mac):
    return dict(line.split("|") for line in mac.state.read_text().splitlines())


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def should_read_once_and_store_nothing_on_a_first_run_where_the_copies_match(mac):
    result = mac.sync()

    assert result.returncode == 0, result.stderr
    assert mac.calls() == [f"get {SSH} {RESOLVER} {KRB5} {POWERSHELL}"]
    assert recorded(mac) == {name: sha256(path) for name, path in mac.files.items()}
    assert stat.S_IMODE(mac.state.stat().st_mode) == 0o600


def should_store_only_the_file_that_differs_on_a_first_run(mac):
    mac.files[KRB5].write_text("edited before the first run\n")

    result = mac.sync()

    assert result.returncode == 0, result.stderr
    assert mac.calls()[1:] == [f"--set {KRB5}"]
    assert (mac.keyguard / KRB5).read_text() == "edited before the first run\n"


def should_record_nothing_when_the_first_read_is_denied(mac):
    (mac.keyguard / "deny").touch()

    result = mac.sync()

    assert result.returncode == 1
    assert not mac.state.exists()
    assert len(result.stderr.splitlines()) == 1


def should_stay_silent_and_ask_nothing_when_nothing_changed(synced):
    result = synced.sync()

    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert synced.calls() == []


def should_store_a_changed_file_as_it_is_and_name_it_without_showing_it(synced):
    synced.files[SSH].write_text(TRICKY)

    result = synced.sync()

    assert result.returncode == 0, result.stderr
    assert synced.calls() == [f"--set {SSH}"]
    assert (synced.keyguard / SSH).read_text() == TRICKY
    assert len(result.stdout.splitlines()) == 1
    assert SSH in result.stdout
    assert "alpha" not in result.stdout + result.stderr
    assert recorded(synced)[SSH] == sha256(synced.files[SSH])
    assert synced.sync().stdout == ""


def should_keep_the_old_record_and_try_again_after_a_denied_store(synced):
    before = recorded(synced)
    synced.files[SSH].write_text(TRICKY)
    (synced.keyguard / "deny").touch()

    denied = synced.sync()

    assert denied.returncode == 1
    assert len(denied.stderr.splitlines()) == 1
    assert SSH in denied.stderr
    assert recorded(synced) == before

    (synced.keyguard / "deny").unlink()
    assert synced.sync().returncode == 0
    assert (synced.keyguard / SSH).read_text() == TRICKY


@pytest.mark.parametrize("break_file", [Path.unlink, lambda path: path.write_text("")], ids=["missing", "empty"])
def should_never_store_a_missing_or_empty_file(synced, break_file):
    break_file(synced.files[KRB5])

    result = synced.sync()

    assert result.returncode == 0, result.stderr
    assert synced.calls() == []
    assert "setup restores it" in result.stdout
    assert (synced.keyguard / KRB5).read_text() == f"content of {KRB5}"


def should_restore_missing_and_empty_files_and_leave_the_others(mac, tmp_path):
    fake = Path(mac.env["DOTFILESPATH"]) / "bin" / "envify"
    fake.parent.mkdir()
    fake.write_text(FAKE_ENVIFY)
    (mac.keyguard / "calls").write_text("")
    mac.files[SSH].unlink()
    mac.files[KRB5].write_text("")
    mac.files[RESOLVER].write_text("edited here\n")

    result = subprocess.run(["/bin/bash", "-c", 'set -e; source "$1/privatefileslib.sh"; pf_restore', "_", str(BIN_DIR)],
                            capture_output=True, text=True, env={**os.environ, **mac.env})

    assert result.returncode == 0, result.stderr
    assert mac.files[SSH].read_text() == f"content of {SSH}\n"
    assert mac.files[KRB5].read_text() == f"content of {KRB5}\n"
    assert mac.files[RESOLVER].read_text() == "edited here\n"


def should_not_stop_superocd_when_the_sync_fails(tmp_path):
    steps = "sshkeyadd git ocd tmux-agent webterminalupdate devbox-drive rmraycastclipboard rmmac"
    script = f'''
        source "$1"
        for step in {steps}; do eval "$step() {{ :; }}"; done
        private-files-sync() {{ return 1; }}
        rm_old_gitlab_builds() {{ echo reached the end; }}
        _superocd_mac_start
    '''
    functions = BIN_DIR.parent / "bash" / ".bashrc.d" / "20-functions.sh"

    result = subprocess.run(["bash", "-c", script, "_", str(functions)], capture_output=True, text=True,
                            env={**os.environ, "CUSTOM_BIN_DIR": str(tmp_path), "DOTFILESPATH": str(tmp_path)})

    assert result.stdout.strip() == "reached the end", result.stderr
