<#
  Choisit l'écran du karaoké pendant que l'appli tourne :
    tv = l'appli « Karaoke » de la TV Samsung, par le wifi, sans câble ;
    pc = Chrome en plein écran sur la sortie HDMI du PC (app\kiosque.ps1).
  L'autre écran est fermé au passage. Depuis le 2026-12-21, deux écrans ouverts ne gênent plus : l'appli
  karaoké ne fait jouer qu'un écran, celui « qui a la main », et laisse l'autre en veille. L'appli de la TV
  passe avant Chrome tant qu'elle est ouverte ; /healthz dit qui a la main (champ « screen » : tv, pc ou rien).

  Usage : .\ecran.ps1 tv
          .\ecran.ps1 pc
          .\ecran.ps1 pc -Screen 2   (choisir l'écran Windows : 1, 2… ; par défaut le premier écran secondaire)
          .\ecran.ps1                (dit seulement ce qui est ouvert)
  L'appli doit déjà tourner : start-tv.ps1 la lance et appelle ce script pour l'écran de départ.
  Une chanson en cours reprend au début sur le nouvel écran.
  La TV ne sait pas jouer la « lecture directe » YouTube (secours quand YouTube refuse le téléchargement) :
  ces chansons-là ne passent que sur l'écran du PC.
#>
param([ValidateSet('tv', 'pc')][string]$Ecran = '', [string]$Tv = '192.168.1.47', [int]$Screen = 0)

$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot
$tvUrl = "http://${Tv}:8001/api/v2/applications/Karaoke"
$healthUrl = 'http://127.0.0.1:8765/healthz'

# $true : appli ouverte sur la TV ; $false : fermée ; $null : TV éteinte ou injoignable.
function Get-TvRunning { try { [bool](Invoke-RestMethod -Uri $tvUrl -TimeoutSec 4).running } catch { $null } }
function Get-Kiosk { @(Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" | Where-Object { $_.CommandLine -like '*chrome-tv*' }) }
# Nombre d'écrans branchés sur l'appli karaoké, ou $null si elle ne le dit pas.
function Get-ScreenCount {
    try { $h = Invoke-RestMethod $healthUrl -TimeoutSec 3 } catch { return $null }
    if ($h.PSObject.Properties['screens']) { return [int]$h.screens }
    return $null
}
# L'écran qui a la main d'après l'appli karaoké : 'tv', 'pc', '' (aucun), ou $null si elle ne le dit pas
# (appli karaoké d'avant le 2026-12-21, sans champ « screen »).
function Get-ActiveScreen {
    try { $h = Invoke-RestMethod $healthUrl -TimeoutSec 3 } catch { return $null }
    if ($h.PSObject.Properties['screen']) { return [string]$h.screen }
    return $null
}

try { Invoke-RestMethod $healthUrl -TimeoutSec 3 | Out-Null }
catch { throw "L'appli karaoké ne tourne pas sur ce PC : lance d'abord start-tv.ps1 (avec -Ecran tv ou -Ecran pc)." }

if (-not $Ecran) {
    $tvState = Get-TvRunning
    $tvText = if ($null -eq $tvState) { 'éteinte ou injoignable' } elseif ($tvState) { 'appli Karaoke ouverte' } else { 'appli Karaoke fermée' }
    $pcText = if (Get-Kiosk) { 'Chrome plein écran ouvert' } else { 'Chrome plein écran fermé' }
    Write-Host "TV ($Tv) : $tvText"
    Write-Host "PC : $pcText"
    $n = Get-ScreenCount
    if ($null -ne $n) { Write-Host "Écrans branchés sur l'appli karaoké : $n" }
    $a = Get-ActiveScreen
    if ($null -ne $a) { Write-Host ("Écran qui a la main : " + $(if ($a) { $a } else { 'aucun' })) }
    Write-Host 'Pour changer : .\ecran.ps1 tv   ou   .\ecran.ps1 pc'
    return
}

if ($Ecran -eq 'pc') {
    if (Get-TvRunning) {
        try { Invoke-RestMethod -Method Delete -Uri $tvUrl -TimeoutSec 10 | Out-Null } catch { }
        Start-Sleep -Seconds 2
        if (Get-TvRunning) { Write-Warning "L'appli de la TV est restée ouverte : ferme-la à la télécommande (touche EXIT). Tant qu'elle est ouverte, c'est elle qui joue, pas l'écran du PC." }
        else { Write-Host 'Appli de la TV fermée.' }
    }
    & (Join-Path $root 'app\kiosque.ps1') -Screen $Screen
}
else {
    if ($null -eq (Get-TvRunning)) { throw "La TV ne répond pas ($Tv) : allume-la puis relance cette commande. Rien n'a été changé." }
    if (-not (Get-NetTCPConnection -LocalPort 80 -State Listen -ErrorAction SilentlyContinue)) {
        throw "Le serveur que la TV interroge (port 80) ne tourne pas : l'appli a été lancée par app\start.ps1. Arrête-la et relance-la avec start-tv.ps1 -Ecran tv."
    }
    # La TV d'abord, Chrome ensuite : si la TV refuse, l'écran du PC reste ouvert.
    Invoke-RestMethod -Method Post -Uri $tvUrl -TimeoutSec 10 | Out-Null
    $kiosk = Get-Kiosk
    if ($kiosk) {
        $kiosk | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
        Write-Host 'Écran Chrome du PC fermé.'
    }
    Write-Host "Appli lancée sur la TV ($Tv). Télécommande : haut/bas = paroles plus tôt/plus tard, droite = chanson suivante, OK = pause."
}

# Vérification : l'écran choisi doit avoir la main (champ « screen » de /healthz). L'écran du PC peut
# l'attendre une douzaine de secondes après la fermeture de l'appli de la TV. Une appli karaoké plus ancienne
# ne dit pas qui a la main : on vérifie alors qu'un écran, et un seul, est branché.
$a = $null
$n = $null
for ($i = 0; $i -lt 20; $i++) {
    Start-Sleep -Seconds 1
    $a = Get-ActiveScreen
    if ($null -eq $a) {
        $n = Get-ScreenCount
        if ($n -eq 1 -or $null -eq $n) { break }
    }
    elseif ($a -eq $Ecran) { break }
}
if ($null -ne $a) {
    if ($a -eq $Ecran) { Write-Host "C'est bien l'écran « $Ecran » qui a la main." }
    elseif ($a -eq 'tv') { Write-Warning "C'est encore l'appli de la TV qui a la main : ferme-la à la télécommande (touche EXIT)." }
    elseif ($a -eq 'pc') { Write-Warning "C'est l'écran du PC qui a la main : l'appli de la TV ne s'est pas branchée en 20 s. Vérifie que la TV est allumée, puis relance cette commande." }
    else { Write-Warning "Aucun écran n'a la main après 20 s : vérifie l'écran choisi." }
    return
}
if ($n -eq 1) { Write-Host "Un écran est branché sur l'appli karaoké : c'est bon." }
elseif ($n -gt 1) { Write-Warning "$n écrans sont branchés sur l'appli karaoké : ferme celui qui est en trop." }
elseif ($n -eq 0) { Write-Warning "Aucun écran ne s'est branché sur l'appli karaoké en 15 s : vérifie l'écran choisi." }
