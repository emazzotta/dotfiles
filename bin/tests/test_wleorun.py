import pytest

DOTFILES_BIN = r"\\Mac\Home\Projects\private\dotfiles\bin"


@pytest.fixture
def calls(tmp_path):
    return tmp_path / "calls"


@pytest.fixture
def recorded(calls):
    def _recorded():
        return calls.read_text().splitlines() if calls.exists() else []
    return _recorded


@pytest.fixture
def wleorun(run_cli, calls):
    def _wleorun(*args, branch="LEO-1-focus", script="wleorun", run="leorun", deps=""):
        answer = f"echo {branch}" if branch else 'echo "Error: no branch" >&2; exit 1'
        answer = f'if [ "$1" = --windows-deps-args ]; then printf "%s" "{deps}"; exit 0; fi\n{answer}'
        mocks = {run: f'echo "{run} $*" >> "{calls}"\n{answer}',
                 "vmup": f'echo vmup >> "{calls}"',
                 "ssh": f'printf "ssh %s\\n" "$*" >> "{calls}"'}
        return run_cli(script, list(args), mock_bins=mocks)
    return _wleorun


def ssh_running(ps_args, run="leorun"):
    return f'ssh wlocal pwsh -Command "{DOTFILES_BIN}\\{run}.ps1{ps_args}"'


class TestWleorun:
    def should_run_leorun_ps1_on_the_vm_for_the_branch_leorun_resolves(self, wleorun, recorded):
        result = wleorun("-f", "focus")

        assert result.returncode == 0, result.stderr
        assert recorded() == ["leorun --print-branch focus", "vmup",
                              ssh_running(" -f 'LEO-1-focus'")]

    def should_keep_the_install_projects_apart_from_the_branch(self, wleorun, recorded):
        result = wleorun("-i", "updater[feature]", "focus", "--quick")

        assert result.returncode == 0, result.stderr
        assert recorded()[0] == "leorun --print-branch focus"
        assert "leorun --windows-deps-args" not in recorded()
        assert recorded()[-1] == ssh_running(" -i 'updater[feature]' --quick 'LEO-1-focus'")

    def should_show_the_help_without_asking_for_dependencies(self, wleorun, recorded):
        result = wleorun("-h")

        assert result.returncode == 0, result.stderr
        assert "leorun --windows-deps-args" not in recorded()

    def should_pass_the_picked_dependencies_before_the_branch(self, wleorun, recorded):
        result = wleorun("focus", deps=" -Install 'updater[feature]' -DropLocal 'a:b'")

        assert result.returncode == 0, result.stderr
        assert recorded()[:2] == ["leorun --print-branch focus", "leorun --windows-deps-args"]
        assert recorded()[-1] == ssh_running(" -Install 'updater[feature]' -DropLocal 'a:b' 'LEO-1-focus'")

    def should_run_the_branch_leorun_would_run_without_a_target(self, wleorun, recorded):
        result = wleorun("--fast", branch="main")

        assert result.returncode == 0, result.stderr
        assert recorded()[0] == "leorun --print-branch"
        assert recorded()[-1] == ssh_running(" --fast 'main'")

    def should_leave_the_vm_alone_when_the_branch_does_not_resolve(self, wleorun, recorded):
        result = wleorun("typo", branch=None)

        assert result.returncode == 1
        assert recorded() == ["leorun --print-branch typo"]

    def should_reject_a_second_target_before_touching_the_vm(self, wleorun, recorded):
        result = wleorun("focus", "main")

        assert result.returncode == 1
        assert recorded() == []

    @pytest.mark.parametrize("run", ["lmtrun", "capxrun"])
    def should_run_the_ps1_of_the_wrapped_script_for_the_branch_it_resolves(
            self, wleorun, recorded, run):
        result = wleorun("-q", "focus", script=f"w{run}", run=run)

        assert result.returncode == 0, result.stderr
        assert recorded() == [f"{run} --print-branch focus", f"{run} --windows-deps-args", "vmup",
                              ssh_running(" -q 'LEO-1-focus'", run=run)]
