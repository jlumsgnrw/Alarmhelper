# Installiert den Alarmhelper als Windows-Dienst (fragt nach Administratorrechten).
# Erneutes Ausführen aktualisiert das Programm; Daten und Einstellungen bleiben erhalten.
param([string]$Benutzerprofil = $env:USERPROFILE, [switch]$Erhoeht)
$ErrorActionPreference = 'Stop'
# Fortschrittsbalken schreiben direkt ins Fenster, das gibt es nicht immer (Remotedesktop, geschlossenes Fenster).
$ProgressPreference = 'SilentlyContinue'

# Meldungen dürfen die Installation nie abbrechen, auch wenn das Fenster nicht mehr beschreibbar ist.
function Melde([string]$text, [switch]$Warnung) {
    try { if ($Warnung) { Write-Warning $text } else { Write-Host $text } } catch { }
}

$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) {
    # Nie ein zweites Mal neu starten: sonst öffnen sich endlos Fenster.
    if ($Erhoeht) { throw 'Keine Administratorrechte erhalten. Bitte als Administrator ausführen.' }
    Start-Process powershell -Verb RunAs -ArgumentList ('-NoProfile -ExecutionPolicy Bypass -NoExit -File "{0}" -Benutzerprofil "{1}" -Erhoeht' -f $PSCommandPath, $Benutzerprofil)
    return
}

$quelle = Split-Path $PSScriptRoot -Parent
# Protokoll neben dienst-installieren.cmd, ohne Adminrechte lesbar.
$protokoll = Join-Path $quelle 'install.log'
Start-Transcript -Path $protokoll -Force | Out-Null
trap {
    Melde "FEHLER: $_"
    Melde $_.InvocationInfo.PositionMessage
    # Eine abgebrochene Installation darf die Alarmierung nicht abgeschaltet lassen.
    try {
        if (Get-Service Alarmhelper -ErrorAction SilentlyContinue) {
            Start-Service Alarmhelper
            Melde 'Der bisherige Dienst wurde wieder gestartet.'
        }
    } catch { Melde "Der Dienst konnte nicht gestartet werden: $_" -Warnung }
    Stop-Transcript | Out-Null
    Melde "Protokoll: $protokoll"
    break
}
$app = Join-Path $env:ProgramFiles 'Alarmhelper'
$daten = Join-Path $env:ProgramData 'Alarmhelper'
$alt = Join-Path $Benutzerprofil 'Alarmhelper-Daten'

