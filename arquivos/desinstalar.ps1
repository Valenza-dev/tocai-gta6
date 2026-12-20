# Remove o Tocai do VODKA. Pergunta antes de apagar as suas musicas/playlists.
$ErrorActionPreference = 'Stop'
$Pkg = Split-Path -Parent $PSScriptRoot
function Say($m, $c = 'Gray') { Write-Host $m -ForegroundColor $c }
function Test-Vodka($p) { $p -and (Test-Path -LiteralPath (Join-Path $p 'vodka.exe')) }

$Vodka = ''
$d = $Pkg
while ($d) { if (Test-Vodka $d) { $Vodka = $d; break }; $d = Split-Path -Parent $d }
if (-not $Vodka) {
    Add-Type -AssemblyName System.Windows.Forms
    $dlg = New-Object System.Windows.Forms.FolderBrowserDialog
    $dlg.Description = 'Tocai: escolha a pasta do VODKA (a que tem o vodka.exe)'
    if ($dlg.ShowDialog() -ne 'OK') { exit 1 }
    $Vodka = $dlg.SelectedPath
}
if (-not (Test-Vodka $Vodka)) { Say 'Essa pasta nao tem o vodka.exe.' Red; exit 1 }
if (Get-Process vodka, game_scarlett_master -ErrorAction SilentlyContinue) { Say 'Feche o jogo antes.' Red; exit 1 }

Get-CimInstance Win32_Process -Filter "name='pythonw.exe' or name='python.exe'" |
    Where-Object { $_.CommandLine -like '*tocai_daemon.py*' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
$lnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'Tocai player (GTA VI).lnk'
foreach ($p in "$Vodka\plugins\tocai-launcher.asi", "$Vodka\scripts\phone_kit\apps\tocai", "$Vodka\scripts\tocai_keys.luau",
               "$Vodka\scripts\tocai_som.luau", "$Vodka\scripts\tocai_np.luau", "$Vodka\scripts\tocai_media", "$Vodka\Tocai - Jogar.bat", $lnk) {
    if (Test-Path -LiteralPath $p) { Remove-Item -LiteralPath $p -Recurse -Force; Say "removido: $p" }
}
$r = Read-Host 'Apagar tambem as suas musicas curtidas, playlists e historico (pasta mods\tocai)? [s/N]'
if ($r -match '^[sS]') { Remove-Item -LiteralPath "$Vodka\mods\tocai" -Recurse -Force; Say 'Dados apagados.' }
else {
    Remove-Item -LiteralPath "$Vodka\mods\tocai\daemon" -Recurse -Force -ErrorAction SilentlyContinue
    Say "Suas musicas ficaram guardadas em $Vodka\mods\tocai (reinstalar recupera tudo)."
}
Say 'Tocai desinstalado. O VISE e o phone-kit continuam instalados.' Green
