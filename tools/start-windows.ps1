param(
    # Nessuna root di default: senza -Root l'agente lavora su tutto
    # the PC (all drives), like START.bat.
    [string[]]$Root = @(),
    [switch]$EnableInput,
    [switch]$EnablePhysicalInputStart,
    [switch]$EnableScripts,
    [switch]$EnableWrite,
    [switch]$EnableClipboard,
    [switch]$OpenBrowser,
    [int]$Port = 47831,
    [string]$Monitor = 'all'
)

$ErrorActionPreference = 'Stop'
$Here = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$Agent = Join-Path $Here 'src\agent.py'

$Python = Get-Command py.exe -ErrorAction SilentlyContinue
if ($Python) {
    $Command = 'py.exe'
    $Prefix = @('-3')
} else {
    $Python = Get-Command python.exe -ErrorAction Stop
    $Command = $Python.Source
    $Prefix = @()
}

$Arguments = @($Prefix) + @($Agent, '--port', "$Port", '--monitor', $Monitor, '--runtime-dir', (Join-Path $Here 'runtime'))
foreach ($Item in $Root) {
    $Arguments += @('--root', $Item)
}
if ($EnableInput) { $Arguments += '--enable-input' }
if ($EnablePhysicalInputStart) { $Arguments += '--enable-physical-input-start' }
if ($EnableScripts) { $Arguments += '--enable-scripts' }
if ($EnableWrite) { $Arguments += '--enable-write' }
if ($EnableClipboard) { $Arguments += '--enable-clipboard' }
if ($OpenBrowser) { $Arguments += '--open-browser' }

& $Command @Prefix -c 'import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)'
if ($LASTEXITCODE -ne 0) { throw 'Serve Python 3.10 o superiore (testato 3.12).' }
Write-Host 'Starting MUSE//CONTROL v81. Keep this window open.'
Write-Host 'Tab closed? Run this again: an already-running agent reopens your tab authenticated (v81).'
& $Command @Arguments
exit $LASTEXITCODE
