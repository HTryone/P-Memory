$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot\..
python -m pmemory.cli backup create
