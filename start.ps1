param([switch]$Quiet)
$ErrorActionPreference='Stop'
Set-Location -LiteralPath $PSScriptRoot
$uri='http://127.0.0.1:8765'
function Ready {
    try { return [bool](Invoke-RestMethod "$uri/api/session" -TimeoutSec 2).token } catch {return $false}
}
if (!(Ready)) {
    $exe=(Get-Command python -ErrorAction Stop).Source
    $logDir=New-Item -ItemType Directory -Path "$PSScriptRoot/logs" -Force
    $stamp=[DateTimeOffset]::UtcNow.ToOffset([TimeSpan]::FromHours(8)).ToString('yyyy-MM-dd-HHmmssfff')
    $server=Start-Process -FilePath $exe -ArgumentList '-X utf8 serve.py' -WindowStyle Hidden -WorkingDirectory $PSScriptRoot -RedirectStandardOutput "$logDir/console-$stamp.log" -RedirectStandardError "$logDir/error-$stamp.log" -PassThru
    Set-Content -Path "$PSScriptRoot/server.pid" -Value $server.Id
    for ($j=0;$j -lt 25;$j++) {if (Ready) {break}; Start-Sleep -Milliseconds 400}
    if (!(Ready)) {throw "Check $logDir"}
}
if (!$Quiet) {Start-Process $uri}
