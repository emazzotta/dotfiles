param()

. "$PSScriptRoot\leorunlib.ps1"
trap { Write-Failure $_; exit 1 }

$MainClass = "ag.leonardo.license.admin.tool.LicenseAdminTool"
$ClasspathFile = "target\lmtrun-classpath.txt"

function Show-Help {
    Write-Host @"
Usage: lmtrun [OPTIONS] [BRANCH]

Run the License Management Tool (PowerShell version) on BRANCH, else on the
branch the Mac license-admin-tool checkout has checked out

OPTIONS:
    -Fast, -f, --fast       Fast mode (run the last build, skip Maven)
    -Quick, -q, --quick     Quick mode (skip clean, compile + run)
    -Help, -h, --help       Show this help message

"@
}

$run = Read-RunArguments $args
if ($run.Help) {
    Show-Help
    exit 0
}

Initialize-RunLog "lmtrun"
if (Test-SshSession) {
    Start-InDesktopSession -ScriptPath $PSCommandPath -TaskName "LmtRun" -Arguments $args
    exit 0
}

Initialize-Dependencies $run
Enter-Checkout -Repo "license-admin-tool" -GitLabName "license-admin-tool" -Branch $run.Branch
$checkout = $PWD.Path

if ($run.Mode -ne "fast") {
    $build = @("-DskipTests", "compile", "dependency:build-classpath",
        "-Dmdep.includeScope=runtime", "-Dmdep.outputFile=$ClasspathFile")
    if ($run.Mode -eq "normal") {
        $build = @("clean") + $build
    }
    Invoke-Logged mvn ($build + @(Get-SettingsArguments) + @(Get-DependencyArguments $run))
    Exit-OnFailure "Maven"
}

if (-not (Test-Path $ClasspathFile)) {
    Write-Log "Error: no build in $checkout - run lmtrun without -f first"
    exit 1
}

$classpath = "$checkout\target\classes;$((Get-Content -Raw $ClasspathFile).Trim())"
# LicenseAdminTool reads log4j2.xml from its working directory.
Set-Location "$checkout\src\main\resources"
Invoke-Logged java @("-Djava.library.path=$checkout\target\natives", "-cp", $classpath, $MainClass)
exit $LASTEXITCODE
