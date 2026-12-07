import os

import pytest

from bin.tests.conftest import WORKTREES

LMT_MARKER = "src/main/java/ag/leonardo/license/admin/tool/LicenseAdminTool.java"
LMT_BUILD = ("-DskipTests {}compile dependency:build-classpath -Dmdep.includeScope=runtime"
             " -Dmdep.outputFile=target/lmtrun-classpath.txt")
LMT_MAIN = "ag.leonardo.license.admin.tool.LicenseAdminTool"
CAPX_POM = "capitalisator/pom.xml"
CAPX_BUILD = ("-f capitalisator/pom.xml -Pbuild-installer -DskipTests"
              " -Dmac.apple-silicon.build.enabled=true {}verify")
PRODUCT = ("capitalisator/releng/ag.leonardo.capitalisator.product/target/products/capitalisator"
           "/macosx/cocoa/aarch64/capitalisator4.app/Contents/Eclipse")
LAUNCHER = "plugins/org.eclipse.equinox.launcher_1.7.100.jar"
PRODUCT_POM = "capitalisator/releng/ag.leonardo.capitalisator.product/pom.xml"
HASP_DYLIBS = {"libHASPJava": "10.0.162939", "hasp_darwin_114211": "10.0.173177"}


def real(path):
    return os.path.realpath(path)


@pytest.fixture
def home(tmp_path):
    home = tmp_path / "home"
    (home / ".sdkman" / "candidates" / "java" / "25.0.1-tem").mkdir(parents=True)
    return home


@pytest.fixture
def clone(tmp_path, git, home):
    def _clone(name, *files):
        origin = tmp_path / "origins" / f"{name}.git"
        git(tmp_path, "init", "--bare", str(origin))
        checkout = home / "Projects" / "leo-productions" / name
        git(tmp_path, "clone", str(origin), str(checkout))
        for file in files:
            (checkout / file).parent.mkdir(parents=True, exist_ok=True)
            (checkout / file).write_text("<file/>")
            git(checkout, "add", file)
        git(checkout, "commit", "-m", "Initial commit")
        git(checkout, "push", "origin", "main")
        return checkout
    return _clone


@pytest.fixture
def calls_log(tmp_path):
    return tmp_path / "calls"


@pytest.fixture
def calls(calls_log):
    def _calls():
        if not calls_log.exists():
            return []
        return [tuple(line.split("\t")) for line in calls_log.read_text().splitlines()]
    return _calls


@pytest.fixture
def run(run_cli, git_env, home, tmp_path, calls_log):
    def _run(script, *args, mvn_effect="", cwd=None):
        env = {**git_env, "HOME": str(home),
               "SDKMAN_CANDIDATES_DIR": str(home / ".sdkman" / "candidates")}
        record = f'printf "%s\\t%s\\t%s\\n" "$(basename "$0")" "$PWD" "$*" >> "{calls_log}"'
        arch = 'if [ "$1" = -XshowSettings:properties ]; then echo "    os.arch = aarch64" >&2; exit 0; fi'
        mocks = {"mvn": f"{record}\n{mvn_effect}", "java": f"{arch}\n{record}", "sdk": ":"}
        return run_cli(script, list(args), env_extra=env, mock_bins=mocks, cwd=cwd or tmp_path)
    return _run


class TestLmtrun:
    WRITE_CLASSPATH = "mkdir -p target && printf dep.jar > target/lmtrun-classpath.txt"

    @pytest.fixture
    def lmt(self, clone):
        return clone("license-admin-tool", LMT_MARKER, "src/main/resources/log4j2.xml")

    @pytest.mark.parametrize("flags, clean", [([], "clean "), (["--quick"], "")])
    def should_build_the_classpath_then_run_lmt_with_its_natives(
            self, run, calls, lmt, flags, clean):
        result = run("lmtrun", *flags, mvn_effect=self.WRITE_CLASSPATH)

        assert result.returncode == 0, result.stderr
        assert calls() == [
            ("mvn", real(lmt), LMT_BUILD.format(clean)),
            ("java", real(lmt / "src" / "main" / "resources"),
             f"-Djava.library.path={lmt}/target/natives.mac"
             f" -cp {lmt}/target/classes:dep.jar {LMT_MAIN}")]

    def should_run_the_last_build_without_maven_in_fast_mode(self, run, calls, lmt):
        (lmt / "target").mkdir()
        (lmt / "target" / "lmtrun-classpath.txt").write_text("dep.jar")

        result = run("lmtrun", "--fast")

        assert result.returncode == 0, result.stderr
        assert [call[0] for call in calls()] == ["java"]

    def should_refuse_fast_mode_before_a_first_build(self, run, calls, lmt):
        result = run("lmtrun", "--fast")

        assert result.returncode == 1
        assert "without -f" in result.stderr
        assert calls() == []

    def should_run_the_worktree_holding_the_given_branch(self, run, calls, git, lmt):
        git(lmt, "branch", "feature")

        result = run("lmtrun", "feature", mvn_effect=self.WRITE_CLASSPATH)

        assert result.returncode == 0, result.stderr
        assert calls()[0][1] == real(lmt / WORKTREES / "feature")

    def should_reject_the_install_option_of_leorun(self, run, calls, lmt):
        result = run("lmtrun", "-i", "updater")

        assert result.returncode == 1
        assert "Unknown option: -i" in result.stderr
        assert calls() == []


