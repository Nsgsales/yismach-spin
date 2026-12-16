// K'hal Yismach Moshe · Spin to Win — public experience.
// API: GET /api/campaign, GET /api/status, POST /api/spin {name,email,phone,consent,consent_rules,marketing,request_id}.

const $ = (id) => document.getElementById(id);
const $$ = (sel) => document.querySelectorAll(sel);
const gsap = window.gsap || null;
if (gsap) gsap.ticker.lagSmoothing(0); // keep UI animations on real time even if WebGL frames are slow
const reduced = matchMedia('(prefers-reduced-motion: reduce)').matches;
const LETTERS = ['נ', 'ג', 'ה', 'ש'];
const state = { max: 360, unit: 100, remaining: null, open: true, closedMsg: '', busy: false, requestId: newId(), campaign: null, processor: 'simulated' };

const PKGS = { chai: { n: 1, total: 180, label: 'Fixed price · $180' } };
const magenOn = () => +((state.campaign || {}).magen_fee || 0) > 0;
const pkgNow = () => { if (state.half) return 'half'; const r = document.querySelector('input[name="pkg"]:checked'); return r && (PKGS[r.value] || (r.value === 'magen' && magenOn())) ? r.value : 'spin'; };
const spinTexts = {};
const maxCents = () => state.maxCents || state.unit * state.max;
/* price cap: no matter what you spin, the most you pay is the cap. The fixed-price option is pointless then, so it goes. */
function fillCapLede() { $$('.capLede').forEach(e => { e.textContent = state.cap ? `, and never more than ${money(state.cap * state.unit)}` : ''; }); }
function capSetup() {
  const cap = state.cap, guard = !cap && magenOn(), fixedOff = (cap && cap * state.unit <= 18000) || guard;
  $('capBtn').hidden = !cap && !guard;
  $('capBtn').querySelector('.pb-gift').textContent = guard ? '🛡️' : '💥';
  if (guard) {
    const c = state.campaign, fee = c.magen_fee * 100, gcap = Math.min(c.magen_cap * 100, state.unit * state.max);
    $('capH').textContent = `Spin Guard: your spin never goes over ${money(gcap)}`;
    $('capS').textContent = `Add ${money(fee)} up front and the most you pay is ${money(fee + gcap)} total. Land on ${state.max}? You pay ${money(fee + gcap)}, not ${money(state.max * state.unit)}.`;
  }
  if (cap) { $('capH').textContent = `The most you pay is ${money(cap * state.unit)}!`; $('capS').textContent = `No matter what you spin. Land on ${state.max}? You still pay just ${money(cap * state.unit)}.`; }
  $$('.p-or, .fixed-copy').forEach(e => { e.hidden = !!fixedOff; });
  const chai = document.querySelector('input[name="pkg"][value="chai"]');
  if (chai) { chai.closest('label').hidden = !!fixedOff; if (fixedOff && chai.checked) { document.querySelector('input[name="pkg"][value="spin"]').checked = true; applyPkg(); } }
  $('pkgs').hidden = !!fixedOff && $('magenPkg').hidden;
  fillCapLede();
  const sp = $('spinCapNote'); sp.hidden = !cap; if (cap) sp.textContent = ` · never more than ${money(cap * state.unit)}`;
}
function applyPkg() {
  const p = pkgNow(), f = PKGS[p];
  for (const id of ['authLede', 'authBox', 'authText']) if (!(id in spinTexts)) spinTexts[id] = $(id).innerHTML;
  const go = $('go').querySelector('span'); if (!('go' in spinTexts)) spinTexts.go = go.textContent;
  $('back').hidden = !!state.half;
  $('saveNote').hidden = !(p === 'spin' && (state.campaign || {}).half_active && state.processor.startsWith('stripe'));
  if (p === 'half' || (p === 'spin' && state.blitz)) {
    const hmax = money(Math.floor(maxCents() / 2));
    $('authLede').innerHTML = `Spin again at <b>50% off</b>: you pay <b>half</b> the number you land on. Your card is authorized for up to <b>${hmax}</b>; you’re charged only half your number.`;
    $('authBox').innerHTML = `<div><span>Possible donation</span><strong>$1 – ${hmax}</strong></div><div><span>You’re charged</span><strong>Half your number</strong></div>`;
    $('authText').textContent = `I authorize a charge of half the randomly assigned number (rounded down to the dollar), between $1 and ${hmax}.`;
    go.textContent = p === 'half' ? 'Spin at 50% off' : 'Spin at half price';
    if (p === 'spin') $('authLede').innerHTML = `<b>Half-price blitz:</b> you pay <b>half</b> the number you land on. Your card is authorized for up to <b>${hmax}</b>; you’re charged only half your number.`;
    return;
  }
  if (p === 'magen') {
    const c = state.campaign, fee = c.magen_fee * 100, cap = Math.min(c.magen_cap * 100, state.unit * state.max), top = money(fee + cap);
    $('dreidelNote').hidden = true;
    $('authLede').innerHTML = `<b>🛡️ Spin Guard:</b> you pay <b>${money(fee)}</b> plus the number you land on, but your number never costs more than <b>${money(cap)}</b>. Your card is authorized for up to <b>${top}</b>.`;
    $('authBox').innerHTML = `<div><span>Possible donation</span><strong>${money(fee + state.unit)} – ${top}</strong></div><div><span>You’re charged</span><strong>${money(fee)} + your number (max ${money(cap)})</strong></div>`;
    $('authText').textContent = `I authorize a charge of ${money(fee)} plus the randomly assigned donation amount, capped at ${money(cap)}: between ${money(fee + state.unit)} and ${top}.`;
    go.textContent = 'Spin with Spin Guard';
    return;
  }
  const dn = $('dreidelNote'); dn.hidden = true;
  if (p === 'spin' && dpUsable() && !state.blitz) {
    const pz = DP.prize;
    dn.hidden = false;
    dn.innerHTML = dpApplies() ? `🕎 <b>Your ${esc(pz.name)} prize is applied:</b> ${esc(pz.prize)}.` : `🕎 Your ${esc(pz.name)} prize works with the email you spun with: <b>${esc(pz.email)}</b>.`;
    if (dpApplies() && pz.kind === 'pct') {
      const dmax = money(Math.floor(maxCents() * (100 - pz.pct) / 100));
      $('authLede').innerHTML = `<b>${esc(pz.name)} prize:</b> you pay <b>${pz.pct}% less</b> than the number you land on. Your card is authorized for up to <b>${dmax}</b>; you’re charged only your discounted number.`;
      $('authBox').innerHTML = `<div><span>Possible donation</span><strong>$1 – ${dmax}</strong></div><div><span>You’re charged</span><strong>Your number − ${pz.pct}%</strong></div>`;
      $('authText').textContent = `I authorize a charge of the randomly assigned number less ${pz.pct}% (rounded down to the dollar), between $1 and ${dmax}.`;
      go.textContent = `Spin at ${pz.pct}% off`;
      return;
    }
  }
  if (!f) { for (const id of ['authLede', 'authBox', 'authText']) $(id).innerHTML = spinTexts[id]; fillCapLede(); go.textContent = spinTexts.go; if (p === 'spin' && dpApplies() && DP.prize.kind === 'bogo') go.textContent = 'Spin · get 1 FREE'; return; }
  const what = f.n === 1 ? 'one entry' : `${f.n} entries`;
  $('authLede').innerHTML = `Your card is charged <b>$${f.total}</b> for ${what}. The wheel still spins to give you ${f.n === 1 ? 'a random number' : 'two random numbers'}.`;
  $('authBox').innerHTML = `<div><span>Your choice</span><strong>${f.label}</strong></div><div><span>You’re charged</span><strong>$${f.total}</strong></div>`;
  $('authText').textContent = `I authorize a charge of $${f.total} for ${what}.`;
  go.textContent = `Pay $${f.total} & spin`;
}
function newId() { return crypto.randomUUID ? crypto.randomUUID() : Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, '0')).join(''); }
const money = (cents) => '$' + (cents / 100).toLocaleString('en-US', { minimumFractionDigits: cents % 100 ? 2 : 0, maximumFractionDigits: 2 });
const store = { get(k) { try { return localStorage.getItem(k); } catch { return null; } }, set(k, v) { try { localStorage.setItem(k, v); } catch {} } };
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
// Chanukah dreidel prize won on this device (see the dreidel section at the end)
const DP = { prize: null, timer: null, auto: false };
const dpLoad = () => { try { const p = JSON.parse(store.get('dreidelPrize') || 'null'); return p && p.token ? p : null; } catch { return null; } };
const dpSave = (p) => { DP.prize = p; store.set('dreidelPrize', p ? JSON.stringify(p) : ''); };
DP.prize = dpLoad();

/* ───────────── ambient gold dust ───────────── */
(function dust() {
  const c = $('dust'), g = c.getContext('2d');
  let w, h, parts = [];
  const spawn = (any) => ({ x: Math.random() * w, y: any ? Math.random() * h : h + 10, r: Math.random() * 1.4 + 0.3,
    vy: -(Math.random() * 0.22 + 0.05), vx: (Math.random() - 0.5) * 0.1, tw: Math.random() * 6.3, ts: Math.random() * 0.02 + 0.005 });
  function resize() {
    const dpr = Math.min(devicePixelRatio || 1, 2); w = innerWidth; h = innerHeight;
    c.width = w * dpr; c.height = h * dpr; g.setTransform(dpr, 0, 0, dpr, 0, 0);
    parts = Array.from({ length: w < 700 ? 34 : 70 }, () => spawn(true));
  }
  function frame() {
    g.clearRect(0, 0, w, h);
    for (const p of parts) {
      if (!reduced) { p.x += p.vx; p.y += p.vy; p.tw += p.ts; }
      if (p.y < -10) Object.assign(p, spawn(false));
      const a = 0.18 + 0.5 * (0.5 + 0.5 * Math.sin(p.tw));
      const grd = g.createRadialGradient(p.x, p.y, 0, p.x, p.y, p.r * 4);
      grd.addColorStop(0, `rgba(255,228,170,${a})`); grd.addColorStop(1, 'rgba(255,200,110,0)');
      g.fillStyle = grd; g.beginPath(); g.arc(p.x, p.y, p.r * 4, 0, 6.283); g.fill();
    }
    if (!reduced) requestAnimationFrame(frame);
  }
  addEventListener('resize', resize); resize(); frame();
})();

/* ───────────── background music (starts only from the speaker button) ─────────────
   YouTube: YouTube's own embedded player, kept visible (as YouTube requires) in a small dock.
   Upload: an audio file the organization has the rights to, looped quietly. */
