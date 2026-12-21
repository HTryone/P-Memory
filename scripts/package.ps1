param(
    [string]$Version,
    [string[]]$Targets = @('windows-amd64')
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$goDir = Join-Path $root 'go'
$binDir = Join-Path $root 'bin'

if (-not $Version) {
    $mcp = Get-Content -Raw -LiteralPath (Join-Path $goDir 'internal\server\mcp.go')
    if ($mcp -match 'mcpServiceVersion\s+=\s+"([^"]+)"') {
        $Version = $Matches[1]
    } else {
        throw "Unable to read version from go\internal\server\mcp.go"
    }
}

New-Item -ItemType Directory -Force -Path $binDir | Out-Null

foreach ($target in $Targets) {
    switch ($target) {
        'windows-amd64' {
            $env:GOOS = 'windows'
            $env:GOARCH = 'amd64'
            $output = "pmemory-go-$Version-windows-amd64.exe"
        }
        'linux-amd64' {
            $env:GOOS = 'linux'
            $env:GOARCH = 'amd64'
            $output = "pmemory-go-$Version-linux-amd64"
        }
        'linux-arm64' {
            $env:GOOS = 'linux'
            $env:GOARCH = 'arm64'
            $output = "pmemory-go-$Version-linux-arm64"
        }
        default {
            throw "Unsupported target: $target"
        }
    }

    Push-Location $goDir
    try {
        go build -trimpath -ldflags "-s -w" -o (Join-Path $binDir $output) .\cmd\pmemory
        if ($LASTEXITCODE -ne 0) {
            throw "go build failed for $target"
        }
    } finally {
        Pop-Location
    }

    Write-Output "built bin\$output"
}
