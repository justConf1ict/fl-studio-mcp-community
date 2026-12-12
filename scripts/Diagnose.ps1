param([switch]$OfflineOnly)
$ErrorActionPreference='Stop'
$root=Split-Path $PSScriptRoot
if (!$env:FL_AGENT_WORKSPACE) { $env:FL_AGENT_WORKSPACE=$root }
$options = @()
if ($OfflineOnly) { $options += '--offline' }
& (Join-Path $root '.venv\Scripts\python.exe') -m fl_agent.cli diagnose @options
exit $LASTEXITCODE
