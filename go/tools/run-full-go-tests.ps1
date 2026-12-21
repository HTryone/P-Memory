[CmdletBinding()]
param(
    [string]$GoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
)

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $GoRoot

$env:HTTP_PROXY = 'http://127.0.0.1:10808'
$env:HTTPS_PROXY = 'http://127.0.0.1:10808'
$env:GOCACHE = Join-Path $GoRoot '.gocache'
$env:GOTMPDIR = Join-Path $GoRoot '.gotmp'
$env:GOPATH = Join-Path $GoRoot '.gopath'
$env:GOMODCACHE = Join-Path $GoRoot '.gopath\pkg\mod'
$env:GOSUMDB = 'off'
$env:GOFLAGS = '-mod=mod'

New-Item -ItemType Directory -Force -Path $env:GOCACHE, $env:GOTMPDIR, $env:GOMODCACHE | Out-Null

Write-Output '=== GOFMT ==='
$unformatted = gofmt -l .\cmd .\internal
if ($unformatted) {
    throw "Unformatted files:`n$unformatted"
}
Write-Output 'PASS gofmt'

Write-Output '=== GO VET ==='
go vet ./...
if ($LASTEXITCODE -ne 0) { throw 'go vet failed' }
Write-Output 'PASS go vet'

Write-Output '=== GO TEST ==='
go test ./... -count=1
if ($LASTEXITCODE -ne 0) { throw 'go test failed' }
Write-Output 'PASS go test'

Write-Output '=== GO BUILD ==='
New-Item -ItemType Directory -Force -Path (Join-Path $GoRoot 'dist') | Out-Null
go build -o .\dist\pmemory-go.exe .\cmd\pmemory
if ($LASTEXITCODE -ne 0) { throw 'go build failed' }
Write-Output 'PASS go build'

Write-Output 'ALL GO TESTS PASS'
