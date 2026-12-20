# Instala o que o player do Tocai precisa: Python 3, yt-dlp, numpy, scipy, ffmpeg e Node.js.
# Usa o winget (ja vem no Windows 10/11). Nao precisa de administrador para quase tudo.
$ErrorActionPreference = 'Continue'
function Say($m, $c = 'Gray') { Write-Host $m -ForegroundColor $c }

Say ''
Say '  ===  Tocai: instalando os requisitos  ===' Cyan
Say '  (pode demorar alguns minutos; janelas de instalacao podem aparecer)' DarkGray
Say ''

if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
    Say 'O winget nao foi encontrado. Atualize o "Instalador de Aplicativo" pela Microsoft Store e rode de novo,' Red
    Say 'ou instale na mao: Python 3 (python.org, marque "Add to PATH"), ffmpeg e Node.js.' Red
    exit 1
}

function Find-Python {
    $c = Get-ChildItem "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe" -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | Select-Object -First 1
    if ($c) { return $c.FullName }
    $g = (Get-Command python.exe -ErrorAction SilentlyContinue).Source
    if ($g -and $g -notlike '*WindowsApps*') { return $g }
    return $null
}

function WG($id, $nome, [switch]$User) {
    Say "-> $nome" White
    $a = @('install', '-e', '--id', $id, '--silent', '--accept-package-agreements', '--accept-source-agreements')
    if ($User) { $a += @('--scope', 'user') }
    & winget @a
}

# Python
$py = Find-Python
if ($py) { Say "Python ja instalado: $py" Green }
else { WG 'Python.Python.3.12' 'Python 3.12' -User; $py = Find-Python }
if (-not $py) { Say 'Nao consegui instalar o Python. Instale pelo site python.org e rode este arquivo de novo.' Red; exit 1 }

# Bibliotecas do Python
Say '-> yt-dlp, numpy, scipy (bibliotecas do Python)' White
& $py -m pip install --upgrade --user yt-dlp numpy scipy
if ($LASTEXITCODE -ne 0) { Say 'Falhou o pip. Tente rodar este arquivo de novo.' Red }

# ffmpeg
$ff = (Get-Command ffmpeg -ErrorAction SilentlyContinue) -or (Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages\*FFmpeg*\*\bin\ffmpeg.exe" -ErrorAction SilentlyContinue)
if ($ff) { Say 'ffmpeg ja instalado.' Green } else { WG 'Gyan.FFmpeg' 'ffmpeg' }

# Node.js (o yt-dlp usa para abrir alguns videos do YouTube)
if (Get-Command node -ErrorAction SilentlyContinue) { Say 'Node.js ja instalado.' Green } else { WG 'OpenJS.NodeJS.LTS' 'Node.js' }

# WebView2 (o celular do phone-kit usa; quase todo Windows ja tem)
$wv = Get-ItemProperty 'HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'HKCU:\Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}' -ErrorAction SilentlyContinue
if ($wv) { Say 'WebView2 ja instalado.' Green } else { WG 'Microsoft.EdgeWebView2Runtime' 'WebView2' }

Say ''
Say 'Requisitos prontos! Agora rode "2 - Instalar Tocai.bat".' Cyan
