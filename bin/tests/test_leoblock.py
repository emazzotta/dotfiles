import pytest

HOST = "services.leonardo.ag"
ORIGINAL_HOSTS = "127.0.0.1 localhost\n255.255.255.255 broadcasthost\n"


@pytest.fixture
def hosts(tmp_path):
    path = tmp_path / "hosts"
    path.write_text(ORIGINAL_HOSTS)
    return path


@pytest.fixture
def leoblock(run_cli, hosts):
    def _run(script="leoblock", args=None):
        return run_cli(script, args, env_extra={"LEOBLOCK_HOSTS_FILE": str(hosts)})
    return _run


def should_add_ipv4_and_ipv6_entries_when_blocking(leoblock, hosts):
    result = leoblock()

    assert result.returncode == 0
    assert f"127.0.0.1 {HOST} # leoblock" in hosts.read_text()
    assert f"::1 {HOST} # leoblock" in hosts.read_text()


def should_keep_existing_entries_when_blocking(leoblock, hosts):
    leoblock()

    assert hosts.read_text().startswith(ORIGINAL_HOSTS)


def should_not_duplicate_entries_when_blocking_twice(leoblock, hosts):
    leoblock()
    leoblock()

    assert hosts.read_text().count(HOST) == 2


def should_restore_original_hosts_when_unblocking(leoblock, hosts):
    leoblock()

    result = leoblock("leounblock")

    assert result.returncode == 0
    assert hosts.read_text() == ORIGINAL_HOSTS


def should_leave_hosts_untouched_when_unblocking_while_not_blocked(leoblock, hosts):
    result = leoblock("leounblock")

    assert result.returncode == 0
    assert hosts.read_text() == ORIGINAL_HOSTS


def should_report_status_through_exit_code(leoblock):
    assert leoblock(args=["--status"]).returncode == 1

    leoblock()

    status = leoblock(args=["--status"])
    assert status.returncode == 0
    assert status.stdout.strip() == "blocked"


def should_reject_unknown_option_without_touching_hosts(leoblock, hosts):
    result = leoblock(args=["--nope"])

    assert result.returncode == 2
    assert hosts.read_text() == ORIGINAL_HOSTS


def should_print_usage_without_touching_hosts_when_asked_for_help(leoblock, hosts):
    result = leoblock(args=["--help"])

    assert result.returncode == 0
    assert "--unblock" in result.stdout
    assert hosts.read_text() == ORIGINAL_HOSTS
