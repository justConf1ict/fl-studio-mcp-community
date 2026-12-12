param(
    [switch]$SkipUiBuild,
    [switch]$SkipFetch,
    [switch]$InstallToUserVst3,
    [switch]$InstallToSystemVst3,
    [ValidateSet("Release", "Debug", "RelWithDebInfo", "MinSizeRel")]
    [string]$Config = "Release"
)

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$pluginDir = Join-Path $repoRoot "effector_is_code"
$buildDir = Join-Path $pluginDir "build"

function Assert-FlStudioClosed {
    if (Get-Process -Name 'FL64','FL','FL64 (scaled)','FL (scaled)' -ErrorAction SilentlyContinue) {
        throw "Close FL Studio before installing EffectorIsCode."
    }
}

function Invoke-Checked {
    param([scriptblock]$Cmd, [string]$Label)
    & $Cmd
    if ($LASTEXITCODE -ne 0) {
        throw "Failed ($LASTEXITCODE): $Label"
    }
}

if ($InstallToUserVst3 -and $InstallToSystemVst3) {
    throw "Choose one VST3 install location."
}
if ($InstallToUserVst3 -or $InstallToSystemVst3) {
    Assert-FlStudioClosed
}

if (-not $SkipFetch) {
    & (Join-Path $PSScriptRoot "Fetch-EffectorDeps.ps1")
}

if (-not $SkipUiBuild) {
    Write-Host "==> Building EffectorIsCode UI..."
    Push-Location (Join-Path $pluginDir "ui")
    try {
        if (-not (Test-Path "node_modules")) {
            Invoke-Checked { npm.cmd ci --no-audit --no-fund } "npm ci"
        }
        Invoke-Checked { npm.cmd test } "npm test"
        Invoke-Checked { npm.cmd run build } "npm run build"
    } finally {
        Pop-Location
    }
}

Write-Host "==> Configuring CMake (VS 2022 x64)..."
# Select the 64-bit compiler host when creating a build tree. Older trees
# must retain their original generator toolset until the next clean build.
$toolset = @()
if (-not (Test-Path -LiteralPath (Join-Path $buildDir "CMakeCache.txt"))) {
    $toolset = @("-T", "host=x64")
}
Invoke-Checked {
    cmake -S $pluginDir -B $buildDir -G "Visual Studio 17 2022" -A x64 @toolset
} "cmake configure"

Write-Host "==> Building EffectorIsCode_VST3 and tests ($Config)..."
Invoke-Checked {
    cmake --build $buildDir --config $Config --target EffectorIsCode_VST3 effector_tests effector_editor_tests --parallel 2 -- /p:PreferredToolArchitecture=x64
} "cmake build"

Invoke-Checked {
    ctest --test-dir $buildDir -C $Config --output-on-failure
} "ctest"

$vst3Source = Join-Path $buildDir "EffectorIsCode_artefacts\$Config\VST3\EffectorIsCode.vst3"
foreach ($name in "EffectorIsCode.vst3", "CmajPerformer.dll") {
    $requiredFile = Join-Path $vst3Source "Contents\x86_64-win\$name"
    if (-not (Test-Path -LiteralPath $requiredFile -PathType Leaf)) {
        throw "Expected VST3 bundle file not found at $requiredFile"
    }
}
Write-Host "==> Built VST3 bundle: $vst3Source"

if ($InstallToUserVst3 -or $InstallToSystemVst3) {
    Assert-FlStudioClosed
    $destRoot = if ($InstallToUserVst3) {
        Join-Path $env:LOCALAPPDATA "Programs\Common\VST3"
    } else {
        Join-Path $env:CommonProgramFiles "VST3"
    }
    New-Item -ItemType Directory -Force -Path $destRoot | Out-Null
    Copy-Item -Recurse -Force -LiteralPath $vst3Source -Destination $destRoot
    Write-Host "==> Installed EffectorIsCode.vst3 in $destRoot"
}

Write-Host "==> Done."
