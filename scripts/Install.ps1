[CmdletBinding()]
param(
    [string]$UserData = $env:FL_AGENT_USER_DATA,
    [switch]$OfflineOnly,
    [switch]$WithVstProbe
)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot
if (!$UserData) {
    $UserData = Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'Image-Line\FL Studio'
}
$oldCache, $oldLink, $oldTemp, $oldTmp = $env:UV_CACHE_DIR, $env:UV_LINK_MODE, $env:TEMP, $env:TMP
$python = Join-Path $root '.venv\Scripts\python.exe'
Push-Location $root
try {
    $env:UV_CACHE_DIR = Join-Path $root '.cache\uv'
    $env:UV_LINK_MODE = 'copy'
    $env:TEMP = Join-Path $root '.cache\install-temp'
    $env:TMP = $env:TEMP
    New-Item -Force -ItemType Directory -Path $env:TEMP | Out-Null
    if (!(Test-Path $python)) {
        & uv venv --python '>=3.11,<3.14' .venv
        if ($LASTEXITCODE) { throw 'uv could not create the project venv.' }
    }
    $extras = if ($OfflineOnly) { 'test' } else { 'test,live' }
    if ($WithVstProbe) { $extras += ',vst' }
    & uv pip install --python $python -e ".[$extras]"
    if ($LASTEXITCODE) { throw 'Dependency installation failed.' }
    if (!$OfflineOnly) {
        $hardware = Join-Path $UserData 'Settings\Hardware\FLAgent'
        $score = Join-Path $UserData 'Settings\Piano roll scripts'
        $workspace = if ($env:FL_AGENT_WORKSPACE) { (Resolve-Path -LiteralPath $env:FL_AGENT_WORKSPACE).Path } else { $root }
        $mailbox = Join-Path $workspace 'runs\piano'
        New-Item -Force -ItemType Directory -Path $hardware,$score,$mailbox | Out-Null
        $files = @{
            "$hardware\device_FLAgent.py" = "$root\controller\FLAgent\device_FLAgent.py"
            "$hardware\fl_agent_mixer.py" = "$root\controller\FLAgent\fl_agent_mixer.py"
            "$hardware\fl_agent_protocol.py" = "$root\src\fl_agent\protocol.py"
            "$score\Agent Score.pyscript" = "$root\piano_roll\Agent Score.pyscript"
        }
        foreach ($target in $files.Keys) {
            if (Test-Path -LiteralPath $target) {
                if ((Get-FileHash $target).Hash -eq (Get-FileHash $files[$target]).Hash) { continue }
                Copy-Item -LiteralPath $target -Destination ($target+'.'+[guid]::NewGuid().ToString('N')+'.bak')
            }
            Copy-Item -LiteralPath $files[$target] -Destination $target -Force
        }
        $pointer = Join-Path $score 'piano-mailbox.txt'
        if ((Test-Path $pointer) -and ([IO.File]::ReadAllText($pointer).Trim() -ne $mailbox)) {
            Copy-Item $pointer ($pointer+'.'+[guid]::NewGuid().ToString('N')+'.bak')
        }
        [IO.File]::WriteAllText($pointer,$mailbox,[Text.UTF8Encoding]::new($false))
        Write-Host 'FL MIDI settings: enable FL Agent Commands (FL Studio Agent) and FL Agent Replies output with the same numeric port.'
    }
    if ($OfflineOnly) {
        Write-Host 'Ready. Check local MCP tools with .\scripts\Diagnose.ps1 -OfflineOnly.'
    } else {
        Write-Host 'Ready. Check the FL connection with .\scripts\Diagnose.ps1.'
    }
    Write-Host "MCP command: $python"
    Write-Host "MCP arguments: -m fl_agent.cli serve"
    Write-Host "Suggested FL_AGENT_WORKSPACE: $root"
} finally {
    $env:UV_CACHE_DIR, $env:UV_LINK_MODE, $env:TEMP, $env:TMP = $oldCache, $oldLink, $oldTemp, $oldTmp
    Pop-Location
}