const music = (() => {
  // The YouTube player is created (paused) shortly after the page loads, so that a tap on the speaker button can start it
  // with sound immediately: browsers only allow sound inside the tap itself, not seconds later after a player loads.
  let cfg = { source: 'off' }, audio = null, player = null, ready = false, wanted = false, apiLoading = false, preloadTimer = null;
  const dock = () => $('musicDock');
  const show = (v) => { dock().classList.toggle('on', v); dock().setAttribute('aria-hidden', v ? 'false' : 'true'); };
  function playYT() { if (!ready) return; try { player.unMute(); player.setVolume(40); player.playVideo(); } catch {} }
  function createPlayer() {
    if (player || !cfg.youtube || !window.YT || !YT.Player) return;
    const el = document.createElement('div'); $('musicPlayer').replaceChildren(el);
    player = new YT.Player(el, {
      width: 200, height: 200, videoId: cfg.youtube,
      playerVars: { loop: 1, playlist: cfg.youtube, playsinline: 1, rel: 0, controls: 1, origin: location.origin },
      events: { onReady: () => { ready = true; if (wanted) playYT(); } },
    });
  }
  function loadYT() {
    if (window.YT && YT.Player) return createPlayer();
    if (apiLoading) return; apiLoading = true;
    const prev = window.onYouTubeIframeAPIReady;
    window.onYouTubeIframeAPIReady = () => { if (prev) prev(); createPlayer(); };
    const sc = document.createElement('script'); sc.src = 'https://www.youtube.com/iframe_api'; document.head.appendChild(sc);
  }
  function start() {
    wanted = true;
    if (cfg.source === 'youtube' && cfg.youtube) {
      $('musicTitle').textContent = cfg.title || 'Now playing'; show(true);
      if (ready) playYT(); else loadYT();  // if it was still loading, it starts when ready (or tap ▶ in the player)
    } else if (cfg.source === 'upload' && cfg.url) {
      if (!audio) { audio = new Audio(cfg.url); audio.loop = true; audio.volume = 0.4; }
      audio.play().catch(() => {});
    }
  }
  function stop() {
    wanted = false;
    if (ready) { try { player.pauseVideo(); } catch {} }
    show(false);
    if (audio) audio.pause();
  }
  function configure(c) {
    const next = { source: c.music_source || 'off', youtube: c.music_youtube || '', title: c.music_title || '', url: c.music_url || '', autostart: c.music_autostart !== false };
    if (JSON.stringify(next) === JSON.stringify(cfg)) return;
    stop(); clearTimeout(preloadTimer);
    if (player) { try { player.destroy(); } catch {} }
    player = null; ready = false; audio = null; cfg = next; $('musicPlayer').innerHTML = '';
    $('musicTitle').textContent = cfg.title || 'Now playing';
    if (cfg.source === 'youtube' && cfg.youtube) preloadTimer = setTimeout(loadYT, cfg.autostart ? 600 : 2500);
    if (cfg.source === 'upload' && cfg.url) { audio = new Audio(cfg.url); audio.loop = true; audio.volume = 0.4; audio.preload = 'auto'; }
  }
  return { start, stop, configure, get autostart() { return cfg.autostart && cfg.source !== 'off'; } };
})();

/* ───────────── sound (opt-in, off by default) ───────────── */
const sound = (() => {
  let ctx = null, on = false, lastTick = 0, userOff = false;
  const btns = [$('sound'), $('rSound')];  // nav button + the one on the result card
  const sync = () => btns.forEach(b => b.setAttribute('aria-pressed', on ? 'true' : 'false'));
  const ac = () => (ctx ||= new (window.AudioContext || window.webkitAudioContext)());
  function toggle(byUser) { on = !on; if (!on && byUser) userOff = true; sync(); if (on) { ac().resume(); tick(true); music.start(); } else music.stop(); }
  btns.forEach(b => b.addEventListener('click', (e) => { e.stopPropagation(); toggle(e.isTrusted); }));
  sync();
  const env = (n, t, a, d, p) => { n.gain.setValueAtTime(0.0001, t); n.gain.exponentialRampToValueAtTime(p, t + a); n.gain.exponentialRampToValueAtTime(0.0001, t + a + d); };
  function tick(force) {
    if (!on) return; const now = performance.now(); if (!force && now - lastTick < 45) return; lastTick = now;
    const c = ac(), t = c.currentTime, o = c.createOscillator(), gn = c.createGain();
    o.type = 'triangle'; o.frequency.setValueAtTime(2300, t); o.frequency.exponentialRampToValueAtTime(900, t + 0.03);
    env(gn, t, 0.002, 0.05, 0.06); o.connect(gn).connect(c.destination); o.start(t); o.stop(t + 0.07);
  }
  function whoosh() {
    if (!on) return; const c = ac(), t = c.currentTime, len = 1.4;
    const buf = c.createBuffer(1, c.sampleRate * len, c.sampleRate), d = buf.getChannelData(0);
    for (let i = 0; i < d.length; i++) d[i] = Math.random() * 2 - 1;
    const s = c.createBufferSource(), f = c.createBiquadFilter(), gn = c.createGain();
    s.buffer = buf; f.type = 'bandpass'; f.Q.value = 1.2; f.frequency.setValueAtTime(300, t); f.frequency.exponentialRampToValueAtTime(2600, t + len * 0.8);
    env(gn, t, 0.4, len - 0.4, 0.1); s.connect(f).connect(gn).connect(c.destination); s.start(t);
  }
  function chime() {
    if (!on) return; const c = ac(), t0 = c.currentTime;
    [523.25, 659.25, 783.99, 1046.5, 1318.5, 1568].forEach((fq, i) => {
      const t = t0 + i * 0.085;
      for (const [type, mul, peak] of [['sine', 1, 0.11], ['triangle', 2, 0.025]]) {
        const o = c.createOscillator(), gn = c.createGain(); o.type = type; o.frequency.value = fq * mul;
        env(gn, t, 0.01, 1.6, peak); o.connect(gn).connect(c.destination); o.start(t); o.stop(t + 1.8);
      }
    });
  }
  return { tick, whoosh, chime, off() { userOff = true; if (on) toggle(true); }, on() { if (!on) toggle(false); }, get userOff() { return userOff; } };
})();
// "autostart": the music starts when the dreidel starts spinning (see runSpin); the Music button works any time.
$('musicClose').addEventListener('click', () => sound.off());

function celebrate() {
  // fine gold dust drifting down: celebratory without being festive
  const fire = window.confetti; if (!fire || reduced) return;
  const dust = { colors: ['#fff3d6', '#f3dca6', '#ecd29a', '#cfa95f', '#b38a3f'], shapes: ['circle'], scalar: 0.45, gravity: 0.22, decay: 0.955, drift: 0, ticks: 520, disableForReducedMotion: true, zIndex: 80 };
  fire({ ...dust, particleCount: 90, spread: 160, startVelocity: 16, origin: { x: 0.5, y: 0.18 } });
  setTimeout(() => { fire({ ...dust, particleCount: 40, angle: 70, spread: 50, startVelocity: 22, origin: { x: 0.1, y: 0.35 } }); fire({ ...dust, particleCount: 40, angle: 110, spread: 50, startVelocity: 22, origin: { x: 0.9, y: 0.35 } }); }, 260);
}

