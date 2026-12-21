<#
  Karaoké : lance l'appli karaoké du PC, le serveur du port 80 que la TV sait joindre, puis l'écran choisi.

  Usage : .\start-tv.ps1                      (écran = appli « Karaoke » de la TV Samsung, par le wifi, sans câble)
          .\start-tv.ps1 -Ecran pc            (écran = Chrome en plein écran sur la sortie HDMI du PC)
          .\start-tv.ps1 -Ecran pc -Screen 2  (choisir l'écran Windows : 1, 2…)
          .\start-tv.ps1 -Ecran aucun         (aucun écran ouvert ; -NoTv fait la même chose)
          .\start-tv.ps1 -Room KIWI           (imposer le code de salle)
          .\start-tv.ps1 -Tv 192.168.1.50
  Changer d'écran en cours de soirée, sans rien arrêter : .\ecran.ps1 tv   ou   .\ecran.ps1 pc
  Ctrl+C dans cette fenêtre arrête tout ; la TV affiche alors « Appli karaoké arrêtée sur le PC ? ».

  Chacun des deux programmes est relancé tout seul s'il s'arrête. Pour faire prendre en compte un changement
  de karaoke.py sans toucher au reste, il suffit donc d'arrêter le processus qui écoute sur le port 8765 :
  il repart en une à deux secondes et l'écran se reconnecte tout seul.

  Ne pas lancer app\start.ps1 en même temps : les ports seraient pris, et il ouvrirait un deuxième écran.
  Le pare-feu Windows n'ouvre le port 80 qu'à la TV et qu'à C:\python313\python.exe (règle KaraokeSyncTV) :
  le serveur du port 80 doit donc tourner avec ce Python-là, pas avec celui du venv.
#>
param([string]$Tv = '192.168.1.47', [string]$Room = '',
      [ValidateSet('tv', 'pc', 'aucun')][string]$Ecran = 'tv', [int]$Screen = 0, [switch]$NoTv)

$ErrorActionPreference = 'Stop'
if ($NoTv) { $Ecran = 'aucun' }
$root = Split-Path $PSScriptRoot
$venvPy = Join-Path $root 'app\.venv\Scripts\python.exe'
$sysPy = (Get-Command python).Source

foreach ($port in 80, 8765) {
    if (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) {
        throw "Le port $port est déjà pris : une appli karaoké ou un serveur TV tourne déjà. Pour changer seulement d'écran : .\ecran.ps1 tv   ou   .\ecran.ps1 pc"
    }
}

$karaokeArgs = @('-I', '-X', 'utf8', "`"$(Join-Path $root 'app\karaoke.py')`"", '--port', '8765')
if ($Room) { $karaokeArgs += @('--room', $Room) }
$syncArgs = @('-X', 'utf8', "`"$(Join-Path $PSScriptRoot 'sync_server.py')`"", '80')

# Un programme surveillé : son processus, l'heure de son démarrage, et de quoi le relancer.
function Start-Part($part) {
    $part.Process = Start-Process -FilePath $part.Exe -ArgumentList $part.Args -NoNewWindow -PassThru
    $part.Since = Get-Date
}
$parts = @(
    @{ Name = "L'appli karaoké"; Exe = $venvPy; Args = $karaokeArgs; Process = $null; Since = $null },
    @{ Name = 'Le serveur TV';   Exe = $sysPy;  Args = $syncArgs;    Process = $null; Since = $null }
)
foreach ($part in $parts) { Start-Part $part }

try {
    $ok = $false
    for ($i = 0; $i -lt 40 -and -not $parts[0].Process.HasExited; $i++) {
        try { Invoke-RestMethod 'http://127.0.0.1:8765/healthz' -TimeoutSec 1 | Out-Null; $ok = $true; break } catch { Start-Sleep -Milliseconds 250 }
    }
    if (-not $ok) { throw "L'appli karaoké n'a pas démarré (voir les messages ci-dessus)." }

    if ($Ecran -eq 'aucun') {
        Write-Host "Aucun écran ouvert. Pour en ouvrir un : .\ecran.ps1 tv   ou   .\ecran.ps1 pc"
    } else {
        # Un écran qui ne s'ouvre pas (TV éteinte…) n'arrête pas l'appli : on peut réessayer avec ecran.ps1.
        try { & (Join-Path $PSScriptRoot 'ecran.ps1') -Ecran $Ecran -Tv $Tv -Screen $Screen }
        catch { Write-Host "$($_.Exception.Message)`nL'appli karaoké tourne quand même. Pour ouvrir un écran : .\ecran.ps1 tv   ou   .\ecran.ps1 pc" }
    }
    Write-Host 'Ctrl+C ici pour tout arrêter.'

    while ($true) {
        Start-Sleep -Milliseconds 500
        foreach ($part in $parts) {
            if (-not $part.Process.HasExited) { continue }
            # Arrêt juste après le démarrage : sans doute une erreur dans le code, on laisse le temps de la corriger.
            $quick = ((Get-Date) - $part.Since).TotalSeconds -lt 10
            Write-Host "$($part.Name) s'est arrêté(e) : relance$(if ($quick) { ' dans 5 s' })."
            if ($quick) { Start-Sleep -Seconds 5 } else { Start-Sleep -Seconds 1 }
            Start-Part $part
        }
    }
}
finally {
    foreach ($part in $parts) {
        if ($part.Process -and -not $part.Process.HasExited) { Stop-Process -Id $part.Process.Id -Force -ErrorAction SilentlyContinue }
    }
    # L'écran Chrome du PC n'a plus rien à afficher. Avec -Ecran aucun, l'écran est géré ailleurs : on n'y touche pas.
    if ($Ecran -ne 'aucun') {
        Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" -ErrorAction SilentlyContinue |
            Where-Object { $_.CommandLine -like '*chrome-tv*' } |
            ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    }
}
