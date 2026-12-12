param(
    [Parameter(Mandatory)][string]$Plugin,
    [string]$Query = '',
    [string]$Preset,
    [string]$ExpectedPreset,
    [string]$CapturePreset,
    [string]$OutputWav,
    [string]$Changes = '{}',
    [ValidateRange(1, 900)][int]$Timeout = 90
)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path $PSScriptRoot -Parent
$runtime = Join-Path $projectRoot '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $runtime -PathType Leaf)) {
    throw 'Run the project installer before probing VST3 plugins.'
}
$options = @('-m', 'fl_agent.vst_probe', '--plugin', $Plugin, '--timeout', "$Timeout")
if ($Query) { $options += @('--query', $Query) }
if ($Preset) { $options += @('--preset', $Preset) }
if ($ExpectedPreset) { $options += @('--expected-preset', $ExpectedPreset) }
if ($CapturePreset) { $options += @('--capture-preset', $CapturePreset) }
if ($OutputWav) { $options += @('--output-wav', $OutputWav) }
Push-Location -LiteralPath $projectRoot
$previousChanges = $env:FL_AGENT_PROBE_CHANGES
$previousSource = $env:PYTHONPATH
try {
    $env:FL_AGENT_PROBE_CHANGES = $Changes
    $env:PYTHONPATH = Join-Path $projectRoot 'src'
    & $runtime @options
    $status = $LASTEXITCODE
} finally {
    $env:FL_AGENT_PROBE_CHANGES = $previousChanges
    $env:PYTHONPATH = $previousSource
    Pop-Location
}
exit $status
