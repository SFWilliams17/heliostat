<#
.SYNOPSIS
  Stream from a Sunshine/Heliostat host to Moonlight for a fixed time and print Moonlight's video statistics.

.DESCRIPTION
  This is the reference measurement until the browser client exists. It needs Moonlight installed on this PC and
  already paired with the host. A Moonlight window opens for the length of the run and is closed afterwards.

.EXAMPLE
  .\scripts\heliostat\baseline-moonlight.ps1 -HostName heliostat-dev.mshome.net -Seconds 30
#>
param(
    [Parameter(Mandatory)][string]$HostName,
    [int]$Seconds = 30,
    [string]$App = 'Desktop',
    [int]$Fps = 60,
    [int]$BitrateKbps = 20000,
    [string]$Moonlight = 'C:\Program Files\Moonlight Game Streaming\Moonlight.exe'
)
$ErrorActionPreference = 'Stop'

$started = Get-Date
$streamArgs = @('stream', $HostName, $App, '--1080', '--fps', $Fps, '--bitrate', $BitrateKbps, '--display-mode', 'windowed')
$process = Start-Process -FilePath $Moonlight -ArgumentList $streamArgs -PassThru
Start-Sleep -Seconds $Seconds

# Closing the window lets Moonlight end the session and write its statistics. Killing it loses them.
$null = $process.CloseMainWindow()
if (-not $process.WaitForExit(15000)) {
    Stop-Process -Id $process.Id -Force
    throw 'Moonlight did not close cleanly, so no statistics were written.'
}

# Leave the host with no app running, so the next run starts from the same state.
$quit = Start-Process -FilePath $Moonlight -ArgumentList @('quit', $HostName) -PassThru
if (-not $quit.WaitForExit(15000)) { Stop-Process -Id $quit.Id -Force }

# Each Moonlight run writes its own log, and the quit above wrote one too. Take the newest log from this run that
# holds statistics.
$log = Get-ChildItem (Join-Path $env:TEMP 'Moonlight-*.log') |
    Where-Object { $_.LastWriteTime -ge $started } |
    Sort-Object LastWriteTime -Descending |
    Where-Object { Select-String -Path $_.FullName -Pattern 'Global video stats' -Quiet } |
    Select-Object -First 1
if (-not $log) { throw 'No Moonlight log from this run holds statistics.' }
$lines = Get-Content $log.FullName
$start = ($lines | Select-String -Pattern 'Global video stats' | Select-Object -Last 1).LineNumber

($lines | Select-String -Pattern 'Video stream is' | Select-Object -Last 1).Line -replace '^.*Video stream is ', 'Stream: '
$lines[$start..($start + 12)] | Where-Object { $_ -match '^(Incoming|Decoding|Rendering|Host|Frames|Average)' }
