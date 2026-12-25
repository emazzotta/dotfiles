function Sync-ProfileAndModules {
    param(
        [Parameter(Mandatory=$true)]
        [System.Management.Automation.Runspaces.PSSession]$Session,
        [Parameter(Mandatory=$true)]
        [string]$SourceProfilePath,
        [Parameter(Mandatory=$true)]
        [string]$DestProfilePath
    )

    Invoke-Command -Session $Session -ScriptBlock {
        param($SourceProfile, $DestProfile)

        function Copy-IfDifferent {
            param($Source, $Dest)

            if (-not (Test-Path $Source)) {
                return $false
            }

            $shouldCopy = $false

            if (-not (Test-Path $Dest)) {
                $shouldCopy = $true
            } else {
                $sourceHash = (Get-FileHash $Source -Algorithm MD5).Hash
                $destHash = (Get-FileHash $Dest -Algorithm MD5).Hash
                if ($sourceHash -ne $destHash) {
                    $shouldCopy = $true
                }
            }

            if ($shouldCopy) {
                $destDir = Split-Path -Parent $Dest
                if (-not (Test-Path $destDir)) {
                    New-Item -ItemType Directory -Path $destDir -Force | Out-Null
                }
                Copy-Item -Path $Source -Destination $Dest -Force
                return $true
            }
            return $false
        }

        Set-Location ~

        $copiedCount = 0
        $deletedCount = 0

        if (Copy-IfDifferent $SourceProfile $DestProfile) {
            $copiedCount++
            Write-Host "✅ Profile copied: $(Split-Path -Leaf $DestProfile)" -ForegroundColor Green
        }

        $sourceModulesDir = Join-Path (Split-Path -Parent $SourceProfile) "modules"
        $destModulesDir = Join-Path (Split-Path -Parent $DestProfile) "modules"

        if (Test-Path $sourceModulesDir) {
            if (-not (Test-Path $destModulesDir)) {
                New-Item -ItemType Directory -Path $destModulesDir -Force | Out-Null
            }

            $sourceModuleFiles = Get-ChildItem -Path $sourceModulesDir -Filter "*.ps1" -ErrorAction SilentlyContinue
            $sourceModuleNames = $sourceModuleFiles | ForEach-Object { $_.Name }

            foreach ($moduleFile in $sourceModuleFiles) {
                $destModulePath = Join-Path $destModulesDir $moduleFile.Name
                if (Copy-IfDifferent $moduleFile.FullName $destModulePath) {
                    $copiedCount++
                    Write-Host "✅ Module copied: $($moduleFile.Name)" -ForegroundColor Green
                }
            }

            $destModuleFiles = Get-ChildItem -Path $destModulesDir -Filter "*.ps1" -ErrorAction SilentlyContinue
            foreach ($destModule in $destModuleFiles) {
                if ($destModule.Name -notin $sourceModuleNames) {
                    Remove-Item $destModule.FullName -Force
                    $deletedCount++
                    Write-Host "🗑️  Module deleted: $($destModule.Name)" -ForegroundColor Gray
                }
            }
        }

        foreach ($version in 25, 26) {
            $propsName = "LEONARDO_$version.props"
            $macPropsPath = "\\Mac\Home\.leonardo\$version\$propsName"
            $winPropsDir = Join-Path $env:USERPROFILE ".leonardo\$version"
            $winPropsPath = Join-Path $winPropsDir $propsName

            if (Test-Path -LiteralPath $macPropsPath) {
                if (-not (Test-Path $winPropsDir)) {
                    New-Item -ItemType Directory -Path $winPropsDir -Force | Out-Null
                }
                $macContent = Get-Content -LiteralPath $macPropsPath -Raw
                $winContent = [regex]::Replace($macContent, '/Users/emanuelemazzotta([^\s"''=]*)', {
                    param($m)
                    '\\\\Mac\\Home' + ($m.Groups[1].Value -replace '/', '\\')
                })

                $needsWrite = $true
                if (Test-Path -LiteralPath $winPropsPath) {
                    $currentContent = Get-Content -LiteralPath $winPropsPath -Raw
                    if ($currentContent -ceq $winContent) {
                        $needsWrite = $false
                    }
                }

                if ($needsWrite) {
                    Set-Content -LiteralPath $winPropsPath -Value $winContent -NoNewline -Encoding UTF8
                    $copiedCount++
                    Write-Host "✅ Props copied: $propsName (paths rewritten to \\Mac\Home)" -ForegroundColor Green
                }
            } else {
                Write-Host "⚠️  Mac props not reachable at $macPropsPath" -ForegroundColor Yellow
            }
        }

        if ($copiedCount -eq 0 -and $deletedCount -eq 0) {
            Write-Host "✓ All files up to date" -ForegroundColor Gray
        } else {
            if ($copiedCount -gt 0) {
                Write-Host "✅ Synced $copiedCount file(s)" -ForegroundColor Green
            }
            if ($deletedCount -gt 0) {
                Write-Host "🗑️  Deleted $deletedCount obsolete file(s)" -ForegroundColor Gray
            }
        }

        if (Test-Path $DestProfile) {
            try {
                . $DestProfile
                Write-Host "✅ Profile loaded" -ForegroundColor Green
            } catch {
                Write-Host "⚠️  Error loading profile: $_" -ForegroundColor Yellow
            }
        }

    } -ArgumentList $SourceProfilePath, $DestProfilePath
}

