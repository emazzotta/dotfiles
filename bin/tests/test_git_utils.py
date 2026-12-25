from collections import Counter
from types import SimpleNamespace

import pytest


class TestGac:
    @pytest.fixture
    def gac(self, run_bash, tmp_path):
        calls = tmp_path / "git.calls"

        def _run(*args):
            result = run_bash("gac", list(args), env_extra={"GIT_CALLS": str(calls)}, mock_bins={
                "git": 'echo "$*" >> "$GIT_CALLS"',
                "first_capitalize": 'echo "Capitalized: $1"',
            })
            _run.calls = calls.read_text().splitlines() if calls.exists() else []
            return result
        return _run

    def test_no_args_runs_amend(self, gac):
        result = gac()

        assert result.returncode == 0, result.stderr
        assert gac.calls == ["add --all", "commit --amend"]

    def test_empty_message_runs_amend(self, gac):
        result = gac("")

        assert result.returncode == 0, result.stderr
        assert gac.calls == ["add --all", "commit --amend"]

    def test_with_message(self, gac):
        result = gac("test message")

        assert result.returncode == 0, result.stderr
        assert gac.calls == ["add --all", "commit -m Capitalized: test message"]

    def test_should_pass_the_options_before_the_message_to_commit(self, gac):
        result = gac("--no-verify", "test message")

        assert result.returncode == 0, result.stderr
        assert gac.calls == ["add --all", "commit --no-verify -m Capitalized: test message"]


class TestNocontrib:
    def test_runs_without_error(self, run_bash, tmp_path):
        repo = tmp_path / "repo"
        repo.mkdir()
        (repo / ".git").mkdir()
        import subprocess
        subprocess.run(["git", "init", str(repo)], capture_output=True)
        subprocess.run(["git", "-C", str(repo), "commit", "--allow-empty", "-m", "init"], capture_output=True)
        result = run_bash("nocontrib", env_extra={"HOME": str(tmp_path)})
        assert result.returncode == 0


class TestCodecost:
    def test_runs_in_empty_dir(self, run_bash, tmp_path):
        result = run_bash("codecost", env_extra={"HOME": str(tmp_path)}, mock_bins={
            "sloccount": 'echo "Total: 0"',
        })
        assert result.returncode == 0 or "sloccount" in (result.stdout + result.stderr).lower()


@pytest.fixture
def gallcontrib(load_script):
    return load_script("git_gallcontrib")


def tally(mod, *rows):
    return Counter({mod.Identity(name, email): count for name, email, count in rows})


def summarise(mod, *rows):
    return {author.name: author.commits for author in mod.build_authors(tally(mod, *rows))}


