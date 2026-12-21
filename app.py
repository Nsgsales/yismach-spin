import csv, hmac, html, io, json, os, re, secrets, threading, time
from collections import defaultdict, deque
from datetime import timedelta
from pathlib import Path

from flask import Flask, Response, jsonify, request, send_from_directory, session
from werkzeug.middleware.proxy_fix import ProxyFix

import legal
import raffle_core as core

BASE = Path(__file__).resolve().parent

# Real payments need BOTH live Stripe keys and RAFFLE_LIVE_PAYMENTS=1 (see make_gateway); anything else stays in test.

UPLOAD_TYPES = {b'\x89PNG': '.png', b'\xff\xd8\xff': '.jpg', b'RIFF': '.webp', b'ID3': '.mp3', b'OggS': '.ogg'}
AUDIO_EXTS = ('.mp3', '.m4a', '.ogg')


def create_app(db_path=None):
    app = Flask(__name__, static_folder=None)
    if os.environ.get('RAFFLE_PROXY_FIX') == '1':  # behind Render's (or any) HTTPS proxy
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
    db = Path(db_path or os.environ.get('RAFFLE_DB', str(BASE / 'raffle.sqlite')))
    uploads = Path(os.environ.get('RAFFLE_UPLOADS', str(BASE / 'uploads')))
    uploads.mkdir(parents=True, exist_ok=True)
    archive = Path(os.environ.get('RAFFLE_ARCHIVE', str(db.parent / 'archive')))
    admin_user = os.environ.get('RAFFLE_ADMIN_USER', 'admin')
    admin_password = os.environ.get('RAFFLE_ADMIN_PASSWORD', 'local-demo-only')
    api_token = os.environ.get('RAFFLE_ADMIN_TOKEN', 'local-demo-only')
    app.config.update(
        SECRET_KEY=os.environ.get('RAFFLE_SECRET_KEY') or secrets.token_hex(32),
        SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Strict',
        SESSION_COOKIE_SECURE=os.environ.get('RAFFLE_SECURE_COOKIES') == '1',
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8), MAX_CONTENT_LENGTH=20 * 1024 * 1024)
    production = os.environ.get('RAFFLE_ENV') == 'production'
    if production and (admin_password == 'local-demo-only' or len(admin_password) < 12 or not os.environ.get('RAFFLE_SECRET_KEY')):
        raise SystemExit('Production needs RAFFLE_ADMIN_PASSWORD (12+ characters) and RAFFLE_SECRET_KEY.')
    if admin_password == 'local-demo-only':
        print(' * WARNING: default admin credentials (admin / local-demo-only). Set RAFFLE_ADMIN_PASSWORD before sharing.')
    core.init_db(db)
    try:
        gateway = core.make_gateway(os.environ)
    except ValueError as e:
        raise SystemExit(str(e))
    core.PAYMENT_MODE = 'live' if gateway.name == 'stripe_live' else 'sandbox'
    is_stripe = gateway.name.startswith('stripe')
    print(f' * Payments: {gateway.name}' + {'stripe_live': ' (LIVE: real cards are charged)', 'stripe_test': ' (Stripe TEST mode, no real charges)'}.get(gateway.name, ' (simulated)'))
    login_attempts = defaultdict(deque)

    def makeup():  # one time 12-21: 5 more free entries for paid #184. Waits until the deploy is live, so startup and health checks aren't held up
        time.sleep(90)
        try:
            c = core.connect(db)
            try:
                c.execute('BEGIN IMMEDIATE')
                camp = core.get_campaign(c)
                ids = core.makeup_bonus(c, camp, core.MAKEUP_20261221)
                c.commit()
                for eid in ids:
                    e = c.execute('SELECT * FROM entries WHERE id=?', (eid,)).fetchone()
                    core.deliver_email(c, e, camp); c.commit()
            finally:
                c.close()
        except Exception as e:  # noqa: BLE001
            app.logger.warning('makeup bonus not awarded: %s', e)
    if core.MAKEUP_20261221:
        threading.Thread(target=makeup, daemon=True).start()

    def connect():
        return core.connect(db)

    # ─────────────── pages & assets ───────────────
    @app.after_request
    def headers(resp):
        resp.headers.setdefault('X-Content-Type-Options', 'nosniff')
        resp.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')  # YouTube's player needs the site origin
        if os.environ.get('RAFFLE_ALLOW_INDEXING') != '1' or request.path.startswith(('/api', '/admin')):
            resp.headers['X-Robots-Tag'] = 'noindex, nofollow'
        if app.config['SESSION_COOKIE_SECURE']:
            resp.headers.setdefault('Strict-Transport-Security', 'max-age=31536000')
        if request.path.startswith('/api/admin') or request.path == '/admin':
            resp.headers['Cache-Control'] = 'no-store'
            resp.headers['X-Frame-Options'] = 'DENY'
        return resp

    @app.get('/')
    def home():
        return send_from_directory(BASE, 'index.html')

    @app.get('/<any(rules, "free-entry", privacy, terms, contact, winners):doc>')
    def legal_page(doc):
        return send_from_directory(BASE, 'legal.html')

    @app.get('/free-entry-form.pdf')
    def free_entry_form():
        with connect() as c:
            camp, info = core.get_campaign(c), core.summary(c)
        if not camp.get('free_entry_enabled'):
            return 'Free entry is not enabled.', 404
        return Response(legal.free_entry_pdf(camp, info), mimetype='application/pdf',
                        headers={'Content-Disposition': 'inline; filename=free-entry-form.pdf'})

    @app.get('/live')
    def live_page():  # the live drawing show: wheel spins to the winner on every screen
        return send_from_directory(BASE, 'live.html')

    @app.get('/admin')
    def admin_page():
        return send_from_directory(BASE, 'admin.html')

    @app.get('/assets/<path:name>')
    def assets(name):
        if name in ('logo.png', 'flyer.png'):
            return send_from_directory(BASE, name)
        if not re.fullmatch(r'[a-z0-9-]+(/[a-z0-9-]+)?\.(css|js|png|jpg|jpeg|webp|svg|json)', name):
            return '', 404
        return send_from_directory(BASE / 'assets', name)

    @app.get('/uploads/<name>')
    def uploaded(name):
        if not re.fullmatch(r'[a-f0-9]{24}\.(png|jpg|webp|mp3|m4a|ogg)', name):
            return '', 404
        return send_from_directory(uploads, name)

    # ─────────────── public API ───────────────
    def public_status(c):
        s = core.summary(c)
        s['processor'] = gateway.name
        s['stripe_publishable_key'] = gateway.publishable_key
        bw = core.blitz_window(core.get_campaign(c))
        s['blitz_active'] = bool(bw)
        s['blitz_ends_at'] = bw[1].replace(' ', 'T') + 'Z' if bw else None
        s['bogo_active'] = core.bogo_active(core.get_campaign(c))
        s['bogo_until'] = core.bogo_until(core.get_campaign(c)) if s['bogo_active'] else ''
        s['dreidel_active'] = bool(core.dreidel_window(core.get_campaign(c)))
        s['guess_active'] = core.guess_on(core.get_campaign(c))
        s['promo_free_left'] = core.promo_free_left(c, core.get_campaign(c))
        return s

    @app.get('/api/status')
    def status():
        with connect() as c:
            return jsonify(public_status(c))

    def package_problem(c, camp, info, email, pkg):
        """Why this person can't buy this option right now, or None."""
        if pkg == core.MAGEN_PACKAGE and not core.magen_on(camp):
            return 'Spin Guard is not available right now. Please choose another option.'
        need = core.PACKAGES[pkg][0] if pkg in core.PACKAGES else 1
        lim = int(camp.get('entries_per_person') or 0)
        if lim and core.person_entry_count(c, email) + need > lim:
            return 'You have reached the entry limit for this campaign.'
        if info['sales_open'] and info['remaining'] < need:
            return f"Only {info['remaining']} {'entry is' if info['remaining'] == 1 else 'entries are'} left. Please choose a single entry."
        return None

    @app.post('/api/payment-intent')
    def payment_intent():
        if not is_stripe:
            return jsonify(error='Card payments are not enabled.'), 404
        d = request.get_json(silent=True) or {}
        email, rid = str(d.get('email', '')).strip(), str(d.get('request_id', ''))
        pkg = core.package_of(d.get('package'))
        if not (core.EMAIL_RE.fullmatch(email) and core.RID_RE.fullmatch(rid)):
            return jsonify(error='Please check your details.'), 400
        with connect() as c:
            info = core.summary(c)
            camp = core.get_campaign(c)
            if c.execute('SELECT 1 FROM entries WHERE request_id=?', (rid,)).fetchone():
                return jsonify(error='This entry was already completed.'), 409
            err = package_problem(c, camp, info, email, pkg)
            if err:
                return jsonify(error=err), 409
        if not info['sales_open']:
            return jsonify(error=info['sales_message']), 409
        if pkg == core.HALF_PACKAGE:
            with connect() as c:
                err = core.half_offer_problem(c, d.get('half_offer'), email, 'claim')
            if err:
                return jsonify(error=err, half_expired=True), 409
            max_auth = info['unit_price_cents'] * core.capped(camp, info['max_tickets']) // 2
            desc = f"{camp['title']} half-price entry (hold up to {core.money(max_auth)})"
        elif pkg == core.MAGEN_PACKAGE:
            max_auth = core.magen_max(camp, info['unit_price_cents'], info['max_tickets'])
            desc = f"{camp['title']} Spin Guard spin (hold up to {core.money(max_auth)})"
        elif pkg == 'spin' and d.get('dreidel') and not core.blitz_window(camp):
            with connect() as c:
                err, prize = core.dreidel_prize_problem(c, d.get('dreidel'), email, 'claim')
            if err:
                return jsonify(error=err, dreidel_expired=True), 409
            pct = core.dreidel_prize(prize)[2] if core.dreidel_prize(prize)[1] == 'pct' else 0
            max_auth = info['unit_price_cents'] * core.capped(camp, info['max_tickets']) * (100 - pct) // 100
            desc = f"{camp['title']} entry, dreidel prize (hold up to {core.money(max_auth)})"
        elif pkg == 'spin' and core.blitz_window(camp):
            max_auth = info['unit_price_cents'] * core.capped(camp, info['max_tickets']) // 2
            desc = f"{camp['title']} half-price blitz entry (hold up to {core.money(max_auth)})"
        elif pkg == 'spin':
            max_auth = info['unit_price_cents'] * core.capped(camp, info['max_tickets'])  # $180 max price: hold $180, not $360
            desc = f"{camp['title']} entry (hold up to {core.money(max_auth)})"
        else:
            max_auth = core.PACKAGES[pkg][1]
            desc = f"{camp['title']}: {core.PACKAGE_LABELS[pkg]}"
        try:
            pi_id, secret = gateway.create_intent(max_auth, rid, email, desc, save_card=pkg == 'spin' and core.half_active(camp))
        except core.StripeError as e:
            return jsonify(error=f'Payment setup failed: {e}'), 502
        return jsonify(payment_intent=pi_id, client_secret=secret, publishable_key=gateway.publishable_key, amount=max_auth)

    @app.get('/api/campaign')
    def campaign_public():
        with connect() as c:
            camp = core.get_campaign(c)
            data = {k: camp[k] for k in core.PUBLIC_CAMPAIGN_KEYS}
            d = c.execute('SELECT commitment, committed_at, drawn_at FROM drawings ORDER BY id DESC LIMIT 1').fetchone()
            data['drawing'] = dict(d) if d else None
            info = core.summary(c)
            data['auth_text'] = core.auth_text(camp, info)
            data['marketing_text'] = camp['marketing_consent_text'].replace('{org}', core.org_display(camp))
            data['legal_draft'] = camp.get('legal_approval_status') != 'approved'
            w = core.promo_window(camp)
            data['promo_active'] = bool(w)
            data['promo_ends_at'] = w[1].replace(' ', 'T') + 'Z' if w else None
            data['promo_free_left'] = core.promo_free_left(c, camp)
            data['half_active'] = core.half_active(camp)
            bw = core.blitz_window(camp)
            data['blitz_active'] = bool(bw)
            data['blitz_ends_at'] = bw[1].replace(' ', 'T') + 'Z' if bw else None
            dw = core.dreidel_window(camp)
            data['dreidel_active'] = bool(dw)
            data['dreidel_ends_at'] = dw[1].replace(' ', 'T') + 'Z' if dw else None
            data['dreidel_odds'] = [dict(letter=k, hebrew=core.DREIDEL_LETTERS[k], name=v[3], prize=v[4], chance=v[0])
                                    for k, v in core.DREIDEL_PRIZES.items()]
            return jsonify(campaign=data, status=public_status(c))

    # ─────────────── Chanukah dreidel (free spin for a prize) ───────────────
    dreidel_attempts = defaultdict(deque)

    def give_free_entry(c, camp, name, email, phone, rid, consent, note, marketing):
        """Add one free entry (inside the caller's write lock). Returns (entry_id, number) or (None, None) when sold out."""
        taken = core.active_numbers(c)
        available = [n for n in range(1, core.get_max_tickets(c) + 1) if n not in taken]
        if not available:
            return None, None
        n = secrets.choice(available)
        cur = c.execute('''INSERT INTO entries(number,name,email,phone,request_id,amount_cents,status,method,consent_at,
                             consent_text,rules_version,campaign_number,marketing_opt_in,payment_mode,package,notes)
                           VALUES(?,?,?,?,?,0,'free','free',?,?,?,?,?,?,?,?)''',
                        (n, name, email, phone or '', rid, core.now_iso(), consent, camp.get('rules_version'),
                         camp.get('campaign_number'), marketing, core.PAYMENT_MODE, core.DREIDEL_PACKAGE, note))
        core.log(c, 'system', 'dreidel_entry_awarded', entry_id=cur.lastrowid, number=n, email=email)
        return cur.lastrowid, n

    def send_free_entry_email(entry_id, camp):
        try:
            with connect() as c2:
                e = c2.execute('SELECT * FROM entries WHERE id=?', (entry_id,)).fetchone()
                core.deliver_email(c2, e, camp)
                c2.commit()
                notice = core.staff_notice(c2, e, camp)
            if notice:
                core.send_staff_notice(connect, notice, entry_id)
        except Exception as ex:  # noqa: BLE001
            app.logger.warning('dreidel entry email failed for %s: %s', entry_id, ex)

    @app.post('/api/dreidel')
    def dreidel_spin():
        ip = request.remote_addr or '?'
        q, now = dreidel_attempts[ip], time.time()
        while q and now - q[0] > 3600:
            q.popleft()
        if len(q) >= 15:
            return jsonify(error='Too many spins from this connection. Please try again later.'), 429
        d = request.get_json(silent=True) or {}
        name, email = str(d.get('name', '')).strip(), str(d.get('email', '')).strip()
        phone = core.clean_phone(d.get('phone')) if d.get('phone') else ''
        if not (1 <= len(name) <= 120 and len(email) <= 254 and core.EMAIL_RE.fullmatch(email)) or phone is None:
            return jsonify(error='Please enter your name and a valid email address.'), 400
        if d.get('consent_rules') is not True:
            return jsonify(error='Please confirm your eligibility and agree to the Official Rules.'), 400
        marketing = 1 if d.get('marketing') is True else 0
        c = connect()
        try:
            c.execute('BEGIN IMMEDIATE')
            prior = c.execute('SELECT * FROM dreidel_spins WHERE email=? ORDER BY created DESC LIMIT 1', (email,)).fetchone()
            if prior and now - prior['created'] < core.DREIDEL_RESPIN_SECONDS:  # one spin per 24 hours: show what they won
                c.rollback()
                return jsonify(already=True, result=core.dreidel_public(prior))
            camp = core.get_campaign(c)
            info = core.summary(c)
            if not core.dreidel_window(camp):
                c.rollback()
                return jsonify(error='The Chanukah dreidel is not spinning right now.'), 409
            if not info['sales_open']:
                c.rollback()
                return jsonify(error=info['sales_message']), 409
            q.append(now)
            letter = core.dreidel_draw()
            token = secrets.token_urlsafe(18)
            c.execute('''INSERT INTO dreidel_spins(token,email,name,phone,letter,created,expires,ip,marketing_opt_in)
                         VALUES(?,?,?,?,?,?,?,?,?)''', (token, email, name, phone, letter, now, now + core.DREIDEL_PRIZE_SECONDS, ip, marketing))
            core.log(c, 'public', 'dreidel_spun', email=email, letter=letter)
            entry_id = None
            if core.DREIDEL_PRIZES[letter][1] == 'free':
                entry_id, n = give_free_entry(c, camp, name, email, phone, 'dreidel-' + token,
                                              'Free entry won on the Chanukah dreidel (gimel). Eligibility and Official Rules accepted.',
                                              'Chanukah dreidel: gimel', marketing)
                c.execute('UPDATE dreidel_spins SET used_request_id=?, used_entry_id=?, free_number=? WHERE token=?',
                          ('dreidel-' + token, entry_id, n, token))
            c.commit()
            row = c.execute('SELECT * FROM dreidel_spins WHERE token=?', (token,)).fetchone()
        finally:
            c.close()
        if entry_id:
            send_free_entry_email(entry_id, camp)
        return jsonify(already=False, result=core.dreidel_public(row))

    # ─────────────── share-and-earn links ───────────────
    signup_attempts = defaultdict(deque)

    def ambassador_public(c, amb, camp):
        sold, _ = core.ambassador_stats(c, amb)
        reward = (camp.get('referral_reward') or '').strip()
        return dict(code=amb['code'], first_name=amb['name'].split()[0][:40], sold=sold,
                    threshold=int(camp['referral_threshold']), reward=reward,
                    earned=bool(reward) and sold >= int(camp['referral_threshold']),
                    free_every=int(camp.get('referral_free_every') or 0), free_progress=core.referral_progress(c, camp, amb),
                    link=request.host_url.rstrip('/') + '/?ref=' + amb['code'])

    @app.get('/api/ambassadors/<code>')
    def ambassador_get(code):
        with connect() as c:
            camp = core.get_campaign(c)
            amb = core.ambassador_by_code(c, code)
            if not amb or not camp.get('referral_enabled'):
                return jsonify(error='Link not found.'), 404
            return jsonify(ambassador_public(c, amb, camp))

    @app.post('/api/ambassadors')
    def ambassador_signup():
        ip = request.remote_addr or '?'
        q, now = signup_attempts[ip], time.time()
        while q and now - q[0] > 3600:
            q.popleft()
        if len(q) >= 20:
            return jsonify(error='Too many requests. Please try again later.'), 429
        d = request.get_json(silent=True) or {}
        name, email = str(d.get('name', '')).strip(), str(d.get('email', '')).strip()
        phone = core.clean_phone(d.get('phone')) if d.get('phone') else ''
        if not (1 <= len(name) <= 120 and len(email) <= 254 and core.EMAIL_RE.fullmatch(email)) or phone is None:
            return jsonify(error='Please enter your name and a valid email address.'), 400
        q.append(now)
        with connect() as c:
            camp = core.get_campaign(c)
            if not camp.get('referral_enabled'):
                return jsonify(error='Sharing links are not available.'), 404
            amb, created = core.get_or_create_ambassador(c, name, email, phone, 'self')
            if created:
                core.log(c, 'public', 'ambassador_created', code=amb['code'], email=email)
            return jsonify(ambassador_public(c, amb, camp))

    def latest_drawing(c):
        d = c.execute('SELECT drawn_at, winners FROM drawings ORDER BY id DESC LIMIT 1').fetchone()
        return {'drawn_at': d['drawn_at'], 'winners': json.loads(d['winners'])} if d and d['drawn_at'] else None

    @app.get('/api/legal')
    def legal_public():
        with connect() as c:
            camp, info = core.get_campaign(c), core.summary(c)
            out = legal.build(camp, info, latest_drawing(c), request.host_url.rstrip('/'))
        out['auth_text'] = core.auth_text(camp, info)
        return jsonify(out)

    @app.get('/api/drawing')
    def drawing_public():
        """Everything needed to independently verify a completed drawing."""
        with connect() as c:
            d = c.execute('SELECT * FROM drawings ORDER BY id DESC LIMIT 1').fetchone()
        if not d:
            return jsonify(drawing=None)
        out = dict(commitment=d['commitment'], committed_at=d['committed_at'], algorithm=d['algorithm'])
        if d['drawn_at']:
            out.update(seed=d['seed'], public_entropy=d['public_entropy'], drawn_at=d['drawn_at'],
                       eligible=json.loads(d['eligible']), eligible_hash=d['eligible_hash'], winners=json.loads(d['winners']))
        return jsonify(drawing=out)

    @app.post('/api/spin')
    def spin():
        d = request.get_json(silent=True) or {}
        name = str(d.get('name', '')).strip()
        email = str(d.get('email', '')).strip()
        phone = core.clean_phone(d.get('phone'))
        rid = str(d.get('request_id', ''))
        if not (1 <= len(name) <= 120 and len(email) <= 254 and core.EMAIL_RE.fullmatch(email)):
            return jsonify(error='Please enter your name and a valid email address.'), 400
        if phone is None:
            return jsonify(error='Please enter a valid phone number.'), 400
        if not core.RID_RE.fullmatch(rid) or d.get('consent') is not True:
            return jsonify(error='Please confirm the payment authorization.'), 400
        if d.get('consent_rules') is not True:
            return jsonify(error='Please confirm your eligibility and agree to the Official Rules.'), 400
        marketing = 1 if d.get('marketing') is True else 0
        ref = str(d.get('ref') or '').strip().lower()[:40]
        pkg = core.package_of(d.get('package'))
        count, fixed_total = core.PACKAGES.get(pkg, (1, None))
        half = pkg == core.HALF_PACKAGE
        half_token = str(d.get('half_offer') or '')
        one_tap = half and d.get('one_tap') is True
        dreidel_token = str(d.get('dreidel') or '') if pkg == 'spin' and not half else ''
        guess_r, guess_x = core.parse_guess(d)
        dreidel_row = None
        dreidel_bonus = []
        saved = None
        offer = {}

        def my_link(camp):
            if not camp.get('referral_enabled'):
                return None
            try:  # a share-link problem must never break the entry confirmation
                with connect() as c2:
                    amb, created = core.get_or_create_ambassador(c2, name, email, phone, 'entrant')
                    if created:
                        core.log(c2, 'public', 'ambassador_created', code=amb['code'], email=email, source='entrant')
                    return ambassador_public(c2, amb, camp)
            except Exception as e:  # noqa: BLE001
                app.logger.warning('share link not created for %s: %s', email, e)
                return None

        bonus = []
        referral_free = []  # free entries this purchase earned for the link owner (numbers are not shown to the buyer)

        def award_referral(camp, amb):
            """Every N tickets bought through someone's link: give the link owner a free entry. Never blocks the paid entry."""
            try:
                c3 = connect()
                try:
                    c3.execute('BEGIN IMMEDIATE')
                    owed = core.referral_owed(c3, camp, amb)
                    lim = int(camp.get('entries_per_person') or 0)
                    if lim:
                        owed = min(owed, max(lim - core.person_entry_count(c3, amb['email']), 0))
                    new_ids = []
                    for k in range(owed):
                        taken = core.active_numbers(c3)
                        available = [x for x in range(1, core.get_max_tickets(c3) + 1) if x not in taken]
                        if not available:
                            break
                        num = secrets.choice(available)
                        cur = c3.execute('''INSERT INTO entries(number,name,email,phone,request_id,amount_cents,status,method,consent_at,
                                             consent_text,rules_version,campaign_number,marketing_opt_in,payment_mode,package,notes)
                                           VALUES(?,?,?,?,?,0,'free','free',?,?,?,?,0,?,?,?)''',
                                         (num, amb['name'], amb['email'], amb['phone'] or '', f'{rid}-ref{k + 1}', core.now_iso(),
                                          f"Free referral entry: every {camp.get('referral_free_every')} tickets bought through link {amb['code']}.",
                                          camp.get('rules_version'), camp.get('campaign_number'), core.PAYMENT_MODE, core.REFERRAL_PACKAGE,
                                          f"Referral reward (link {amb['code']})"))
                        new_ids.append(cur.lastrowid)
                        referral_free.append(num)
                        core.log(c3, 'system', 'referral_entry_awarded', entry_id=cur.lastrowid, number=num, email=amb['email'], code=amb['code'])
                    c3.commit()
                finally:
                    c3.close()
                for eid in new_ids:
                    send_free_entry_email(eid, camp)
            except Exception as ex:  # noqa: BLE001
                app.logger.warning('referral entry not awarded for %s: %s', amb['code'], ex)

        def result(entry, camp):
            with connect() as c2:
                group = core.purchase_group(c2, entry)
                promo = core.promo_window(camp) is not None
                paid_today = core.promo_paid(c2, camp, email) if promo else 0
                guess = core.guess_result(camp, entry, core.get_max_tickets(c2))
            total = sum(e['amount_cents'] for e in group)
            return jsonify(my_link=my_link(camp), number=entry['number'], numbers=[e['number'] for e in group],
                           package=entry['package'], amount=total / 100, amount_display=core.money(total),
                           confirmation=', '.join(core.confirmation_code(e['number']) for e in group), authorization_id=entry['authorization_id'],
                           payment_status=entry['status'], payment_mode=core.PAYMENT_MODE, simulated=not is_stripe, processor=gateway.name,
                           email_status=entry_email_status(entry['id']), title=camp['title'],
                           bonus=bonus, guess=guess, promo=dict(active=promo, buy=core.promo_buy(camp), get=core.promo_get(camp), one_more=promo and core.promo_buy(camp) > 1 and paid_today % core.promo_buy(camp) == core.promo_buy(camp) - 1),
                           half_offer=offer or None, blitz=entry['package'] == 'spin' and entry['amount_cents'] < core.capped(camp, entry['number']) * int(camp['unit_price_cents']),
                           full_number_amount=core.money(core.capped(camp, entry['number']) * int(camp['unit_price_cents'])),
                           capped=entry['package'] in ('spin', 'half') and core.capped(camp, entry['number']) < entry['number'],
                           price_cap=int(camp.get('price_cap') or 0),
                           dreidel=dict(name=core.dreidel_prize(dreidel_row)[3], prize=core.dreidel_prize(dreidel_row)[4],
                                        bonus=dreidel_bonus) if dreidel_row else None)

        def award_bonus(camp):
            """Buy 2 get 1 free: add the free bonus entries this person has earned. Never blocks the paid entry."""
            try:
                c3 = connect()
                try:
                    c3.execute('BEGIN IMMEDIATE')
                    owed = core.bonus_owed(c3, camp, email)
                    lim = int(camp.get('entries_per_person') or 0)
                    if lim:
                        owed = min(owed, max(lim - core.person_entry_count(c3, email), 0))
                    taken = core.active_numbers(c3)
                    available = [n for n in range(1, core.get_max_tickets(c3) + 1) if n not in taken]
                    new_ids = []
                    for k in range(min(owed, len(available))):
                        n = secrets.choice([x for x in available if x not in bonus])
                        cur = c3.execute('''INSERT INTO entries(number,name,email,phone,request_id,amount_cents,status,method,consent_at,
                                             consent_text,rules_version,campaign_number,marketing_opt_in,payment_mode,package,notes)
                                           VALUES(?,?,?,?,?,0,'free','free',?,?,?,?,?,?,?,?)''',
                                         (n, name, email, phone, f'{rid}-bonus{k + 1}', core.now_iso(),
                                          f'Free bonus entry: {core.promo_label(camp)} promotion. Eligibility and Official Rules accepted.',
                                          camp.get('rules_version'), camp.get('campaign_number'), marketing, core.PAYMENT_MODE,
                                          core.BONUS_PACKAGE, core.promo_label(camp).capitalize()))
                        bonus.append(n)
                        new_ids.append(cur.lastrowid)
                        core.log(c3, 'system', 'bonus_entry_awarded', entry_id=cur.lastrowid, number=n, email=email)
                    c3.commit()
                    for eid in new_ids:
                        e = c3.execute('SELECT * FROM entries WHERE id=?', (eid,)).fetchone()
                        core.deliver_email(c3, e, camp)
                        c3.commit()
                        notice = core.staff_notice(c3, e, camp)
                        if notice:
                            core.send_staff_notice(connect, notice, eid)
                finally:
                    c3.close()
            except Exception as e:  # noqa: BLE001
                app.logger.warning('bonus entry not awarded for %s: %s', email, e)

        def entry_email_status(entry_id):
            with connect() as c2:
                r = c2.execute('SELECT status FROM emails WHERE entry_id=? ORDER BY id DESC LIMIT 1', (entry_id,)).fetchone()
            return r['status'] if r else None

        c = connect()
        try:
            prior = c.execute('SELECT * FROM entries WHERE request_id=?', (rid,)).fetchone()
            camp = core.get_campaign(c)
            if prior:  # idempotent retry: never charge twice
                if prior['name'] != name or prior['email'] != email:
                    return jsonify(error='Request conflict.'), 409
                return result(prior, camp)
            info = core.summary(c)
            problem = package_problem(c, camp, info, email, pkg) if info['sales_open'] else None
            if half and not problem and info['sales_open']:
                problem = core.half_offer_problem(c, half_token, email, 'spin', rid)
            if one_tap and not problem:
                o = c.execute('SELECT customer, payment_method, card FROM half_offers WHERE token=?', (half_token,)).fetchone()
                saved = (o['customer'], o['payment_method'], o['card']) if o and o['payment_method'] else None
                if not saved:
                    return jsonify(error='Please enter your card to continue.', half_card_needed=True), 409
            if problem:
                info = dict(info, sales_open=False, sales_message=problem)
            if not info['sales_open']:
                held, hold_id, _ = gateway.authorize(0, email, payment_intent_id=d.get('payment_intent'), request_id=rid) \
                    if d.get('payment_intent') and is_stripe else (False, None, '')
                if held:  # release the card hold: no number can be assigned
                    ok_v, ref, vmsg = gateway.void(hold_id)
                    core.record_txn(c, 'void', 0, ok_v, ref, vmsg + ' (sales closed)', request_id=rid)
                    c.commit()
                return jsonify(error=info['sales_message']), 409
            m, unit = info['max_tickets'], info['unit_price_cents']
            cm = core.capped(camp, m)  # the most a spin can cost
            blitz = pkg == 'spin' and bool(core.blitz_window(camp) or (d.get('blitz') is True and core.blitz_recently_ended(camp)))
            max_auth = fixed_total if fixed_total else unit * cm // 2 if (half or blitz) else unit * cm
            if pkg == core.MAGEN_PACKAGE:
                max_auth = core.magen_max(camp, unit, m)
            dreidel_pct = 0
            if dreidel_token and not blitz:
                err, dreidel_row = core.dreidel_prize_problem(c, dreidel_token, email, 'spin')
                if err:
                    held, hold_id, _ = gateway.authorize(0, email, payment_intent_id=d.get('payment_intent'), request_id=rid) \
                        if d.get('payment_intent') and is_stripe else (False, None, '')
                    if held:
                        ok_v, ref_v, vmsg = gateway.void(hold_id)
                        core.record_txn(c, 'void', 0, ok_v, ref_v, vmsg + ' (dreidel prize not valid)', request_id=rid)
                        c.commit()
                    return jsonify(error=err + ' Your card was not charged.', dreidel_expired=True), 409
                p = core.dreidel_prize(dreidel_row)
                dreidel_pct = p[2] if p[1] == 'pct' else 0
                max_auth = unit * cm * (100 - dreidel_pct) // 100

            # 1. Authorize the maximum possible amount before a number is assigned.
            #    (One-tap half-price spin: nothing is held; the saved card is charged once the number is known.)
            if one_tap:
                ok, auth_id, msg = True, None, 'One-tap: saved card is charged after the spin.'
            else:
                ok, auth_id, msg = gateway.authorize(max_auth, email, payment_intent_id=d.get('payment_intent'), request_id=rid)
                core.record_txn(c, 'authorize', max_auth, ok, auth_id, msg, request_id=rid)
                core.log(c, 'public', 'authorization_' + ('approved' if ok else 'declined'), email=email, amount_cents=max_auth)
                c.commit()
            if not ok:
                return jsonify(error='Your payment authorization was declined. No number was assigned.'), 402

            # 2. Assign a random available number inside a write lock.
            c.execute('BEGIN IMMEDIATE')
            prior = c.execute('SELECT * FROM entries WHERE request_id=?', (rid,)).fetchone()
            if prior:  # a concurrent duplicate submission won the race
                c.rollback()
                ok_v, ref, vmsg = gateway.void(auth_id)
                core.record_txn(c, 'void', max_auth, ok_v, ref, vmsg + ' (duplicate request)', request_id=rid)
                c.commit()
                return result(prior, camp)
            m = core.get_max_tickets(c)
            taken = core.active_numbers(c)
            available = [n for n in range(1, m + 1) if n not in taken]
            if len(available) < count:
                c.rollback()
                ok_v, ref, vmsg = gateway.void(auth_id)
                core.record_txn(c, 'void', max_auth, ok_v, ref, vmsg + ' (sold out)', request_id=rid)
                c.commit()
                return jsonify(error='All entries have been claimed. Your authorization was released.'), 409
            numbers = []
            for _ in range(count):
                numbers.append(secrets.choice([x for x in available if x not in numbers]))
            n = numbers[0]
            if fixed_total:  # fixed price split evenly across the entries (2 for $300 = $150 each)
                amounts = [fixed_total // count] * count
                amounts[0] += fixed_total - sum(amounts)
                consent = core.package_auth_text(camp, pkg)
            elif pkg == core.MAGEN_PACKAGE:
                amounts = [core.magen_amount(camp, n, unit)]
                consent = core.magen_auth_text(camp, info)
            elif blitz:
                amounts = [core.half_amount(core.capped(camp, n), unit)]
                consent = core.half_auth_text(camp, info) + ' (half-price blitz)'
            elif dreidel_row is not None:
                amounts = [core.dreidel_amount(core.capped(camp, n), unit, dreidel_pct)] if dreidel_pct else [core.capped(camp, n) * unit]
                consent = core.auth_text(camp, info) + f" (Chanukah dreidel prize: {core.dreidel_prize(dreidel_row)[4]})"
                used = c.execute('UPDATE dreidel_spins SET used_request_id=? WHERE token=? AND used_request_id IS NULL', (rid, dreidel_token))
                if not used.rowcount:
                    c.rollback()
                    ok_v, ref_v, vmsg = gateway.void(auth_id)
                    core.record_txn(c, 'void', max_auth, ok_v, ref_v, vmsg + ' (dreidel prize already used)', request_id=rid)
                    c.commit()
                    return jsonify(error='This dreidel prize has already been used. Your card was not charged.'), 409
            elif half:
                amounts = [core.half_amount(core.capped(camp, n), unit)]
                consent = core.half_auth_text(camp, info)
                used = c.execute('UPDATE half_offers SET used_request_id=? WHERE token=? AND used_request_id IS NULL', (rid, half_token))
                if not used.rowcount:  # someone already used this offer in a parallel request
                    c.rollback()
                    ok_v, ref, vmsg = gateway.void(auth_id)
                    core.record_txn(c, 'void', max_auth, ok_v, ref, vmsg + ' (half-price offer already used)', request_id=rid)
                    c.commit()
                    return jsonify(error='This half-price offer has already been used.'), 409
            else:
                amounts = [core.capped(camp, n) * unit]
                consent = core.auth_text(camp, info)
            amount = sum(amounts)
            ref_amb = core.ambassador_by_code(c, ref) if ref and camp.get('referral_enabled') else None
            if ref_amb and ref_amb['email'].lower() == email.lower():
                ref_amb = None  # your own link doesn't count
            entry_ids = []
            g_on = core.guess_on(camp)  # "Call your number": the guess is locked in before the number is drawn
            g_max = core.get_max_tickets(c)
            for i, (num, amt) in enumerate(zip(numbers, amounts)):
                gr = guess_r if g_on and i == 0 else None
                gx = guess_x if g_on and i == 0 and guess_x and guess_x <= g_max else None
                cur = c.execute('''INSERT INTO entries(number,name,email,phone,request_id,amount_cents,status,authorization_id,
                                     method,consent_at,consent_text,rules_version,campaign_number,marketing_opt_in,ref_code,payment_mode,package,
                                     guess_range,guess_exact)
                                   VALUES(?,?,?,?,?,?,'pending_capture',?,'donation',?,?,?,?,?,?,?,?,?,?)''',
                                (num, name, email, phone, rid if i == 0 else f'{rid}-{i + 1}', amt, auth_id, core.now_iso(),
                                 consent + ' | Eligibility and Official Rules accepted.',
                                 camp.get('rules_version'), camp.get('campaign_number'), marketing, ref_amb['code'] if ref_amb else None,
                                 core.PAYMENT_MODE, pkg, gr, gx))
                entry_ids.append(cur.lastrowid)
                core.log(c, 'public', 'number_assigned', entry_id=cur.lastrowid, number=num, amount_cents=amt, package=pkg,
                         rules_version=camp.get('rules_version'), marketing_opt_in=marketing)
            entry_id = entry_ids[0]
            c.commit()

            # 3. Capture exactly the assigned amount.
            if one_tap:
                ok_c, pi_id, cap_id, cmsg = gateway.charge_saved(saved[0], saved[1], amount, email, rid,
                                                                 f"{camp['title']} half-price entry #{n}")
                core.record_txn(c, 'charge_saved', amount, ok_c, cap_id or pi_id, cmsg, entry_id=entry_id, request_id=rid)
                if not ok_c:  # it didn't go through: give the number back and let them use another card
                    c.execute("UPDATE entries SET status='released', notes=?, updated=CURRENT_TIMESTAMP WHERE id=?",
                              ('One-tap card charge failed: ' + str(cmsg)[:200], entry_id))
                    c.execute('UPDATE half_offers SET used_request_id=NULL, claimed_at=? WHERE token=?', (core.time.time(), half_token))
                    core.log(c, 'public', 'one_tap_failed', entry_id=entry_id, number=n, message=cmsg)
                    c.commit()
                    return jsonify(error=f"We couldn't charge your {saved[2]}. You can use another card below; the offer is still open.",
                                   half_card_needed=True), 402
                c.execute('UPDATE entries SET authorization_id=? WHERE id=?', (pi_id, entry_id))
            else:
                ok_c, cap_id, cmsg = gateway.capture(auth_id, amount, email)
                core.record_txn(c, 'capture', amount, ok_c, cap_id, cmsg, entry_id=entry_id, request_id=rid)
            c.executemany("UPDATE entries SET status=?, capture_id=?, updated=CURRENT_TIMESTAMP WHERE id=?",
                          [('paid' if ok_c else 'capture_failed', cap_id, i) for i in entry_ids])
            core.log(c, 'public', 'capture_' + ('succeeded' if ok_c else 'failed'), entry_id=entry_id, amount_cents=amount)
            if not ok_c and dreidel_row is not None:  # payment failed: they keep their dreidel prize
                c.execute('UPDATE dreidel_spins SET used_request_id=NULL WHERE token=? AND used_request_id=?', (dreidel_token, rid))
            c.commit()
            entry = c.execute('SELECT * FROM entries WHERE id=?', (entry_id,)).fetchone()

            if ok_c:
                core.update_reward(c, camp, ref_amb)
                core.update_reward(c, camp, c.execute('SELECT * FROM ambassadors WHERE lower(email)=lower(?)', (email,)).fetchone())
                c.commit()
                alert_rewards()

            # 4. Confirmation email (logged to the outbox unless SMTP is configured), then the staff alert.
            if ok_c:
                core.deliver_email(c, entry, camp)
                c.commit()
                for eid in entry_ids:
                    notice = core.staff_notice(c, c.execute('SELECT * FROM entries WHERE id=?', (eid,)).fetchone(), camp)
                    if notice:
                        core.send_staff_notice(connect, notice, eid)
                if ref_amb:
                    award_referral(camp, ref_amb)
                # tell the link owner so they can thank the buyer
                rows = [c.execute('SELECT * FROM entries WHERE id=?', (eid,)).fetchone() for eid in entry_ids]
                notice = core.ambassador_notice(c, ref_amb, rows, camp) if ref_amb and core.SITE_URL else None
                if notice:
                    core.send_staff_notice(connect, notice, entry_id)
                award_bonus(camp)
                if dreidel_row is not None:
                    c.execute('UPDATE dreidel_spins SET used_entry_id=? WHERE token=?', (entry_id, dreidel_token))
                    c.commit()
                if dreidel_row is not None and core.dreidel_prize(dreidel_row)[1] == 'bogo':
                    try:
                        c.execute('BEGIN IMMEDIATE')
                        bid, bn = give_free_entry(c, camp, name, email, phone, f'{rid}-dreidel',
                                                  f"Free entry won on the Chanukah dreidel ({dreidel_row['letter']}: buy 1, get 1 free). Eligibility and Official Rules accepted.",
                                                  f"Chanukah dreidel: {dreidel_row['letter']}", marketing)
                        c.execute('UPDATE dreidel_spins SET free_number=? WHERE token=?', (bn, dreidel_token))
                        c.commit()
                        if bid:
                            dreidel_bonus.append(bn)
                            send_free_entry_email(bid, camp)
                    except Exception as ex:  # noqa: BLE001
                        c.rollback()
                        app.logger.warning('dreidel shin entry not awarded for %s: %s', email, ex)
                if pkg == 'spin' and dreidel_row is None and core.half_active(camp) and core.summary(c)['remaining'] > 0:
                    saved_card = gateway.saved_card(auth_id) if hasattr(gateway, 'saved_card') else None
                    offer.update(token=core.new_half_offer(c, entry, saved_card), seconds=core.HALF_OFFER_SECONDS,
                                 card=saved_card[2] if saved_card else None)
                    c.commit()
            return result(entry, camp)
        finally:
            c.close()

    # ─────────────── admin auth ───────────────
    def authorized():
        if session.get('admin') == admin_user:
            return True
        return hmac.compare_digest(request.headers.get('Authorization', ''), 'Bearer ' + api_token)

    def actor():
        return 'admin:' + (session.get('admin') or 'api-token')

    def alert_rewards():
        """Email staff when anyone reaches the ambassador goal (once per person)."""
        try:
            with connect() as c3:
                c3.execute('BEGIN IMMEDIATE')
                notices = core.reward_alert_notices(c3, core.get_campaign(c3))
                c3.commit()
            for n in notices:
                core.send_staff_notice(connect, n, None)
        except Exception as e:  # noqa: BLE001
            app.logger.warning('reward alert failed: %s', e)

    reward_check = {'done': False}

    @app.before_request
    def catch_up_reward_alerts():
        # once after each start: report anyone who already reached the goal
        if not reward_check['done']:
            reward_check['done'] = True
            threading.Thread(target=alert_rewards, daemon=True).start()

    @app.before_request
    def remember_site_url():
        # Links in emails use the address people actually visit (custom domain), never an internal health-check host.
        host = request.host.split(':')[0]
        if not os.environ.get('RAFFLE_SITE_URL') and '.' in host and not host.replace('.', '').isdigit():
            if not core.SITE_URL or not host.endswith('onrender.com'):
                core.SITE_URL = request.host_url.rstrip('/')

    @app.before_request
    def admin_guard():
        p = request.path
        if not p.startswith('/api/admin') or p in ('/api/admin/login',):
            return None
        if not authorized():
            return jsonify(error='Please sign in.'), 401
        if request.method != 'GET' and session.get('admin'):
            # CSRF: session-authenticated writes must come from our own scripts (custom header + same origin).
            origin = request.headers.get('Origin')
            if request.headers.get('X-Requested-With') != 'raffle-admin' or (origin and origin.rstrip('/') != request.host_url.rstrip('/')):
                return jsonify(error='Request blocked.'), 403
        return None

    @app.post('/api/admin/login')
    def login():
        ip = request.remote_addr or '?'
        q = login_attempts[ip]
        now = time.time()
        while q and now - q[0] > 300:
            q.popleft()
        if len(q) >= 8:
            return jsonify(error='Too many attempts. Try again in a few minutes.'), 429
        d = request.get_json(silent=True) or {}
        u, p = str(d.get('username', '')), str(d.get('password', ''))
        if hmac.compare_digest(u, admin_user) & hmac.compare_digest(p, admin_password):
            session.clear()
            session.permanent = True
            session['admin'] = admin_user
            q.clear()
            with connect() as c:
                core.log(c, 'admin:' + admin_user, 'login', ip=ip)
            return jsonify(ok=True, user=admin_user)
        q.append(now)
        with connect() as c:
            core.log(c, 'public', 'login_failed', ip=ip, username=u[:60])
        return jsonify(error='Invalid username or password.'), 401

    @app.post('/api/admin/logout')
    def logout():
        session.clear()
        return jsonify(ok=True)

    @app.get('/api/admin/me')
    def me():
        return jsonify(user=session.get('admin') or 'api-token')

    # ─────────────── admin data ───────────────
    @app.get('/api/admin')
    def admin():
        with connect() as c:
            rows = [dict(r) for r in c.execute('''SELECT id,number,name,email,phone,amount_cents,status,authorization_id,capture_id,
                     refund_id,created,updated,method,street,city,state,zip,country,consent_at,consent_text,rules_version,
                     campaign_number,marketing_opt_in,received_at,notes,package,guess_range,guess_exact,guess_given_at FROM entries ORDER BY id DESC''')]
            camp_g, max_g = core.get_campaign(c), core.get_max_tickets(c)
            for r in rows:
                r['guess'] = core.guess_result(camp_g, r, max_g)
                r['amount'] = r['amount_cents'] / 100
                r['package_label'] = core.PACKAGE_LABELS.get(r['package'], 'Spin') if r['method'] != 'free' else 'Free'
                if r['package'] == core.BONUS_PACKAGE:
                    r['package_label'] = 'Bonus: free entry (' + (r.get('notes') or 'promotion') + ')'
                if r['package'] == core.DREIDEL_PACKAGE:
                    r['package_label'] = 'Free: ' + (r.get('notes') or 'Chanukah dreidel prize')
                if r['package'] in core.OFFLINE_PACKAGES and r['capture_id']:
                    r['package_label'] = r['capture_id']
                last = c.execute('SELECT status FROM emails WHERE entry_id=? ORDER BY id DESC LIMIT 1', (r['id'],)).fetchone()
                r['email_status'] = last['status'] if last else None
            paid = sum(r['amount_cents'] for r in rows if r['status'] == 'paid')
            refunded = sum(r['amount_cents'] for r in rows if r['status'] == 'refunded')
            highest = c.execute("SELECT MAX(number) FROM entries WHERE status != 'released'").fetchone()[0] or 0
            counts = {s: sum(1 for r in rows if r['status'] == s) for s in ('paid', 'pending_capture', 'capture_failed', 'refunded', 'released', 'free', 'disqualified')}
            info = core.summary(c)
        return jsonify(entries=rows, total=paid / 100, refunded_total=refunded / 100, highest_issued=highest, counts=counts, **info)

    @app.get('/api/admin/guess-winners')
    def guess_winners():
        """'Call your number' winners on completed entries (paid or free), newest first."""
        with connect() as c:
            camp, m = core.get_campaign(c), core.get_max_tickets(c)
            rows = c.execute('''SELECT * FROM entries WHERE (guess_range IS NOT NULL OR guess_exact IS NOT NULL)
                                AND status IN ('paid','free') ORDER BY id DESC''').fetchall()
            out, calls = [], len(rows)
            for r in rows:
                g = core.guess_result(camp, r, m)
                if g and g['won']:
                    out.append(dict(entry_id=r['id'], number=r['number'], name=r['name'], email=r['email'], phone=r['phone'],
                                    created=r['created'], won=g['won'], prize=g['prize'], given_at=r['guess_given_at'],
                                    called=(f"{g['range'][0]}–{g['range'][1]}" if g['range'] else '') + (' · ' if g['range'] and g['exact'] else '') + (f"#{g['exact']}" if g['exact'] else '')))
        return jsonify(winners=out, calls=calls, enabled=core.guess_on(camp), ranges=core.guess_ranges(m))

    @app.post('/api/admin/guess-given')
    def guess_given():
        d = request.get_json(silent=True) or {}
        with connect() as c:
            e = c.execute('SELECT id FROM entries WHERE id=?', (int(d.get('entry_id') or 0),)).fetchone()
            if not e:
                return jsonify(error='Entry not found.'), 404
            c.execute('UPDATE entries SET guess_given_at=? WHERE id=?', (core.now_iso() if d.get('given') else None, e['id']))
            core.log(c, actor(), 'guess_prize_given' if d.get('given') else 'guess_prize_ungiven', entry_id=e['id'])
            c.commit()
        return jsonify(ok=True)

    @app.get('/api/admin/transactions')
    def transactions():
        with connect() as c:
            rows = [dict(r) for r in c.execute('''SELECT t.*, e.number, e.email FROM transactions t LEFT JOIN entries e ON e.id=t.entry_id
                                                  ORDER BY t.id DESC LIMIT 2000''')]
        return jsonify(transactions=rows)

    @app.get('/api/admin/emails')
    def emails():
        with connect() as c:
            rows = [dict(r) for r in c.execute('''SELECT m.id,m.entry_id,m.to_addr,m.subject,m.status,m.error,m.created,m.sent_at,e.number
                                                  FROM emails m LEFT JOIN entries e ON e.id=m.entry_id ORDER BY m.id DESC LIMIT 2000''')]
        return jsonify(emails=rows)

    @app.get('/api/admin/emails/<int:eid>')
    def email_preview(eid):
        with connect() as c:
            r = c.execute('SELECT * FROM emails WHERE id=?', (eid,)).fetchone()
        if not r:
            return jsonify(error='Not found.'), 404
        return jsonify(dict(r))

    @app.get('/api/admin/activity')
    def activity():
        with connect() as c:
            rows = [dict(r) for r in c.execute('SELECT * FROM activity ORDER BY id DESC LIMIT 1000')]
        return jsonify(activity=rows)

    def load_entry(c, entry_id):
        return c.execute('SELECT * FROM entries WHERE id=?', (entry_id,)).fetchone()

    @app.post('/api/admin/entries/<int:entry_id>/resend-email')
    def resend(entry_id):
        with connect() as c:
            e = load_entry(c, entry_id)
            if not e or e['status'] not in core.ELIGIBLE_STATUSES:
                return jsonify(error='Only paid or free entries can receive a confirmation.'), 409
            if not e['email']:
                return jsonify(error='This entry has no email address.'), 409
            status = core.deliver_email(c, e, core.get_campaign(c), actor())
        return jsonify(ok=True, email_status=status)

    @app.post('/api/admin/entries/<int:entry_id>/retry-capture')
    def retry_capture(entry_id):
        c = connect()
        try:
            c.execute('BEGIN IMMEDIATE')
            e = load_entry(c, entry_id)
            if not e or e['status'] not in ('capture_failed', 'pending_capture'):
                c.rollback()
                return jsonify(error='This entry has no failed payment to retry.'), 409
            group = [g for g in core.purchase_group(c, e) if g['status'] in ('capture_failed', 'pending_capture')]
            total = sum(g['amount_cents'] for g in group)  # a '2 for $300' purchase is one charge
            ids = [g['id'] for g in core.purchase_group(c, e)]  # attempts on any entry of the purchase share the Stripe key
            attempts = c.execute(f"SELECT COUNT(*) FROM transactions WHERE kind='capture' AND entry_id IN ({','.join('?' * len(ids))})",
                                 ids).fetchone()[0]
            ok, ref, msg = gateway.capture(e['authorization_id'], total, e['email'], attempt=attempts + 1)
            core.record_txn(c, 'capture', total, ok, ref, msg + ' (admin retry)', entry_id=entry_id)
            if ok:
                c.executemany("UPDATE entries SET status='paid', capture_id=?, updated=CURRENT_TIMESTAMP WHERE id=?",
                              [(ref, g['id']) for g in group])
            core.log(c, actor(), 'capture_retry_' + ('succeeded' if ok else 'failed'), entry_id=entry_id)
            c.commit()
            if ok:
                core.deliver_email(c, load_entry(c, entry_id), core.get_campaign(c), actor())
                c.commit()
            return jsonify(ok=ok, message=msg)
        finally:
            c.close()

    @app.post('/api/admin/entries/<int:entry_id>/release')
    def release(entry_id):
        """Void a failed authorization and return the number to the pool."""
        c = connect()
        try:
            c.execute('BEGIN IMMEDIATE')
            e = load_entry(c, entry_id)
            if not e or e['status'] not in ('capture_failed', 'pending_capture'):
                c.rollback()
                return jsonify(error='Only entries with a failed payment can be released.'), 409
            group = [g for g in core.purchase_group(c, e) if g['status'] in ('capture_failed', 'pending_capture')]
            ok, ref, msg = gateway.void(e['authorization_id'])  # releases the whole card hold
            core.record_txn(c, 'void', sum(g['amount_cents'] for g in group), ok, ref, msg, entry_id=entry_id)
            for g in group:
                c.execute("UPDATE entries SET status='released', updated=CURRENT_TIMESTAMP WHERE id=?", (g['id'],))
                core.log(c, actor(), 'entry_released', entry_id=g['id'], number=g['number'])
            c.commit()
            return jsonify(ok=True)
        finally:
            c.close()

    @app.post('/api/admin/entries/<int:entry_id>/refund')
    def refund(entry_id):
        d = request.get_json(silent=True) or {}
        reason = str(d.get('reason', '')).strip()[:300]
        c = connect()
        try:
            c.execute('BEGIN IMMEDIATE')
            e = load_entry(c, entry_id)
            if not e or e['status'] != 'paid':
                c.rollback()
                return jsonify(error='Only paid entries can be refunded.'), 409
            if e['package'] in core.OFFLINE_PACKAGES:
                ok, ref, msg = True, None, f"Ticket #{e['number']} voided. Return the {core.money(e['amount_cents'])} ({e['capture_id']}) to the donor by hand."
            else:
                ok, ref, msg = gateway.refund(e['capture_id'], e['amount_cents'], key=f"entry-{entry_id}")
            core.record_txn(c, 'refund', e['amount_cents'], ok, ref, msg + (f' Reason: {reason}' if reason else ''), entry_id=entry_id)
            if ok:  # refunded tickets are void for the drawing; the number is not re-issued
                c.execute("UPDATE entries SET status='refunded', refund_id=?, updated=CURRENT_TIMESTAMP WHERE id=?", (ref, entry_id))
            core.log(c, actor(), 'refund_' + ('issued' if ok else 'failed'), entry_id=entry_id, number=e['number'], reason=reason)
            c.commit()
            return jsonify(ok=ok, message=msg)
        finally:
            c.close()

    @app.post('/api/admin/offline-entries')
    def offline_entry_add():
        """Record a donation paid by check or cash. Each entry gets a random unused number, like every other entry."""
        d = request.get_json(silent=True) or {}
        f = {k: str(d.get(k, '') or '').strip() for k in ('name', 'email', 'kind', 'check_number', 'notes', 'request_id')}
        phone = core.clean_phone(d.get('phone')) if str(d.get('phone') or '').strip() else ''
        if not f['name']:
            return jsonify(error='Enter the donor\'s name.'), 400
        if f['email'] and not core.EMAIL_RE.fullmatch(f['email']):
            return jsonify(error='That email address does not look right.'), 400
        if phone is None:
            return jsonify(error='That phone number does not look right.'), 400
        if f['kind'] not in core.OFFLINE_PACKAGES:
            return jsonify(error='Choose check or cash.'), 400
        if any(len(v) > 300 for v in f.values()):
            return jsonify(error='A field is too long.'), 400
        try:
            total = round(float(str(d.get('amount', '')).replace('$', '').replace(',', '')) * 100)
            count = int(d.get('entries', 0))
        except ValueError:
            return jsonify(error='Enter the amount and the number of entries.'), 400
        if total < 100 or total > 10_000_00:
            return jsonify(error='Enter an amount between $1 and $10,000.'), 400
        if count < 1 or count > 20 or count * 100 > total:
            return jsonify(error='Enter between 1 and 20 entries (at least $1 per entry).'), 400
        if not core.RID_RE.fullmatch(f['request_id']):
            return jsonify(error='Missing request id.'), 400
        c = connect()
        try:
            c.execute('BEGIN IMMEDIATE')
            prior = c.execute('SELECT * FROM entries WHERE request_id=?', (f['request_id'],)).fetchone()
            if prior:
                c.rollback()
                group = core.purchase_group(c, prior)
                return jsonify(ok=True, numbers=[e['number'] for e in group], duplicate_request=True)
            camp = core.get_campaign(c)
            lim = int(camp.get('entries_per_person') or 0)
            if f['email'] and lim > 0 and core.person_entry_count(c, f['email']) + count > lim:
                c.rollback()
                return jsonify(error=f'This would go over the limit of {lim} entries per person.'), 409
            m = core.get_max_tickets(c)
            taken = core.active_numbers(c)
            available = [n for n in range(1, m + 1) if n not in taken]
            if len(available) < count:
                c.rollback()
                return jsonify(error=f'Only {len(available)} numbers are left.'), 409
            numbers = []
            for _ in range(count):
                n = secrets.choice(available)
                available.remove(n)
                numbers.append(n)
            base, extra = divmod(total, count)
            group_id = f"{f['kind']}-{f['request_id']}"
            ref = f"{core.PACKAGE_LABELS[f['kind']]}{' #' + f['check_number'] if f['check_number'] else ''}"
            ids = []
            for i, n in enumerate(numbers):
                amt = base + (extra if i == 0 else 0)
                rid = f['request_id'] if i == 0 else f"{f['request_id']}-{i + 1}"
                cur = c.execute('''INSERT INTO entries(number,name,email,phone,request_id,amount_cents,status,authorization_id,capture_id,
                                     method,consent_at,consent_text,rules_version,campaign_number,notes,payment_mode,package)
                                   VALUES(?,?,?,?,?,?,'paid',?,?,'donation',?,?,?,?,?,?,?)''',
                                (n, f['name'], f['email'], phone, rid, amt, group_id, ref, core.now_iso(),
                                 f'{ref} received in person and recorded by staff.', camp.get('rules_version'),
                                 camp.get('campaign_number'), f['notes'], core.PAYMENT_MODE, f['kind']))
                ids.append(cur.lastrowid)
                core.record_txn(c, 'offline', amt, True, ref, f'{ref} recorded by {actor()}', entry_id=cur.lastrowid, request_id=rid)
                core.log(c, actor(), 'offline_entry_recorded', entry_id=cur.lastrowid, number=n, amount_cents=amt, kind=f['kind'],
                         check_number=f['check_number'])
            if f['email']:
                core.update_reward(c, camp, c.execute('SELECT * FROM ambassadors WHERE lower(email)=lower(?)', (f['email'],)).fetchone())
            c.commit()
            alert_rewards()
            entry = load_entry(c, ids[0])
            email_status = core.deliver_email(c, entry, camp, actor()) if f['email'] else None
            c.commit()
            for i in ids:
                notice = core.staff_notice(c, load_entry(c, i), camp)
                if notice:
                    core.send_staff_notice(connect, notice, i)
            return jsonify(ok=True, numbers=numbers, email_status=email_status)
        finally:
            c.close()

    @app.post('/api/admin/free-entries')
    def free_entry_add():
        """Register a verified mail-in (free) entry. It gets a random unused number from the same pool, with no payment."""
        d = request.get_json(silent=True) or {}
        f = {k: str(d.get(k, '') or '').strip() for k in ('first', 'last', 'email', 'street', 'city', 'state', 'zip', 'country',
                                                        'received_at', 'notes', 'request_id')}
        phone = core.clean_phone(d.get('phone'))
        name = f"{f['first']} {f['last']}".strip()
        missing = [k for k in ('first', 'last', 'street', 'city', 'state', 'zip', 'country', 'received_at') if not f[k]]
        if missing or phone is None or not core.EMAIL_RE.fullmatch(f['email']):
            return jsonify(error='Every field on the form is required: ' + ', '.join(missing or ['valid email and phone'])), 400
        if any(len(v) > 300 for v in f.values()):
            return jsonify(error='A field is too long.'), 400
        if d.get('certified') is not True or d.get('signed') is not True:
            return jsonify(error='The form must include the signed eligibility certification and agreement to the Official Rules.'), 400
        if not core.RID_RE.fullmatch(f['request_id']):
            return jsonify(error='Missing request id.'), 400
        try:
            received = core.datetime.fromisoformat(f['received_at'])
        except ValueError:
            return jsonify(error='Enter the date the entry was received.'), 400
        c = connect()
        try:
            c.execute('BEGIN IMMEDIATE')
            prior = c.execute('SELECT * FROM entries WHERE request_id=?', (f['request_id'],)).fetchone()
            if prior:
                c.rollback()
                return jsonify(ok=True, number=prior['number'], entry_id=prior['id'], duplicate_request=True)
            camp = core.get_campaign(c)
            if not camp.get('free_entry_enabled'):
                c.rollback()
                return jsonify(error='Free entry is not enabled for this campaign.'), 409
            start, end = (core.datetime.fromisoformat(camp[k]) if camp.get(k) else None for k in ('start_at', 'end_at'))
            if (start and received < start) or (end and received > end):
                c.rollback()
                return jsonify(error='This entry was received outside the Entry Period and is void.'), 409
            if core.limit_reached(c, camp, f['email']):
                c.rollback()
                return jsonify(error='This person has already reached the per-person entry limit.'), 409
            mlim = int(camp.get('mailin_per_person') or 0)
            if mlim and core.mailin_count(c, f['email'], name, f['street'], f['zip']) >= mlim:
                c.rollback()
                return jsonify(error=f'This person already has {mlim} free mail-in entr{"y" if mlim == 1 else "ies"}, the limit per person. '
                                     'This one is void; keep the form on file.'), 409
            same = c.execute('''SELECT number FROM entries WHERE method='free' AND status='free' AND lower(name)=lower(?)
                                 AND lower(street)=lower(?) AND zip=? AND received_at=?''', (name, f['street'], f['zip'], f['received_at'])).fetchone()
            if same and d.get('allow_duplicate') is not True:
                c.rollback()
                return jsonify(error=f'An identical free entry received the same day is already registered (#{same[0]}). '
                                     'Confirm it is a separate envelope to register it.', possible_duplicate=same[0]), 409
            m = core.get_max_tickets(c)
            taken = core.active_numbers(c)
            available = [n for n in range(1, m + 1) if n not in taken]
            if not available:
                c.rollback()
                return jsonify(error='All entries have been issued. This free entry cannot be accepted.'), 409
            n = secrets.choice(available)
            gr, gx = core.parse_guess(d) if core.guess_on(camp) else (None, None)
            gx = gx if gx and gx <= m else None
            cur = c.execute('''INSERT INTO entries(number,name,email,phone,request_id,amount_cents,status,method,street,city,state,zip,
                                 country,consent_at,consent_text,rules_version,campaign_number,received_at,notes,payment_mode,guess_range,guess_exact)
                               VALUES(?,?,?,?,?,0,'free','free',?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                            (n, name, f['email'], phone, f['request_id'], f['street'], f['city'], f['state'], f['zip'], f['country'],
                             core.now_iso(), 'Signed mail-in form: eligibility certification and Official Rules agreement.',
                             camp.get('rules_version'), camp.get('campaign_number'), f['received_at'], f['notes'], core.PAYMENT_MODE, gr, gx))
            entry_id = cur.lastrowid
            core.log(c, actor(), 'free_entry_registered', entry_id=entry_id, number=n, received_at=f['received_at'])
            c.commit()
            entry = load_entry(c, entry_id)
            email_status = core.deliver_email(c, entry, camp, actor())
            c.commit()
            notice = core.staff_notice(c, entry, camp)
            if notice:
                core.send_staff_notice(connect, notice, entry['id'])
            return jsonify(ok=True, number=n, entry_id=entry_id, email_status=email_status)
        finally:
            c.close()

    @app.post('/api/admin/entries/<int:entry_id>/disqualify')
    def disqualify(entry_id):
        d = request.get_json(silent=True) or {}
        reason = str(d.get('reason', '')).strip()[:300]
        with connect() as c:
            e = load_entry(c, entry_id)
            if not e or e['status'] != 'free':
                return jsonify(error='Only free entries can be disqualified here; refund paid entries instead.'), 409
            c.execute("UPDATE entries SET status='disqualified', notes=trim(coalesce(notes,'')||' Disqualified: '||?), "
                      "updated=CURRENT_TIMESTAMP WHERE id=?", (reason, entry_id))
            core.log(c, actor(), 'entry_disqualified', entry_id=entry_id, number=e['number'], reason=reason)
        return jsonify(ok=True, message=f"Entry #{e['number']} disqualified.")

    # ─────────────── pre-launch checklist ───────────────
    def checklist_items(c):
        camp, info = core.get_campaign(c), core.summary(c)
        manual = json.loads((c.execute("SELECT value FROM settings WHERE key='checklist'").fetchone() or ['{}'])[0])
        filled = lambda *ks: all(str(camp.get(k) or '').strip() for k in ks)  # noqa: E731
        auto = [
            ('Campaign information', [
                ('org', 'Organization details: legal name, nonprofit status, EIN, address, email, phone',
                 filled('org_legal_name', 'org_nonprofit_status', 'org_ein', 'org_address', 'org_email', 'org_phone')),
                ('campaign', 'Campaign number and purpose', filled('campaign_number', 'campaign_purpose')),
                ('dates', 'Entry opening and closing dates, and the drawing date (Admin → Campaign → Entries & schedule)',
                 filled('start_at', 'end_at', 'drawing_date')),
                ('prize', 'Prize value and eligibility', filled('prize_arv', 'eligible_regions')),
            ]),
            ('Website setup', [
                ('admin_pw', 'Private admin password set', admin_password != 'local-demo-only'),
                ('secret', 'Session secret key set (RAFFLE_SECRET_KEY)', bool(os.environ.get('RAFFLE_SECRET_KEY'))),
                ('https', 'Served over HTTPS with secure cookies (RAFFLE_SECURE_COOKIES=1)', app.config['SESSION_COOKIE_SECURE']),
                ('smtp', 'Confirmation emails send (SMTP_* settings, including the Gmail app password)', core.smtp_configured()),
                ('stripe', 'Stripe connected (STRIPE_SECRET_KEY / STRIPE_PUBLISHABLE_KEY)', is_stripe),
                ('live', 'Live payments on (live Stripe keys + RAFFLE_LIVE_PAYMENTS=1)', gateway.name == 'stripe_live'),
                ('test_cleared', 'Test entries cleared (Launch checklist → Clear test entries)', core.PAYMENT_MODE == 'live' and core.test_entry_count(c) == 0),
                ('indexing', 'Search engines allowed (RAFFLE_ALLOW_INDEXING=1, at public launch)', os.environ.get('RAFFLE_ALLOW_INDEXING') == '1'),
            ]),
            ('Approvals', [
                ('legal', 'Legal review complete (Admin → Campaign → Approvals)', camp.get('legal_approval_status') == 'approved'),
                ('processor', 'Stripe approval in writing (Admin → Campaign → Approvals)', camp.get('processor_approval_status') == 'approved'),
            ]),
        ]
        prize_note = (f"Current prize value {camp.get('prize_arv') or 'not set'}. Registration and a bond apply only above $5,000 "
                      f"in total prizes; re-check if the prize grows.")
        manual_items = [
            ('Approvals', [
                ('m_structure', 'Confirm the New York structure (free-entry sweepstakes with mail-in entry) and that the random '
                                '$1–$360 donation format is permitted', ''),
                ('m_369e', 'NY Secretary of State game-of-chance registration and bond (GBL § 369-e), if required', prize_note),
                ('m_states', 'Confirm eligible states (nationwide preferred) and exclude any that restrict this format', ''),
                ('m_stripe', 'Stripe: written approval to accept giveaway donations on the organization’s own account', ''),
            ]),
            ('Prize', [
                ('m_giftcards', 'Final gift card terms and prize sources entered in Admin → Campaign → Giveaway rules', ''),
                ('m_brands', 'Permission to use restaurant logos and photos, and the Uber name', ''),
                ('m_tax', 'Winner tax process: collect W-9, issue Form 1099 if required', ''),
            ]),
            ('Launch', [
                ('m_gmail', 'Create a Gmail app password for yismachspin@gmail.com and enter it as SMTP_PASSWORD on Render', ''),
                ('m_render', 'Deploy to Render (render.yaml) with the persistent disk, and connect the custom domain', ''),
                ('m_test', 'End-to-end test on the live site: test-card donation, mail-in entry, emails, drawing on a copy', ''),
                ('m_zoom', 'Schedule the Zoom drawing, share the link with entrants, and record it', ''),
                ('m_live', 'Switch Stripe to live keys (a developer change, only after the approvals above)', ''),
            ]),
        ]
        out = []
        for group, items in auto:
            for key, label, done in items:
                out.append(dict(id=key, group=group, label=label, done=bool(done), auto=True))
        for group, items in manual_items:
            for key, label, note in items:
                m = manual.get(key, {})
                out.append(dict(id=key, group=group, label=label, auto=False, done=bool(m.get('done')), note=m.get('note', ''),
                                hint=note, updated=m.get('at'), by=m.get('by')))
        return out

    @app.get('/api/admin/checklist')
    def checklist():
        with connect() as c:
            items = checklist_items(c)
            tests = core.test_entry_count(c)
        return jsonify(items=items, done=sum(i['done'] for i in items), total=len(items),
                       live_payments=gateway.name == 'stripe_live', payments=gateway.name, test_entries=tests)

    @app.post('/api/admin/checklist/<key>')
    def checklist_set(key):
        d = request.get_json(silent=True) or {}
        c = connect()
        try:
            c.execute('BEGIN IMMEDIATE')
            if key not in {i['id'] for i in checklist_items(c) if not i['auto']}:
                c.rollback()
                return jsonify(error='Unknown or automatic checklist item.'), 404
            row = c.execute("SELECT value FROM settings WHERE key='checklist'").fetchone()
            manual = json.loads(row[0]) if row else {}
            manual[key] = dict(done=bool(d.get('done')), note=str(d.get('note', '') or '').strip()[:500], at=core.now_iso(), by=actor())
            c.execute("INSERT INTO settings(key,value) VALUES('checklist',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                      (json.dumps(manual),))
            core.log(c, actor(), 'checklist_updated', item=key, done=manual[key]['done'], note=manual[key]['note'])
            c.commit()
            return jsonify(ok=True)
        finally:
            c.close()

    @app.get('/api/admin/ambassadors')
    def admin_ambassadors():
        with connect() as c:
            camp = core.get_campaign(c)
            th = int(camp['referral_threshold'])
            rows = []
            for a in c.execute('SELECT * FROM ambassadors ORDER BY id DESC'):
                sold, raised = core.ambassador_stats(c, a)
                rows.append(dict(a, sold=sold, raised=raised / 100, earned=bool(camp.get('referral_reward')) and sold >= th,
                                 link=request.host_url.rstrip('/') + '/?ref=' + a['code']))
            rows.sort(key=lambda r: (-r['sold'], -r['raised'], r['id']))
        return jsonify(ambassadors=rows, threshold=th, reward=camp['referral_reward'])

    @app.post('/api/admin/ambassadors')
    def admin_ambassador_add():
        d = request.get_json(silent=True) or {}
        name, email = str(d.get('name', '')).strip(), str(d.get('email', '')).strip()
        phone = core.clean_phone(d.get('phone')) if d.get('phone') else ''
        if not (1 <= len(name) <= 120 and core.EMAIL_RE.fullmatch(email)) or phone is None:
            return jsonify(error='Enter a name and a valid email.'), 400
        with connect() as c:
            amb, created = core.get_or_create_ambassador(c, name, email, phone, 'admin')
            core.log(c, actor(), 'ambassador_created' if created else 'ambassador_exists', code=amb['code'])
        return jsonify(ok=True, code=amb['code'], created=created)

    share_job = {'running': False, 'sent': 0, 'failed': 0, 'total': 0}

    @app.get('/api/admin/share-emails')
    def share_emails_status():
        with connect() as c:
            pending = len(core.share_recipients(c))
        return jsonify(pending=pending, smtp=core.smtp_configured(), **share_job)

    @app.post('/api/admin/share-emails')
    def share_emails_send():
        """Email every entrant who doesn't have their share link yet. Runs in the background; each person gets it once."""
        if (request.get_json(silent=True) or {}).get('confirm') != 'SEND':
            return jsonify(error='Confirm to send.'), 400
        if not core.smtp_configured():
            return jsonify(error='Email sending is not set up (SMTP settings).'), 409
        if share_job['running']:
            return jsonify(error='Already sending.'), 409
        with connect() as c:
            people = core.share_recipients(c)
            core.log(c, actor(), 'share_emails_started', count=len(people))
        share_job.update(running=True, sent=0, failed=0, total=len(people))

        def run():
            try:
                for email, name, phone, numbers in people:
                    with connect() as c:
                        camp = core.get_campaign(c)
                        if email.strip().lower() not in {p[0].strip().lower() for p in core.share_recipients(c)}:
                            continue  # got it meanwhile (e.g. a new entry's confirmation)
                        st = core.send_share_email(c, camp, email, name, phone, numbers)
                    share_job['sent' if st == 'sent' else 'failed'] += 1
                    time.sleep(1)  # gentle on the Gmail sending limit
            finally:
                share_job['running'] = False

        threading.Thread(target=run, daemon=True).start()
        return jsonify(ok=True, total=len(people))

    blast_job = {'running': False, 'sent': 0, 'failed': 0, 'total': 0}

    def blast_fields():
        d = request.get_json(silent=True) or {}
        subject, message = str(d.get('subject', '')).strip(), str(d.get('message', '')).strip()
        if not (3 <= len(subject) <= 150 and 10 <= len(message) <= 5000):
            return None, None, d
        return subject, message, d

    @app.post('/api/admin/blast/preview')
    def blast_preview():
        """How many people would get this message, and a test copy to one address."""
        subject, message, d = blast_fields()
        if not subject:
            return jsonify(error='Enter a subject and a message.'), 400
        bid = core.blast_id(subject, message)
        with connect() as c:
            pending = len(core.blast_recipients(c, bid))
            test_to = str(d.get('test_to', '')).strip()
            status = None
            if test_to:
                if not core.EMAIL_RE.fullmatch(test_to):
                    return jsonify(error='Enter a valid email for the test.'), 400
                status = core.send_blast_email(c, core.get_campaign(c), '[TEST] ' + subject, message, test_to, 'Test Person', '')
        return jsonify(ok=True, pending=pending, test_status=status, smtp=core.smtp_configured(), **blast_job)

    @app.post('/api/admin/blast')
    def blast_send():
        """Email the message to everyone who entered. Each person gets a given message once, so pressing again only resumes."""
        subject, message, d = blast_fields()
        if not subject:
            return jsonify(error='Enter a subject and a message.'), 400
        if d.get('confirm') != 'SEND':
            return jsonify(error='Confirm to send.'), 400
        if not core.smtp_configured():
            return jsonify(error='Email sending is not set up (SMTP settings).'), 409
        if blast_job['running'] or share_job['running']:
            return jsonify(error='Already sending.'), 409
        bid = core.blast_id(subject, message)
        with connect() as c:
            people = core.blast_recipients(c, bid)
            core.log(c, actor(), 'blast_started', count=len(people), subject=subject)
        blast_job.update(running=True, sent=0, failed=0, total=len(people))

        def run():
            try:
                for email, name, phone in people:
                    with connect() as c:
                        st = core.send_blast_email(c, core.get_campaign(c), subject, message, email, name, phone, bid)
                    blast_job['sent' if st == 'sent' else 'failed'] += 1
                    time.sleep(1)  # gentle on the Gmail sending limit
            finally:
                blast_job['running'] = False

        threading.Thread(target=run, daemon=True).start()
        return jsonify(ok=True, total=len(people))

    UNSUB_PAGE = '''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Unsubscribe</title><style>body{margin:0;background:#07080c;color:#f4ecdc;font:16px/1.6 Arial,sans-serif;display:grid;place-items:center;min-height:100vh;padding:16px}
.c{max-width:440px;border:1px solid #6b5426;border-radius:18px;background:#0f1118;padding:28px;text-align:center}h1{font-family:Georgia,serif;color:#f2d084;font-size:24px;margin:0 0 10px}
button{background:#d4a64a;color:#0f1118;border:0;border-radius:999px;padding:12px 26px;font-weight:bold;font-size:15px;cursor:pointer}</style></head>
<body><div class="c">%s</div></body></html>'''

    def unsub_ok(e, t):
        with connect() as c:
            ok = bool(e) and hmac.compare_digest(core.unsub_token(c, e), t or '')
            c.commit()
        return ok

    @app.route('/unsubscribe', methods=['GET', 'POST'])
    def unsubscribe_page():
        e = str(request.values.get('e', '')).strip().lower()[:254]
        t = str(request.values.get('t', ''))[:64]
        if not unsub_ok(e, t):
            return UNSUB_PAGE % '<h1>Link not valid</h1><p>Please reply to any of our emails and we&rsquo;ll remove you.</p>', 400
        if request.method == 'POST':  # a button press, so email link scanners can't unsubscribe anyone by just opening the link
            with connect() as c:
                core.unsubscribe(c, e, 'self')
                c.commit()
            return UNSUB_PAGE % f'<h1>You&rsquo;re unsubscribed</h1><p>{html.escape(e)} won&rsquo;t get any more announcements from us. Your entries are not affected.</p>'
        return UNSUB_PAGE % (f'<h1>Unsubscribe?</h1><p>Stop announcement emails and texts to <b>{html.escape(e)}</b>. Your entries stay in the drawing.</p>'
                             f'<form method="post"><input type="hidden" name="e" value="{html.escape(e)}"><input type="hidden" name="t" value="{html.escape(t)}">'
                             f'<button type="submit">Unsubscribe</button></form>')

    @app.get('/api/admin/unsubscribed')
    def admin_unsub_list():
        with connect() as c:
            return jsonify(people=[dict(r) for r in c.execute('SELECT email, source, created FROM unsubscribed ORDER BY created DESC')])

    @app.post('/api/admin/unsubscribed')
    def admin_unsub_add():
        d = request.get_json(silent=True) or {}
        with connect() as c:
            if d.get('remove'):
                c.execute('DELETE FROM unsubscribed WHERE email=?', (str(d['remove']).strip().lower(),))
                core.log(c, actor(), 'resubscribed', email=str(d['remove']).strip().lower())
            elif not core.unsubscribe(c, d.get('email'), actor()):
                return jsonify(error='Enter a valid email.'), 400
            c.commit()
        return admin_unsub_list()

    sms_job = {'running': False, 'sent': 0, 'failed': 0, 'total': 0, 'errors': []}

    def sms_message():
        d = request.get_json(silent=True) or {}
        msg = str(d.get('message', '')).strip()
        return (msg if 10 <= len(msg) <= 1200 else None), d

    @app.post('/api/admin/sms/preview')
    def sms_preview():
        """Who would get this text, a sample of what the first person sees, and (with test_to) a test text to one number."""
        msg, d = sms_message()
        if not msg:
            return jsonify(error='Write a message first.'), 400
        with connect() as c:
            people = core.sms_recipients(c, core.sms_blast_id(msg))
            sample = core.sms_body(msg, people[0]) if people else core.sms_body(msg, {'name': 'Sarah', 'link': ''})
            test = None
            if d.get('test_to'):
                to = core.clean_phone(d.get('test_to'))
                digits = re.sub(r'\D', '', to or '')
                if len(digits) == 10:
                    digits = '1' + digits
                if len(digits) < 11:
                    return jsonify(error='Enter a valid phone number for the test.'), 400
                if not core.sms_configured():
                    return jsonify(error='Texting is not set up yet (Twilio settings on Render).'), 409
                body = '[TEST] ' + core.sms_body(msg, {'name': 'Test', 'link': (people[0]['link'] if people else '')})
                ok, ref, err = core.sms_send('+' + digits, body)
                core.record_text(c, '+' + digits, body, ok, ref, err, 'test')
                core.log(c, actor(), 'sms_test', ok=ok, error=err)
                c.commit()
                test = 'sent' if ok else f'failed: {err}'
        return jsonify(ok=True, pending=len(people), sample=sample, test_status=test, configured=core.sms_configured(),
                       sender=core.sms_from_label(), **sms_job)

    @app.post('/api/admin/sms')
    def sms_send_all():
        """Text the message to everyone with a phone number. Each number gets a given message once; pressing again only resumes."""
        msg, d = sms_message()
        if not msg:
            return jsonify(error='Write a message first.'), 400
        if d.get('confirm') != 'SEND':
            return jsonify(error='Confirm to send.'), 400
        if not core.sms_configured():
            return jsonify(error='Texting is not set up yet (Twilio settings on Render).'), 409
        if sms_job['running']:
            return jsonify(error='Already sending.'), 409
        bid = core.sms_blast_id(msg)
        with connect() as c:
            people = core.sms_recipients(c, bid)
            core.log(c, actor(), 'sms_blast_started', count=len(people))
        sms_job.update(running=True, sent=0, failed=0, total=len(people), errors=[])

        def run():
            try:
                for p in people:
                    body = core.sms_body(msg, p)
                    ok, ref, err = core.sms_send(p['to'], body)
                    with connect() as c:
                        core.record_text(c, p['to'], body, ok, ref, err, bid)
                        c.commit()
                    sms_job['sent' if ok else 'failed'] += 1
                    if not ok and len(sms_job['errors']) < 20:
                        sms_job['errors'].append(f"{p['name']} ({p['phone']}): {err}")
                    time.sleep(0.5)  # stay under the number's sending rate
            finally:
                sms_job['running'] = False

        threading.Thread(target=run, daemon=True).start()
        return jsonify(ok=True, total=len(people))

    @app.get('/api/admin/ambassadors/<int:aid>/credit')
    def admin_credit_list(aid):
        """Paid tickets, marked with who each one is credited to, for crediting sales made without the link."""
        with connect() as c:
            a = c.execute('SELECT * FROM ambassadors WHERE id=?', (aid,)).fetchone()
            if not a:
                return jsonify(error='Not found.'), 404
            names = {r['code']: r['name'] for r in c.execute('SELECT code, name FROM ambassadors')}
            rows = []
            for e in c.execute("SELECT id,number,name,email,amount_cents,ref_code,created FROM entries WHERE status='paid' ORDER BY id DESC"):
                own = e['email'].strip().lower() == a['email'].strip().lower()
                rows.append(dict(id=e['id'], number=e['number'], name=e['name'], email=e['email'], amount=e['amount_cents'] / 100,
                                 created=e['created'], own=own, credited=e['ref_code'] == a['code'],
                                 other=names.get(e['ref_code']) if e['ref_code'] and e['ref_code'] != a['code'] else None))
        return jsonify(ambassador=dict(id=a['id'], name=a['name'], code=a['code']), entries=rows)

    @app.post('/api/admin/ambassadors/<int:aid>/credit')
    def admin_credit_save(aid):
        """Credit (or un-credit) paid tickets to this person for the ambassador challenge."""
        d = request.get_json(silent=True) or {}
        try:
            add = [int(x) for x in d.get('add') or []]
            remove = [int(x) for x in d.get('remove') or []]
        except (TypeError, ValueError):
            return jsonify(error='Bad request.'), 400
        with connect() as c:
            a = c.execute('SELECT * FROM ambassadors WHERE id=?', (aid,)).fetchone()
            if not a:
                return jsonify(error='Not found.'), 404
            for i in add:
                e = c.execute("SELECT number, ref_code FROM entries WHERE id=? AND status='paid'", (i,)).fetchone()
                if e and e['ref_code'] != a['code']:
                    c.execute('UPDATE entries SET ref_code=?, updated=CURRENT_TIMESTAMP WHERE id=?', (a['code'], i))
                    core.log(c, actor(), 'ticket_credited', entry_id=i, number=e['number'], to=a['code'], previous=e['ref_code'])
            for i in remove:
                e = c.execute('SELECT number FROM entries WHERE id=? AND ref_code=?', (i, a['code'])).fetchone()
                if e:
                    c.execute('UPDATE entries SET ref_code=NULL, updated=CURRENT_TIMESTAMP WHERE id=?', (i,))
                    core.log(c, actor(), 'ticket_uncredited', entry_id=i, number=e['number'], code=a['code'])
            camp = core.get_campaign(c)
            core.update_reward(c, camp, a)
            sold, _ = core.ambassador_stats(c, a)
            c.commit()
        alert_rewards()
        return jsonify(ok=True, sold=sold, message=f"{a['name']} now has {sold} ticket{'s' if sold != 1 else ''}.")

    summary_job = {'running': False, 'sent': 0, 'failed': 0, 'total': 0}

    @app.get('/api/admin/contacts')
    def admin_contacts():
        with connect() as c:
            return jsonify(contacts=core.contacts(c))

    @app.get('/api/admin/ambassador-summaries')
    def summaries_status():
        with connect() as c:
            pending = len(core.summary_recipients(c))
        return jsonify(pending=pending, smtp=core.smtp_configured(), **summary_job)

    @app.post('/api/admin/ambassador-summaries')
    def summaries_send():
        """One catch-up email per link owner listing who entered through their link so far. Each person gets it once."""
        if (request.get_json(silent=True) or {}).get('confirm') != 'SEND':
            return jsonify(error='Confirm to send.'), 400
        if not core.smtp_configured():
            return jsonify(error='Email sending is not set up (SMTP settings).'), 409
        if summary_job['running']:
            return jsonify(error='Already sending.'), 409
        with connect() as c:
            ids = [a['id'] for a in core.summary_recipients(c)]
            core.log(c, actor(), 'ambassador_summaries_started', count=len(ids))
        summary_job.update(running=True, sent=0, failed=0, total=len(ids))

        def run():
            try:
                for aid in ids:
                    with connect() as c:
                        a = c.execute('SELECT * FROM ambassadors WHERE id=?', (aid,)).fetchone()
                        st = core.send_ambassador_summary(c, core.get_campaign(c), a) if a else 'skipped'
                    summary_job['sent' if st == 'sent' else 'failed'] += 1
                    time.sleep(1)
            finally:
                summary_job['running'] = False

        threading.Thread(target=run, daemon=True).start()
        return jsonify(ok=True, total=len(ids))

    push_job = {'running': False, 'sent': 0, 'failed': 0, 'total': 0}

    @app.get('/api/admin/challenge-push')
    def push_status():
        with connect() as c:
            camp = core.get_campaign(c)
            people = core.challenge_recipients(c, camp)
            goal = int(camp.get('referral_threshold') or 10)
            near = sum(1 for a in people if core.ambassador_stats(c, a)[0] >= goal - 3)
        return jsonify(pending=len(people), near=near, goal=goal, reward=core.challenge_reward(camp), smtp=core.smtp_configured(), **push_job)

    @app.post('/api/admin/challenge-push')
    def push_send():
        """Email every link owner under the goal how many more tickets they need. Each person gets it once."""
        d = request.get_json(silent=True) or {}
        test_to = str(d.get('test_to', '')).strip()
        if test_to:  # a copy of the email the first person on the list would get
            if not core.EMAIL_RE.fullmatch(test_to):
                return jsonify(error='Enter a valid email for the test.'), 400
            with connect() as c:
                camp = core.get_campaign(c)
                people = core.challenge_recipients(c, camp)
                if not people:
                    return jsonify(error='Nobody is left to send to.'), 409
                return jsonify(ok=True, test_status=core.send_challenge_email(c, camp, people[0], to=test_to), sample=people[0]['name'])
        if d.get('confirm') != 'SEND':
            return jsonify(error='Confirm to send.'), 400
        if not core.smtp_configured():
            return jsonify(error='Email sending is not set up (SMTP settings).'), 409
        if push_job['running'] or blast_job['running'] or share_job['running']:
            return jsonify(error='Already sending.'), 409
        with connect() as c:
            ids = [a['id'] for a in core.challenge_recipients(c, core.get_campaign(c))]
            core.log(c, actor(), 'challenge_push_started', count=len(ids))
        push_job.update(running=True, sent=0, failed=0, total=len(ids))

        def run():
            try:
                for aid in ids:
                    with connect() as c:
                        a = c.execute('SELECT * FROM ambassadors WHERE id=?', (aid,)).fetchone()
                        st = core.send_challenge_email(c, core.get_campaign(c), a) if a else 'skipped'
                    push_job['sent' if st == 'sent' else 'failed'] += 1
                    time.sleep(1)  # gentle on the Gmail sending limit
            finally:
                push_job['running'] = False

        threading.Thread(target=run, daemon=True).start()
        return jsonify(ok=True, total=len(ids))

    @app.post('/api/admin/ambassadors/<int:aid>/reward')
    def admin_ambassador_reward(aid):
        d = request.get_json(silent=True) or {}
        status = d.get('status')
        if status not in ('none', 'earned', 'fulfilled'):
            return jsonify(error='Unknown status.'), 400
        with connect() as c:
            if not c.execute('SELECT 1 FROM ambassadors WHERE id=?', (aid,)).fetchone():
                return jsonify(error='Not found.'), 404
            c.execute('UPDATE ambassadors SET reward_status=?, fulfilled_at=? WHERE id=?',
                      (status, core.now_iso() if status == 'fulfilled' else None, aid))
            core.log(c, actor(), 'ambassador_reward_' + status, ambassador_id=aid)
        return jsonify(ok=True)

    @app.post('/api/admin/clear-test-entries')
    def clear_test_entries():
        """Going live: archive the database, then remove everything made while payments were in test mode.
        Only allowed in live mode and only while no live entry exists, so real donations can never be deleted here."""
        d = request.get_json(silent=True) or {}
        if d.get('confirm') != 'CLEAR TEST ENTRIES':
            return jsonify(error='Type CLEAR TEST ENTRIES to confirm.'), 400
        if core.PAYMENT_MODE != 'live':
            return jsonify(error='Live payments are not on yet. Test entries are cleared after switching to live.'), 409
        c = connect()
        try:
            if c.execute("SELECT COUNT(*) FROM entries WHERE payment_mode='live'").fetchone()[0]:
                return jsonify(error='Live entries already exist; nothing was cleared.'), 409
            archive.mkdir(parents=True, exist_ok=True)
            dest = archive / f"before-live-{core.now_iso().replace(' ', '_').replace(':', '')}.sqlite"
            with core.connect(dest) as out:
                c.backup(out)
            c.execute('BEGIN IMMEDIATE')
            n = c.execute('SELECT COUNT(*) FROM entries').fetchone()[0]
            for t in ('entries', 'transactions', 'emails', 'drawings'):
                c.execute(f'DELETE FROM {t}')
            c.execute("UPDATE ambassadors SET reward_status='none', fulfilled_at=NULL")
            core.log(c, actor(), 'test_entries_cleared', entries=n, archive=dest.name)
            c.commit()
            return jsonify(ok=True, cleared=n, archive=dest.name)
        finally:
            c.close()

    @app.post('/api/admin/new-campaign')
    def new_campaign():
        """Reuse the platform: archive this campaign's full database, then clear entries, payments, emails and the drawing.
        Campaign settings (branding, restaurants, legal text) are kept for editing; the new campaign number is required."""
        d = request.get_json(silent=True) or {}
        number = str(d.get('campaign_number', '')).strip()
        if d.get('confirm') != 'START NEW CAMPAIGN' or not re.fullmatch(r'[A-Za-z0-9-]{3,40}', number):
            return jsonify(error='Type START NEW CAMPAIGN and give the new campaign number (letters, numbers, dashes).'), 400
        c = connect()
        try:
            camp = core.get_campaign(c)
            if number == camp.get('campaign_number'):
                return jsonify(error='Use a new campaign number.'), 400
            pending = c.execute("SELECT COUNT(*) FROM entries WHERE status IN ('pending_capture','capture_failed')").fetchone()[0]
            issued = c.execute("SELECT COUNT(*) FROM entries WHERE status != 'released'").fetchone()[0]
            drawn = c.execute('SELECT COUNT(*) FROM drawings WHERE drawn_at IS NOT NULL').fetchone()[0]
            if pending:
                return jsonify(error='Resolve entries with pending or failed payments first.'), 409
            if issued and not drawn and d.get('without_drawing') is not True:
                return jsonify(error='This campaign has entries but no drawing yet.', needs_override=True), 409
            archive.mkdir(parents=True, exist_ok=True)
            stamp = core.now_iso().replace(' ', '_').replace(':', '')
            dest = archive / f"campaign-{re.sub(r'[^A-Za-z0-9-]', '', camp.get('campaign_number') or 'unnumbered')}-{stamp}.sqlite"
            with core.connect(dest) as out:
                c.backup(out)
            c.execute('BEGIN IMMEDIATE')
            for t in ('entries', 'transactions', 'emails', 'drawings'):
                c.execute(f'DELETE FROM {t}')
            c.execute("DELETE FROM settings WHERE key='checklist'")
            c.execute("UPDATE ambassadors SET reward_status='none', fulfilled_at=NULL")  # links carry over; counts restart
            camp.update(campaign_number=number, start_at='', end_at='', drawing_date='', winner_info='', sales_paused=True,
                        legal_approval_status='not_started', processor_approval_status='not_started')
            c.execute("UPDATE settings SET value=? WHERE key='campaign'", (json.dumps(camp),))
            core.log(c, actor(), 'new_campaign_started', archived_to=dest.name, campaign_number=number)
            c.commit()
            return jsonify(ok=True, archived=dest.name)
        finally:
            c.close()

    # ─────────────── settings & campaign ───────────────
    @app.post('/api/admin/settings')
    def admin_settings():
        d = request.get_json(silent=True) or {}
        try:
            new_max = int(d.get('max_tickets'))
        except (TypeError, ValueError):
            return jsonify(error='Maximum tickets must be a whole number.'), 400
        if not (1 <= new_max <= core.MAX_TICKETS_CEILING):
            return jsonify(error=f'Maximum tickets must be between 1 and {core.MAX_TICKETS_CEILING}.'), 400
        c = connect()
        try:
            c.execute('BEGIN IMMEDIATE')
            highest = c.execute("SELECT MAX(number) FROM entries WHERE status != 'released'").fetchone()[0] or 0
            if new_max < highest:
                c.rollback()
                return jsonify(error=f'Ticket #{highest} has already been issued; the maximum cannot be set below {highest}.'), 409
            old = core.get_max_tickets(c)
            c.execute("INSERT INTO settings(key,value) VALUES('max_tickets',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(new_max),))
            core.log(c, actor(), 'max_tickets_changed', old=old, new=new_max)
            c.commit()
            return jsonify(core.summary(c))
        finally:
            c.close()

    @app.get('/api/admin/campaign')
    def campaign_get():
        with connect() as c:
            return jsonify(campaign=core.get_campaign(c), status=core.summary(c))

    @app.put('/api/admin/campaign')
    def campaign_put():
        d = request.get_json(silent=True) or {}
        c = connect()
        try:
            c.execute('BEGIN IMMEDIATE')
            cur = core.get_campaign(c)
            try:
                new = core.validate_campaign(d, cur)
            except (ValueError, TypeError) as e:
                c.rollback()
                return jsonify(error=str(e)), 400
            sold = c.execute("SELECT COUNT(*) FROM entries WHERE status != 'released'").fetchone()[0]
            if new['unit_price_cents'] != cur['unit_price_cents'] and sold:
                c.rollback()
                return jsonify(error='Entry pricing cannot change after tickets have been issued.'), 409
            c.execute("UPDATE settings SET value=? WHERE key='campaign'", (json.dumps(new),))
            changed = sorted(k for k in new if new[k] != cur.get(k))
            core.log(c, actor(), 'campaign_updated', fields=changed)
            c.commit()
            return jsonify(campaign=new, status=core.summary(c))
        finally:
            c.close()

    @app.post('/api/admin/upload')
    def upload():
        f = request.files.get('file')
        if not f:
            return jsonify(error='No file.'), 400
        head = f.stream.read(12)
        f.stream.seek(0)
        ext = next((e for sig, e in UPLOAD_TYPES.items() if head.startswith(sig)), None)
        if ext == '.webp' and head[8:12] != b'WEBP':
            ext = None
        if not ext and head[:2] in (b'\xff\xfb', b'\xff\xf3', b'\xff\xf2'):  # MP3 without an ID3 tag
            ext = '.mp3'
        if not ext and head[4:8] == b'ftyp':
            ext = '.m4a'
        if not ext:
            return jsonify(error='Upload a PNG, JPG or WebP image, or an MP3, M4A or OGG audio file.'), 400
        size = f.stream.seek(0, 2)
        f.stream.seek(0)
        if ext not in AUDIO_EXTS and size > 6 * 1024 * 1024:
            return jsonify(error='Images must be 6 MB or smaller.'), 400
        name = secrets.token_hex(12) + ext
        f.save(uploads / name)
        with connect() as c:
            core.log(c, actor(), 'audio_uploaded' if ext in AUDIO_EXTS else 'image_uploaded', file=name, original=(f.filename or '')[:120])
        return jsonify(url='/uploads/' + name)

    # ─────────────── drawing ───────────────
    @app.get('/api/admin/drawing')
    def admin_drawing():
        with connect() as c:
            d = c.execute('SELECT * FROM drawings ORDER BY id DESC LIMIT 1').fetchone()
            info = core.summary(c)
            eligible = c.execute("SELECT COUNT(*) FROM entries WHERE status IN ('paid','free')").fetchone()[0]
        out = None
        if d:
            out = {k: d[k] for k in d.keys() if k != 'seed'}
            if d['drawn_at']:
                out['seed'] = d['seed']
                out['winners'] = json.loads(d['winners'])
                winners = out['winners']
                with connect() as c:
                    out['winner_entries'] = [dict(r) for r in c.execute(
                        f"SELECT number,name,email,phone,method FROM entries WHERE status IN ('paid','free') AND number IN ({','.join('?' * len(winners))})", winners)] if winners else []
        return jsonify(drawing=out, eligible=eligible, sales_open=info['sales_open'])

    @app.post('/api/admin/drawing/commit')
    def drawing_commit():
        with connect() as c:
            d = c.execute('SELECT drawn_at FROM drawings ORDER BY id DESC LIMIT 1').fetchone()
            if d and not d['drawn_at']:
                return jsonify(error='A drawing commitment already exists.'), 409
            if d and d['drawn_at']:
                return jsonify(error='The drawing has already taken place.'), 409
            commitment = core.commit_drawing(c)
            core.log(c, actor(), 'drawing_committed', commitment=commitment)
        return jsonify(commitment=commitment)

    @app.post('/api/admin/drawing/draw')
    def drawing_draw():
        body = request.get_json(silent=True) or {}
        entropy = str(body.get('public_entropy', '')).strip()[:200]
        if not entropy:
            return jsonify(error='Enter the public entropy value announced in advance (for example, a lottery result).'), 400
        c = connect()
        try:
            c.execute('BEGIN IMMEDIATE')
            d = c.execute('SELECT * FROM drawings ORDER BY id DESC LIMIT 1').fetchone()
            if not d:
                c.rollback()
                return jsonify(error='Publish a drawing commitment first.'), 409
            if d['drawn_at']:
                c.rollback()
                return jsonify(error='The drawing has already taken place.'), 409
            info = core.summary(c)
            if info['sales_open']:
                c.rollback()
                return jsonify(error='Close entries first (pause sales, set an end date, or sell out).'), 409
            eligible = [r[0] for r in c.execute("SELECT number FROM entries WHERE status IN ('paid','free') ORDER BY number")]
            if not eligible:
                c.rollback()
                return jsonify(error='There are no eligible entries to draw from.'), 409
            count = int(core.get_campaign(c)['winners'])
            winners, ehash = core.pick_winners(d['seed'], entropy, eligible, count)
            c.execute('UPDATE drawings SET public_entropy=?, drawn_at=?, eligible=?, eligible_hash=?, winners=? WHERE id=?',
                      (entropy, core.now_iso(), json.dumps(eligible), ehash, json.dumps(winners), d['id']))
            core.log(c, actor(), 'drawing_completed', winners=winners, eligible_count=len(eligible), eligible_hash=ehash)
            c.commit()
            return jsonify(winners=winners, eligible_hash=ehash, eligible_count=len(eligible))
        finally:
            c.close()

    # ─────────────── export ───────────────
    @app.get('/api/admin/export')
    def export():
        s = io.StringIO()
        w = csv.writer(s)
        w.writerow(['Ticket', 'Amount', 'Status', 'Method', 'Option', 'Payment mode', 'Authorization ID', 'Capture ID', 'Refund ID',
                    'Name', 'Email', 'Phone', 'Street', 'City', 'State', 'ZIP', 'Country', 'Received (mail-in)',
                    'Consent at (UTC)', 'Rules version', 'Campaign number', 'Marketing opt-in', 'UTC created'])

        def safe(v):
            v = '' if v is None else str(v)
            return "'" + v if v.startswith(('=', '+', '-', '@', '\t', '\r', '\n')) else v

        with connect() as c:
            for r in c.execute('SELECT * FROM entries ORDER BY number, id'):
                w.writerow([r['number'], f"{r['amount_cents'] / 100:.2f}", r['status'], r['method'], core.PACKAGE_LABELS.get(r['package'], 'Spin'), r['payment_mode'], r['authorization_id'],
                            r['capture_id'], r['refund_id'], safe(r['name']), safe(r['email']), safe(r['phone']),
                            safe(r['street']), safe(r['city']), safe(r['state']), safe(r['zip']), safe(r['country']),
                            r['received_at'], r['consent_at'], r['rules_version'], r['campaign_number'],
                            'yes' if r['marketing_opt_in'] else 'no', r['created']])
            core.log(c, actor(), 'csv_exported')
        return Response(s.getvalue(), mimetype='text/csv',
                        headers={'Content-Disposition': 'attachment; filename=raffle-entries.csv'})

    return app


app = create_app()

if __name__ == '__main__':
    app.run(host=os.environ.get('HOST', '127.0.0.1'), port=int(os.environ.get('PORT', '5000')), debug=False, threaded=True)
