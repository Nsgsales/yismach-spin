// Raffle administration. All participant-supplied values are escaped before rendering.
(() => {
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const money = (n) => '$' + Number(n || 0).toLocaleString('en-US', { minimumFractionDigits: n % 1 ? 2 : 0, maximumFractionDigits: 2 });
  const cents = (c) => money((c || 0) / 100);
  const STATUS = { paid: 'Paid', pending_capture: 'Pending', capture_failed: 'Payment failed', refunded: 'Refunded', released: 'Released', free: 'Free (mail-in)', disqualified: 'Disqualified' };
  const cellCls = (s) => s === 'free' ? 'mailin' : s;
  const S = { data: null, tx: [], mails: [], activity: [], campaign: null, drawing: null, tab: 'overview' };

  async function api(path, opts = {}) {
    const o = { ...opts, headers: { 'X-Requested-With': 'raffle-admin', ...(opts.body && !(opts.body instanceof FormData) ? { 'Content-Type': 'application/json' } : {}), ...(opts.headers || {}) }, credentials: 'same-origin' };
    if (o.body && !(o.body instanceof FormData) && typeof o.body !== 'string') o.body = JSON.stringify(o.body);
    const r = await fetch(path, o);
    const d = await r.json().catch(() => ({}));
    if (r.status === 401 && path !== '/api/admin/login') { showLogin(); throw new Error('Please sign in.'); }
    if (!r.ok) throw new Error(d.error || `Request failed (${r.status})`);
    return d;
  }
  let toastT;
  function toast(msg, bad) { const t = $('toast'); t.textContent = msg; t.classList.toggle('bad', !!bad); t.hidden = false; clearTimeout(toastT); toastT = setTimeout(() => { t.hidden = true; }, 3800); }

  /* auth */
  function showLogin() { $('shell').hidden = true; $('login').hidden = false; setTimeout(() => $('lu').focus(), 30); }
  $('loginForm').addEventListener('submit', async (e) => {
    e.preventDefault(); $('loginErr').textContent = '';
    try { await api('/api/admin/login', { method: 'POST', body: { username: $('lu').value, password: $('lp').value } }); $('lp').value = ''; boot(); }
    catch (err) { $('loginErr').textContent = err.message; }
  });
  $('logout').addEventListener('click', async () => { await api('/api/admin/logout', { method: 'POST' }).catch(() => {}); showLogin(); });

  /* tabs */
  $('tabs').addEventListener('click', (e) => { const b = e.target.closest('button[data-tab]'); if (b) go(b.dataset.tab); });
  function go(tab) {
    S.tab = tab;
    document.querySelectorAll('#tabs button').forEach(b => b.classList.toggle('on', b.dataset.tab === tab));
    document.querySelectorAll('[data-panel]').forEach(p => { p.hidden = p.dataset.panel !== tab; });
    ({ overview: loadOverview, entries: loadOverview, payments: loadTx, emails: loadMails, drawing: loadDrawing, ambassadors: loadAmb, campaign: loadCampaign, checklist: loadChecklist, activity: loadActivity }[tab])();
    history.replaceState(null, '', '#' + tab);
  }

  async function boot() {
    try { await api('/api/admin/me'); } catch { return; }
    $('login').hidden = true; $('shell').hidden = false;
    go((location.hash || '#overview').slice(1).replace(/[^a-z]/g, '') || 'overview');
  }

  /* overview + entries */
  async function loadOverview() {
    const d = S.data = await api('/api/admin');
    $('payBadge').textContent = d.payment_mode === 'live' ? 'LIVE payments' : 'Test payments';
    const camp = S.campaign || (await api('/api/admin/campaign')).campaign; S.campaign = camp;
    $('campName').textContent = camp.title;
    const c = d.counts;
    $('stats').innerHTML = [
      ['Funds raised', money(d.total), `${d.payment_mode === 'live' ? 'live' : 'test'} · max ${money(d.max_gross)}`, 'hl'],
      ['Tickets sold', `${c.paid + c.pending_capture + c.capture_failed}`, `of ${d.max_tickets}`],
      ['Free entries', c.free, c.disqualified ? `${c.disqualified} disqualified` : 'mail-in, same drawing'],
      ['Remaining', d.remaining, d.sales_open ? 'entries open' : esc(d.sales_message)],
      ['Failed payments', c.capture_failed, c.capture_failed ? 'needs attention' : 'none'],
      ['Refunded', money(d.refunded_total), `${c.refunded} ticket${c.refunded === 1 ? '' : 's'}`],
      ['Entry price', `${money(d.min_price)}–${money(d.max_price)}`, 'number × ' + money(d.unit_price_cents / 100)],
    ].map(([k, v, s, cls]) => `<div class="stat ${cls || ''}"><span>${k}</span><strong>${v}</strong><em>${s}</em></div>`).join('');
    const byNum = new Map(d.entries.filter(e => e.status !== 'released').map(e => [e.number, e]));
    const winners = new Set((S.drawing && S.drawing.winners) || []);
    let html = '';
    for (let n = 1; n <= d.max_tickets; n++) {
      const e = byNum.get(n);
      html += e ? `<button class="cell ${cellCls(e.status)}${winners.has(n) ? ' win' : ''}" data-entry="${e.id}" title="#${n} · ${esc(e.name)} · ${STATUS[e.status]}">${n}</button>`
                : `<span class="cell free" title="#${n} available">${n}</span>`;
    }
    $('grid').innerHTML = html;
    $('gridInfo').textContent = `${byNum.size} of ${d.max_tickets} numbers issued · highest issued #${d.highest_issued || '—'}`;
    renderEntries();
  }
  $('grid').addEventListener('click', (e) => { const b = e.target.closest('[data-entry]'); if (!b) return; const en = S.data.entries.find(x => x.id == b.dataset.entry); $('q').value = String(en.number); $('fStatus').value = ''; go('entries'); });
  $('refresh').addEventListener('click', () => loadOverview().then(() => toast('Updated')));

  function renderEntries() {
    if (!S.data) return;
    const q = $('q').value.trim().toLowerCase(), f = $('fStatus').value;
    const rows = S.data.entries.filter(e => (!f || e.status === f) && (!q || String(e.number) === q.replace('#', '') || `${e.name} ${e.email} ${e.phone}`.toLowerCase().includes(q)));
    $('entryRows').innerHTML = rows.map(e => `<tr>
      <td class="num"><b>#${e.number}</b></td>
      <td>${esc(e.name)}<span class="sub">${esc(e.email)}</span></td>
      <td class="num">${esc(e.phone)}</td>
      <td class="num">${e.method === 'free' ? 'Free' : money(e.amount)}${e.package && e.package !== 'spin' ? `<span class="sub">${esc(e.package_label)}</span>` : ''}${e.rules_version ? `<span class="sub" title="${esc(e.consent_text || '')}">consent ${esc(e.consent_at || '')} · rules ${esc(e.rules_version)}${e.marketing_opt_in ? ' · marketing ✓' : ''}</span>` : ''}${e.received_at ? `<span class="sub">received ${esc(e.received_at)}</span>` : ''}</td>
      <td><span class="chip ${e.status}">${e.package === 'bonus' ? 'Free (bonus)' : STATUS[e.status]}</span></td>
      <td>${e.email_status ? `<span class="chip ${e.email_status}">${e.email_status}</span>` : '<span class="sub">—</span>'}</td>
      <td class="num">${esc(e.created)}</td>
      <td class="acts">${actions(e)}</td></tr>`).join('') || '<tr><td colspan="8" class="muted">No entries match.</td></tr>';
    $('entryCount').textContent = `${rows.length} of ${S.data.entries.length} entries`;
  }
  function actions(e) {
    const b = (act, label, cls = '') => `<button class="btn sm ${cls}" data-act="${act}" data-id="${e.id}" data-n="${e.number}">${label}</button>`;
    if (e.status === 'paid') return b('resend-email', 'Resend email') + b('refund', 'Refund', 'danger');
    if (e.status === 'free') return b('resend-email', 'Resend email') + b('disqualify', 'Disqualify', 'danger');
    if (e.status === 'capture_failed' || e.status === 'pending_capture') return b('retry-capture', 'Retry payment') + b('release', 'Release number', 'danger');
    return '';
  }
  $('q').addEventListener('input', renderEntries); $('fStatus').addEventListener('change', renderEntries);
  $('entryRows').addEventListener('click', async (e) => {
    const btn = e.target.closest('[data-act]'); if (!btn) return;
    const { act, id, n } = btn.dataset;
    let body;
    if (act === 'refund') { const reason = prompt(`Refund ticket #${n}? The ticket becomes void for the drawing and the number is not re-issued.\n\nReason (optional):`); if (reason === null) return; body = { reason }; }
    if (act === 'disqualify') { const reason = prompt(`Disqualify free entry #${n}? It is removed from the drawing and the number is not re-issued.\n\nReason:`); if (reason === null) return; body = { reason }; }
    if (act === 'release' && !confirm(`Void the authorization for ticket #${n} and return the number to the pool?`)) return;
    btn.disabled = true;
    try { const r = await api(`/api/admin/entries/${id}/${act}`, { method: 'POST', body: body || {} }); toast(r.message || (act === 'resend-email' ? `Email ${r.email_status}` : 'Done'), r.ok === false); await loadOverview(); }
    catch (err) { toast(err.message, true); btn.disabled = false; }
  });

  /* check / cash payments */
  const offSum = () => {
    const fd = new FormData($('offForm')), amt = parseFloat(String(fd.get('amount') || '').replace(/[$,]/g, '')), n = parseInt(fd.get('entries'), 10);
    $('offSummary').textContent = amt > 0 && n > 0 ? `${n} entr${n === 1 ? 'y' : 'ies'} with random numbers, ${money(amt)} total.` : '';
  };
  $('offForm').addEventListener('input', offSum);
  $('addOffline').addEventListener('click', () => { $('offForm').reset(); $('offErr').textContent = ''; offSum(); S.offRid = crypto.randomUUID(); $('offDlg').showModal(); });
  $('offSubmit').addEventListener('click', async (e) => {
    e.preventDefault();
    const body = Object.fromEntries(new FormData($('offForm')).entries()); body.request_id = S.offRid;
    $('offErr').textContent = ''; $('offSubmit').disabled = true;
    try {
      const r = await api('/api/admin/offline-entries', { method: 'POST', body });
      $('offDlg').close(); toast(`Added: #${r.numbers.join(', #')}${r.email_status ? ` · email ${r.email_status}` : ' · no email sent'}`); S.data = null; await loadOverview();
    } catch (err) { $('offErr').textContent = err.message; } finally { $('offSubmit').disabled = false; }
  });

  /* mail-in (free) entries */
  $('addFree').addEventListener('click', () => { $('freeForm').reset(); $('freeErr').textContent = ''; S.freeRid = crypto.randomUUID(); S.allowDup = false; $('freeDlg').showModal(); });
  $('freeSubmit').addEventListener('click', async (e) => {
    e.preventDefault();
    const fd = new FormData($('freeForm')), body = Object.fromEntries(fd.entries());
    body.certified = fd.has('certified'); body.signed = fd.has('signed'); body.request_id = S.freeRid; body.allow_duplicate = S.allowDup;
    $('freeErr').textContent = ''; $('freeSubmit').disabled = true;
    try {
      const r = await api('/api/admin/free-entries', { method: 'POST', body });
      $('freeDlg').close(); toast(`Free entry registered: #${r.number}${r.email_status ? ` · email ${r.email_status}` : ''}`); S.data = null; await loadOverview();
    } catch (err) {
      $('freeErr').textContent = err.message;
      if (/identical free entry/.test(err.message)) { S.allowDup = true; $('freeErr').textContent += ' Click Register again to confirm.'; }
    } finally { $('freeSubmit').disabled = false; }
  });

  /* payments */
  async function loadTx() { S.tx = (await api('/api/admin/transactions')).transactions; renderTx(); }
  function renderTx() {
    const q = $('tq').value.trim().toLowerCase(), k = $('tKind').value, st = $('tStatus').value;
    const rows = S.tx.filter(t => (!k || t.kind === k) && (!st || t.status === st) && (!q || `${t.provider_ref} ${t.email} ${t.number} ${t.request_id}`.toLowerCase().includes(q.replace('#', ''))));
    $('txRows').innerHTML = rows.map(t => `<tr><td class="num">${esc(t.created)}</td><td>${esc(t.kind)}</td><td><span class="chip ${t.status}">${esc(t.status)}</span></td>
      <td class="num">${cents(t.amount_cents)}</td><td class="num">${t.number ? '#' + t.number : '—'}</td><td>${esc(t.email || '')}</td><td class="mono">${esc(t.provider_ref || '—')}</td><td>${esc(t.message || '')}</td></tr>`).join('') || '<tr><td colspan="8" class="muted">No transactions.</td></tr>';
  }
  ['tq', 'tKind', 'tStatus'].forEach(id => $(id).addEventListener('input', renderTx));

  /* emails */
  async function loadMails() { S.mails = (await api('/api/admin/emails')).emails; renderMails(); }
  function renderMails() {
    const q = $('eq').value.trim().toLowerCase(), st = $('eStatus').value;
    const rows = S.mails.filter(m => (!st || m.status === st) && (!q || `${m.to_addr} ${m.number}`.toLowerCase().includes(q.replace('#', ''))));
    $('mailRows').innerHTML = rows.map(m => `<tr><td class="num">${esc(m.created)}</td><td>${esc(m.to_addr)}</td><td class="num">${m.number ? '#' + m.number : '—'}</td><td>${esc(m.subject)}</td>
      <td><span class="chip ${m.status}">${esc(m.status)}</span>${m.error ? `<span class="sub">${esc(m.error)}</span>` : ''}</td>
      <td class="acts"><button class="btn sm" data-preview="${m.id}">Preview</button>${m.entry_id ? `<button class="btn sm" data-resend="${m.entry_id}">Resend</button>` : ''}</td></tr>`).join('') || '<tr><td colspan="6" class="muted">No emails yet.</td></tr>';
  }
  ['eq', 'eStatus'].forEach(id => $(id).addEventListener('input', renderMails));
  $('mailRows').addEventListener('click', async (e) => {
    const p = e.target.closest('[data-preview]'), r = e.target.closest('[data-resend]');
    if (p) { const m = await api(`/api/admin/emails/${p.dataset.preview}`); const f = document.createElement('iframe'); f.setAttribute('sandbox', ''); f.srcdoc = m.body_html; $('modalBody').replaceChildren(f); $('modal').showModal(); }
    if (r) { try { const d = await api(`/api/admin/entries/${r.dataset.resend}/resend-email`, { method: 'POST', body: {} }); toast(`Email ${d.email_status}`); loadMails(); } catch (err) { toast(err.message, true); } }
  });

  /* drawing */
  async function loadDrawing() {
    const d = await api('/api/admin/drawing'); S.drawing = d.drawing;
    const card = $('drawCard'), dr = d.drawing;
    if (!dr) {
      card.innerHTML = `<h3>No drawing yet</h3><p class="muted">${d.eligible} paid ticket${d.eligible === 1 ? '' : 's'} eligible. Publish a commitment before entries close.</p><button class="btn primary" id="commit">Publish drawing commitment</button>`;
    } else if (!dr.drawn_at) {
      card.innerHTML = `<h3>Commitment published</h3><dl class="kv"><dt>Commitment (SHA-256)</dt><dd class="mono">${esc(dr.commitment)}</dd><dt>Published</dt><dd>${esc(dr.committed_at)} UTC</dd><dt>Eligible now</dt><dd>${d.eligible} paid tickets</dd><dt>Entries</dt><dd>${d.sales_open ? 'Still open: close entries before drawing.' : 'Closed'}</dd></dl>
        <div class="row"><label>Public entropy value (announced in advance)<input id="entropy" placeholder="e.g. NY Numbers Midday 2026-12-21: 4 7 1"></label><button class="btn primary" id="draw" ${d.sales_open ? 'disabled' : ''}>Draw winner${S.campaign && S.campaign.winners > 1 ? 's' : ''}</button></div>`;
    } else {
      card.innerHTML = `<h3>Winner${dr.winners.length > 1 ? 's' : ''} drawn</h3>
        <div class="stats">${dr.winner_entries.map(w => `<div class="stat hl"><span>Ticket</span><strong>#${w.number}</strong><em>${esc(w.name)} · ${esc(w.email)} · ${esc(w.phone)}</em></div>`).join('')}</div>
        <dl class="kv"><dt>Drawn</dt><dd>${esc(dr.drawn_at)} UTC</dd><dt>Commitment</dt><dd class="mono">${esc(dr.commitment)}</dd><dt>Revealed seed</dt><dd class="mono">${esc(dr.seed)}</dd>
        <dt>Public entropy</dt><dd>${esc(dr.public_entropy)}</dd><dt>Eligible list hash</dt><dd class="mono">${esc(dr.eligible_hash)}</dd><dt>Algorithm</dt><dd class="small">${esc(dr.algorithm)}</dd></dl>
        <a class="btn" href="/api/drawing" target="_blank" rel="noopener">Public verification data ↗</a>`;
    }
    const cm = $('commit'); if (cm) cm.onclick = async () => { if (!confirm('Publish the drawing commitment now? This cannot be undone.')) return; try { await api('/api/admin/drawing/commit', { method: 'POST', body: {} }); toast('Commitment published'); loadDrawing(); } catch (err) { toast(err.message, true); } };
    const dw = $('draw'); if (dw) dw.onclick = async () => { const v = $('entropy').value.trim(); if (!v) { toast('Enter the public entropy value first.', true); return; } if (!confirm('Run the drawing now? It can only be done once.')) return; try { await api('/api/admin/drawing/draw', { method: 'POST', body: { public_entropy: v } }); toast('Drawing complete'); loadDrawing(); } catch (err) { toast(err.message, true); } };
  }

  /* campaign settings */
  const F = (label, key, type = 'text', help = '') => `<label>${label}${type === 'textarea' ? `<textarea data-k="${key}"></textarea>` : `<input type="${type}" data-k="${key}">`}${help ? `<p class="help">${help}</p>` : ''}</label>`;
  async function loadCampaign() {
    const d = await api('/api/admin/campaign'); S.campaign = d.campaign; const st = d.status; S.maxLoaded = st.max_tickets;
    const c = d.campaign;
    $('campForm').innerHTML = `
      <fieldset><legend>Branding</legend><div class="fgrid">
        ${F('Organization', 'org_name')}${F('“Presents” line', 'presents')}${F('Campaign name', 'title')}${F('Subtitle', 'subtitle')}</div>
        <div class="fgrid" style="margin-top:14px">${F('Main headline', 'headline', 'textarea', 'Each sentence becomes its own line; the last line is set in gold.')}${F('Introduction', 'intro', 'textarea')}${F('Tagline', 'tagline', 'textarea')}${F('WhatsApp share text', 'share_text', 'textarea')}</div></fieldset>
      <fieldset><legend>Prize</legend><div class="fgrid">${F('Prize heading', 'prize_title')}${F('Prize description', 'prize_description', 'textarea')}${F('Amount at each restaurant', 'dining_each', 'text', 'e.g. $300 (shown on the top badge and on each restaurant). Leave blank to hide.')}<label>Prize highlights (one per line)<textarea id="prizeItemsF">${esc((c.prize_items || []).join('\n'))}</textarea></label></div>
        <label style="margin-top:16px">Top-of-page slideshow shows<select data-k="hero_source"><option value="restaurants">Each restaurant’s photo and logo (from the list below)</option><option value="custom">The custom slides below</option></select></label>
        <p class="help" style="margin-top:12px">Custom slides (dishes fade in and out behind the headline; use restaurant photos with permission)</p><div class="fgrid">${[0,1,2,3,4,5,6,7].map(i => imgField(`Slide ${i + 1}`, `hs:${i}`, (c.hero_images || [])[i])).join('')}</div><div class="fgrid" style="margin-top:14px">${imgField('Prize image', 'prize_image', c.prize_image)}${imgField('Picture on the number-reveal card (e.g. the Rav, “בשמחה תמיד”)', 'reveal_image', c.reveal_image)}</div>
        <div class="fgrid" style="margin-top:10px">${F('Caption under that picture (optional)', 'reveal_caption')}</div>
        <label class="check" style="margin-top:14px"><input type="checkbox" data-k="prizes_confirmed"> Restaurant participation and prize terms are confirmed (hides the “subject to confirmation” notice)</label></fieldset>
      <fieldset><legend>Share &amp; earn links</legend>
        <p class="help" style="margin-top:0">Every donor gets a personal link after spinning, and anyone can get one in the “Share your link” section. The Ambassadors tab tracks how many paid entries came through each link. Leave the reward blank to track only; fill it in to show the reward and progress publicly.</p>
        <label class="check"><input type="checkbox" data-k="referral_enabled"> Offer personal share links</label>
        <div class="fgrid" style="margin-top:14px">${F('Reward (optional; blank = tracking only)', 'referral_reward', 'text', 'e.g. A Tomahawk steak from Gourmet Glatt')}${F('Entries needed for the reward', 'referral_threshold', 'number')}</div>
        <label style="margin-top:14px">Reward terms (shown under the share box)<textarea data-k="referral_terms"></textarea></label></fieldset>
      <fieldset><legend>Background music</legend>
        <p class="help" style="margin-top:0">Music starts only when a visitor taps the speaker button (browsers block music that plays by itself). A YouTube song plays in YouTube’s own small player, which stays visible, as YouTube requires. Upload an audio file only if the organization has the rights to it.</p>
        <div class="fgrid"><label>Music<select data-k="music_source"><option value="youtube">A YouTube video</option><option value="upload">An uploaded audio file</option><option value="off">No music</option></select></label>
        <label class="check" style="align-self:end"><input type="checkbox" data-k="music_autostart"> Start the music when the dreidel starts spinning</label>
        ${F('YouTube link', 'music_youtube', 'text', 'Paste the video link, e.g. https://www.youtube.com/watch?v=…')}${F('Song title shown in the player', 'music_title')}</div>
        <div style="margin-top:14px" class="audiofield" id="musicField"></div></fieldset>
      <fieldset><legend>Restaurants &amp; sponsors</legend><div class="rlist" id="rlist"></div><button type="button" class="btn" id="addR" style="margin-top:12px">+ Add restaurant</button></fieldset>
      <fieldset><legend>Transportation</legend>
        <label class="check"><input type="checkbox" data-t="enabled"> Show the transportation section</label>
        <div class="fgrid" style="margin-top:14px">
          <label>Section title<input data-t="title"></label><label>Amount<input data-t="amount"></label><label>Amount label<input data-t="amount_label"></label><label>Brand name<input data-t="brand"></label></div>
        <label style="margin-top:14px">Detail<textarea data-t="detail"></textarea></label>
        <div class="fgrid" style="margin-top:14px">${imgField('Brand logo (use official assets with permission)', 't:logo', c.transport.logo)}${imgField('Background image', 't:image', c.transport.image)}</div></fieldset>
      <fieldset><legend>Entries &amp; schedule</legend><div class="fgrid">
        <label>Number of entries<input type="number" min="1" max="5000" id="maxTickets" value="${st.max_tickets}"><p class="help">Numbers 1–N. Cannot go below the highest number issued.</p></label>
        <label>Donation per number ($)<input type="number" min="0.01" step="0.01" id="unitPrice" value="${(c.unit_price_cents / 100).toFixed(2)}"><p class="help">Donation = number × this. Locked once entries are issued.</p></label>
        <label>Number of winners<input type="number" min="1" max="100" data-k="winners"></label>
        <label>Drawing date (shown publicly)<input data-k="drawing_date" placeholder="e.g. Sunday, December 21, 2026"></label>
        <label>Show the “entries claimed” bar from<input type="number" min="0" data-k="progress_min"><p class="help">Hidden until this many entries are claimed, so early numbers don’t look small.</p></label>
        <label>Entries open<input type="datetime-local" data-k="start_at"></label>
        <label>Entries close<input type="datetime-local" data-k="end_at"></label>
        <label>Free-entry promo: buy how many to get 1 free<input type="number" min="1" max="10" data-k="promo_buy"><p class="help">2 = buy 2 get 1 free. 1 = buy 1 get 1 free.</p></label>
        <label>Free-entry promo: how many free<input type="number" min="1" max="10" data-k="promo_get"><p class="help">Free entries for each group bought: buy 2 (above) + 4 here = buy 2 get 4 free.</p></label>
        <label>Free-entry promo: most free entries in total<input type="number" min="0" max="360" data-k="promo_free_cap"><p class="help">The promotion stops giving free entries after this many (0 = no limit).</p></label>
        <label>Free-entry promo: starts<input type="datetime-local" data-k="promo_start"><p class="help">Every paid online entry (or every 2, per the setting above) in this window earns a free bonus entry. Clear both to turn it off.</p></label>
        <label>Free-entry promo: ends<input type="datetime-local" data-k="promo_end"></label>
        <label class="check" style="margin-top:6px"><input type="checkbox" data-k="guess_enabled"> “Call your number”: free guess with every spin (pick a range, or an exact number)</label>
        <label>Call your number: range prize<input data-k="guess_range_prize" maxlength="120"></label>
        <label>Call your number: exact-number prize<input data-k="guess_exact_prize" maxlength="120"></label>
        <label>Price cap: the most any spin costs ($)<input type="number" min="0" max="100000" data-k="price_cap"><p class="help">Numbers above this pay this amount. 0 turns it off. At $180 or less, the fixed $180 option is hidden.</p></label>
        <label>Free entry for every N tickets sold through someone's link<input type="number" min="0" max="50" data-k="referral_free_every"><p class="help">The link owner gets a free entry automatically, by email. Only counts other people's tickets. 0 turns it off.</p></label>
        <label>Spin Guard: up-front amount ($)<input type="number" min="0" max="360" data-k="magen_fee"><p class="help">Checkout option: pay this up front and the number never costs more than the cap below. 0 turns it off.</p></label>
        <label>Spin Guard: cap on the number ($)<input type="number" min="1" max="360" data-k="magen_cap"></label>
        <label>Chanukah dreidel: starts<input type="datetime-local" data-k="dreidel_start"><p class="help">Everyone can spin a free dreidel once (per email) for a prize: Gimel buy 1 get 1 free, Hei 50% off, Shin 30% off, Nun 20% off. Clear both to turn it off.</p></label>
        <label>Chanukah dreidel: ends<input type="datetime-local" data-k="dreidel_end"><p class="help">Prizes won near the end can still be used for 2 hours.</p></label>
        <label>Half-price 2nd spin: starts<input type="datetime-local" data-k="half_start"><p class="help">Right after a full-price spin, the donor gets 90 seconds to spin again and pay half their number. Clear the start to turn it off.</p></label>
        <label>Half-price 2nd spin: ends<input type="datetime-local" data-k="half_end"><p class="help">Leave blank to keep it running.</p></label></div>
        <p class="help" id="grossHelp"></p>
        <label class="check" style="margin-top:10px"><input type="checkbox" data-k="sales_paused"> Pause entries</label></fieldset>
      <fieldset><legend>Organization &amp; legal information</legend>
        <p class="legal-note">Leave a field blank until it is verified. Blank fields appear on the site as highlighted placeholders, never as made-up information.</p>
        <div class="fgrid">${F('Full legal name', 'org_legal_name')}${F('Nonprofit status (once verified)', 'org_nonprofit_status', 'text', 'e.g. a New York not-for-profit corporation, tax-exempt under 501(c)(3)')}${F('Federal EIN', 'org_ein')}
        ${F('Physical mailing address', 'org_address', 'text', 'Also used as the mail-in entry address.')}${F('Contact email', 'org_email', 'email')}${F('Contact telephone', 'org_phone', 'tel')}</div>
        <div class="fgrid" style="margin-top:14px">${F('Purpose of the campaign', 'campaign_purpose', 'textarea')}</div></fieldset>
      <fieldset><legend>Giveaway rules</legend><div class="fgrid">
        ${F('Campaign identification number', 'campaign_number', 'text', 'Required on every mail-in entry.')}${F('Rules version', 'rules_version', 'text', 'Recorded with every entry’s consent. Change it whenever the rules change.')}
        ${F('Minimum age', 'min_age', 'number')}${F('Eligible locations', 'eligible_regions', 'text', 'e.g. the State of New York, as approved by counsel')}
        ${F('Entries per person (0 = no limit)', 'entries_per_person', 'number', 'Applies equally to donation and free entries.')}${F('Free mail-in entries per person (0 = no limit)', 'mailin_per_person', 'number', 'Same email, or same name and street address.')}${F('Days for winner to respond', 'claim_days', 'number')}
        ${F('Drawing procedure', 'drawing_method', 'text', 'e.g. conducted live and in public view at …')}${F('County for disputes (New York)', 'governing_county')}
        ${F('Prize approximate retail value (ARV)', 'prize_arv')}</div>
        <div class="fgrid" style="margin-top:14px">${F('Excluded people', 'exclusions', 'textarea', 'Blank uses the standard exclusion (sponsor staff, volunteers and their families).')}${F('Gift card conditions', 'prize_terms', 'textarea', 'Issuer, face values, expiration dates, reservations, transportation credit terms, geographic limits.')}${F('Source of the prizes', 'prize_source', 'textarea')}${F('Record retention (privacy policy)', 'privacy_retention', 'textarea')}</div>
        <label class="check" style="margin-top:14px"><input type="checkbox" data-k="free_entry_enabled"> Free mail-in entry is offered (shows the No Purchase Necessary disclaimer and the free-entry form)</label>
        <label class="check" style="margin-top:8px"><input type="checkbox" data-k="winner_anonymous_allowed"> The winner may choose to be announced as “Anonymous”</label></fieldset>
      <fieldset><legend>Consent wording</legend><div class="fgrid">
        ${F('Payment authorization', 'auth_language', 'textarea', 'Placeholders: {org} {min} {max}. Shown with an unchecked checkbox before payment; saved with each entry.')}${F('Optional marketing consent', 'marketing_consent_text', 'textarea', 'Separate, unchecked, and never required. Placeholder: {org}')}</div></fieldset>
      <fieldset><legend>Rules &amp; policy pages</legend>
        <p class="help" style="margin-top:0">Leave blank to use the generated drafts at <a href="/rules" target="_blank">/rules</a>, <a href="/free-entry" target="_blank">/free-entry</a>, <a href="/privacy" target="_blank">/privacy</a> and <a href="/terms" target="_blank">/terms</a>. To use counsel’s final text, paste it here: a blank line separates paragraphs, and a line starting with # is a heading.</p>
        <div class="fgrid">${F('Official Rules (replaces the draft)', 'official_rules', 'textarea')}${F('Free entry instructions (replaces the draft)', 'free_entry_instructions', 'textarea')}${F('Privacy Policy (replaces the draft)', 'privacy_policy', 'textarea')}${F('Terms and Conditions (replaces the draft)', 'terms_text', 'textarea')}</div>
        <label style="margin-top:14px">Winner announcement (shown on /winners after the drawing, with the winner’s permission)<textarea data-k="winner_info"></textarea></label></fieldset>
      <fieldset><legend>Approvals</legend><div class="fgrid">
        <label>Legal approval (rules, structure, free entry)<select data-k="legal_approval_status"><option value="not_started">Not started</option><option value="in_review">In review with counsel</option><option value="approved">Approved by counsel</option></select></label>
        <label>Payment processor approval (Stripe)<select data-k="processor_approval_status"><option value="not_started">Not started</option><option value="in_review">Requested</option><option value="approved">Approved in writing</option></select></label></div>
        <p class="help">Until legal approval is marked, the rules pages and the free-entry form show a “Draft pending legal review” notice. Payments stay in test mode regardless; switching to live payments is a separate code change.</p></fieldset>
      <fieldset><legend>Alerts for the team</legend>
        <label>Send a copy of every new entry to<input data-k="notify_emails" placeholder="name@example.com, another@example.com"></label>
        <p class="help">Each donation and each registered mail-in entry sends a short alert: number, amount, name, contact details, which share link it came through, and running totals. Separate several addresses with commas. Requires the email settings (Gmail app password) on the server.</p></fieldset>
      <fieldset><legend>Confirmation email</legend>
        <label>Subject<input data-k="email_subject"></label>
        <label style="margin-top:14px">Body<textarea data-k="email_body" style="min-height:180px"></textarea></label>
        <p class="help">Placeholders: {name} {number} {amount} {confirmation} {campaign} {org} {drawing_date}</p></fieldset>`;
    document.querySelectorAll('#campForm [data-k]').forEach(el => { const v = c[el.dataset.k]; if (el.type === 'checkbox') el.checked = !!v; else el.value = v ?? ''; });
    document.querySelectorAll('#campForm [data-t]').forEach(el => { const v = c.transport[el.dataset.t]; if (el.type === 'checkbox') el.checked = v !== false; else el.value = v ?? ''; });
    S.rest = c.restaurants.map(r => ({ ...r })); renderRest(); S.musicUrl = c.music_url || ''; renderMusic();
    $('legalBadge').hidden = c.legal_approval_status === 'approved';
    $('addR').onclick = () => { S.rest.push({ name: '', location: '', description: '', logo: '', photo: '' }); renderRest(); };
    const gross = () => { const n = +$('maxTickets').value || 0, u = Math.round((+$('unitPrice').value || 0) * 100); $('grossHelp').textContent = `Donations of ${cents(u)}–${cents(u * n)} · maximum gross proceeds ${cents(u * n * (n + 1) / 2)}`; };
    $('maxTickets').oninput = gross; $('unitPrice').oninput = gross; gross();
  }
  function renderMusic() {
    const u = S.musicUrl;
    $('musicField').innerHTML = `<span class="help" style="display:block;margin:0 0 6px">Uploaded audio file (MP3, M4A or OGG, up to 20 MB)</span>${u ? `<audio controls preload="none" src="${esc(u)}" style="width:100%;max-width:420px"></audio>` : '<span class="none">No file uploaded</span>'}
      <div style="margin-top:8px;display:flex;gap:8px"><label class="btn sm">Upload audio<input type="file" accept="audio/mpeg,audio/mp4,audio/ogg,.mp3,.m4a,.ogg" hidden data-audio></label>${u ? '<button type="button" class="btn sm" data-audio-clear>Remove</button>' : ''}</div>`;
  }
  function imgField(label, key, val) {
    return `<div class="imgfield" data-img="${key}"><span class="help" style="flex-basis:100%;margin:0">${label}</span>${val ? `<img src="${esc(val)}" alt="">` : '<span class="none">No image</span>'}
      <input type="hidden" value="${esc(val || '')}"><label class="btn sm">Upload<input type="file" accept="image/png,image/jpeg,image/webp" hidden></label>${val ? '<button type="button" class="btn sm" data-clear>Remove</button>' : ''}</div>`;
  }
  function renderRest() {
    $('rlist').innerHTML = S.rest.map((r, i) => `<div class="ritem" data-i="${i}">
      <div class="ritem-h"><strong>${String(i + 1).padStart(2, '0')} · ${esc(r.name) || 'New restaurant'}</strong><span><button type="button" class="btn sm" data-mv="-1">↑</button> <button type="button" class="btn sm" data-mv="1">↓</button> <button type="button" class="btn sm danger" data-rm>Remove</button></span></div>
      <div class="fgrid"><label>Name<input data-r="name" value="${esc(r.name)}"></label><label>Location<input data-r="location" value="${esc(r.location)}"></label></div>
      <label>Description<textarea data-r="description">${esc(r.description)}</textarea></label>
      <div class="fgrid">${imgField('Official logo (with permission)', 'r:logo', r.logo)}${imgField('Photo (with permission)', 'r:photo', r.photo)}</div></div>`).join('');
  }
  $('campForm').addEventListener('input', (e) => { const it = e.target.closest('.ritem'); if (it && e.target.dataset.r) S.rest[it.dataset.i][e.target.dataset.r] = e.target.value; });
  $('campForm').addEventListener('click', (e) => {
    const it = e.target.closest('.ritem');
    if (it && e.target.closest('[data-rm]')) { if (confirm('Remove this restaurant?')) { S.rest.splice(+it.dataset.i, 1); renderRest(); } }
    const mv = e.target.closest('[data-mv]');
    if (it && mv) { const i = +it.dataset.i, j = i + +mv.dataset.mv; if (j >= 0 && j < S.rest.length) { [S.rest[i], S.rest[j]] = [S.rest[j], S.rest[i]]; renderRest(); } }
    if (e.target.closest('[data-audio-clear]')) { S.musicUrl = ''; renderMusic(); }
    const clr = e.target.closest('[data-clear]');
    if (clr) setImg(clr.closest('[data-img]'), '');
  });
  $('campForm').addEventListener('change', async (e) => {
    if (e.target.type !== 'file' || !e.target.files[0]) return;
    if (e.target.hasAttribute('data-audio')) {
      const fd = new FormData(); fd.append('file', e.target.files[0]);
      try { toast('Uploading…'); const r = await api('/api/admin/upload', { method: 'POST', body: fd }); S.musicUrl = r.url; renderMusic(); toast('Audio uploaded. Choose “An uploaded audio file” and save.'); } catch (err) { toast(err.message, true); }
      return;
    }
    const box = e.target.closest('[data-img]'), fd = new FormData(); fd.append('file', e.target.files[0]);
    try { const r = await api('/api/admin/upload', { method: 'POST', body: fd }); setImg(box, r.url); toast('Image uploaded. Save to apply.'); } catch (err) { toast(err.message, true); }
  });
  function setImg(box, url) {
    const key = box.dataset.img, it = box.closest('.ritem');
    if (it) { S.rest[it.dataset.i][key.slice(2)] = url; renderRest(); return; }
    const parent = box.parentElement, label = box.querySelector('.help').textContent;
    box.outerHTML = imgField(label, key, url); void parent;
  }
  $('saveCampaign').addEventListener('click', async () => {
    const body = {}, transport = {};
    document.querySelectorAll('#campForm [data-k]').forEach(el => { body[el.dataset.k] = el.type === 'checkbox' ? el.checked : el.value; });
    document.querySelectorAll('#campForm [data-t]').forEach(el => { transport[el.dataset.t] = el.type === 'checkbox' ? el.checked : el.value; });
    const imgVal = (k) => { const b = document.querySelector(`#campForm [data-img="${k}"] input[type=hidden]`); return b ? b.value : ''; };
    body.prize_image = imgVal('prize_image'); body.reveal_image = imgVal('reveal_image'); body.hero_images = [0,1,2,3,4,5,6,7].map(i => imgVal(`hs:${i}`)).filter(Boolean); body.prize_items = $('prizeItemsF').value.split('\n'); transport.logo = imgVal('t:logo'); transport.image = imgVal('t:image');
    body.transport = transport; body.restaurants = S.rest; body.music_url = S.musicUrl || ''; body.winners = parseInt(body.winners, 10) || 1;
    body.unit_price_cents = Math.round(parseFloat($('unitPrice').value) * 100);
    for (const k of ['min_age', 'entries_per_person', 'mailin_per_person', 'promo_buy', 'promo_get', 'promo_free_cap', 'price_cap', 'referral_free_every', 'magen_fee', 'magen_cap', 'claim_days', 'referral_threshold', 'progress_min']) { body[k] = parseInt(body[k], 10); if (Number.isNaN(body[k])) delete body[k]; }
    try {
      const newMax = parseInt($('maxTickets').value, 10);
      if (newMax !== S.maxLoaded) await api('/api/admin/settings', { method: 'POST', body: { max_tickets: newMax } });
      await api('/api/admin/campaign', { method: 'PUT', body }); S.data = null; S.campaign = null;
      toast('Campaign saved'); loadCampaign();
    } catch (err) { toast(err.message, true); }
  });

  /* ambassadors (share-and-earn links) */
  const REWARD = { none: '—', earned: 'Reward due', fulfilled: 'Reward given' };
  async function loadAmb() {
    const d = await api('/api/admin/ambassadors'); S.amb = d; loadShare(); blastPrefill().then(() => blastStatus()); loadSum(); loadPush(); loadGuess(); loadWa(); loadUnsub();
    $('ambIntro').textContent = `${d.ambassadors.length} personal links. Counts are paid entries made by other people through each link (a person’s own entries don’t count). Donors get a link automatically after they spin; you can also create one here for a volunteer.${d.reward ? ` Public reward: ${d.reward} at ${d.threshold} entries.` : ' No reward is shown publicly.'}`;
    renderAmb();
  }
  function renderAmb() {
    if (!S.amb) return;
    const q = $('ambQ').value.trim().toLowerCase(), th = S.amb.threshold;
    const rows = S.amb.ambassadors.filter(a => !q || `${a.name} ${a.email} ${a.code}`.toLowerCase().includes(q));
    $('ambRows').innerHTML = rows.map(a => {
      const st = a.reward_status === 'none' && a.earned ? 'earned' : a.reward_status;
      return `<tr><td>${esc(a.name)}<span class="sub">${esc(a.email)}${a.phone ? ' · ' + esc(a.phone) : ''}</span></td>
      <td class="mono"><a href="${esc(a.link)}" target="_blank" rel="noopener">${esc(a.code)}</a> <button class="btn sm" data-copy="${esc(a.link)}">Copy</button></td>
      <td class="num"><button class="btn sm" data-credit="${a.id}">Credit tickets</button> <b>${a.sold}</b>${S.amb.reward ? ` / ${th}${a.earned ? ' <span class="chip paid">reached</span>' : ''}` : ''}</td>
      <td class="num">${money(a.raised)}</td>
      <td><select data-reward="${a.id}">${Object.entries(REWARD).map(([k, v]) => `<option value="${k}" ${k === st ? 'selected' : ''}>${v}</option>`).join('')}</select></td>
      <td class="num">${esc((a.created || '').slice(0, 10))}<span class="sub">${esc(a.source)}</span></td></tr>`;
    }).join('') || '<tr><td colspan="6" class="muted">No links yet.</td></tr>';
  }
  $('ambQ').addEventListener('input', renderAmb);
  /* credit tickets sold without the link */
  function renderCred() {
    const q = $('credQ').value.trim().toLowerCase();
    const rows = S.cred.entries.filter(e => !q || `${e.name} ${e.email} #${e.number} ${e.number}`.toLowerCase().includes(q));
    $('credRows').innerHTML = rows.map(e => `<tr><td style="width:36px"><input type="checkbox" data-cid="${e.id}" ${e.own ? 'checked disabled' : S.credSel.has(e.id) ? 'checked' : ''}></td>
      <td><b>#${e.number}</b></td><td>${esc(e.name)}<span class="sub">${esc(e.email)}</span></td><td class="num">${money(e.amount)}</td>
      <td class="muted small">${e.own ? 'their own ticket' : e.other ? 'credited to ' + esc(e.other) : ''}</td></tr>`).join('') || '<tr><td class="muted">No tickets match.</td></tr>';
    const own = S.cred.entries.filter(e => e.own).length;
    $('credSum').textContent = `Total for the challenge: ${own + S.credSel.size} (${own} own + ${S.credSel.size} credited)`;
  }
  $('credQ').addEventListener('input', renderCred);
  $('credRows').addEventListener('change', (e) => { const id = +e.target.dataset.cid; if (!id) return; e.target.checked ? S.credSel.add(id) : S.credSel.delete(id); renderCred(); });
  $('ambRows').addEventListener('click', async (e) => {
    const b = e.target.closest('[data-credit]'); if (!b) return;
    try {
      S.cred = await api(`/api/admin/ambassadors/${b.dataset.credit}/credit`);
      S.credSel = new Set(S.cred.entries.filter(x => x.credited && !x.own).map(x => x.id)); S.credOrig = new Set(S.credSel);
      $('credTitle').textContent = `Credit tickets to ${S.cred.ambassador.name}`; $('credQ').value = ''; renderCred(); $('credDlg').showModal();
    } catch (err) { toast(err.message, true); }
  });
  $('credSave').addEventListener('click', async (e) => {
    e.preventDefault();
    const add = [...S.credSel].filter(i => !S.credOrig.has(i)), remove = [...S.credOrig].filter(i => !S.credSel.has(i));
    try { const r = await api(`/api/admin/ambassadors/${S.cred.ambassador.id}/credit`, { method: 'POST', body: { add, remove } }); $('credDlg').close(); toast(r.message); loadAmb(); }
    catch (err) { toast(err.message, true); }
  });
  $('ambRefresh').addEventListener('click', () => loadAmb().then(() => toast('Updated')));
  $('ambRows').addEventListener('click', async (e) => { const b = e.target.closest('[data-copy]'); if (b) { try { await navigator.clipboard.writeText(b.dataset.copy); toast('Link copied'); } catch { prompt('Copy this link:', b.dataset.copy); } } });
  $('ambRows').addEventListener('change', async (e) => {
    const sel = e.target.closest('[data-reward]'); if (!sel) return;
    try { await api(`/api/admin/ambassadors/${sel.dataset.reward}/reward`, { method: 'POST', body: { status: sel.value } }); toast('Reward status saved'); loadAmb(); } catch (err) { toast(err.message, true); }
  });
  async function loadShare() {
    try { const d = await api('/api/admin/share-emails');
      $('shareCount').textContent = d.running ? `Sending… ${d.sent + d.failed} of ${d.total} done${d.failed ? ` (${d.failed} failed, see Emails)` : ''}.`
        : (d.total ? `Last run: ${d.sent} sent${d.failed ? `, ${d.failed} failed (see Emails)` : ''}. ` : '') + `${d.pending} ${d.pending === 1 ? 'person hasn’t' : 'people haven’t'} been sent their link yet.`;
      $('shareGo').disabled = d.running || !d.pending || !d.smtp;
      if (!d.smtp) $('shareCount').textContent += ' Email sending is not set up.';
      if (d.running) setTimeout(loadShare, 3000); else if (S.shareWasRunning) loadAmb();
      S.shareWasRunning = d.running;
    } catch (err) { $('shareCount').textContent = err.message; }
  }
  $('shareGo').addEventListener('click', async () => {
    if (!confirm('Email a personal share link to everyone who hasn’t received one yet?')) return;
    try { const r = await api('/api/admin/share-emails', { method: 'POST', body: { confirm: 'SEND' } }); toast(`Sending to ${r.total}…`); loadShare(); }
    catch (err) { toast(err.message, true); }
  });
  const blastBody = (extra) => ({ subject: $('blastSubject').value, message: $('blastMsg').value, ...extra });
  /* during the half-price blitz the announcement comes ready to send */
  async function blastPrefill() {
    if ($('blastSubject').value || $('blastMsg').value) return;
    try {
      const st = await (await fetch('/api/status', { cache: 'no-store' })).json();
      if ($('blastSubject').value || $('blastMsg').value) return;
      const cq = await (await fetch('/api/campaign', { cache: 'no-store' })).json(), cq2 = cq.campaign || cq;
      const won = await drawnWinner();
      if (won) {  // the drawing is done (12-21): the winner announcement
        $('blastSubject').value = `The Golden Spin winner: ticket #${won}`;
        let who = '';
        try { const w = ((await api('/api/admin/drawing')).drawing || {}).winner_entries || []; who = String((w[0] || {}).name || '').trim(); } catch {}
        $('blastMsg').value = winEmail(won, who);
        blastStatus(); return;
      }
      if (await drawingAhead(st)) {  // sold out, drawing not done yet (12-21): the drawing announcement
        $('blastSubject').value = 'The Golden Spin is sold out: drawing today after Maariv';
        $('blastMsg').value = DRAW_EMAIL;
        blastStatus(); return;
      }
      if (cq2.promo_active && cq2.promo_get > 1 && cq2.promo_free_left !== 0) {  // multi-free deal (12-17 buy 2 get 3, 12-21 buy 1 get 3): ready-made announcement
        const c = await (await fetch('/api/campaign', { cache: 'no-store' })).json(), cp = c.campaign || c;
        const buy = cp.promo_buy || 2, get = cp.promo_get || 1, cap = cp.promo_free_cap, tot = buy + get;
        let u = 'the deadline'; try { u = new Date(cp.promo_ends_at).toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit', timeZone: 'America/New_York' }); } catch {}
        $('blastSubject').value = `🔥 ${tot} entries for the price of ${buy}: Buy ${buy}, get ${get} FREE (until ${u})`;
        $('blastMsg').value = `We're closing out The Golden Spin, and for the next hour only:\n\n🔥 ${tot} ENTRIES FOR THE PRICE OF ${buy} 🔥\nBuy ${buy === 1 ? '1 entry' : buy + ' entries'}, get ${get} more FREE.\n\nThat's ${tot} chances to win the grand prize ($300 at each of 10 top kosher restaurants plus Uber rides), and you only pay for ${buy}.\n\n⏰ Ends at ${u} today${cap ? `, or as soon as the first ${cap} free entries are gone, whichever comes first` : ''}.\n\n${buy === 1 ? 'Spin once' : `Spin ${buy} times with the same email`} and your ${get} free entries are added automatically and emailed to you.\n\nThank you for supporting K'hal Yismach Moshe!`;
        blastStatus(); return;
      }
      if (!(st.blitz_active || st.bogo_active || st.dreidel_active || st.guess_active)) {
        if (!(st.price_cap > 0)) return;  // final push: max $180 + free entry for every 2 tickets sold through your link
        $('blastSubject').value = "🔥 We're closing out the Golden Spin: please share your link!";
        $('blastMsg').value = "We're making the final push to close out the Golden Spin, and we need YOUR help!\n\nPlease share your personal link (below) with every friend and family member. For every 2 tickets sold through your link, you get a FREE entry, automatically.\n\nAnd here's what makes it easy to say yes: the most anyone pays now is $180, no matter what they spin. Land on 300? Still just $180.\n\nOnly 360 entries, and they're almost gone. Haven't entered yet? Now's the time.\n\nLet's finish this together. Thank you for supporting Yismach Moshe!";
        blastStatus(); return;
      }
      if (!st.blitz_active && !st.bogo_active && !st.dreidel_active) {
        $('blastSubject').value = '🎯 New: call your number & win a Gourmet Glatt gift card';
        $('blastMsg').value = "We just launched something new on the Golden Spin: Call your number!\n\nBefore you spin, pick your number and your range. Hit your exact number and you win a $250 Gourmet Glatt gift card. Land in your range and you win a $25 Gourmet Glatt gift card. Do both, it's free with every spin, and about 1 in 6 spins wins.\n\nOnly 360 entries and more than 150 are already gone. Call it, spin it, and good luck!";
        blastStatus(); return;
      }
      if (!st.blitz_active && !st.bogo_active) {
        $('blastSubject').value = '🕎 A Chanukah gift for you: spin the dreidel FREE';
        $('blastMsg').value = "Chanukah sameach! As a thank-you, we're giving you a free spin of the Chanukah dreidel, and every spin wins something: buy 1 get 1 free, 50% off, 30% off, or 20% off.\n\nTap the button below to spin. You get a free spin every 24 hours until the end of Chanukah, and each prize lasts 2 hours. Good luck!";
        blastStatus(); return;
      }
      if (!st.blitz_active) {
        const until = st.bogo_until || 'for a limited time';
        $('blastSubject').value = '🎁 Next 3 hours: Buy 1, Get 1 FREE';
        $('blastMsg').value = 'For the next 3 hours only, every spin on the Golden Spin comes with a 2nd entry FREE. Spin once and we add another entry automatically: two chances to win a year of fine dining, for the price of one.\n\n' + (st.price_cap > 0 ? `And remember, the most anyone pays is $${st.price_cap}, no matter what you spin.\n\n` : '') + "Whether you've already entered or not, now's the time. Please share it with friends and family too. Good luck!";
        blastStatus(); return;
      }
      $('blastSubject').value = '⚡ Next 3 hours: every spin HALF PRICE';
      $('blastMsg').value = "We're doing something special tonight to push the Golden Spin over the top. For the next 3 hours, every spin is half price, and if you buy 2 we'll add a 3rd entry free.\n\nWhether you've already entered or not, this is the best time to spin. Good luck!";
      blastStatus();
    } catch {}
  }
  async function blastStatus(extra = {}) {
    try {
      const d = await api('/api/admin/blast/preview', { method: 'POST', body: blastBody(extra) });
      $('blastCount').textContent = d.running ? `Sending… ${d.sent + d.failed} of ${d.total} done${d.failed ? ` (${d.failed} failed, see Emails)` : ''}.`
        : (d.total ? `Last run: ${d.sent} sent${d.failed ? `, ${d.failed} failed` : ''}. ` : '') + `${d.pending} ${d.pending === 1 ? 'person' : 'people'} will get this message.` + (d.smtp ? '' : ' Email sending is not set up.');
      $('blastGo').disabled = d.running || !d.pending || !d.smtp;
      if (d.running) setTimeout(blastStatus, 3000);
      return d;
    } catch (err) { $('blastCount').textContent = err.message; $('blastGo').disabled = true; }
  }
  let blastT; ['blastSubject', 'blastMsg'].forEach(id => $(id).addEventListener('input', () => { clearTimeout(blastT); blastT = setTimeout(blastStatus, 600); }));
  $('blastTestGo').addEventListener('click', async () => {
    const d = await blastStatus({ test_to: $('blastTest').value });
    if (d && d.test_status) toast(`Test email ${d.test_status}`, d.test_status === 'failed');
  });
  $('blastGo').addEventListener('click', async () => {
    if (!confirm(`Send “${$('blastSubject').value}” to everyone who entered?`)) return;
    try { const r = await api('/api/admin/blast', { method: 'POST', body: blastBody({ confirm: 'SEND' }) }); toast(`Sending to ${r.total}…`); blastStatus(); }
    catch (err) { toast(err.message, true); }
  });
  /* WhatsApp / text everyone */
  const WA_DEFAULT = `Hi {first}! 🔥 We're closing out the *Golden Spin* and need YOUR help 🙏\n\n👉 Please share your personal link with all your friends & family. For every *2 tickets* sold through it, you get a *FREE entry*! 🎟️\n\n💥 And the most anyone pays now is *$180*, no matter what they spin!\n\nYour link:\n{link}`;
  const waStore = { get(k, d) { try { return localStorage.getItem(k) ?? d; } catch { return d; } }, set(k, v) { try { localStorage.setItem(k, v); } catch {} } };
  let waDone = new Set(JSON.parse(waStore.get('waDone2', '[]')));
  const waPromo = (cp) => {
    const buy = cp.promo_buy || 2, get = cp.promo_get || 1, cap = cp.promo_free_cap, tot = buy + get;
    let u = ''; try { u = new Date(cp.promo_ends_at).toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit', timeZone: 'America/New_York' }).replace(':00', ''); } catch {}
    return `🔥 *${tot} ENTRIES FOR THE PRICE OF ${buy}* 🔥\n\n*Buy ${buy}, get ${get} FREE* on the Golden Spin! 🎟️\nPay for ${buy}, get ${tot} chances to win the 10-restaurant prize.\n\n⏰ Until *${u}*${cap ? `, or until the first *${cap} free entries* are gone` : ''}!\n\n👉 {link}`;
  };
  /* sold out and the drawing hasn't happened yet: the announcement comes ready to send */
  async function drawingAhead(st) {
    if (!st || st.sales_open || st.remaining !== 0) return false;
    try { const d = (await (await fetch('/api/drawing', { cache: 'no-store' })).json()).drawing; return !(d && d.drawn_at); } catch { return false; }
  }
  const DRAW_EMAIL = "The Golden Spin is SOLD OUT!\n\nThank you to everyone who took part and to all our ambassadors. All 360 numbers are gone.\n\nThe drawing is TODAY, Monday, in shul, right after Maariv, at about 4:45 PM.\n\nCan't make it? Watch it live on your phone or computer. The wheel spins on your screen at the same moment it spins in shul:\nhttps://spin.yismachmosheofwoodmere.com/live\n\nThe prize: $4,500 total: $3,000 in gift cards to 10 top kosher restaurants plus $1,500 in Uber, or $3,600 in cash, the winner's choice.\n\nYour entry numbers are in your confirmation emails. If you can't find them, please check your spam or junk folder.\n\nGood luck to everyone, and thank you for supporting K'hal Yismach Moshe!";
  const WA_DRAW = "*THE GOLDEN SPIN IS SOLD OUT!*\n\nThank you to everyone who took part. All 360 numbers are gone.\n\n*The drawing is TODAY in shul, right after Maariv, at about 4:45 PM.*\n\nCan't make it? Watch it live on your phone. The wheel spins on your screen at the same moment:\nspin.yismachmosheofwoodmere.com/live\n\nThe prize: *$4,500 total*: $3,000 in gift cards to 10 top kosher restaurants + $1,500 in Uber, or $3,600 cash.\n\nGood luck to everyone!";
  /* the drawing is done: the winning ticket number, else null */
  async function drawnWinner() {
    try { const d = (await (await fetch('/api/drawing', { cache: 'no-store' })).json()).drawing; return d && d.drawn_at && d.winners && d.winners.length ? d.winners[0] : null; } catch { return null; }
  }
  const winEmail = (n, who) => `We have a winner!\n\nThe winning ticket in The Golden Spin is #${n}. Mazel tov to ${who || 'the winner'}!\n\nThe drawing was held tonight in shul after Maariv. If you missed it, you can watch the spin here:\nhttps://spin.yismachmosheofwoodmere.com/live\n\nThe prize: $4,500 total, made up of $3,000 in gift cards to 10 top kosher restaurants plus $1,500 in Uber, or $3,600 in cash, the winner's choice.\n\nThe drawing was sealed in advance and can be checked by anyone. The full details are here:\nhttps://spin.yismachmosheofwoodmere.com/api/drawing\n\nAll 360 tickets sold. Thank you to everyone who took part, to our ambassadors, and to everyone who came to watch. Your support means so much to K'hal Yismach Moshe.`;
  const winWa = (n, who) => `*WE HAVE A WINNER!*\n\nThe Golden Spin winning ticket is *#${n}*. Mazel tov to ${who ? `*${who}*` : 'the winner'}!\n\nThe prize: *$4,500 total*: $3,000 in gift cards to 10 top kosher restaurants + $1,500 in Uber, or $3,600 cash.\n\nMissed it? Watch the spin here:\nspin.yismachmosheofwoodmere.com/live\n\nThank you to everyone who took part, to our ambassadors, and to everyone who came to watch. All 360 tickets sold. Your support means so much to K'hal Yismach Moshe.`;
  async function loadWa() {
    let promo = null;
    try { const won = await drawnWinner(); if (won) { let who = ''; try { const w = ((await api('/api/admin/drawing')).drawing || {}).winner_entries || []; who = String((w[0] || {}).name || '').trim(); } catch {} promo = winWa(won, who); } } catch {}
    try { if (!promo && await drawingAhead(await (await fetch('/api/status', { cache: 'no-store' })).json())) promo = WA_DRAW; } catch {}
    try { const c = await (await fetch('/api/campaign', { cache: 'no-store' })).json(), cp = c.campaign || c; if (!promo && cp.promo_active && cp.promo_get > 1 && cp.promo_free_left !== 0) promo = waPromo(cp); } catch {}
    if (!$('waMsg').value) $('waMsg').value = promo || waStore.get('waMsg2', WA_DEFAULT);
    try { S.wa = (await api('/api/admin/contacts')).contacts; renderWa(); } catch (err) { $('waCount').textContent = err.message; }
    smsStatus();
  }
  function renderWa() {
    const msg = $('waMsg').value;
    $('waRows').innerHTML = (S.wa || []).map(p => {
      const text = msg.replaceAll('{first}', (p.name || '').split(' ')[0] || 'there').replaceAll('{link}', p.link || 'https://spin.yismachmosheofwoodmere.com');
      const done = waDone.has(p.wa);
      return `<tr style="${done ? 'opacity:.45' : ''}"><td style="width:30px"><input type="checkbox" data-wad="${p.wa}" ${done ? 'checked' : ''}></td>
        <td>${esc(p.name)}<span class="sub">${esc(p.phone)}${p.tickets ? ` · ${p.tickets} ticket${p.tickets === 1 ? '' : 's'}` : ' · sharer'}</span></td>
        <td style="white-space:nowrap;text-align:right"><a class="btn sm primary" target="_blank" rel="noopener" data-wago="${p.wa}" href="https://wa.me/${p.wa}?text=${encodeURIComponent(text)}">WhatsApp</a>
        <a class="btn sm" data-wago="${p.wa}" href="sms:+${p.wa}?&body=${encodeURIComponent(text)}">Text</a></td></tr>`;
    }).join('') || '<tr><td class="muted">No phone numbers yet.</td></tr>';
    const n = (S.wa || []).length;
    $('waCount').textContent = `${n} people · ${[...waDone].filter(x => (S.wa || []).some(p => p.wa === x)).length} done`;
  }
  async function smsStatus(extra = {}) {
    try {
      const d = await api('/api/admin/sms/preview', { method: 'POST', body: { message: $('waMsg').value, ...extra } });
      $('smsFrom').textContent = d.configured ? d.sender : 'not set up yet';
      $('smsSample').textContent = d.sample ? 'Preview: ' + d.sample : '';
      $('smsCount').textContent = d.running ? `Sending… ${d.sent + d.failed} of ${d.total} done${d.failed ? ` (${d.failed} failed)` : ''}.`
        : (d.total ? `Last run: ${d.sent} sent${d.failed ? `, ${d.failed} failed` : ''}. ` : '') + `${d.pending} ${d.pending === 1 ? 'number' : 'numbers'} will get this text.` + (d.configured ? '' : ' Texting is not set up yet (Twilio settings on Render).');
      $('smsErr').textContent = (d.errors || []).join('\n');
      $('smsGo').disabled = d.running || !d.pending || !d.configured;
      $('smsTestGo').disabled = !d.configured;
      if (d.running) setTimeout(smsStatus, 3000);
      return d;
    } catch (err) { $('smsCount').textContent = err.message; $('smsGo').disabled = true; }
  }
  let smsT = null;
  $('waMsg').addEventListener('input', () => { clearTimeout(smsT); smsT = setTimeout(smsStatus, 600); });
  $('smsTestGo').addEventListener('click', async () => {
    const d = await smsStatus({ test_to: $('smsTest').value });
    if (d && d.test_status) toast(`Test text ${d.test_status}`, d.test_status !== 'sent');
  });
  $('smsGo').addEventListener('click', async () => {
    const n = ($('smsCount').textContent.match(/(\d+) numbers? will/) || [])[1] || '';
    if (!confirm(`Text this message to ${n || 'everyone'} ${n === '1' ? 'person' : 'people'} from the Yismach Moshe number?`)) return;
    try { const r = await api('/api/admin/sms', { method: 'POST', body: { message: $('waMsg').value, confirm: 'SEND' } }); toast(`Texting ${r.total}…`); smsStatus(); }
    catch (err) { toast(err.message, true); }
  });
  function renderUnsub(d) {
    $('unsubRows').innerHTML = (d.people || []).map(p => `<tr><td>${esc(p.email)}<span class="sub">${esc(p.source === 'self' ? 'unsubscribed themselves' : 'added by admin')} · ${esc((p.created || '').slice(0, 16))}</span></td>
      <td style="text-align:right"><button class="btn sm" data-resub="${esc(p.email)}">Remove</button></td></tr>`).join('') || '<tr><td class="muted">Nobody yet.</td></tr>';
  }
  async function loadUnsub() { try { renderUnsub(await api('/api/admin/unsubscribed')); } catch {} }
  $('unsubAdd').addEventListener('click', async () => {
    try { renderUnsub(await api('/api/admin/unsubscribed', { method: 'POST', body: { email: $('unsubEmail').value } })); $('unsubEmail').value = ''; toast('Unsubscribed'); loadWa(); blastStatus(); }
    catch (err) { toast(err.message, true); }
  });
  $('unsubRows').addEventListener('click', async (e) => {
    const b = e.target.closest('[data-resub]'); if (!b || !confirm(`Let ${b.dataset.resub} get announcements again?`)) return;
    renderUnsub(await api('/api/admin/unsubscribed', { method: 'POST', body: { remove: b.dataset.resub } })); loadWa(); blastStatus();
  });
  const waSave = () => waStore.set('waDone2', JSON.stringify([...waDone]));
  $('waMsg').addEventListener('input', () => { waStore.set('waMsg2', $('waMsg').value); renderWa(); });
  $('waRows').addEventListener('change', (e) => { const k = e.target.dataset.wad; if (!k) return; e.target.checked ? waDone.add(k) : waDone.delete(k); waSave(); renderWa(); });
  $('waRows').addEventListener('click', (e) => { const a = e.target.closest('[data-wago]'); if (!a) return; waDone.add(a.dataset.wago); waSave(); setTimeout(renderWa, 300); });
  $('waReset').addEventListener('click', () => { if (!confirm('Clear all ticks?')) return; waDone = new Set(); waSave(); renderWa(); });

  async function loadSum() {
    try { const d = await api('/api/admin/ambassador-summaries');
      $('sumCount').textContent = d.running ? `Sending… ${d.sent + d.failed} of ${d.total} done.`
        : (d.total ? `Last run: ${d.sent} sent${d.failed ? `, ${d.failed} failed (see Emails)` : ''}. ` : '') + `${d.pending} ${d.pending === 1 ? 'person' : 'people'} to send to.` + (d.smtp ? '' : ' Email sending is not set up.');
      $('sumGo').disabled = d.running || !d.pending || !d.smtp;
      if (d.running) setTimeout(loadSum, 3000);
    } catch (err) { $('sumCount').textContent = err.message; }
  }
  async function loadGuess() {
    try { const d = await api('/api/admin/guess-winners');
      const open = d.winners.filter(w => !w.given_at).length;
      $('guessCount').textContent = `${d.enabled ? 'On' : 'Off'} · ${d.calls} call${d.calls === 1 ? '' : 's'} made · ${d.winners.length} winner${d.winners.length === 1 ? '' : 's'}` + (open ? ` · ${open} still to give` : '');
      $('guessRows').innerHTML = d.winners.length ? d.winners.map(w => `<tr><td class="num">#${w.number}</td><td>${esc(w.name)}<span class="sub">${esc(w.email)} · ${esc(w.phone || '')}</span></td>
        <td>${esc(w.called)}<span class="sub">${w.won === 'exact' ? 'EXACT' : 'range'}</span></td><td><b>${esc(w.prize)}</b></td>
        <td>${w.given_at ? `<span class="sub">given ${esc(w.given_at)}</span><button class="btn sm" data-gu="${w.entry_id}">Undo</button>` : `<button class="btn sm primary" data-gg="${w.entry_id}">Mark given</button>`}</td></tr>`).join('')
        : '<tr><td class="muted small">No winners yet.</td></tr>';
    } catch (err) { $('guessCount').textContent = err.message; }
  }
  $('guessRows').addEventListener('click', async (e) => {
    const b = e.target.closest('[data-gg],[data-gu]'); if (!b) return;
    try { await api('/api/admin/guess-given', { method: 'POST', body: { entry_id: +(b.dataset.gg || b.dataset.gu), given: !!b.dataset.gg } }); loadGuess(); }
    catch (err) { toast(err.message, true); }
  });
  async function loadPush() {
    try { const d = await api('/api/admin/challenge-push');
      $('pushCount').textContent = d.running ? `Sending… ${d.sent + d.failed} of ${d.total} done.`
        : (d.total ? `Last run: ${d.sent} sent${d.failed ? `, ${d.failed} failed (see Emails)` : ''}. ` : '') + `${d.pending} ${d.pending === 1 ? 'person' : 'people'} under ${d.goal} to send to (${d.near} within 3 of the goal).` + (d.smtp ? '' : ' Email sending is not set up.');
      $('pushGo').disabled = d.running || !d.pending || !d.smtp;
      if (d.running) setTimeout(loadPush, 3000);
    } catch (err) { $('pushCount').textContent = err.message; }
  }
  $('pushTestGo').addEventListener('click', async () => {
    try { const r = await api('/api/admin/challenge-push', { method: 'POST', body: { test_to: $('pushTest').value } }); toast(`Test (as ${r.sample}) ${r.test_status}`, r.test_status !== 'sent'); }
    catch (err) { toast(err.message, true); }
  });
  $('pushGo').addEventListener('click', async () => {
    if (!confirm('Email everyone under the goal how many more tickets they need?')) return;
    try { const r = await api('/api/admin/challenge-push', { method: 'POST', body: { confirm: 'SEND' } }); toast(`Sending to ${r.total}…`); loadPush(); }
    catch (err) { toast(err.message, true); }
  });
  $('sumGo').addEventListener('click', async () => {
    if (!confirm('Email each sharer a list of who entered through their link so far?')) return;
    try { const r = await api('/api/admin/ambassador-summaries', { method: 'POST', body: { confirm: 'SEND' } }); toast(`Sending to ${r.total}…`); loadSum(); }
    catch (err) { toast(err.message, true); }
  });
  $('ambAdd').addEventListener('click', async () => {
    try { const r = await api('/api/admin/ambassadors', { method: 'POST', body: { name: $('ambName').value, email: $('ambEmail').value, phone: $('ambPhone').value } });
      toast(r.created ? 'Link created' : 'This email already has a link'); $('ambName').value = $('ambEmail').value = $('ambPhone').value = ''; loadAmb(); }
    catch (err) { toast(err.message, true); }
  });

  /* launch checklist */
  async function loadChecklist() {
    const d = await api('/api/admin/checklist');
    $('ckSummary').textContent = `${d.done} of ${d.total} complete`;
    $('ckPay').textContent = { stripe_live: 'Payments: LIVE', stripe_test: 'Payments: Stripe test mode' }[d.payments] || 'Payments: simulated (test)';
    $('ctCard').hidden = !(d.payments === 'stripe_live' && d.test_entries > 0);
    $('ctCount').textContent = `${d.test_entries || 0} test entries waiting to be cleared.`;
    let html = '', group = '';
    for (const i of d.items) {
      if (i.group !== group) { group = i.group; html += `<p class="ck-group">${esc(group)}</p>`; }
      html += `<div class="ck${i.done ? ' done' : ''}" data-ck="${esc(i.id)}">` +
        (i.auto ? `<span class="mark ${i.done ? 'ok' : 'no'}">${i.done ? '✓' : ''}</span>` : `<input type="checkbox" ${i.done ? 'checked' : ''} aria-label="Done">`) +
        `<span class="lbl">${esc(i.label)}${i.auto ? '<span class="tag">auto</span>' : ''}</span>` +
        (i.hint ? `<span class="meta">${esc(i.hint)}</span>` : '') +
        (i.auto ? '' : `<input class="note" placeholder="Note (who, when, reference)" value="${esc(i.note || '')}">${i.updated ? `<span class="meta">Updated ${esc(i.updated)} UTC by ${esc(i.by || '')}</span>` : ''}`) +
        '</div>';
    }
    $('ckList').innerHTML = html;
  }
  async function saveCk(row) {
    try { await api(`/api/admin/checklist/${row.dataset.ck}`, { method: 'POST', body: { done: row.querySelector('input[type=checkbox]').checked, note: row.querySelector('.note').value } }); toast('Checklist updated'); loadChecklist(); }
    catch (err) { toast(err.message, true); }
  }
  $('ckList').addEventListener('change', (e) => { const row = e.target.closest('[data-ck]'); if (row && (e.target.type === 'checkbox' || e.target.classList.contains('note'))) saveCk(row); });
  $('ctGo').addEventListener('click', async () => {
    if (prompt('This archives the database, then removes every test entry, payment and email.\n\nType CLEAR TEST ENTRIES to continue:') !== 'CLEAR TEST ENTRIES') return;
    try { const r = await api('/api/admin/clear-test-entries', { method: 'POST', body: { confirm: 'CLEAR TEST ENTRIES' } }); toast(`${r.cleared} test entries cleared. Entries are open.`); loadChecklist(); }
    catch (err) { toast(err.message, true); }
  });
  $('ncGo').addEventListener('click', async () => {
    const number = $('ncNumber').value.trim();
    if (!number) { toast('Enter the new campaign number.', true); return; }
    if (prompt(`This archives and clears all entries, payments, emails and the drawing for the current campaign.\n\nType START NEW CAMPAIGN to continue:`) !== 'START NEW CAMPAIGN') return;
    const body = { confirm: 'START NEW CAMPAIGN', campaign_number: number };
    try { const r = await api('/api/admin/new-campaign', { method: 'POST', body }); toast(`New campaign started. Archived as ${r.archived}`); S.data = null; S.campaign = null; loadChecklist(); }
    catch (err) {
      if (/no drawing yet/.test(err.message) && confirm('This campaign has entries but no drawing yet. Archive it and start the new campaign anyway?')) {
        try { const r = await api('/api/admin/new-campaign', { method: 'POST', body: { ...body, without_drawing: true } }); toast(`New campaign started. Archived as ${r.archived}`); loadChecklist(); } catch (e2) { toast(e2.message, true); }
      } else toast(err.message, true);
    }
  });

  /* activity */
  async function loadActivity() { S.activity = (await api('/api/admin/activity')).activity; renderAct(); }
  function renderAct() {
    const q = $('aq').value.trim().toLowerCase();
    const rows = S.activity.filter(a => !q || `${a.actor} ${a.action} ${a.detail}`.toLowerCase().includes(q));
    $('actRows').innerHTML = rows.map(a => `<tr><td class="num">${esc(a.created)}</td><td>${esc(a.actor)}</td><td>${esc(a.action.replace(/_/g, ' '))}</td><td class="mono">${esc(a.detail)}</td></tr>`).join('') || '<tr><td colspan="4" class="muted">No activity.</td></tr>';
  }
  $('aq').addEventListener('input', renderAct);

  boot().catch(showLogin);
})();
