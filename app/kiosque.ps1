<#
  Ouvre (ou rouvre) seulement l'écran du karaoké : Chrome en plein écran sur l'écran secondaire, au premier plan.
  L'appli (karaoke.py) doit déjà tourner ; start.ps1 lance les deux d'un coup.
  Usage : .\kiosque.ps1             (premier écran secondaire)
          .\kiosque.ps1 -Screen 2   (choisir l'écran : 1, 2… dans l'ordre de Windows)
  À relancer si l'écran s'est fermé ou reste figé : la chanson en cours reprend alors au début.
#>
param([int]$Screen = 0, [int]$Port = 8765)

$ErrorActionPreference = 'Stop'
$app = $PSScriptRoot
$chrome = @("$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
            "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
            "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $chrome) { throw 'Chrome introuvable.' }

Add-Type -AssemblyName System.Windows.Forms
$screens = [System.Windows.Forms.Screen]::AllScreens
$target = if ($Screen -gt 0) { $screens[$Screen - 1] } else { ($screens | Where-Object { -not $_.Primary } | Select-Object -First 1) }
if (-not $target) { $target = $screens[0]; Write-Host "Un seul écran détecté : le karaoké s'ouvre sur l'écran principal." }
$b = $target.Bounds
Write-Host "Écran du karaoké : $($target.DeviceName) $($b.Width)x$($b.Height)"

function Get-KioskProcess { Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" | Where-Object { $_.CommandLine -like '*chrome-tv*' } }

Get-KioskProcess | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Milliseconds 800

$chromeProfile = Join-Path (Split-Path $app) 'cache\chrome-tv'
# - autoplay-policy : la chanson démarre seule, avec le son, y compris le lecteur YouTube de la lecture directe ;
# - les trois réglages « occlu / backgrounding » : Chrome ne met pas la page en sommeil si une fenêtre la recouvre.
Start-Process -FilePath $chrome -ArgumentList @(
    "--user-data-dir=`"$chromeProfile`"", '--no-first-run', '--no-default-browser-check',
    '--autoplay-policy=no-user-gesture-required', '--disable-features=Translate,CalculateNativeWinOcclusion',
    '--disable-backgrounding-occluded-windows', '--disable-renderer-backgrounding',
    "--window-position=$($b.X),$($b.Y)", "--window-size=$($b.Width),$($b.Height)",
    '--kiosk', "--app=http://127.0.0.1:$Port/tv") | Out-Null

# Lancée depuis une tâche de fond, la fenêtre s'ouvre derrière les autres : on la met « toujours au premier plan ».
Add-Type @'
using System; using System.Runtime.InteropServices;
public class KaraokeKiosk {
  public delegate bool EnumProc(IntPtr h, IntPtr l);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc f, IntPtr l);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int cx, int cy, uint flags);
}
'@
$pinned = 0
for ($i = 0; $i -lt 20 -and -not $pinned; $i++) {
    Start-Sleep -Milliseconds 500
    $kioskPids = @((Get-KioskProcess).ProcessId)
    $null = [KaraokeKiosk]::EnumWindows({ param($h, $l)
        $procId = 0; $null = [KaraokeKiosk]::GetWindowThreadProcessId($h, [ref]$procId)
        if ([KaraokeKiosk]::IsWindowVisible($h) -and $kioskPids -contains [int]$procId) {
            # HWND_TOPMOST (-1), SWP_SHOWWINDOW (0x40) : même place, même taille, devant tout le reste
            if ([KaraokeKiosk]::SetWindowPos($h, [IntPtr](-1), $b.X, $b.Y, $b.Width, $b.Height, 0x40)) { $script:pinned++ }
        }
        $true }, [IntPtr]::Zero)
}
if ($pinned) { Write-Host "Écran ouvert au premier plan. Raccourcis : espace = pause, N ou → = suivante, ↑/↓ = paroles plus tôt / plus tard, + / - = voix plus forte / moins forte." }
else { Write-Host "Chrome est lancé mais sa fenêtre n'a pas été trouvée : vérifie l'écran." }