class TestGitGallcontrib:
    def should_merge_a_dotted_handle_with_the_spaced_name(self, gallcontrib):
        result = summarise(gallcontrib,
                           ("anton.birkner", "anton.birkner@svn-uuid", 16372),
                           ("Anton Birkner", "anton.birkner@example.ag", 30))

        assert result == {"Anton Birkner": 16402}

    def should_merge_a_reordered_email_local_part(self, gallcontrib):
        result = summarise(gallcontrib,
                           ("Emanuele Mazzotta", "mazzotta.emanuele@gmail.com", 3087),
                           ("emanuele.mazzotta", "emanuele.mazzotta@svn-uuid", 66))

        assert result == {"Emanuele Mazzotta": 3153}

    def should_merge_a_spelling_that_has_no_separator(self, gallcontrib):
        result = summarise(gallcontrib,
                           ("Lukas Brenner", "lukas.brenner@example.ag", 232),
                           ("lukasbrenner", "lukas.brenner@example.ag", 342))

        assert result == {"Lukas Brenner": 574}

    def should_merge_across_a_generic_email_that_carries_no_name(self, gallcontrib):
        result = summarise(gallcontrib,
                           ("Emanuele Mazzotta", "mazzotta.emanuele@gmail.com", 3087),
                           ("Emanuele Mazzotta", "info@example.ag", 7))

        assert result == {"Emanuele Mazzotta": 3094}

    def should_ignore_a_middle_initial(self, gallcontrib):
        result = summarise(gallcontrib,
                           ("Peter M. Vogel", "peter.m.vogel@bluewin.ch", 37),
                           ("peter.vogel", "peter.vogel@example.ag", 4),
                           ("Peter Vogel", "peter.vogel@example.local", 1))

        assert result == {"Peter M. Vogel": 42}

    def should_fold_a_first_name_into_the_one_full_name_that_claims_it(self, gallcontrib):
        result = summarise(gallcontrib,
                           ("Lukas Brenner", "lukas.brenner@example.ag", 232),
                           ("lukas", "lukas@svn-uuid", 47))

        assert result == {"Lukas Brenner": 279}

    def should_leave_a_first_name_alone_when_several_full_names_claim_it(self, gallcontrib):
        result = summarise(gallcontrib,
                           ("Lukas Brenner", "lukas.brenner@example.ag", 232),
                           ("Lukas Keller", "lukas.keller@example.ag", 100),
                           ("lukas", "lukas@svn-uuid", 47))

        assert result == {"Lukas Brenner": 232, "Lukas Keller": 100, "lukas": 47}

    def should_leave_a_first_name_alone_when_no_full_name_claims_it(self, gallcontrib):
        result = summarise(gallcontrib,
                           ("Lukas Brenner", "lukas.brenner@example.ag", 232),
                           ("Florin", "Florin@svn-uuid", 9))

        assert result == {"Lukas Brenner": 232, "Florin": 9}

    def should_not_fold_a_person_into_a_bot(self, gallcontrib):
        result = summarise(gallcontrib,
                           ("GitLab CI", "ci@gitlab.example", 472),
                           ("gitlab", "gitlab@svn-uuid", 3))

        assert result == {"GitLab CI": 472, "gitlab": 3}

    def should_reconstruct_a_display_name_from_a_dotted_handle(self, gallcontrib):
        result = summarise(gallcontrib,
                           ("miriam.quellenbach", "miriam.quellenbach@svn-uuid", 194))

        assert result == {"Miriam Quellenbach": 194}

    def should_keep_a_single_word_handle_verbatim(self, gallcontrib):
        result = summarise(gallcontrib, ("testaccount", "testaccount@svn-uuid", 2))

        assert result == {"testaccount": 2}

    def should_prefer_the_human_written_spelling_over_the_most_frequent_one(self, gallcontrib):
        authors = gallcontrib.build_authors(tally(
            gallcontrib,
            ("anton.birkner", "anton.birkner@svn-uuid", 16372),
            ("Anton Birkner", "anton.birkner@example.ag", 30)))

        assert authors[0].name == "Anton Birkner"

    @pytest.mark.parametrize("name,email", [
        pytest.param("GitLab CI", "ci@gitlab.example", id="ci_name"),
        pytest.param("VisualSVN Server", "VisualSVN Server@svn-uuid", id="server_name"),
        pytest.param("Access Token", "group_3_bot_abc@noreply.gitlab.example", id="bot_email"),
        pytest.param("dependabot[bot]", "support@github.com", id="bot_suffix"),
    ])
    def should_classify_machine_identities_as_bots(self, gallcontrib, name, email):
        assert gallcontrib.is_bot(gallcontrib.Identity(name, email)) is True

    @pytest.mark.parametrize("name,email", [
        pytest.param("Anton Birkner", "anton.birkner@example.ag", id="full_name"),
        pytest.param("nora.lindt", "nora.lindt@uzh.ch", id="dotted_handle"),
    ])
    def should_classify_people_as_people(self, gallcontrib, name, email):
        assert gallcontrib.is_bot(gallcontrib.Identity(name, email)) is False

    def should_preserve_the_total_commit_count(self, gallcontrib):
        rows = (("anton.birkner", "anton.birkner@svn-uuid", 16372),
                ("Anton", "Anton@svn-uuid", 25),
                ("GitLab CI", "ci@gitlab.example", 472),
                ("Florin", "Florin@svn-uuid", 9))

        authors = gallcontrib.build_authors(tally(gallcontrib, *rows))

        assert sum(author.commits for author in authors) == sum(row[2] for row in rows)

    def should_rank_bots_below_people(self, gallcontrib, capsys):
        authors = gallcontrib.build_authors(tally(
            gallcontrib,
            ("GitLab CI", "ci@gitlab.example", 472),
            ("Anton Birkner", "anton.birkner@example.ag", 30)))

        gallcontrib.render(authors, False, gallcontrib.Palette())

        lines = [line for line in capsys.readouterr().out.splitlines() if line]
        assert lines == ["People (1)", " 30 Anton Birkner",
                         "Bots & services (1)", "472 GitLab CI"]

    def should_list_the_raw_spellings_when_verbose(self, gallcontrib, capsys):
        authors = gallcontrib.build_authors(tally(
            gallcontrib,
            ("anton.birkner", "anton.birkner@svn-uuid", 16372),
            ("Anton Birkner", "anton.birkner@example.ag", 30)))

        gallcontrib.render(authors, True, gallcontrib.Palette())

        output = capsys.readouterr().out
        assert "anton.birkner <anton.birkner@svn-uuid>" in output
        assert "Anton Birkner <anton.birkner@example.ag>" in output

    def should_exit_with_an_error_when_the_directory_is_missing(self, run_cli, tmp_path):
        result = run_cli("git_gallcontrib", [str(tmp_path / "absent")])

        assert result.returncode == 1
        assert "does not exist" in result.stderr

    def should_report_when_no_repository_is_found(self, run_cli, tmp_path):
        empty = tmp_path / "empty"
        empty.mkdir()

        result = run_cli("git_gallcontrib", [str(empty)])

        assert result.returncode == 0
        assert "No Git repositories found." in result.stdout

    def should_aggregate_the_spellings_of_a_real_repository(self, run_cli, tmp_path):
        repo = tmp_path / "repo"
        repo.mkdir()
        _git(repo, "init")
        _commit(repo, "anton.birkner", "anton.birkner@svn-uuid")
        _commit(repo, "Anton Birkner", "anton.birkner@example.ag")
        _commit(repo, "Anton", "Anton@svn-uuid")


        result = run_cli("git_gallcontrib", [str(repo)])

        assert result.returncode == 0
        assert result.stdout.splitlines() == [
            "People (1)", "3 Anton Birkner", "", "Repositories (1)", "3 repo"]


