import json, os, sqlite3, sys, threading, time, uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault('RAFFLE_DB', str(ROOT / 'tests' / '.import-only.sqlite'))
os.environ['RAFFLE_UPLOADS'] = str(ROOT / 'tests' / '.uploads')

import app as appmod  # noqa: E402
import raffle_core as core  # noqa: E402

ADMIN = {'X-Requested-With': 'raffle-admin'}


@pytest.fixture(autouse=True)
def no_promo(monkeypatch):
    # the dated buy-2-get-1 default would make results depend on the day the tests run
    monkeypatch.setitem(core.DEFAULT_CAMPAIGN, 'promo_start', '')
    monkeypatch.setitem(core.DEFAULT_CAMPAIGN, 'promo_end', '')
    monkeypatch.setitem(core.DEFAULT_CAMPAIGN, 'half_start', '')
    monkeypatch.setitem(core.DEFAULT_CAMPAIGN, 'blitz_start', '')
    monkeypatch.setitem(core.DEFAULT_CAMPAIGN, 'blitz_end', '')
    monkeypatch.setattr(core, 'HALF_GO_LIVE', '')
    monkeypatch.setattr(core, 'BOGO_END', '')
    monkeypatch.setattr(core, 'BOGO2_END', '')
    monkeypatch.setattr(core, 'DREIDEL_END', '')
    monkeypatch.setattr(core, 'DREIDEL_EXTEND_TO', '')
    monkeypatch.setattr(core, 'DREIDEL_V2_AT', 0.0)
    monkeypatch.setattr(core, 'GUESS_LAUNCH', False)
    monkeypatch.setattr(core, 'DREIDEL_STOP', False)
    monkeypatch.setattr(core, 'GUESS_STOP', False)
    monkeypatch.setattr(core, 'GUESS_ENDED', '')
    monkeypatch.setattr(core, 'CAP_LAUNCH', False)
    monkeypatch.setattr(core, 'GUARD_LAUNCH', False)
    monkeypatch.setattr(core, 'PROMO4_LAUNCH', None)
    monkeypatch.setattr(core, 'PROMO5', False)
    monkeypatch.setattr(core, 'MAKEUP_20261221', ())
    monkeypatch.setattr(core, 'CASH_OPTION', False)
    monkeypatch.setattr(core, 'GUARD_OFF', False)
    monkeypatch.setattr(core, 'REFERRAL_SINCE', '')


@pytest.fixture
def make(tmp_path):
    def _make(db=None):
        a = appmod.create_app(str(db or tmp_path / 'r.sqlite'))
        a.config['TESTING'] = True
        return a
    return _make


@pytest.fixture
def app(make):
    return make()


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def admin(app):
    c = app.test_client()
    r = c.post('/api/admin/login', json={'username': 'admin', 'password': 'local-demo-only'})
    assert r.status_code == 200
    return c


def spin(client, email='t@example.com', rid=None, **kw):
    body = dict(name='Test Person', email=email, phone='(718) 555-0100', consent=True, consent_rules=True, request_id=rid or str(uuid.uuid4()))
    body.update(kw)
    return client.post('/api/spin', json=body)


def test_status_defaults(client):
    s = client.get('/api/status').json
    assert s['max_tickets'] == 360 and s['remaining'] == 360
    assert s['min_price'] == 1 and s['max_price'] == 360 and s['max_gross'] == 64980
    assert s['payment_mode'] == 'sandbox' and s['sales_open'] is True


def test_public_campaign_has_ten_restaurants_and_uber(client):
    d = client.get('/api/campaign').json['campaign']
    names = [r['name'] for r in d['restaurants']]
    assert len(names) == 10 and "Mike's Bistro" in names and 'Bison & Bourbon' in names and 'Anju' not in names
    assert d['transport']['amount'] == '$1,500'
    assert 'email_body' not in d  # admin-only fields are not public


def test_spin_assigns_number_amount_and_email(client, admin):
    r = spin(client)
    assert r.status_code == 200, r.json
    d = r.json
    assert 1 <= d['number'] <= 360 and d['amount'] == d['number']
    assert d['payment_status'] == 'paid' and d['email_status'] == 'logged'
    tx = admin.get('/api/admin/transactions').json['transactions']
    kinds = sorted(t['kind'] for t in tx)
    assert kinds == ['authorize', 'capture']
    auth = next(t for t in tx if t['kind'] == 'authorize')
    cap = next(t for t in tx if t['kind'] == 'capture')
    assert auth['amount_cents'] == 36000 and cap['amount_cents'] == d['number'] * 100


def test_validation(client):
    assert spin(client, phone='abc').status_code == 400
    assert spin(client, consent=False).status_code == 400
    assert spin(client, email='nope').status_code == 400


def test_idempotent_retry_never_charges_twice(client, admin):
    rid = str(uuid.uuid4())
    a, b = spin(client, rid=rid).json, spin(client, rid=rid).json
    assert a['number'] == b['number']
    caps = [t for t in admin.get('/api/admin/transactions').json['transactions'] if t['kind'] == 'capture']
    assert len(caps) == 1
    assert spin(client, rid=rid, email='other@example.com').status_code == 409


def test_sell_out_unique_numbers_and_total(make, tmp_path):
    a = make()
    c = a.test_client()
    nums = {spin(c).json['number'] for _ in range(360)}
    assert nums == set(range(1, 361))
    r = spin(c)
    assert r.status_code == 409
    ad = a.test_client()
    ad.post('/api/admin/login', json={'username': 'admin', 'password': 'local-demo-only'})
    assert ad.get('/api/admin').json['total'] == 64980


