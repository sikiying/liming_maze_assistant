param([Parameter(Mandatory = $true)][string]$PlanPath)
$ErrorActionPreference = 'Stop'
# Persist the worker revision so update failures can identify the exact helper.
# Shipping this revision also bootstraps older one-file account managers.
$installerRevision = 3
$stage = [System.IO.Path]::GetFullPath((Split-Path -Parent $PlanPath))
$lock = $null
$root = $null
$changed = [System.Collections.Generic.List[object]]::new()
$pendingTemporary = $null
$rollbackFailed = $false
$safeToRestart = $false
$terminatedProcesses = [System.Collections.Generic.List[int]]::new()
$clientNames = @('自动黎明界.exe', 'liming_maze_assistant.exe')
$managerNames = @('多开账户管理.exe', 'liming_multi_account_manager.exe')
$singleEntryModules = @('_internal/liming_maze_assistant.pyc', '_internal/multi_account_manager_app.pyc')

function Test-ClientFile([string]$Name) {
    $candidate = Client-Path $Name
    return ((Test-Path -LiteralPath $candidate -PathType Leaf) -and
            (Get-Item -LiteralPath $candidate -Force).Length -gt 0)
}

function Find-ClientExecutable {
    if ((Test-ClientFile $managerNames[0]) -and
            (Test-ClientFile $singleEntryModules[0]) -and (Test-ClientFile $singleEntryModules[1])) {
        return Join-Path $root $managerNames[0]
    }
    foreach ($name in $clientNames) {
        if (Test-ClientFile $name) { return Join-Path $root $name }
    }
    return $null
}

function Find-RestartExecutable {
    $client = Find-ClientExecutable
    if (!$client) { return $null }
    if ($plan.restart_target -eq 'manager') {
        foreach ($name in $managerNames) {
            if (Test-ClientFile $name) { return Join-Path $root $name }
        }
    }
    # Releases predating the manager only have the original assistant.
    return $client
}

function Assert-NoReparse([string]$Path) {
    $cursor = $Path
    while ($cursor) {
        if (Test-Path -LiteralPath $cursor) {
            if ((Get-Item -LiteralPath $cursor -Force).Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
                throw "Reparse points are not allowed: $cursor"
            }
        }
        if ($cursor -eq $root) { break }
        $cursor = Split-Path -Parent $cursor
    }
}

