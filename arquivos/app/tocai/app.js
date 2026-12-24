// Tocaí — app do celular (phone-kit). Não toca áudio aqui: o daemon local toca em background.
// Conversa com ele por arquivos declarados no app.json (file.read / file.write do phone-kit):
//   cmd.json (escrita)  state.json / library.json / search.json / art.json (leitura)
(() => {
  'use strict';
  const $ = (id) => document.getElementById(id);

  // ---------------------------------------------------------------- transporte
  const inPhone = !!(window.phone && window.chrome && window.chrome.webview);
  const io = inPhone
    ? {
        read: (n) => window.phone.call('file.read', n),
        write: (n, t) => window.phone.call('file.write', n, t),
      }
    : {
        // modo de teste no navegador (tools/dev_server.py serve /__file/<nome>)
        read: (n) => fetch('/__file/' + n, { cache: 'no-store' }).then((r) => (r.ok ? r.text() : null)),
        write: (n, t) => fetch('/__file/' + n, { method: 'PUT', body: t }).then(() => true),
      };
  const log = (m) => { try { inPhone ? window.phone.log('[tocai] ' + m) : console.log(m); } catch (_) {} };

  async function readJSON(name) {
    try {
      const t = await io.read(name);
      return t ? JSON.parse(t) : null;
    } catch (e) {
      return null;
    }
  }

  // fila de comandos: cada um tem id crescente; o daemon confirma com state.ack
  let pending = [];
  let lastId = 0;
  let writing = false, again = false;
  function send(op, args = {}) {
    const id = Math.max(Date.now(), lastId + 1);
    lastId = id;
    pending.push(Object.assign({ id, op }, args));
    flush();
    return id;
  }
  async function flush() {
    if (writing) { again = true; return; }
    writing = true;
    try {
      pending = pending.filter((c) => c.id > (S.ack || 0)).slice(-25);
      await io.write('cmd', JSON.stringify({ cmds: pending }));
    } catch (e) {
      log('cmd write: ' + e.message);
    }
    writing = false;
    if (again) { again = false; flush(); }
  }

  // ---------------------------------------------------------------- estado
  let S = { status: 'idle', queue: [], qi: -1, vol: 70, pos: 0, dur: 0, ack: 0 };
  let LIB = { rev: -1, favorites: [], playlists: [], history: [] };
  let SR = { rev: -1, status: 'idle', items: [] };
  let ART = { rev: -1, k: null, data: null };
  let stateAt = 0;      // quando o state chegou (relógio da página)
  let lastSeen = 0;     // ts do último state novo
  let connected = null;
  let view = 'home', libTab = 'fav', openPl = null, prevView = 'home';
  let seekHold = 0, volHold = 0;

  const fmt = (s) => {
    s = Math.max(0, Math.floor(s || 0));
    const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), x = String(s % 60).padStart(2, '0');
    return h ? `${h}:${String(m).padStart(2, '0')}:${x}` : `${m}:${x}`;
  };
  const esc = (t) => String(t == null ? '' : t).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const thumbOf = (t) => (t && (t.thumb || (t.src === 'yt' ? `https://i.ytimg.com/vi/${t.ref}/mqdefault.jpg` : ''))) || '';
  const hue = (s) => { let h = 0; for (const c of String(s || '')) h = (h * 31 + c.charCodeAt(0)) | 0; return Math.abs(h) % 5; };
  const isFav = (k) => LIB.favorites.some((t) => t.k === k);
  const cur = () => (S.qi >= 0 && S.queue[S.qi]) || S.track || null;
  const playingNow = () => S.status === 'playing';
  const livePos = () => {
    let p = S.pos || 0;
    if (playingNow()) p += (Date.now() - stateAt) / 1000;
    return S.dur ? Math.min(p, S.dur) : p;
  };
  // faixa enxuta para mandar ao daemon (capa do YouTube é derivada do id)
  const slim = (t) => {
    const o = { k: t.k, src: t.src, ref: t.ref, title: t.title, author: t.author || '', dur: t.dur || 0 };
    if (t.src !== 'yt' && t.thumb) o.thumb = t.thumb;
    return o;
  };
  function playList(list, index) {
    let start = 0, arr = list;
    if (list.length > 150) { start = Math.max(0, index - 20); arr = list.slice(start, start + 150); }
    send('play', { tracks: arr.map(slim), index: index - start });
    toast('Tocando: ' + (list[index] && list[index].title));
  }

  // ---------------------------------------------------------------- helpers de UI
  function artHTML(t, cls = 'art') {
    const src = thumbOf(t);
    const ph = `<span class="ph c${hue(t && (t.author || t.title))}">${esc(((t && t.title) || '♪').trim()[0] || '♪')}</span>`;
    return `<span class="${cls}">${ph}${src ? `<img src="${esc(src)}" alt="" loading="lazy" onerror="this.remove()">` : ''}</span>`;
  }
  function rowHTML(t, i, ctx) {
    const playing = cur() && cur().k === t.k && (ctx !== 'queue' || i === S.qi);
    const fav = isFav(t.k) ? '<span class="badge">♥</span>' : '';
    return `<div class="row${playing ? ' playing' : ''}" data-i="${i}">
      <button class="row-main" data-act="play" data-ctx="${ctx}" data-i="${i}">
        ${artHTML(t)}
        <span class="txt"><span class="t1">${esc(t.title)}</span><span class="t2">${fav}${esc(t.author || '')}</span></span>
        ${t.dur ? `<span class="dur">${fmt(t.dur)}</span>` : ''}
      </button>
      <button class="row-more" data-act="more" data-ctx="${ctx}" data-i="${i}" aria-label="Opções">⋯</button>
    </div>`;
  }
  function listFor(ctx) {
    if (ctx === 'search') return SR.items || [];
    if (ctx === 'fav') return LIB.favorites;
    if (ctx === 'hist') return LIB.history;
    if (ctx === 'home') return LIB.history.slice(0, 8);
    if (ctx === 'queue') return S.queue;
    if (ctx === 'pl') { const p = LIB.playlists.find((x) => x.id === openPl); return p ? p.tracks : []; }
    return [];
  }
  let toastTimer = 0;
  function toast(msg) {
    const el = $('toast');
    el.textContent = msg;
    el.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.hidden = true; }, 1800);
  }
  // re-renderiza preservando o foco (pela posição lógica do botão)
  const keyOf = (el) => (el && el.dataset ? [el.dataset.act, el.dataset.ctx, el.dataset.i, el.id, el.dataset.tab, el.dataset.lib, el.dataset.q, el.dataset.pid].join('|') : null);
  function findKey(key) {
    if (!key) return null;
    for (const el of document.querySelectorAll('button,input,[data-focus]')) if (keyOf(el) === key) return el;
    return null;
  }
  function keepFocus(fn) {
    const a = document.activeElement;
    const ka = a && a !== document.body ? keyOf(a) : null;
    const kf = keyOf(document.querySelector('[autofocus]'));
    fn();
    // o elemento focado foi trocado? marca o novo equivalente para o SDK focar nele
    const target = (ka && (document.contains(a) ? null : findKey(ka))) || (!document.querySelector('[autofocus]') && findKey(kf));
    if (target) focusEl(target);
  }


  // ---------------------------------------------------------------- telas
  function show(v) {
    if (v !== 'now' && v !== 'pl' && v !== 'som' && v !== 'apoie') prevView = v;
    view = v;
    for (const s of document.querySelectorAll('.view')) s.hidden = s.id !== 'v-' + v;
    for (const b of document.querySelectorAll('#tabs button')) {
      const t = b.dataset.tab;
      b.classList.toggle('on', t === v || (v === 'pl' && t === 'lib'));
    }
    renderView();
    const sec = $('v-' + v);
    sec.scrollTop = 0;
    const first = v === 'now' ? $('np-play') : v === 'search' ? $('q') : sec.querySelector('button,input');
    if (first) focusEl(first);
  }
  // O SDK guarda o foco por dentro; ele vai para o elemento com [autofocus] sempre que o foco atual
  // some (tela trocada, lista re-renderizada) ou um diálogo abre/fecha. Então só marcamos o alvo.
  function focusEl(el) {
    for (const f of document.querySelectorAll('[autofocus]')) if (f !== el) f.removeAttribute('autofocus');
    if (el) el.setAttribute('autofocus', '');
  }
  const shown = (el) => el && document.contains(el) && el.getClientRects().length > 0 && !el.closest('dialog:not([open])');
  const defaultFocus = () => { const sec = $('v-' + view); return sec && sec.querySelector('button,input'); };
  let opener = null;
  function openDlg(d, first) {
    const a = document.activeElement;
    if (a && !a.closest('dialog')) opener = a;
    focusEl(first || d.querySelector('button,input'));
    d.showModal();
  }
  function closeDlg(d) {
    if (!d.open) return;
    focusEl(shown(opener) ? opener : defaultFocus());
    d.close();
  }

  function renderView() {
    if (view === 'home') renderHome();
    else if (view === 'search') renderSearch();
    else if (view === 'lib') renderLib();
    else if (view === 'pl') renderPl();
    else if (view === 'queue') renderQueue();
    else if (view === 'now') renderNow(true);
    else if (view === 'som') renderSom();
  }

  const CHIPS = ['Funk', 'Trap BR', 'Sertanejo', 'Pagode', 'Matuê', 'Lo-fi', 'Rock', 'Phonk', 'Rap Nacional', 'Eletrônica'];
  function renderHome() {
    const h = new Date().getHours();
    $('greet').textContent = h < 5 ? 'Boa noite' : h < 12 ? 'Bom dia' : h < 18 ? 'Boa tarde' : 'Boa noite';
    const t = cur();
    $('home-now').innerHTML = t
      ? `<button class="card" data-act="opennow">${artHTML(t)}<span class="txt"><span class="label">${playingNow() ? 'Tocando agora' : 'Pausado'}</span><span class="t1">${esc(t.title)}</span><span class="t2">${esc(t.author)}</span></span></button>`
      : '';
    const tiles = [];
    tiles.push(`<button class="tile" data-act="lib" data-q="fav"><span class="art"><span class="ph c0">♥</span></span><span class="t1">Músicas curtidas</span></button>`);
    for (const p of LIB.playlists.slice(0, 5)) {
      tiles.push(`<button class="tile" data-act="openpl" data-pid="${esc(p.id)}">${artHTML(p.tracks[0] || { title: p.name })}<span class="t1">${esc(p.name)}</span></button>`);
    }
    tiles.splice(1, 0, `<button class="tile" data-act="som"><span class="art"><span class="ph c1">🔊</span></span><span class="t1">Som e Bluetooth</span></button>`);
    $('home-tiles').innerHTML = tiles.join('');
    $('home-chips').innerHTML = CHIPS.map((c) => `<button class="chip" data-act="chip" data-q="${esc(c)}">${esc(c)}</button>`).join('');
    const rec = listFor('home');
    $('home-recent-h').hidden = !rec.length;
    $('home-recent').innerHTML = rec.length ? rec.map((x, i) => rowHTML(x, i, 'home')).join('')
      : '<div class="empty">Busque uma música para começar 🎧</div>';
  }

  function renderSearch() {
    const head = $('search-head'), list = $('search-list');
    if (SR.status === 'loading') { head.innerHTML = `<div class="loading">Buscando “${esc(SR.q)}”…</div>`; list.innerHTML = ''; return; }
    if (SR.status === 'error') { head.innerHTML = `<div class="empty">${esc(SR.msg || 'Erro na busca')}</div>`; list.innerHTML = ''; return; }
    const items = SR.items || [];
    if (!items.length) {
      head.innerHTML = SR.q ? '<div class="empty">Nada encontrado.</div>' : '';
      list.innerHTML = '';
      return;
    }
    const isPl = SR.kind === 'playlist';
    head.innerHTML = `<div class="sec-title">${esc(isPl ? SR.title : 'Resultados para “' + SR.q + '”')} · ${items.length}</div>
      <div class="head-actions">
        <button class="pill green" data-act="playall" data-ctx="search">▶ Tocar tudo</button>
        <button class="pill" data-act="shuffleall" data-ctx="search">⇄ Aleatório</button>
        ${isPl ? '<button class="pill" data-act="savepl">＋ Salvar playlist</button>' : ''}
      </div>`;
    list.innerHTML = items.map((x, i) => rowHTML(x, i, 'search')).join('');
  }

  function renderLib() {
    for (const b of document.querySelectorAll('#lib-seg button')) b.classList.toggle('on', b.dataset.lib === libTab);
    const head = $('lib-head'), list = $('lib-list');
    if (libTab === 'pl') {
      head.innerHTML = `<div class="head-actions"><button class="pill green" data-act="newpl">＋ Nova playlist</button></div>`;
      list.innerHTML = LIB.playlists.length
        ? LIB.playlists.map((p) => `<div class="row"><button class="row-main" data-act="openpl" data-pid="${esc(p.id)}">${artHTML(p.tracks[0] || { title: p.name })}<span class="txt"><span class="t1">${esc(p.name)}</span><span class="t2">Playlist · ${p.tracks.length} músicas</span></span></button></div>`).join('')
        : '<div class="empty">Nenhuma playlist ainda.</div>';
      return;
    }
    const items = libTab === 'fav' ? LIB.favorites : LIB.history;
    head.innerHTML = items.length
      ? `<div class="head-actions"><button class="pill green" data-act="playall" data-ctx="${libTab}">▶ Tocar</button><button class="pill" data-act="shuffleall" data-ctx="${libTab}">⇄ Aleatório</button>${libTab === 'hist' ? '<button class="pill danger" data-act="histclear">Limpar</button>' : ''}</div>`
      : '';
    list.innerHTML = items.length ? items.map((x, i) => rowHTML(x, i, libTab)).join('')
      : `<div class="empty">${libTab === 'fav' ? 'Curta músicas com ♡ (ou botão X) para vê-las aqui.' : 'Nada tocado ainda.'}</div>`;
  }

  function renderPl() {
    const p = LIB.playlists.find((x) => x.id === openPl);
    if (!p) { show('lib'); return; }
    $('pl-head').innerHTML = `<div class="pl-head"><span class="pl-cover">${artHTML(p.tracks[0] || { title: p.name }, 'art')}</span>
      <div><div class="t2">Playlist</div><div class="pl-name">${esc(p.name)}</div><div class="t2">${p.tracks.length} músicas</div></div></div>
      <div class="head-actions">
        ${p.tracks.length ? '<button class="pill green" data-act="playall" data-ctx="pl">▶ Tocar</button><button class="pill" data-act="shuffleall" data-ctx="pl">⇄ Aleatório</button>' : ''}
        <button class="pill" data-act="plrename">Renomear</button>
        <button class="pill danger" data-act="pldelete">Excluir</button>
      </div>`;
    $('pl-list').innerHTML = p.tracks.length ? p.tracks.map((x, i) => rowHTML(x, i, 'pl')).join('')
      : '<div class="empty">Playlist vazia. Adicione músicas pelo menu ⋯ de qualquer música.</div>';
  }

  function renderQueue() {
    const q = S.queue || [];
    $('queue-head').innerHTML = q.length
      ? `<div class="head-actions"><button class="pill" data-act="shuffle">${S.shuffle ? '⇄ Aleatório: ligado' : '⇄ Aleatório'}</button><button class="pill" data-act="repeat">${{ off: '↻ Repetir: não', all: '↻ Repetir: fila', one: '↻ Repetir: 1' }[S.repeat] || '↻'}</button><button class="pill danger" data-act="clearq">Limpar</button></div>`
      : '';
    $('queue-list').innerHTML = q.length ? q.map((x, i) => rowHTML(x, i, 'queue')).join('')
      : '<div class="empty">A fila está vazia.</div>';
  }

  let lastNowKey = '';
  function renderNow(full) {
    const t = cur();
    if (full || lastNowKey !== (t && t.k) + ART.rev) {
      lastNowKey = (t && t.k) + ART.rev;
      $('np-title').textContent = t ? t.title : 'Nada tocando';
      $('np-author').textContent = t ? t.author || '' : 'Escolha uma música';
      const img = $('np-art');
      const src = t && ART.k === t.k && ART.data ? ART.data : thumbOf(t);
      if (src) { img.src = src; img.hidden = false; img.onerror = () => { img.hidden = true; }; } else img.hidden = true;
      $('np-art-ph').className = 'ph big c' + hue(t && (t.author || t.title));
    }
    $('np-fav').textContent = t && isFav(t.k) ? '♥' : '♡';
    $('np-fav').classList.toggle('on', !!(t && isFav(t.k)));
    $('np-play').textContent = playingNow() ? '⏸' : '▶';
    $('np-shuffle').classList.toggle('on', !!S.shuffle);
    $('np-repeat').classList.toggle('on', S.repeat !== 'off');
    $('np-repeat').textContent = S.repeat === 'one' ? '↻¹' : '↻';
    $('np-status').textContent = S.status === 'loading' ? 'carregando…' : S.status === 'error' ? (S.msg || 'erro') : '';
    updateProgress();
    if (Date.now() > volHold) {
      $('np-vol').value = S.vol;
      $('np-vol').style.setProperty('--p', S.vol + '%');
      $('np-vol-n').textContent = S.vol;
    }
  }

  function updateProgress() {
    const p = livePos(), d = S.dur || (cur() && cur().dur) || 0;
    const seek = $('np-seek');
    if (Date.now() > seekHold) {
      seek.max = Math.max(1, Math.floor(d));
      seek.value = Math.floor(p);
      seek.style.setProperty('--p', d ? (p / d) * 100 + '%' : '0%');
      $('np-pos').textContent = fmt(p);
    }
    $('np-dur').textContent = d ? fmt(d) : '--:--';
    $('mini-bar').style.width = d ? Math.min(100, (p / d) * 100) + '%' : '0%';
  }

  let lastMiniKey = '';
  // O mini player só aparece depois que algo tocou (ou está carregando) desde que o app abriu:
  // abrir o app com a música parada mostra a tela inteira, sem a barra da última música por cima.
  let miniOn = false;
  function renderMini() {
    const t = cur();
    const mini = $('mini');
    if (t && (playingNow() || S.status === 'loading')) miniOn = true;
    const hide = !t || !miniOn || view === 'now';
    if (mini.hidden !== hide) mini.hidden = hide;
    if (!t) return;
    $('mini-play').textContent = playingNow() ? '⏸' : '▶';
    if (lastMiniKey === t.k + ART.rev) return;
    lastMiniKey = t.k + ART.rev;
    $('mini-title').textContent = t.title;
    $('mini-author').textContent = t.author || '';
    const img = $('mini-art');
    const src = ART.k === t.k && ART.data ? ART.data : thumbOf(t);
    if (src) { img.src = src; img.hidden = false; img.onerror = () => { img.hidden = true; }; } else img.hidden = true;
  }

  function renderConn() {
    const fresh = Date.now() - lastSeen < 6000;
    const ok = fresh && S.status !== 'error';
    if (connected === ok && !(S.status === 'error')) return;
    connected = ok;
    $('conn').className = 'conn ' + (fresh ? 'ok' : 'bad');
    const b = $('banner');
    if (!fresh) {
      b.textContent = 'Player do Tocaí desligado. Ele liga sozinho com o jogo: espere uns segundos. Se não ligar, veja o tutorial (Problemas) ou abra “Tocai - Iniciar player.bat” em mods\\tocai.';
      b.hidden = false;
    } else if (S.status === 'error' && !S.track && S.msg) {
      b.textContent = S.msg;
      b.hidden = false;
    } else b.hidden = true;
  }

  // ---------------------------------------------------------------- sincronização
  let busy = false;
  async function poll(force) {
    if (busy) return;
    busy = true;
    try {
      const st = await readJSON('state');
      if (st && st.ts) {
        const changedTs = st.ts !== S.ts;
        if (changedTs) { lastSeen = Date.now(); stateAt = Date.now() - Math.max(0, Date.now() - st.ts); }
        const prev = S;
        S = Object.assign({ queue: [], qi: -1, vol: 70, pos: 0, dur: 0, ack: 0, repeat: 'off' }, st);
        if (S.ack) pending = pending.filter((c) => c.id > S.ack);
        const jobs = [];
        if (force || st.libRev !== LIB.rev) jobs.push(readJSON('library').then((l) => { if (l) LIB = { rev: l.rev || 0, favorites: l.favorites || [], playlists: l.playlists || [], history: l.history || [] }; }));
        if (force || st.searchRev !== SR.rev) jobs.push(readJSON('search').then((s) => { if (s) SR = Object.assign({ items: [] }, s); }));
        if (force || st.artRev !== ART.rev) jobs.push(readJSON('art').then((a) => { if (a) ART = a; }));
        await Promise.all(jobs);
        const structural = force || jobs.length || prev.qi !== S.qi || prev.status !== S.status ||
          (prev.queue || []).length !== (S.queue || []).length || prev.shuffle !== S.shuffle || prev.repeat !== S.repeat ||
          ((prev.queue || [])[prev.qi] || {}).k !== ((S.queue || [])[S.qi] || {}).k;
        if (structural) {
          keepFocus(() => {
            if (view !== 'now') renderView();
            renderNow(false);
          });
        } else if (view === 'now') renderNow(false);
        if (view === 'som') renderSom();
        renderMini();
      }
    } finally {
      renderConn();
      busy = false;
    }
  }

  // ---------------------------------------------------------------- ações
  let optsTrack = null, optsCtx = null, optsIndex = -1, plPickTrack = null;

  function openOptions(ctx, i) {
    const t = listFor(ctx)[i];
    if (!t) return;
    optsTrack = t; optsCtx = ctx; optsIndex = i;
    $('opts-title').textContent = t.title;
    $('opts-sub').textContent = t.author || '';
    const items = [
      ['play', '▶  Tocar agora'],
      ['next', '⤵  Tocar a seguir'],
      ['enqueue', '☰  Adicionar à fila'],
      ['fav', isFav(t.k) ? '♥  Remover das curtidas' : '♡  Curtir'],
      ['addpl', '＋  Adicionar à playlist'],
    ];
    if (ctx === 'pl') items.push(['plremove', '✕  Remover desta playlist']);
    if (ctx === 'queue' && i !== S.qi) items.push(['dequeue', '✕  Remover da fila']);
    $('opts-list').innerHTML = items.map(([a, l]) => `<button data-opt="${a}">${l}</button>`).join('');
    openDlg($('dlg-opts'), $('opts-list').querySelector('button'));
  }

  function doOption(a) {
    const t = optsTrack, ctx = optsCtx, i = optsIndex;
    closeDlg($('dlg-opts'));
    if (!t) return;
    if (a === 'play') activate(ctx, i);
    else if (a === 'next') { send('enqueue', { track: slim(t), next: true }); toast('Vai tocar a seguir'); }
    else if (a === 'enqueue') { send('enqueue', { track: slim(t) }); toast('Adicionada à fila'); }
    else if (a === 'fav') toggleFav(t);
    else if (a === 'addpl') openPlPicker(t);
    else if (a === 'plremove') { send('plRemove', { pid: openPl, k: t.k }); toast('Removida da playlist'); }
    else if (a === 'dequeue') { send('dequeue', { i }); toast('Removida da fila'); }
    refocus();
  }
  function refocus() {
    if (!document.querySelector('dialog[open]') && !shown(document.activeElement)) focusEl(defaultFocus());
  }

  function toggleFav(t) {
    const was = isFav(t.k);
    send('fav', { track: slim(t) });
    // resposta imediata na tela
    if (was) LIB.favorites = LIB.favorites.filter((x) => x.k !== t.k); else LIB.favorites.unshift(t);
    toast(was ? 'Removida das curtidas' : 'Adicionada às curtidas ♥');
    keepFocus(() => { if (view !== 'now') renderView(); renderNow(false); });
  }

  function openPlPicker(t) {
    plPickTrack = t;
    $('pl-pick').innerHTML = LIB.playlists.length
      ? LIB.playlists.map((p) => `<button data-pick="${esc(p.id)}">♫  ${esc(p.name)} <span class="t2">(${p.tracks.length})</span></button>`).join('')
      : '<div class="empty" style="padding:8px">Nenhuma playlist. Crie uma abaixo.</div>';
    $('newpl-name').value = '';
    openDlg($('dlg-pl'), $('pl-pick').querySelector('button') || $('newpl-name'));
  }

  function activate(ctx, i) {
    if (ctx === 'queue') { send('jump', { i }); return; }
    const list = listFor(ctx);
    if (!list[i]) return;
    playList(list, i);
  }

  // confirmação
  let confirmFn = null;
  function confirmBox(text, fn) {
    confirmFn = fn;
    $('confirm-text').textContent = text;
    openDlg($('dlg-confirm'), $('confirm-no'));
  }
  $('confirm-no').onclick = () => closeDlg($('dlg-confirm'));
  $('confirm-yes').onclick = () => { closeDlg($('dlg-confirm')); if (confirmFn) confirmFn(); };

  // teclado na tela
  let kbdTarget = null, kbdDone = null;
  const KROWS = ['1234567890', 'qwertyuiop', 'asdfghjklç', 'zxcvbnm-\'.'];
  function openKbd(input, onDone, label) {
    kbdTarget = input; kbdDone = onDone;
    $('kbd-out').textContent = input.value;
    $('kbd-keys').innerHTML = KROWS.map((r) => `<div class="krow">${[...r].map((c) => `<button data-k="${esc(c)}">${esc(c)}</button>`).join('')}</div>`).join('') +
      `<div class="krow"><button class="wide" data-k="⌫">⌫ apagar</button><button class="wide" data-k=" ">espaço</button><button class="go" data-k="OK">${label || 'OK'}</button></div>`;
    openDlg($('dlg-kbd'), $('kbd-keys').querySelector('[data-k="q"]'));
  }
  $('kbd-keys').addEventListener('click', (e) => {
    const b = e.target.closest('button');
    if (!b) return;
    const k = b.dataset.k;
    if (k === 'OK') {
      closeDlg($('dlg-kbd'));
      if (kbdDone) kbdDone(); else refocus();
      return;
    }
    if (k === '⌫') kbdTarget.value = kbdTarget.value.slice(0, -1);
    else kbdTarget.value = (kbdTarget.value + k).slice(0, 120);
    $('kbd-out').textContent = kbdTarget.value;
  });

  function doSearch(q) {
    q = (q || $('q').value || '').trim();
    if (!q) { toast('Digite algo para buscar'); return; }
    $('q').value = q;
    $('q').dataset.pkEditing = '';
    $('q').classList.remove('pk-editing');
    SR = { rev: SR.rev, status: 'loading', q, items: [] };
    if (view !== 'search') show('search'); else renderSearch();
    send('search', { q });
  }

  // cliques (A / Enter chegam como click pelo SDK do phone-kit)
  document.addEventListener('click', (e) => {
    const tab = e.target.closest('#tabs button');
    if (tab) { show(tab.dataset.tab); return; }
    const seg = e.target.closest('#lib-seg button');
    if (seg) { libTab = seg.dataset.lib; keepFocus(renderLib); return; }
    const opt = e.target.closest('[data-opt]');
    if (opt) { doOption(opt.dataset.opt); return; }
    const pick = e.target.closest('[data-pick]');
    if (pick) {
      send('plAdd', { pid: pick.dataset.pick, track: slim(plPickTrack) });
      closeDlg($('dlg-pl')); toast('Adicionada à playlist');
      return;
    }
    const b = e.target.closest('[data-act]');
    if (!b) return;
    const act = b.dataset.act, ctx = b.dataset.ctx, i = +b.dataset.i;
    switch (act) {
      case 'play': activate(ctx, i); break;
      case 'more': openOptions(ctx, i); break;
      case 'opennow': show('now'); break;
      case 'som': show('som'); break;
      case 'apoie': show('apoie'); break;
      case 'chip': doSearch(b.dataset.q); break;
      case 'lib': libTab = b.dataset.q; show('lib'); break;
      case 'openpl': openPl = b.dataset.pid; show('pl'); break;
      case 'playall': { const l = listFor(ctx); if (l.length) playList(l, 0); break; }
      case 'shuffleall': { const l = listFor(ctx); if (l.length) { send('playShuffled', { tracks: l.slice(0, 150).map(slim) }); toast('Modo aleatório'); } break; }
      case 'savepl': {
        const items = (SR.items || []).slice(0, 200);
        send('plCreate', { name: (SR.title || 'Playlist').replace(/^Spotify: /, '').slice(0, 40) });
        // adiciona as músicas quando a playlist aparecer na biblioteca
        const wantName = (SR.title || 'Playlist').replace(/^Spotify: /, '').slice(0, 40);
        const before = new Set(LIB.playlists.map((p) => p.id));
        const wait = setInterval(() => {
          const p = LIB.playlists.find((x) => !before.has(x.id) && x.name === wantName);
          if (p) { clearInterval(wait); for (const t of items) send('plAdd', { pid: p.id, track: slim(t) }); toast('Playlist salva: ' + p.name); }
        }, 400);
        setTimeout(() => clearInterval(wait), 8000);
        break;
      }
      case 'newpl': openNewPl(null); break;
      case 'plrename': {
        const p = LIB.playlists.find((x) => x.id === openPl);
        if (!p) break;
        const inp = $('newpl-name'); inp.value = p.name;
        openKbd(inp, () => { const n = inp.value.trim(); if (n) send('plRename', { pid: p.id, name: n }); toast('Playlist renomeada'); refocus(); });
        break;
      }
      case 'pldelete': {
        const p = LIB.playlists.find((x) => x.id === openPl);
        if (p) confirmBox(`Excluir a playlist “${p.name}”?`, () => { send('plDelete', { pid: p.id }); toast('Playlist excluída'); show('lib'); });
        break;
      }
      case 'histclear': confirmBox('Limpar o histórico?', () => { send('histClear'); LIB.history = []; renderLib(); }); break;
      case 'shuffle': send('shuffle'); break;
      case 'repeat': send('repeat'); break;
      case 'clearq': confirmBox('Limpar a fila (mantém a música atual)?', () => send('clearQueue')); break;
    }
  });

  function openNewPl(track) {
    plPickTrack = track;
    $('pl-pick').innerHTML = '';
    $('newpl-name').value = '';
    openDlg($('dlg-pl'), $('newpl-name'));
  }
  $('newpl-go').onclick = () => {
    const name = $('newpl-name').value.trim() || `Minha playlist ${LIB.playlists.length + 1}`;
    send('plCreate', plPickTrack ? { name, track: slim(plPickTrack) } : { name });
    closeDlg($('dlg-pl'));
    toast('Playlist criada: ' + name);
  };
  $('newpl-kbd').onclick = () => {
    const pl = $('dlg-pl');
    focusEl($('newpl-go'));
    pl.close();
    openKbd($('newpl-name'), null);
    $('dlg-kbd').addEventListener('close', function reopen() {
      $('dlg-kbd').removeEventListener('close', reopen);
      focusEl($('newpl-go'));
      pl.showModal();
    });
  };
  $('newpl-name').addEventListener('change', () => focusEl($('newpl-go')));

  // busca
  $('q').addEventListener('change', () => { if ($('q').value.trim()) doSearch(); });
  $('btn-go').onclick = () => doSearch();
  $('btn-kbd').onclick = () => openKbd($('q'), () => doSearch(), 'Buscar');

  // tocando agora
  $('mini-open').onclick = () => show('now');
  $('mini-play').onclick = () => { send('toggle'); S.status = playingNow() ? 'paused' : 'playing'; stateAt = Date.now(); renderMini(); };
  $('np-play').onclick = () => { send('toggle'); S.status = playingNow() ? 'paused' : 'playing'; stateAt = Date.now(); renderNow(false); };
  $('np-prev').onclick = () => send('prev');
  $('np-next').onclick = () => send('next');
  $('np-shuffle').onclick = () => { send('shuffle'); S.shuffle = !S.shuffle; renderNow(false); toast(S.shuffle ? 'Aleatório ligado' : 'Aleatório desligado'); };
  $('np-repeat').onclick = () => { send('repeat'); S.repeat = { off: 'all', all: 'one', one: 'off' }[S.repeat] || 'off'; renderNow(false); toast({ off: 'Repetir desligado', all: 'Repetindo a fila', one: 'Repetindo esta música' }[S.repeat]); };
  $('np-fav').onclick = () => { const t = cur(); if (t) toggleFav(t); };
  $('np-addpl').onclick = () => { const t = cur(); if (t) openPlPicker(t); };
  $('np-queue').onclick = () => show('queue');
  $('np-som').onclick = () => show('som');
  $('apoie-ok').onclick = () => show(prevView || 'home');

  // ---------------------------------------------------------------- som e Bluetooth
  let somHold = 0;
  // modo de digitação: avisa o jogo (tocai_keys.luau) enquanto um campo de texto está ativo, para as
  // letras não mexerem o personagem. O aviso se repete; se ele parar, o jogo solta o personagem sozinho.
  const HINT = $('q-hint').textContent;
  const editing = () => [...document.querySelectorAll('input.pk-editing')].find(shown) || null;
  let typingOn = false;
  function tellTyping(beat) {
    const on = !!editing();
    if (on === typingOn && !(beat && on)) return;
    if (on !== typingOn) {
      $('q-hint').textContent = on ? 'Digitando · Ctrl+V cola · Enter busca · Esc sai' : HINT;
      $('q-hint').classList.toggle('typing', on);
    }
    typingOn = on;
    try { if (inPhone) window.phone.emit('tocai.typing', on); } catch (_) {}
  }
  new MutationObserver(() => tellTyping(false)).observe(document.body, { subtree: true, attributes: true, attributeFilter: ['class', 'hidden', 'open'] });
  setInterval(() => tellTyping(true), 400);

  // Ctrl+V: o player lê o texto copiado no Windows e devolve em paste.json
  let pasting = false;
  async function paste() {
    const el = editing();
    if (!el) { if (view === 'search') toast('Aperte Enter no campo de busca antes de colar'); return; }
    if (pasting) return;
    pasting = true;
    try {
      const id = send('paste');
      for (let n = 0; n < 30; n++) {
        await new Promise((r) => setTimeout(r, 80));
        const p = await readJSON('paste');
        if (!p || p.id !== id) continue;
        if (editing() !== el) return;
        if (!p.text) { toast('Não há texto copiado'); return; }
        // um link substitui o que estava escrito; texto comum entra no fim
        el.value = (/^(https?:\/\/|spotify:)/i.test(p.text) ? p.text : el.value + p.text).slice(0, 300);
        el.scrollLeft = el.scrollWidth;
        el.dispatchEvent(new Event('input', { bubbles: true }));
        return;
      }
      toast('Não consegui colar: o player não respondeu');
    } finally { pasting = false; }
  }
  if (window.phone && window.phone.on) window.phone.on('tocai.paste', paste);

  const BT_TXT = { car: 'Conectado ao carro', yield: 'Conectado (rádio do jogo ligado)', out: 'Conectado - tocando no carro',
    busy: 'Carro conectado ao outro personagem', foot: 'Tocando no celular', fone: 'Fones de ouvido (Bluetooth do carro livre)' };
  function renderSom() {
    const c = S.som || {};
    const m = c.m || '';
    const on = !!c.bt || m === 'busy';
    $('som-bt-dot').classList.toggle('on', on);
    $('som-bt-txt').textContent = c.blk ? (c.auto === false ? 'Carro não conectado (pareamento só pelo app)' : 'Desconectado deste carro') : (BT_TXT[m] || 'Bluetooth: entre num carro');
    $('som-btoff').hidden = !on;
    $('som-bton').hidden = on || !c.blk;
    $('som-saida').textContent = c.saida || '—';
    for (const b of document.querySelectorAll('#v-som [data-som]')) {
      const v = c[b.dataset.som];
      b.classList.toggle('on', (v === undefined ? b.dataset.som !== 'fones' : !!v) === (b.dataset.v === '1'));
    }
    $('som-auto-hint').hidden = c.auto !== false;
    if (Date.now() < somHold) return;
    for (const k of ['cel', 'carro']) {
      if (c[k] === undefined) continue;
      $('som-' + k).value = c[k];
      $('som-' + k).style.setProperty('--p', ((c[k] - $('som-' + k).min) / ($('som-' + k).max - $('som-' + k).min) * 100) + '%');
      $('som-' + k + '-n').textContent = c[k];
    }
  }
  $('v-som').addEventListener('click', (e) => {
    const b = e.target.closest('[data-som]');
    if (b) {
      const v = b.dataset.v === '1';
      send('somCfg', { key: b.dataset.som, v });
      if (b.dataset.som === 'fones') toast(v ? 'Colocando os fones…' : 'Guardando os fones…');
      if (b.dataset.som === 'estouro') toast(v ? 'Som do carro realista: estoura no volume alto' : 'Som do carro limpo: alto, sem estouro');
      if (b.dataset.som === 'auto') toast(v ? 'Pareamento automático ligado' : 'Pareamento automático desligado: use Conectar ao carro');
      S.som = Object.assign({}, S.som, { [b.dataset.som]: v });
      renderSom();
      return;
    }
    if (e.target.closest('#som-btoff')) { send('btOff'); toast('Desconectando o Bluetooth…'); }
    if (e.target.closest('#som-bton')) { send('btOn'); toast('Conectando ao carro…'); }
  });
  const somTimers = {};
  for (const k of ['cel', 'carro']) {
    const el = $('som-' + k);
    el.addEventListener('input', () => {
      somHold = Date.now() + 2000;
      const v = +el.value;
      $('som-' + k + '-n').textContent = v;
      el.style.setProperty('--p', ((v - el.min) / (el.max - el.min) * 100) + '%');
      clearTimeout(somTimers[k]);
      somTimers[k] = setTimeout(() => send('somCfg', { key: k, v }), 200);
    });
  }
  let seekTimer = 0;
  $('np-seek').addEventListener('input', () => {
    const v = +$('np-seek').value, d = +$('np-seek').max;
    seekHold = Date.now() + 2500;
    $('np-pos').textContent = fmt(v);
    $('np-seek').style.setProperty('--p', d ? (v / d) * 100 + '%' : '0%');
    clearTimeout(seekTimer);
    seekTimer = setTimeout(() => { send('seek', { pos: v }); S.pos = v; stateAt = Date.now(); }, 450);
  });
  $('np-seek').addEventListener('click', () => send('toggle'));
  let volTimer = 0;
  $('np-vol').addEventListener('input', () => {
    const v = +$('np-vol').value;
    volHold = Date.now() + 2000;
    $('np-vol-n').textContent = v;
    $('np-vol').style.setProperty('--p', v + '%');
    clearTimeout(volTimer);
    volTimer = setTimeout(() => send('volume', { v }), 150);
  });

  // B: volta da tela "tocando agora" / playlist antes de fechar o app
  addEventListener('phone-back', (e) => {
    const d = [...document.querySelectorAll('dialog[open]')].pop();
    if (d) { focusEl(shown(opener) ? opener : defaultFocus()); return; } // o SDK fecha o diálogo
    if (view === 'now' || view === 'pl' || view === 'som' || view === 'apoie') { e.preventDefault(); show(view === 'pl' ? 'lib' : prevView || 'home'); }
    else if (view !== 'home') { e.preventDefault(); show('home'); }
  });

  // Força o foco do SDK: marca o alvo com [autofocus] e esconde o focado atual por um instante
  // (o SDK refaz o foco quando o elemento some; o observer dele roda antes do nosso microtask).
  function forceFocus(el) {
    const c = lastFocus;
    if (!el || el === c) return;
    focusEl(el);
    if (c && document.contains(c)) { c.hidden = true; queueMicrotask(() => { c.hidden = false; }); }
  }
  let lastFocus = document.querySelector('.pk-focus'), prevFocus = null;
  document.addEventListener('DOMContentLoaded', () => { lastFocus = document.querySelector('.pk-focus') || lastFocus; });
  let focusAt = 0, nativeKeys = false;
  // Direita/esquerda dentro de uma linha de música (⋯), das abas e do mini player ficam no mesmo grupo,
  // em vez do que o cálculo por distância do SDK escolheria. Ouve as mesmas mensagens (pad/tecla) que o SDK recebe.
  if (window.chrome && window.chrome.webview) window.chrome.webview.addEventListener('message', (e) => {
    const m = e.data || {};
    // teclas do próprio plugin do phone-kit chegando? então desliga a ponte de teclado do Tocaí (tocai_keys.luau)
    if (m.t === 'key' && !m.src && [8, 13, 27, 37, 38, 39, 40].includes(m.vk) && !nativeKeys) {
      nativeKeys = true;
      try { window.phone.emit('tocai.native_keys', true); } catch (_) {}
    }
    const dir = m.t === 'pad' ? m.b : m.t === 'key' ? ({ 37: 'left', 38: 'up', 39: 'right', 40: 'down' })[m.vk] : null;
    if (!dir || document.querySelector('.pk-editing') || window.phone.raw) return;
    const before = performance.now() - focusAt < 30 ? prevFocus : lastFocus;
    if (!before) return;
    if (dir === 'down') {
      // no Início o cálculo do SDK pula blocos (ex.: "Tocando agora" -> "Sua biblioteca"):
      // vai sempre para a próxima linha logo abaixo, no item mais alinhado à esquerda
      if (before.closest('dialog') || !before.closest('#v-home')) return;
      const b = before.getBoundingClientRect();
      const els = [...$('v-home').querySelectorAll('button,input')].filter((e) => e.getClientRects().length && !e.disabled);
      const below = els.map((e) => [e, e.getBoundingClientRect()]).filter(([, r]) => r.height && r.top >= b.bottom - 2);
      if (!below.length) return;
      const top = Math.min(...below.map(([, r]) => r.top));
      const row = below.filter(([, r]) => r.top <= top + 6);
      row.sort((x, y) => Math.abs(x[1].left - b.left) - Math.abs(y[1].left - b.left));
      const t = row[0][0];
      if (t !== lastFocus) forceFocus(t);
      return;
    }
    if (dir === 'up') {
      if (before.closest('dialog')) return;
      // de uma aba para cima: mini player primeiro, senão o último item visível da tela
      if (!before.closest('#tabs')) return;
      const t = !$('mini').hidden ? $('mini-open') : lastVisibleInView();
      if (t && t !== lastFocus) forceFocus(t);
      return;
    }
    if (dir !== 'left' && dir !== 'right') return;
    let target = null;
    const group = before.closest('.row, #tabs, #mini, .newpl, .searchbar, .krow');
    if (!group) return;
    const items = [...group.querySelectorAll('button,input')].filter((b) => b.getClientRects().length);
    const i = items.indexOf(before);
    if (i < 0) return;
    target = items[Math.max(0, Math.min(items.length - 1, i + (dir === 'right' ? 1 : -1)))];
    if (target && target !== lastFocus) forceFocus(target);
  });
  if (window.phone && window.phone.on) window.phone.on('focus', (el) => {
    prevFocus = lastFocus; lastFocus = el; focusAt = performance.now();
  });
  function lastVisibleInView() {
    const sec = $('v-' + view);
    if (!sec) return null;
    const box = sec.getBoundingClientRect();
    const els = [...sec.querySelectorAll('button,input')].filter((e) => { const r = e.getBoundingClientRect(); return r.height && r.top >= box.top - 1 && r.bottom <= box.bottom + 1; });
    return els.pop() || null;
  }

  // TAB / Shift+TAB (tocai_keys.luau manda "tocai.tab") e LB/RB do controle: troca de aba de qualquer lugar
  const TAB_ORDER = ['home', 'search', 'lib', 'queue', 'now', 'som', 'apoie'];
  const TAB_NAME = { home: 'Início', search: 'Buscar', lib: 'Biblioteca', queue: 'Fila', now: 'Tocando agora', som: 'Som e Bluetooth', apoie: 'Apoie o projeto' };
  function cycleTab(dir) {
    if (document.querySelector('dialog[open]') || document.querySelector('.pk-editing')) return;
    const base = view === 'pl' ? 'lib' : view;
    let i = TAB_ORDER.indexOf(base);
    i = (i < 0 ? 0 : i + dir + TAB_ORDER.length) % TAB_ORDER.length;
    const v = TAB_ORDER[i];
    const onTabs = lastFocus && lastFocus.closest && lastFocus.closest('#tabs');
    show(v);
    const tb = document.querySelector(`#tabs button[data-tab="${v}"]`);
    if (onTabs && tb) forceFocus(tb);
    else if (onTabs || (lastFocus && document.contains(lastFocus) && !lastFocus.closest('.view'))) {
      // o foco estava fora da tela (abas/mini player): leva para o primeiro item da aba nova
      const first = v === 'now' ? $('np-play') : v === 'search' ? $('q') : $('v-' + v).querySelector('button,input');
      if (first) forceFocus(first);
    }
    toast(TAB_NAME[v]);
  }
  if (window.phone && window.phone.on) window.phone.on('tocai.tab', (d) => cycleTab(+d < 0 ? -1 : 1));
  document.addEventListener('keydown', (e) => { if (e.key === 'Tab') { e.preventDefault(); cycleTab(e.shiftKey ? -1 : 1); } });
  if (window.phone && window.phone.on) window.phone.on('pad', (b, repeat) => {
    if (repeat) return;
    if (b === 'lb' || b === 'l1' || b === 'left_shoulder') cycleTab(-1);
    else if (b === 'rb' || b === 'r1' || b === 'right_shoulder') cycleTab(1);
  });

  // botões X e Y do controle: X = curtir a música focada (ou a atual), Y = opções / play-pause
  if (window.phone && window.phone.on) {
    window.phone.on('pad', (b, repeat) => {
      if (repeat || document.querySelector('dialog[open]')) return;
      const f = document.querySelector('.pk-focus');
      const row = f && f.closest('[data-ctx][data-i]');
      if (b === 'x') {
        if (row) { const t = listFor(row.dataset.ctx)[+row.dataset.i]; if (t) toggleFav(t); }
        else { const t = cur(); if (t) toggleFav(t); }
      } else if (b === 'y') {
        if (row) openOptions(row.dataset.ctx, +row.dataset.i);
        else if (view === 'search') openKbd($('q'), () => doSearch(), 'Buscar');
        else send('toggle');
      }
    });
  }

  // segurar R (tocai_keys.luau manda o progresso de 0 a 1; 1 = guardando o celular)
  let holdHide = null;
  if (window.phone && window.phone.on) window.phone.on('tocai.hold', (v) => {
    const el = $('hold');
    const p = Math.max(0, Math.min(1, +v || 0));
    clearTimeout(holdHide);
    if (p <= 0) { el.hidden = true; el.classList.remove('done'); return; }
    el.hidden = false;
    el.classList.toggle('done', p >= 1);
    $('hold-fg').style.strokeDashoffset = String(94.25 * (1 - p));
    el.querySelector('.hold-txt').textContent = p >= 1 ? 'Guardando o celular…' : 'Segure para guardar o celular';
    holdHide = setTimeout(() => { el.hidden = true; }, 700); // se as mensagens pararem
  });

  // ---------------------------------------------------------------- início
  show('home');
  poll(true).then(() => {
    if (cur() && playingNow()) renderMini();
  });
  setInterval(() => { if (!document.hidden) poll(false); }, 500);
  setInterval(() => { if (!document.hidden && playingNow()) updateProgress(); }, 1000);
  send('resync');
  log('Tocaí aberto');
})();
