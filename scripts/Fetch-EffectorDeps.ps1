param(
    [string]$Root = (Join-Path $PSScriptRoot "..\effector_is_code\third_party")
)

$ErrorActionPreference = "Stop"
New-Item -ItemType Directory -Force -Path $Root | Out-Null
$Root = (Resolve-Path -LiteralPath $Root).Path

function Assert-EffectorHash {
    param([string]$Path, [string]$Sha256)
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath $Path).Hash -ne $Sha256) {
        throw "SHA-256 mismatch for $Path. Inspect the file and move it aside before retrying."
    }
}

function Get-EffectorFile {
    param([string]$Path, [string]$Url, [string]$Sha256)
    if (Test-Path -LiteralPath $Path -PathType Leaf) {
        Assert-EffectorHash $Path $Sha256
        return
    }
    New-Item -ItemType Directory -Force -Path (Split-Path $Path) | Out-Null
    $partial = "$Path.$([guid]::NewGuid().ToString('N')).part"
    Write-Host "==> Downloading $(Split-Path $Path -Leaf)"
    try {
        curl.exe -fsSL --retry 3 --connect-timeout 30 --max-time 300 -o $partial $Url
        if ($LASTEXITCODE) { throw "Download failed: $Url" }
        Assert-EffectorHash $partial $Sha256
        Move-Item -LiteralPath $partial -Destination $Path
    } finally {
        if (Test-Path -LiteralPath $partial) { Remove-Item -LiteralPath $partial }
    }
}

function Assert-EffectorRevision {
    param([string]$Path, [string]$Revision)
    $head = git -C $Path rev-parse HEAD
    if ($LASTEXITCODE -or $head -ne $Revision) {
        throw "Expected revision $Revision at $Path. Move the existing directory aside to fetch a fresh copy."
    }
}

function Get-EffectorSource {
    param([string]$Path, [string]$Repo, [string]$Tag, [string]$Revision)
    if (-not (Test-Path -LiteralPath $Path)) {
        Write-Host "==> Cloning $Repo $Tag"
        git -c core.longpaths=true clone --depth 1 --branch $Tag "https://github.com/$Repo.git" $Path
        if ($LASTEXITCODE) { throw "Could not clone $Repo at $Tag" }
    }
    Assert-EffectorRevision $Path $Revision
}

Get-EffectorSource (Join-Path $Root "JUCE") "juce-framework/JUCE" "8.0.6" "51a8a6d7aeae7326956d747737ccf1575e61e209"
$cmajorRepo = Join-Path $Root "cmajor"
Get-EffectorSource $cmajorRepo "cmajor-lang/cmajor" "1.0.3209" "2d6ceb641b6f121b44d64e6f0cd134dbabfaa122"
$choc = Join-Path $cmajorRepo "include\choc"
if (-not (Test-Path -LiteralPath (Join-Path $choc "choc\platform\choc_DynamicLibrary.h"))) {
    git -C $cmajorRepo -c "url.https://github.com/.insteadOf=git@github.com:" submodule update --init --depth 1 include/choc
    if ($LASTEXITCODE) { throw "Could not fetch Cmajor's CHOC headers." }
}
Assert-EffectorRevision $choc "fd7957101903640d2f2cb5fe3432fe77e47fd140"

# Extract just the performer. Never launch the Cmajor installer.
$cmajorBinDir = Join-Path $Root "cmajor_bin"
$cmajorDll = Join-Path $cmajorBinDir "CmajPerformer.dll"
if (-not (Test-Path -LiteralPath $cmajorDll -PathType Leaf)) {
    $cmajorExe = Join-Path $Root "cmajor_win_x64.exe"
    Get-EffectorFile $cmajorExe "https://github.com/cmajor-lang/cmajor/releases/download/1.0.3209/cmajor_win_x64.exe" "5171e41b76717197d0e2e497b8ffe57787507aebd95ce83cfb9369535801d10f"
    $innoDir = Join-Path $Root "innounp"
    $innoExe = Join-Path $innoDir "innounp.exe"
    if (-not (Test-Path -LiteralPath $innoExe -PathType Leaf)) {
        $innoZip = Join-Path $innoDir "innounp-2.zip"
        Get-EffectorFile $innoZip "https://github.com/jrathlev/InnoUnpacker-Windows-GUI/releases/download/ui_2_2_14/innounp-2.zip" "078ddb005aa17e669f0b5545980bff92200f7401418174172dca0d75f9e5d8f0"
        Expand-Archive -Force -LiteralPath $innoZip -DestinationPath $innoDir
    }
    Assert-EffectorHash $innoExe "516be0ae6b7d7e402e31e6bc2c9f81f6f0b5552beb68e88676da7af4bd95b16d"
    New-Item -ItemType Directory -Force -Path $cmajorBinDir | Out-Null
    & $innoExe -x -e -y "-d$cmajorBinDir" $cmajorExe "{app}\CmajPerformer.dll"
    if ($LASTEXITCODE) { throw "Could not extract CmajPerformer.dll." }
}
Assert-EffectorHash $cmajorDll "95b7d46c6707a5c3ef726ae504848de5ae2fed25b40fd7afee60520553864623"

$webView = Join-Path $Root "webview2\Microsoft.Web.WebView2.1.0.2903.40"
$header = Join-Path $webView "build\native\include\WebView2.h"
$loader = Join-Path $webView "build\native\x64\WebView2LoaderStatic.lib"
if (-not (Test-Path -LiteralPath $header) -or -not (Test-Path -LiteralPath $loader)) {
    $archive = Join-Path $Root "Microsoft.Web.WebView2.1.0.2903.40.zip"
    Get-EffectorFile $archive "https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/1.0.2903.40/microsoft.web.webview2.1.0.2903.40.nupkg" "ef128016dd1e51c59178c827ed5b8aa3322c57afa8675d930f8109505542ad74"
    Expand-Archive -Force -LiteralPath $archive -DestinationPath $webView
}
Assert-EffectorHash $header "8d298691104964129bd6bd8fc3119608607d794135752dc02217f72f7bddedb1"
Assert-EffectorHash $loader "e738055f2838022230fb0056c09ecff6395cb0138924fcd4f091748b41d12c73"

Get-EffectorFile (Join-Path $Root "httplib\httplib.h") "https://raw.githubusercontent.com/yhirose/cpp-httplib/v0.18.3/httplib.h" "a0a0c13dc086663863dbe6730a19716f7d3744904b6205496e8301750814dbd5"
Get-EffectorFile (Join-Path $Root "nlohmann\json.hpp") "https://github.com/nlohmann/json/releases/download/v3.11.3/json.hpp" "9bea4c8066ef4a1c206b2be5a36302f8926f7fdc6087af5d20b417d0cf103ea6"
Write-Host "==> Checked EffectorIsCode dependency revisions and file hashes."
