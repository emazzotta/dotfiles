def should_skip_and_say_what_to_set_when_no_label_is_known(run_cli, tmp_path):
    result = run_cli("rmmac", env_extra={"DOTFILESPATH": str(tmp_path), "BACKUP_DRIVE_LABEL": ""})

    assert result.returncode == 0, result.stderr
    assert "BACKUP_DRIVE_LABEL" in result.stdout


def should_read_the_label_from_the_dotfiles_env_file(run_cli, tmp_path):
    (tmp_path / ".env").write_text('export BACKUP_DRIVE_LABEL="no-such-drive"\n')

    result = run_cli("rmmac", env_extra={"DOTFILESPATH": str(tmp_path), "BACKUP_DRIVE_LABEL": ""})

    assert result.returncode == 0, result.stderr
    assert result.stdout == ""


def should_carry_on_when_a_line_in_the_env_file_fails(run_cli, tmp_path):
    (tmp_path / ".env").write_text('false\nexport BACKUP_DRIVE_LABEL="no-such-drive"\n')

    result = run_cli("rmmac", env_extra={"DOTFILESPATH": str(tmp_path), "BACKUP_DRIVE_LABEL": ""})

    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
