import pytest

DOCKER_MOCK = 'printf "%s\\n" "$@" > "$DOCKER_LOG"'


@pytest.fixture
def hsamba(run_cli, tmp_path):
    docker_log = tmp_path / "docker.log"

    def _run(lan_address="192.0.2.10", **env):
        return run_cli(
            "hsamba",
            env_extra={"DOCKER_LOG": str(docker_log), "HSAMBA_BIND": "", "HSAMBA_PASSWORD": "", **env},
            mock_bins={
                "docker": DOCKER_MOCK,
                "ipconfig": f'echo "{lan_address}"',
                "openssl": "echo generated-secret",
            },
        )
    _run.docker_args = lambda: docker_log.read_text().splitlines()
    _run.started_docker = docker_log.exists
    return _run


def should_publish_both_ports_on_the_lan_address_only(hsamba):
    result = hsamba()

    assert result.returncode == 0, result.stderr
    assert "192.0.2.10:4139:139" in hsamba.docker_args()
    assert "192.0.2.10:4445:445" in hsamba.docker_args()


def should_refuse_guests(hsamba):
    hsamba()

    assert "mac-home-samba;/mount;yes;no;no;all;none;admin" in hsamba.docker_args()


def should_print_the_password_it_generated(hsamba):
    result = hsamba()

    assert "admin;generated-secret" in hsamba.docker_args()
    assert "Password: generated-secret" in result.stdout


def should_use_a_fixed_password_without_printing_it(hsamba):
    result = hsamba(HSAMBA_PASSWORD="my-own")

    assert "admin;my-own" in hsamba.docker_args()
    assert "my-own" not in result.stdout


def should_start_nothing_when_no_address_is_known(hsamba):
    result = hsamba(lan_address="")

    assert result.returncode == 1
    assert "HSAMBA_BIND" in result.stderr
    assert not hsamba.started_docker()
