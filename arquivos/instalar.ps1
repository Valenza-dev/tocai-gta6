# Instalador do Tocai (app de musica para o celular do GTA VI no VODKA).
# Roda pelo "2 - Instalar Tocai.bat". Pode ser rodado de novo para atualizar: as suas musicas e playlists ficam.
param([string]$Vodka = '')
$ErrorActionPreference = 'Stop'
$Pkg = Split-Path -Parent $PSScriptRoot          # pasta do pacote (onde estao os .bat)
$Src = $PSScriptRoot                              # pasta "arquivos"
function Say($m, $c = 'Gray') { Write-Host $m -ForegroundColor $c }

Say ''
Say '  ===  Instalador do Tocai  ===' Cyan
Say ''

# 1) Achar a pasta do VODKA (onde fica o vodka.exe)
function Test-Vodka($p) { $p -and (Test-Path -LiteralPath (Join-Path $p 'vodka.exe')) }
if (-not (Test-Vodka $Vodka)) {
    $Vodka = ''
    $d = $Pkg
    while ($d) { if (Test-Vodka $d) { $Vodka = $d; break }; $d = Split-Path -Parent $d }   # pacote colocado dentro do jogo
}
if (-not $Vodka) {
    $p = Get-Process vodka-launcher, vodka -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($p -and $p.Path) { $Vodka = Split-Path -Parent $p.Path }
}
if (-not (Test-Vodka $Vodka)) {
    Say 'Escolha a pasta do VODKA (a pasta que tem o arquivo vodka.exe)...' Yellow
    Add-Type -AssemblyName System.Windows.Forms
    while ($true) {
        $dlg = New-Object System.Windows.Forms.FolderBrowserDialog
        $dlg.Description = 'Tocai: escolha a pasta do VODKA (a que tem o vodka.exe)'
        $dlg.ShowNewFolderButton = $false
        if ($dlg.ShowDialog() -ne 'OK') { Say 'Instalacao cancelada.' Red; exit 1 }
        if (Test-Vodka $dlg.SelectedPath) { $Vodka = $dlg.SelectedPath; break }
        if (Test-Vodka (Join-Path $dlg.SelectedPath 'VODKA')) { $Vodka = Join-Path $dlg.SelectedPath 'VODKA'; break }
        [System.Windows.Forms.MessageBox]::Show('Essa pasta nao tem o vodka.exe. Escolha a pasta VODKA do jogo.', 'Tocai') | Out-Null
    }
}
$Vodka = (Resolve-Path -LiteralPath $Vodka).Path.TrimEnd('\')
Say "VODKA encontrado: $Vodka" Green

if (Get-Process vodka, game_scarlett_master -ErrorAction SilentlyContinue) { Say 'Feche o jogo antes de instalar e rode de novo.' Red; exit 1 }

$tmp = Join-Path $env:TEMP ("tocai-inst-" + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory $tmp | Out-Null
function Copy-Missing($from, $to) {
    $n = 0
    Get-ChildItem -LiteralPath $from -Recurse -File -Force | ForEach-Object {
        $dest = Join-Path $to $_.FullName.Substring($from.Length).TrimStart('\')
        if (-not (Test-Path -LiteralPath $dest)) {
            New-Item -ItemType Directory -Force (Split-Path $dest) | Out-Null
            Copy-Item -LiteralPath $_.FullName $dest; $n++
        }
    }
    return $n
}

# 2) VISE (se faltar) - so copia o que falta, nunca sobrescreve as suas configs
$viseZip = Get-ChildItem "$Pkg\extras\VISE-Runner-Bundle-*-windows-x64.zip" -ErrorAction SilentlyContinue | Select-Object -Last 1
if (-not (Test-Path "$Vodka\vise_core.dll") -or -not (Test-Path "$Vodka\xinput1_4.dll")) {
    if (-not $viseZip) {
        # baixa o VISE 0.9.1 oficial (github.com/letilav0/VISE) e confere a assinatura do arquivo
        $url = 'https://github.com/letilav0/VISE/releases/download/v0.9.1/VISE-Runner-Bundle-0.9.1-windows-x64.zip'
        $sha = '22237d6acde43eb4e04fc2fcad8d23ce2191569620d764fead37f52ffe84a0b9'
        $dl = "$tmp\VISE-Runner-Bundle-0.9.1-windows-x64.zip"
        Say 'Baixando o VISE oficial (15 MB)...' Yellow
        try {
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
            Invoke-WebRequest $url -OutFile $dl -UseBasicParsing
        } catch { Say "Nao consegui baixar o VISE. Baixe em $url e coloque o zip na pasta extras\." Red; exit 1 }
        if ((Get-FileHash $dl -Algorithm SHA256).Hash.ToLower() -ne $sha) { Say 'O arquivo do VISE baixado nao confere. Tente de novo.' Red; exit 1 }
        $viseZip = Get-Item $dl
    }
    Expand-Archive $viseZip.FullName "$tmp\vise" -Force
    $b = (Get-ChildItem "$tmp\vise" -Directory | Select-Object -First 1).FullName
    foreach ($f in 'xinput1_4.dll', 'vise_core.dll', 'ViceHook.dll', 'vise-bundle.json') { if ((Test-Path "$b\$f") -and -not (Test-Path "$Vodka\$f")) { Copy-Item "$b\$f" "$Vodka\$f" } }
    foreach ($d in 'profiles', 'plugins', 'scripts', 'mods', 'tools', 'licenses') { if (Test-Path "$b\$d") { [void](Copy-Missing "$b\$d" "$Vodka\$d") } }
    if (-not (Test-Path "$Vodka\vise.ini")) { "[vise]`r`ntick_hz = 60`r`ngame_tick = frame`r`nlog_level = info`r`nenable_luau_watch = true`r`nenable_overlay = true`r`n`r`n[luau]`r`nmax_scripts = 32`r`n" | Set-Content -Encoding ascii "$Vodka\vise.ini" }
    if (-not (Test-Path "$Vodka\ViceHook.ini")) { "[keys]`r`nreload_key=145`r`n" | Set-Content -Encoding ascii -NoNewline "$Vodka\ViceHook.ini" }
    Say "VISE instalado ($($viseZip.Name))" Green
} else { Say 'VISE ja estava instalado.' }

# 3) phone-kit (celular com apps) - se faltar
$pkZip = Get-ChildItem "$Pkg\extras\dazacode.phone-kit-*.zip" -ErrorAction SilentlyContinue | Select-Object -Last 1
$pkOk = (Test-Path "$Vodka\plugins\phone-kit.asi") -and (Test-Path "$Vodka\plugins\PhoneKit\phone-kit-host.exe") -and
        (Test-Path "$Vodka\scripts\phone_kit_runtime.luau") -and (Test-Path "$Vodka\scripts\phone_kit\sdk\phone-kit.js")
if (-not $pkOk) {
    if (-not $pkZip) { Say 'O phone-kit nao esta instalado e o zip dele nao esta em extras\.' Red; exit 1 }
    Expand-Archive $pkZip.FullName "$tmp\pk" -Force
    $pk = (Get-ChildItem "$tmp\pk" -Directory | Select-Object -First 1).FullName
    Copy-Item "$pk\plugins\*" "$Vodka\plugins\" -Recurse -Force
    Copy-Item "$pk\scripts\*" "$Vodka\scripts\" -Recurse -Force
    Say "phone-kit instalado ($($pkZip.Name))" Green
} else { Say 'phone-kit ja estava instalado.' }

# 4) App no celular
$app = "$Vodka\scripts\phone_kit\apps\tocai"
if (Test-Path $app) { Remove-Item $app -Recurse -Force }
New-Item -ItemType Directory -Force $app | Out-Null
Copy-Item "$Src\app\tocai\*" $app -Recurse -Force
# o app acha os arquivos do player pelo nome da pasta do VODKA ({mods} = pasta acima do VODKA)
$vname = Split-Path -Leaf $Vodka
$aj = Get-Content "$app\app.json" -Raw -Encoding UTF8
$aj = $aj.Replace('{mods}/VODKA/', "{mods}/$($vname.Replace('\','/'))/")
[IO.File]::WriteAllText("$app\app.json", $aj, (New-Object Text.UTF8Encoding $false))
Say 'App Tocai colocado no celular.' Green

# 5) Scripts do jogo (teclado, som realista, widget)
Copy-Item "$Src\vise\tocai_keys.luau", "$Src\vise\tocai_som.luau" "$Vodka\scripts\" -Force
$media = "$Vodka\scripts\tocai_media"
New-Item -ItemType Directory -Force $media | Out-Null
Copy-Item "$Src\app\tocai\icon.png" "$media\tocai_bt.png" -Force
if (-not (Test-Path "$media\tocai_font.ttf")) {
    foreach ($f in "$env:WINDIR\Fonts\seguisb.ttf", "$env:WINDIR\Fonts\segoeui.ttf") { if (Test-Path $f) { Copy-Item $f "$media\tocai_font.ttf"; break } }
}
if (-not (Test-Path "$Vodka\scripts\tocai_np.luau")) {
    @(
        '-- Gerado pelo tocai_daemon.py (o player reescreve este arquivo quando a musica muda).',
        'local NP = { seq = 0, title = "", author = "", playing = false, status = "idle", art = "" }',
        'vise.events.on("tocai.np_req", function() vise.events.emit("tocai.np", NP) end)'
    ) | Set-Content -Encoding ascii "$Vodka\scripts\tocai_np.luau"
}
Say 'Scripts do jogo instalados.' Green

# 6) Player (roda fora do jogo e toca o som) - suas musicas/playlists sao mantidas
$m = "$Vodka\mods\tocai"
Get-CimInstance Win32_Process -Filter "name='pythonw.exe' or name='python.exe'" |
    Where-Object { $_.CommandLine -like '*tocai_daemon.py*' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
New-Item -ItemType Directory -Force "$m\daemon\sons" | Out-Null
Copy-Item "$Src\daemon\tocai_daemon.py", "$Src\daemon\autostart.ps1" "$m\daemon\" -Force
Copy-Item "$Src\daemon\sons\*.wav" "$m\daemon\sons\" -Force
if (-not (Test-Path "$m\daemon\config.json")) { Copy-Item "$Src\daemon\config.json" "$m\daemon\" }
Copy-Item "$Src\daemon\Tocai - Iniciar player.bat" $m -Force
if (-not (Test-Path "$m\cmd.json")) { '{}' | Set-Content -Encoding ascii -NoNewline "$m\cmd.json" }
Say 'Player instalado.' Green

# 7) Inicio automatico: o jogo liga o player sozinho
Copy-Item "$Src\launcher\tocai-launcher.asi" "$Vodka\plugins\" -Force
Say 'Inicio automatico instalado (o player liga sozinho quando o jogo abre).' Green

Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue

# 8) Conferir requisitos
Say ''
$ok = $true
$py = $null
foreach ($c in (Get-ChildItem "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe" -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | ForEach-Object FullName) + @((Get-Command python.exe -ErrorAction SilentlyContinue).Source)) {
    if ($c -and (Test-Path $c) -and $c -notlike '*WindowsApps*') { $py = $c; break }
}
if (-not $py) { Say 'FALTA: Python 3.  -> rode "1 - Instalar requisitos.bat"' Yellow; $ok = $false }
else {
    & $py -c "import yt_dlp" 2>$null
    if ($LASTEXITCODE -ne 0) { Say 'FALTA: yt-dlp no Python.  -> rode "1 - Instalar requisitos.bat"' Yellow; $ok = $false } else { Say 'Python + yt-dlp: OK' Green }
}
$ff = (Get-Command ffmpeg -ErrorAction SilentlyContinue) -or (Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages\*FFmpeg*\*\bin\ffmpeg.exe" -ErrorAction SilentlyContinue)
if (-not $ff) { Say 'FALTA: ffmpeg.  -> rode "1 - Instalar requisitos.bat"' Yellow; $ok = $false } else { Say 'ffmpeg: OK' Green }

Say ''
if ($ok) { Say 'PRONTO! Abra o jogo normalmente e procure o app Tocai no celular.' Cyan }
else { Say 'Tocai instalado, mas falta instalar os requisitos acima antes de jogar.' Yellow }