/* ───────────── 3D dreidel ───────────── */
// Game-show prize wheel (replaced the 3D dreidel / Rav scene 12-16): star wedges inside a ring of every number, always turning.
// It stops with your number under the pointer, and the lit sign above it rolls and locks on the same number. The Rav stands beside the wheel and pulls it round.
async function createDreidel(el) {
  const NS = 'http://www.w3.org/2000/svg', DW = 570, DH = 452;  // design size; the whole stage is scaled to fit
  const svg = (w, h, vb, html, cls) => `<svg class="${cls}" width="${w}" height="${h}" viewBox="${vb}" xmlns="${NS}">${html}</svg>`;
  const pol = (r, deg) => { const a = deg * Math.PI / 180; return [+(r * Math.sin(a)).toFixed(2), +(-r * Math.cos(a)).toFixed(2)]; };
  const DEFS = `<defs>
    <linearGradient id="wGold" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#fff2c6"/><stop offset=".35" stop-color="#e6b65e"/><stop offset=".65" stop-color="#a87526"/><stop offset="1" stop-color="#f6d98f"/></linearGradient>
    <linearGradient id="wGoldV" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#fff0c2"/><stop offset=".5" stop-color="#d8a24b"/><stop offset="1" stop-color="#8a5c1c"/></linearGradient>
    <radialGradient id="wShade" cx=".5" cy=".5" r=".5"><stop offset=".55" stop-color="rgba(0,0,0,0)"/><stop offset="1" stop-color="rgba(0,0,0,.38)"/></radialGradient>
    <radialGradient id="wShine" cx=".35" cy=".25" r=".6"><stop offset="0" stop-color="rgba(255,250,230,.22)"/><stop offset="1" stop-color="rgba(255,250,230,0)"/></radialGradient>
    <radialGradient id="wRing" cx=".5" cy=".5" r=".5"><stop offset=".78" stop-color="#0b241a"/><stop offset="1" stop-color="#1c3a2c"/></radialGradient>
    <radialGradient id="wFloor" cx=".5" cy=".5" r=".5"><stop offset="0" stop-color="rgba(255,196,96,.45)"/><stop offset="1" stop-color="rgba(255,196,96,0)"/></radialGradient>
  </defs>`;
  const COLS = ['#100d12', '#7c1526', '#f3dca0', '#0f3d2d'], FACE = 170;
  // inner star wedges, and an outer number ring like the old dreidel dial: a tick for every entry and a number every 10
  const WEDGES = 24, RING = 136;
  let count = 0;
  function faceSvg(n) {
    let h = '';
    const step = 360 / WEDGES;
    for (let w = 0; w < WEDGES; w++) {
      const a0 = w * step, a1 = a0 + step, [x0, y0] = pol(RING, a0), [x1, y1] = pol(RING, a1), col = COLS[w % 4];
      h += `<path d="M0 0L${x0} ${y0}A${RING} ${RING} 0 0 1 ${x1} ${y1}Z" fill="${col}" stroke="#e9c578" stroke-width="1.1"/>`;
      h += `<text transform="rotate(${a0 + step / 2}) translate(0 -100)" text-anchor="middle" dominant-baseline="central" font-size="17" fill="${col === '#f3dca0' ? '#7a4f16' : '#f2d084'}">★</text>`;
    }
    h += `<circle r="${(RING + FACE) / 2}" fill="none" stroke="url(#wRing)" stroke-width="${FACE - RING}"/>`;
    h += `<circle r="${RING}" fill="none" stroke="#f2d084" stroke-width="2"/><circle r="${FACE - 1}" fill="none" stroke="#f2d084" stroke-width="1.5"/>`;
    const nstep = 360 / n, every = n <= 400 ? 10 : Math.ceil(n / 360) * 10;
    for (let k = 1; k <= n; k++) {
      const a = (k - 0.5) * nstep, major = k % every === 0, mid = !major && k % 5 === 0;
      const len = major ? 9 : mid ? 6 : 3.5, [x0, y0] = pol(FACE - 2, a), [x1, y1] = pol(FACE - 2 - len, a);
      h += `<line x1="${x0}" y1="${y0}" x2="${x1}" y2="${y1}" stroke="${major ? '#ffe2a0' : 'rgba(236,210,154,.6)'}" stroke-width="${major ? 1.4 : .7}"/>`;
      if (major) h += `<text transform="rotate(${a.toFixed(2)}) translate(0 -${RING + 11}) rotate(-90)" text-anchor="middle" dominant-baseline="central" font-family="Manrope, Arial, sans-serif" font-weight="800" font-size="10.5" fill="#f6dc9a">${k}</text>`;
    }
    return h + `<circle r="${FACE}" fill="url(#wShade)"/>`;
  }
  const BULBS = 24;
  let bulbs = '';
  for (let i = 0; i < BULBS; i++) { const [x, y] = pol(180, i * 360 / BULBS); bulbs += `<circle class="wb" style="--i:${i}" cx="${x}" cy="${y}" r="4.2"/>`; }
  el.innerHTML = `<div class="wstage" id="wStage">
    ${svg(DW, DH, `0 0 ${DW} ${DH}`, `${DEFS}<ellipse cx="190" cy="442" rx="150" ry="16" fill="url(#wFloor)"/>
      <path d="M176 252L160 438H220L204 252Z" fill="url(#wGoldV)"/><rect x="118" y="432" width="144" height="16" rx="8" fill="url(#wGold)"/>`, 'wback')}
    <div class="wwheel">
      ${svg(380, 380, '-200 -200 400 400', `${DEFS}<circle r="190" fill="url(#wGold)"/><circle r="171" fill="#1a0f06"/>${bulbs}`, 'wrim')}
      <div class="wface" id="wFace"></div>
      ${svg(380, 380, '-200 -200 400 400', `${DEFS}<circle r="${FACE}" fill="url(#wShine)"/><circle r="40" fill="url(#wGold)"/><circle r="33" fill="#0b0a0d"/>
        <image href="/assets/logo.png" x="-30" y="-30" width="60" height="60"/>`, 'whub')}
      <div class="wflap" id="wFlap">${svg(40, 54, '-20 -6 40 54', `${DEFS}<path d="M-15 -4H15L0 44Z" fill="url(#wGoldV)" stroke="#6b4512" stroke-width="1.4" stroke-linejoin="round"/><circle cy="6" r="5" fill="#c3142e" stroke="#ffe3a3" stroke-width="1.5"/>`, '')}</div>
    </div>
    <div class="wsign" id="wSign"><span id="wSignNum">?</span></div>
    <div class="wrav" id="wRav"><img class="wrav-body" src="/assets/img/rav-body.webp" alt=""><img class="wrav-arm" id="wArm" src="/assets/img/rav-arm.webp" alt=""></div>
  </div>`;
  const stage = $('wStage'), face = $('wFace'), flap = $('wFlap'), ravEl = $('wRav'), arm = $('wArm');
  function drawFace(n) { if (!n || n === count) return; count = n; face.innerHTML = svg(380, 380, '-200 -200 400 400', DEFS + faceSvg(n), ''); }
  drawFace(360);
  function fit() { const w = el.clientWidth, h = el.clientHeight; if (!w || !h) return; stage.style.transform = `translate(-50%,-50%) scale(${Math.min(w / DW, h / DH)})`; }
  new ResizeObserver(fit).observe(el); fit();
  await new Promise(r => { const i = ravEl.querySelector('img'); if (i.complete) r(); else { i.onload = r; i.onerror = r; setTimeout(r, 3000); } });

  // angle = clockwise wheel rotation in degrees; it always comes to rest with the pointer in the middle of a wedge
  const MAX_V = reduced ? 300 : 760;
  let mode = 'idle', angle = 0, vel = 0, landing = null, onLanded = null, settleT = 0, flapA = 0, pull = null, cheer = 0;
  let lastSlot = 0, visible = true;
  new IntersectionObserver(([e]) => { visible = e.isIntersecting; }).observe(el);
  const setMode = (m) => { mode = m; stage.classList.toggle('spinning', m === 'rev' || m === 'land'); stage.classList.toggle('won', m === 'settle' || m === 'revealed'); };
  let last = performance.now();
  (function loop(now) {
    requestAnimationFrame(loop);
    const dt = Math.min((now - last) / 1000, 0.05), t = now / 1000; last = now;
    if (!visible && mode === 'idle') return;
    if (mode === 'idle') { vel += ((reduced ? 2 : 16) - vel) * Math.min(1, dt * 1.5); angle += vel * dt; }
    else if (mode === 'rev') { vel += (MAX_V - vel) * Math.min(1, dt * 2.4); angle += vel * dt; }
    else if (mode === 'land') {
      const p = Math.min(1, (now - landing.start) / landing.dur), e = 1 - Math.pow(1 - p, 3), prev = angle;
      angle = landing.from + (landing.to - landing.from) * e; vel = (angle - prev) / Math.max(dt, 1e-3);
      if (p >= 1) { angle = landing.to; vel = 0; setMode('settle'); settleT = 0; }
    } else if (mode === 'settle') { settleT += dt; if (settleT > 0.7) { setMode('revealed'); cheer = 1; onLanded && onLanded(); onLanded = null; } }
    // the flapper clicks over every peg (one per wedge)
    const slot = Math.floor(angle / (3600 / Math.max(count, 1)));
    if (slot !== lastSlot) { lastSlot = slot; if (mode !== 'idle') { flapA = Math.min(26, 10 + vel / 40); if (mode === 'land' && vel < 500) sound.tick(); } }
    flapA *= Math.exp(-dt * (mode === 'land' ? 14 : 20));
    face.style.transform = `rotate(${angle.toFixed(3)}deg)`;
    flap.style.transform = `rotate(${(-flapA).toFixed(2)}deg)`;
    // the Rav: his hand rests on the rim; when you spin he hauls it down (twice), then dances while it turns
    let armA = 0, hop = 0, sway = 0;
    if (!reduced) {
      if (pull) {
        const p = (now - pull) / 1000;
        if (p < 1.1) { const q = p < 0.55 ? p / 0.55 : (p - 0.55) / 0.55; armA = -58 * Math.sin(Math.PI * Math.min(1, q * 1.15)) ** 1.4; sway = armA * 0.06; }
        else pull = null;
      }
      const busy = mode === 'rev' || mode === 'land', beat = t * (busy ? 7 : 3.2);
      if (!pull) { hop = Math.abs(Math.sin(beat)) * (busy ? 10 : 3); sway = Math.sin(beat) * (busy ? 3.5 : 1.5); armA = busy ? Math.sin(beat * 2) * 12 : Math.sin(t * 1.6) * 3; }
      if (mode === 'settle' || mode === 'revealed') { cheer = Math.max(0, cheer - dt * 0.35); hop += Math.abs(Math.sin(t * 6)) * 16 * (0.3 + cheer); armA = Math.sin(t * 6) * 18 * (0.4 + cheer); }
    }
    ravEl.style.transform = `translateY(${(-hop).toFixed(2)}px) rotate(${sway.toFixed(2)}deg)`;
    arm.style.transform = `rotate(${armA.toFixed(2)}deg)`;
  })(last);

  return {
    rev() { setMode('rev'); pull = performance.now(); sound.whoosh(); },
    land(number) {
      return new Promise((resolve) => {
        const v0 = Math.max(vel, 200), want = -((number - 0.5) * 360 / Math.max(count, 1));
        const durGuess = reduced ? 900 : 4600;
        let to = angle + v0 * (durGuess / 1000) / 3;
        to += (((want - to) % 360) + 360) % 360;
        landing = { from: angle, to, start: performance.now(), dur: 3 * (to - angle) / v0 * 1000 };
        onLanded = resolve; setMode('land');
      });
    },
    abort() { setMode('idle'); landing = null; pull = null; },
    idle() { setMode('idle'); landing = null; },
    setCount(n) { drawFace(n); },
  };
}

function createFallback() {
  const img = $('fallback').querySelector('img'); $('fallback').hidden = false;
  return {
    rev() { img.style.transition = 'transform 1.5s linear'; img.style.transform = 'rotate(1440deg)'; },
    land() { return new Promise(r => { img.style.transition = 'transform 2.4s cubic-bezier(.1,.7,.2,1)'; img.style.transform = 'rotate(2520deg)'; setTimeout(r, 2400); }); },
    abort() { img.style.transform = ''; }, idle() { img.style.transition = 'none'; img.style.transform = ''; }, setCount() {},
  };
}

/* Rolling number under the dreidel: races while it spins, slows as it lands, and stops on the assigned number. */
const counter = (() => {
  let timer = null, delay = 45, slowing = false;
  const els = () => [$('spinCounter'), $('wSign')].filter(Boolean);
  const num = () => ({ set textContent(v) { for (const e of [$('scNum'), $('wSignNum')]) if (e) e.textContent = v; } });
  const el = () => ({ classList: { add: (...c) => els().forEach(e => e.classList.add(...c)), remove: (...c) => els().forEach(e => e.classList.remove(...c)) } });
  const roll = () => {
    num().textContent = 1 + Math.floor(Math.random() * (state.max || 360));
    if (slowing) delay = Math.min(delay * 1.13, 380);
    timer = setTimeout(roll, delay);
  };
  return {
    start() { clearTimeout(timer); delay = reduced ? 140 : 45; slowing = false; el().classList.remove('locked'); el().classList.add('on'); if (!reduced) roll(); else num().textContent = '…'; },
    slow() { slowing = true; },
    lock(n) { clearTimeout(timer); num().textContent = n; el().classList.add('locked'); },
    hide() { clearTimeout(timer); el().classList.remove('on', 'locked'); num().textContent = '?'; },
  };
})();

let dreidel = null;
const IDLE_HINT = 'Tap the wheel to play';
const dreidelReady = createDreidel($('three')).catch((err) => { console.warn('3D unavailable, using fallback', err); return createFallback(); })
  .then(d => { dreidel = d; setHint(IDLE_HINT); return d; });
function setHint(text) { const h = $('spinHint'); h.textContent = text; if (gsap && text) gsap.fromTo(h, { opacity: 0, y: 6 }, { opacity: 0.85, y: 0, duration: 0.5 }); }

/* ───────────── campaign content ───────────── */
function setText(sel, v) { $$(sel).forEach(e => { if (v) e.textContent = v; }); }
let slideTimer = null, slideSig = '';
// list: [{img, logo?, name?}]. Restaurant slides also show that restaurant's logo and name: in the side list on wide
// screens (the highlight moves down the list as the photos change; click a name to jump to it), or a small label on phones.
function setSlides(list) {
  const sig = list.map(s => s.img + (s.logo || '') + (s.name || '')).join('|'); if (sig === slideSig) return; slideSig = sig;
  const box = $('heroSlides'), cap = $('heroCaption'), rail = $('heroRail'); clearInterval(slideTimer);
  const period = reduced ? 9000 : 5500;
  box.innerHTML = list.map(s => `<div class="slide" style="background-image:url('${esc(s.img)}')"></div>`).join('');
  document.querySelector('.hero').classList.toggle('has-slides', list.length > 0);
  const slides = [...box.children]; if (!slides.length) { cap.innerHTML = ''; rail.hidden = true; return; }
  const named = list.every(s => s.name);
  rail.hidden = !named;
  rail.style.setProperty('--period', period + 'ms');
  rail.innerHTML = named ? `<div class="rail-logo" id="railLogo"></div><ol>${list.map((s, n) => `<li><button type="button" data-slide="${n}"><span class="rn">${String(n + 1).padStart(2, '0')}</span><span class="rt">${esc(s.name)}</span><i class="rbar"></i></button></li>`).join('')}</ol>` : '';
  const items = [...rail.querySelectorAll('li')];
  const label = (s) => {
    cap.classList.remove('on');
    const lg = $('railLogo'); if (lg) lg.classList.remove('on');
    setTimeout(() => {
      cap.innerHTML = s.name ? `${s.logo ? `<img src="${esc(s.logo)}" alt="">` : ''}<span>${esc(s.name)}</span>` : '';
      if (s.name) cap.classList.add('on');
      if (lg) { lg.innerHTML = s.logo ? `<img src="${esc(s.logo)}" alt="">` : ''; if (s.logo) lg.classList.add('on'); }
    }, 450);
  };
  let i = -1;
  const show = (n) => {
    if (n === i) return;
    const prev = slides[i];
    if (prev) { prev.classList.add('out'); prev.classList.remove('on'); setTimeout(() => prev.classList.remove('out'), 2000); }
    i = n; slides[i].classList.add('on'); label(list[i]);
    items.forEach((li, k) => { li.classList.toggle('on', k === i); li.classList.toggle('past', k < i); });
    const bar = items[i] && items[i].querySelector('.rbar'); if (bar) { bar.style.animation = 'none'; void bar.offsetWidth; bar.style.animation = ''; }
  };
  const start = () => { clearInterval(slideTimer); if (slides.length > 1) slideTimer = setInterval(() => show((i + 1) % slides.length), period); };
  rail.onclick = (e) => { const b = e.target.closest('[data-slide]'); if (b) { show(+b.dataset.slide); start(); } };
  show(0); start();
  // preload the rest so each fade is clean
  list.slice(1).forEach(s => { const im = new Image(); im.src = s.img; if (s.logo) { const lg = new Image(); lg.src = s.logo; } });
}