function New-SSHSession {
    param([Parameter(Mandatory=$true)][hashtable]$Params)

    $target = "$($Params.UserName)@$($Params.HostName):$($Params.Port)"
    Write-Host "🔌 Connecting to $target..." -ForegroundColor Cyan

    $sw = [Diagnostics.Stopwatch]::StartNew()
    $err = $null
    $session = New-PSSession @Params -ErrorAction SilentlyContinue -ErrorVariable err
    $sw.Stop()
    $elapsed = [int]$sw.Elapsed.TotalSeconds

    if ($session) {
        Write-Host "   ✓ Connected in ${elapsed}s" -ForegroundColor Green
        return $session
    }

    Write-Host "   ✗ Failed after ${elapsed}s" -ForegroundColor Red
    foreach ($e in $err) {
        Write-Host "   $($e.Exception.Message)" -ForegroundColor DarkYellow
    }
    return $null
}

function Connect-Devhost-VM {
    if (-not $DevhostAddress) {
        Write-Host "Set `$DevhostAddress in modules\Private.ps1" -ForegroundColor Red
        return
    }
    $DotfilesProfilePath = "\\Mac\Home\Projects\private\dotfiles\powershell\.config\powershell\Microsoft.PowerShell_profile.ps1"
    $CustomProfilePath = "C:\Users\Administrator\Documents\WindowsPowerShell\Microsoft.PowerShell_profile.ps1"

    $session = New-SSHSession -Params @{
        HostName = $DevhostAddress
        UserName = "administrator"
        SSHTransport = $true
        Port = 2222
    }
    if (-not $session) { return }
    Sync-ProfileAndModules -Session $session -SourceProfilePath $DotfilesProfilePath -DestProfilePath $CustomProfilePath
    Enter-PSSession -Session $session
}

function Connect-Parallels-VM {
    $DotfilesProfilePath = "\\Mac\Home\Projects\private\dotfiles\powershell\.config\powershell\Microsoft.PowerShell_profile.ps1"
    $CustomProfilePath = "C:\Users\emanuelemazzotta\Documents\WindowsPowerShell\Microsoft.PowerShell_profile.ps1"

    $session = New-SSHSession -Params @{
        HostName = "EMANUELE-PARALLELS.local"
        UserName = "emanuelemazzotta"
        SSHTransport = $true
        Port = 22
    }
    if (-not $session) { return }
    Sync-ProfileAndModules -Session $session -SourceProfilePath $DotfilesProfilePath -DestProfilePath $CustomProfilePath
    Enter-PSSession -Session $session
}

function Connect-LeonardoVPN {
    param(
        [switch]$Disconnect,
        [switch]$Status
    )

    $VpnName = "LeonardoVPN"

    $connection = Get-VpnConnection -Name $VpnName -ErrorAction SilentlyContinue
    if (-not $connection) {
        Write-Host "VPN '$VpnName' not found" -ForegroundColor Red
        return
    }

    $state = $connection.ConnectionStatus

    if ($Status) {
        Write-Host "VPN Status: $state" -ForegroundColor $(if ($state -eq "Connected") { "Green" } else { "Yellow" })
        return
    }

    if ($Disconnect) {
        if ($state -eq "Disconnected") {
            Write-Host "$VpnName is already disconnected — skipping." -ForegroundColor Yellow
            return
        }

        Write-Host "Disconnecting from $VpnName..." -ForegroundColor Yellow
        Start-InGUI rasphone -h $VpnName
        return
    }

    if ($state -eq "Connected") {
        Write-Host "$VpnName is already connected — skipping." -ForegroundColor Green
        return
    }

    Set-DnsClientGlobalSetting -SuffixSearchList @("leonardo.local")
    Write-Host "Connecting to $VpnName..." -ForegroundColor Cyan
    Start-InGUI rasphone -d $VpnName
}

function Set-Up-SSH-Access {
    Add-WindowsCapability -Online -Name OpenSSH.Server~~~~0.0.1.0
    Start-Service sshd
    Set-Service -Name sshd -StartupType 'Automatic'
    New-NetFirewallRule -Name sshd -DisplayName 'OpenSSH Server (sshd)' -Enabled True -Direction Inbound -Protocol TCP -Action Allow -LocalPort 22
    choco install powershell-core -y
    Add-Content -Path "C:\ProgramData\ssh\sshd_config" -Value 'Subsystem powershell "C:/Program Files/PowerShell/7/pwsh.exe" -sshs -NoLogo -NoProfile'
    Restart-Service sshd
}