function Child-Path([string]$Base, [string]$Relative) {
    if ([System.IO.Path]::IsPathRooted($Relative) -or $Relative -match '(^|/)\.\.(/|$)|[\\:*?"<>|\x00-\x1f]') {
        throw 'Invalid relative update path'
    }
    $path = [System.IO.Path]::GetFullPath((Join-Path $Base $Relative.Replace('/', '\')))
    if (!$path.StartsWith($Base.TrimEnd('\') + '\', [System.StringComparison]::OrdinalIgnoreCase)) {
        throw 'Update path escapes its directory'
    }
    Assert-NoReparse $path
    return $path
}

function Client-Path([string]$Relative) {
    $parts = $Relative.Split('/')
    $directories = @('_internal', 'adb', 'assets', 'unit', 'relic_icons', 'reward_icons')
    $files = $clientNames + $managerNames + @('client_version.json', 'priwiki_character_names.json',
        'hoshino_character_names.json', 'labyrinth_mitm_addon.py', 'labyrinth_handoff.py',
        'labyrinth_battle_records.py', 'labyrinth_progress.py', 'labyrinth_protocol.py',
        'labyrinth_shop.py', 'labyrinth_api_test.py', 'game_login_import.py', 'game_servers.py',
        'native_credentials.py', 'run_info.txt', 'UPDATE_README.md', 'THIRD_PARTY_NOTICES_NATIVE.txt')
    # The Chinese readme is supplied as a UTF-16 character sequence for PS 5.1.
    $readme = -join @([char]0x4f7f, [char]0x7528, [char]0x8bf4, [char]0x660e)
    $files += "$readme.txt"
    if ($parts.Count -gt 1) {
        if ($directories -notcontains $parts[0] -or ($parts[0] -eq '_internal' -and
            @('config', 'data', 'logs', 'accounts', '.mitmproxy') -contains $parts[1])) {
            throw 'Update attempted to modify a protected directory'
        }
    } elseif ($files -notcontains $Relative -and $Relative -notmatch '^[a-z0-9_]+_validation\.txt$') {
        throw 'Update attempted to modify a protected file'
    }
    foreach ($part in $parts) {
        if (!$part -or $part -eq '.' -or $part -match '[ .]$|^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\..*)?$') {
            throw 'Invalid Windows file name in update'
        }
    }
    return Child-Path $root $Relative
}

function Hash-Of([string]$Path) {
    $stream = [System.IO.File]::OpenRead($Path)
    $digest = [System.Security.Cryptography.SHA256]::Create()
    try {
        return ([System.BitConverter]::ToString($digest.ComputeHash($stream))).Replace('-', '').ToLowerInvariant()
    } finally {
        $digest.Dispose()
        $stream.Dispose()
    }
}

function Normal-Version([string]$Value) {
    if ($Value -notmatch '^\d{1,4}(\.\d{1,4}){1,3}$') { throw 'Invalid client version' }
    $parts = @($Value.Split('.') | ForEach-Object { [int]$_ })
    while ($parts.Count -lt 4) { $parts += 0 }
    return $parts -join '.'
}

function Assert-InstalledBase {
    $versionPath = Client-Path 'client_version.json'
    $current = [string]$plan.current_version
    if (Test-Path -LiteralPath $versionPath) {
        $current = (Get-Content -LiteralPath $versionPath -Raw -Encoding UTF8 | ConvertFrom-Json).version
    }
    if ((Normal-Version $current) -ne (Normal-Version $plan.manifest.base_version)) {
        throw 'The installed version no longer matches this update'
    }
    foreach ($row in $rows) {
        $destination = Client-Path $row.path
        if ($row.previous_sha256) {
            if (!(Test-Path -LiteralPath $destination -PathType Leaf) -or
                (Hash-Of $destination) -ne $row.previous_sha256) { throw "Base file changed: $($row.path)" }
        } elseif (Test-Path -LiteralPath $destination) { throw "New file already exists: $($row.path)" }
    }
}

function Stop-InstallationProcesses {
    $graceSeconds = 30
    if ($null -ne $plan.shutdown_timeout_seconds) {
        $graceSeconds = [double]$plan.shutdown_timeout_seconds
        if ([double]::IsNaN($graceSeconds) -or $graceSeconds -lt 1 -or $graceSeconds -gt 120) {
            throw 'Invalid shutdown timeout'
        }
    }
    $graceDeadline = [DateTime]::UtcNow.AddSeconds($graceSeconds)
    $forceDeadline = $graceDeadline.AddSeconds(10)
    $requested = @{}
    do {
        # Exact executable paths scope the operation to this installation.
        # Do not kill a process tree: it includes this installer itself.
        $targets = @(Get-Process -Name $processNames -ErrorAction SilentlyContinue |
            Where-Object { $programPaths -contains $_.Path })
        if ($targets.Count -eq 0) { return }
        foreach ($target in $targets) {
            try {
                if (!$requested.ContainsKey($target.Id)) {
                    $requested[$target.Id] = $true
                    $null = $target.CloseMainWindow()
                }
                if ([DateTime]::UtcNow -ge $graceDeadline -and !$target.HasExited) {
                    # Bind the process handle before rechecking its identity so
                    # a recycled PID can never select an unrelated process.
                    $null = $target.Handle
                    if ($programPaths -contains $target.MainModule.FileName) {
                        $stoppedId = $target.Id
                        $target.Kill()
                        $null = $target.WaitForExit(2000)
                        $terminatedProcesses.Add($stoppedId)
                    }
                }
            } catch {
                if (!$target.HasExited) { throw }
            } finally {
                $target.Dispose()
            }
        }
        if ([DateTime]::UtcNow -ge $forceDeadline) {
            throw 'Processes from this installation could not exit; installed files were not changed'
        }
        Start-Sleep -Milliseconds 200
    } while ($true)
}

function Save-Result([bool]$Success, [string]$Message) {
    $result = @{success=$Success; version=$plan.manifest.version; message=$Message; installer_revision=$installerRevision;
        backup=(Join-Path $stage 'backup'); time=[DateTime]::UtcNow.ToString('o');
        terminated_processes=@($terminatedProcesses)}
    $json = $result | ConvertTo-Json -Depth 5
    $utf8 = [System.Text.UTF8Encoding]::new($false)
    [System.IO.File]::WriteAllText((Join-Path $stage 'result.json'), $json, $utf8)
    $temporary = Join-Path $root '.updates/last_result.json.tmp'
    [System.IO.File]::WriteAllText($temporary, $json, $utf8)
    Move-Item -LiteralPath $temporary -Destination (Join-Path $root '.updates/last_result.json') -Force
}

try {
    $plan = Get-Content -LiteralPath $PlanPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($plan.restart_target -and $plan.restart_target -notin @('client', 'manager')) {
        throw 'Invalid restart target'
    }
    $root = [System.IO.Path]::GetFullPath($plan.root).TrimEnd('\')
    $updates = Child-Path $root '.updates'
    if ((Split-Path -Parent $stage) -ne $updates -or $plan.manifest.app -ne 'liming_maze_assistant' -or
            $plan.manifest.schema -ne 1) { throw 'Invalid update plan' }
    Assert-NoReparse $stage
    $lockPath = Child-Path $root '.updates/install.lock'
    $lock = [System.IO.File]::Open($lockPath, 'OpenOrCreate', 'ReadWrite', 'None')
    if (!(Find-ClientExecutable)) { throw 'Incomplete installed client' }
    $programPaths = @($clientNames + $managerNames | ForEach-Object { Join-Path $root $_ })
    $processNames = @($clientNames + $managerNames | ForEach-Object { [IO.Path]::GetFileNameWithoutExtension($_) })
    $rows = @($plan.manifest.files) + @($plan.manifest.delete)
    $names = @{}
    foreach ($row in $rows) {
        $destination = Client-Path $row.path
        if ($names.ContainsKey($destination)) { throw 'Duplicate update file' }
        $names[$destination] = $true
    }
    Assert-InstalledBase
    foreach ($row in $plan.manifest.files) {
        $source = Child-Path $stage ('files/' + $row.path)
        if (!(Test-Path -LiteralPath $source -PathType Leaf) -or (Get-Item -LiteralPath $source).Length -ne $row.size -or
                (Hash-Of $source) -ne $row.sha256) { throw "Staged file failed verification: $($row.path)" }
    }
    Stop-InstallationProcesses
    Assert-InstalledBase
    $safeToRestart = $true
    # Complete the backup before touching any installed file.
    foreach ($row in $rows) {
        $destination = Client-Path $row.path
        if ($row.previous_sha256) {
            $backup = Child-Path $stage ('backup/' + $row.path)
            New-Item -ItemType Directory -Path (Split-Path -Parent $backup) -Force | Out-Null
            Copy-Item -LiteralPath $destination -Destination $backup
            if ((Hash-Of $backup) -ne $row.previous_sha256) { throw 'Backup verification failed' }
        }
    }
    $ordered = @($plan.manifest.files | Sort-Object @{Expression={ $_.path -eq 'client_version.json' }}, path)
    foreach ($row in $ordered) {
        $destination = Client-Path $row.path
        $source = Child-Path $stage ('files/' + $row.path)
        New-Item -ItemType Directory -Path (Split-Path -Parent $destination) -Force | Out-Null
        $changed.Add($row)
        $pendingTemporary = $destination + '.update-' + [Guid]::NewGuid().ToString('N')
        Copy-Item -LiteralPath $source -Destination $pendingTemporary
        Move-Item -LiteralPath $pendingTemporary -Destination $destination -Force
        $pendingTemporary = $null
        if ((Hash-Of $destination) -ne $row.sha256) { throw 'Installed file failed verification' }
    }
    foreach ($row in $plan.manifest.delete) {
        $destination = Client-Path $row.path
        $changed.Add($row)
        Remove-Item -LiteralPath $destination -Force
    }
    if (!(Find-ClientExecutable)) { throw 'Updated client is missing its executable or application modules' }
    Save-Result $true "Updated to V$($plan.manifest.version)."
} catch {
    $failure = $_.Exception.Message
    if ($pendingTemporary -and (Test-Path -LiteralPath $pendingTemporary)) {
        Remove-Item -LiteralPath $pendingTemporary -Force -ErrorAction SilentlyContinue
    }
    for ($index = $changed.Count - 1; $index -ge 0; $index--) {
        $row = $changed[$index]
        try {
            $destination = Client-Path $row.path
            if ($row.previous_sha256) {
                if (!(Test-Path -LiteralPath $destination -PathType Leaf) -or (Hash-Of $destination) -ne $row.previous_sha256) {
                    $backup = Child-Path $stage ('backup/' + $row.path)
                    Copy-Item -LiteralPath $backup -Destination $destination -Force
                }
                if ((Hash-Of $destination) -ne $row.previous_sha256) { throw 'Rollback hash mismatch' }
            } elseif (Test-Path -LiteralPath $destination) {
                Remove-Item -LiteralPath $destination -Force
            }
        } catch { $rollbackFailed = $true }
    }
    if ($root -and $lock) {
        $message = "Update failed; original files preserved/restored. $failure"
        if ($rollbackFailed) { $message = "Update failed; restore files from $stage\backup. $failure" }
        Save-Result $false $message
    }
} finally {
    if ($lock) { $lock.Dispose() }
}

if ($safeToRestart -and !$rollbackFailed -and $plan.restart) {
    # A restarted frozen program must not inherit the old bootloader session.
    $env:PYINSTALLER_RESET_ENVIRONMENT = '1'
    foreach ($name in @([Environment]::GetEnvironmentVariables('Process').Keys)) {
        if ($name.StartsWith('_PYI_') -or $name -eq '_MEIPASS2') {
            [Environment]::SetEnvironmentVariable($name, $null, 'Process')
        }
    }
    $exe = Find-RestartExecutable
    if (!$exe -or !(Test-Path -LiteralPath $exe -PathType Leaf)) { exit }
    if ($plan.restart_target -ne 'manager' -and $plan.serial -match '^[a-zA-Z0-9_.:\-\[\]]{1,160}$') {
        Start-Process -FilePath $exe -ArgumentList @('--serial', $plan.serial) -WorkingDirectory $root
    } else {
        Start-Process -FilePath $exe -WorkingDirectory $root
    }
}