/* buy 2 get 1 free: live countdown + a big popup once per visit */
let promoTimer;
const PROMO_TEXT = {
  b2g1: { gift: '🎁', h: 'Buy 2, get 1 FREE', s: '24 hours only', k: '24 hours only', hh: 'Buy 2,<br><em>get 1 FREE</em>',
    p: 'Spin twice and we add a <b>3rd entry free</b>, automatically. Three chances to win, for the price of two.',
    note: '🎁 <b>24 hours only:</b> buy 2, get a 3rd entry free. It’s added automatically after your 2nd.' },
  bogo: { gift: '🎁', h: 'Buy 1, get 1 FREE', s: 'Today only', k: 'Today only', hh: 'Buy 1,<br><em>get 1 FREE</em>',
    p: 'Spin once and we add a <b>2nd entry free</b>, automatically. Two chances to win, for the price of one.',
    note: '🎁 <b>Today only:</b> buy 1, get a 2nd entry free. It’s added automatically.' },
  blitz: { gift: '⚡', h: 'Every spin HALF PRICE', s: 'Next 3 hours + buy 2, get 1 free', k: 'Next 3 hours only', hh: 'Every spin<br><em>HALF PRICE</em>',
    p: 'Land on 118? Pay just <b>$59</b>. Land on 108? Just <b>$54</b>.<br>Plus buy 2 and we add a <b>3rd entry free</b>.',
    note: '⚡ <b>Half-price blitz:</b> you pay half your number. Buy 2 and get a 3rd entry free.' },
};
function promoPop(c) {
  state.blitz = !!c.blitz_active;
  state.promoBuy = c.promo_buy || 2;
  let t = PROMO_TEXT[c.blitz_active ? 'blitz' : state.promoBuy === 1 ? 'bogo' : 'b2g1'];
  if (t === PROMO_TEXT.bogo && c.promo_ends_at) {  // say when it ends: "Today until 4 PM only"
    let u = '';
    try { u = new Date(c.promo_ends_at).toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit', timeZone: 'America/New_York' }).replace(':00', ''); } catch (e) { /* old browser */ }
    if (u) { const w = `Today until ${u} only`; t = { ...t, s: w, k: w, note: t.note.replace('Today only', w) }; }
  }
  $('pbGift').textContent = t.gift; $('pbH').textContent = t.h; $('pbS').textContent = t.s;
  $('ppGift').textContent = t.gift; $('ppK').textContent = t.k; $('pp-h').innerHTML = t.hh; $('ppP').innerHTML = t.p; $('promoNote').innerHTML = t.note;
  const noClock = !c.blitz_active && state.promoBuy === 1;  // buy 1 get 1: no countdown shown
  $('ppClock').style.display = noClock ? 'none' : ''; $('pbLeft').style.display = noClock ? 'none' : '';
  $('ppGoT').textContent = 'Spin now'; state.nudge = false;
  $$('[data-promo]').forEach(el => { el.hidden = !(c.promo_active || c.blitz_active); });
  const endIso = c.blitz_active ? c.blitz_ends_at : c.promo_ends_at;
  const end = endIso ? Date.parse(endIso) : 0;
  clearInterval(promoTimer);
  if (!(c.promo_active || c.blitz_active) || !end) return;
  const tick = () => {
    const ms = end - Date.now();
    if (ms <= 0) { clearInterval(promoTimer); $$('[data-promo]').forEach(el => { el.hidden = true; }); $('promoPop').hidden = true; setTimeout(loadCampaign, 1500); return; }
    const h = Math.floor(ms / 3600000), m = Math.floor(ms / 60000) % 60, s = Math.floor(ms / 1000) % 60;
    $$('[data-promo-left]').forEach(el => { el.textContent = h ? `${h}h ${String(m).padStart(2, '0')}m` : `${m}m ${String(s).padStart(2, '0')}s`; });
  };
  tick(); promoTimer = setInterval(tick, 1000);
  let seen = false;
  try { seen = sessionStorage.getItem('promoSeen') === endIso; } catch (e) { /* storage blocked */ }
  if (seen) return;
  setTimeout(() => {
    if (!$('reveal').hidden || document.querySelector('dialog[open]') || document.body.style.overflow === 'hidden' || !$('dreidelPop').hidden) return;
    if ((state.campaign || {}).dreidel_active && dpCanSpin()) return;
    $('promoPop').hidden = false;
    try { sessionStorage.setItem('promoSeen', endIso); } catch (e) { /* storage blocked */ }
    if (gsap && !reduced) gsap.fromTo('.pp-card', { opacity: 0, scale: 0.8, y: 30 }, { opacity: 1, scale: 1, y: 0, duration: 0.6, ease: 'back.out(1.7)' });
    setTimeout(() => $('ppGo').focus({ preventScroll: true }), 50);
  }, 1500);
}
function closePromo() { $('promoPop').hidden = true; }
$$('[data-pp-close]').forEach(b => b.addEventListener('click', closePromo));
$('promoPop').addEventListener('click', (e) => { if (e.target.id === 'promoPop') closePromo(); });
document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && !$('promoPop').hidden) closePromo(); });
$('ppGo').addEventListener('click', () => {
  closePromo();
  if ($('reveal').hidden) return openCheckout();
  closeReveal(() => { $('consent').checked = false; $('consentRules').checked = false; openCheckout(); if ($('name').value && $('email').value && $('phone').value) $('next').click(); });
});
/* after a half-price blitz spin: push for the 2nd one (which also earns the free 3rd) */
function blitzNudge() {
  setTimeout(() => {
    if ($('reveal').hidden || !$('halfPop').hidden) return;
    $('ppGift').textContent = '⚡'; $('ppK').textContent = 'Don’t stop now';
    $('pp-h').innerHTML = 'Buy 1 more at half price,<br><em>get a 3rd FREE</em>';
    $('ppP').innerHTML = 'Tonight it’s <b>Buy 2, Get 1 Free</b> too! Spin once more at <b>half price</b> and we’ll add a <b>3rd entry free</b>, automatically.';
    $('ppGoT').textContent = 'Spin again at half price'; state.nudge = true;
    $('promoPop').hidden = false;
    if (gsap && !reduced) gsap.fromTo('.pp-card', { opacity: 0, scale: 0.8, y: 30 }, { opacity: 1, scale: 1, y: 0, duration: 0.6, ease: 'back.out(1.7)' });
  }, 2500);
}

