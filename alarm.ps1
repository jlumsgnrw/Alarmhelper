# Löst einen Alarm über die WebAPI aus.
# Beispiel:  .\alarm.ps1 -Gruppen 1,2 -Text "Brand in der Hauptstrasse"
# Den Token aus Einstellungen als Umgebungsvariable ALARMHELPER_TOKEN setzen oder mit -Token angeben.
param(
    [Parameter(Mandatory)][string[]]$Gruppen,
    [Parameter(Mandatory)][string]$Text,
    [string]$Token = $env:ALARMHELPER_TOKEN,
    [string]$Url = 'http://127.0.0.1:8080'
)
$ErrorActionPreference = 'Stop'
if (-not $Token) { throw 'Kein Token: ALARMHELPER_TOKEN setzen oder -Token angeben.' }
$json = @{ groups = @($Gruppen); text = $Text } | ConvertTo-Json
$antwort = Invoke-RestMethod -Method Post -Uri "$Url/api/alarm" -Headers @{ Authorization = "Bearer $Token" } `
    -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes($json))
"Alarm $($antwort.id) ausgelöst."
