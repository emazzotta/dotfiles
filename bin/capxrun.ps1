param()

. "$PSScriptRoot\leorunlib.ps1"
trap { Write-Failure $_; exit 1 }

$Pom = "capitalisator/pom.xml"
$ProductPom = "capitalisator\releng\ag.leonardo.capitalisator.product\pom.xml"
$Product = "capitalisator\releng\ag.leonardo.capitalisator.product\target\products\capitalisator\win32\win32\x86_64"
# The data areas of the IntelliJ launch. -data and -user override the
# .capitalisator4 areas that the product's config.ini sets.
$DevHome = Join-Path $env:USERPROFILE ".capitalisator4-dev"
$Natives = Join-Path $DevHome "natives"

function Show-Help {
    Write-Host @"
Usage: capxrun [OPTIONS] [BRANCH]

Build the Capitalisator product and run it (PowerShell version) on BRANCH,
else on the branch the Mac capitalisatorx checkout has checked out. Uses the
data areas in $DevHome and fetches the HASP libraries into $Natives when
they are missing.

OPTIONS:
    -Fast, -f, --fast       Fast mode (run the last build, skip Maven)
    -Quick, -q, --quick     Quick mode (skip clean, build + run)
    -Help, -h, --help       Show this help message

"@
}

# The SafeNet DLLs that the build-windows-installer profile ships, as
# group:artifact:version:type with the pom's properties filled in.
function Get-HaspDlls {
    [xml]$pom = Get-Content -Raw $ProductPom
    $properties = @{}
    foreach ($property in $pom.project.properties.ChildNodes) {
        $properties[$property.LocalName] = $property.InnerText.Trim()
    }
    $xpath = "//*[local-name()='profile'][*[local-name()='id']='build-windows-installer']" +
        "//*[local-name()='artifactItem'][normalize-space(*[local-name()='groupId'])='SafeNet']" +
        "[normalize-space(*[local-name()='type'])='dll']"
    foreach ($item in (Select-Xml -Xml $pom -XPath $xpath).Node) {
        $version = $item.version.Trim() -replace '\$\{([^}]+)\}', { $properties[$_.Groups[1].Value] }
        "SafeNet:$($item.artifactId.Trim()):${version}:dll"
    }
}

# -N keeps Maven on the plain root pom: the Tycho modules would resolve the
# whole target platform first.
function Install-MissingHaspDlls {
    $coordinates = @(Get-HaspDlls)
    if ($coordinates.Count -eq 0) {
        Write-Log "Error: no SafeNet DLLs listed in $ProductPom"
        exit 1
    }
    foreach ($coordinate in $coordinates) {
        $artifact = $coordinate.Split(":")[1]
        if (-not (Test-Path (Join-Path $Natives "$artifact.dll"))) {
            Write-Log "Fetching $artifact.dll into $Natives"
            Invoke-Logged mvn (@("-q", "-N", "dependency:copy", "-Dartifact=$coordinate",
                "-DoutputDirectory=$Natives", "-Dmdep.stripVersion=true") + @(Get-SettingsArguments))
            Exit-OnFailure "Fetching $artifact.dll"
        }
    }
}

$run = Read-RunArguments $args
if ($run.Help) {
    Show-Help
    exit 0
}

Initialize-RunLog "capxrun"
if (Test-SshSession) {
    Start-InDesktopSession -ScriptPath $PSCommandPath -TaskName "CapxRun" -Arguments $args
    exit 0
}

Initialize-Dependencies $run
Enter-Checkout -Repo "capitalisatorx" -GitLabName "capitalisator-x" -Branch $run.Branch
$checkout = $PWD.Path
Install-MissingHaspDlls

if ($run.Mode -ne "fast") {
    $build = @("-f", $Pom, "-Pbuild-installer", "-DskipTests")
    if ($run.Mode -eq "normal") {
        $build += "clean"
    }
    $build += "verify"
    Invoke-Logged mvn ($build + @(Get-SettingsArguments) + @(Get-DependencyArguments $run))
    Exit-OnFailure "Maven"
}

$install = Join-Path $checkout $Product
$launcher = Get-ChildItem -Path (Join-Path $install "plugins") -Filter "org.eclipse.equinox.launcher_*.jar" `
    -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $launcher) {
    Write-Log "Error: no built product in $install - run capxrun without -f first"
    exit 1
}

Invoke-Logged java @(
    "-Xss2m", "-Xms1024m", "-Xmx1024m", "-XX:+UseStringDeduplication",
    "-Declipse.e4.inject.javax.disabled=true", "-Djava.library.path=$Natives",
    "-Dorg.eclipse.swt.browser.DefaultType=edge",
    "-jar", $launcher.FullName, "-install", $install, "-configuration", (Join-Path $install "configuration"),
    "-data", (Join-Path $DevHome "workspace"), "-user", (Join-Path $DevHome "settings"),
    "-nl", "de_CH", "-consoleLog", "-clearPersistedState")
exit $LASTEXITCODE