function renderCampaign(c) {
  state.campaign = c;
  document.querySelectorAll('[data-promo]').forEach(el => { el.hidden = !c.promo_active; });
  promoPop(c); dreidelArrive(c); magenSetup(c); capSetup(); guessSetup(c);
  for (const k of ['presents', 'title', 'subtitle', 'intro', 'tagline', 'prize_title', 'prize_description', 'org_name']) setText(`[data-c="${k}"]`, c[k]);
  document.title = `${c.title} · ${c.org_name}`;
  // headline: one line per sentence, last line in gold italic
  const lines = (c.headline || '').split(/(?<=\.)\s+/).filter(Boolean);
  // keep each line's last two words together ("Fine Dining.") so lines break gracefully
  $('headline').innerHTML = lines.map(l => `<span class="l"><span>${esc(l).replace(/ (\S+)$/, '\u00a0$1')}</span></span>`).join('');
  const fromRestaurants = (c.restaurants || []).filter(r => r.photo).map(r => ({ img: r.photo, logo: r.logo, name: r.name }));
  const custom = (c.hero_images || []).map(u => ({ img: u }));
  setSlides(c.hero_source === 'custom' || !fromRestaurants.length ? custom : fromRestaurants);
  music.configure(c);
  $('pending').hidden = $('termsPending').hidden = !!c.prizes_confirmed;
  $('prizeKicker').textContent = c.prizes_confirmed ? 'The grand prize' : 'Proposed prize package';
  if (Array.isArray(c.prize_items) && c.prize_items.length) $('prizeItems').innerHTML = c.prize_items.map(i => `<li>${esc(i)}</li>`).join('');

  const each = String(c.dining_each || '').trim();
  const eachN = parseInt(each.replace(/[^0-9]/g, ''), 10);
  $$('[data-dine-each]').forEach(e => { e.textContent = each; });
  $('dineBadge').hidden = !each;
  $('dineTotal').textContent = eachN && c.restaurants.length ? '$' + (eachN * c.restaurants.length).toLocaleString() : '';
  const list = $('guideList');
  list.innerHTML = c.restaurants.map((r, i) => `
    <li class="dish"><span class="line"></span>
      <span class="no">${String(i + 1).padStart(2, '0')}</span>
      <div>
        ${r.photo ? `<div class="media"><img loading="lazy" src="${esc(r.photo)}" alt=""></div>` : ''}
        ${r.logo ? `<div class="logo"><img loading="lazy" src="${esc(r.logo)}" alt="${esc(r.name)} logo"></div>` : ''}
        <h3>${esc(r.name)}${each ? ` <span class="dine-chip">${esc(each)}</span>` : ''}</h3>
        ${r.location ? `<p class="loc">${esc(r.location)}</p>` : ''}
        ${r.description ? `<p class="desc">${esc(r.description)}</p>` : ''}
      </div>
    </li>`).join('');

  const t = c.transport || {};
  $('ride').hidden = t.enabled === false;
  $('ride-h').textContent = t.title || '';
  $('rideAmount').textContent = t.amount || '';
  $('rideLabel').textContent = t.amount_label || '';
  $('rideDetail').textContent = t.detail || '';
  if (t.image) $('ridePhoto').style.backgroundImage = `url("${t.image}")`;
  $('rideBrand').innerHTML = t.logo ? `<img src="${esc(t.logo)}" alt="${esc(t.brand || '')}">` : `<span class="uber-word">${esc(t.brand || '')}</span>`;
  const total = parseInt(String(t.amount || '').replace(/[^0-9]/g, ''), 10);
  const per = total && c.restaurants.length ? '$' + Math.round(total / c.restaurants.length).toLocaleString() : '';
  if (per) $('ridePer').textContent = per;
  $('rideBadge').hidden = t.enabled === false;
  if (per) $('rbPer').textContent = per;
  $('rbTotal').textContent = t.amount || '';
  const n = c.restaurants.length;
  $('cardStack').innerHTML = [n - 2, n - 1, n].filter(x => x > 0).map(i => `<figure class="gcard"><div class="g-top"><span class="g-brand">${esc(t.brand || '')}</span><span class="g-chip">Gift card</span></div><span class="g-amt">${esc(per)}</span><div class="g-foot"><span>Date night ${i}</span><span>of ${n}</span></div></figure>`).join('');

  const d = c.drawing; const bits = [];
  if (c.drawing_date) bits.push(`Drawing: ${esc(c.drawing_date)}.`);
  if (d && d.commitment) bits.push(`Drawing commitment (SHA-256): <code>${esc(d.commitment)}</code>, published ${esc(d.committed_at)} UTC. Results can be verified at <a href="/api/drawing">/api/drawing</a>.`);
  $('drawInfo').innerHTML = bits.join(' ');
  if (c.auth_text) $('authText').textContent = c.auth_text;
  if (c.marketing_text) $('marketingText').textContent = c.marketing_text;
  $$('.minAge').forEach(e => { e.textContent = c.min_age || 18; });
  $$('[data-npn]').forEach(e => { e.hidden = !c.free_entry_enabled; });
  const ph = (v, label) => v ? esc(v) : `<mark class="ph">${esc(label)}</mark>`;
  $('footLegal').innerHTML = `<p><strong>${ph(c.org_legal_name, 'Organization legal name')}</strong> · ${ph(c.org_nonprofit_status, 'Nonprofit status')} · EIN ${ph(c.org_ein, 'EIN')}</p>
    <p>${ph(c.org_address, 'Mailing address')} · ${ph(c.org_email, 'Contact email')} · ${ph(c.org_phone, 'Phone')}</p>
    ${c.campaign_number ? `<p>Campaign #${esc(c.campaign_number)}</p>` : ''}
    <p>Contributions may not be tax-deductible. Consult your tax adviser.</p>`;
  animateHeadline();
}

function renderStatus(s) {
  state.processor = s.processor || 'simulated';
  if (state.campaign && 'blitz_active' in s && !!s.blitz_active !== !!state.blitz) {
    state.campaign.blitz_active = s.blitz_active; state.campaign.blitz_ends_at = s.blitz_ends_at; promoPop(state.campaign); applyPkg();
  }
  const live = state.processor === 'stripe_live';
  $('consentNote').textContent = live ? '' : state.processor === 'stripe_test'
    ? 'Stripe test mode: no real charge. Test card 4242 4242 4242 4242, any future date, any CVC.'
    : 'Sandbox demo: no real charge occurs.';
  $$('.sandbox-pill, [data-test-only]').forEach(e => { e.hidden = live; });
  if (dreidel && dreidel.setCount) dreidel.setCount(s.max_tickets); else dreidelReady.then(d => d.setCount && d.setCount(s.max_tickets));
  state.max = s.max_tickets; state.unit = s.unit_price_cents; state.remaining = s.remaining; state.open = s.sales_open; state.closedMsg = s.sales_message;
  $$('.maxT').forEach(e => { e.textContent = s.max_tickets; });
  $$('[data-unit]').forEach(e => { e.textContent = money(s.unit_price_cents); });
  state.maxCents = Math.round(s.max_price * 100); state.cap = s.price_cap > 0 && s.price_cap < s.max_tickets ? s.price_cap : 0;
  $$('.maxPriceT').forEach(e => { e.textContent = money(state.maxCents); });
  $('maxPrice').textContent = money(state.maxCents);
  capSetup();
  $$('[data-ex]').forEach(e => { e.textContent = money(18 * s.unit_price_cents); });
  for (const id of ['remaining', 'remaining2']) tweenNumber($(id), s.remaining);
  $('mbRemaining').textContent = s.remaining;
  const claimed = s.max_tickets - s.remaining, min = (state.campaign && state.campaign.progress_min) ?? 50;
  $('claimed').hidden = claimed < Math.max(1, min);
  $('clN').textContent = claimed; $('clBar').style.width = (claimed / s.max_tickets * 100).toFixed(1) + '%';
  $$('[data-open-checkout]').forEach(b => { b.disabled = !s.sales_open || state.busy; });
  $$('.cta[data-open-checkout] > span').forEach(sp => { sp.textContent = s.sales_open ? (sp.closest('.mobile-bar') ? 'Spin' : 'Spin the Wheel') : (s.remaining ? 'Entries closed' : 'All entries claimed'); });
  if (!s.sales_open && !state.busy) setHint(s.sales_message);
}
function tweenNumber(el, to) {
  const from = parseInt(el.textContent, 10);
  if (!gsap || isNaN(from) || reduced) { el.textContent = to; return; }
  const o = { v: from }; gsap.to(o, { v: to, duration: 1.1, ease: 'power2.out', onUpdate: () => { el.textContent = Math.round(o.v); } });
}
/* ───────────── share-and-earn links ───────────── */
const referral = (() => {
  let incoming = null;  // the link this visitor arrived through
  const params = new URLSearchParams(location.search), fromUrl = (params.get('ref') || '').toLowerCase().replace(/[^a-z0-9-]/g, '').slice(0, 40);
  if (fromUrl) { store.set('ym-ref', fromUrl); params.delete('ref'); history.replaceState(null, '', location.pathname + (params.toString() ? '?' + params : '') + location.hash); }
  const code = fromUrl || store.get('ym-ref') || '';
  function fillBox(box, a, c) {
    box.hidden = false;
    box.querySelector('[data-sb-sold]').textContent = a.sold;
    box.querySelector('[data-sb-th]').textContent = a.threshold;
    const hasReward = !!a.reward;
    box.querySelector('[data-sb-of]').hidden = !hasReward;
    box.querySelector('.sb-bar').hidden = !hasReward;
    box.querySelector('[data-sb-bar]').style.width = Math.min(100, a.sold / a.threshold * 100) + '%';
    box.querySelector('[data-sb-link]').value = a.link;
    const text = `${(c && c.share_text) || 'Spin the wheel and win a year of date nights:'} ${a.link}`;
    box.querySelector('[data-sb-wa]').href = 'https://wa.me/?text=' + encodeURIComponent(text);
    let fr = box.querySelector('.sb-free');
    if (!fr) { fr = document.createElement('p'); fr.className = 'sb-free'; box.insertBefore(fr, box.querySelector('.sb-link')); }
    fr.hidden = !a.free_progress; fr.textContent = a.free_progress ? '🎟️ ' + a.free_progress : '';
    if (a.earned) box.querySelector('.sb-progress').innerHTML = `<strong>${a.sold}</strong> tickets counted. <b>You’ve earned it!</b> We’ll be in touch.`;
  }
  document.addEventListener('click', async (e) => {
    const b = e.target.closest('[data-sb-copy]'); if (!b) return;
    const inp = b.parentElement.querySelector('input');
    try { await navigator.clipboard.writeText(inp.value); } catch { inp.select(); document.execCommand && document.execCommand('copy'); }
    b.textContent = 'Copied'; setTimeout(() => { b.textContent = 'Copy'; }, 1600);
  });
  async function lookup(c) {
    if (!c) return null;
    try { const r = await fetch('/api/ambassadors/' + encodeURIComponent(c)); return r.ok ? r.json() : null; } catch { return null; }
  }
  async function init(camp) {
    const on = !!camp.referral_enabled;
    $('earn').hidden = !on;
    if (+camp.referral_free_every > 0) $$('[data-earn-lede]').forEach(e => { e.innerHTML = `🎟️ <b>For every ${+camp.referral_free_every} tickets bought through your link, you get a FREE entry!</b> It’s added automatically and emailed to you.`; });
    else if (camp.referral_reward) $$('[data-earn-lede]').forEach(e => { e.innerHTML = `Share your personal link. Reach <b>${esc(String(camp.referral_threshold))}</b> tickets (your own tickets count too) and we’ll thank you with <b>${esc(camp.referral_reward)}</b>.`; });
    $$('[data-earn-terms]').forEach(e => { e.textContent = camp.referral_terms || ''; });
    if (!on) return;
    if (code && !incoming) {
      incoming = await lookup(code);
      if (incoming) { $('refName').textContent = incoming.first_name; $('refChip').hidden = false; } else store.set('ym-ref', '');
    }
    const mine = store.get('ym-my-ref');
    if (mine) { const a = await lookup(mine); if (a) { fillBox($('earn').querySelector('[data-sharebox]'), a, camp); $('earnForm').hidden = true; } }
  }
  $('earnForm').addEventListener('submit', async (e) => {
    e.preventDefault(); $('earnErr').textContent = '';
    try {
      const r = await fetch('/api/ambassadors', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: $('earnName').value.trim(), email: $('earnEmail').value.trim() }) });
      const a = await r.json(); if (!r.ok) throw new Error(a.error || 'Please try again.');
      store.set('ym-my-ref', a.code); $('earnForm').hidden = true; fillBox($('earn').querySelector('[data-sharebox]'), a, state.campaign);
    } catch (err) { $('earnErr').textContent = err.message; }
  });
  return {
    init,
    get code() { return incoming ? incoming.code : ''; },
    showMine(a) {
      $('share').hidden = !!a;
      if (!a) { $('rEarn').hidden = true; return; }
      store.set('ym-my-ref', a.code); $('rEarn').hidden = false; fillBox($('rEarn').querySelector('[data-sharebox]'), a, state.campaign);
      const box = $('earn').querySelector('[data-sharebox]'); fillBox(box, a, state.campaign); $('earnForm').hidden = true;
    },
  };
})();

async function loadCampaign() {
  try { const r = await fetch('/api/campaign', { cache: 'no-store' }); const d = await r.json(); renderCampaign(d.campaign); renderStatus(d.status); revealSections(); referral.init(d.campaign); }
  catch { $('remaining').textContent = '—'; }
}
async function refreshStatus() { try { const r = await fetch('/api/status', { cache: 'no-store' }); if (r.ok) renderStatus(await r.json()); } catch {} }
loadCampaign();
setInterval(() => { if (!document.hidden && !state.busy) refreshStatus(); }, 12000);

/* ───────────── checkout ───────────── */
const sheet = $('sheet'), panel = $('checkout');
let lastFocus = null;
// Practice mode (?practice): plays the full spin + reveal with a made-up number. No server call, no entry, no charge.
const PRACTICE = new URLSearchParams(location.search).has('practice');
function openCheckout() {
  if (state.busy) return;
  if (PRACTICE) { runSpin({ practice: true }); return; }
  if (!state.open) { setHint(state.closedMsg); return; }
  lastFocus = document.activeElement; showStep(1); $('error').textContent = '';
  sheet.hidden = false; document.body.style.overflow = 'hidden'; updateBar();
  if (gsap) { gsap.fromTo('.sheet-backdrop', { opacity: 0 }, { opacity: 1, duration: 0.3 }); gsap.fromTo(panel, { y: 40, opacity: 0 }, { y: 0, opacity: 1, duration: 0.5, ease: 'power3.out' }); }
  setTimeout(() => (($('name').value ? $('next') : $('name')).focus()), 80);
}
function closeCheckout(restore = true) {
  if (sheet.hidden) return;
  if (restore && state.half) endHalf();
  const done = () => { sheet.hidden = true; document.body.style.overflow = ''; if (restore && lastFocus && lastFocus.focus) lastFocus.focus({ preventScroll: true }); updateBar(); };
  if (gsap) gsap.to(panel, { y: 30, opacity: 0, duration: 0.22, ease: 'power2.in', onComplete: done }); else done();
}
function showStep(n) {
  $('step1').hidden = n !== 1; $('step2').hidden = n !== 2; $('p2').classList.toggle('on', n === 2);
  if (gsap) gsap.fromTo(n === 1 ? '#step1' : '#step2', { opacity: 0, x: n === 1 ? -14 : 14 }, { opacity: 1, x: 0, duration: 0.35, ease: 'power2.out' });
}
const validEmail = (e) => /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(e);
const validPhone = (p) => /^[0-9+()\-.\s]+$/.test(p) && (p.replace(/\D/g, '').length >= 7) && (p.replace(/\D/g, '').length <= 15);
document.addEventListener('change', (e) => {
  if (e.target.name !== 'pkg') return;
  state.requestId = newId(); payment = null; $('payEl').innerHTML = ''; applyPkg();
});
$('next').addEventListener('click', () => {
  const name = $('name').value.trim(), email = $('email').value.trim(), phone = $('phone').value.trim();
  const fail = (msg, el) => { $('error').textContent = msg; el.focus(); };
  if (!name) return fail('Please enter your name.', $('name'));
  if (!validEmail(email)) return fail('Please enter a valid email address.', $('email'));
  if (!validPhone(phone)) return fail('Please enter a valid phone number.', $('phone'));
  $('error').textContent = ''; applyPkg(); showStep(2); setTimeout(() => $('consent').focus(), 50);
  preparePayment().catch(err => { $('payEl').innerHTML = ''; $('error').textContent = err.message || 'Could not load the secure card form.'; });
});

/* Stripe (test mode): card details go from the browser straight to Stripe; our server only sees ids. */
let stripeJs = null, payment = null;
function loadStripe() {
  return stripeJs || (stripeJs = new Promise((res, rej) => {
    const s = document.createElement('script'); s.src = 'https://js.stripe.com/v3/';
    s.onload = () => res(window.Stripe); s.onerror = () => { stripeJs = null; rej(new Error('Could not load the secure card form. Check your connection.')); };
    document.head.appendChild(s);
  }));
}
async function preparePayment() {
  if (!state.processor.startsWith('stripe')) { $('payEl').hidden = true; return; }
  if (payment && payment.rid === state.requestId) return;
  const box = $('payEl'); box.hidden = false; box.innerHTML = '<p class="pay-loading">Loading secure card form…</p>';
  const rid = state.requestId;
  const [StripeCtor, r] = await Promise.all([loadStripe(), fetch('/api/payment-intent', { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name: $('name').value.trim(), email: $('email').value.trim(), request_id: rid, package: pkgNow(), half_offer: state.half || undefined, dreidel: dpApplies() ? DP.prize.token : undefined }) })]);
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.error || 'Could not start the card authorization.');
  const stripe = StripeCtor(d.publishable_key);
  const elements = stripe.elements({ clientSecret: d.client_secret,
    fonts: [{ cssSrc: 'https://fonts.googleapis.com/css2?family=Manrope:wght@400;600&display=swap' }],
    appearance: { theme: 'night', variables: { colorPrimary: '#ecd29a', colorBackground: '#0d0f16', colorText: '#efe8da',
      colorDanger: '#ff9c88', fontFamily: 'Manrope, system-ui, sans-serif', borderRadius: '12px' } } });
  box.innerHTML = '';
  elements.create('payment', { layout: 'tabs' }).mount(box);
  payment = { rid, pi: d.payment_intent, stripe, elements };
}
async function authorizeCard(p) {
  if (!state.processor.startsWith('stripe')) return null;
  if (!payment || payment.rid !== state.requestId) throw new Error('The card form is still loading. Please try again.');
  const { error, paymentIntent } = await payment.stripe.confirmPayment({ elements: payment.elements, redirect: 'if_required',
    confirmParams: { return_url: location.origin + '/', payment_method_data: { billing_details: { name: p.name, email: p.email, phone: p.phone } } } });
  if (error) throw new Error(error.message || 'Your card was not authorized.');
  if (!paymentIntent || paymentIntent.status !== 'requires_capture') throw new Error('Your card was not authorized. Please try another card.');
  return payment.pi;
}
$('back').addEventListener('click', () => { $('error').textContent = ''; showStep(1); });
for (const el of [$('name'), $('email'), $('phone')]) el.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); $('next').click(); } });
sheet.addEventListener('click', (e) => { if (e.target.closest('[data-close]')) closeCheckout(); });
function trapFocus(e, container) {
  const f = [...container.querySelectorAll('button,input,a[href]')].filter(x => !x.closest('[hidden]') && !x.disabled);
  if (!f.length) return; const first = f[0], last = f[f.length - 1];
  if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
  else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
}
addEventListener('keydown', (e) => {
  if (!sheet.hidden) { if (e.key === 'Escape') closeCheckout(); if (e.key === 'Tab') trapFocus(e, panel); }
  else if (!$('halfPop').hidden) { if (e.key === 'Escape') hideHalf(); if (e.key === 'Tab') trapFocus(e, $('halfPop')); }
  else if (!$('reveal').hidden) { if (e.key === 'Escape') closeReveal(); if (e.key === 'Tab') trapFocus(e, $('reveal')); }
});
$$('[data-open-checkout]').forEach(b => b.addEventListener('click', openCheckout));
$('three').addEventListener('click', () => { if (!state.busy && $('reveal').hidden) openCheckout(); });

$('checkout').addEventListener('submit', async (e) => {
  e.preventDefault();
  if (!$('consent').checked) { $('error').textContent = 'Please confirm the payment authorization to spin.'; return; }
  if (!$('consentRules').checked) { $('error').textContent = 'Please confirm your eligibility and agree to the Official Rules.'; return; }
  const payload = { name: $('name').value.trim(), email: $('email').value.trim(), phone: $('phone').value.trim(), consent: true, consent_rules: true, marketing: $('marketing').checked, ref: referral.code, request_id: state.requestId, package: pkgNow(), half_offer: state.half || undefined, blitz: !!state.blitz, dreidel: dpApplies() ? DP.prize.token : undefined, ...guessNow() };
  const go = $('go'), label = go.querySelector('span'), txt = label.textContent;
  try {
    go.disabled = true; if (state.processor.startsWith('stripe')) label.textContent = 'Authorizing card…';
    const pi = await authorizeCard(payload);
    if (pi) payload.payment_intent = pi;
  } catch (err) { $('error').textContent = err.message; return; }
  finally { go.disabled = false; label.textContent = txt; }
  closeCheckout(false); await runSpin(payload);
});

const sleep = (ms) => new Promise(r => setTimeout(r, ms));
async function runSpin(payload) {
  state.busy = true; $$('[data-open-checkout]').forEach(b => { b.disabled = true; }); updateBar();
  const d3 = dreidel || await dreidelReady;
  $('spin').scrollIntoView({ behavior: reduced ? 'auto' : 'smooth', block: 'center' });
  if (music.autostart && !sound.userOff) sound.on();  // music starts with the spin (unless the visitor turned it off)
  setHint(''); d3.rev(); counter.start();
  let data;
  try {
    if (payload.practice) {
      await sleep(reduced ? 300 : 1500);
      const n = 1 + Math.floor(Math.random() * 360), c = state.cap && n > state.cap ? state.cap : n;
      data = { practice: true, number: n, amount: c * state.unit / 100, amount_display: money(c * state.unit), confirmation: 'PRACTICE', payment_status: 'paid' };
    } else {
    const [res] = await Promise.all([
      fetch('/api/spin', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) }),
      sleep(reduced ? 300 : 1500),
    ]);
    data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || 'We couldn’t complete your spin.');
    }
  } catch (err) {
    d3.abort(); counter.hide(); state.busy = false; setHint(IDLE_HINT);
    if (payload.one_tap) { state.requestId = newId(); payment = null; $('payEl').innerHTML = ''; }
    if (data && data.dreidel_expired && DP.prize) { dpSave(Object.assign({}, DP.prize, { used: true })); dpRender(); state.requestId = newId(); payment = null; $('payEl').innerHTML = ''; }
    await refreshStatus(); openCheckout(); showStep(2);
    if (state.half) { applyPkg(); preparePayment().catch(e2 => { $('error').textContent = e2.message || 'Could not load the secure card form.'; }); }
    $('error').textContent = err && err.message && err.message !== 'Failed to fetch' ? err.message : 'Connection problem. Please try again; you will not be charged twice.';
    return;
  }
  counter.slow();
  await d3.land(data.number);
  counter.lock(data.number);
  await sleep(reduced ? 200 : 900);
  if (state.half && !data.practice) endHalf();
  reveal(data);
  state.requestId = newId(); state.busy = false; refreshStatus();
}

/* ───────────── reveal ───────────── */
function reveal(d) {
  const shown = (d.numbers && d.numbers.length > 1) ? d.numbers.join(' & ') : String(d.number);
  counter.hide(); setHint(`Landed on № ${shown}`);
  sound.chime(); celebrate();
  const art = (state.campaign || {}).reveal_image, cap = (state.campaign || {}).reveal_caption || '';
  $('rArt').hidden = !art; if (art) { $('rArtImg').src = art; $('rArtCap').textContent = cap; $('rArtCap').hidden = !cap; }
  $('rConf').textContent = d.confirmation; $('rAuth').textContent = d.authorization_id || '—';
  const st = $('rStatus'); st.classList.remove('warn');
  if (d.payment_status === 'paid') {
    const mode = d.processor === 'stripe_live' ? '' : d.processor === 'stripe_test' ? ' (Stripe test mode)' : ' (sandbox)';
    st.textContent = d.email_status === 'sent' ? `Thank you! Donation received${mode}. Your entry confirmation is on its way to your inbox.`
      : `Thank you! Donation received${mode}. Your entry confirmation is ready.`;
  } else { st.classList.add('warn'); st.textContent = 'Your number is held, but the payment didn’t go through. Our team will contact you to complete it.'; }
  const rb = $('rBonus'), bonus = d.bonus || [];
  rb.hidden = !(bonus.length || (d.promo && d.promo.one_more));
  rb.innerHTML = bonus.length ? `🎁 <b>Bonus!</b> Buy ${(d.promo && d.promo.buy) || 2}, get 1 free: you also got entry <b>#${bonus.join(' & #')}</b>, free. It’s in your email too.`
    : '🎁 <b>Spin once more</b> and get a 3rd entry <b>FREE</b>!';
  if (d.blitz) {
    rb.hidden = false;
    rb.innerHTML = `⚡ <b>Half price!</b> You landed on <b>#${d.number}</b> and paid just <b>${d.amount_display}</b> instead of ${d.full_number_amount}.` + (bonus.length ? `<br>🎁 <b>Bonus!</b> You also got entry <b>#${bonus.join(' & #')}</b>, free.` : '');
    if (!bonus.length && d.promo && d.promo.one_more) blitzNudge();
  }
  if (d.package === 'magen') {
    const full = d.number * state.unit, paid = Math.round(d.amount * 100);
    rb.hidden = false;
    rb.innerHTML = full - paid >= 1000 ? `🛡️ <b>Spin Guard saved you ${money(full - paid)}!</b> You landed on <b>#${d.number}</b> and paid <b>${d.amount_display}</b> instead of ${money(full)}.`
      : `🛡️ <b>Spin Guard:</b> you landed on <b>#${d.number}</b>. Your donation: <b>${d.amount_display}</b>. Thank you!`;
  }
  if (d.package === 'half') {
    rb.hidden = false;
    rb.innerHTML = `🔥 <b>50% off!</b> You landed on <b>#${d.number}</b> and paid just <b>${d.amount_display}</b> instead of ${d.full_number_amount}.`;
  }
  if (d.capped && d.package === 'spin' && !d.blitz && !d.dreidel) {
    rb.hidden = false;
    rb.innerHTML = `🎉 <b>You hit the max!</b> You landed on <b>#${d.number}</b>, but you pay just <b>${d.amount_display}</b> instead of ${money(d.number * state.unit)}.`;
  }
  if (d.dreidel) {
    if (DP.prize) { dpSave(Object.assign({}, DP.prize, { used: true })); dpRender(); }
    rb.hidden = false;
    rb.innerHTML = d.dreidel.bonus && d.dreidel.bonus.length
      ? `🕎 <b>Dreidel prize!</b> You also got entry <b>#${d.dreidel.bonus.join(' & #')}</b>, free. It’s in your email too.`
      : `🕎 <b>${esc(d.dreidel.name)} prize!</b> You landed on <b>#${d.number}</b> and paid just <b>${d.amount_display}</b> instead of ${d.full_number_amount}.`;
  }
  if (d.practice) { st.textContent = 'Practice spin only: not a real entry, nothing was charged.'; rb.hidden = true; }
  guessReveal(d.guess);
  showHalfOffer(d.half_offer);
  const c = state.campaign || {};
  const myLink = d.my_link ? d.my_link.link : `${location.origin}/`;
  $('share').href = 'https://wa.me/?text=' + encodeURIComponent(`${c.share_text || 'Spin the wheel and win a year of date nights:'} ${myLink}`);
  referral.showMine(d.my_link);
  const layer = $('reveal'); layer.hidden = false; document.body.style.overflow = 'hidden'; updateBar();
  setTimeout(() => $('again').focus({ preventScroll: true }), 50);
  $('rNumber').parentElement.classList.toggle('two', shown !== String(d.number));
  if (!gsap || reduced) { $('rNumber').textContent = shown; $('rAmount').textContent = d.amount_display; return; }
  $('rNumber').textContent = '0'; $('rAmount').textContent = money(0);
  const tl = gsap.timeline();
  tl.fromTo('.reveal-backdrop', { opacity: 0 }, { opacity: 1, duration: 0.5 })
    .fromTo('.reveal-card', { opacity: 0, y: 40, scale: 0.92 }, { opacity: 1, y: 0, scale: 1, duration: 0.7, ease: 'power3.out' }, 0.1);
  if (art) tl.fromTo('.r-art', { opacity: 0, scale: 0.6, rotate: -6 }, { opacity: 1, scale: 1, rotate: 0, duration: 0.9, ease: 'back.out(1.8)' }, 0.25);
  tl.call(() => { $('rNumber').textContent = shown; }, null, 0.25);
  tl.fromTo('.big-number', { scale: 1.25 }, { scale: 1, duration: 0.9, ease: 'elastic.out(1,0.5)' });
  const amt = { v: 0 }, cents = Math.round(d.amount * 100);
  tl.to(amt, { v: cents, duration: 0.9, ease: 'power2.out', onUpdate: () => { $('rAmount').textContent = money(Math.round(amt.v / 100) * 100); }, onComplete: () => { $('rAmount').textContent = d.amount_display; } }, '<0.1');
  tl.from('.r-status, .r-meta > div, .r-actions > *', { opacity: 0, y: 12, stagger: 0.06, duration: 0.4 }, '<');
}
/* half-price second spin: 90 seconds to decide, gone if they leave the screen */
let halfTimer = null;
function stopHalfTimer() { clearInterval(halfTimer); halfTimer = null; }
function endHalf() { state.half = null; payment = null; state.requestId = newId(); $('payEl').innerHTML = ''; applyPkg(); }
function hideHalf() { stopHalfTimer(); $('halfPop').hidden = true; $('rHalf').dataset.token = ''; }
function showHalfOffer(o) {
  hideHalf();
  if (!o) return;
  $('rHalf').dataset.token = o.token; $('rHalf').dataset.card = o.card || '';
  $('rhCard').hidden = !o.card;
  if (o.card) $('rhCard').innerHTML = `One tap, no card needed: we charge your <b>${esc(o.card)}</b> half the number you land on (up to ${money(Math.floor(maxCents() / 2))}).`;
  // pops up once they've had a moment to enjoy their number
  setTimeout(() => {
    if ($('reveal').hidden || $('rHalf').dataset.token !== o.token) return;
    const pop = $('halfPop'), box = $('rHalf'); pop.hidden = false;
    const end = Date.now() + o.seconds * 1000;
    const tick = () => {
      const left = Math.max(0, Math.ceil((end - Date.now()) / 1000));
      $('rhClock').textContent = `${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')}`;
      $('rhBar').style.width = `${(left / o.seconds) * 100}%`;
      box.classList.toggle('urgent', left <= 15);
      if (!left) hideHalf();
    };
    tick(); halfTimer = setInterval(tick, 250);
    if (gsap && !reduced) { gsap.fromTo(pop, { opacity: 0 }, { opacity: 1, duration: 0.3 }); gsap.fromTo(box, { opacity: 0, scale: 0.85, y: 30 }, { opacity: 1, scale: 1, y: 0, duration: 0.6, ease: 'back.out(1.7)' }); }
    setTimeout(() => $('rhGo').focus({ preventScroll: true }), 50);
  }, 2500);
}
$('rhX').addEventListener('click', hideHalf);
$('halfPop').addEventListener('click', (e) => { if (e.target.id === 'halfPop') hideHalf(); });
$('rhGo').addEventListener('click', () => {
  const token = $('rHalf').dataset.token, card = $('rHalf').dataset.card; if (!token) return;
  hideHalf();
  if (card) {  // one tap: same card, straight to the spin
    closeReveal(() => {
      state.half = token; state.requestId = newId(); applyPkg();
      runSpin({ name: $('name').value.trim(), email: $('email').value.trim(), phone: $('phone').value.trim(), consent: true, consent_rules: true,
        marketing: $('marketing').checked, ref: referral.code, request_id: state.requestId, package: 'half', half_offer: token, one_tap: true });
    });
    return;
  }
  closeReveal(() => {
    state.half = token; state.requestId = newId(); payment = null; $('payEl').innerHTML = '';
    $('consent').checked = false; $('consentRules').checked = false;
    openCheckout(); applyPkg(); showStep(2); $('error').textContent = '';
    preparePayment().catch(err => { $('payEl').innerHTML = ''; $('error').textContent = err.message || 'Could not load the secure card form.'; });
  });
});

