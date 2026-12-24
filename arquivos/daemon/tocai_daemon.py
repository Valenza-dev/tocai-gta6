"""Tocaí daemon - player de música em background para o app Tocaí do phone-kit (GTA VI / VODKA).

O app do celular (WebView2 do phone-kit) não pode tocar áudio quando o celular é guardado: o
phone-kit muta a página e navega para about:blank. Então o áudio roda aqui, fora do jogo:

  celular  --file.write-->  cmd.json      (fila de comandos com id crescente)
  celular  <--file.read---  state.json    (tocando agora, tempo, fila, volume)
                            library.json  (favoritos, playlists, histórico)
                            search.json   (resultado da última busca)
                            art.json      (capa da música atual, data URI)

Busca e reprodução usam yt-dlp (YouTube / SoundCloud / links) e ffmpeg; o som sai pela API
waveOut do Windows (winmm) via ctypes, sem dependências extras.

Uso:  pythonw tocai_daemon.py [--auto | --watch-game] [--data <pasta>]
      --auto        fica esperando o jogo abrir (inicia com o Windows); toca só com o jogo aberto
      --watch-game  encerra sozinho quando o jogo fecha
"""
from __future__ import annotations

import argparse
import base64
import ctypes
import glob
import json
import math
import logging
import logging.handlers
import os
import queue
import random
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from ctypes import wintypes

VERSION = "1.1.0"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
try:
    import numpy as np
    HAVE_NUMPY = True
except ImportError:  # sem numpy: toca normal, sem o efeito de cena
    HAVE_NUMPY = False
try:
    from scipy import signal as _sig
    HAVE_SCIPY = HAVE_NUMPY
except ImportError:  # sem scipy: só volume e lado (sem abafado/timbre)
    HAVE_SCIPY = False

MUTE = os.environ.get("TOCAI_MUTE") == "1"
RATE, CHANNELS = 44100, 2
BYTES_PER_SEC = RATE * CHANNELS * 2
CREATE_NO_WINDOW = 0x08000000

log = logging.getLogger("tocai")


# ---------------------------------------------------------------------------------------------
# Arquivos
# ---------------------------------------------------------------------------------------------
def read_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except Exception as e:  # arquivo pela metade / corrompido
        log.debug("read_json %s: %s", path, e)
        return default


def write_json(path, data):
    """Grava em um passo (tmp + replace) para o phone-kit nunca ler um JSON pela metade."""
    tmp = path + ".tmp"
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    for _ in range(5):
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(tmp, path)
            return True
        except PermissionError:
            time.sleep(0.03)
        except Exception as e:
            log.warning("write_json %s: %s", path, e)
            return False
    return False


# ---------------------------------------------------------------------------------------------
# Saída de áudio: winmm waveOut
# ---------------------------------------------------------------------------------------------
winmm = ctypes.WinDLL("winmm")
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


class WAVEFORMATEX(ctypes.Structure):
    _fields_ = [("wFormatTag", wintypes.WORD), ("nChannels", wintypes.WORD),
                ("nSamplesPerSec", wintypes.DWORD), ("nAvgBytesPerSec", wintypes.DWORD),
                ("nBlockAlign", wintypes.WORD), ("wBitsPerSample", wintypes.WORD),
                ("cbSize", wintypes.WORD)]


class WAVEHDR(ctypes.Structure):
    _fields_ = [("lpData", ctypes.c_void_p), ("dwBufferLength", wintypes.DWORD),
                ("dwBytesRecorded", wintypes.DWORD), ("dwUser", ctypes.c_size_t),
                ("dwFlags", wintypes.DWORD), ("dwLoops", wintypes.DWORD),
                ("lpNext", ctypes.c_void_p), ("reserved", ctypes.c_size_t)]


class MMTIME(ctypes.Structure):
    _fields_ = [("wType", wintypes.UINT), ("cb", wintypes.DWORD), ("pad", wintypes.DWORD)]


WAVE_MAPPER = 0xFFFFFFFF
WHDR_DONE = 0x1
TIME_BYTES = 0x4
HWAVEOUT = ctypes.c_void_p
winmm.waveOutOpen.argtypes = [ctypes.POINTER(HWAVEOUT), wintypes.UINT, ctypes.POINTER(WAVEFORMATEX),
                              ctypes.c_size_t, ctypes.c_size_t, wintypes.DWORD]
for _fn in ("waveOutPrepareHeader", "waveOutUnprepareHeader", "waveOutWrite"):
    getattr(winmm, _fn).argtypes = [HWAVEOUT, ctypes.POINTER(WAVEHDR), wintypes.UINT]
for _fn in ("waveOutReset", "waveOutClose", "waveOutPause", "waveOutRestart"):
    getattr(winmm, _fn).argtypes = [HWAVEOUT]
winmm.waveOutSetVolume.argtypes = [HWAVEOUT, wintypes.DWORD]
winmm.waveOutGetPosition.argtypes = [HWAVEOUT, ctypes.POINTER(MMTIME), wintypes.UINT]


