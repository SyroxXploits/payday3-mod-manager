[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$root = (Resolve-Path -LiteralPath $PSScriptRoot).Path

foreach ($name in @("build", "dist")) {
    $target = Join-Path $root $name
    if (Test-Path -LiteralPath $target) {
        $resolved = (Resolve-Path -LiteralPath $target).Path
        $prefix = $root.TrimEnd([IO.Path]::DirectorySeparatorChar) + [IO.Path]::DirectorySeparatorChar
        if (-not $resolved.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) {
            throw "Refusing to clean outside the project: $resolved"
        }
        Remove-Item -LiteralPath $resolved -Recurse -Force
    }
}

Push-Location $root
try {
    py -3.12 -m unittest -q
    if ($LASTEXITCODE -ne 0) {
        throw "The test suite failed with exit code $LASTEXITCODE."
    }
    py -3.12 -m PyInstaller --clean --noconfirm PAYDAY3ModManager.spec
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller failed with exit code $LASTEXITCODE."
    }
    $exe = Join-Path $root "dist\PAYDAY3ModManager.exe"
    if (-not (Test-Path -LiteralPath $exe)) {
        throw "The release executable was not created."
    }
    Get-FileHash -LiteralPath $exe -Algorithm SHA256 |
        ForEach-Object { "{0}  PAYDAY3ModManager.exe" -f $_.Hash.ToLowerInvariant() } |
        Set-Content -LiteralPath (Join-Path $root "dist\PAYDAY3ModManager.exe.sha256") -Encoding ascii
    Get-Item -LiteralPath $exe
} finally {
    Pop-Location
}