# Python 3.11 oder neuer suchen (auch die nur für den Benutzer installierten).
function Find-Python {
    $venvCfg = Join-Path $alt 'venv\pyvenv.cfg'
    $kandidaten = @()
    if (Test-Path $venvCfg) {
        $kandidaten += ((Get-Content $venvCfg | Where-Object { $_ -match '^home\s*=' }) -split '=', 2)[1].Trim()
    }
    $kandidaten += Get-ChildItem "$Benutzerprofil\AppData\Local\Programs\Python\Python3*", "$Benutzerprofil\AppData\Local\Python\pythoncore-3*", "$env:ProgramFiles\Python3*" `
        -Directory -ErrorAction SilentlyContinue | Sort-Object { [int]($_.Name -replace '\D') } -Descending |
        ForEach-Object FullName
    foreach ($ordner in $kandidaten) {
        if (Test-Path "$ordner\python.exe") {
            & "$ordner\python.exe" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'
            if ($LASTEXITCODE -eq 0) { return $ordner }
        }
    }
}

$python = Find-Python
if (-not $python) {
    $antwort = Read-Host 'Python fehlt. Jetzt mit winget von python.org installieren? (j/n)'
    if ($antwort -ne 'j') { throw 'Ohne Python kann nicht installiert werden.' }
    winget install --id Python.Python.3.13 --exact --scope machine
    $python = Find-Python
    if (-not $python) { throw 'Python wurde nach der Installation nicht gefunden.' }
}
Melde "Verwende Python aus $python"

function Copy-Ordner($von, $nach, [string[]]$optionen) {
    robocopy $von $nach $optionen /XD __pycache__ /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "Kopieren von $von fehlgeschlagen (robocopy $LASTEXITCODE)." }
}

if (Get-Service Alarmhelper -ErrorAction SilentlyContinue) { Stop-Service Alarmhelper -Force }

Melde "Kopiere Programm und Python nach $app"
# Eigene Kopie: der Dienst darf nichts aus dem Benutzerprofil oder aus OneDrive ausführen.
Copy-Ordner $python "$app\python" @('/MIR', '/XD', 'site-packages')
Melde 'Installiere die benötigten Pakete von pypi.org (dauert einige Minuten)'
New-Item -ItemType Directory -Force "$app\python\Lib\site-packages" | Out-Null
& "$app\python\python.exe" -m ensurepip | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'pip konnte nicht eingerichtet werden.' }
& "$app\python\python.exe" -m pip install --force-reinstall --only-binary=:all: --no-warn-script-location --quiet --progress-bar off --disable-pip-version-check --log "$quelle\install-pip.log" -r "$quelle\requirements.txt" | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Pakete konnten nicht installiert werden (Internetverbindung?).' }
# Sofort prüfen: ein fehlendes Paket fiele sonst erst im Alarmfall auf.
& "$app\python\python.exe" -B -c 'import _cffi_backend, aiohttp, edge_tts, miniaudio' | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Die Pakete sind unvollständig installiert.' }
Copy-Ordner "$quelle\alarmhelper" "$app\alarmhelper" '/MIR'
# Frühere Versionen haben hier Sounddateien abgelegt, sie werden nicht mehr gebraucht.
if (Test-Path "$app\tta") { Remove-Item -LiteralPath "$app\tta" -Recurse -Force }

Melde 'Übersetze den Dienst'
$csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
$meldungen = & $csc /nologo /codepage:65001 /target:exe "/out:$app\AlarmhelperDienst.exe" /reference:System.ServiceProcess.dll "$PSScriptRoot\AlarmhelperDienst.cs"
if ($LASTEXITCODE -ne 0) { throw "Übersetzen fehlgeschlagen: $meldungen" }

Melde "Richte den Datenordner ein: $daten"
New-Item -ItemType Directory -Force $daten | Out-Null
# Nur System, Administratoren und der Dienst (LocalService) dürfen Passwörter und Rufnummern lesen.
icacls $daten /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-19:(OI)(CI)M' | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Zugriffsrechte konnten nicht gesetzt werden.' }
foreach ($datei in 'config.toml', 'alarmhelper.db') {
    if (-not (Test-Path "$daten\$datei") -and (Test-Path "$alt\$datei")) {
        Copy-Item "$alt\$datei" "$daten\$datei"
        Melde "Übernommen: $datei"
    }
}

Melde 'Registriere den Dienst'
if (-not (Get-Service Alarmhelper -ErrorAction SilentlyContinue)) {
    New-Service -Name Alarmhelper -DisplayName 'Alarmhelper' -Description 'Telefonische Alarmierung von Einsatzkräften' `
        -BinaryPathName "`"$app\AlarmhelperDienst.exe`"" -StartupType Automatic | Out-Null
}
sc.exe config Alarmhelper obj= 'NT AUTHORITY\LocalService' | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Dienstkonto konnte nicht gesetzt werden.' }
sc.exe failure Alarmhelper reset= 86400 actions= restart/5000/restart/5000/restart/60000 | Out-Null

# Regel gilt für das Programm, deshalb braucht ein Portwechsel keine neue Regel.
Get-NetFirewallRule -DisplayName 'Alarmhelper' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
New-NetFirewallRule -DisplayName 'Alarmhelper' -Direction Inbound -Action Allow -Protocol TCP `
    -Program "$app\python\python.exe" -Profile Domain, Private | Out-Null
# Nur für die Betriebsart SIP nötig (Anmeldung und Sprache laufen über UDP).
Get-NetFirewallRule -DisplayName 'Alarmhelper SIP' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
New-NetFirewallRule -DisplayName 'Alarmhelper SIP' -Direction Inbound -Action Allow -Protocol UDP `
    -Program "$app\python\python.exe" -Profile Domain, Private | Out-Null

# Port prüfen, bevor der Dienst startet: belegt oder von Windows gesperrt kommt vor.
function Test-Port([int]$nummer) {
    try {
        $probe = New-Object Net.Sockets.TcpListener([Net.IPAddress]::Any, $nummer)
        $probe.ExclusiveAddressUse = $true
        $probe.Start(); $probe.Stop()
        return $true
    } catch { return $false }
}
$port = 8080
if ((Test-Path "$daten\config.toml") -and
    (Get-Content "$daten\config.toml" -Raw) -match '(?ms)^\[web\].*?^port\s*=\s*(\d+)') { $port = [int]$Matches[1] }
if (-not (Test-Port $port)) {
    $frei = 8123, 8188, 8321, 8765, 9123, 18080 | Where-Object { Test-Port $_ } | Select-Object -First 1
    if (-not $frei) { throw "Port $port ist nicht nutzbar und kein Ersatzport frei." }
    Melde "Port $port ist belegt oder gesperrt, der Alarmhelper nutzt stattdessen $frei." -Warnung
    $env:ALARMHELPER_DATA = $daten
    Push-Location $app
    & "$app\python\python.exe" -B -m alarmhelper --port $frei | Out-Null
    Pop-Location
    if ($LASTEXITCODE -ne 0) { throw 'Port konnte nicht gespeichert werden.' }
    $port = $frei
}

# Die Firewallregel gilt nicht für öffentliche Netzwerke: darauf hinweisen.
foreach ($netz in Get-NetConnectionProfile | Where-Object NetworkCategory -eq 'Public') {
    Melde "Netzwerk '$($netz.InterfaceAlias)' ist als Öffentlich eingestuft. Erreicht die FreePBX den PC darüber, auf Privat stellen." -Warnung
}

Start-Service Alarmhelper
Start-Sleep -Seconds 8
try {
    Invoke-WebRequest "http://127.0.0.1:$port/login" -UseBasicParsing -TimeoutSec 10 | Out-Null
    Melde "Fertig. Der Dienst läuft: http://127.0.0.1:$port"
} catch {
    Melde "Der Dienst antwortet nicht auf Port $port. Läuft noch start.cmd? Protokoll: $daten\dienst.log" -Warnung
}
Stop-Transcript | Out-Null
Melde "Protokoll: $protokoll"
