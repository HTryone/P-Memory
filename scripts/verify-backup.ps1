param([Parameter(Mandatory = $true)][string]$File)
$ErrorActionPreference = 'Stop'
$resolved = [System.IO.Path]::GetFullPath($File, (Get-Location).Path)
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
python -m pmemory.cli backup verify --file $resolved