def test_concurrent_spins_never_duplicate(make):
    a = make()
    results, lock = [], threading.Lock()

    def worker():
        c = a.test_client()
        for _ in range(15):
            r = spin(c)
            with lock:
                results.append(r.json['number'])
    ts = [threading.Thread(target=worker) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(results) == 120 and len(set(results)) == 120


def test_declined_authorization_assigns_nothing(client):
    r = spin(client, email='t+decline@example.com')
    assert r.status_code == 402
    assert client.get('/api/status').json['remaining'] == 360


def test_capture_failure_retry_and_release(client, admin):
    d = spin(client, email='t+capturefail@example.com').json
    assert d['payment_status'] == 'capture_failed' and d['email_status'] is None
    entry = admin.get('/api/admin').json['entries'][0]
    assert entry['status'] == 'capture_failed'
    r = admin.post(f"/api/admin/entries/{entry['id']}/retry-capture", headers=ADMIN)
    assert r.json['ok'] is True
    assert admin.get('/api/admin').json['entries'][0]['status'] == 'paid'
    # second failed entry gets released back to the pool
    d2 = spin(client, email='u+capturefail@example.com').json
    e2 = next(e for e in admin.get('/api/admin').json['entries'] if e['number'] == d2['number'])
    assert admin.post(f"/api/admin/entries/{e2['id']}/release", headers=ADMIN).json['ok']
    assert client.get('/api/status').json['remaining'] == 359


def test_refund(client, admin):
    spin(client)
    e = admin.get('/api/admin').json['entries'][0]
    assert admin.post(f"/api/admin/entries/{e['id']}/refund", json={'reason': 'test'}, headers=ADMIN).json['ok']
    data = admin.get('/api/admin').json
    assert data['entries'][0]['status'] == 'refunded' and data['total'] == 0
    assert admin.post(f"/api/admin/entries/{e['id']}/refund", json={}, headers=ADMIN).status_code == 409


def test_admin_requires_login_and_csrf_header(app, client):
    assert client.get('/api/admin').status_code == 401
    assert client.post('/api/admin/login', json={'username': 'admin', 'password': 'wrong'}).status_code == 401
    c = app.test_client()
    c.post('/api/admin/login', json={'username': 'admin', 'password': 'local-demo-only'})
    assert c.post('/api/admin/settings', json={'max_tickets': 400}).status_code == 403  # missing CSRF header
    assert c.post('/api/admin/settings', json={'max_tickets': 400}, headers=ADMIN).status_code == 200
    # legacy bearer token still works for scripts
    assert client.get('/api/admin', headers={'Authorization': 'Bearer local-demo-only'}).status_code == 200


def test_login_rate_limited(client):
    for _ in range(8):
        client.post('/api/admin/login', json={'username': 'admin', 'password': 'x'})
    assert client.post('/api/admin/login', json={'username': 'admin', 'password': 'local-demo-only'}).status_code == 429


def test_max_tickets_rules(client, admin):
    spin(client)
    highest = admin.get('/api/admin').json['highest_issued']
    if highest > 1:
        assert admin.post('/api/admin/settings', json={'max_tickets': highest - 1}, headers=ADMIN).status_code == 409
    r = admin.post('/api/admin/settings', json={'max_tickets': 400}, headers=ADMIN).json
    assert r['max_tickets'] == 400 and r['max_gross'] == 80200


def test_campaign_settings_and_price_lock(client, admin):
    r = admin.put('/api/admin/campaign', json={'title': 'Chanukah Spin', 'winners': 2, 'unit_price_cents': 200}, headers=ADMIN)
    assert r.status_code == 200 and r.json['status']['max_price'] == 720
    assert client.get('/api/campaign').json['campaign']['title'] == 'Chanukah Spin'
    d = spin(client).json
    assert d['amount'] == d['number'] * 2
    assert admin.put('/api/admin/campaign', json={'unit_price_cents': 100}, headers=ADMIN).status_code == 409
    assert admin.put('/api/admin/campaign', json={'prize_image': 'https://evil.example/x.png'}, headers=ADMIN).status_code == 400
    assert len(client.get('/api/campaign').json['campaign']['hero_images']) == 5
    assert admin.put('/api/admin/campaign', json={'hero_images': ['https://evil.example/x.png']}, headers=ADMIN).status_code == 400
    assert admin.put('/api/admin/campaign', json={'hero_images': ['/assets/img/avenue.jpg', '']}, headers=ADMIN).status_code == 200
    assert client.get('/api/campaign').json['campaign']['hero_images'] == ['/assets/img/avenue.jpg']
    assert admin.put('/api/admin/campaign', json={'prize_items': ['A', ' ', 'B']}, headers=ADMIN).status_code == 200
    assert client.get('/api/campaign').json['campaign']['prize_items'] == ['A', 'B']


def test_sales_window(client, admin):
    admin.put('/api/admin/campaign', json={'start_at': '2099-01-01T10:00'}, headers=ADMIN)
    r = spin(client)
    assert r.status_code == 409 and 'open' in r.json['error']
    admin.put('/api/admin/campaign', json={'start_at': '', 'sales_paused': True}, headers=ADMIN)
    assert spin(client).status_code == 409


def test_auditable_drawing(client, admin):
    for _ in range(20):
        spin(client)
    assert admin.post('/api/admin/drawing/draw', json={'public_entropy': 'x'}, headers=ADMIN).status_code == 409  # no commitment
    commit = admin.post('/api/admin/drawing/commit', headers=ADMIN).json['commitment']
    assert client.get('/api/drawing').json['drawing']['commitment'] == commit
    assert 'seed' not in client.get('/api/drawing').json['drawing']
    assert admin.post('/api/admin/drawing/draw', json={'public_entropy': 'x'}, headers=ADMIN).status_code == 409  # sales open
    admin.put('/api/admin/campaign', json={'sales_paused': True}, headers=ADMIN)
    r = admin.post('/api/admin/drawing/draw', json={'public_entropy': 'NY Pick-3 123'}, headers=ADMIN).json
    pub = client.get('/api/drawing').json['drawing']
    import hashlib
    assert hashlib.sha256(pub['seed'].encode()).hexdigest() == commit
    winners, ehash = core.pick_winners(pub['seed'], pub['public_entropy'], pub['eligible'], 1)
    assert winners == pub['winners'] == r['winners'] and ehash == pub['eligible_hash']
    assert admin.post('/api/admin/drawing/draw', json={'public_entropy': 'again'}, headers=ADMIN).status_code == 409


def test_email_outbox_and_resend(client, admin):
    spin(client)
    e = admin.get('/api/admin').json['entries'][0]
    assert admin.post(f"/api/admin/entries/{e['id']}/resend-email", headers=ADMIN).json['email_status'] == 'logged'
    mails = admin.get('/api/admin/emails').json['emails']
    assert len(mails) == 2 and f"#{e['number']}" in mails[0]['subject']
    body = admin.get(f"/api/admin/emails/{mails[0]['id']}").json
    assert f"#{e['number']}" in body['body_html'] and 'Test mode' in body['body_html']


def test_csv_export_is_injection_safe(client, admin):
    spin(client, name='=HYPERLINK("x")')
    csv = admin.get('/api/admin/export').data.decode()
    assert "'=HYPERLINK" in csv and 'Phone' in csv.splitlines()[0]


def test_activity_log(client, admin):
    spin(client)
    actions = [a['action'] for a in admin.get('/api/admin/activity').json['activity']]
    for a in ('login', 'authorization_approved', 'number_assigned', 'capture_succeeded', 'email_logged'):
        assert a in actions


def test_upload_accepts_images_only(admin):
    import io
    png = b'\x89PNG\r\n\x1a\n' + b'0' * 64
    r = admin.post('/api/admin/upload', data={'file': (io.BytesIO(png), 'a.png')}, headers=ADMIN, content_type='multipart/form-data')
    assert r.status_code == 200 and r.json['url'].endswith('.png')
    r = admin.post('/api/admin/upload', data={'file': (io.BytesIO(b'<script>'), 'a.html')}, headers=ADMIN, content_type='multipart/form-data')
    assert r.status_code == 400


def test_migrates_v1_and_v2_databases(make, tmp_path):
    db = tmp_path / 'old.sqlite'
    c = sqlite3.connect(db)
    c.execute('CREATE TABLE entries (number INTEGER PRIMARY KEY CHECK(number BETWEEN 1 AND 250), name TEXT NOT NULL,email TEXT NOT NULL, request_id TEXT UNIQUE NOT NULL, created TEXT DEFAULT CURRENT_TIMESTAMP)')
    c.execute("INSERT INTO entries(number,name,email,request_id) VALUES(17,'Old','o@example.com','oldrequest-000000001')")
    c.commit()
    c.close()
    a = make(db)
    cl = a.test_client()
    assert cl.get('/api/status').json['remaining'] == 359
    nums = {spin(cl).json['number'] for _ in range(50)}
    assert 17 not in nums


def test_live_needs_both_live_keys_and_switch():
    live = {'STRIPE_SECRET_KEY': 'rk_live_x', 'STRIPE_PUBLISHABLE_KEY': 'pk_live_x'}
    with pytest.raises(ValueError, match='RAFFLE_LIVE_PAYMENTS'):
        core.make_gateway(live)  # live keys without the switch
    with pytest.raises(ValueError):
        core.make_gateway({'STRIPE_SECRET_KEY': 'sk_test_x', 'STRIPE_PUBLISHABLE_KEY': 'pk_test_x', 'RAFFLE_LIVE_PAYMENTS': '1'})
    with pytest.raises(ValueError):
        core.make_gateway({'RAFFLE_LIVE_PAYMENTS': '1'})  # switch without keys
    with pytest.raises(ValueError):
        core.make_gateway({'STRIPE_SECRET_KEY': 'rk_live_x', 'STRIPE_PUBLISHABLE_KEY': 'pk_test_x', 'RAFFLE_LIVE_PAYMENTS': '1'})
    assert core.make_gateway(dict(live, RAFFLE_LIVE_PAYMENTS='1')).name == 'stripe_live'
    assert core.make_gateway({}).name == 'simulated'


class FakeStripe:
    """In-memory stand-in for the Stripe API (test mode), used to exercise the real StripeGateway."""

    def __init__(self):
        self.intents, self.calls, self.n = {}, [], 0

    def __call__(self, key, method, path, params, idem=None):
        assert key.startswith(('sk_test_', 'rk_live_'))
        self.calls.append((method, path, dict(params), idem))
        parts = path.strip('/').split('/')
        if path == '/v1/payment_intents' and method == 'POST':
            for pi in self.intents.values():  # idempotency
                if pi['_idem'] == idem:
                    return pi
            self.n += 1
            pid = f'pi_test{self.n}'
            pi = {'id': pid, 'client_secret': pid + '_secret_x', 'amount': int(params['amount']), 'status': 'requires_payment_method',
                  'amount_capturable': 0, 'metadata': {'request_id': params['metadata[request_id]']}, '_idem': idem}
            self.intents[pid] = pi
            return pi
        if parts[:2] == ['v1', 'payment_intents'] and len(parts) == 3:
            if parts[2] not in self.intents:
                raise core.StripeError('No such payment_intent')
            return self.intents[parts[2]]
        if parts[:2] == ['v1', 'payment_intents'] and parts[3] == 'capture':
            pi = self.intents[parts[2]]
            amt = int(params['amount_to_capture'])
            assert pi['status'] == 'requires_capture' and amt <= pi['amount_capturable']
            pi.update(status='succeeded', amount_received=amt, amount_capturable=0, latest_charge='ch_' + parts[2])
            return pi
        if parts[:2] == ['v1', 'payment_intents'] and parts[3] == 'cancel':
            self.intents[parts[2]].update(status='canceled', amount_capturable=0)
            return self.intents[parts[2]]
        if path == '/v1/refunds':
            return {'id': 're_1', 'amount': int(params['amount'])}
        raise AssertionError(path)

    def browser_confirms(self, pid, ok=True):  # what Stripe.js + the card form do in the visitor's browser
        pi = self.intents[pid]
        if ok:
            pi.update(status='requires_capture', amount_capturable=pi['amount'])
        else:
            pi.update(status='requires_payment_method')


@pytest.fixture
def stripe_app(make, monkeypatch):
    fake = FakeStripe()
    monkeypatch.setattr(core, '_stripe_http', fake)
    monkeypatch.setenv('STRIPE_SECRET_KEY', 'sk_test_123')
    monkeypatch.setenv('STRIPE_PUBLISHABLE_KEY', 'pk_test_123')
    return make(), fake


def test_stripe_live_keys_refused():
    with pytest.raises(ValueError):
        core.StripeGateway('sk_live_abc', 'pk_live_abc')
    with pytest.raises(ValueError):
        core.StripeGateway('sk_test_abc', 'pk_live_abc')


def test_stripe_authorize_capture_flow(stripe_app):
    a, fake = stripe_app
    c = a.test_client()
    s = c.get('/api/status').json
    assert s['processor'] == 'stripe_test' and s['stripe_publishable_key'] == 'pk_test_123'
    rid = str(uuid.uuid4())
    r = c.post('/api/payment-intent', json={'email': 't@example.com', 'request_id': rid})
    assert r.status_code == 200 and r.json['amount'] == 36000
    pid = r.json['payment_intent']
    create = fake.calls[-1]
    assert create[2]['capture_method'] == 'manual' and create[2]['amount'] == 36000
    # no number without a confirmed card hold
    assert spin(c, rid=rid, payment_intent=pid).status_code == 402
    assert spin(c, rid=str(uuid.uuid4())).status_code == 402
    fake.browser_confirms(pid)
    # a hold can't be used for a different entry
    assert spin(c, rid=str(uuid.uuid4()), payment_intent=pid).status_code == 402
    d = spin(c, rid=rid, payment_intent=pid).json
    assert d['payment_status'] == 'paid' and d['processor'] == 'stripe_test' and d['simulated'] is False
    cap = [x for x in fake.calls if x[1].endswith('/capture')]
    assert len(cap) == 1 and cap[0][2]['amount_to_capture'] == d['number'] * 100
    assert fake.intents[pid]['amount_received'] == d['number'] * 100
    # retry is idempotent: no second capture
    assert spin(c, rid=rid, payment_intent=pid).json['number'] == d['number']
    assert len([x for x in fake.calls if x[1].endswith('/capture')]) == 1
    assert c.post('/api/payment-intent', json={'email': 't@example.com', 'request_id': rid}).status_code == 409


def test_stripe_refund_and_sold_out_void(stripe_app):
    a, fake = stripe_app
    c = a.test_client()
    adm = a.test_client()
    adm.post('/api/admin/login', json={'username': 'admin', 'password': 'local-demo-only'})
    adm.post('/api/admin/settings', json={'max_tickets': 1}, headers=ADMIN)

    def enter():
        rid = str(uuid.uuid4())
        pid = c.post('/api/payment-intent', json={'email': 't@example.com', 'request_id': rid}).json['payment_intent']
        fake.browser_confirms(pid)
        return rid, pid
    rid, pid = enter()
    d = spin(c, rid=rid, payment_intent=pid).json
    assert d['number'] == 1
    eid = adm.get('/api/admin', headers=ADMIN).json['entries'][0]['id']
    assert adm.post(f'/api/admin/entries/{eid}/refund', headers=ADMIN).status_code == 200
    assert fake.calls[-1][1] == '/v1/refunds' and fake.calls[-1][2] == {'charge': 'ch_' + pid, 'amount': 100}
    # sold out: no new payment intents can be started
    rid2 = str(uuid.uuid4())
    r = c.post('/api/payment-intent', json={'email': 't@example.com', 'request_id': rid2})
    assert r.status_code == 409


# ───────────── compliance: consent, free entries, legal pages ─────────────

def free_body(**kw):
    b = dict(first='Mail', last='Entrant', street='1 Main St', city='Lawrence', state='NY', zip='11559', country='United States',
             phone='516-555-0100', email='mail@example.com', received_at='2026-12-01', certified=True, signed=True,
             request_id=str(uuid.uuid4()))
    b.update(kw)
    return b


def test_spin_requires_rules_consent_and_records_it(client, admin):
    assert spin(client, consent_rules=False).status_code == 400
    r = spin(client, marketing=True)
    assert r.status_code == 200
    e = admin.get('/api/admin').json['entries'][0]
    assert e['method'] == 'donation' and e['rules_version'] == '2026-1' and e['campaign_number'] == 'YM-2026-01' and e['marketing_opt_in'] == 1
    assert e['consent_at'] and 'not exceeding $360' in e['consent_text']


def test_free_entry_joins_same_pool_and_drawing(client, admin):
    r = admin.post('/api/admin/free-entries', json=free_body(), headers=ADMIN)
    assert r.status_code == 200, r.json
    n = r.json['number']
    assert 1 <= n <= 360 and client.get('/api/status').json['remaining'] == 359
    e = next(x for x in admin.get('/api/admin').json['entries'] if x['number'] == n)
    assert e['status'] == 'free' and e['amount_cents'] == 0 and e['state'] == 'NY'
    # same request id is idempotent; identical envelope needs confirmation
    again = free_body(request_id=str(uuid.uuid4()))
    assert admin.post('/api/admin/free-entries', json=again, headers=ADMIN).status_code == 409
    r = admin.post('/api/admin/free-entries', json=dict(again, allow_duplicate=True, email='other@example.com'), headers=ADMIN)
    assert r.status_code == 409 and 'limit per person' in r.json['error']  # one free mail-in entry per person (name + address)
    admin.put('/api/admin/campaign', json={'mailin_per_person': 0}, headers=ADMIN)
    assert admin.post('/api/admin/free-entries', json=dict(again, allow_duplicate=True), headers=ADMIN).status_code == 200
    # unsigned forms are rejected
    assert admin.post('/api/admin/free-entries', json=free_body(signed=False), headers=ADMIN).status_code == 400
    # free entries are eligible in the drawing
    admin.put('/api/admin/campaign', json={'sales_paused': True}, headers=ADMIN)
    admin.post('/api/admin/drawing/commit', json={}, headers=ADMIN)
    d = admin.post('/api/admin/drawing/draw', json={'public_entropy': 'x'}, headers=ADMIN).json
    assert d['eligible_count'] == 2


def test_free_entry_needs_admin_and_respects_deadline_and_limit(client, admin):
    assert client.post('/api/admin/free-entries', json=free_body(), headers=ADMIN).status_code == 401
    admin.put('/api/admin/campaign', json={'end_at': '2026-12-10T20:00', 'entries_per_person': 1}, headers=ADMIN)
    assert admin.post('/api/admin/free-entries', json=free_body(received_at='2026-12-11'), headers=ADMIN).status_code == 409
    assert admin.post('/api/admin/free-entries', json=free_body(), headers=ADMIN).status_code == 200
    assert admin.post('/api/admin/free-entries', json=free_body(street='2 Other St'), headers=ADMIN).status_code == 409  # limit
    assert spin(client, email='mail@example.com').status_code == 409  # same person, other method


def test_disqualify_free_entry(admin):
    eid = admin.post('/api/admin/free-entries', json=free_body(), headers=ADMIN).json['entry_id']
    r = admin.post(f'/api/admin/entries/{eid}/disqualify', json={'reason': 'not eligible'}, headers=ADMIN)
    assert r.status_code == 200
    e = next(x for x in admin.get('/api/admin').json['entries'] if x['id'] == eid)
    assert e['status'] == 'disqualified'


def test_legal_pages_use_placeholders_not_invented_facts(client, admin):
    for path in ('/rules', '/free-entry', '/privacy', '/terms', '/contact', '/winners'):
        assert client.get(path).status_code == 200
    d = client.get('/api/legal').json
    assert set(d['docs']) == {'rules', 'free-entry', 'privacy', 'terms', 'contact', 'winners'}
    assert d['draft'] is True and d['npn'].startswith('NO PURCHASE OR DONATION NECESSARY')
    text = json.dumps(d['docs']['rules'])
    assert '82-3156516' in text and 'State of New York' in text and 'Florida' not in text and 'Nassau' in text
    assert 'Anonymous' in text and 'Conducted live on Zoom' in text
    admin.put('/api/admin/campaign', json={'org_ein': ''}, headers=ADMIN)
    assert '[[Federal EIN]]' in json.dumps(client.get('/api/legal').json['docs']['rules'])  # blanks never become invented facts
    assert len(d['docs']['rules']['sections']) == 16
    admin.put('/api/admin/campaign', json={'org_ein': '12-3456789', 'official_rules': '# Custom\nCounsel text.', 'legal_approval_status': 'approved'}, headers=ADMIN)
    d = client.get('/api/legal').json
    assert d['draft'] is False and d['docs']['rules']['sections'] == [{'h': 'Custom', 'p': ['Counsel text.']}]
    assert '12-3456789' in json.dumps(d['docs']['contact'])
    assert admin.put('/api/admin/campaign', json={'legal_approval_status': 'yes'}, headers=ADMIN).status_code == 400


def test_free_entry_pdf(client, admin):
    r = client.get('/free-entry-form.pdf')
    assert r.status_code == 200 and r.data[:4] == b'%PDF'
    admin.put('/api/admin/campaign', json={'free_entry_enabled': False}, headers=ADMIN)
    assert client.get('/free-entry-form.pdf').status_code == 404
    assert client.get('/api/legal').json['npn'] == ''


def test_migrates_v3_entries_to_v4(make, tmp_path):
    db = tmp_path / 'v3.sqlite'
    c = sqlite3.connect(db)
    c.execute(core.ENTRIES_V3.split('method TEXT')[0].rstrip().rstrip(',')
              .replace("CHECK(amount_cents >= 0)", "CHECK(amount_cents > 0)") + ')')
    c.execute("INSERT INTO entries(number,name,email,request_id,amount_cents,status) VALUES(42,'Old','o@example.com','oldrequest-000000042',4200,'paid')")
    c.commit()
    c.close()
    cl = make(db).test_client()
    assert cl.get('/api/status').json['remaining'] == 359
    row = sqlite3.connect(db).execute('SELECT method, marketing_opt_in FROM entries WHERE number=42').fetchone()
    assert row == ('donation', 0)


def test_checklist(admin, client):
    d = admin.get('/api/admin/checklist').json
    ids = {i['id']: i for i in d['items']}
    assert ids['org']['done'] and ids['campaign']['done'] and not ids['dates']['done'] and not ids['legal']['done']
    assert d['live_payments'] is False
    assert admin.post('/api/admin/checklist/m_render', json={'done': True, 'note': 'deployed'}, headers=ADMIN).status_code == 200
    assert next(i for i in admin.get('/api/admin/checklist').json['items'] if i['id'] == 'm_render')['done'] is True
    assert admin.post('/api/admin/checklist/org', json={'done': True}, headers=ADMIN).status_code == 404  # automatic items
    assert client.get('/api/admin/checklist').status_code == 401


def test_new_campaign_archives_and_resets(admin, client, tmp_path):
    n = spin(client).json['number']
    bad = admin.post('/api/admin/new-campaign', json={'confirm': 'START NEW CAMPAIGN', 'campaign_number': 'YM-2027-01'}, headers=ADMIN)
    assert bad.status_code == 409 and bad.json['needs_override']
    r = admin.post('/api/admin/new-campaign', json={'confirm': 'START NEW CAMPAIGN', 'campaign_number': 'YM-2027-01',
                                                   'without_drawing': True}, headers=ADMIN)
    assert r.status_code == 200, r.json
    archived = tmp_path / 'archive' / r.json['archived']
    assert sqlite3.connect(archived).execute('SELECT number FROM entries').fetchone()[0] == n
    s = client.get('/api/status').json
    assert s['remaining'] == 360 and s['sales_open'] is False
    camp = client.get('/api/campaign').json['campaign']
    assert camp['campaign_number'] == 'YM-2027-01' and camp['org_ein'] == '82-3156516'


def test_production_requires_secrets(monkeypatch, tmp_path):
    monkeypatch.setenv('RAFFLE_ENV', 'production')
    monkeypatch.delenv('RAFFLE_ADMIN_PASSWORD', raising=False)
    with pytest.raises(SystemExit):
        appmod.create_app(str(tmp_path / 'p.sqlite'))
    monkeypatch.setenv('RAFFLE_ADMIN_PASSWORD', 'a-long-private-password')
    monkeypatch.setenv('RAFFLE_SECRET_KEY', 'x' * 32)
    assert appmod.create_app(str(tmp_path / 'p.sqlite'))


def test_noindex_header_until_launch(client, monkeypatch):
    assert client.get('/').headers['X-Robots-Tag'] == 'noindex, nofollow'
    monkeypatch.setenv('RAFFLE_ALLOW_INDEXING', '1')
    assert 'X-Robots-Tag' not in client.get('/').headers
    assert client.get('/api/status').headers['X-Robots-Tag'] == 'noindex, nofollow'


def test_smtp_needs_password(monkeypatch):
    monkeypatch.setenv('SMTP_HOST', 'smtp.gmail.com')
    monkeypatch.setenv('SMTP_USER', 'yismachmosheow@gmail.com')
    monkeypatch.delenv('SMTP_PASSWORD', raising=False)
    assert core.smtp_configured() is False
    monkeypatch.setenv('SMTP_PASSWORD', 'app-password')
    assert core.smtp_configured() is True


def test_placeholder_secrets_mean_not_configured(monkeypatch):
    assert core.make_gateway({'STRIPE_SECRET_KEY': 'none', 'STRIPE_PUBLISHABLE_KEY': 'none'}).name == 'simulated'
    monkeypatch.setenv('SMTP_HOST', 'smtp.gmail.com')
    monkeypatch.setenv('SMTP_USER', 'x@example.com')
    monkeypatch.setenv('SMTP_PASSWORD', 'none')
    assert core.smtp_configured() is False


def test_music_settings_and_audio_upload(admin, client):
    import io
    c = client.get('/api/campaign').json['campaign']
    assert c['music_source'] == 'youtube' and c['music_youtube'] == 'tfPHaVhsaVU'
    r = admin.put('/api/admin/campaign', json={'music_youtube': 'https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=3'}, headers=ADMIN)
    assert r.status_code == 200 and r.json['campaign']['music_youtube'] == 'dQw4w9WgXcQ'
    assert admin.put('/api/admin/campaign', json={'music_youtube': 'not a video'}, headers=ADMIN).status_code == 400
    up = admin.post('/api/admin/upload', data={'file': (io.BytesIO(b'ID3\x04' + b'\0' * 64), 'song.mp3')}, headers=ADMIN)
    assert up.status_code == 200 and up.json['url'].endswith('.mp3')
    assert client.get(up.json['url']).status_code == 200
    r = admin.put('/api/admin/campaign', json={'music_source': 'upload', 'music_url': up.json['url']}, headers=ADMIN)
    assert r.status_code == 200 and r.json['campaign']['music_url'] == up.json['url']
    assert admin.put('/api/admin/campaign', json={'music_url': '/uploads/abc.exe'}, headers=ADMIN).status_code == 400


def test_challenge_counts_own_tickets_and_link_sales(client, admin):
    r = client.post('/api/ambassadors', json={'name': 'Sarah Cohen', 'email': 'sarah@example.com'})
    assert r.status_code == 200, r.json
    code = r.json['code']
    assert r.json['first_name'] == 'Sarah' and r.json['reward'] == '' and r.json['earned'] is False  # tracking only by default
    admin.put('/api/admin/campaign', json={'referral_reward': 'A Tomahawk steak'}, headers=ADMIN)
    assert 'Tomahawk' in client.get(f'/api/ambassadors/{code}').json['reward']
    assert r.json['link'].endswith('/?ref=' + code)
    # same email returns the same link
    assert client.post('/api/ambassadors', json={'name': 'Sarah', 'email': 'SARAH@example.com'}).json['code'] == code
    admin.put('/api/admin/campaign', json={'referral_threshold': 3}, headers=ADMIN)
    s1 = spin(client, email='a@example.com', ref=code).json
    assert s1['my_link']['code'] != code and s1['my_link']['sold'] == 1  # every entrant gets their own link; their own ticket counts
    spin(client, email='sarah@example.com', ref=code)           # her own ticket counts (once)
    spin(client, email='b+decline@example.com', ref=code)       # declined: doesn't count
    assert client.get(f'/api/ambassadors/{code}').json['sold'] == 2
    spin(client, email='c@example.com', ref=code.upper())
    g = client.get(f'/api/ambassadors/{code}').json
    assert g['sold'] == 3 and g['earned'] is True
    rows = admin.get('/api/admin/ambassadors').json['ambassadors']
    top = rows[0]
    assert top['code'] == code and top['sold'] == 3 and top['reward_status'] == 'earned'
    assert admin.post(f"/api/admin/ambassadors/{top['id']}/reward", json={'status': 'fulfilled'}, headers=ADMIN).status_code == 200
    assert client.get('/api/ambassadors/nope-0000').status_code == 404
    assert client.post('/api/ambassadors', json={'name': '', 'email': 'x'}).status_code == 400
    # unknown ref is ignored, entry still works
    assert spin(client, email='d@example.com', ref='does-not-exist').status_code == 200


def test_staff_alert_for_every_entry(client, admin):
    import time as _t
    assert admin.put('/api/admin/campaign', json={'notify_emails': 'not-an-email'}, headers=ADMIN).status_code == 400
    assert admin.put('/api/admin/campaign', json={'notify_emails': 'team@example.com; boss@example.com'}, headers=ADMIN).json['campaign']['notify_emails'] == 'team@example.com, boss@example.com'
    n = spin(client, email='donor@example.com').json['number']
    admin.post('/api/admin/free-entries', json=free_body(), headers=ADMIN)
    for _ in range(200):
        mails = admin.get('/api/admin/emails').json['emails']
        alerts = [m for m in mails if m['to_addr'] in ('team@example.com', 'boss@example.com')]
        if len(alerts) >= 4:
            break
        _t.sleep(0.05)
    assert len(alerts) == 4 and any(f'New entry #{n}:' in m['subject'] for m in alerts)
    assert 'notify_emails' not in client.get('/api/campaign').json['campaign']  # never public


def test_prize_v3_updates_only_untouched_wording():
    import json, sqlite3
    import raffle_core as core
    c = sqlite3.connect(':memory:')
    c.execute('CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT)')
    c.execute('CREATE TABLE activity(id INTEGER PRIMARY KEY, actor TEXT, action TEXT, detail TEXT)')
    old = {k: v[0] for k, v in core.PRIZE_V3.items()}
    old['share_text'] = 'Hand-written share text'
    c.execute("INSERT INTO settings VALUES('campaign', ?)", (json.dumps(old),))
    core.apply_prize_v3(c)
    core.apply_prize_v3(c)  # runs once only
    data = json.loads(c.execute("SELECT value FROM settings WHERE key='campaign'").fetchone()[0])
    assert data['intro'] == core.PRIZE_V3['intro'][1]
    assert data['prize_items'] == core.PRIZE_V3['prize_items'][1]
    assert data['share_text'] == 'Hand-written share text'


def test_going_live_keeps_entries_closed_until_test_entries_cleared(make, tmp_path, monkeypatch):
    db = tmp_path / 'golive.sqlite'
    test_client = make(db).test_client()
    assert spin(test_client).json['payment_status'] == 'paid'  # a test-mode entry
    fake = FakeStripe()
    monkeypatch.setattr(core, '_stripe_http', fake)
    monkeypatch.setattr(core, 'PAYMENT_MODE', core.PAYMENT_MODE)  # restored after the test
    monkeypatch.setenv('STRIPE_SECRET_KEY', 'rk_live_123')
    monkeypatch.setenv('STRIPE_PUBLISHABLE_KEY', 'pk_live_123')
    monkeypatch.setenv('RAFFLE_LIVE_PAYMENTS', '1')
    a = make(db)
    c, adm = a.test_client(), a.test_client()
    s = c.get('/api/status').json
    assert s['processor'] == 'stripe_live' and s['payment_mode'] == 'live'
    assert s['sales_open'] is False and s['sales_message'] == 'Entries open soon.' and s['test_entries'] == 1
    adm.post('/api/admin/login', json={'username': 'admin', 'password': 'local-demo-only'})
    assert adm.post('/api/admin/clear-test-entries', json={'confirm': 'nope'}, headers=ADMIN).status_code == 400
    r = adm.post('/api/admin/clear-test-entries', json={'confirm': 'CLEAR TEST ENTRIES'}, headers=ADMIN)
    assert r.status_code == 200 and r.json['cleared'] == 1 and (tmp_path / 'archive' / r.json['archive']).exists()
    s = c.get('/api/status').json
    assert s['sales_open'] is True and s['remaining'] == 360
    rid = str(uuid.uuid4())
    pid = c.post('/api/payment-intent', json={'email': 't@example.com', 'request_id': rid}).json['payment_intent']
    fake.browser_confirms(pid)
    d = spin(c, rid=rid, payment_intent=pid).json
    assert d['payment_status'] == 'paid' and d['processor'] == 'stripe_live' and d['payment_mode'] == 'live'
    with sqlite3.connect(db) as raw:
        assert raw.execute('SELECT payment_mode FROM entries').fetchall() == [('live',)]
    # real donations can never be wiped by this button
    assert adm.post('/api/admin/clear-test-entries', json={'confirm': 'CLEAR TEST ENTRIES'}, headers=ADMIN).status_code == 409


def test_confirmation_email_has_share_link(client, admin, monkeypatch):
    monkeypatch.setattr(core, 'SITE_URL', 'https://spin.example.org')
    assert spin(client, email='sharer@example.com').status_code == 200
    em = admin.get('/api/admin/emails').json
    em = em.get('emails', em)
    eid = [e for e in em if e['to_addr'] == 'sharer@example.com'][0]['id']
    body = admin.get(f'/api/admin/emails/{eid}').json
    body = body.get('email', body)
    assert 'https://spin.example.org/?ref=test-person-' in body['body_text']
    assert 'wa.me/?text=' in body['body_html'] and 'Share on WhatsApp' in body['body_html']
    amb = admin.get('/api/admin/ambassadors').json['ambassadors']
    assert any(a['email'] == 'sharer@example.com' for a in amb)


def test_share_emails_sent_once_to_earlier_entrants(client, admin, monkeypatch):
    monkeypatch.setattr(core, 'SITE_URL', '')  # entries made before the feature: confirmation had no link
    for e in ('a@example.com', 'b@example.com', 'a@example.com'):
        assert spin(client, email=e).status_code == 200
    monkeypatch.setattr(core, 'SITE_URL', 'https://spin.example.org')
    sent = []
    monkeypatch.setattr(core, 'smtp_configured', lambda: True)
    monkeypatch.setattr(core, 'smtp_send', lambda to, s, t, h=None: (sent.append((to, s, t)), ('sent', None, core.now_iso()))[1])
    monkeypatch.setattr(appmod.time, 'sleep', lambda s: None)
    assert admin.get('/api/admin/share-emails').json['pending'] == 2
    assert admin.post('/api/admin/share-emails', json={}, headers=ADMIN).status_code == 400
    assert admin.post('/api/admin/share-emails', json={'confirm': 'SEND'}, headers=ADMIN).json['total'] == 2
    for _ in range(200):
        if not admin.get('/api/admin/share-emails').json['running']:
            break
        threading.Event().wait(0.02)
    assert sorted(t for t, _, _ in sent) == ['a@example.com', 'b@example.com']
    a_text = [t for to, _, t in sent if to == 'a@example.com'][0]
    assert '?ref=' in a_text and 'your entry: #' in a_text and a_text.count('#') == 2  # both of a@'s numbers
    assert admin.get('/api/admin/share-emails').json['pending'] == 0
    # a new entry after the blast gets the link in its confirmation and is not queued again
    assert spin(client, email='c@example.com').status_code == 200
    assert admin.get('/api/admin/share-emails').json['pending'] == 0


# ───────────── fixed-price option: $180 for one entry ─────────────

def test_stripe_chai_charges_exact_price(stripe_app):
    a, fake = stripe_app
    c = a.test_client()
    adm = a.test_client()
    adm.post('/api/admin/login', json={'username': 'admin', 'password': 'local-demo-only'})
    rid = str(uuid.uuid4())
    r = c.post('/api/payment-intent', json={'email': 'p@example.com', 'request_id': rid, 'package': 'chai'})
    assert r.status_code == 200 and r.json['amount'] == 18000
    pid = r.json['payment_intent']
    assert fake.intents[pid]['amount'] == 18000  # no $360 hold
    fake.browser_confirms(pid)
    d = spin(c, email='p@example.com', rid=rid, payment_intent=pid, package='chai').json
    assert d['payment_status'] == 'paid' and d['amount'] == 180 and d['amount_display'] == '$180' and len(d['numbers']) == 1
    assert fake.intents[pid]['amount_received'] == 18000
    e = adm.get('/api/admin', headers=ADMIN).json['entries'][0]
    assert e['amount_cents'] == 18000 and e['package_label'] == 'Fixed price $180'
    mail = adm.get('/api/admin/emails').json['emails'][0]
    assert '$180 (Fixed price $180)' in adm.get(f"/api/admin/emails/{mail['id']}").json['body_text']
    assert adm.post(f"/api/admin/entries/{e['id']}/refund", headers=ADMIN).json['ok']
    assert fake.calls[-1][2] == {'charge': 'ch_' + pid, 'amount': 18000} and fake.calls[-1][3] == f"refund-entry-{e['id']}"
    assert spin(c, email='p@example.com', rid=rid, payment_intent=pid, package='chai').json['number'] == d['number']  # idempotent


def test_chai_hold_cannot_buy_a_spin(stripe_app):
    """A $180 hold can't be used for a spin, which needs the full $360 hold."""
    a, fake = stripe_app
    c = a.test_client()
    rid = str(uuid.uuid4())
    pid = c.post('/api/payment-intent', json={'email': 's@example.com', 'request_id': rid, 'package': 'chai'}).json['payment_intent']
    fake.browser_confirms(pid)
    assert spin(c, email='s@example.com', rid=rid, payment_intent=pid).status_code == 402


def test_unknown_option_is_a_normal_spin(client):
    d = spin(client, package='pair').json
    assert d['payment_status'] == 'paid' and d['amount'] == d['number']


def test_rules_mention_fixed_price_option(client):
    rules = json.dumps(client.get('/api/legal').json['docs']['rules'])
    assert '$180 for one entry' in rules and 'two entries' not in rules and '$300 for' not in rules


# ───────────── check / cash payments recorded by staff ─────────────

def test_check_payment_gets_random_numbers_and_email(stripe_app, monkeypatch):
    monkeypatch.setattr(core, 'SITE_URL', 'https://spin.example.org')
    a, fake = stripe_app
    adm = a.test_client()
    adm.post('/api/admin/login', json={'username': 'admin', 'password': 'local-demo-only'})
    rid = str(uuid.uuid4())
    body = dict(name='Check Donor', email='chk@example.com', phone='', kind='check', check_number='1234', amount='300', entries=2, request_id=rid)
    r = adm.post('/api/admin/offline-entries', json=body, headers=ADMIN).json
    assert r['ok'] and len(set(r['numbers'])) == 2
    assert adm.post('/api/admin/offline-entries', json=body, headers=ADMIN).json['duplicate_request']  # double-click safe
    rows = [e for e in adm.get('/api/admin', headers=ADMIN).json['entries'] if e['email'] == 'chk@example.com']
    assert len(rows) == 2 and sum(e['amount_cents'] for e in rows) == 30000 and {e['status'] for e in rows} == {'paid'}
    assert {e['package_label'] for e in rows} == {'Check #1234'}
    mails = adm.get('/api/admin/emails').json['emails']
    assert len(mails) == 1
    text = adm.get(f"/api/admin/emails/{mails[0]['id']}").json['body_text']
    assert '$300 (Check)' in text and '/?ref=' in text
    # refunding a check entry never touches Stripe
    calls = len(fake.calls)
    r = adm.post(f"/api/admin/entries/{rows[0]['id']}/refund", headers=ADMIN).json
    assert r['ok'] and 'by hand' in r['message'] and len(fake.calls) == calls


def test_cash_payment_without_email(admin):
    r = admin.post('/api/admin/offline-entries', headers=ADMIN, json=dict(
        name='Cash Donor', kind='cash', amount='180', entries=1, request_id=str(uuid.uuid4()))).json
    assert r['ok'] and len(r['numbers']) == 1 and r['email_status'] is None
    e = [x for x in admin.get('/api/admin', headers=ADMIN).json['entries'] if x['name'] == 'Cash Donor'][0]
    assert admin.post(f"/api/admin/entries/{e['id']}/resend-email", headers=ADMIN).status_code == 409


def test_offline_payment_validation(admin):
    post = lambda **kw: admin.post('/api/admin/offline-entries', headers=ADMIN, json=dict(
        dict(name='X', kind='check', amount='300', entries=1, request_id=str(uuid.uuid4())), **kw))
    assert post(name='').status_code == 400
    assert post(kind='stripe').status_code == 400
    assert post(amount='abc').status_code == 400
    assert post(entries=0).status_code == 400
    assert post(amount='2', entries=3).status_code == 400
    assert post(email='bad').status_code == 400


def test_offline_entries_need_admin(client):
    assert client.post('/api/admin/offline-entries', json={}).status_code in (401, 403)


def test_own_purchases_alone_can_earn_the_reward(client, admin):
    admin.put('/api/admin/campaign', json={'referral_reward': 'Doma', 'referral_threshold': 2}, headers=ADMIN)
    spin(client, email='solo@example.com'); spin(client, email='solo@example.com')
    a = [x for x in admin.get('/api/admin/ambassadors').json['ambassadors'] if x['email'] == 'solo@example.com'][0]
    assert a['sold'] == 2 and a['earned'] and a['reward_status'] == 'earned'


def test_blast_email_personal_link_progress_and_once(client, admin, monkeypatch, tmp_path):
    monkeypatch.setattr(core, 'SITE_URL', 'https://spin.example.org')
    admin.put('/api/admin/campaign', json={'referral_reward': 'a $180 gift certificate to Doma', 'referral_threshold': 10}, headers=ADMIN)
    spin(client, email='x@example.com', name='Moshe Klein'); spin(client, email='y@example.com')
    body = dict(subject='Ambassador Challenge', message='Post your link on your status today!')
    d = admin.post('/api/admin/blast/preview', json=body, headers=ADMIN).json
    assert d['pending'] == 2
    d = admin.post('/api/admin/blast/preview', json=dict(body, test_to='me@example.com'), headers=ADMIN).json
    assert d['test_status'] == 'logged' and d['pending'] == 2  # a test doesn't count as sent
    assert admin.post('/api/admin/blast', json=body, headers=ADMIN).status_code == 400  # needs confirm
    assert admin.post('/api/admin/blast', json=dict(body, confirm='SEND'), headers=ADMIN).status_code == 409  # no SMTP here
    c = core.connect(str(tmp_path / 'r.sqlite'))
    st = core.send_blast_email(c, core.get_campaign(c), body['subject'], body['message'], 'x@example.com', 'Moshe Klein', '', core.blast_id(body['subject'], body['message']))
    m = c.execute("SELECT body_text FROM emails WHERE to_addr='x@example.com' AND subject='Ambassador Challenge'").fetchone()[0]
    assert m.startswith('Hi Moshe,') and "You're at 1 of 10" in m and 'https://spin.example.org/?ref=' in m and 'your own tickets count too' in m
    assert st == 'logged'
    c.commit(); c.close()
    assert admin.post('/api/admin/blast/preview', json=dict(subject='Hi', message='short'), headers=ADMIN).status_code == 400


def test_admin_can_credit_tickets_sold_without_the_link(client, admin):
    admin.put('/api/admin/campaign', json={'referral_reward': 'Doma', 'referral_threshold': 3}, headers=ADMIN)
    admin.post('/api/admin/ambassadors', json={'name': 'Heshy Blumstein', 'email': 'heshy@example.com'}, headers=ADMIN)
    spin(client, email='heshy@example.com', name='Heshy Blumstein')
    spin(client, email='j@example.com', name='Joshua T'); spin(client, email='y@example.com', name='Yakov J')
    other = client.post('/api/ambassadors', json={'name': 'Other Guy', 'email': 'o@example.com'}).json['code']
    spin(client, email='z@example.com', name='Zev', ref=other)
    h = [a for a in admin.get('/api/admin/ambassadors').json['ambassadors'] if a['email'] == 'heshy@example.com'][0]
    lst = admin.get(f"/api/admin/ambassadors/{h['id']}/credit").json['entries']
    by = {e['email']: e for e in lst}
    assert by['heshy@example.com']['own'] and by['z@example.com']['other'] == 'Other Guy'
    r = admin.post(f"/api/admin/ambassadors/{h['id']}/credit", json={'add': [by['j@example.com']['id'], by['y@example.com']['id']]}, headers=ADMIN).json
    assert r['ok'] and r['sold'] == 3
    h = [a for a in admin.get('/api/admin/ambassadors').json['ambassadors'] if a['email'] == 'heshy@example.com'][0]
    assert h['sold'] == 3 and h['reward_status'] == 'earned'
    r = admin.post(f"/api/admin/ambassadors/{h['id']}/credit", json={'remove': [by['y@example.com']['id']]}, headers=ADMIN).json
    assert r['sold'] == 2
    assert client.post(f"/api/admin/ambassadors/{h['id']}/credit", json={'add': []}).status_code in (401, 403)


def test_link_owner_is_told_when_someone_enters_through_their_link(client, admin, monkeypatch):
    import time as _t
    monkeypatch.setattr(core, 'SITE_URL', 'https://spin.example.org')
    admin.put('/api/admin/campaign', json={'referral_reward': 'dinner at Doma', 'referral_threshold': 10}, headers=ADMIN)
    code = client.post('/api/ambassadors', json={'name': 'Heshy Blumstein', 'email': 'heshy@example.com'}).json['code']
    spin(client, email='heshy@example.com', name='Heshy Blumstein', ref=code)       # own purchase: no alert
    spin(client, email='josh@example.com', name='Joshua Teitelbaum', phone='(516) 555-0199', ref=code)
    for _ in range(200):
        mails = [m for m in admin.get('/api/admin/emails').json['emails'] if m['to_addr'] == 'heshy@example.com' and 'through your link' in m['subject']]
        if mails:
            break
        _t.sleep(0.02)
    assert len(mails) == 1 and 'Joshua Teitelbaum' in mails[0]['subject']
    body = admin.get(f"/api/admin/emails/{mails[0]['id']}").json
    body = body.get('email', body)
    d = [e for e in admin.get('/api/admin', headers=ADMIN).json['entries'] if e['email'] == 'josh@example.com'][0]
    assert f"bought an entry (${d['amount_cents'] // 100})" in body['body_text']
    assert "You're now at 2 of 10" in body['body_text'] and 'Email: josh@example.com' in body['body_text'] and '555-0199' in body['body_text']
    assert 'https://spin.example.org/?ref=' + code in body['body_text']


def test_catch_up_summary_lists_past_link_sales_once(client, admin, monkeypatch, tmp_path):
    monkeypatch.setattr(core, 'SITE_URL', 'https://spin.example.org')
    admin.put('/api/admin/campaign', json={'referral_reward': 'dinner at Doma', 'referral_threshold': 10}, headers=ADMIN)
    code = client.post('/api/ambassadors', json={'name': 'Heshy Blumstein', 'email': 'heshy@example.com'}).json['code']
    client.post('/api/ambassadors', json={'name': 'No Sales', 'email': 'none@example.com'})
    spin(client, email='heshy@example.com', name='Heshy Blumstein', ref=code)
    a = spin(client, email='josh@example.com', name='Joshua Teitelbaum', ref=code).json
    b = spin(client, email='yak@example.com', name='Yakov Josephy', ref=code).json
    assert admin.get('/api/admin/ambassador-summaries').json['pending'] == 1  # only people with link sales
    assert admin.post('/api/admin/ambassador-summaries', json={}, headers=ADMIN).status_code == 400
    c = core.connect(str(tmp_path / 'r.sqlite'))
    amb = c.execute('SELECT * FROM ambassadors WHERE code=?', (code,)).fetchone()
    assert core.send_ambassador_summary(c, core.get_campaign(c), amb) == 'logged'
    txt = c.execute("SELECT body_text FROM emails WHERE subject LIKE 'Thank you!%'").fetchone()[0]
    assert f"Joshua Teitelbaum: 1 entry ({core.money(round(a['amount'] * 100))})" in txt and f"Yakov Josephy: 1 entry ({core.money(round(b['amount'] * 100))})" in txt
    assert 'Heshy Blumstein:' not in txt and "You're at 3 of 10" in txt
    assert f"Total raised through your link: {core.money(round((a['amount'] + b['amount']) * 100))}" in txt
    c.close()


def test_buy_two_get_one_free(client, admin):
    from datetime import datetime, timedelta
    now = datetime.now(core.TZ)
    assert client.get('/api/campaign').json['campaign']['promo_active'] is False
    admin.put('/api/admin/campaign', json={'promo_start': (now - timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M'),
                                           'promo_end': (now + timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M')}, headers=ADMIN)
    assert client.get('/api/campaign').json['campaign']['promo_active'] is True
    r1 = spin(client, email='b@example.com')
    assert r1.json['bonus'] == [] and r1.json['promo'] == {'active': True, 'buy': 2, 'get': 1, 'one_more': True}
    spin(client, email='other@example.com')  # someone else's purchase doesn't count
    r2 = spin(client, email='B@example.com', package='chai')
    assert len(r2.json['bonus']) == 1 and r2.json['promo']['one_more'] is False
    bn = r2.json['bonus'][0]
    assert bn not in (r1.json['number'], r2.json['number'])
    r3 = spin(client, email='b@example.com')
    assert r3.json['bonus'] == [] and r3.json['promo']['one_more'] is True
    assert len(spin(client, email='b@example.com').json['bonus']) == 1
    d = admin.get('/api/admin').json
    bonus = [e for e in d['entries'] if e['package'] == 'bonus']
    assert len(bonus) == 2 and all(e['status'] == 'free' and e['amount'] == 0 for e in bonus)
    assert bonus[-1]['number'] == bn and bonus[0]['package_label'] == 'Bonus: free entry (Buy 2, get 1 free)'
    assert d['total'] == sum(e['amount'] for e in d['entries'] if e['status'] == 'paid')
    mails = admin.get('/api/admin/emails').json['emails']
    assert any(m['number'] == bn for m in mails)
    # turned off: no more bonuses
    admin.put('/api/admin/campaign', json={'promo_start': '', 'promo_end': ''}, headers=ADMIN)
    spin(client, email='b@example.com'); r = spin(client, email='b@example.com')
    assert r.json['bonus'] == [] and r.json['promo']['active'] is False



def test_buy_one_get_one_free(client, admin):
    from datetime import datetime, timedelta
    now = datetime.now(core.TZ)
    admin.put('/api/admin/campaign', json={'promo_buy': 1, 'promo_start': (now - timedelta(minutes=5)).strftime('%Y-%m-%dT%H:%M'),
                                           'promo_end': (now + timedelta(minutes=55)).strftime('%Y-%m-%dT%H:%M')}, headers=ADMIN)
    assert client.get('/api/campaign').json['campaign']['promo_buy'] == 1
    r1 = spin(client, email='g@example.com').json
    assert len(r1['bonus']) == 1 and r1['promo'] == {'active': True, 'buy': 1, 'get': 1, 'one_more': False}
    assert len(spin(client, email='g@example.com', package='chai').json['bonus']) == 1
    c = admin.get('/api/admin').json['entries']
    assert sum(e['package'] == 'bonus' for e in c) == 2
    mails = admin.get('/api/admin/emails').json['emails']
    assert any(m['number'] == r1['bonus'][0] for m in mails)
    assert admin.put('/api/admin/campaign', json={'promo_buy': 0}, headers=ADMIN).status_code == 400

def test_half_price_second_spin(client, admin, monkeypatch):
    assert spin(client, email='h@example.com').json['half_offer'] is None  # off by default
    admin.put('/api/admin/campaign', json={'half_start': '2020-01-01T00:00', 'half_end': ''}, headers=ADMIN)
    assert client.get('/api/campaign').json['campaign']['half_active'] is True
    r1 = spin(client, email='h@example.com').json
    o = r1['half_offer']
    assert o and o['seconds'] == 90
    # someone else can't use it, and it doesn't work without the token
    assert spin(client, email='x@example.com', package='half', half_offer=o['token']).status_code == 409
    assert spin(client, email='h@example.com', package='half').status_code == 409
    r2 = spin(client, email='H@example.com', package='half', half_offer=o['token'])
    assert r2.status_code == 200, r2.json
    d = r2.json
    assert d['package'] == 'half' and d['amount'] == max(1, d['number'] // 2)
    assert d['half_offer'] is None  # a half-price spin doesn't earn another one
    assert spin(client, email='h@example.com', package='half', half_offer=o['token']).status_code == 409  # one use
    e = [x for x in admin.get('/api/admin').json['entries'] if x['number'] == d['number']][0]
    assert e['package_label'] == 'Half price (50% off)' and e['status'] == 'paid'
    # $180 flat buyers don't get the offer
    assert spin(client, email='c@example.com', package='chai').json['half_offer'] is None
    # expires after 90 seconds (+ grace) unless they already opened the card form
    o2 = spin(client, email='h@example.com').json['half_offer']
    real = core.time.time
    monkeypatch.setattr(core.time, 'time', lambda: real() + 200)
    r = spin(client, email='h@example.com', package='half', half_offer=o2['token'])
    assert r.status_code == 409 and 'expired' in r.json['error']
    monkeypatch.setattr(core.time, 'time', real)
    # turned off: no offer
    admin.put('/api/admin/campaign', json={'half_start': ''}, headers=ADMIN)
    assert spin(client, email='h@example.com').json['half_offer'] is None


def test_half_price_ticket_gets_buy_one_get_one(client, admin):
    from datetime import datetime, timedelta
    now = datetime.now(core.TZ)
    admin.put('/api/admin/campaign', json={'promo_buy': 1, 'promo_start': (now - timedelta(minutes=5)).strftime('%Y-%m-%dT%H:%M'),
                                           'promo_end': (now + timedelta(minutes=55)).strftime('%Y-%m-%dT%H:%M'),
                                           'half_start': '2020-01-01T00:00'}, headers=ADMIN)
    r1 = spin(client, email='hb@example.com').json
    assert len(r1['bonus']) == 1
    r2 = spin(client, email='hb@example.com', package='half', half_offer=r1['half_offer']['token'])
    assert r2.status_code == 200, r2.json
    assert r2.json['package'] == 'half' and len(r2.json['bonus']) == 1
    o = spin(client, email='hb2@example.com').json['half_offer']
    r3 = spin(client, email='hb2@example.com', package='half', half_offer=o['token'], one_tap=True)
    assert r3.status_code == 200, r3.json
    assert len(r3.json['bonus']) == 1
    assert sum(e['package'] == 'bonus' for e in admin.get('/api/admin').json['entries']) == 4


def test_half_amount_rounding():
    assert core.half_amount(118, 100) == 5900 and core.half_amount(117, 100) == 5800
    assert core.half_amount(1, 100) == 100 and core.half_amount(360, 100) == 18000


def test_half_price_one_tap_with_saved_card(client, admin):
    admin.put('/api/admin/campaign', json={'half_start': '2020-01-01T00:00'}, headers=ADMIN)
    o = spin(client, email='t1@example.com').json['half_offer']
    assert o['card'] == 'Visa ending 4242'
    d = spin(client, email='t1@example.com', package='half', half_offer=o['token'], one_tap=True)
    assert d.status_code == 200, d.json
    d = d.json
    assert d['package'] == 'half' and d['amount'] == max(1, d['number'] // 2) and d['payment_status'] == 'paid'
    tx = admin.get('/api/admin/transactions').json['transactions']
    assert any(t['kind'] == 'charge_saved' for t in tx) and not any(t['kind'] == 'authorize' and t['amount_cents'] == 18000 for t in tx)


def test_half_price_one_tap_decline_returns_number_and_keeps_offer(client, admin):
    admin.put('/api/admin/campaign', json={'half_start': '2020-01-01T00:00'}, headers=ADMIN)
    em = 't2+halfdecline@example.com'
    o = spin(client, email=em).json['half_offer']
    r = spin(client, email=em, package='half', half_offer=o['token'], one_tap=True)
    assert r.status_code == 402 and r.json['half_card_needed'] and 'Visa ending 4242' in r.json['error']
    entries = admin.get('/api/admin').json['entries']
    assert sum(1 for e in entries if e['status'] == 'paid') == 1 and any(e['status'] == 'released' for e in entries)
    # the offer is still open for another card
    r2 = spin(client, email=em, package='half', half_offer=o['token'])
    assert r2.status_code == 200 and r2.json['package'] == 'half'


def test_stripe_saves_card_and_charges_it_again():
    calls = []

    def http(key, method, path, params, idem):
        calls.append((method, path, dict(params), idem))
        if path == '/v1/customers':
            return {'id': 'cus_1'}
        if path == '/v1/payment_intents' and 'confirm' not in params:
            return {'id': 'pi_1', 'client_secret': 'sec'}
        if path == '/v1/payment_intents/pi_1':
            return {'id': 'pi_1', 'customer': 'cus_1', 'setup_future_usage': 'off_session',
                    'payment_method': {'id': 'pm_1', 'card': {'brand': 'mastercard', 'last4': '5555'}}}
        return {'id': 'pi_2', 'status': 'succeeded', 'latest_charge': 'ch_2'}
    g = core.StripeGateway('sk_test_x', 'pk_test_x', http=http)
    g.create_intent(36000, 'r' * 20, 'a@b.co', 'x', save_card=True)
    pi = [c for c in calls if c[1] == '/v1/payment_intents'][0][2]
    assert pi['customer'] == 'cus_1' and pi['setup_future_usage'] == 'off_session'
    assert g.saved_card('pi_1') == ('cus_1', 'pm_1', 'Mastercard ending 5555')
    ok, pid, ch, _ = g.charge_saved('cus_1', 'pm_1', 5900, 'a@b.co', 's' * 20, 'half')
    p = calls[-1][2]
    assert ok and ch == 'ch_2' and p['amount'] == 5900 and p['off_session'] == 'true' and p['confirm'] == 'true'
    # without save_card nothing changes
    calls.clear(); g.create_intent(36000, 'q' * 20, 'a@b.co', 'x')
    assert [c[1] for c in calls] == ['/v1/payment_intents'] and 'customer' not in calls[0][2]
    # a failed customer call never blocks the payment
    def bad(key, method, path, params, idem):
        if path == '/v1/customers':
            raise core.StripeError('restricted key')
        return {'id': 'pi_3', 'client_secret': 's'}
    assert core.StripeGateway('sk_test_x', 'pk_test_x', http=bad).create_intent(100, 'z' * 20, 'a@b.co', 'x', save_card=True) == ('pi_3', 's')


def test_half_price_blitz_stacks_with_buy_two(client, admin):
    from datetime import datetime, timedelta
    now = datetime.now(core.TZ)
    win = {'start': (now - timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M'), 'end': (now + timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M')}
    assert client.get('/api/status').json['blitz_active'] is False
    admin.put('/api/admin/campaign', json={'blitz_start': win['start'], 'blitz_end': win['end'],
                                           'promo_start': win['start'], 'promo_end': win['end']}, headers=ADMIN)
    assert client.get('/api/status').json['blitz_active'] is True
    assert client.get('/api/campaign').json['campaign']['blitz_active'] is True
    r1 = spin(client, email='z@example.com').json
    assert r1['blitz'] and r1['amount'] == max(1, r1['number'] // 2) and r1['promo']['one_more']
    r2 = spin(client, email='z@example.com').json
    assert r2['blitz'] and len(r2['bonus']) == 1  # 2 half-price spins still earn the free 3rd
    c = spin(client, email='y@example.com', package='chai').json
    assert c['amount'] == 180 and not c['blitz']  # flat $180 is unchanged
    admin.put('/api/admin/campaign', json={'blitz_start': '', 'blitz_end': ''}, headers=ADMIN)
    r3 = spin(client, email='w@example.com').json
    assert not r3['blitz'] and r3['amount'] == r3['number']


def test_contacts_for_whatsapp(client, admin):
    spin(client, email='p1@example.com', phone='(718) 555-0101')
    spin(client, email='p1@example.com', phone='718-555-0101')
    client.post('/api/ambassadors', json={'name': 'Sharer Sam', 'email': 's@example.com', 'phone': '516 555 0199'})
    cs = admin.get('/api/admin/contacts').json['contacts']
    by = {x['wa']: x for x in cs}
    assert by['17185550101']['tickets'] == 2 and len([x for x in cs if x['wa'] == '17185550101']) == 1


def test_staff_told_once_when_someone_reaches_ten(client, admin):
    admin.put('/api/admin/campaign', json={'notify_emails': 'boss@example.com'}, headers=ADMIN)
    for _ in range(9):
        spin(client, email='amb@example.com')
    alerts = lambda: [m for m in admin.get('/api/admin/emails').json['emails'] if m['subject'].startswith('🏆')]
    import time as _t
    _t.sleep(0.3)
    assert alerts() == []
    spin(client, email='amb@example.com')  # 10th
    for _ in range(20):
        if alerts():
            break
        _t.sleep(0.1)
    a = alerts()
    assert len(a) == 1 and a[0]['to_addr'] == 'boss@example.com' and 'reached 10 tickets' in a[0]['subject']
    spin(client, email='amb@example.com')  # 11th: no second alert
    _t.sleep(0.4)
    assert len(alerts()) == 1


def dreidel_on(admin):
    from datetime import datetime, timedelta
    now = datetime.now(core.TZ)
    admin.put('/api/admin/campaign', json={'dreidel_start': (now - timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M'),
                                           'dreidel_end': (now + timedelta(hours=3)).strftime('%Y-%m-%dT%H:%M')}, headers=ADMIN)


def dspin(client, email, **kw):
    return client.post('/api/dreidel', json=dict(name='Dree Del', email=email, consent_rules=True, **kw))


def test_dreidel_open_to_everyone(client, admin):
    dreidel_on(admin)
    assert dspin(client, 'walkin@example.com').status_code == 200


def test_dreidel_off_by_default_and_needs_rules(client, admin):
    assert client.get('/api/campaign').json['campaign']['dreidel_active'] is False
    assert dspin(client, 'x@example.com').status_code == 409
    dreidel_on(admin)
    c = client.get('/api/campaign').json['campaign']
    assert c['dreidel_active'] is True and sum(o['chance'] for o in c['dreidel_odds']) == 100
    assert client.post('/api/dreidel', json=dict(name='A', email='a@example.com')).status_code == 400


def test_dreidel_gimel_is_buy_1_get_1_and_no_free_ticket(client, admin, monkeypatch):
    dreidel_on(admin)
    assert all(v[1] != 'free' for v in core.DREIDEL_PRIZES.values()) and sum(v[0] for v in core.DREIDEL_PRIZES.values()) == 100
    monkeypatch.setattr(core, 'dreidel_draw', lambda: 'gimel')
    r = dspin(client, 'g@example.com').json
    assert r['result']['name'] == 'Gimel' and r['result']['kind'] == 'bogo' and not r['result']['free_number']
    assert client.get('/api/status').json['remaining'] == 360  # nothing given away by spinning
    again = dspin(client, 'G@example.com').json  # one spin per 24 hours, case-insensitive
    assert again['already'] is True
    d = spin(client, email='g@example.com', dreidel=r['result']['token']).json
    assert round(d['amount'] * 100) == d['number'] * 100 and len(d['dreidel']['bonus']) == 1


def test_dreidel_spins_before_the_switch_keep_their_old_prize(client, admin, monkeypatch, tmp_path):
    dreidel_on(admin)
    monkeypatch.setattr(core, 'dreidel_draw', lambda: 'shin')
    tok = dspin(client, 'old@example.com').json['result']['token']
    monkeypatch.setattr(core, 'DREIDEL_V2_AT', core.time.time() + 5)  # this spin happened before the new table
    d = spin(client, email='old@example.com', dreidel=tok).json
    assert d['dreidel']['prize'] == 'Buy 1, get 1 free' and round(d['amount'] * 100) == d['number'] * 100 and len(d['dreidel']['bonus']) == 1


def test_dreidel_hei_halves_the_spin_and_is_used_once(client, admin, monkeypatch):
    dreidel_on(admin)
    monkeypatch.setattr(core, 'dreidel_draw', lambda: 'hei')
    tok = dspin(client, 'h@example.com').json['result']['token']
    assert spin(client, email='other@example.com', dreidel=tok).status_code == 409  # someone else's prize
    r = spin(client, email='h@example.com', package='spin', dreidel=tok)
    assert r.status_code == 200, r.json
    d = r.json
    assert d['dreidel']['name'] == 'Hei' and round(d['amount'] * 100) == core.dreidel_amount(d['number'], 100, 50)
    assert d['half_offer'] is None
    r2 = spin(client, email='h@example.com', dreidel=tok)
    assert r2.status_code == 409 and 'already been used' in r2.json['error']


def test_dreidel_nun_and_shin(client, admin, monkeypatch):
    dreidel_on(admin)
    monkeypatch.setattr(core, 'dreidel_draw', lambda: 'nun')
    tok = dspin(client, 'n@example.com').json['result']['token']
    d = spin(client, email='n@example.com', dreidel=tok).json
    assert round(d['amount'] * 100) == core.dreidel_amount(d['number'], 100, 20) and d['dreidel']['bonus'] == []
    monkeypatch.setattr(core, 'dreidel_draw', lambda: 'shin')
    tok = dspin(client, 's@example.com').json['result']['token']
    d = spin(client, email='s@example.com', dreidel=tok).json
    assert round(d['amount'] * 100) == core.dreidel_amount(d['number'], 100, 30) and d['dreidel']['bonus'] == []


def test_dreidel_prize_expires(client, admin, monkeypatch, tmp_path):
    dreidel_on(admin)
    monkeypatch.setattr(core, 'dreidel_draw', lambda: 'hei')
    tok = dspin(client, 'e@example.com').json['result']['token']
    c = core.connect(str(tmp_path / 'r.sqlite'))
    c.execute('UPDATE dreidel_spins SET expires=? WHERE token=?', (core.time.time() - core.DREIDEL_CHECKOUT_GRACE - 5, tok)); c.commit(); c.close()
    r = spin(client, email='e@example.com', dreidel=tok)
    assert r.status_code == 409 and 'expired' in r.json['error']
    assert client.get('/api/status').json['remaining'] == 360


def test_dreidel_amount_rounding():
    assert core.dreidel_amount(118, 100, 50) == 5900 and core.dreidel_amount(1, 100, 50) == 100
    assert core.dreidel_amount(108, 100, 20) == 8600 and core.dreidel_amount(360, 100, 20) == 28800


def test_stripe_dreidel_nun_holds_and_captures_the_discount(stripe_app, monkeypatch):
    a, fake = stripe_app
    c = a.test_client()
    adm = a.test_client()
    assert adm.post('/api/admin/login', json={'username': 'admin', 'password': 'local-demo-only'}).status_code == 200
    dreidel_on(adm)
    monkeypatch.setattr(core, 'dreidel_draw', lambda: 'nun')
    tok = dspin(c, 't@example.com').json['result']['token']
    rid = str(uuid.uuid4())
    r = c.post('/api/payment-intent', json={'email': 't@example.com', 'request_id': rid, 'dreidel': tok})
    assert r.status_code == 200 and r.json['amount'] == 28800  # $360 less 20%
    pid = r.json['payment_intent']
    fake.browser_confirms(pid)
    d = spin(c, rid=rid, payment_intent=pid, dreidel=tok).json
    cap = [x for x in fake.calls if x[1].endswith('/capture')]
    assert cap[-1][2]['amount_to_capture'] == core.dreidel_amount(d['number'], 100, 20) <= 28800
    # used: a new checkout with the same prize is refused before any card hold
    assert c.post('/api/payment-intent', json={'email': 't@example.com', 'request_id': str(uuid.uuid4()), 'dreidel': tok}).status_code == 409


# ───────────── Spin Guard: $54 up front, the number never costs more than $150 ─────────────

def test_shield_amount_is_capped_number_plus_fee(client):
    for _ in range(12):
        d = spin(client, email='shield@example.com', package='magen').json
        assert d['payment_status'] == 'paid' and d['package'] == 'magen'
        assert d['amount'] == min(d['number'], 150) + 54
    assert core.magen_amount(core.DEFAULT_CAMPAIGN, 300, 100) == 20400 and core.magen_amount(core.DEFAULT_CAMPAIGN, 40, 100) == 9400


def test_shield_off_when_fee_is_zero(client, admin):
    admin.put('/api/admin/campaign', json={'magen_fee': 0}, headers=ADMIN)
    assert spin(client, package='magen').status_code == 409
    assert 'Spin Guard' not in json.dumps(client.get('/api/legal').json['docs']['rules'])


def test_shield_in_rules(client):
    rules = json.dumps(client.get('/api/legal').json['docs']['rules'])
    assert 'Spin Guard' in rules and 'between $55 and $204' in rules


def test_stripe_shield_holds_204_and_charges_exact(stripe_app):
    a, fake = stripe_app
    c = a.test_client()
    rid = str(uuid.uuid4())
    r = c.post('/api/payment-intent', json={'email': 'm@example.com', 'request_id': rid, 'package': 'magen'})
    assert r.status_code == 200 and r.json['amount'] == 20400
    pid = r.json['payment_intent']
    fake.browser_confirms(pid)
    d = spin(c, email='m@example.com', rid=rid, payment_intent=pid, package='magen').json
    assert d['payment_status'] == 'paid' and d['amount'] == min(d['number'], 150) + 54
    assert fake.intents[pid]['amount_received'] == (min(d['number'], 150) + 54) * 100
    # a shield hold can't be used for a regular spin, which needs the full hold
    rid2 = str(uuid.uuid4())
    pid2 = c.post('/api/payment-intent', json={'email': 'm@example.com', 'request_id': rid2, 'package': 'magen'}).json['payment_intent']
    fake.browser_confirms(pid2)
    assert spin(c, email='m@example.com', rid=rid2, payment_intent=pid2).status_code == 402


# ───────────── ambassador challenge push: "how many more to DOMA" ─────────────

def test_challenge_push_goes_only_to_people_under_goal(client, admin, monkeypatch):
    sent = []
    monkeypatch.setattr(core, 'smtp_configured', lambda: True)
    monkeypatch.setattr(core, 'smtp_send', lambda to, s, t, h: (sent.append((to, s, t)), ('sent', None, core.now_iso()))[1])
    for _ in range(3):
        assert spin(client, email='three@example.com').status_code == 200
    for _ in range(10):
        assert spin(client, email='done@example.com').status_code == 200
    client.post('/api/ambassadors', json=dict(name='Zero Person', email='zero@example.com'))
    st = admin.get('/api/admin/challenge-push', headers=ADMIN).json
    assert st['pending'] == 2 and st['goal'] == 10 and 'DOMA' in st['reward']
    t = admin.post('/api/admin/challenge-push', json={'test_to': 'me@example.com'}, headers=ADMIN).json
    assert t['test_status'] == 'sent' and sent[-1][0] == 'me@example.com' and sent[-1][1].startswith('[TEST]')
    assert admin.get('/api/admin/challenge-push', headers=ADMIN).json['pending'] == 2  # a test doesn't count
    assert admin.post('/api/admin/challenge-push', json={'confirm': 'SEND'}, headers=ADMIN).json['total'] == 2
    for _ in range(300):
        if not admin.get('/api/admin/challenge-push', headers=ADMIN).json['running']:
            break
        threading.Event().wait(0.02)
    real = {to: (s, t) for to, s, t in sent if to != 'me@example.com' and 'more ticket' in s}
    assert set(real) == {'three@example.com', 'zero@example.com'}
    assert real['three@example.com'][0] == '🏆 Test, just 7 more tickets to dinner at DOMA'
    assert "You're at 3 of 10" in real['three@example.com'][1] and '?ref=' in real['three@example.com'][1]
    assert 'Spin Guard' in real['zero@example.com'][1]
    assert admin.get('/api/admin/challenge-push', headers=ADMIN).json['pending'] == 0


def test_dreidel_spin_again_after_24_hours(client, admin, tmp_path, monkeypatch):
    dreidel_on(admin)
    monkeypatch.setattr(core, 'dreidel_draw', lambda: 'nun')
    first = dspin(client, 'daily@example.com').json
    assert first['already'] is False and first['result']['next_at']
    again = dspin(client, 'daily@example.com').json
    assert again['already'] is True and again['result']['token'] == first['result']['token']
    with sqlite3.connect(tmp_path / 'r.sqlite') as raw:  # a day passes
        raw.execute('UPDATE dreidel_spins SET created=created-86500, expires=expires-86500')
    monkeypatch.setattr(core, 'dreidel_draw', lambda: 'hei')
    nxt = dspin(client, 'DAILY@example.com').json
    assert nxt['already'] is False and nxt['result']['name'] == 'Hei' and nxt['result']['token'] != first['result']['token']
    assert dspin(client, 'daily@example.com').json['result']['token'] == nxt['result']['token']
    assert 'once every 24 hours per email' in json.dumps(client.get('/api/legal').json['docs']['rules'])


def test_dreidel_old_once_only_table_is_upgraded(tmp_path):
    db = tmp_path / 'old.sqlite'
    with sqlite3.connect(db) as raw:
        raw.execute('''CREATE TABLE dreidel_spins (
            token TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE COLLATE NOCASE, name TEXT NOT NULL, phone TEXT, letter TEXT NOT NULL,
            created REAL NOT NULL, expires REAL NOT NULL, ip TEXT, marketing_opt_in INTEGER NOT NULL DEFAULT 0,
            used_request_id TEXT, used_entry_id INTEGER, free_number INTEGER)''')
        raw.execute("INSERT INTO dreidel_spins(token,email,name,letter,created,expires) VALUES('t1','a@example.com','A','nun',1,2)")
    core.init_db(str(db))
    core.init_db(str(db))
    with sqlite3.connect(db) as raw:
        assert 'UNIQUE' not in raw.execute("SELECT sql FROM sqlite_master WHERE name='dreidel_spins'").fetchone()[0]
        raw.execute("INSERT INTO dreidel_spins(token,email,name,letter,created,expires) VALUES('t2','a@example.com','A','hei',3,4)")
        assert raw.execute('SELECT COUNT(*) FROM dreidel_spins').fetchone()[0] == 2


# ───────── Call your number ─────────
def test_guess_ranges_and_result():
    assert core.guess_ranges(360) == [(1, 60), (61, 120), (121, 180), (181, 240), (241, 300), (301, 360)]
    camp = dict(guess_range_prize='R', guess_exact_prize='X')
    e = lambda n, r, x: dict(number=n, guess_range=r, guess_exact=x)
    class Row(dict):
        def keys(self): return super().keys()
    assert core.guess_result(camp, Row(e(318, 6, None)), 360)['won'] == 'range'
    assert core.guess_result(camp, Row(e(318, 6, 318)), 360)['prize'] == 'X'
    assert core.guess_result(camp, Row(e(318, 1, 317)), 360)['won'] == ''
    assert core.guess_result(camp, Row(e(318, None, None)), 360) is None
    assert core.parse_guess({'guess_range': 9, 'guess_exact': 'abc'}) == (None, None)


def test_guess_is_free_locked_in_and_reported(client, admin, monkeypatch):
    monkeypatch.setattr(appmod.secrets, 'choice', lambda seq: 318 if 318 in seq else seq[0])
    d = spin(client, email='off@example.com', guess_range=6).json  # off by default: nothing stored
    assert d['guess'] is None
    admin.put('/api/admin/campaign', json={'guess_enabled': True}, headers=ADMIN)
    camp = client.get('/api/campaign').json['campaign']
    assert camp['guess_enabled'] is True and 'Gourmet Glatt' in camp['guess_range_prize']
    assert '(d) Call your number' in json.dumps(client.get('/api/legal').json)
    monkeypatch.setattr(appmod.secrets, 'choice', lambda seq: 200 if 200 in seq else seq[0])
    d = spin(client, email='w@example.com', guess_range=4).json  # 181-240
    assert d['number'] == 200 and d['amount'] == 200 and d['guess']['won'] == 'range' and d['guess']['prize'] == '$25 Gourmet Glatt gift card'
    monkeypatch.setattr(appmod.secrets, 'choice', lambda seq: 77 if 77 in seq else seq[0])
    d = spin(client, email='x@example.com', guess_range=1, guess_exact=77).json
    assert d['guess']['won'] == 'exact' and d['guess']['prize'].startswith('$250')
    monkeypatch.setattr(appmod.secrets, 'choice', lambda seq: 5 if 5 in seq else seq[0])
    d = spin(client, email='l@example.com', guess_range=6, guess_exact=999).json  # exact beyond the pool is ignored
    assert d['guess'] == dict(range=[301, 360], exact=None, number=5, won='', prize='')
    w = admin.get('/api/admin/guess-winners').json
    assert w['calls'] == 3 and sorted(x['number'] for x in w['winners']) == [77, 200]
    eid = [x for x in w['winners'] if x['number'] == 200][0]['entry_id']
    assert admin.post('/api/admin/guess-given', json={'entry_id': eid, 'given': True}, headers=ADMIN).status_code == 200
    assert [x for x in admin.get('/api/admin/guess-winners').json['winners'] if x['number'] == 200][0]['given_at']
    mails = admin.get('/api/admin/emails').json['emails']
    body = admin.get(f"/api/admin/emails/{[m for m in mails if m['number'] == 200][0]['id']}").json
    assert 'You won a $25 Gourmet Glatt gift card' in json.dumps(body)


def test_blast_email_carries_call_your_number(client, admin, tmp_path):
    admin.put('/api/admin/campaign', json={'guess_enabled': True}, headers=ADMIN)
    assert client.get('/api/status').json['guess_active'] is True
    spin(client, email='b@example.com')
    c = core.connect(str(tmp_path / 'r.sqlite'))
    core.send_blast_email(c, core.get_campaign(c), 'New', 'Hi', 'b@example.com', 'Test Person', '', core.blast_id('New', 'Hi'))
    m = c.execute("SELECT body_text, body_html FROM emails WHERE subject='New'").fetchone()
    assert 'CALL YOUR NUMBER' in m[0] and '$250 Gourmet Glatt gift card' in m[1] and '181&ndash;240' in m[1] and 'Spin Guard' in m[1]


def test_guess_stop_switches_it_off_and_keeps_old_calls(client, admin, make, tmp_path, monkeypatch):
    admin.put('/api/admin/campaign', json={'guess_enabled': True}, headers=ADMIN)
    monkeypatch.setattr(appmod.secrets, 'choice', lambda seq: 200 if 200 in seq else seq[0])
    assert spin(client, email='w@example.com', guess_range=4).json['guess']['won'] == 'range'
    monkeypatch.setattr(core, 'GUESS_STOP', True)
    c2 = make(tmp_path / 'r.sqlite').test_client()  # restart on the same database
    assert c2.get('/api/status').json['guess_active'] is False
    assert c2.get('/api/campaign').json['campaign']['guess_enabled'] is False
    rules = json.dumps(c2.get('/api/legal').json)
    assert '(d) Call your number' in rules and 'Call your number ended on' in rules
    monkeypatch.setattr(appmod.secrets, 'choice', lambda seq: 77 if 77 in seq else seq[0])
    assert spin(c2, email='n@example.com', guess_exact=77).json['guess'] is None  # new calls ignored
    a2 = make(tmp_path / 'r.sqlite').test_client()
    a2.post('/api/admin/login', json={'username': 'admin', 'password': 'local-demo-only'})
    assert a2.put('/api/admin/campaign', json={'guess_enabled': True}, headers=ADMIN).status_code == 200
    assert make(tmp_path / 'r.sqlite').test_client().get('/api/status').json['guess_active'] is True  # runs once only
    w = a2.get('/api/admin/guess-winners').json
    assert [x['number'] for x in w['winners']] == [200]


def test_price_cap_charges_at_most_the_cap(client, admin, monkeypatch):
    admin.put('/api/admin/campaign', json={'price_cap': 180}, headers=ADMIN)
    s = client.get('/api/status').json
    assert s['max_price'] == 180 and s['price_cap'] == 180 and s['max_gross'] == sum(range(1, 181)) + 180 * 180
    rules = json.dumps(client.get('/api/legal').json)
    assert 'any entry number above 180 donates $180' in rules and 'Fixed-price option' not in rules
    monkeypatch.setattr(appmod.secrets, 'choice', lambda seq: 300 if 300 in seq else seq[0])
    d = spin(client, email='hi@example.com').json
    assert d['number'] == 300 and d['amount'] == 180 and d['capped'] is True and d['blitz'] is False
    assert d['full_number_amount'] == '$180'
    monkeypatch.setattr(appmod.secrets, 'choice', lambda seq: 90 if 90 in seq else seq[0])
    d = spin(client, email='lo@example.com').json
    assert d['amount'] == 90 and d['capped'] is False


def test_price_cap_halves_the_capped_amount(client, admin, monkeypatch):
    admin.put('/api/admin/campaign', json={'price_cap': 180, 'half_start': '2026-01-01T00:00'}, headers=ADMIN)
    monkeypatch.setattr(appmod.secrets, 'choice', lambda seq: 350 if 350 in seq else seq[0])
    d = spin(client, email='h@example.com').json
    assert d['amount'] == 180 and d['half_offer']
    monkeypatch.setattr(appmod.secrets, 'choice', lambda seq: 340 if 340 in seq else seq[0])
    d2 = spin(client, email='h@example.com', package='half', half_offer=d['half_offer']['token']).json
    assert d2['number'] == 340 and d2['amount'] == 90 and d2['full_number_amount'] == '$180', d2


def test_referral_free_entry_every_two_tickets(client, admin):
    admin.put('/api/admin/campaign', json={'referral_free_every': 2}, headers=ADMIN)
    code = client.post('/api/ambassadors', json={'name': 'Sarah Cohen', 'email': 'sarah@example.com'}).json['code']
    assert 'For every 2 paid online entries' in json.dumps(client.get('/api/legal').json)
    spin(client, email='sarah@example.com', ref=code)  # her own ticket doesn't count
    spin(client, email='a@example.com', ref=code)
    free = lambda: [e for e in admin.get('/api/admin').json['entries'] if e['package'] == 'referral']
    assert free() == []
    assert '1 more ticket' in client.get(f'/api/ambassadors/{code}').json['free_progress']
    spin(client, email='b@example.com', ref=code)
    f = free()
    assert len(f) == 1 and f[0]['email'] == 'sarah@example.com' and f[0]['status'] == 'free'
    spin(client, email='c@example.com', ref=code)
    assert len(free()) == 1
    spin(client, email='d@example.com', ref=code)
    assert len(free()) == 2
    assert "earned 2 free entries" in client.get(f'/api/ambassadors/{code}').json['free_progress']
    mails = admin.get('/api/admin/emails').json['emails']
    assert any('sarah@example.com' == m.get('to') or 'sarah' in json.dumps(m) for m in mails)


def test_cap_launch_switches_on_once(client, admin, make, tmp_path, monkeypatch):
    spin(client, email='x@example.com')
    monkeypatch.setattr(core, 'CAP_LAUNCH', True)
    c2 = make(tmp_path / 'r.sqlite').test_client()
    camp = c2.get('/api/campaign').json['campaign']
    assert camp['price_cap'] == 180 and camp['magen_fee'] == 0 and camp['referral_free_every'] == 2
    assert 'entries made before' in json.dumps(c2.get('/api/legal').json)
    a2 = make(tmp_path / 'r.sqlite').test_client()
    a2.post('/api/admin/login', json={'username': 'admin', 'password': 'local-demo-only'})
    a2.put('/api/admin/campaign', json={'price_cap': 0}, headers=ADMIN)
    assert make(tmp_path / 'r.sqlite').test_client().get('/api/campaign').json['campaign']['price_cap'] == 0  # runs once only


def test_contacts_carry_personal_share_link(client, admin):
    spin(client, email='p@example.com')
    rows = admin.get('/api/admin/contacts').json['contacts']
    assert rows and '?ref=' in rows[0]['link']


def test_text_everyone_through_twilio(client, admin, monkeypatch):
    spin(client, email='a@example.com', name='Avi Katz', phone='(718) 555-0101')
    spin(client, email='b@example.com', name='Bina Roth', phone='(718) 555-0102')
    msg = {'message': 'Hi {first}! *Share* your link: {link}'}
    d = admin.post('/api/admin/sms/preview', json=msg, headers=ADMIN).json
    assert d['configured'] is False and d['pending'] == 2 and 'Reply STOP to opt out.' in d['sample'] and '?ref=' in d['sample']
    assert admin.post('/api/admin/sms', json=dict(msg, confirm='SEND'), headers=ADMIN).status_code == 409  # not set up
    for k, v in (('TWILIO_ACCOUNT_SID', 'AC1'), ('TWILIO_AUTH_TOKEN', 't'), ('TWILIO_FROM', '+18885550000')):
        monkeypatch.setenv(k, v)
    sent = []
    monkeypatch.setattr(core, 'sms_send', lambda to, body: (sent.append((to, body)) or (to != '+17185550102', 'SM1', None if to != '+17185550102' else '21610: unsubscribed')))
    t = admin.post('/api/admin/sms/preview', json=dict(msg, test_to='718-555-0199'), headers=ADMIN).json
    assert t['test_status'] == 'sent' and sent[-1][0] == '+17185550199' and sent[-1][1].startswith('[TEST] Hi Test!')
    assert admin.post('/api/admin/sms', json=dict(msg, confirm='SEND'), headers=ADMIN).json['total'] == 2
    for _ in range(50):
        d = admin.post('/api/admin/sms/preview', json=msg, headers=ADMIN).json
        if not d['running']:
            break
        time.sleep(0.1)
    assert d['sent'] == 1 and d['failed'] == 1 and d['pending'] == 1 and '21610' in d['errors'][0]
    bodies = {to: b for to, b in sent}
    assert bodies['+17185550101'].startswith('Hi Avi! Share your link: http') and bodies['+17185550101'].endswith('Reply STOP to opt out.')


def test_unsubscribe_stops_bulk_messages(client, admin, tmp_path, monkeypatch):
    monkeypatch.setattr(core, 'SITE_URL', 'https://spin.example.com')
    spin(client, email='Stay@example.com', phone='(718) 555-0111')
    spin(client, email='Leave@example.com', phone='(718) 555-0112')
    msg = {'subject': 'Hello all', 'message': 'A message for everyone here.'}
    assert admin.post('/api/admin/blast/preview', json=msg, headers=ADMIN).json['pending'] == 2
    c = core.connect(str(tmp_path / 'r.sqlite'))
    core.send_blast_email(c, core.get_campaign(c), 'Hi', 'A message for everyone.', 'leave@example.com', 'Leave Me', '')
    c.commit()
    body = c.execute("SELECT body_text FROM emails WHERE subject='Hi'").fetchone()[0]
    url = body.split('Unsubscribe: ')[1].strip()
    path = url.replace('https://spin.example.com', '')
    assert 'Unsubscribe?' in client.get(path).get_data(as_text=True)  # opening the link alone changes nothing
    assert admin.post('/api/admin/blast/preview', json=msg, headers=ADMIN).json['pending'] == 2
    assert client.get(path.replace('&t=', '&t=x')).status_code == 400
    q = dict(x.split('=') for x in path.split('?')[1].split('&'))
    r = client.post('/unsubscribe', data={'e': 'leave@example.com', 't': q['t']})
    assert "unsubscribed" in r.get_data(as_text=True)
    assert admin.post('/api/admin/blast/preview', json=msg, headers=ADMIN).json['pending'] == 1
    assert [p['email'] for p in admin.get('/api/admin/contacts').json['contacts']] == ['stay@example.com'.capitalize()]
    assert admin.post('/api/admin/sms/preview', json={'message': 'Hello {first} here'}, headers=ADMIN).json['pending'] == 1
    d = admin.post('/api/admin/unsubscribed', json={'email': 'STAY@example.com'}, headers=ADMIN).json
    assert {p['email'] for p in d['people']} == {'leave@example.com', 'stay@example.com'}
    assert admin.post('/api/admin/blast/preview', json=msg, headers=ADMIN).json['pending'] == 0
    admin.post('/api/admin/unsubscribed', json={'remove': 'stay@example.com'}, headers=ADMIN)
    assert admin.post('/api/admin/blast/preview', json=msg, headers=ADMIN).json['pending'] == 1


def test_requested_unsubscribe_added_once(client, make, tmp_path):
    spin(client, email='ibegazed@aol.com')
    c2 = make(tmp_path / 'r.sqlite').test_client()
    c = core.connect(str(tmp_path / 'r.sqlite'))
    assert 'ibegazed@aol.com' in core.unsubscribed(c)


def test_second_card_alert_at_double_goal(client, admin):
    admin.put('/api/admin/campaign', json={'notify_emails': 'team@example.com', 'referral_threshold': 2}, headers=ADMIN)
    code = client.post('/api/ambassadors', json={'name': 'Pan Zak', 'email': 'pz@example.com'}).json['code']
    subjects = lambda: [m['subject'] for m in admin.get('/api/admin/emails').json['emails']]
    import time as _t
    for i in range(2):
        spin(client, email=f'f{i}@example.com', ref=code)
    _t.sleep(0.5)
    assert sum('reached 2 tickets' in s for s in subjects()) == 1 and not any('SECOND' in s for s in subjects())
    for i in range(2, 4):
        spin(client, email=f'f{i}@example.com', ref=code)
    _t.sleep(0.5)
    assert sum('SECOND card due' in s for s in subjects()) == 1
    spin(client, email='f9@example.com', ref=code); _t.sleep(0.5)
    assert sum('SECOND card due' in s for s in subjects()) == 1  # only once
    spin(client, email='f10@example.com', ref=code); _t.sleep(0.5)
    assert sum('THIRD card due' in s for s in subjects()) == 1 and len([s for s in subjects() if 'card due' in s or 'reward due' in s]) == 3


def test_stripe_hold_is_capped_price(stripe_app):
    a, fake = stripe_app
    c = a.test_client()
    adm = a.test_client()
    adm.post('/api/admin/login', json={'username': 'admin', 'password': 'local-demo-only'})
    adm.put('/api/admin/campaign', json={'price_cap': 180}, headers=ADMIN)
    rid = str(uuid.uuid4())
    r = c.post('/api/payment-intent', json={'email': 'cap@example.com', 'request_id': rid})
    assert r.status_code == 200 and r.json['amount'] == 18000
    pid = r.json['payment_intent']
    assert fake.calls[-1][2]['amount'] == 18000  # Stripe holds $180, not $360
    fake.browser_confirms(pid)
    d = spin(c, rid=rid, email='cap@example.com', payment_intent=pid).json
    assert d['payment_status'] == 'paid'
    cap = [x for x in fake.calls if x[1].endswith('/capture')]
    assert cap[-1][2]['amount_to_capture'] == min(d['number'], 180) * 100


def test_guard_launch_removes_cap_and_sets_36_up_to_180(client, make, tmp_path, monkeypatch):
    spin(client, email='x@example.com')
    monkeypatch.setattr(core, 'CAP_LAUNCH', True)
    monkeypatch.setattr(core, 'GUARD_LAUNCH', True)
    c2 = make(tmp_path / 'r.sqlite').test_client()
    camp = c2.get('/api/campaign').json['campaign']
    assert camp['price_cap'] == 0 and camp['magen_fee'] == 36 and camp['magen_cap'] == 180
    assert c2.get('/api/status').json['max_price'] == 360
    assert core.magen_amount(camp, 300, 100) == 21600 and core.magen_amount(camp, 20, 100) == 5600
    for _ in range(8):
        d = spin(c2, email='g@example.com', package='magen').json
        assert d['amount'] == min(d['number'], 180) + 36


def test_ambassador_notice_shares_buyer_contact(monkeypatch):
    import raffle_core as core
    monkeypatch.setattr(core, 'ambassador_stats', lambda c, a: (2, 0))
    monkeypatch.setattr(core, 'referral_progress', lambda c, camp, a: '')
    monkeypatch.setattr(core, 'SITE_URL', 'https://spin.example.org')
    amb = {'name': 'Sarah Cohen', 'email': 'sarah@example.com', 'code': 'sarah-1'}
    rows = [{'name': 'Dovid Levi', 'email': 'dovid@example.com', 'phone': '(516) 555-0123', 'amount_cents': 3600}]
    camp = {'title': 'The Golden Spin', 'org_name': 'Yismach Moshe'}
    to, subject, text, body = core.ambassador_notice(None, amb, rows, camp)
    assert to == ['sarah@example.com'] and 'Dovid Levi' in subject
    assert 'Email: dovid@example.com' in text and 'Phone: (516) 555-0123' in text
    assert 'mailto:dovid@example.com' in body and 'sms:5165550123' in body and 'wa.me/15165550123' in body
    rows[0]['phone'] = ''
    body = core.ambassador_notice(None, amb, rows, camp)[3]
    assert 'sms:' not in body and 'mailto:dovid@example.com' in body


def test_buy_two_get_four_free_limited_to_first_six(client, admin):
    from datetime import datetime, timedelta
    now = datetime.now(core.TZ)
    admin.put('/api/admin/campaign', json={'promo_buy': 2, 'promo_get': 4, 'promo_free_cap': 6,
                                           'promo_start': (now - timedelta(minutes=5)).strftime('%Y-%m-%dT%H:%M'),
                                           'promo_end': (now + timedelta(minutes=55)).strftime('%Y-%m-%dT%H:%M')}, headers=ADMIN)
    camp = client.get('/api/campaign').json['campaign']
    assert camp['promo_get'] == 4 and camp['promo_free_cap'] == 6 and camp['promo_free_left'] == 6
    rules = json.dumps(client.get('/api/legal').json)
    assert 'Bonus-entry promotion' in rules and 'first 6' in rules
    r1 = spin(client, email='a@example.com').json
    assert r1['bonus'] == [] and r1['promo'] == {'active': True, 'buy': 2, 'get': 4, 'one_more': True}
    r2 = spin(client, email='a@example.com').json
    assert len(r2['bonus']) == 4 and len(set(r2['bonus']) | {r1['number'], r2['number']}) == 6
    assert client.get('/api/status').json['promo_free_left'] == 2
    spin(client, email='b@example.com'); r = spin(client, email='b@example.com').json
    assert len(r['bonus']) == 2  # only 2 of the 6 free entries were left
    assert client.get('/api/status').json['promo_free_left'] == 0
    spin(client, email='c@example.com'); assert spin(client, email='c@example.com').json['bonus'] == []
    entries = admin.get('/api/admin').json['entries']
    assert sum(e['package'] == 'bonus' for e in entries) == 6
    assert any(e['package_label'] == 'Bonus: free entry (Buy 2, get 4 free)' for e in entries if e['package'] == 'bonus')


def test_no_half_price_offer_during_multi_free_promo():
    from datetime import datetime, timedelta
    now = datetime.now(core.TZ)
    camp = {'half_start': (now - timedelta(days=1)).strftime('%Y-%m-%dT%H:%M'), 'half_end': '', 'promo_buy': 2, 'promo_get': 3,
            'promo_start': (now - timedelta(minutes=5)).strftime('%Y-%m-%dT%H:%M'), 'promo_end': (now + timedelta(minutes=30)).strftime('%Y-%m-%dT%H:%M')}
    assert core.half_active(camp) is False
    assert core.half_active({**camp, 'promo_get': 1}) is True
    assert core.half_active({**camp, 'promo_end': (now - timedelta(minutes=1)).strftime('%Y-%m-%dT%H:%M')}) is True


def test_guard_off_switch(client, make, tmp_path, monkeypatch):
    spin(client, email='x@example.com')
    monkeypatch.setattr(core, 'GUARD_LAUNCH', True)
    monkeypatch.setattr(core, 'GUARD_OFF', True)
    c2 = make(tmp_path / 'r.sqlite').test_client()
    camp = c2.get('/api/campaign').json['campaign']
    assert camp['magen_fee'] == 0 and camp['price_cap'] == 0
    assert spin(c2, email='g@example.com', package='magen').status_code != 200 or spin(c2, email='h@example.com', package='magen').json.get('package') != 'magen'
    assert 'Spin Guard' not in json.dumps(c2.get('/api/legal').json)


def test_buy_one_get_three_one_hour_from_deploy(client, make, tmp_path, monkeypatch):
    spin(client, email='x@example.com')
    monkeypatch.setattr(core, 'PROMO5', True)
    c2 = make(tmp_path / 'r.sqlite').test_client()
    camp = c2.get('/api/campaign').json['campaign']
    assert camp['promo_buy'] == 1 and camp['promo_get'] == 5 and camp['promo_free_cap'] == 0 and camp['promo_free_left'] is None
    from datetime import datetime
    s, e = (datetime.fromisoformat(camp[k]) for k in ('promo_start', 'promo_end'))
    assert (e - s).total_seconds() == 3600
    r = spin(c2, email='y@example.com').json
    assert len(r['bonus']) == 5 and r['promo']['buy'] == 1 and r['promo']['get'] == 5
    assert c2.get('/api/status').json['promo_free_left'] is None
    c3 = make(tmp_path / 'r.sqlite').test_client()  # a restart doesn't restart the hour
    assert c3.get('/api/campaign').json['campaign']['promo_start'] == camp['promo_start']


def test_makeup_bonus_once(client, tmp_path):
    r = spin(client, email='j@example.com').json
    c = core.connect(str(tmp_path / 'r.sqlite'))
    camp = core.get_campaign(c)
    ids = core.makeup_bonus(c, camp, (r['number'], 999))
    c.commit()
    assert len(ids) == 5
    rows = c.execute("SELECT number, status, package, amount_cents FROM entries WHERE id IN (%s)" % ','.join('?' * 5), ids).fetchall()
    assert all(x['status'] == 'free' and x['package'] == 'bonus' and x['amount_cents'] == 0 for x in rows)
    assert len({x['number'] for x in rows} | {r['number']}) == 6
    assert core.makeup_bonus(c, camp, (r['number'],)) == []  # only once


def test_live_drawing_page(client):
    r = client.get('/live')
    assert r.status_code == 200 and b'LIVE DRAWING' in r.data and b'/api/drawing' in r.data


def test_cash_option_switch(client, make, tmp_path, monkeypatch):
    rules = json.dumps(client.get('/api/legal').json)
    assert 'cannot be redeemed for cash' in rules and 'Cash option' not in rules
    spin(client, email='x@example.com')
    monkeypatch.setattr(core, 'CASH_OPTION', True)
    c2 = make(tmp_path / 'r.sqlite').test_client()
    camp = c2.get('/api/campaign').json['campaign']
    assert camp['prize_cash_option'] == '$3,600' and camp['prize_arv'] == '$4,500'
    assert camp['prize_items'][-1].startswith('Or $3,600 in cash')
    rules = json.dumps(c2.get('/api/legal').json)
    assert 'may choose to receive $3,600 in cash' in rules and 'cannot be redeemed for cash' not in rules
