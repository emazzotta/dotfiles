import re

import pytest

from bin.tests.conftest import BIN_DIR, marker_mocks

FUNCTIONS_FILE = BIN_DIR.parent / "bash" / ".bashrc.d" / "20-functions.sh"


@pytest.fixture
def backup(run_cli, tmp_path):
    target = tmp_path / "Pass Backup"
    target.mkdir()

    def _run(*sources, args=None, **env):
        return run_cli("keepass_backup", args, env_extra={
            "DOTFILESPATH": str(tmp_path),
            "KEEPASS_BACKUP_DIR": str(target),
            "KEEPASS_BACKUP_SOURCES": ":".join(str(source) for source in sources),
            **env,
        })
    _run.target = target
    return _run


def make_file(path, content="data"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


def names(folder):
    return sorted(entry.name for entry in folder.iterdir())


def should_copy_files_and_folders_under_a_timestamped_name(backup, tmp_path):
    database = make_file(tmp_path / "my vault.kdbx", "vault")
    store = make_file(tmp_path / "store" / "vars" / "a.age", "secret").parent.parent

    result = backup(database, f"{store}/")

    assert result.returncode == 0, result.stderr
    file_copy, folder_copy = names(backup.target)
    assert re.fullmatch(r"my vault_\d{8}_\d{6}\.kdbx", file_copy)
    assert re.fullmatch(r"store_\d{8}_\d{6}", folder_copy)
    assert (backup.target / file_copy).read_text() == "vault"
    assert (backup.target / folder_copy / "vars" / "a.age").read_text() == "secret"


def should_keep_the_newest_ten_copies_of_each_source(backup, tmp_path):
    database = make_file(tmp_path / "db.kdbx")
    store = make_file(tmp_path / "store" / "a.age").parent
    for day in range(10, 22):
        make_file(backup.target / f"db_202001{day}_120000.kdbx", "old")
        make_file(backup.target / f"store_202001{day}_120000" / "a.age", "old")

    result = backup(database, store)

    assert result.returncode == 0, result.stderr
    kept = names(backup.target)
    for prefix in ("db_", "store_"):
        copies = [name for name in kept if name.startswith(prefix)]
        assert len(copies) == 10
        assert copies[0].startswith(f"{prefix}20200113")


def should_skip_a_source_that_equals_its_newest_copy(backup, tmp_path):
    database = make_file(tmp_path / "db.kdbx")
    store = make_file(tmp_path / "store" / "a.age").parent
    make_file(store / ".DS_Store")
    copies = ["db_20200101_120000.kdbx", "store_20200101_120000"]
    make_file(backup.target / copies[0])
    make_file(backup.target / copies[1] / "a.age")

    result = backup(database, store)

    assert result.returncode == 0, result.stderr
    assert result.stdout.count("Unchanged") == 2
    assert names(backup.target) == copies


def should_copy_a_source_that_only_equals_an_older_copy(backup, tmp_path):
    database = make_file(tmp_path / "db.kdbx")
    make_file(backup.target / "db_20200101_120000.kdbx")
    make_file(backup.target / "db_20200102_120000.kdbx", "newer")

    result = backup(database)

    assert result.returncode == 0, result.stderr
    assert len(names(backup.target)) == 3


def should_leave_other_files_in_the_backup_folder_alone(backup, tmp_path):
    database = make_file(tmp_path / "db.kdbx")
    others = ["db.kdbx", "db_old.kdbx", "db_x_20200101_120000.kdbx", "db_20200101_120000.txt"]
    for name in others:
        make_file(backup.target / name)

    result = backup(database, args=["1"])

    assert result.returncode == 0, result.stderr
    assert set(others) <= set(names(backup.target))
    assert len(names(backup.target)) == len(others) + 1


def should_skip_an_unmounted_source_and_keep_its_old_copies(backup, tmp_path):
    database = make_file(tmp_path / "db.kdbx")
    make_file(backup.target / "shared_20200101_120000.kdbx")

    result = backup(tmp_path / "unmounted" / "shared.kdbx", database, args=["1"])

    assert result.returncode == 0, result.stderr
    assert "Skipped" in result.stdout
    assert "shared_20200101_120000.kdbx" in names(backup.target)
    assert len(names(backup.target)) == 2


def should_fail_when_no_source_is_there(backup, tmp_path):
    result = backup(tmp_path / "missing.kdbx")

    assert result.returncode == 1


def should_refuse_two_sources_with_the_same_name(backup, tmp_path):
    first = make_file(tmp_path / "a" / "db.kdbx")
    second = make_file(tmp_path / "b" / "db.kdbx")

    result = backup(first, second)

    assert result.returncode == 1
    assert names(backup.target) == []


def should_keep_old_copies_and_leave_no_partial_when_the_copy_fails(backup, tmp_path):
    store = make_file(tmp_path / "store" / "a.age").parent
    make_file(backup.target / "store_20200101_120000" / "a.age", "old")
    backup.target.chmod(0o500)
    try:
        result = backup(store, args=["1"])
    finally:
        backup.target.chmod(0o700)

    assert result.returncode != 0
    assert names(backup.target) == ["store_20200101_120000"]


def should_read_the_paths_from_the_dotfiles_env_file(backup, tmp_path):
    database = make_file(tmp_path / "db.kdbx")
    make_file(tmp_path / ".env", f'false\nexport KEEPASS_BACKUP_DIR="{backup.target}"\n'
                                 f'export KEEPASS_BACKUP_SOURCES="{database}"\n')

    result = backup(KEEPASS_BACKUP_DIR="", KEEPASS_BACKUP_SOURCES="")

    assert result.returncode == 0, result.stderr
    assert len(names(backup.target)) == 1


def should_say_what_to_set_and_succeed_when_unconfigured(backup):
    result = backup(KEEPASS_BACKUP_DIR="")

    assert result.returncode == 0, result.stderr
    assert "KEEPASS_BACKUP_DIR" in result.stdout


@pytest.mark.parametrize("args", [["0"], ["ten"], ["1", "2"]])
def should_reject_bad_arguments(backup, tmp_path, args):
    result = backup(make_file(tmp_path / "db.kdbx"), args=args)

    assert result.returncode == 2
    assert names(backup.target) == []


@pytest.mark.parametrize("missing", ["backup folder", "sources"])
def should_warn_and_let_the_other_superocd_backups_run(run_script, create_mock_bin, tmp_path, missing):
    for name, body in marker_mocks(
        tmp_path, "kill_unwanted_processes", "rm_launch_items", "gsheet_backup", "notion_backup"
    ).items():
        create_mock_bin(name, body)
    create_mock_bin("envify", ":")
    database = make_file(tmp_path / "db.kdbx")
    script = tmp_path / "finish.sh"
    script.write_text(f'source "{FUNCTIONS_FILE}"\n_superocd_mac_finish\n')

    result = run_script(script, env_extra={
        "CUSTOM_BIN_DIR": str(BIN_DIR),
        "GDRIVEDIR": str(tmp_path),
        "GSHEET_BACKUP_SHEET_ID": "sheet",
        "KEEPASS_BACKUP_DIR": str(tmp_path / "unmounted" if missing == "backup folder" else tmp_path),
        "KEEPASS_BACKUP_SOURCES": str(tmp_path / "gone.kdbx" if missing == "sources" else database),
    })

    assert result.returncode == 0, result.stderr
    assert "WARNING: the KeePass backup failed" in result.stderr
    assert (tmp_path / "calls").read_text().split()[-2:] == ["gsheet_backup", "notion_backup"]
