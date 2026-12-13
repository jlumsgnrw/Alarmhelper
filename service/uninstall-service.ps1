# Entfernt Dienst, Firewallregel und Programm. Der Datenordner in ProgramData bleibt erhalten.
param([switch]$Erhoeht)
$ErrorActionPreference = 'Stop'
$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) {
    if ($Erhoeht) { throw 'Keine Administratorrechte erhalten.' }
    Start-Process powershell -Verb RunAs -ArgumentList ('-NoProfile -ExecutionPolicy Bypass -NoExit -File "{0}" -Erhoeht' -f $PSCommandPath)
    return
}
if (Get-Service Alarmhelper -ErrorAction SilentlyContinue) {
    Stop-Service Alarmhelper -Force
    sc.exe delete Alarmhelper | Out-Null
}
Get-NetFirewallRule -DisplayName 'Alarmhelper', 'Alarmhelper SIP' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
$app = Join-Path $env:ProgramFiles 'Alarmhelper'
if (Test-Path $app) { Remove-Item -LiteralPath $app -Recurse -Force }
'Dienst entfernt. Daten liegen weiter in ' + (Join-Path $env:ProgramData 'Alarmhelper')
