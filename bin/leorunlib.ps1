# Shared by leorun.ps1, lmtrun.ps1 and capxrun.ps1. Dot-source as: . "$PSScriptRoot\leorunlib.ps1"

$ErrorActionPreference = "Stop"

$ProjectsDir = Join-Path $env:USERPROFILE "ProjectsWindows"
$MacProjectsDir = "\\Mac\Home\Projects\leo-productions"
$CommonsSettings = "commons/configs/maven_settings.xml"
$script:LogFile = $null

# The dependency options come from the Mac side, ld_windows_args in leodepslib.sh.
$DependencyOptions = @{
    "-i" = "Install"; "--install" = "Install"; "-Install" = "Install"
    "-MavenProperties" = "MavenProperties"; "-DropLocal" = "DropLocal"
}

function Read-RunArguments {
    param([string[]]$Arguments)
    $run = [pscustomobject]@{
        Mode = "normal"; Branch = ""; Help = $false; Install = ""; MavenProperties = ""; DropLocal = ""
    }
    for ($i = 0; $i -lt $Arguments.Count; $i++) {
        $arg = $Arguments[$i]
        if ($DependencyOptions.ContainsKey($arg)) {
            if (++$i -ge $Arguments.Count) { throw "$arg needs a value" }
            $run.($DependencyOptions[$arg]) = $Arguments[$i]
            continue
        }
        switch -Regex ($arg) {
            '^(-f|--fast|-Fast)$' { $run.Mode = "fast"; break }
            '^(-q|--quick|-Quick)$' { $run.Mode = "quick"; break }
            '^(-h|--help|-Help)$' { $run.Help = $true; break }
            '^-' { throw "Unknown option: $arg" }
            default {
                if ($run.Branch) { throw "Unexpected argument: $arg (already running $($run.Branch))" }
                $run.Branch = $arg
            }
        }
    }
    return $run
}

function Initialize-RunLog {
    param([string]$Name)
    $script:LogFile = Join-Path $env:TEMP "$Name.log"
}

# FileShare.ReadWrite: the running app keeps the log open, and Out-File would fail on it.
function Open-LogWriter {
    $stream = [System.IO.FileStream]::new($script:LogFile, [System.IO.FileMode]::Append,
        [System.IO.FileAccess]::Write, [System.IO.FileShare]::ReadWrite)
    return [System.IO.StreamWriter]::new($stream, [System.Text.Encoding]::UTF8)
}

function Write-Log {
    param([string]$Message)
    $writer = Open-LogWriter
    try { $writer.WriteLine("$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') - $Message") } finally { $writer.Dispose() }
    Write-Host $Message
}

# Streams every line to the console and the log, because the scheduled task's
# console closes when the command fails. Sets $LASTEXITCODE.
function Invoke-Logged {
    param([string]$FilePath, [string[]]$ArgumentList)
    $ErrorActionPreference = "Continue"
    Write-Log "> $FilePath $($ArgumentList -join ' ')"
    $writer = Open-LogWriter
    try {
        & $FilePath @ArgumentList 2>&1 | ForEach-Object {
            $line = "$_"
            $writer.WriteLine($line)
            Write-Host $line
        }
    } finally {
        $writer.Dispose()
    }
}

# For a script-level trap: the scheduled task's console closes on an error,
# so only the log keeps it.
function Write-Failure {
    param($ErrorRecord)
    $message = "Error: $ErrorRecord ($($ErrorRecord.InvocationInfo.PositionMessage))"
    if ($script:LogFile) { Write-Log $message } else { Write-Host $message -ForegroundColor Red }
}

function Test-SshSession {
    return [bool]($env:SSH_CONNECTION -or $env:SSH_CLIENT)
}

