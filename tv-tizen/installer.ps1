<#
  Fabrique l'appli « Karaoke » pour une TV Samsung sous Tizen, l'installe et l'ouvre.

  Usage : .\installer.ps1 -Tv <adresse de la TV>
          .\installer.ps1 -Tv <adresse de la TV> -Pc <adresse du PC>   (sinon : celle qui mène à la TV)

  À refaire seulement si le dossier appli\ change : la TV trouve seule l'adresse du PC, et charge l'écran
  depuis lui. Préparatifs (mode développeur, certificat, pare-feu) : voir README.md.
#>
param([Parameter(Mandatory = $true)][string]$Tv, [string]$Pc = '', [string]$Profil = 'karaoke-tv',
      [string]$Studio = 'C:\Tools\tizen-studio')

$ErrorActionPreference = 'Stop'
$sdb = Join-Path $Studio 'tools\sdb.exe'
$tizen = Join-Path $Studio 'tools\ide\bin\tizen.bat'
$env:JAVA_HOME = Join-Path $Studio 'jdk'   # les outils de Samsung ne marchent pas avec tous les Java
$env:PATH = "$env:JAVA_HOME\bin;$env:PATH"
$cible = "${Tv}:26101"

if (-not $Pc) {
    # Aucun paquet n'est envoyé : Windows choisit seulement la carte réseau qui mène à la TV.
    $s = New-Object Net.Sockets.Socket 'InterNetwork', 'Dgram', 'Udp'
    $s.Connect($Tv, 26101)
    $Pc = $s.LocalEndPoint.Address.ToString()
    $s.Close()
}
Write-Host "PC : $Pc    TV : $Tv"

$travail = Join-Path $env:TEMP 'karaoke-tizen'
if (Test-Path $travail) { Remove-Item $travail -Recurse -Force }
$appli = Join-Path $travail 'appli'
New-Item -ItemType Directory -Force $travail | Out-Null
Copy-Item (Join-Path $PSScriptRoot 'appli') $appli -Recurse
$main = Join-Path $appli 'main.js'
$utf8 = New-Object Text.UTF8Encoding $false
[IO.File]::WriteAllText($main, [IO.File]::ReadAllText($main, $utf8).Replace('"__SERVER__"', "`"http://$Pc`""), $utf8)

Add-Type -AssemblyName System.Drawing
$img = New-Object Drawing.Bitmap 512, 423
$g = [Drawing.Graphics]::FromImage($img)
$g.Clear([Drawing.Color]::FromArgb(255, 79, 139))
$g.TextRenderingHint = 'AntiAlias'
$centre = New-Object Drawing.StringFormat
$centre.Alignment = 'Center'
$centre.LineAlignment = 'Center'
$g.DrawString("Karaok$([char]0xE9)", (New-Object Drawing.Font 'Segoe UI', 72, 'Bold', 'Pixel'), [Drawing.Brushes]::White, (New-Object Drawing.RectangleF 0, 0, 512, 423), $centre)
$g.Dispose()
$img.Save((Join-Path $appli 'icon.png'), [Drawing.Imaging.ImageFormat]::Png)
$img.Dispose()

& $tizen package -t wgt -s $Profil -o $travail -- $appli
if ($LASTEXITCODE) { throw "L'appli n'a pas pu être signée (profil « $Profil »)." }

& $sdb connect $Tv
& $tizen install-permit -s $cible
& $tizen install -n Karaoke.wgt -s $cible -- $travail
if ($LASTEXITCODE) { throw "La TV a refusé l'installation : mode développeur actif, avec l'adresse de ce PC ?" }

& $tizen run -p KaraokeTV1.Karaoke -s $cible
if ($LASTEXITCODE) { throw "Appli installée, mais elle ne s'est pas ouverte : la lancer depuis la TV." }
Write-Host "Appli ouverte sur la TV."
