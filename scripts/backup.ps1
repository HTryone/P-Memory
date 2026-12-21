$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
$exe = Join-Path $root 'dist\pmemory-go.exe'
& $exe backup create --root $root --db (Join-Path $root 'dist\data\pmemory.sqlite3') --backup-dir (Join-Path $root 'dist\backups') --backup-key (Join-Path $root 'dist\.secrets\backup.key')
exit $LASTEXITCODE
