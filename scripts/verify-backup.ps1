param([Parameter(Mandatory = $true)][string]$File)
$ErrorActionPreference = 'Stop'
if ([System.IO.Path]::IsPathRooted($File)) {
    $resolved = [System.IO.Path]::GetFullPath($File)
} else {
    $resolved = [System.IO.Path]::GetFullPath((Join-Path (Get-Location).Path $File))
}
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
python -m pmemory.cli backup verify --file $resolved
