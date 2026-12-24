<p align="center">
  <img src="docs/logo.png" width="140" alt="Tocaí">
</p>

<h1 align="center">Tocaí — player de música no celular do GTA VI</h1>

<p align="center">
  Busque qualquer música do YouTube ou do SoundCloud e ouça dentro do jogo, como um Spotify no celular do personagem.<br>
  Criado por <b>Valenza.dev</b>
</p>

<p align="center">
  <a href="../../releases/latest"><b>⬇ Baixar a última versão</b></a> ·
  <a href="#instalação">Instalação</a> ·
  <a href="#suporte">Suporte</a> ·
  <a href="#apoie-o-projeto">Apoie 💖</a>
</p>

![Telas do Tocaí](docs/telas.jpg)

## O que ele faz

- 🔎 **Busca de verdade:** YouTube, SoundCloud, links e playlists do YouTube e links do Spotify.
- 💖 **Biblioteca:** curtidas, playlists, histórico e fila. Fica tudo salvo, e cada personagem tem a sua.
- 📋 **Digitar e colar:** <kbd>Ctrl</kbd>+<kbd>V</kbd> cola links na busca, e as letras não mexem o personagem enquanto você digita.
- 📱 **Celular no bolso:** a música continua tocando com o celular guardado.
- 🚗 **Bluetooth do carro:** entrou no carro, a música sai pelo som dele, com grave e até estourando no talo. Saiu e deixou o carro ligado, ela continua tocando nele.
- 🎧 **Som realista:** alto-falante do celular, carro de porta aberta, eco em garagem e túnel, som abafado debaixo d'água.
- ⏯ **Atalhos:** com a música tocando, <kbd>F5</kbd> volta, <kbd>F6</kbd> pausa e <kbd>F7</kbd> passa, sem abrir o celular. <kbd>F8</kbd> abaixa os vidros do carro. Eles nunca começam música sozinhos: pausou, volte a tocar pelo app.
- ⚡ **Automático:** abriu o jogo, o Tocaí liga sozinho. Fechou o jogo, ele desliga.

## Requisitos

- GTA VI rodando pelo **VODKA**, no Windows 10 ou 11, com internet.
- **VISE** e **phone-kit**. Se você não tiver, o instalador coloca os dois sozinho (eles vão junto no download).
- Python, yt-dlp, ffmpeg e Node.js. O `1 - Instalar requisitos.bat` instala tudo para você.

## Instalação

Com o jogo **fechado**:

1. Baixe o `.zip` em [**Releases**](../../releases/latest) e extraia em qualquer pasta.
2. Clique duas vezes em **`1 - Instalar requisitos.bat`** (só na primeira vez).
3. Clique duas vezes em **`2 - Instalar Tocai.bat`** e, se ele pedir, escolha a pasta do VODKA (a que tem o `vodka.exe`).
4. Abra o jogo normalmente e procure o app **Tocaí** no celular.

O passo a passo completo, com controles e solução de problemas, está no **`LEIA-ME - Tutorial.html`** que vem no download.

> **O Windows mostrou "O Windows protegeu o computador"?** Clique em **Mais informações** e depois em **Executar assim mesmo**. Isso aparece com qualquer `.bat` baixado da internet.
>
> **O antivírus reclamou do `tocai-launcher.asi`?** É um falso positivo comum com arquivos `.asi`. O código dele está aberto em [`codigo-fonte/tocai_launcher.c`](codigo-fonte/tocai_launcher.c): ele só liga o player do Tocaí quando o jogo abre.

## Controles

| Teclado | Controle | O que faz |
|---|---|---|
| Setas | Direcional | Mover a seleção |
| <kbd>Enter</kbd> | A | Abrir / tocar |
| <kbd>Esc</kbd> / <kbd>Backspace</kbd> | B | Voltar |
| <kbd>Tab</kbd> / <kbd>Shift</kbd>+<kbd>Tab</kbd> | RB / LB | Trocar de aba |
| <kbd>Ctrl</kbd>+<kbd>V</kbd> | — | Colar no campo de busca (com ele ativo) |
| Segurar <kbd>R</kbd> | — | Guardar o celular |
| <kbd>F5</kbd> <kbd>F6</kbd> <kbd>F7</kbd> | — | Anterior / pausar / próxima (celular guardado, só com música tocando) |

## Também tem para GTA V Roleplay (FiveM)

O Tocaí nasceu como mod de Roleplay para FiveM (QBX), também feito por mim, com caixa de som 3D, música sincronizada entre jogadores e modo DJ.
Quer ver como é e o que esperar quando o GTA VI tiver RP? [▶ **Veja o vídeo da versão FiveM**](https://www.youtube.com/watch?v=kCXzrbXTeJ8)

## Suporte

Travou em algum passo, achou um bug ou tem uma ideia? Fale comigo no Discord: [**Valenza.dev**](https://discord.com/users/753064617546350633).
Se puder, mande junto as últimas linhas de `VODKA\mods\tocai\daemon.log` e `launcher.log`.

## Apoie o projeto

O Tocaí é **grátis e completo**, e vai continuar assim: nada fica bloqueado para quem não doa. Se ele deixou seu jogo melhor, qualquer valor ajuda o projeto a continuar.

| 💠 Pix (Brasil) | ☕ Ko-fi (internacional) |
|:---:|:---:|
| <img src="docs/qr_pix.png" width="170" alt="QR Code Pix"> | <a href="https://ko-fi.com/valenza"><img src="docs/qr_kofi.png" width="170" alt="QR Code Ko-fi"></a> |
| Chave aleatória:<br>`db747dcf-8661-4a8d-9f58-3a9fa579d00b` | [ko-fi.com/valenza](https://ko-fi.com/valenza) |

## Créditos

- **Tocaí**, criado por **Valenza.dev**.
- [VISE](https://github.com/letilav0/VISE), de letilav0 (MIT), que roda scripts no GTA VI.
- [phone-kit](https://github.com/dazacode/phone-kit), de dazacode (MIT/Apache-2.0), que coloca apps no celular do jogo.
- [yt-dlp](https://github.com/yt-dlp/yt-dlp) e [FFmpeg](https://ffmpeg.org), para buscar e tocar o áudio.

Mod feito por fã, sem ligação com a Rockstar Games, o YouTube ou o Spotify. As músicas tocam direto da internet e nada é baixado para redistribuição.

---

<details>
<summary><b>English</b></summary>

**Tocaí** is a music player app for the GTA VI phone (VODKA + VISE + phone-kit). Search YouTube or SoundCloud and listen in game; music keeps playing with the phone pocketed, connects to the car's "Bluetooth", and reacts to the scene (car doors, tunnels, underwater). Paste YouTube, SoundCloud or Spotify links into the search with Ctrl+V; typing no longer moves your character.

**Install** (game closed): download the zip from [Releases](../../releases/latest), run `1 - Instalar requisitos.bat` (Python, yt-dlp, ffmpeg, Node.js via winget), then `2 - Instalar Tocai.bat` and pick your VODKA folder. Launch the game as usual; the player starts automatically.

**Support:** Discord [Valenza.dev](https://discord.com/users/753064617546350633) · **Donate:** [ko-fi.com/valenza](https://ko-fi.com/valenza)
</details>

Licença: [MIT](LICENSE)