# A GUI started over SSH gets no desktop, so the script runs again as a
# scheduled task in the interactive session, from a local copy.
function Start-InDesktopSession {
    param([string]$ScriptPath, [string]$TaskName, [string[]]$Arguments)
    $localDir = Join-Path $env:TEMP $TaskName
    New-Item -ItemType Directory -Force -Path $localDir | Out-Null
    Copy-Item -Force -Path $ScriptPath, (Join-Path $PSScriptRoot "leorunlib.ps1") -Destination $localDir
    $localScript = Join-Path $localDir (Split-Path -Leaf $ScriptPath)
    $quoted = @($Arguments | ForEach-Object { "`"$_`"" })
    $pwshArgs = "-ExecutionPolicy Bypass -File `"$localScript`" $($quoted -join ' ')"

    $action = New-ScheduledTaskAction -Execute "pwsh.exe" -Argument $pwshArgs
    $principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Highest
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 2)
    Register-ScheduledTask -TaskName $TaskName -Action $action -Principal $principal -Settings $settings -Force | Out-Null
    Start-ScheduledTask -TaskName $TaskName
    Start-Sleep -Seconds 1
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false

    Write-Host "$TaskName is starting on the Windows desktop. Log: $script:LogFile" -ForegroundColor Green
}

function Get-MacBranch {
    param([string]$Repo)
    try {
        return git -C (Join-Path $MacProjectsDir $Repo) rev-parse --abbrev-ref HEAD 2>$null
    } catch {
        return ""
    }
}

# Enters the Windows checkout of $Repo on $Branch, else on the branch the Mac
# checkout has, cloning it beside leonardo when it is missing.
function Enter-Checkout {
    param([string]$Repo, [string]$GitLabName, [string]$Branch)
    $checkout = Join-Path $ProjectsDir $Repo
    if (-not (Test-Path $checkout)) {
        $leonardoOrigin = git -C (Join-Path $ProjectsDir "leonardo") remote get-url origin
        $url = $leonardoOrigin -replace '/leonardo(\.git)?$', "/$GitLabName.git"
        Write-Log "Cloning $url into $checkout"
        git clone --recurse-submodules $url $checkout | Out-Host
        Exit-OnFailure "git clone $url"
    }
    if (-not $Branch) {
        $Branch = Get-MacBranch $Repo
    }
    Set-Location $checkout
    if ($Branch -and (git rev-parse --abbrev-ref HEAD) -ne $Branch) {
        git fetch origin | Out-Host
        git checkout $Branch | Out-Host
        Exit-OnFailure "git checkout $Branch"
    }
    # As in leorun.ps1: a branch that cannot fast-forward still runs as checked out.
    git pull --ff-only | Out-Host
    if ($LASTEXITCODE -ne 0) {
        Write-Log "Warning: git pull --ff-only failed, running the local state"
    }
    Write-Log "Running from: $checkout ($(git rev-parse --abbrev-ref HEAD))"
}

function Test-GitCrypted {
    param([string]$FilePath)
    $bytes = [System.IO.File]::ReadAllBytes($FilePath)
    return $bytes.Length -ge 9 -and [System.Text.Encoding]::ASCII.GetString($bytes, 0, 9) -match "GITCRYPT"
}

function Get-SettingsArguments {
    $settingsPath = Join-Path $PWD.Path $CommonsSettings
    if ((Test-Path $settingsPath) -and -not (Test-GitCrypted $settingsPath)) {
        return @("-s", $CommonsSettings)
    }
    return @()
}

function Exit-OnFailure {
    param([string]$What)
    if ($LASTEXITCODE -ne 0) {
        Write-Log "Error: $What failed with exit code $LASTEXITCODE"
        exit $LASTEXITCODE
    }
}

function Split-List {
    param([string]$List)
    return @($List -split ',' | ForEach-Object { $_.Trim() } | Where-Object { $_ })
}

# Removes the locally installed builds of group:artifact coordinates, so Maven
# takes the released jars.
function Remove-LocalBuilds {
    param([string]$Artifacts)
    $repository = Join-Path $env:USERPROFILE ".m2\repository"
    foreach ($coordinate in (Split-List $Artifacts)) {
        $group, $artifact = $coordinate.Split(":")
        $artifactDir = Join-Path $repository (Join-Path ($group -replace '\.', '\') $artifact)
        Get-ChildItem -Directory -Path $artifactDir -ErrorAction SilentlyContinue |
            Where-Object { Test-Path (Join-Path $_.FullName "maven-metadata-local.xml") } |
            ForEach-Object {
                Write-Log "Dropping local build $($_.FullName)"
                Remove-Item -Recurse -Force $_.FullName
            }
    }
}

# Builds and installs one "repo" or "repo[branch]" from its checkout in $ProjectsDir.
function Install-Dependency {
    param([string]$Spec)
    $repo, $branch = $Spec, ""
    if ($Spec -match '^(.+?)\[(.+?)\]$') {
        $repo, $branch = $Matches[1], $Matches[2]
    }
    $checkout = Join-Path $ProjectsDir $repo
    if (-not $branch -and (Test-Path $checkout)) {
        $branch = git -C $checkout rev-parse --abbrev-ref HEAD
    }
    Write-Log ""
    Write-Log "Building $repo"
    Push-Location
    try {
        Enter-Checkout -Repo $repo -GitLabName $repo -Branch $branch
        Invoke-Logged mvn (@("clean", "install", "-DskipTests") + @(Get-SettingsArguments))
        Exit-OnFailure "The $repo build"
    } finally {
        Pop-Location
    }
}

function Initialize-Dependencies {
    param($Run)
    Remove-LocalBuilds $Run.DropLocal
    foreach ($spec in (Split-List $Run.Install)) {
        Install-Dependency $spec
    }
}

# The -D overrides that make the run use the versions Initialize-Dependencies built.
function Get-DependencyArguments {
    param($Run)
    return @(Split-List $Run.MavenProperties | ForEach-Object { "-D$_" })
}