function closeReveal(then) {
  hideHalf();
  const layer = $('reveal');
  const done = () => { layer.hidden = true; document.body.style.overflow = ''; counter.hide(); dreidel && dreidel.idle(); setHint(state.open ? IDLE_HINT : state.closedMsg); updateBar(); then && then(); };
  if (gsap && !reduced) gsap.to('.reveal-card', { opacity: 0, y: -20, duration: 0.3, onComplete: done }); else done();
}
$('done').addEventListener('click', () => closeReveal());
$('again').addEventListener('click', () => closeReveal(() => { $('consent').checked = false; $('consentRules').checked = false; openCheckout(); }));

/* ───────────── nav, mobile bar ───────────── */
let ctaVisible = true;
function updateBar() { $('mobileBar').classList.toggle('show', !ctaVisible && sheet.hidden && $('reveal').hidden && !state.busy && state.open); }
new IntersectionObserver(([e]) => { ctaVisible = e.isIntersecting; updateBar(); }, { threshold: 0.1 }).observe($('cta'));
addEventListener('scroll', () => { $('nav').classList.toggle('scrolled', scrollY > 40); }, { passive: true });

/* ───────────── motion choreography ───────────── */
let headlineDone = false;
function animateHeadline() {
  if (!gsap || reduced || headlineDone) return; headlineDone = true;
  gsap.from('.headline .l > span', { yPercent: 110, duration: 1.1, ease: 'power4.out', stagger: 0.12, delay: 0.25 });
}
if (gsap && !reduced) {
  gsap.from('.crest', { scale: 0.7, opacity: 0, duration: 1.2, ease: 'power3.out' });
  gsap.from('.hero .kicker, .wordmark', { opacity: 0, y: 14, duration: 0.8, stagger: 0.1, delay: 0.15, ease: 'power3.out' });
  gsap.from('.ride-badge, .intro, .tagline, .pillars li, .hero-actions', { opacity: 0, y: 18, duration: 0.8, stagger: 0.08, delay: 0.75, ease: 'power3.out' });
  gsap.from('.stage', { opacity: 0, scale: 0.94, duration: 1.4, delay: 0.3, ease: 'power3.out' });
  gsap.from('.nav', { opacity: 0, y: -16, duration: 0.8, delay: 0.4 });
}
let sectionsDone = false;
function revealSections() {
  if (!gsap || !window.ScrollTrigger || reduced || sectionsDone) return; sectionsDone = true;
  gsap.registerPlugin(ScrollTrigger);
  gsap.utils.toArray('.ov-card, .section-head > *, .steps li, .facts, .play-cta').forEach(el =>
    gsap.from(el, { opacity: 0, y: 28, duration: 0.9, ease: 'power3.out', scrollTrigger: { trigger: el, start: 'top 90%' } }));
  gsap.utils.toArray('.dish').forEach((el, i) =>
    gsap.from(el, { opacity: 0, y: 36, duration: 0.9, delay: (i % 2) * 0.08, ease: 'power3.out', scrollTrigger: { trigger: el, start: 'top 92%' } }));
  gsap.from('.gcard', { opacity: 0, y: 60, rotate: 0, duration: 1.1, stagger: 0.15, ease: 'power3.out', clearProps: 'opacity,transform', scrollTrigger: { trigger: '.cards-stack', start: 'top 80%' } });
  gsap.from('.ride-copy > *', { opacity: 0, y: 30, duration: 1, stagger: 0.1, ease: 'power3.out', scrollTrigger: { trigger: '.ride', start: 'top 70%' } });
  gsap.fromTo('.ride-photo', { yPercent: -6 }, { yPercent: 6, ease: 'none', scrollTrigger: { trigger: '.ride', start: 'top bottom', end: 'bottom top', scrub: true } });
}

