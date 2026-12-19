param([string]$Destination = (Join-Path (Split-Path -Parent $PSScriptRoot) 'dist\UUDisplaySwitch.exe'))
$ErrorActionPreference = 'Stop'

$repoRoot = Split-Path -Parent $PSScriptRoot
$cmdDir = Join-Path $repoRoot 'cmd\uudisplayswitch'

$go = (Get-Command go -ErrorAction SilentlyContinue).Source
if (-not $go) { $go = Join-Path $env:ProgramFiles 'Go\bin\go.exe' }
if (-not (Test-Path -LiteralPath $go)) { throw 'Go toolchain is required.' }

$Destination = [IO.Path]::GetFullPath($Destination)
if ($Destination.EndsWith('.exe', [StringComparison]::OrdinalIgnoreCase)) {
    $outExe = $Destination
    $outDir = Split-Path -Parent $outExe
} else {
    $outDir = $Destination
    $outExe = Join-Path $outDir 'UUDisplaySwitch.exe'
}

$sysoPath = Join-Path $cmdDir 'rsrc_windows_amd64.syso'
$hadCgoEnv = Test-Path Env:CGO_ENABLED
$prevCgoEnabled = $env:CGO_ENABLED
Push-Location $repoRoot
try {
    $env:CGO_ENABLED = '0'

    & $go test ./...
    if ($LASTEXITCODE -ne 0) { throw 'Go tests failed.' }

    & $go vet ./...
    if ($LASTEXITCODE -ne 0) { throw 'Go vet analysis failed.' }

    $defaultDist = Join-Path $repoRoot 'dist'
    if ($outDir -eq $defaultDist -and (Test-Path -LiteralPath $defaultDist)) {
        Remove-Item -LiteralPath $defaultDist -Recurse -Force
    }
    New-Item -ItemType Directory -Path $outDir -Force | Out-Null

    & $go run ./internal/genrsrc -ico (Join-Path $cmdDir 'app.ico') -manifest (Join-Path $cmdDir 'app.manifest') -o $sysoPath
    if ($LASTEXITCODE -ne 0) { throw 'PE resource (.syso) generation failed.' }

    & $go build -trimpath -ldflags '-s -w -H windowsgui' -o $outExe ./cmd/uudisplayswitch
    if ($LASTEXITCODE -ne 0) { throw 'Go build failed.' }

    if (-not (Test-Path -LiteralPath $outExe)) {
        throw "Missing published executable: $outExe"
    }
    Write-Output "Published: $outExe"
} finally {
    if ($hadCgoEnv) {
        $env:CGO_ENABLED = $prevCgoEnabled
    } else {
        Remove-Item Env:CGO_ENABLED -ErrorAction SilentlyContinue
    }
    if (Test-Path -LiteralPath $sysoPath) {
        Remove-Item -LiteralPath $sysoPath -Force -ErrorAction SilentlyContinue
    }
    Pop-Location
}
