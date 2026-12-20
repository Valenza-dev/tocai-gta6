# Liga/desliga o player automatico do Tocai (inicia com o Windows, toca so com o GTA VI aberto).
param([switch]$Enable, [switch]$Disable)
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$daemon = Join-Path $here 'daemon\tocai_daemon.py'
if (-not (Test-Path $daemon)) { $daemon = Join-Path $here 'tocai_daemon.py' }
$daemon = (Resolve-Path $daemon).Path
$lnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'Tocai player (GTA VI).lnk'

function Stop-Tocai {
    Get-CimInstance Win32_Process -Filter "name='pythonw.exe' or name='python.exe'" |
        Where-Object { $_.CommandLine -like '*tocai_daemon.py*' } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
}

if ($Disable) {
    if (Test-Path $lnk) { Remove-Item $lnk -Force }
    Stop-Tocai
    Write-Host '[Tocai] Modo automatico DESLIGADO. Para usar, abra "Tocai - Jogar.bat".' -ForegroundColor Yellow
    exit 0
}

$pyw = $null
foreach ($c in @("$env:LOCALAPPDATA\Programs\Python\Python312\pythonw.exe", (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source)) {
    if ($c -and (Test-Path $c)) { $pyw = $c; break }
}
if (-not $pyw) { Write-Host '[Tocai] Python 3 nao encontrado (pythonw.exe).' -ForegroundColor Red; exit 1 }

$sh = New-Object -ComObject WScript.Shell
$s = $sh.CreateShortcut($lnk)
$s.TargetPath = $pyw
$s.Arguments = "`"$daemon`" --auto"
$s.WorkingDirectory = Split-Path -Parent $daemon
$s.Description = 'Tocai: player de musica do celular do GTA VI (so toca com o jogo aberto)'
$s.WindowStyle = 7
$s.Save()

Stop-Tocai
Start-Process -FilePath $pyw -ArgumentList "`"$daemon`"", '--auto' -WorkingDirectory (Split-Path -Parent $daemon)
Write-Host '[Tocai] Modo automatico LIGADO.' -ForegroundColor Green
Write-Host '        O player liga sozinho com o Windows, espera o GTA VI abrir e para a musica quando o jogo fecha.'
Write-Host '        Agora e so abrir o jogo do jeito que voce quiser.'