/* ───────────── Chanukah dreidel: one free spin for a prize ───────────── */
function dpUsable() {  // a discount / buy-1-get-1 prize that can still be applied at checkout
  const p = DP.prize;
  return !!(p && !p.used && (p.kind === 'pct' || p.kind === 'bogo') && Date.parse(p.expires_at) > Date.now());
}
const dpNextAt = (p) => (p ? (p.next_at ? Date.parse(p.next_at) : Date.parse(p.expires_at) + 22 * 3600000) : 0);
function dpCanSpin() {  // no spin yet on this device, or 24 hours have passed since the last one
  return !DP.prize || (!dpUsable() && dpNextAt(DP.prize) <= Date.now());
}
function dpApplies() {  // ... to this checkout: random-number spin, same email, no blitz running
  return dpUsable() && pkgNow() === 'spin' && !state.blitz && $('email').value.trim().toLowerCase() === (DP.prize.email || '').toLowerCase();
}
const dpLeftText = (ms) => { const s = Math.max(0, Math.floor(ms / 1000)); return `${Math.floor(s / 3600)}:${String(Math.floor(s / 60) % 60).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`; };
function dpRender() {
  const c = state.campaign || {}, btn = $('dreidelBtn'), p = DP.prize;
  clearInterval(DP.timer);
  if (dpUsable()) {
    btn.hidden = false;
    $('dbH').textContent = `🎉 Your ${p.name} prize: ${p.prize}`;
    const tick = () => {
      const ms = Date.parse(p.expires_at) - Date.now();
      if (ms <= 0) { clearInterval(DP.timer); dpRender(); applyPkg(); return; }
      $('dbS').textContent = `Use it now · expires in ${dpLeftText(ms)}`;
      if (!$('dpResult').hidden) $('dpLeft').textContent = dpLeftText(ms);
    };
    tick(); DP.timer = setInterval(tick, 1000);
  } else if (c.dreidel_active && dpCanSpin()) {
    btn.hidden = false; $('dbH').textContent = p ? 'Your next free dreidel spin is ready!' : 'Chanukah gift: spin the dreidel FREE';
    $('dbS').textContent = 'A free spin every day · win buy 1, get 1 FREE';
  } else if (c.dreidel_active && p) {
    btn.hidden = false; $('dbH').textContent = 'Chanukah dreidel: a free spin every day';
    const tick = () => {
      const ms = dpNextAt(p) - Date.now();
      if (ms <= 0) { clearInterval(DP.timer); dpRender(); return; }
      $('dbS').textContent = `Your next free spin in ${dpLeftText(ms)}`;
    };
    tick(); DP.timer = setInterval(tick, 1000);
  } else btn.hidden = true;
}
function dpShow(which) { for (const id of ['dpIntro', 'dpSpin', 'dpResult']) $(id).hidden = id !== which; }
function dpOpen() {
  const pop = $('dreidelPop');
  if (!dpCanSpin()) dpResult(DP.prize, false); else {
    dpShow('dpIntro'); $('dpErr').textContent = '';
    if (!$('dpName').value) $('dpName').value = $('name').value || (DP.prize && DP.prize.who) || ''; if (!$('dpEmail').value) $('dpEmail').value = $('email').value || (DP.prize && DP.prize.email) || '';
  }
  const odds = (state.campaign || {}).dreidel_odds || [];
  $('dpOdds').innerHTML = odds.length ? 'Chances: ' + odds.map(o => `${esc(o.name)} ${o.chance}%`).join(' · ') + '. A free spin every 24 hours. <a href="/rules" target="_blank">Official Rules</a>' : '';
  pop.hidden = false;
  if (gsap && !reduced) gsap.fromTo('.dp-card', { opacity: 0, scale: 0.85, y: 30 }, { opacity: 1, scale: 1, y: 0, duration: 0.6, ease: 'back.out(1.7)' });
  setTimeout(() => (DP.prize ? $('dpUse') : ($('dpName').value ? $('dpGo') : $('dpName'))).focus({ preventScroll: true }), 60);
}
function dpClose() { $('dreidelPop').hidden = true; }
function dpResult(p, fresh) {
  dpShow('dpResult');
  $('dpBig').textContent = p.hebrew; $('dpRh').textContent = p.name + '!';
  $('dpRk').textContent = fresh ? 'It landed on' : 'Your Chanukah dreidel landed on';
  const clock = $('dpClock'), use = $('dpUseT');
  if (p.kind === 'free') {
    $('dpRp').innerHTML = p.free_number ? `Gimel takes it all! You won a <b>FREE ticket</b>: entry <b>#${p.free_number}</b> is yours. It’s in your email too.` : 'Gimel takes it all! You won a <b>FREE ticket</b>.';
    clock.hidden = true; use.textContent = 'Spin for another ticket';
  } else if (p.used) {
    $('dpRp').innerHTML = `Your prize (<b>${esc(p.prize)}</b>) has been used. Thank you and Chanukah sameach!`; clock.hidden = true; use.textContent = 'Spin the dreidel';
  } else if (!dpUsable()) {
    $('dpRp').innerHTML = `Your prize (<b>${esc(p.prize)}</b>) has expired. You can still spin for a ticket!`; clock.hidden = true; use.textContent = 'Spin the dreidel';
  } else {
    $('dpRp').innerHTML = p.kind === 'pct' ? `You won <b>${p.pct}% off</b> your spin! Whatever number you land on, you pay ${p.pct}% less.`
      : `${p.letter === 'gimel' ? 'Gimel! ' : ''}You won <b>Buy 1, get 1 FREE</b>! Spin once and we add a <b>2nd entry free</b>.`;
    clock.hidden = false; $('dpLeft').textContent = dpLeftText(Date.parse(p.expires_at) - Date.now()); use.textContent = 'Use my prize · spin now';
  }
  const next = dpNextAt(p) - Date.now();
  if (next > 0 && !dpUsable()) $('dpRp').innerHTML += `<br><span class="small">Come back in <b>${Math.ceil(next / 3600000)} hour${Math.ceil(next / 3600000) === 1 ? '' : 's'}</b> for another free spin!</span>`;
  else if (next > 0) $('dpRp').innerHTML += '<br><span class="small">And you get another free spin tomorrow!</span>';
  if (fresh && (p.kind === 'free' || p.letter === 'gimel')) celebrate();
}
async function dpSpinAnim(letter) {
  const face = $('dpFace'), dr = $('dpDreidel'), seq = ['נ', 'ג', 'ה', 'ש'];
  dpShow('dpSpin'); dr.classList.add('spinning');
  let i = 0, delay = 70;
  const total = reduced ? 300 : 2600, start = Date.now();
  while (Date.now() - start < total) { face.textContent = seq[i++ % 4]; await sleep(delay); delay = Math.min(delay * 1.06, 260); }
  face.textContent = letter; dr.classList.remove('spinning');
  if (gsap && !reduced) await new Promise(r => gsap.fromTo(dr, { rotateZ: -18 }, { rotateZ: 0, duration: 0.6, ease: 'elastic.out(1,0.4)', onComplete: r }));
  await sleep(reduced ? 100 : 500);
}
$('dpForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const name = $('dpName').value.trim(), email = $('dpEmail').value.trim(), err = $('dpErr');
  if (!name) { err.textContent = 'Please enter your name.'; return $('dpName').focus(); }
  if (!validEmail(email)) { err.textContent = 'Please enter a valid email address.'; return $('dpEmail').focus(); }
  if (!$('dpRules').checked) { err.textContent = 'Please confirm your eligibility and agree to the Official Rules.'; return; }
  err.textContent = ''; $('dpGo').disabled = true;
  try {
    const [res] = await Promise.all([fetch('/api/dreidel', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name, email, consent_rules: true }) }), sleep(0)]);
    const d = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(d.error || 'The dreidel couldn’t spin. Please try again.');
    const p = Object.assign({}, d.result, { email, who: name });
    if (!d.already) await dpSpinAnim(p.hebrew);
    dpSave(p);
    if (!$('name').value) $('name').value = name; if (!$('email').value) $('email').value = email;
    dpResult(p, !d.already); dpRender(); applyPkg(); refreshStatus();
  } catch (ex) { dpShow('dpIntro'); err.textContent = ex.message; }
  finally { $('dpGo').disabled = false; }
});
$('dpUse').addEventListener('click', () => {
  dpClose();
  if (DP.prize && DP.prize.email) { $('email').value = DP.prize.email; if (!$('name').value) $('name').value = $('dpName').value.trim(); }
  const r = document.querySelector('input[name="pkg"][value="spin"]'); if (r && !r.checked) { r.checked = true; r.dispatchEvent(new Event('change', { bubbles: true })); }
  if (!$('reveal').hidden) return closeReveal(() => openCheckout());
  openCheckout();
});
$('dreidelBtn').addEventListener('click', () => (dpUsable() ? $('dpUse').click() : dpOpen()));
$$('[data-dp-close]').forEach(b => b.addEventListener('click', dpClose));
$('dreidelPop').addEventListener('click', (e) => { if (e.target.id === 'dreidelPop') dpClose(); });
document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && !$('dreidelPop').hidden) dpClose(); });
$('email').addEventListener('input', () => applyPkg());
function dreidelArrive(c) {
  dpRender();
  if (!c.dreidel_active || !dpCanSpin() || DP.auto) return;
  DP.auto = true;
  let seen = false;
  try { seen = sessionStorage.getItem('dreidelSeen') === '1'; } catch (e) { /* storage blocked */ }
  if (seen) return;
  setTimeout(() => {
    if (!$('reveal').hidden || !sheet.hidden || !$('promoPop').hidden || !$('halfPop').hidden) return;
    try { sessionStorage.setItem('dreidelSeen', '1'); } catch (e) { /* storage blocked */ }
    dpOpen();
  }, 1400);
}

