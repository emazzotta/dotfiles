import shutil

import pytest

SCRIPT = "leonardo_credentials_delete"

SECURITY_MOCK = '''
echo "security $*" >> "$STATE/calls"
command="$1"; shift
account=""; service=""; wants_secret=false
while [ $# -gt 0 ]; do
    case "$1" in
        -a) account="$2"; shift ;;
        -s) service="$2"; shift ;;
        -w) wants_secret=true ;;
    esac
    shift
done
item="$STATE/item-$account@$service"
case "$command" in
    show-keychain-info) [ ! -e "$STATE/locked" ] || exit 36 ;;
    unlock-keychain) /bin/rm -f "$STATE/locked" ;;
    find-generic-password)
        [ -e "$item" ] || exit 44
        [ "$wants_secret" = false ] || cat "$item"
        ;;
    delete-generic-password) /bin/rm "$item" 2>/dev/null || exit 44 ;;
    find-internet-password) [ -s "$STATE/internet-$service" ] || exit 44 ;;
    delete-internet-password) sed -i.bak 1d "$STATE/internet-$service" ;;
esac
'''

MOUNT_MOCK = '[ ! -e "$STATE/mounted" ] || echo "//first.last@192.168.5.155/Daten on $HOME/Daten (smbfs)"'
UMOUNT_MOCK = 'echo "umount $*" >> "$STATE/calls"; /bin/rm -f "$STATE/mounted"'
SCUTIL_MOCK = '''
echo "scutil $*" >> "$STATE/calls"
[ "$2" != status ] || [ ! -e "$STATE/vpn" ] || echo Connected
'''
SUDO_MOCK = 'echo "sudo $*" >> "$STATE/calls"; "$@"'
MACOSVPN_MOCK = '/bin/rm -f "$STATE/vpn"'

STORED_ITEMS = {
    "LeonardoActiveDirectoryUsername@LeonardoActiveDirectoryUsername": "first.last",
    "first.last@LeonardoActiveDirectory:first.last": "ad-password",
    "LeonardoVPNSecret@VPN:LeonardoVPNSecret": "vpn-secret",
}


@pytest.fixture
def mac(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    home = tmp_path / "home"
    (home / "Daten").mkdir(parents=True)
    return state, home


def store_everything(state):
    for name, value in STORED_ITEMS.items():
        (state / f"item-{name}").write_text(value)
    (state / "internet-192.168.5.155").write_text("one\ntwo\n")
    (state / "mounted").touch()
    (state / "vpn").touch()


@pytest.fixture
def run_delete(run_cli, mac):
    state, home = mac

    def _run(args=("--yes",), stdin=None, with_macosvpn=True):
        mocks = {
            "security": SECURITY_MOCK,
            "mount": MOUNT_MOCK,
            "umount": UMOUNT_MOCK,
            "scutil": SCUTIL_MOCK,
            "sudo": SUDO_MOCK,
        }
        if with_macosvpn:
            mocks["macosvpn"] = MACOSVPN_MOCK
        return run_cli(SCRIPT, list(args), env_extra={"STATE": str(state), "HOME": str(home)},
                       mock_bins=mocks, stdin=stdin, isolate_path=True)
    return _run


def calls(state):
    path = state / "calls"
    return path.read_text() if path.exists() else ""


class TestLeonardoCredentialsDelete:
    def should_delete_every_stored_credential_and_the_vpn_configuration(self, run_delete, mac):
        state, home = mac
        store_everything(state)

        result = run_delete()

        assert result.returncode == 0, result.stdout + result.stderr
        assert not list(state.glob("item-*"))
        assert (state / "internet-192.168.5.155").read_text() == ""
        assert not (state / "vpn").exists()
        assert "sudo macosvpn delete --name LeonardoVPN" in calls(state)
        assert not (state / "mounted").exists()
        assert not (home / "Daten").exists()

    def should_succeed_when_nothing_is_stored(self, run_delete, mac):
        state, _ = mac

        result = run_delete()

        assert result.returncode == 0, result.stdout + result.stderr
        assert "delete-generic-password" not in calls(state)
        assert "macosvpn" not in calls(state)

    def should_keep_a_drive_mount_point_that_holds_files(self, run_delete, mac):
        _, home = mac
        (home / "Daten" / "notes.txt").write_text("local file")

        result = run_delete()

        assert result.returncode == 0, result.stdout + result.stderr
        assert (home / "Daten" / "notes.txt").exists()

    def should_unlock_a_locked_keychain_before_deleting(self, run_delete, mac):
        state, _ = mac
        store_everything(state)
        (state / "locked").touch()

        result = run_delete()

        assert result.returncode == 0, result.stdout + result.stderr
        assert calls(state).index("unlock-keychain") < calls(state).index("delete-generic-password")

    @pytest.mark.skipif(shutil.which("macosvpn") is not None, reason="a real macosvpn is installed")
    def should_still_delete_the_keychain_items_and_fail_when_macosvpn_is_missing(self, run_delete, mac):
        state, _ = mac
        store_everything(state)

        result = run_delete(with_macosvpn=False)

        assert result.returncode == 1
        assert "System Settings > VPN" in result.stderr
        assert not list(state.glob("item-*"))

    def should_delete_nothing_without_a_terminal_or_yes(self, run_delete, mac):
        state, _ = mac
        store_everything(state)

        result = run_delete(args=())

        assert result.returncode == 1
        assert "--yes" in result.stderr
        assert len(list(state.glob("item-*"))) == len(STORED_ITEMS)
        assert "umount" not in calls(state)

    def should_show_usage_without_touching_the_keychain(self, run_delete, mac):
        state, _ = mac

        result = run_delete(args=("--help",))

        assert result.returncode == 0
        assert "--yes" in result.stdout
        assert calls(state) == ""
