$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
$startScript = Join-Path $root 'scripts\start-server.ps1'
$stopScript = Join-Path $root 'scripts\stop-server.ps1'
$desktop = [Environment]::GetFolderPath('Desktop')
$startup = [Environment]::GetFolderPath('Startup')

if (-not (Test-Path -LiteralPath $startScript)) {
    throw "Start script not found: $startScript"
}
if (-not (Test-Path -LiteralPath $stopScript)) {
    throw "Stop script not found: $stopScript"
}
if (-not (Test-Path -LiteralPath $desktop)) {
    throw "Desktop folder not found: $desktop"
}
if (-not (Test-Path -LiteralPath $startup)) {
    New-Item -ItemType Directory -Path $startup -Force | Out-Null
}

$powershell = Join-Path $PSHOME 'powershell.exe'
if (-not (Test-Path -LiteralPath $powershell)) {
    $powershell = 'powershell.exe'
}

$shell = New-Object -ComObject WScript.Shell

function New-PmemoryShortcut {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][string]$TargetScript,
        [string]$Description
    )

    $shortcutPath = Join-Path $Path "$Name.lnk"
    $shortcut = $shell.CreateShortcut($shortcutPath)
    $shortcut.TargetPath = $powershell
    $shortcut.Arguments = '-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "{0}"' -f $TargetScript
    $shortcut.WorkingDirectory = $root
    $shortcut.IconLocation = "$powershell,0"
    $shortcut.Description = $Description
    $shortcut.Save()
    Write-Output "SHORTCUT $shortcutPath"
}

New-PmemoryShortcut `
    -Path $desktop `
    -Name 'P-Memory 启动' `
    -TargetScript $startScript `
    -Description 'Start the local P-Memory service (idempotent).'

New-PmemoryShortcut `
    -Path $desktop `
    -Name 'P-Memory 停止' `
    -TargetScript $stopScript `
    -Description 'Stop the local P-Memory service.'

New-PmemoryShortcut `
    -Path $startup `
    -Name 'P-Memory 开机启动' `
    -TargetScript $startScript `
    -Description 'Start the local P-Memory service at login (idempotent).'

Write-Output "DONE desktop=$desktop startup=$startup"