/* ───────────── Magen spin: pay a flat amount up front, the number's amount is capped ───────────── */
/* "Call your number": a free guess with every spin, locked in before the number is drawn */
function guessSetup(c) {
  const box = $('guessBox'); box.hidden = !c.guess_enabled;
  $('guessBtn').hidden = !c.guess_enabled || !$('dreidelBtn').hidden;
  if (!c.guess_enabled) return;
  if (!$('guessBtn').dataset.wired) {
    $('guessBtn').dataset.wired = '1';
    $('guessBtn').addEventListener('click', () => setTimeout(() => { box.scrollIntoView({ block: 'center', behavior: 'smooth' }); box.classList.add('pulse'); setTimeout(() => box.classList.remove('pulse'), 1600); }, 450));
  }
  $('gbS').textContent = `Guess where you land · win up to a ${c.guess_exact_prize || '$250 gift card'}`;
  $('gRangePrize').textContent = c.guess_range_prize || '$25 gift card';
  $('gExactPrize').textContent = c.guess_exact_prize || '$250 gift card';
  $('guessExact').max = state.max;
  const size = Math.ceil(state.max / 6), wrap = $('guessRanges');
  if (wrap.dataset.max === String(state.max)) return;
  wrap.dataset.max = String(state.max); wrap.innerHTML = '';
  for (let i = 0; i < 6 && i * size + 1 <= state.max; i++) {
    const lo = i * size + 1, hi = Math.min((i + 1) * size, state.max);
    const b = document.createElement('button');
    b.type = 'button'; b.className = 'guess-r'; b.dataset.r = i + 1; b.setAttribute('role', 'radio'); b.setAttribute('aria-checked', 'false');
    b.textContent = `${lo}–${hi}`;
    b.addEventListener('click', () => {
      const on = b.getAttribute('aria-checked') !== 'true';
      wrap.querySelectorAll('.guess-r').forEach(x => x.setAttribute('aria-checked', 'false'));
      b.setAttribute('aria-checked', String(on));
    });
    wrap.appendChild(b);
  }
}
function guessNow() {
  if ($('guessBox').hidden || pkgNow() === 'half') return {};
  const r = document.querySelector('#guessRanges .guess-r[aria-checked="true"]'), x = parseInt($('guessExact').value, 10);
  return { guess_range: r ? +r.dataset.r : undefined, guess_exact: x >= 1 && x <= state.max ? x : undefined };
}
function guessReveal(g) {
  const el = $('rGuess');
  el.hidden = !g; if (!g) return;
  const called = [g.range ? `<b>${g.range[0]}–${g.range[1]}</b>` : '', g.exact ? `exactly <b>#${g.exact}</b>` : ''].filter(Boolean).join(' and ');
  el.classList.toggle('won', !!g.won);
  el.innerHTML = g.won
    ? `🎯 You called ${called}… and landed on <b>#${g.number}</b>! ${g.won === 'exact' ? '<b>EXACT HIT!</b> ' : ''}You win a <b>${esc(g.prize)}</b>! We’ll be in touch to get it to you.`
    : `🎯 You called ${called} and landed on <b>#${g.number}</b>. Not this time, so call it again on your next spin!`;
}
function magenSetup(c) {
  const on = +(c.magen_fee || 0) > 0, box = $('magenPkg');
  box.hidden = !on;
  if (!on) { const r = box.querySelector('input'); if (r.checked) { r.checked = false; document.querySelector('input[name="pkg"][value="spin"]').checked = true; applyPkg(); } return; }
  const fee = c.magen_fee * 100, cap = Math.min(c.magen_cap * 100, state.unit * state.max), ex = Math.min(300, state.max);
  $('magenFee').textContent = money(fee); $('magenCap').textContent = money(cap);
  $('magenEx').parentElement.lastChild.textContent = `, not ${money(ex * state.unit)}.`;
  $('magenEx').textContent = money(fee + Math.min(ex * state.unit, cap));
  $('magenEx').previousSibling.textContent = `. Land on ${ex}? You pay `;
}
// The banner opens checkout with Spin Guard already picked
$('capBtn').addEventListener('click', () => { if (state.cap || !magenOn()) return; const r = $('magenPkg').querySelector('input'); r.checked = true; applyPkg(); });