class TestCapxrun:
    BUILD_PRODUCT = (f"mkdir -p {PRODUCT}/configuration/org.eclipse.equinox.simpleconfigurator"
                     f" {PRODUCT}/plugins && touch {PRODUCT}/{LAUNCHER}"
                     f" {PRODUCT}/configuration/org.eclipse.equinox.simpleconfigurator/bundles.info")

    @pytest.fixture
    def capx(self, clone, git):
        checkout = clone("capitalisatorx", CAPX_POM)
        items = "".join(f"""
            <artifactItem>
                <groupId>{group}</groupId>
                <artifactId>{artifact}</artifactId>
                <version>{version}</version>
                <type>{kind}</type>
            </artifactItem>"""
            for group, artifact, version, kind in [
                ("eclipse.adoptium", "jre-mac64", "25.0.5", "zip"),
                *(("SafeNet", name, version, "dylib") for name, version in HASP_DYLIBS.items()),
                ("SafeNet", "HASPJava_x64", "10.0.1", "dll")])
        (checkout / PRODUCT_POM).parent.mkdir(parents=True)
        (checkout / PRODUCT_POM).write_text(f"<project><artifactItems>{items}</artifactItems></project>")
        git(checkout, "add", PRODUCT_POM)
        git(checkout, "commit", "-m", "Add product")
        return checkout

    @pytest.fixture
    def natives(self, home):
        natives = home / ".capitalisator4-dev" / "natives"
        natives.mkdir(parents=True)
        for name in HASP_DYLIBS:
            (natives / f"{name}.dylib").write_text("dylib")
        return natives

    @pytest.mark.parametrize("flags, clean", [([], "clean "), (["--quick"], "")])
    def should_build_the_product_then_launch_it_on_the_dev_data_areas(
            self, run, calls, home, capx, natives, flags, clean):
        result = run("capxrun", *flags, mvn_effect=self.BUILD_PRODUCT)

        assert result.returncode == 0, result.stderr
        mvn, java = calls()
        assert mvn == ("mvn", real(capx), CAPX_BUILD.format(clean))
        install = f"{capx}/{PRODUCT}"
        dev = home / ".capitalisator4-dev"
        assert java[2].split() == [
            "-Xss2m", "-Xms1024m", "-Xmx1024m", "-XX:+UseStringDeduplication",
            "-XstartOnFirstThread", "-Declipse.e4.inject.javax.disabled=true",
            f"-Djava.library.path={dev}/natives",
            "-jar", f"{install}/{LAUNCHER}", "-install", install,
            "-configuration", f"{install}/configuration",
            "-data", f"{dev}/workspace", "-user", f"{dev}/settings",
            "-nl", "de_CH", "-consoleLog", "-clearPersistedState"]

    def should_fetch_the_missing_hasp_dylibs_the_product_pom_lists(self, run, calls, home, capx):
        natives = home / ".capitalisator4-dev" / "natives"
        natives.mkdir(parents=True)
        (natives / "libHASPJava.dylib").write_text("dylib")

        result = run("capxrun", "--fast")

        assert result.returncode == 1
        assert calls() == [("mvn", real(capx),
                            "-q -N dependency:copy -Dartifact=SafeNet:hasp_darwin_114211:10.0.173177:dylib"
                            f" -DoutputDirectory={natives} -Dmdep.stripVersion=true")]

    def should_refuse_fast_mode_before_a_first_build(self, run, calls, capx, natives):
        result = run("capxrun", "--fast")

        assert result.returncode == 1
        assert "without -f" in result.stderr
        assert calls() == []

    def should_print_the_branch_of_the_main_checkout(self, run, capx):
        result = run("capxrun", "--print-branch")

        assert result.returncode == 0, result.stderr
        assert result.stdout == "main\n"