def _git(repo, *args):
    import subprocess
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)


def _commit(repo, name, email):
    """A pathspec-limited log skips commits that touch nothing, so write a file."""
    (repo / f"{len(list(repo.glob('*.txt')))}.txt").write_text(name)
    _git(repo, "add", ".")
    _git(repo, "-c", f"user.name={name}", "-c", f"user.email={email}",
         "commit", "--no-gpg-sign", "-m", f"commit by {name}")


class TestGitGallcontribPresentation:
    def should_not_colour_a_stream_that_is_not_a_terminal(self, gallcontrib):
        palette = gallcontrib.Palette.detect(SimpleNamespace(isatty=lambda: False))

        assert palette == gallcontrib.Palette()

    def should_colour_a_terminal(self, gallcontrib, monkeypatch):
        monkeypatch.delenv("NO_COLOR", raising=False)

        palette = gallcontrib.Palette.detect(SimpleNamespace(isatty=lambda: True))

        assert palette.heading and palette.count and palette.muted

    def should_obey_no_color(self, gallcontrib, monkeypatch):
        monkeypatch.setenv("NO_COLOR", "1")

        palette = gallcontrib.Palette.detect(SimpleNamespace(isatty=lambda: True))

        assert palette == gallcontrib.Palette()

    def should_wrap_coloured_text_in_a_reset(self, gallcontrib):
        assert gallcontrib.paint("x", "<style>") == "<style>x" + gallcontrib.RESET

    def should_leave_text_untouched_when_the_style_is_empty(self, gallcontrib):
        assert gallcontrib.paint("x", "") == "x"

    def should_list_every_scanned_repository(self, gallcontrib, capsys):
        repositories = [_repository(gallcontrib, "alpha", 7), _repository(gallcontrib, "beta", 12)]

        gallcontrib.render_repositories(repositories, gallcontrib.Palette())

        lines = capsys.readouterr().out.splitlines()
        assert lines == ["Repositories (2)", "12 beta", " 7 alpha"]

    def should_mark_a_repository_that_contributed_nothing(self, gallcontrib, capsys):
        repositories = [_repository(gallcontrib, "alpha", 7), _repository(gallcontrib, "empty", 0)]

        gallcontrib.render_repositories(repositories, gallcontrib.Palette())

        assert "0 empty  (nothing counted)" in capsys.readouterr().out

    def should_still_list_repositories_when_nothing_was_counted(self, run_cli, tmp_path):
        repo = tmp_path / "bare"
        repo.mkdir()
        _git(repo, "init")

        result = run_cli("git_gallcontrib", [str(repo)])

        assert result.returncode == 0
        assert "0 bare  (nothing counted)" in result.stdout


def _repository(mod, name, commits):
    tallies = Counter({mod.Identity(name, f"{name}@example.ag"): commits}) if commits else Counter()
    return mod.Repository(name, tallies)
