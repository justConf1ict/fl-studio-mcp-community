[CmdletBinding()]
param(
    [string]$Project,
    [switch]$CheckOnly
)
$ErrorActionPreference = 'Stop'
$python = Join-Path (Split-Path $PSScriptRoot) '.venv\Scripts\python.exe'
$options = @('-B', (Join-Path $PSScriptRoot 'open_fl_session.py'))
if ($Project) { $options += @('-Project', $Project) }
if ($CheckOnly) { $options += '-CheckOnly' }
& $python @options
exit $LASTEXITCODE