class WaveOut:
    """Um dispositivo waveOut com N buffers reaproveitados."""

    def __init__(self, nbuf=8, bufsize=BYTES_PER_SEC // 10, device=None):
        fmt = WAVEFORMATEX(1, CHANNELS, RATE, BYTES_PER_SEC, CHANNELS * 2, 16, 0)
        self.h = HWAVEOUT()
        dev = WAVE_MAPPER if device is None else device
        rc = winmm.waveOutOpen(ctypes.byref(self.h), dev, ctypes.byref(fmt), 0, 0, 0)
        if rc != 0 and device is not None:  # dispositivo sumiu: usa o padrão do Windows
            rc = winmm.waveOutOpen(ctypes.byref(self.h), WAVE_MAPPER, ctypes.byref(fmt), 0, 0, 0)
        if rc != 0:
            raise RuntimeError(f"waveOutOpen falhou ({rc}) - nenhum dispositivo de áudio?")
        self.bufsize = bufsize
        self.mem = [ctypes.create_string_buffer(bufsize) for _ in range(nbuf)]
        self.hdrs = []
        for m in self.mem:
            h = WAVEHDR()
            h.lpData = ctypes.cast(m, ctypes.c_void_p)
            h.dwBufferLength = bufsize
            winmm.waveOutPrepareHeader(self.h, ctypes.byref(h), ctypes.sizeof(WAVEHDR))
            h.dwFlags |= WHDR_DONE  # livre
            self.hdrs.append(h)

    def free_index(self):
        for i, h in enumerate(self.hdrs):
            if h.dwFlags & WHDR_DONE:
                return i
        return None

    def all_done(self):
        return all(h.dwFlags & WHDR_DONE for h in self.hdrs)

    def write(self, i, data):
        h = self.hdrs[i]
        ctypes.memmove(self.mem[i], data, len(data))
        h.dwBufferLength = len(data)
        h.dwFlags &= ~WHDR_DONE
        winmm.waveOutWrite(self.h, ctypes.byref(h), ctypes.sizeof(WAVEHDR))

    def position_bytes(self):
        t = MMTIME(TIME_BYTES, 0, 0)
        winmm.waveOutGetPosition(self.h, ctypes.byref(t), ctypes.sizeof(MMTIME))
        return t.cb if t.wType == TIME_BYTES else 0

    def set_volume(self, vol):
        if MUTE:
            vol = 0  # testes: toca em silêncio (o tempo continua andando)
        # linear: 70 = 70% (antes era ao quadrado e 70 virava menos da metade do volume)
        v = int(0xFFFF * max(0.0, min(1.0, vol / 100.0)))
        winmm.waveOutSetVolume(self.h, v | (v << 16))

    def pause(self):
        winmm.waveOutPause(self.h)

    def resume(self):
        winmm.waveOutRestart(self.h)

    def close(self):
        try:
            winmm.waveOutReset(self.h)
            for h in self.hdrs:
                winmm.waveOutUnprepareHeader(self.h, ctypes.byref(h), ctypes.sizeof(WAVEHDR))
            winmm.waveOutClose(self.h)
        except Exception:
            pass


class Fx:
    """Efeito de cena aplicado no PCM antes do waveOut: volume, lado (pan), abafado (passa-baixa),
    timbre de alto-falante de celular (passa-alta + passa-baixa) e grave de carro.
    Os parâmetros mudam suavemente (rampa por bloco) para não dar estalo."""

    NEUTRAL = {"g": 1.0, "pan": 0.0, "hp": 0, "lp": 0, "bass": 0.0, "rev": 0.0, "dist": 0}
    REV_DELAYS = (1307, 1637, 1811, 1931)  # amostras (~30-44 ms): eco curto de garagem/túnel/sala
    REV_FB = 0.74

    def __init__(self):
        self.lock = threading.Lock()
        self.target = dict(self.NEUTRAL)
        self.gl = self.gr = 1.0
        self.wet = 0.0
        self.rev_hist = None
        self.z = {}       # estado dos filtros
        self.sos = {}     # (tipo, freq) -> coeficientes
        self.fresh = True  # primeiro bloco: já começa no volume da cena (sem pico vindo do 1.0)
        self.cur = {"hp": 0.0, "lp": 0.0}  # frequência atual dos filtros (desliza até o alvo)
        self.lim = 1.0     # ganho do limitador

    def set(self, **kw):
        t = dict(self.NEUTRAL)
        t.update(kw)
        # arredonda as frequências para não recalcular o filtro a cada bloco
        for k in ("hp", "lp"):
            t[k] = int(round(t[k] / 50.0) * 50) if t[k] else 0
        with self.lock:
            self.target = t

    def neutral(self):
        with self.lock:
            return (self.target == self.NEUTRAL and abs(self.gl - 1) < 1e-3 and abs(self.gr - 1) < 1e-3
                    and self.wet < 1e-3 and not self.cur["hp"] and not self.cur["lp"] and self.lim > 0.999)

    LP_OFF, HP_OFF = 18000.0, 25.0

    def _glide(self, kind, target):
        """Frequência do filtro desliza até o alvo (~0,4 s): ligar/desligar o abafado não dá degrau."""
        cur = self.cur[kind]
        off = self.LP_OFF if kind == "lp" else self.HP_OFF
        tgt = float(target) if target else off
        if not cur:
            if not target:
                return 0
            cur = off
        step = 1.18
        cur = min(tgt, cur * step) if tgt > cur else max(tgt, cur / step)
        if not target and abs(cur - off) < 1:
            cur = 0.0
        self.cur[kind] = cur
        return int(round(cur / 50.0) * 50) if cur else 0

    CEIL = 0.89          # -1 dB
    LIM_SUB = 256        # amostras por passo do limitador
    LIM_REL = 0.02       # volta do ganho por passo (~0,3 s para soltar)

    def _limit(self, x):
        """Limitador com antecipação de um passo: abaixa o volume só nos picos, sem cortar a onda
        (o corte é que dava a distorção de 'carro de som estourado')."""
        n = x.shape[0]
        S = self.LIM_SUB
        m = -(-n // S)
        pad = m * S - n
        ax = np.abs(x).max(axis=1)
        if pad:
            ax = np.concatenate([ax, np.zeros(pad)])
        peaks = ax.reshape(m, S).max(axis=1)
        need = np.minimum(1.0, self.CEIL / np.maximum(peaks, 1e-9))
        ahead = np.minimum(need, np.concatenate([need[1:], need[-1:]]))
        env = np.empty(m)
        e = self.lim
        for i in range(m):
            e = min(ahead[i], e + (1.0 - e) * self.LIM_REL)
            env[i] = e
        starts = np.concatenate([[min(self.lim, ahead[0])], env[:-1]])
        g = np.linspace(0, 1, S, endpoint=False)[None, :] * (env - starts)[:, None] + starts[:, None]
        g = g.reshape(-1)[:n]
        self.lim = float(env[-1])
        x *= g[:, None]
        return x

    def _filter(self, kind, freq, x):
        if not HAVE_SCIPY:
            return x
        key = (kind, freq)
        sos = self.sos.get(key)
        if sos is None:
            band = [250, 3500] if kind == "bandpass" else freq
            if len(self.sos) > 400:
                self.sos.clear()
            sos = self.sos[key] = _sig.butter(2, band, btype=kind, fs=RATE, output="sos")
        zi = self.z.get(kind)
        if zi is None or self.z.get(kind + "_f") != freq:
            zi = np.zeros((sos.shape[0], 2, 2), dtype=np.float64) if zi is None else zi
            self.z[kind + "_f"] = freq
        y, self.z[kind] = _sig.sosfilt(sos, x, axis=0, zi=zi)
        return y

    def process(self, data):
        if not HAVE_NUMPY or self.neutral():
            return data
        with self.lock:
            t = dict(self.target)
        x = np.frombuffer(data, dtype=np.int16).astype(np.float64).reshape(-1, 2) / 32768.0
        if self.fresh:
            self.cur = {"hp": float(t["hp"]), "lp": float(t["lp"])}
        hp, lp = self._glide("hp", t["hp"]), self._glide("lp", t["lp"])
        if hp:
            x = self._filter("highpass", hp, x)
        else:
            self.z.pop("highpass", None)
        if t["bass"]:
            x = x + t["bass"] * self._bass(x)
        if lp:
            x = self._filter("lowpass", lp, x)
        else:
            self.z.pop("lowpass", None)
        wet = self.wet + (t["rev"] - self.wet) * 0.1
        if wet < 1e-3 and t["rev"] == 0:
            wet, self.rev_hist = 0.0, None
        if wet > 0:
            x = x + self._reverb(x, self.wet, wet)
        self.wet = wet
        # pan com potência constante, normalizado para pan 0 = ganho 1 nos dois lados
        a = (max(-1.0, min(1.0, t["pan"])) + 1) * math.pi / 4
        tl, tr = t["g"] * math.cos(a) * math.sqrt(2), t["g"] * math.sin(a) * math.sqrt(2)
        # aproxima suavemente do alvo (troca de modo vira um fade, não um degrau)
        k = 0.12
        if self.fresh:  # música começando: já no volume certo, sem pico
            self.gl, self.gr = tl, tr
            self.fresh = False
        gl, gr = self.gl + (tl - self.gl) * k, self.gr + (tr - self.gr) * k
        if abs(gl - tl) < 0.002 and abs(gr - tr) < 0.002:
            gl, gr = tl, tr
        n = x.shape[0]
        x[:, 0] *= np.linspace(self.gl, gl, n)
        x[:, 1] *= np.linspace(self.gr, gr, n)
        self.gl, self.gr = gl, gr
        if t.get("dist") and max(gl, gr, self.gl, self.gr) > 0.9:
            # "estouro realista": caixa do carro no talo, a lata batendo (acima de 0,7 a onda achata)
            self.lim = 1.0
            ax = np.abs(x)
            over = ax > 0.7
            if over.any():
                x[over] = np.sign(x[over]) * (0.7 + 0.3 * np.tanh((ax[over] - 0.7) / 0.3))
        elif self.lim < 0.999 or np.abs(x).max() > self.CEIL:
            x = self._limit(x)  # som limpo: abaixa só nos picos
        np.clip(x, -1.0, 1.0, out=x)
        return (x * 32767.0).astype(np.int16).tobytes()

    def _reverb(self, x, w0, w1):
        """Eco de ambiente fechado: 4 filtros pente (Schroeder) sobre o sinal abafado; L e R com
        atrasos diferentes para abrir o som. Processa em pedaços menores que o atraso (vetorizado)."""
        n = x.shape[0]
        src = self._filter("bandpass", 0, x).mean(axis=1) if HAVE_SCIPY else x.mean(axis=1)
        if self.rev_hist is None:
            self.rev_hist = [np.zeros(D) for D in self.REV_DELAYS]
        outs = []
        for ci, D in enumerate(self.REV_DELAYS):
            y = np.concatenate([self.rev_hist[ci], np.zeros(n)])
            for s0 in range(0, n, D):
                L = min(D, n - s0)
                y[D + s0:D + s0 + L] = src[s0:s0 + L] + self.REV_FB * y[s0:s0 + L]
            self.rev_hist[ci] = y[-D:].copy()
            outs.append(y[D:])
        ramp = np.linspace(w0, w1, n) * (1.0 - self.REV_FB) * 2.5
        return np.stack([(outs[0] + outs[2]) * ramp, (outs[1] + outs[3]) * ramp], axis=1)

    def _bass(self, x):
        if not HAVE_SCIPY:
            return 0.0
        key = ("lowpass", 160)
        sos = self.sos.get(key)
        if sos is None:
            sos = self.sos[key] = _sig.butter(2, 160, btype="lowpass", fs=RATE, output="sos")
        zi = self.z.get("bass")
        if zi is None:
            zi = np.zeros((sos.shape[0], 2, 2))
        y, self.z["bass"] = _sig.sosfilt(sos, x, axis=0, zi=zi)
        return y


class Stream:
    """Toca uma URL: ffmpeg decodifica para PCM e o waveOut toca. Roda na sua própria thread."""

    def __init__(self, ffmpeg, url, headers, start, volume, paused, on_end, fx=None, device=None):
        self.ffmpeg, self.url, self.headers = ffmpeg, url, headers or {}
        self.start = max(0.0, float(start))
        self.volume, self.paused = volume, paused
        self.hold = False  # pausa da cena (rádio do jogo ligado, outro personagem longe)
        self.device = device
        self.fx = fx or Fx()
        self.on_end = on_end
        self.stop_flag = threading.Event()
        self.wave = None
        self.proc = None
        self.lock = threading.Lock()
        self.started_audio = False
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    # -- controle (chamado de outra thread)
    def position(self):
        with self.lock:
            if self.wave is None:
                return self.start
            return self.start + self.wave.position_bytes() / BYTES_PER_SEC

    def set_volume(self, vol):
        with self.lock:
            self.volume = vol
            if self.wave:
                self.wave.set_volume(vol)

    def set_paused(self, p):
        with self.lock:
            self.paused = p
            self._apply_pause()

    def set_hold(self, h):
        with self.lock:
            if self.hold != h:
                self.hold = h
                self._apply_pause()

    def _apply_pause(self):
        if self.wave:
            (self.wave.pause if (self.paused or self.hold) else self.wave.resume)()

    def alive(self):
        return self.thread.is_alive()

    def stop(self):
        self.stop_flag.set()

    # -- thread
    def _run(self):
        reason = "end"
        try:
            hdr = "".join(f"{k}: {v}\r\n" for k, v in self.headers.items())
            cmd = [self.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error"]
            if self.url.startswith("http"):
                cmd += ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5"]
                if hdr:
                    cmd += ["-headers", hdr]
            if self.start > 0.5:
                cmd += ["-ss", f"{self.start:.2f}"]
            cmd += ["-i", self.url, "-vn", "-f", "s16le", "-ac", str(CHANNELS), "-ar", str(RATE), "pipe:1"]
            self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                         stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
            chunks: queue.Queue = queue.Queue(maxsize=60)
            chunk = BYTES_PER_SEC // 20  # blocos de 50 ms: o efeito de cena responde rápido

            def reader():
                buf = b""
                try:
                    while not self.stop_flag.is_set():
                        data = self.proc.stdout.read(chunk)
                        if not data:
                            break
                        buf += data
                        cut = len(buf) - (len(buf) % 4)
                        if cut:
                            while not self.stop_flag.is_set():
                                try:
                                    chunks.put(buf[:cut], timeout=0.2)
                                    break
                                except queue.Full:
                                    continue
                            buf = buf[cut:]
                finally:
                    chunks.put(None)

            threading.Thread(target=reader, daemon=True).start()

            with self.lock:
                self.wave = WaveOut(nbuf=8, bufsize=chunk, device=self.device)  # ~0,4 s na fila do waveOut
                self.wave.set_volume(self.volume)
                if self.paused or self.hold:
                    self.wave.pause()
            eof = False
            while not self.stop_flag.is_set():
                i = self.wave.free_index()
                if i is not None and not eof:
                    try:
                        data = chunks.get(timeout=0.05)
                    except queue.Empty:
                        continue
                    if data is None:
                        eof = True
                    else:
                        try:
                            data = self.fx.process(data)
                        except Exception as e:
                            log.debug("efeito: %s", e)
                        with self.lock:
                            self.wave.write(i, data)
                        self.started_audio = True
                    continue
                if eof and self.wave.all_done():
                    break
                time.sleep(0.02)
            if self.stop_flag.is_set():
                reason = "stopped"
            else:
                rc = self.proc.poll()
                if rc is None:
                    try:
                        rc = self.proc.wait(2)
                    except Exception:
                        rc = None
                if rc not in (0, None):
                    err = (self.proc.stderr.read() or b"").decode("utf-8", "replace").strip()[-300:]
                    log.warning("ffmpeg saiu com %s: %s", rc, err)
                    reason = "error"
        except Exception as e:
            log.exception("stream: %s", e)
            reason = "error"
        finally:
            pos = self.position()
            with self.lock:
                if self.wave:
                    self.wave.close()
                    self.wave = None
                self.start = pos
            if self.proc and self.proc.poll() is None:
                try:
                    self.proc.kill()
                except Exception:
                    pass
            if reason != "stopped":
                self.on_end(self, reason, pos)


# ---------------------------------------------------------------------------------------------
# Busca / resolução (yt-dlp)
# ---------------------------------------------------------------------------------------------
YT_ID = re.compile(r"(?:youtube\.com/(?:watch\?(?:.*&)?v=|shorts/|embed/|live/)|youtu\.be/|music\.youtube\.com/watch\?(?:.*&)?v=)([A-Za-z0-9_-]{11})")
SPOTIFY = re.compile(r"(?:spotify\.com/(?:intl-[a-z]+/)?(playlist|track|album)/|spotify:(playlist|track|album):)([A-Za-z0-9]+)", re.I)


def fmt_track(src, ref, title, author="", dur=0, thumb=""):
    return {"k": f"{src}:{ref}", "src": src, "ref": ref, "title": (title or "Música").strip(),
            "author": (author or "").strip(), "dur": int(dur or 0), "thumb": thumb or ""}


def yt_thumb(vid):
    return f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg"


class Media:
    def __init__(self):
        import yt_dlp  # noqa: F401  (falha cedo se não estiver instalado)
        self.yt_dlp = yt_dlp
        self.js = {"node": {}} if shutil.which("node") else None
        self.cache = {}  # k -> (expira, info)
        self.lock = threading.Lock()

    def _ydl(self, **extra):
        o = {"quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": True,
             "socket_timeout": 15, "http_headers": {"User-Agent": UA}}
        if self.js:
            o["js_runtimes"] = self.js
        o.update(extra)
        return self.yt_dlp.YoutubeDL(o)

    def _entry_to_track(self, e, default_src="yt"):
        url = e.get("url") or e.get("webpage_url") or ""
        ie = (e.get("ie_key") or e.get("extractor_key") or "").lower()
        thumb = e.get("thumbnail") or ""
        if not thumb and e.get("thumbnails"):
            thumb = e["thumbnails"][-1].get("url", "")
        if "soundcloud" in ie or "soundcloud.com" in url:
            return fmt_track("sc", e.get("webpage_url") or url, e.get("title"),
                             e.get("uploader") or e.get("channel"), e.get("duration"), thumb)
        vid = e.get("id") if default_src == "yt" and len(str(e.get("id") or "")) == 11 else None
        if vid:
            return fmt_track("yt", vid, e.get("title"), e.get("channel") or e.get("uploader"),
                             e.get("duration"), yt_thumb(vid))
        return fmt_track("url", url, e.get("title"), e.get("uploader"), e.get("duration"), thumb)

    def search(self, q):
        """Mesma ordem do mod original: Spotify -> playlist YT -> link YT -> busca (YouTube, depois SoundCloud)."""
        q = q.strip()
        m = SPOTIFY.search(q)
        if m:
            return self.spotify(m.group(1) or m.group(2), m.group(3))
        if ("list=" in q and ("youtube.com" in q or "youtu.be" in q)):
            try:
                return self.yt_playlist(q)
            except Exception as e:
                log.warning("playlist yt: %s", e)
        m = YT_ID.search(q)
        if m or re.fullmatch(r"[A-Za-z0-9_-]{11}", q) and not q.isalpha():
            vid = m.group(1) if m else q
            try:
                with self._ydl(extract_flat=True) as y:
                    i = y.extract_info(f"https://www.youtube.com/watch?v={vid}", download=False, process=False)
                return {"kind": "search", "title": "Link do YouTube",
                        "items": [fmt_track("yt", vid, i.get("title"), i.get("channel") or i.get("uploader"),
                                            i.get("duration"), yt_thumb(vid))]}
            except Exception:
                return {"kind": "search", "title": "Link do YouTube",
                        "items": [fmt_track("yt", vid, f"YouTube ({vid})", "YouTube", 0, yt_thumb(vid))]}
        if re.match(r"https?://(www\.|m\.)?soundcloud\.com/", q):
            with self._ydl(extract_flat="in_playlist") as y:
                i = y.extract_info(q, download=False)
            ents = i.get("entries") if i.get("_type") == "playlist" else [i]
            return {"kind": "playlist" if len(ents or []) > 1 else "search", "title": i.get("title") or "SoundCloud",
                    "items": [self._entry_to_track(e, "sc") for e in ents or [] if e]}
        items = []
        try:
            with self._ydl(extract_flat="in_playlist") as y:
                r = y.extract_info(f"ytsearch20:{q}", download=False)
            items = [self._entry_to_track(e) for e in r.get("entries") or [] if e and e.get("id")]
            # ignora transmissões ao vivo/sem duração muito longas na busca
            items = [t for t in items if t["dur"] == 0 or t["dur"] < 3 * 3600]
        except Exception as e:
            log.warning("busca YouTube falhou: %s", e)
        if not items:
            with self._ydl(extract_flat="in_playlist") as y:
                r = y.extract_info(f"scsearch15:{q}", download=False)
            items = [self._entry_to_track(e, "sc") for e in r.get("entries") or [] if e]
        return {"kind": "search", "title": q, "items": items}

    def yt_playlist(self, url):
        with self._ydl(extract_flat="in_playlist", noplaylist=False, playlistend=200) as y:
            i = y.extract_info(url, download=False)
        ents = [e for e in i.get("entries") or [] if e and e.get("id")]
        return {"kind": "playlist", "title": i.get("title") or "Playlist do YouTube",
                "items": [self._entry_to_track(e) for e in ents]}

    def spotify(self, typ, sid):
        req = urllib.request.Request(f"https://open.spotify.com/embed/{typ}/{sid}", headers={"User-Agent": UA})
        html = urllib.request.urlopen(req, timeout=15).read().decode("utf-8", "replace")
        m = re.search(r'<script id="__NEXT_DATA__" type="application/json">([\s\S]*?)</script>', html)
        if not m:
            raise RuntimeError("não consegui ler o link do Spotify")
        ent = json.loads(m.group(1))["props"]["pageProps"]["state"]["data"]["entity"]
        title = ent.get("name") or ent.get("title") or "Spotify"
        cover = ""
        try:
            cover = ent["visualIdentity"]["image"][0]["url"]
        except Exception:
            pass
        raw = (ent.get("trackList") or []) if typ in ("playlist", "album") else [ent]
        items = []
        for t in raw:
            name = t.get("title") or t.get("name") or "Música"
            artist = t.get("subtitle") or ", ".join(a.get("name", "") for a in t.get("artists") or []) or ""
            items.append(fmt_track("q", f"{name} {artist}".strip(), name, artist,
                                   int((t.get("duration") or 0) / 1000), cover))
        return {"kind": "playlist", "title": f"Spotify: {title}", "items": items}

    def resolve(self, track):
        """Devolve (url_do_audio, headers, faixa_atualizada). Cache de 2 h."""
        k = track["k"]
        with self.lock:
            hit = self.cache.get(k)
            if hit and hit[0] > time.time():
                return hit[1]
        src, ref = track["src"], track["ref"]
        target = {"yt": f"https://www.youtube.com/watch?v={ref}", "q": f"ytsearch1:{ref}"}.get(src, ref)
        with self._ydl(format="bestaudio/best") as y:
            i = y.extract_info(target, download=False)
        if i.get("_type") == "playlist" or "entries" in i:
            ents = [e for e in i.get("entries") or [] if e]
            if not ents:
                raise RuntimeError("nada encontrado para esta música")
            i = ents[0]
        upd = dict(track)
        if not upd.get("dur") and i.get("duration"):
            upd["dur"] = int(i["duration"])
        if src == "q":  # busca do Spotify: guarda capa do vídeo se não houver
            upd["thumb"] = upd.get("thumb") or (yt_thumb(i["id"]) if i.get("id") else "")
        if not upd.get("thumb"):
            upd["thumb"] = i.get("thumbnail") or ""
        res = (i["url"], i.get("http_headers") or {}, upd)
        with self.lock:
            self.cache[k] = (time.time() + 7200, res)
        return res


# ---------------------------------------------------------------------------------------------
# Área de transferência (Ctrl+V na busca)
# ---------------------------------------------------------------------------------------------
def clipboard_text(limit=300):
    """Texto copiado no Windows, em uma linha só e cortado em `limit`. '' se não houver texto."""
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    u32.OpenClipboard.argtypes = [wintypes.HWND]
    u32.GetClipboardData.argtypes = [wintypes.UINT]
    u32.GetClipboardData.restype = ctypes.c_void_p
    k32.GlobalLock.argtypes = k32.GlobalUnlock.argtypes = k32.GlobalSize.argtypes = [ctypes.c_void_p]
    k32.GlobalLock.restype = ctypes.c_void_p
    k32.GlobalSize.restype = ctypes.c_size_t
    for _ in range(8):  # outro programa pode estar usando neste instante
        if u32.OpenClipboard(None):
            break
        time.sleep(0.02)
    else:
        return ""
    try:
        h = u32.GetClipboardData(13)  # CF_UNICODETEXT
        p = k32.GlobalLock(h) if h else None
        if not p:
            return ""
        try:
            raw = ctypes.string_at(p, min(k32.GlobalSize(h), 8192))
        finally:
            k32.GlobalUnlock(h)
    finally:
        u32.CloseClipboard()
    text = raw[:len(raw) // 2 * 2].decode("utf-16-le", "replace").split("\0", 1)[0]
    return " ".join(text.split())[:limit]


# ---------------------------------------------------------------------------------------------
# Daemon
# ---------------------------------------------------------------------------------------------
class Daemon:
    def __init__(self, data_dir, ffmpeg):
        self.dir = data_dir
        self.p = {n: os.path.join(data_dir, f"{n}.json") for n in
                  ("state", "cmd", "library", "search", "art", "session", "paste")}
        self.paste_clear = 0.0  # quando apagar o texto colado de paste.json
        if os.path.exists(self.p["paste"]):
            write_json(self.p["paste"], {})
        self.ffmpeg = ffmpeg
        self.media = Media()
        self.lock = threading.RLock()
        self.prof_dir = os.path.join(data_dir, "perfis")
        ses = read_json(self.p["session"], {}) or {}
        self.profile = ses.get("profile")  # personagem dono da biblioteca/sessão atuais
        self._apply_profile(read_json(self.p["library"], {}) or {}, ses)
        self.last_id = int(ses.get("ack", 0))
        old = read_json(self.p["cmd"], {}) or {}
        for c in old.get("cmds", []):  # ignora comandos antigos que sobraram de outra sessão
            self.last_id = max(self.last_id, int(c.get("id", 0)))
        self.stream: Stream | None = None
        self.status = "idle" if self.qi < 0 else "paused"
        self.world_path = os.path.normpath(os.path.join(data_dir, "..", "..", "scripts", ".data", "tocai_keys.json"))
        self.world_mtime = 0
        self.world_since = time.time()  # só vale o que o jogo escrever depois disto
        self.world_bye = False
        # cena 3D / atalhos (tocai_som.luau) e widget (tocai_np.luau)
        self.scripts_dir = os.path.normpath(os.path.join(data_dir, "..", "..", "scripts"))
        self.som_path = os.path.join(self.scripts_dir, ".data", "tocai_som.json")
        self.som_mtime = 0
        self.scene = None
        som = read_json(self.som_path, {}) or {}
        self.key_seq = int((som.get("k") or {}).get("seq", 0))  # atalhos antigos não valem
        # F5/F6/F7 só valem depois que o jogador deu play pelo app nesta sessão (não começa música do nada)
        self.app_played = False
        self.hb_t = (som.get("hb") or {}).get("t")  # sinal de vida do jogo: o que já estava no arquivo não conta
        self.bg = {}  # perfil -> Stream do outro personagem que continua tocando
        self.som_cfg_path = os.path.join(data_dir, "som.json")
        self.som_cfg = dict(SOM_DEFAULT, realismo=REALISM[0])
        self.som_cfg.update({k: v for k, v in (read_json(self.som_cfg_path, {}) or {}).items() if k in SOM_DEFAULT})
        # realismo, eco e intensidade do 3D não são mais opções do app: sempre ativos
        self.som_cfg.update(realismo=True, eco=True, i3d=100)
        self.realism = bool(self.som_cfg["realismo"])
        # fones de ouvido: cada personagem tem o seu (perfil -> bool)
        self.fones_por = {k: bool(v) for k, v in ((read_json(self.som_cfg_path, {}) or {}).get("fones_por") or {}).items()}
        self.bt_off_seq = 0
        self.bt_on_seq = 0
        self.bt_on = None  # pareado com um carro? (para o bipe)
        self.bt_heard = None  # último estado anunciado pelo aviso sonoro
        self.bt_pend = None   # (estado, desde, personagem) esperando firmar
        self.out_dev = None          # None = padrão do Windows (WAVE_MAPPER)
        self.dev_cfg = DEVICE_CFG[0]  # "" = igual ao jogo
        self.out_dev_name = "padrão do Windows"
        self.np_sig = None
        self.art_file = ""
        self.msg = ""
        self.paused = True
        self.load_token = 0
        self.search_rev = int((read_json(self.p["search"], {}) or {}).get("rev", 0))
        self.art_rev = 0
        self.art_for = None
        self.state_dirty = True
        self.order = []  # ordem aleatória quando shuffle está ligado
        self.cmd_mtime = 0
        write_json(self.p["library"], self.lib)  # sempre normalizado para o celular
        write_json(self.p["art"], {"rev": 0, "k": None, "data": None})
        self.write_state()

    # -------- estado
    @property
    def track(self):
        return self.queue[self.qi] if 0 <= self.qi < len(self.queue) else None

    def pos(self):
        if self.stream:
            return round(self.stream.position(), 1)
        return round(self.resume_pos, 1)

    def write_state(self):
        t = self.track
        st = {"v": 1, "ver": VERSION, "ts": int(time.time() * 1000), "ack": self.last_id,
              "status": self.status, "msg": self.msg, "track": t, "pos": self.pos(),
              "dur": (t or {}).get("dur", 0), "vol": self.vol, "shuffle": self.shuffle,
              "repeat": self.repeat, "qi": self.qi, "queue": self.queue[:300],
              "libRev": self.lib["rev"], "searchRev": self.search_rev, "artRev": self.art_rev,
              "som": dict(self.som_cfg, fones=self.fones(), bt=bool(self.bt_on), m=(self.scene or {}).get("m", ""),
                          blk=bool((self.scene or {}).get("blk")),
                          saida=self.out_dev_name)}
        write_json(self.p["state"], st)
        self.state_dirty = False
        self.write_np()

    def save_session(self):
        ses = {"queue": self.queue[:300], "qi": self.qi, "vol": self.vol, "shuffle": self.shuffle,
               "repeat": self.repeat, "pos": self.pos(), "ack": self.last_id, "profile": self.profile}
        write_json(self.p["session"], ses)
        if self.profile:
            os.makedirs(self.prof_dir, exist_ok=True)
            write_json(self._prof_path(self.profile, "session"), ses)

    def save_lib(self):
        self.lib["rev"] += 1
        write_json(self.p["library"], self.lib)
        if self.profile:
            os.makedirs(self.prof_dir, exist_ok=True)
            write_json(self._prof_path(self.profile, "library"), self.lib)
        self.state_dirty = True

    # -------- perfis por personagem (cada um com biblioteca, fila e posição próprias)
    def _apply_profile(self, lib, ses):
        self.lib = {"rev": int(lib.get("rev", 0)), "favorites": lib.get("favorites", []),
                    "playlists": lib.get("playlists", []), "history": lib.get("history", [])}
        self.queue = ses.get("queue", [])
        self.qi = ses.get("qi", -1)
        self.vol = int(ses.get("vol", 70))
        self.shuffle = bool(ses.get("shuffle", False))
        self.repeat = ses.get("repeat", "off")
        self.resume_pos = float(ses.get("pos", 0))

    def _prof_path(self, pid, kind):
        return os.path.join(self.prof_dir, f"{pid}.{kind}.json")

    def switch_profile(self, pid):
        with self.lock:
            if pid == self.profile:
                return
            if self.profile is None:
                # primeira vez que o personagem aparece: a biblioteca atual passa a ser dele
                self.profile = pid
                log.info("perfil do personagem %s criado com a biblioteca atual", pid)
                self.save_lib(); self.save_session()
                return
            log.info("troca de personagem: %s -> %s", self.profile, pid)
            keep = self.stream if (self.stream and self.stream.alive() and not self.paused) else None
            if keep:
                # a música do personagem anterior continua tocando de onde ele está (som 3D)
                self.stream = None
                self.resume_pos = keep.position()
                self.bg[self.profile] = keep
            else:
                self._stop_stream()
            self.save_session()
            os.makedirs(self.prof_dir, exist_ok=True)
            write_json(self._prof_path(self.profile, "library"), self.lib)
            old_rev = self.lib["rev"]
            self.profile = pid
            lib = read_json(self._prof_path(pid, "library"), {}) or {}
            ses = read_json(self._prof_path(pid, "session"), {}) or {}
            self._apply_profile(lib, ses)
            self.lib["rev"] = max(self.lib["rev"], old_rev) + 1  # o celular relê a biblioteca
            self.load_token += 1
            self.status = "idle" if self.qi < 0 else "paused"
            self.paused = True
            self.msg = ""
            self.order = []
            self.art_for = None
            self.art_rev += 1
            write_json(self.p["art"], {"rev": self.art_rev, "k": None, "data": None})
            self.np_sig = None
            back = self.bg.pop(pid, None)
            if back and back.alive() and self.track:
                # este personagem tinha deixado a música tocando: ela volta a ser a do celular
                self.stream = back
                back.set_hold(False)
                self.paused = False
                self.status = "playing"
                self.resume_pos = back.position()
            elif back:
                back.stop()
            self.save_lib(); self.save_session()
            self.state_dirty = True
            self.apply_scene()
            if self.stream is None:
                self.prewarm([self.track])
            else:
                threading.Thread(target=self._update_art, args=(self.track,), daemon=True).start()

    def prewarm(self, tracks):
        """Resolve o áudio em segundo plano (cache de 2 h) para o play começar mais rápido."""
        tracks = [t for t in tracks if t and t.get("k")]
        if not tracks:
            return

        def run():
            for t in tracks:
                try:
                    self.media.resolve(t)
                except Exception:
                    pass
        threading.Thread(target=run, daemon=True).start()

    # -------- cena 3D (tocai_som.luau)
    # Níveis relativos: o carro (Bluetooth) é a referência 1.0 = o volume que você escolheu no app.
    PHONE_REF = 3.0     # metros: até aqui o celular soa "na sua mão" (câmera atrás do personagem)
    CAR_REF = 2.5       # metros: fora do carro, até aqui soa como estar ao lado da porta

    @staticmethod
    def _fade(d, start, end):
        return 1.0 if d <= start else max(0.0, (end - d) / (end - start))

    def _dist(self, g_far):
        """Intensidade do 3D: 0 = sem queda com a distância, 100 = queda completa."""
        k = self.som_cfg["i3d"] / 100.0
        return 1.0 + (g_far - 1.0) * k

    def phone_src(self, d, pan, beh, in_vehicle=False):
        """Um celular tocando a d metros de quem ouve (a câmera). O seu e o do outro personagem são
        o mesmo tipo de fonte: lado a lado, soam igual."""
        k = self.som_cfg["i3d"] / 100.0
        g = self.som_cfg["cel"] / 100.0 * self._dist(min(1.0, self.PHONE_REF / max(d, self.PHONE_REF))) * self._fade(d, 38, 45)
        p = {"g": g, "pan": pan * 0.6 * k, "hp": 350, "lp": 7000 - beh * 2500 * k}
        if in_vehicle:  # celular dentro de um carro fechado
            p.update(g=g * 0.55, lp=1600)
        return p

    def car_src(self, d, pan, beh, op=0.0):
        """As caixas de um carro tocando, ouvidas de fora: fechado = abafado pela lataria;
        porta/vidro aberto ou capota abaixada = mais claro, mais alto e chega mais longe."""
        # Como o rádio dos carros do jogo: com vidro aberto o som é alto e se ouve de longe (~50 m);
        # fechado, a lataria abafa e segura o volume.
        k = self.som_cfg["i3d"] / 100.0
        op = max(0.0, min(1.0, float(op or 0)))
        far = self._fade(d, 38 + 27 * op, 50 + 30 * op)
        g = self._dist(min(1.0, (self.CAR_REF / max(d, self.CAR_REF)) ** (0.8 - 0.35 * op))) * far
        # ao lado da porta aberta = o mesmo volume de dentro do carro (o volume que você escolheu)
        g = min(2.0 + 0.6 * op, g * (2.3 + 0.9 * op)) * self.som_cfg["carro"] / 100.0
        closed = 4500 - min(d, 40) / 40 * 3000 - beh * 300 * k  # de perto (ao lado da porta) dá para ouvir bem
        lp = closed + (12000 - closed) * op
        return {"g": g, "pan": pan * k, "lp": lp, "bass": 0.45 - 0.1 * op, "dist": self._estouro()}

    # Dentro do carro (e de fones) a música tem que ficar alta por cima do motor/vento do jogo, também
    # em terceira pessoa, onde o jogo soa mais alto que na primeira: ganho acima de 1 com limitador.
    CAR_BOOST = 2.0
    CAR_BOOST_3P = 1.3    # a mais em terceira pessoa

    def car_in(self, a=None):
        g = self.som_cfg["carro"] / 100.0 * self.CAR_BOOST
        if a is not None and not a.get("fp"):
            g *= self.CAR_BOOST_3P
        return {"g": g, "bass": 0.35, "dist": self._estouro()}

    def _estouro(self):
        return 1 if self.som_cfg.get("estouro", True) else 0

    def _env(self, p, a, m):
        """Ambiente: debaixo d'água, lugar fechado (eco), alguém falando (abaixa)."""
        if not p:
            return p
        if a.get("w"):
            p.update(lp=350, hp=0, bass=0.0, rev=0.0, g=p.get("g", 1.0) * 0.35)
        elif a.get("i") and self.som_cfg["eco"] and m not in ("car", "incar"):
            p["rev"] = 0.22
        if a.get("s"):
            p["g"] = p.get("g", 1.0) * 0.3
        return p

    def fones(self, pid=None):
        return bool(self.fones_por.get(pid or self.profile or "", False))

    def scene_fx(self, a):
        """Parâmetros do efeito para a música do personagem atual. Devolve (params, hold)."""
        m = a.get("m", "foot")
        if m == "fone":
            # fones de ouvido: no volume do carro, limpo, sem 3D; só abaixa quando alguém fala
            p = {"g": self.som_cfg["carro"] / 100.0 * self.CAR_BOOST}
            if a.get("s") and self.realism:
                p["g"] *= 0.45
            return p, False
        if m in ("yield", "busy"):
            return {}, True  # rádio do jogo ou carro tocando a música do outro: a sua espera
        if not self.realism:
            return {}, False
        d = max(0.0, float(a.get("d") or 0)); pan = float(a.get("p") or 0); beh = float(a.get("b") or 0)
        if m == "car":
            p = self.car_in(a)
        elif m == "out":
            p = self.car_src(d, pan, beh, a.get("op", 0))
        else:
            p = self.phone_src(d, pan, beh)
        return self._env(p, a, m), False

    def other_fx(self, a, o):
        """A música do outro personagem, de onde ela está tocando (celular dele ou carro pareado)."""
        om = o.get("m", "foot")
        d = max(0.0, float(o["d"] if o.get("d") is not None else 99)); pan = float(o.get("p") or 0); beh = float(o.get("b") or 0)
        if om == "mute" or (d > 52 and om != "incar"):
            return {"g": 0.0}, True
        if not self.realism:
            return {"g": 0.0}, True  # sem realismo não há som "do mundo": só a sua música
        if om == "fone":
            # o outro está de fones: a música dele continua, só vaza baixinho de bem perto
            g = 0.06 * self._fade(d, 0.8, 2.5) * self.som_cfg["carro"] / 100.0
            return {"g": g, "pan": pan * 0.5, "hp": 900, "lp": 5000}, False
        if om == "incar":
            p = self.car_in(a)
        elif om == "out":
            p = self.car_src(d, pan, beh, o.get("op", 0))
        else:
            p = self.phone_src(d, pan, beh, in_vehicle=bool(o.get("v")))
        if a.get("m") in ("car", "yield", "busy") and om != "incar":
            p.update(lp=min(p.get("lp") or 20000, 1500), g=p["g"] * 0.5)  # você está dentro de um carro
        return self._env(p, a, om), False

    def game_paused(self):
        hb = getattr(self, "hb_seen", 0)
        stalled = hb and time.time() - hb > 1.6  # o jogo parou de rodar os scripts (menu/carregamento)
        return bool(stalled or getattr(self, "hb_pz", False) or (self.scene or {}).get("pz"))

    def apply_scene(self):
        a = self.scene or {}
        gp = self.game_paused()
        if gp != getattr(self, "_gp", False):
            self._gp = gp
            log.info("jogo %s", "pausado: música espera" if gp else "voltou")
        mode = (a.get("m"), (a.get("o") or {}).get("m"))
        if mode != getattr(self, "_scene_mode", None):
            self._scene_mode = mode
            o = a.get("o")
            log.info("cena: %s%s", a.get("m", "-"), f" (outro personagem: {o.get('m')})" if o else "")
        o = a.get("o") or {}
        me = f"{int(a['c']) & 0xFFFFFFFF:08x}" if a.get("c") else None
        oc = f"{int(o['c']) & 0xFFFFFFFF:08x}" if o.get("c") else None

        def fx_for(pid, current):
            # Na troca de personagem o jogo e o player não mudam no mesmo instante: cada música
            # recebe o efeito do personagem dono dela, então a do anterior continua soando igual.
            if not a:
                return ({}, False) if current else ({"g": 0.0}, True)
            if pid is None or me is None or pid == me:
                return self.scene_fx(a) if (current or pid == me) else ({"g": 0.0}, True)
            if oc == pid:
                return self.other_fx(a, o)
            return ({"g": 0.0}, True)

        if self.stream:
            params, hold = fx_for(self.profile, True)
            self.stream.fx.set(**params)
            self.stream.set_hold(hold or gp)
        for pid, st in list(self.bg.items()):
            if not st.alive():
                del self.bg[pid]
                self.np_sig = None
                continue
            params, hold = fx_for(pid, False)
            st.fx.set(**params)
            st.set_hold(hold or gp)

    def set_som(self, key, v):
        if key not in SOM_DEFAULT or key in ("realismo", "eco", "i3d"):
            return
        if key == "fones":
            pid = self.profile or ""
            self.fones_por[pid] = bool(v)
            cfg = dict(self.som_cfg, fones_por=self.fones_por)
            write_json(self.som_cfg_path, cfg)
            log.info("fones de ouvido (%s): %s", pid or "-", "sim" if v else "não")
            self.np_sig = None
            self.state_dirty = True
            self.apply_scene()
            return
        d = SOM_DEFAULT[key]
        if isinstance(d, bool):
            v = bool(v)
        else:
            v = max(0, min(100, int(v)))
        self.som_cfg[key] = v
        self.realism = bool(self.som_cfg["realismo"])
        write_json(self.som_cfg_path, dict(self.som_cfg, fones_por=self.fones_por))
        log.info("ajuste de som: %s = %s", key, v)
        self.np_sig = None
        self.apply_scene()

    def poll_som(self):
        try:
            mt = os.stat(self.som_path).st_mtime
        except OSError:
            return
        if mt == self.som_mtime:
            return
        self.som_mtime = mt
        som = read_json(self.som_path)
        if not som:
            return
        hb = som.get("hb")
        if isinstance(hb, dict):
            if hb.get("t") != getattr(self, "hb_t", None):
                self.hb_t, self.hb_seen = hb.get("t"), time.time()
            pz = bool(hb.get("pz"))
            if pz != getattr(self, "hb_pz", False):
                self.hb_pz = pz
                with self.lock:
                    self.apply_scene()
        k = som.get("k") or {}
        if int(k.get("seq", 0)) > self.key_seq:
            self.key_seq = int(k.get("seq", 0))
            op = k.get("op")
            # F5/F6/F7 só mexem em música que está tocando (e já foi iniciada pelo app nesta sessão).
            # Pausada ou parada, só o app volta a tocar: essas teclas também abrem menus de outros mods.
            if op in ("prev", "next", "toggle", "resume") and (not self.app_played or self.status not in ("playing", "loading")):
                log.info("atalho %s ignorado: %s", op, "música pausada" if self.app_played else "ainda não tocou nada pelo app")
            elif op in ("prev", "next", "toggle", "resume", "pause"):
                log.info("atalho %s", op)
                self.handle({"op": "pause" if op == "toggle" else op})
                self.state_dirty = True
        a = som.get("a")
        if isinstance(a, dict) and a != self.scene:
            bt = bool(a.get("bt"))
            same_char = (self.scene or {}).get("c") == a.get("c")
            if not same_char:
                # trocou de personagem: o estado do novo vira a referência, sem aviso
                # (cada personagem só ouve o aviso do próprio celular, depois da troca)
                self.bt_heard, self.bt_pend = bt, None
            elif self.bt_on is not None and bt != self.bt_on:
                # o aviso só toca quando o estado firmar (ver bt_tick): com Jason e Lucia no
                # mesmo carro o pareamento oscila por um instante e tocava duas vezes
                self.bt_pend = (bt, time.time(), a.get("c"))
            if self.bt_on != bt or (self.scene or {}).get("m") != a.get("m") or (self.scene or {}).get("blk") != a.get("blk"):
                self.state_dirty = True
            self.bt_on = bt
            self.scene = a
            with self.lock:
                self.apply_scene()

    BT_SETTLE = 1.2   # s que o Bluetooth precisa ficar no mesmo estado para o aviso tocar

    def bt_tick(self):
        """Toca "conectado/desconectado" uma vez só, para o personagem que você está jogando,
        quando o estado ficar estável e for diferente do último aviso."""
        p = getattr(self, "bt_pend", None)
        if not p:
            return
        bt, since, ch = p
        if (self.scene or {}).get("c") != ch:
            self.bt_pend = None  # trocou de personagem no meio: nada a avisar
            return
        if bool((self.scene or {}).get("bt")) != bt:
            self.bt_pend = None  # voltou ao que era: oscilação, sem aviso
            return
        now = time.time()
        if now - since < self.BT_SETTLE:
            return
        self.bt_pend = None
        if self.bt_heard == bt:
            return  # já avisado (ex.: desconectou e reconectou rápido)
        self.bt_heard = bt
        log.info("Bluetooth: %s", "conectado ao carro" if bt else "desconectado")
        if self.realism:
            self.chime(up=bt)

    def chime(self, up=True):
        """Aviso do rádio do carro: bipe + voz "Bluetooth connected/disconnected" (daemon/sons/*.wav),
        no mesmo dispositivo da música. Sem os arquivos: duas notas sintetizadas."""
        dev, vol = self.out_dev, self.vol
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sons",
                            "bt_conectado.wav" if up else "bt_desconectado.wav")

        def run():
            try:
                pcm = None
                try:
                    import wave
                    with wave.open(path) as w:
                        if w.getframerate() == RATE and w.getnchannels() == CHANNELS and w.getsampwidth() == 2:
                            pcm = w.readframes(w.getnframes())
                except Exception as e:
                    log.debug("som do Bluetooth: %s", e)
                if pcm is None:
                    if not HAVE_NUMPY:
                        return
                    notes = (880.0, 1318.5) if up else (1318.5, 880.0)
                    n = int(RATE * 0.11)
                    env = np.minimum(1.0, np.minimum(np.arange(n) / 300.0, (n - np.arange(n)) / 1500.0))
                    parts = [np.sin(2 * np.pi * f * np.arange(n) / RATE) * env * 0.22 for f in notes]
                    mono = np.concatenate([parts[0], np.zeros(int(RATE * 0.03)), parts[1]])
                    pcm = (np.repeat(mono[:, None], 2, axis=1) * 32767).astype(np.int16).tobytes()
                w = WaveOut(nbuf=1, bufsize=len(pcm), device=dev)
                w.set_volume(vol)
                w.write(0, pcm)
                t0 = time.time()
                while not w.all_done() and time.time() - t0 < 5:
                    time.sleep(0.02)
                w.close()
            except Exception as e:
                log.debug("chime: %s", e)
        threading.Thread(target=run, daemon=True).start()

    def check_device(self):
        """Toca no mesmo dispositivo de áudio que o jogo (fone/headset ou caixa)."""
        want = self.dev_cfg
        if want in ("padrao", "padrão", "default"):
            dev, why = None, "padrão do Windows"
        elif want:
            dev = find_wave_device_by_name(want)
            why = "config.json"
        else:
            dev = game_wave_device()
            why = "igual ao jogo"
            if dev is None:
                return  # jogo ainda sem som: mantém o que está
        if dev == self.out_dev:
            return
        self.out_dev = dev
        self.out_dev_name = wave_device_name(dev)
        self.state_dirty = True
        log.info("saída de áudio: %s (%s)", self.out_dev_name, why)
        with self.lock:
            if self.stream and self.track and self.stream.device != dev:
                self.play_index(self.qi, start=self.stream.position(), paused=self.paused)

    def stop_bg(self):
        for pid, st in list(self.bg.items()):
            pos = st.position()
            st.stop()
            ses = read_json(self._prof_path(pid, "session"), {}) or {}
            if ses:
                ses["pos"] = round(pos, 1)
                write_json(self._prof_path(pid, "session"), ses)
        self.bg.clear()

    # -------- widget (tocai_np.luau: o VISE recarrega o script quando o arquivo muda)
    def write_np(self):
        if not os.path.isdir(self.scripts_dir):
            return
        t = self.track or {}
        playing = self.status == "playing"
        bg = ",".join(sorted(pid for pid, st in self.bg.items() if st.alive() and not st.paused))
        fb = ",".join(sorted(pid for pid in self.bg if self.fones(pid)))
        auto = bool(self.som_cfg.get("auto", True))
        sig = (t.get("k"), playing, self.status, self.art_file, bg, self.bt_off_seq, self.bt_on_seq, self.fones(), fb, auto, self.app_played)
        if sig == self.np_sig:
            return
        self.np_sig = sig
        self._np_seq = getattr(self, "_np_seq", 0) + 1
        np_ = {"seq": self._np_seq, "title": t.get("title", ""), "author": t.get("author", ""),
               "playing": playing, "status": self.status, "art": self.art_file,
               "bg": bg, "bt_off": self.bt_off_seq, "bt_on": self.bt_on_seq, "fones": self.fones(), "fb": fb, "auto": auto, "armed": self.app_played}
        fields = ", ".join(f"{k} = {lua_value(v)}" for k, v in np_.items())
        src = ("-- Gerado pelo tocai_daemon.py: o que está tocando agora (lido pelo widget do tocai_som.luau).\n"
               f"local NP = {{ {fields} }}\n"
               "local sent = false\n"
               "vise.events.on(\"tocai.np_req\", function() vise.events.emit(\"tocai.np\", NP) end)\n"
               "vise.on_tick(function()\n\tif sent then return end\n\tsent = true\n\tvise.events.emit(\"tocai.np\", NP)\nend)\n")
        try:
            path = os.path.join(self.scripts_dir, "tocai_np.luau")
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                f.write(src)
            os.replace(tmp, path)
        except OSError as e:
            log.debug("np: %s", e)

    def save_art_file(self, raw):
        """Capa para o widget (o VISE desenha png/jpg). Nome novo a cada música (o VISE guarda em cache)."""
        if not os.path.isdir(self.scripts_dir) or not raw:
            return ""
        ext = "png" if raw[:4] == b"\x89PNG" else "jpg" if raw[:3] == b"\xff\xd8\xff" else None
        if not ext:
            return ""
        d = os.path.join(self.scripts_dir, "tocai_media")
        os.makedirs(d, exist_ok=True)
        self._art_n = (getattr(self, "_art_n", 0) + 1) % 6
        name = f"art_{self._art_n}.{ext}"
        try:
            for old in glob.glob(os.path.join(d, f"art_{self._art_n}.*")):
                os.remove(old)
            with open(os.path.join(d, name), "wb") as f:
                f.write(raw)
        except OSError:
            return ""
        return "tocai_media/" + name

    def poll_world(self):
        """Lê o que o script do jogo (tocai_keys.luau) publicou: personagem e jogo fechando."""
        try:
            mt = os.stat(self.world_path).st_mtime
        except OSError:
            return
        if mt == self.world_mtime:
            return
        self.world_mtime = mt
        w = (read_json(self.world_path, {}) or {}).get("world") or {}
        if w.get("bye") and mt >= self.world_since - 1:  # um "bye" antigo (sessão anterior) não vale
            log.info("o jogo avisou que está fechando")
            self.world_bye = True
            return
        ch = w.get("char")
        if isinstance(ch, (int, float)) and ch:
            self.switch_profile(f"{int(ch) & 0xFFFFFFFF:08x}")

    # -------- reprodução
    def _stop_stream(self):
        if self.stream:
            self.resume_pos = self.stream.position()
            self.stream.stop()
            self.stream = None

    def play_index(self, i, start=0.0, paused=False):
        with self.lock:
            if not (0 <= i < len(self.queue)):
                return
            self._stop_stream()
            self.qi = i
            self.resume_pos = start
            self.paused = paused
            self.status = "loading"
            self.msg = ""
            self.load_token += 1
            token = self.load_token
            track = self.queue[i]
            self.state_dirty = True
        threading.Thread(target=self._load, args=(token, track, start, paused), daemon=True).start()

    def _load(self, token, track, start, paused):
        try:
            url, headers, upd = self.media.resolve(track)
        except Exception as e:
            log.warning("resolver %s: %s", track.get("title"), e)
            with self.lock:
                if token != self.load_token:
                    return
                self.status, self.msg = "error", "Não foi possível tocar esta música"
                self.state_dirty = True
            time.sleep(1.5)
            with self.lock:
                if token == self.load_token and self.qi < len(self.queue) - 1:
                    self.play_index(self.qi + 1)
            return
        with self.lock:
            if token != self.load_token:
                return
            if 0 <= self.qi < len(self.queue) and self.queue[self.qi]["k"] == track["k"]:
                self.queue[self.qi] = upd
            self.stream = Stream(self.ffmpeg, url, headers, start, self.vol, paused, self._on_end, device=self.out_dev)
            self.apply_scene()
            self.status = "paused" if paused else "playing"
            self._add_history(upd)
            self.state_dirty = True
            self.save_session()
        self._update_art(upd)
        self._preload_next()

    def _preload_next(self):
        n = self._next_index(auto=True)
        if n is not None and n != self.qi:
            t = self.queue[n]
            threading.Thread(target=lambda: self._safe_resolve(t), daemon=True).start()

    def _safe_resolve(self, t):
        try:
            self.media.resolve(t)
        except Exception:
            pass

    def _on_end(self, stream, reason, pos):
        with self.lock:
            if stream is not self.stream:
                return
            self.stream = None
            self.resume_pos = pos
            t = self.track
            dur = (t or {}).get("dur", 0)
            if reason == "error" and dur and pos < dur - 8:
                # conexão caiu (ex.: pausado muito tempo): retoma do mesmo ponto
                log.info("stream caiu em %.0fs, retomando", pos)
                self.media.cache.pop(t["k"], None)
                self.play_index(self.qi, start=pos, paused=self.paused)
                return
            if self.repeat == "one":
                self.play_index(self.qi)
                return
            n = self._next_index(auto=True)
            if n is None:
                self.status, self.resume_pos, self.paused = "paused", 0.0, True
                self.state_dirty = True
                return
            self.play_index(n)

    def _next_index(self, auto=False):
        if not self.queue:
            return None
        if self.shuffle and len(self.queue) > 1:
            if not self.order or set(self.order) != set(range(len(self.queue))):
                self._reshuffle()
            try:
                p = self.order.index(self.qi)
            except ValueError:
                p = -1
            if p + 1 < len(self.order):
                return self.order[p + 1]
            if self.repeat == "all":
                self._reshuffle()
                return self.order[0]
            return None
        if self.qi + 1 < len(self.queue):
            return self.qi + 1
        return 0 if self.repeat == "all" else None

    def _reshuffle(self):
        rest = [i for i in range(len(self.queue)) if i != self.qi]
        random.shuffle(rest)
        self.order = ([self.qi] if 0 <= self.qi < len(self.queue) else []) + rest

    def _prev_index(self):
        if self.shuffle and self.order:
            try:
                p = self.order.index(self.qi)
                return self.order[p - 1] if p > 0 else None
            except ValueError:
                pass
        return self.qi - 1 if self.qi > 0 else (len(self.queue) - 1 if self.repeat == "all" else None)

    def _add_history(self, t):
        h = [x for x in self.lib["history"] if x.get("k") != t["k"]]
        h.insert(0, dict(t, at=int(time.time())))
        self.lib["history"] = h[:60]
        self.save_lib()

    def _update_art(self, t):
        k = t["k"]
        if self.art_for == k:
            return
        data = None
        art_file = ""
        url = t.get("thumb") or (yt_thumb(t["ref"]) if t.get("src") == "yt" else "")
        if url and url.startswith("http"):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": UA})
                raw = urllib.request.urlopen(req, timeout=8).read(600_000)
                mime = "image/png" if raw[:4] == b"\x89PNG" else "image/webp" if raw[8:12] == b"WEBP" else "image/jpeg"
                data = f"data:{mime};base64," + base64.b64encode(raw).decode()
                art_file = self.save_art_file(raw)
            except Exception as e:
                log.debug("capa: %s", e)
        with self.lock:
            if self.track and self.track["k"] == k:
                self.art_file = art_file
                self.art_for = k
                self.art_rev += 1
                write_json(self.p["art"], {"rev": self.art_rev, "k": k, "data": data})
                self.state_dirty = True

    # -------- comandos
    def poll_commands(self):
        try:
            mt = os.stat(self.p["cmd"]).st_mtime_ns
        except FileNotFoundError:
            return
        if mt == self.cmd_mtime:
            return
        data = read_json(self.p["cmd"])
        if data is None:
            return  # sendo escrito; tenta de novo
        self.cmd_mtime = mt
        for c in sorted(data.get("cmds", []), key=lambda c: int(c.get("id", 0))):
            cid = int(c.get("id", 0))
            if cid <= self.last_id:
                continue
            self.last_id = cid
            try:
                self.handle(c)
            except Exception as e:
                log.exception("comando %s: %s", c.get("op"), e)
            if not self.app_played and c.get("op") in ("play", "playShuffled", "toggle", "resume", "next", "prev", "jump") \
                    and self.track and not self.paused:
                self.app_played = True
                log.info("tocou pelo app: atalhos F5/F6/F7 liberados")
                self.np_sig = None
                self.write_np()
            self.state_dirty = True

    def handle(self, c):
        op = c.get("op")
        log.info("cmd %s", op)
        with self.lock:
            if op == "play":  # {tracks:[...], index}
                tracks = [t for t in c.get("tracks", []) if t.get("k")]
                if not tracks:
                    return
                self.queue = tracks[:300]
                self.order = []
                i = max(0, min(int(c.get("index", 0)), len(self.queue) - 1))
                if self.shuffle:
                    self.qi = i
                    self._reshuffle()
                self.play_index(i)
            elif op == "playShuffled":
                tracks = [t for t in c.get("tracks", []) if t.get("k")][:300]
                if not tracks:
                    return
                self.shuffle = True
                self.queue = tracks
                self.qi = random.randrange(len(tracks))
                self._reshuffle()
                self.play_index(self.qi)
            elif op == "somCfg":
                self.set_som(c.get("key"), c.get("v"))
                self.state_dirty = True
            elif op == "btOn":
                self.bt_on_seq += 1
                log.info("app: conectar ao carro de novo")
                self.np_sig = None
                self.write_np()
            elif op == "btOff":
                self.bt_off_seq += 1
                log.info("app: desconectar o Bluetooth do carro")
                self.write_np()
            elif op == "toggle":
                self.set_paused(not self.paused)
            elif op == "pause":
                self.set_paused(True)
            elif op == "resume":
                self.set_paused(False)
            elif op == "next":
                n = self._next_index()
                if n is None and self.queue:
                    n = 0
                if n is not None:
                    self.play_index(n)
            elif op == "prev":
                if self.pos() > 4 or self._prev_index() is None:
                    self.seek(0)
                else:
                    self.play_index(self._prev_index())
            elif op == "seek":
                self.seek(float(c.get("pos", 0)))
            elif op == "seekRel":
                self.seek(self.pos() + float(c.get("delta", 0)))
            elif op == "volume":
                self.vol = max(0, min(100, int(c.get("v", self.vol))))
                if self.stream:
                    self.stream.set_volume(self.vol)
                self.save_session()
            elif op == "shuffle":
                self.shuffle = not self.shuffle
                self.order = []
            elif op == "repeat":
                self.repeat = {"off": "all", "all": "one", "one": "off"}.get(self.repeat, "off")
            elif op == "jump":
                self.play_index(int(c.get("i", 0)))
            elif op == "enqueue":  # {track, next:bool}
                t = c.get("track")
                if not t:
                    return
                if not self.queue:
                    self.queue, self.qi = [t], 0
                    self.play_index(0)
                    return
                at = self.qi + 1 if c.get("next") else len(self.queue)
                self.queue.insert(at, t)
                self.order = []
            elif op == "dequeue":
                i = int(c.get("i", -1))
                if 0 <= i < len(self.queue) and i != self.qi:
                    self.queue.pop(i)
                    if i < self.qi:
                        self.qi -= 1
                    self.order = []
            elif op == "clearQueue":
                cur = self.track
                self.queue = [cur] if cur else []
                self.qi = 0 if cur else -1
                self.order = []
            elif op == "stop":
                self.load_token += 1
                self._stop_stream()
                self.paused, self.status = True, "paused" if self.track else "idle"
            elif op == "fav":
                t = c.get("track")
                if not t:
                    return
                favs = self.lib["favorites"]
                if any(x["k"] == t["k"] for x in favs):
                    self.lib["favorites"] = [x for x in favs if x["k"] != t["k"]]
                else:
                    favs.insert(0, t)
                self.save_lib()
            elif op == "plCreate":
                name = (c.get("name") or "").strip()[:40] or f"Playlist {len(self.lib['playlists']) + 1}"
                pl = {"id": f"pl{int(time.time() * 1000)}", "name": name, "tracks": []}
                if c.get("track"):
                    pl["tracks"].append(c["track"])
                self.lib["playlists"].append(pl)
                self.save_lib()
            elif op == "plAdd":
                pl = self._pl(c.get("pid"))
                t = c.get("track")
                if pl is not None and t and not any(x["k"] == t["k"] for x in pl["tracks"]):
                    pl["tracks"].append(t)
                    self.save_lib()
            elif op == "plRemove":
                pl = self._pl(c.get("pid"))
                if pl is not None:
                    pl["tracks"] = [x for x in pl["tracks"] if x["k"] != c.get("k")]
                    self.save_lib()
            elif op == "plRename":
                pl = self._pl(c.get("pid"))
                if pl is not None and (c.get("name") or "").strip():
                    pl["name"] = c["name"].strip()[:40]
                    self.save_lib()
            elif op == "plDelete":
                self.lib["playlists"] = [p for p in self.lib["playlists"] if p["id"] != c.get("pid")]
                self.save_lib()
            elif op == "histClear":
                self.lib["history"] = []
                self.save_lib()
            elif op == "search":
                q = (c.get("q") or "").strip()
                if q:
                    self.start_search(q)
            elif op == "paste":  # Ctrl+V na busca: só lê a área de transferência quando a página pede
                write_json(self.p["paste"], {"id": c.get("id"), "text": clipboard_text()})
                self.paste_clear = time.time() + 4
            elif op == "resync":
                self.state_dirty = True

    def _pl(self, pid):
        return next((p for p in self.lib["playlists"] if p["id"] == pid), None)

    def set_paused(self, p):
        if not self.track:
            return
        self.paused = p
        if self.stream:
            self.stream.set_paused(p)
            self.status = "paused" if p else "playing"
        elif not p and self.status != "loading":
            self.play_index(self.qi, start=self.resume_pos)
        self.save_session()

    def seek(self, pos):
        t = self.track
        if not t:
            return
        dur = t.get("dur") or 0
        pos = max(0.0, min(pos, dur - 1 if dur else pos))
        if self.stream or self.status == "loading":
            self.play_index(self.qi, start=pos, paused=self.paused)
        else:
            self.resume_pos = pos

    def start_search(self, q):
        self.search_rev += 1
        rev = self.search_rev
        write_json(self.p["search"], {"rev": rev, "q": q, "status": "loading", "items": []})

        def run():
            try:
                r = self.media.search(q)
                out = {"rev": rev, "q": q, "status": "ok", **r}
            except Exception as e:
                log.warning("busca '%s': %s", q, e)
                out = {"rev": rev, "q": q, "status": "error", "msg": "Falha na busca. Verifique a internet.", "items": []}
            with self.lock:
                if rev == self.search_rev:
                    self.search_rev += 1  # nova revisão: o celular relê search.json
                    out["rev"] = self.search_rev
                    write_json(self.p["search"], out)
                    self.state_dirty = True
            self.prewarm((out.get("items") or [])[:2])

        threading.Thread(target=run, daemon=True).start()
        self.state_dirty = True

    # -------- laço principal
    def run(self, keep=None):
        """Laço principal. keep() é consultado a cada ~0,5 s; quando devolve False a música para."""
        log.info("Tocaí daemon %s rodando, dados em %s", VERSION, self.dir)
        last_state = 0.0
        last_save = time.time()
        last_keep = 0.0
        last_dev = 0.0
        self.world_since, self.world_bye = time.time(), False
        self.prewarm([self.track])
        while True:
            self.poll_commands()
            self.poll_world()
            self.poll_som()
            self.bt_tick()
            if self.paste_clear and time.time() > self.paste_clear:
                self.paste_clear = 0.0
                write_json(self.p["paste"], {})  # não deixa o texto copiado guardado em disco
            if self.game_paused() != getattr(self, "_gp", False):
                with self.lock:
                    self.apply_scene()
            if self.world_bye:
                break
            now = time.time()
            playing = self.status == "playing"
            if self.state_dirty or now - last_state > (0.5 if playing else 2.0):
                with self.lock:
                    self.write_state()
                last_state = now
            if now - last_save > 15:
                with self.lock:
                    self.save_session()
                last_save = now
            if now - last_dev > 4:
                last_dev = now
                try:
                    self.check_device()
                except Exception as e:
                    log.debug("dispositivo: %s", e)
            if keep and now - last_keep > 0.5:
                last_keep = now
                if not keep():
                    break
            time.sleep(0.08)
        with self.lock:
            self.save_session()
            self.load_token += 1
            self._stop_stream()
            self.stop_bg()
            self.status = "idle"
            self.write_state()


class GameWatch:
    """Sabe se o GTA VI está aberto. O launcher (vodka-launcher.exe) NÃO conta: ele fica aberto
    depois que o jogo fecha."""
    def __init__(self, grace=3.0, never_seen_limit=None):
        self.grace, self.never_seen_limit = grace, never_seen_limit
        self.seen = False
        self.started = self.last_alive = time.time()

    def alive(self):
        now = time.time()
        if game_running():
            self.seen, self.last_alive = True, now
            return True
        if not self.seen:
            return self.never_seen_limit is None or now - self.started < self.never_seen_limit
        if now - self.last_alive > self.grace:
            log.info("jogo fechado - parando a música")
            return False
        return True


# ---------------------------------------------------------------------------------------------
# Dispositivo de saída: o mesmo em que o jogo está tocando (WASAPI via COM, só ctypes)
# ---------------------------------------------------------------------------------------------
ole32 = ctypes.WinDLL("ole32", use_last_error=True)
HRESULT = ctypes.c_long


class GUID(ctypes.Structure):
    _fields_ = [("d1", ctypes.c_uint32), ("d2", ctypes.c_uint16), ("d3", ctypes.c_uint16), ("d4", ctypes.c_ubyte * 8)]


def _guid(text):
    g = GUID()
    ole32.CLSIDFromString(ctypes.c_wchar_p("{" + text + "}"), ctypes.byref(g))
    return g


CLSID_MMDeviceEnumerator = _guid("BCDE0395-E52F-467C-8E3D-C4579291692E")
IID_IMMDeviceEnumerator = _guid("A95664D2-9614-4F35-A746-DE8DB63617E6")
IID_IAudioSessionManager2 = _guid("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F")
IID_IAudioSessionControl2 = _guid("BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D")
CLSCTX_ALL = 0x17
_com_ready = threading.local()


def _vcall(obj, index, *args, argtypes=()):
    """Chama o método número `index` da vtable de um objeto COM."""
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    fn = ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, *argtypes)(vtbl[index])
    return fn(obj, *args)


def _release(obj):
    if obj:
        _vcall(obj, 2)


def game_pids():
    k = kernel32
    k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    snap = k.CreateToolhelp32Snapshot(0x2, 0)
    pids = set()
    if not snap or snap == wintypes.HANDLE(-1).value:
        return pids
    try:
        e = PROCESSENTRY32W()
        e.dwSize = ctypes.sizeof(e)
        ok = k.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            if e.szExeFile.lower() in GAME_EXES:
                pids.add(e.th32ProcessID)
            ok = k.Process32NextW(snap, ctypes.byref(e))
    finally:
        k.CloseHandle(snap)
    return pids


def endpoint_of_pids(pids):
    """Id do dispositivo (endpoint WASAPI) onde algum destes processos tem uma sessão de áudio.
    Sessão ativa (tocando agora) tem prioridade sobre sessão parada."""
    if not pids:
        return None
    if not getattr(_com_ready, "ok", False):
        ole32.CoInitializeEx(None, 0)
        _com_ready.ok = True
    P = ctypes.c_void_p
    enum, coll = P(), P()
    best = None
    if ole32.CoCreateInstance(ctypes.byref(CLSID_MMDeviceEnumerator), None, CLSCTX_ALL,
                              ctypes.byref(IID_IMMDeviceEnumerator), ctypes.byref(enum)) != 0:
        return None
    try:
        if _vcall(enum, 3, 0, 1, ctypes.byref(coll), argtypes=(ctypes.c_int, ctypes.c_uint, ctypes.POINTER(P))) != 0:
            return None
        n = ctypes.c_uint()
        _vcall(coll, 3, ctypes.byref(n), argtypes=(ctypes.POINTER(ctypes.c_uint),))
        for i in range(n.value):
            dev, mgr, senum = P(), P(), P()
            try:
                if _vcall(coll, 4, i, ctypes.byref(dev), argtypes=(ctypes.c_uint, ctypes.POINTER(P))) != 0:
                    continue
                pid_str = ctypes.c_wchar_p()
                _vcall(dev, 5, ctypes.byref(pid_str), argtypes=(ctypes.POINTER(ctypes.c_wchar_p),))
                dev_id = pid_str.value
                ole32.CoTaskMemFree(pid_str)
                if _vcall(dev, 3, ctypes.byref(IID_IAudioSessionManager2), CLSCTX_ALL, None, ctypes.byref(mgr),
                          argtypes=(ctypes.POINTER(GUID), ctypes.c_uint, ctypes.c_void_p, ctypes.POINTER(P))) != 0:
                    continue
                if _vcall(mgr, 5, ctypes.byref(senum), argtypes=(ctypes.POINTER(P),)) != 0:
                    continue
                cnt = ctypes.c_int()
                _vcall(senum, 3, ctypes.byref(cnt), argtypes=(ctypes.POINTER(ctypes.c_int),))
                for j in range(cnt.value):
                    ctl, ctl2 = P(), P()
                    try:
                        if _vcall(senum, 4, j, ctypes.byref(ctl), argtypes=(ctypes.c_int, ctypes.POINTER(P))) != 0:
                            continue
                        if _vcall(ctl, 0, ctypes.byref(IID_IAudioSessionControl2), ctypes.byref(ctl2),
                                  argtypes=(ctypes.POINTER(GUID), ctypes.POINTER(P))) != 0:
                            continue
                        pid = wintypes.DWORD()
                        _vcall(ctl2, 14, ctypes.byref(pid), argtypes=(ctypes.POINTER(wintypes.DWORD),))
                        if pid.value in pids:
                            state = ctypes.c_int()
                            _vcall(ctl2, 3, ctypes.byref(state), argtypes=(ctypes.POINTER(ctypes.c_int),))
                            if state.value == 1:  # tocando agora
                                return dev_id
                            best = best or dev_id
                    finally:
                        _release(ctl2); _release(ctl)
            finally:
                _release(senum); _release(mgr); _release(dev)
    finally:
        _release(coll); _release(enum)
    return best


class WAVEOUTCAPSW(ctypes.Structure):
    _fields_ = [("wMid", ctypes.c_uint16), ("wPid", ctypes.c_uint16), ("vDriverVersion", ctypes.c_uint32),
                ("szPname", ctypes.c_wchar * 32), ("dwFormats", ctypes.c_uint32), ("wChannels", ctypes.c_uint16),
                ("wReserved1", ctypes.c_uint16), ("dwSupport", ctypes.c_uint32)]


DRV_QUERYFUNCTIONINSTANCEID, DRV_QUERYFUNCTIONINSTANCEIDSIZE = 0x0811, 0x0812


def wave_devices():
    """[(índice waveOut, nome, endpoint id)]."""
    out = []
    winmm.waveOutMessage.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
    for i in range(winmm.waveOutGetNumDevs()):
        caps = WAVEOUTCAPSW()
        if winmm.waveOutGetDevCapsW(i, ctypes.byref(caps), ctypes.sizeof(caps)) != 0:
            continue
        size = wintypes.DWORD()
        eid = ""
        if winmm.waveOutMessage(ctypes.c_void_p(i), DRV_QUERYFUNCTIONINSTANCEIDSIZE, ctypes.byref(size), None) == 0 and size.value:
            buf = ctypes.create_unicode_buffer(size.value // 2 + 1)
            if winmm.waveOutMessage(ctypes.c_void_p(i), DRV_QUERYFUNCTIONINSTANCEID, buf, ctypes.c_void_p(size.value)) == 0:
                eid = buf.value
        out.append((i, caps.szPname, eid))
    return out


def wave_device_for_endpoint(eid):
    if not eid:
        return None
    for i, _name, e in wave_devices():
        if e and e.lower() == eid.lower():
            return i
    return None


def game_wave_device():
    return wave_device_for_endpoint(endpoint_of_pids(game_pids()))


def find_wave_device_by_name(part):
    for i, name, _e in wave_devices():
        if part.lower() in name.lower():
            return i
    return None


def wave_device_name(dev):
    if dev is None:
        return "padrão do Windows"
    for i, name, _e in wave_devices():
        if i == dev:
            return name
    return f"dispositivo {dev}"


def lua_value(v):
    """Valor Python -> literal Luau seguro (strings com escapes decimais, nada é interpretado)."""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    safe = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 .,-_()[]!?&:/+#")
    out = []
    for ch in str(v)[:200]:
        if ch in safe:
            out.append(ch)
        else:
            out.extend(f"\\{b:03d}" for b in ch.encode("utf-8"))
    return '"' + "".join(out) + '"'


REALISM = [True]
DEVICE_CFG = [""]
# Ajustes de som feitos no app (som.json na pasta de dados)
SOM_DEFAULT = {"realismo": True, "cel": 50, "carro": 100, "i3d": 100, "eco": True, "fones": False, "auto": True, "estouro": True}

GAME_EXES = {"vodka.exe", "game_scarlett_master.exe"}


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]


def running_exes():
    """Nomes dos processos abertos (minúsculos), sem abrir janela de console."""
    k = kernel32
    k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    snap = k.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snap or snap == wintypes.HANDLE(-1).value:
        raise OSError("snapshot")
    names = set()
    try:
        e = PROCESSENTRY32W()
        e.dwSize = ctypes.sizeof(e)
        ok = k.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            names.add(e.szExeFile.lower())
            ok = k.Process32NextW(snap, ctypes.byref(e))
    finally:
        k.CloseHandle(snap)
    return names


def game_running():
    try:
        return bool(running_exes() & GAME_EXES)
    except Exception:
        return True


def find_ffmpeg(cfg):
    here = os.path.dirname(os.path.abspath(__file__))
    cands = [cfg.get("ffmpeg"), os.path.join(here, "ffmpeg.exe"), shutil.which("ffmpeg")]
    la = os.environ.get("LOCALAPPDATA", "")
    cands += sorted(glob.glob(os.path.join(la, "Microsoft", "WinGet", "Packages", "*FFmpeg*", "*", "bin", "ffmpeg.exe")), reverse=True)
    cands += [os.path.join(la, "Microsoft", "WinGet", "Links", "ffmpeg.exe"), r"C:\ffmpeg\bin\ffmpeg.exe"]
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return None


def single_instance():
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    h = kernel32.CreateMutexW(None, False, os.environ.get("TOCAI_MUTEX", "Local\\TocaiPhoneKitDaemon"))
    return h, ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    ap.add_argument("--watch-game", action="store_true", help="encerra sozinho quando o jogo fecha")
    ap.add_argument("--auto", action="store_true", help="espera o jogo abrir e para a música quando ele fecha (sempre ligado)")
    ap.add_argument("--verbose", action="store_true")
    a = ap.parse_args()
    os.makedirs(a.data, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(os.path.join(a.data, "daemon.log"), maxBytes=512_000,
                                                   backupCount=1, encoding="utf-8")
    handlers = [handler]
    if sys.stdout and not sys.executable.lower().endswith("pythonw.exe"):
        handlers.append(logging.StreamHandler(sys.stdout))
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(message)s")
    _mutex, first = single_instance()
    if not first:
        log.info("outro Tocaí daemon já está rodando - saindo")
        return
    cfg = read_json(os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json"), {}) or {}
    ffmpeg = find_ffmpeg(cfg)
    if not ffmpeg:
        log.error("ffmpeg não encontrado. Instale com: winget install Gyan.FFmpeg  (ou coloque ffmpeg.exe na pasta daemon)")
        write_json(os.path.join(a.data, "state.json"), {"v": 1, "ts": int(time.time() * 1000), "status": "error",
                                                        "msg": "ffmpeg não encontrado no PC", "queue": [], "qi": -1})
        return
    log.info("ffmpeg: %s", ffmpeg)
    REALISM[0] = cfg.get("realismo", True) is not False
    DEVICE_CFG[0] = str(cfg.get("saida_audio", "") or "").strip().lower()
    log.info("som realista: %s (numpy %s, scipy %s)", "ligado" if REALISM[0] else "desligado", HAVE_NUMPY, HAVE_SCIPY)
    try:
        if a.auto:
            run_auto(a.data, ffmpeg)
        else:
            d = make_daemon(a.data, ffmpeg)
            if d:
                d.run(keep=GameWatch(grace=5, never_seen_limit=900).alive if a.watch_game else None)
    except KeyboardInterrupt:
        pass


def make_daemon(data, ffmpeg):
    try:
        return Daemon(data, ffmpeg)
    except ImportError:
        log.error("yt-dlp não instalado: rode  py -m pip install -U yt-dlp")
        write_json(os.path.join(data, "state.json"), {"v": 1, "ts": int(time.time() * 1000), "status": "error",
                                                      "msg": "yt-dlp não instalado no Python", "queue": [], "qi": -1})
        return None


def run_auto(data, ffmpeg):
    """Modo automático: dorme até o GTA VI abrir, toca enquanto ele está aberto e para a música
    ~1 s depois que ele fecha (na hora, se o script do jogo avisar). Volta a esperar a próxima vez que o jogo abrir."""
    log.info("modo automático: esperando o jogo abrir (%s)", ", ".join(sorted(GAME_EXES)))
    d = None
    while True:
        if not game_running():
            time.sleep(3)
            continue
        log.info("jogo aberto - player ligado")
        if d is None:
            d = make_daemon(data, ffmpeg)
            if d is None:
                return
        d.run(keep=GameWatch(grace=1.0).alive)
        while game_running():  # o jogo avisou que fechou mas o processo ainda está saindo
            time.sleep(1)
        log.info("aguardando o jogo abrir de novo")


if __name__ == "__main__":
    main()
