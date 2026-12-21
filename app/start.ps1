<#
  Lance l'appli karaoké et ouvre l'écran TV en plein écran sur la TV.
  Usage : .\start.ps1            (TV = premier écran secondaire)
          .\start.ps1 -Screen 2  (choisir l'écran : 1, 2… dans l'ordre de Windows)
          .\start.ps1 -Room KIWI (imposer le code de salle)
  Ctrl+C dans cette fenêtre arrête tout.
#>
param([int]$Screen = 0, [string]$Room = "", [int]$Port = 8765)

$ErrorActionPreference = 'Stop'
$app = $PSScriptRoot
$py = Join-Path $app '.venv\Scripts\python.exe'
$chrome = @("$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
            "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
            "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1

Add-Type -AssemblyName System.Windows.Forms
$screens = [System.Windows.Forms.Screen]::AllScreens
$target = if ($Screen -gt 0) { $screens[$Screen - 1] } else { ($screens | Where-Object { -not $_.Primary } | Select-Object -First 1) }
if (-not $target) { $target = $screens[0]; Write-Host "Un seul écran détecté : l'écran TV s'ouvre sur l'écran principal." }
Write-Host "Écran TV : $($target.DeviceName) $($target.Bounds.Width)x$($target.Bounds.Height)"

$pyArgs = @('-I', '-X', 'utf8', (Join-Path $app 'karaoke.py'), '--port', $Port)
if ($Room) { $pyArgs += @('--room', $Room) }
$server = Start-Process -FilePath $py -ArgumentList $pyArgs -NoNewWindow -PassThru

$browser = $null
try {
    $ok = $false
    for ($i = 0; $i -lt 40 -and -not $server.HasExited; $i++) {
        try { Invoke-RestMethod "http://127.0.0.1:$Port/healthz" -TimeoutSec 1 | Out-Null; $ok = $true; break } catch { Start-Sleep -Milliseconds 250 }
    }
    if (-not $ok) { throw "L'appli n'a pas démarré (voir les messages ci-dessus)." }

    $chromeProfile = Join-Path (Split-Path $app) 'cache\chrome-tv'
    $b = $target.Bounds
    $browser = Start-Process -FilePath $chrome -PassThru -ArgumentList @(
        "--user-data-dir=`"$chromeProfile`"", '--no-first-run', '--no-default-browser-check',
        '--autoplay-policy=no-user-gesture-required', '--disable-features=Translate,CalculateNativeWinOcclusion',
        '--disable-backgrounding-occluded-windows', '--disable-renderer-backgrounding',
        "--window-position=$($b.X),$($b.Y)", "--window-size=$($b.Width),$($b.Height)",
        '--kiosk', "--app=http://127.0.0.1:$Port/tv")
    Write-Host "Écran TV ouvert. Raccourcis : espace = pause, N ou → = chanson suivante. Ctrl+C ici pour tout arrêter."
    $server.WaitForExit()
}
finally {
    if (-not $server.HasExited) { Stop-Process -Id $server.Id -Force -ErrorAction SilentlyContinue }
    if ($browser -and -not $browser.HasExited) {
        Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" |
            Where-Object { $_.CommandLine -like "*chrome-tv*" } |
            ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    }
}
