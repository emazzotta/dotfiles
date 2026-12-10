from __future__ import annotations

import os
import pty
import shutil
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import pytest

from bin.tests.conftest import BIN_DIR

PWCOMPRESS_MOCK: Final = 'touch "${DESKDIR}/MPC.7z"'
GUM_LOG_SNIPPET: Final = 'printf "%s\\n" "$@" > "$GUM_LOG"'
TTY_TIMEOUT_SECONDS: Final = 5
ESSENTIAL_TOOLS: Final = ("bash", "dirname", "mkdir", "date", "touch")


@dataclass(frozen=True)
class MpcEnv:
    desk: Path
    gdrive: Path
    source: Path
    archive: Path
    gum_log: Path

    def env_vars(self) -> dict[str, str]:
        return {
            "DESKDIR": str(self.desk),
            "GDRIVEDIR": str(self.gdrive),
            "GUM_LOG": str(self.gum_log),
        }


@pytest.fixture
def mpc_env(tmp_path: Path) -> MpcEnv:
    desk = tmp_path / "Desktop"
    gdrive = tmp_path / "Google_Drive"
    source = desk / "MPC"
    source.mkdir(parents=True)
    (source / "secret.txt").write_text("payload")
    archive = gdrive / "Dokumente" / "Zipped_PW" / "MPC.7z"
    return MpcEnv(
        desk=desk,
        gdrive=gdrive,
        source=source,
        archive=archive,
        gum_log=tmp_path / "gum.log",
    )


def write_mock_bins(mock_dir: Path, mock_bins: dict[str, str]) -> None:
    mock_dir.mkdir(exist_ok=True)
    for name, body in mock_bins.items():
        script = mock_dir / name
        script.write_text(f"#!/bin/bash\n{body}\n")
        script.chmod(script.stat().st_mode | stat.S_IEXEC)


def build_path_without_gum(tmp_path: Path, mock_dir: Path) -> str:
    sys_bin = tmp_path / "sys_bin"
    sys_bin.mkdir(exist_ok=True)
    for tool in ESSENTIAL_TOOLS:
        resolved = shutil.which(tool)
        if resolved is not None:
            link = sys_bin / tool
            if not link.exists():
                link.symlink_to(resolved)
    return f"{mock_dir}:{BIN_DIR}:{sys_bin}"


def run_on_tty(
    tmp_path: Path,
    mpc_env: MpcEnv,
    mock_bins: dict[str, str],
    tty_input: bytes = b"",
    hide_gum: bool = False,
) -> subprocess.CompletedProcess[str]:
    mock_dir = tmp_path / "mock_bin"
    write_mock_bins(mock_dir, mock_bins)
    path = (
        build_path_without_gum(tmp_path, mock_dir)
        if hide_gum
        else f"{mock_dir}:{BIN_DIR}:/usr/bin:/bin"
    )
    env = {**os.environ, **mpc_env.env_vars(), "PATH": path}
    leader, follower = pty.openpty()
    try:
        if tty_input:
            os.write(leader, tty_input)
        return subprocess.run(
            [str(BIN_DIR / "mpcpwcompress")],
            stdin=follower,
            stdout=follower,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            timeout=TTY_TIMEOUT_SECONDS,
        )
    finally:
        os.close(leader)
        os.close(follower)


class TestMpcPwCompress:
    def should_move_archive_and_keep_original_without_prompting_when_not_a_tty(
        self, run_cli, mpc_env: MpcEnv
    ) -> None:
        mocks = {
            "pwcompress": PWCOMPRESS_MOCK,
            "gum": f"{GUM_LOG_SNIPPET}\nexit 0",
        }

        result = run_cli(
            "mpcpwcompress",
            env_extra=mpc_env.env_vars(),
            mock_bins=mocks,
            isolate_path=True,
            stdin="",
        )

        assert result.returncode == 0, result.stderr
        assert mpc_env.archive.is_file()
        assert mpc_env.source.is_dir()
        assert not mpc_env.gum_log.exists()

    def should_delete_original_when_gum_confirm_accepts(
        self, tmp_path: Path, mpc_env: MpcEnv
    ) -> None:
        mocks = {
            "pwcompress": PWCOMPRESS_MOCK,
            "gum": f"{GUM_LOG_SNIPPET}\nexit 0",
        }

        result = run_on_tty(tmp_path, mpc_env, mocks)

        assert result.returncode == 0, result.stderr
        assert mpc_env.archive.is_file()
        assert not mpc_env.source.exists()
        assert mpc_env.gum_log.read_text().splitlines() == [
            "confirm",
            "--default=false",
            f"Delete original {mpc_env.source}?",
        ]

    @pytest.mark.parametrize("gum_exit", [1, 130])
    def should_keep_original_when_gum_confirm_declines_or_cancels(
        self, tmp_path: Path, mpc_env: MpcEnv, gum_exit: int
    ) -> None:
        mocks = {
            "pwcompress": PWCOMPRESS_MOCK,
            "gum": f"{GUM_LOG_SNIPPET}\nexit {gum_exit}",
        }

        result = run_on_tty(tmp_path, mpc_env, mocks)

        assert result.returncode == 0, result.stderr
        assert mpc_env.archive.is_file()
        assert mpc_env.source.is_dir()
        assert mpc_env.gum_log.read_text().splitlines() == [
            "confirm",
            "--default=false",
            f"Delete original {mpc_env.source}?",
        ]

    @pytest.mark.parametrize(
        "tty_input,should_delete",
        [
            (b"y\n", True),
            (b"\n", False),
            (b"n\n", False),
        ],
    )
    def should_fall_back_to_read_prompt_defaulting_to_no_when_gum_is_missing(
        self,
        tmp_path: Path,
        mpc_env: MpcEnv,
        tty_input: bytes,
        should_delete: bool,
    ) -> None:
        mocks = {"pwcompress": PWCOMPRESS_MOCK}

        result = run_on_tty(
            tmp_path, mpc_env, mocks, tty_input=tty_input, hide_gum=True
        )

        assert result.returncode == 0, result.stderr
        assert mpc_env.archive.is_file()
        assert mpc_env.source.exists() is (not should_delete)

    def should_not_prompt_or_delete_when_compression_fails(
        self, tmp_path: Path, mpc_env: MpcEnv
    ) -> None:
        mocks = {
            "pwcompress": "exit 1",
            "gum": f"{GUM_LOG_SNIPPET}\nexit 0",
        }

        result = run_on_tty(tmp_path, mpc_env, mocks)

        assert result.returncode == 1
        assert mpc_env.source.is_dir()
        assert not mpc_env.gum_log.exists()

    def should_fail_when_source_directory_is_missing(
        self, run_cli, mpc_env: MpcEnv
    ) -> None:
        (mpc_env.source / "secret.txt").unlink()
        mpc_env.source.rmdir()

        result = run_cli(
            "mpcpwcompress",
            env_extra=mpc_env.env_vars(),
            mock_bins={"pwcompress": PWCOMPRESS_MOCK},
            isolate_path=True,
            stdin="",
        )

        assert result.returncode == 1
        assert "Source directory not found" in result.stderr

    def should_be_safe_to_source_without_running_main(
        self, mpc_env: MpcEnv
    ) -> None:
        result = subprocess.run(
            ["bash", "-c", f'source "{BIN_DIR / "mpcpwcompress"}"'],
            capture_output=True,
            text=True,
            env={**os.environ, **mpc_env.env_vars()},
        )

        assert result.returncode == 0, result.stderr
        assert not mpc_env.archive.exists()
        assert mpc_env.source.is_dir()
