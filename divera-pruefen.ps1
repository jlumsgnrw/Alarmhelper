# Zeigt nur den AUFBAU der DIVERA-Antworten (Feldnamen und Anzahlen), keine Inhalte,
# keine Namen, keine Nummern und nicht den Accesskey. Ändert nichts.
# Als Administrator ausführen, damit config.toml lesbar ist.
param([string]$Konfiguration = 'C:\ProgramData\Alarmhelper\config.toml')

function Show-Aufbau($Wert, [string]$Einzug = '', [int]$Tiefe = 4) {
    if ($null -eq $Wert) { return 'leer' }
    if ($Wert -is [string]) { return 'Text' }
    if ($Wert -is [bool]) { return 'Ja/Nein' }
    if ($Wert -is [ValueType]) { return 'Zahl' }
    if ($Wert -is [array]) {
        if ($Wert.Count -eq 0) { return 'Liste, 0 Einträge' }
        return "Liste, $($Wert.Count) Einträge, je: " + (Show-Aufbau $Wert[0] $Einzug ($Tiefe - 1))
    }
    $felder = @($Wert.PSObject.Properties)
    if ($felder.Count -eq 0) { return 'Objekt, leer' }
    if ($Tiefe -le 0) { return "Objekt mit $($felder.Count) Feldern" }
    $weiter = "$Einzug    "
    # Objekte mit Zahlen als Schlüssel (IDs): nur Anzahl und ein Beispiel, ohne die ID.
    if (@($felder | Where-Object { $_.Name -notmatch '^\d+$' }).Count -eq 0) {
        return "$($felder.Count) Einträge je ID: " + (Show-Aufbau $felder[0].Value $weiter ($Tiefe - 1))
    }
    $zeilen = foreach ($feld in $felder) { "`n$weiter$($feld.Name): " + (Show-Aufbau $feld.Value $weiter ($Tiefe - 1)) }
    return 'Objekt' + ($zeilen -join '')
}

$treffer = Select-String -Path $Konfiguration -Pattern '^\s*accesskey\s*=\s*"([^"]+)"' -ErrorAction Stop | Select-Object -First 1
if (-not $treffer) { throw "Kein accesskey in $Konfiguration gefunden." }
$schluessel = $treffer.Matches[0].Groups[1].Value
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

function Get-Divera($pfad) {
    try {
        $antwort = Invoke-WebRequest "https://app.divera247.com/api/v2/$pfad`?accesskey=$([uri]::EscapeDataString($schluessel))" -UseBasicParsing -TimeoutSec 20
        return [Text.Encoding]::UTF8.GetString($antwort.RawContentStream.ToArray()) | ConvertFrom-Json
    } catch {
        # Die Meldung kann die Adresse samt Schlüssel enthalten.
        Write-Warning ("$pfad fehlgeschlagen: " + $_.Exception.Message.Replace($schluessel, '***'))
    }
}

'=== alarms: neuester Alarm ==='
$alarme = Get-Divera 'alarms'
if ($alarme) {
    $liste = @($alarme.data.items.PSObject.Properties.Value) | Sort-Object ts_create -Descending
    "Anzahl Alarme: $(@($liste).Count)"
    if ($liste) {
        $neu = @($liste)[0]
        'Felder: ' + (($neu.PSObject.Properties.Name) -join ', ')
        foreach ($name in $neu.PSObject.Properties.Name | Where-Object { $_ -match '^(ucr|group|notification_type)' }) {
            "$name = " + (Show-Aufbau $neu.$name)
        }
    }
}

'=== pull/all: Personen und Status ==='
$alles = Get-Divera 'pull/all'
if ($alles) {
    'Felder in data: ' + (($alles.data.PSObject.Properties.Name) -join ', ')
    if ($alles.data.cluster) {
        'Felder in data.cluster: ' + (($alles.data.cluster.PSObject.Properties.Name) -join ', ')
        foreach ($name in 'consumer', 'user', 'status', 'group') {
            if ($null -ne $alles.data.cluster.$name) { "cluster.$name = " + (Show-Aufbau $alles.data.cluster.$name '' 3) }
        }
    }
}

'=== Passen die IDs zusammen? (nur Anzahlen) ==='
if ($alarme -and $alles -and $liste) {
    $personen = @($alles.data.cluster.consumer.PSObject.Properties.Name)
    $geantwortet = @(foreach ($status in @($neu.ucr_answered.PSObject.Properties.Value)) { if ($status) { $status.PSObject.Properties.Name } }) | Sort-Object -Unique
    $alarmiert = @($neu.ucr_addressed | ForEach-Object { "$_" })
    "geantwortet: $(@($geantwortet).Count), davon als Person gefunden: $(@($geantwortet | Where-Object { $personen -contains $_ }).Count)"
    "alarmiert: $($alarmiert.Count), davon als Person gefunden: $(@($alarmiert | Where-Object { $personen -contains $_ }).Count)"
}
