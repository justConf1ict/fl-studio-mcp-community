$ErrorActionPreference='Stop'
$root=Split-Path $PSScriptRoot
if (!$env:FL_AGENT_WORKSPACE) { $env:FL_AGENT_WORKSPACE=$root }
& (Join-Path $root '.venv\Scripts\python.exe') -m fl_agent.cli serve
exit $LASTEXITCODE
