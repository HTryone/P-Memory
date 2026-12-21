param([Parameter(Mandatory = $true)][string]$File)
$ErrorActionPreference = 'Stop'
if ([System.IO.Path]::IsPathRooted($File)) {
    $resolved = [System.IO.Path]::GetFullPath($File)
} else {
    $resolved = [System.IO.Path]::GetFullPath((Join-Path (Get-Location).Path $File))
}
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
$exe = Join-Path $root 'dist\pmemory-go.exe'
& $exe backup verify --root $root --file $resolved --backup-dir (Join-Path $root 'dist\backups') --backup-key (Join-Path $root 'dist\.secrets\backup.key')
exit $LASTEXITCODE
