"""Core raffle logic: storage, campaign config, sandbox payments, email, drawing, audit log.

Payments: simulated, Stripe TEST mode, or Stripe LIVE mode. Live needs live keys AND RAFFLE_LIVE_PAYMENTS=1.
"""
import base64, copy, hashlib, hmac, html, json, os, re, secrets, smtplib, sqlite3, time, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from zoneinfo import ZoneInfo

SITE_URL = os.environ.get('RAFFLE_SITE_URL', '').strip().rstrip('/')  # public address for links in emails; app fills it from the first request if unset
PAYMENT_MODE = 'sandbox'  # set to 'live' by create_app when live Stripe payments are switched on
DEFAULT_MAX_TICKETS = 360
MAX_TICKETS_CEILING = 5000
TZ = ZoneInfo('America/New_York')

RESTAURANTS = [
    {"name": "Reserve Cut", "location": "Financial District, Manhattan",
     "description": "Glamorous, big-night steakhouse dining at The Setai on Wall Street."},
    {"name": "Barnea Bistro", "location": "Midtown East, Manhattan",
     "description": "An intimate, contemporary bistro: prime steaks, lamb and a quietly elegant room."},
    {"name": "REN", "location": "Brooklyn",
     "description": "Chef-driven, technique-forward cooking in a refined, upscale setting."},
    {"name": "Mike's Bistro", "location": "Midtown East, Manhattan",
     "description": "A Manhattan kosher fine-dining favorite with a polished, chef-driven menu."},
    {"name": "DOMA Land + Sea", "location": "Cedarhurst, Long Island",
     "description": "Modern American cooking from a wood-fired grill: prime cuts from the land, fish and sushi from the sea."},
    {"name": "The Loft Steakhouse", "location": "Brooklyn",
     "description": "A sophisticated steakhouse made for a classic, indulgent night out."},
    {"name": "Bison & Bourbon", "location": "Park Slope / Gowanus, Brooklyn",
     "description": "One of Brooklyn's grandest kosher steakhouses, with prime meats, a deep bourbon list and inventive cocktails."},
    {"name": "Tabernacle Steakhouse", "location": "Midtown, Manhattan",
     "description": "An upscale Midtown steakhouse with its own sushi program."},
    {"name": "Wall Street Grill", "location": "Financial District, Manhattan",
     "description": "Prime steaks and sushi downtown, with a rooftop garden for warm-weather evenings."},
    {"name": "Bordeaux", "location": "Midwood, Brooklyn",
     "description": "A modern take on the American steakhouse; diners rave about the beef Wellington."},
]

# Logos and photos taken from each restaurant's own website (see README).
RESTAURANT_SLUGS = ["reserve-cut", "barnea-bistro", "ren", "mikes-bistro", "doma", "the-loft", "bison-bourbon",
                    "tabernacle", "wall-street-grill", "bordeaux"]

DEFAULT_CAMPAIGN = {
    "org_name": "K'hal Yismach Moshe",
    "presents": "K'hal Yismach Moshe presents",
    "title": "The Golden Spin",
    "subtitle": "The Ultimate Kosher Foodie Experience",
    "headline": "A Year of Fine Dining. On Us.",
    "intro": "One winner gets $300 to spend at each of 10 of New York's most celebrated kosher restaurants, plus a $150 Uber ride for every night out.",
    "tagline": "Dinner is on us. Your ride is on us. Just bring your appetite.",
    "prize_title": "The Grand Prize",
    "prize_description": "One lucky winner receives $300 to spend at each of these 10 restaurants: $3,000 in fine dining.",
    "dining_each": "$300",  # amount at each restaurant; shown in the hero badge and on every restaurant card
    "prize_items": ["$300 at each of 10 premier kosher restaurants ($3,000 in dining).", "A $150 Uber gift card for each restaurant night ($1,500 in rides).", "Total prize value: $4,500."],
    "prize_image": "",
    "reveal_image": "/assets/img/reveal-rav.jpg", "reveal_caption": "",  # shown on the card that reveals the donor's number
    "hero_images": [f"/assets/img/hero-{i}.jpg" for i in (1, 6, 2, 7, 5)],
    "hero_source": "restaurants",
    # Share-and-earn links: every participant (or anyone who signs up) gets a personal link. Paid entries made by
    # other people through it count toward a thank-you reward. The donor's own odds are never affected.
    # Tracking only by default; a reward and its threshold appear publicly only once the shul fills them in.
    "referral_enabled": True, "referral_threshold": 10, "referral_reward": "", "referral_terms": "",
    # Background music, started only when a visitor taps the speaker button (browsers block autoplay with sound).
    # youtube: YouTube's own visible embedded player (allowed by YouTube); upload: an audio file the organization has rights to.
    "music_source": "youtube", "music_youtube": "tfPHaVhsaVU", "music_autostart": True,
    "music_title": "Yismach Moshe · DJ Farbreng ft. Moshe Storch & Sruly Green (TYH Nation)", "music_url": "",  # top slideshow: each restaurant's photo + logo, or the custom hero_images

    "restaurants": [dict(r, logo=f"/assets/logos/{RESTAURANT_SLUGS[i]}.png",
                         photo=f"/assets/img/r-{RESTAURANT_SLUGS[i]}.jpg")
                    for i, r in enumerate(RESTAURANTS)],
    "transport": {
        "enabled": True,
        "title": "Your ride is on us.",
        "amount": "$1,500",
        "amount_label": "in Uber gift cards",
        "detail": "The winner receives a $150 Uber gift card for each of the 10 date nights.",
        "brand": "Uber",
        "logo": "",
        "image": "/assets/img/avenue.jpg",
    },
    "unit_price_cents": 100,
    "winners": 1,
    "drawing_date": "",
    "start_at": "",
    "end_at": "",
    "sales_paused": False,
    # Buy 2 get 1 free: during this window (New York time) every 2 paid online entries earn a free bonus entry.
    "promo_start": "2026-12-01T09:30", "promo_end": "2026-12-02T10:00", "promo_buy": 2,  # buy N paid, get 1 free
    "promo_get": 1, "promo_free_cap": 0,  # free entries per N bought; most free entries the whole promotion gives out (0 = no limit)
    "guess_enabled": False,  # "Call your number": a free guess with every online spin (gift-card prizes)
    "guess_range_prize": "$25 Gourmet Glatt gift card", "guess_exact_prize": "$250 Gourmet Glatt gift card",
    "price_cap": 0,  # the most any spin costs, in dollars: numbers above it pay the cap (0 = off)
    "referral_free_every": 0,  # every N tickets bought through someone's link earns them a free entry (0 = off)
    "magen_fee": 54, "magen_cap": 150,  # Magen spin: pay $54 up front, your number never costs more than $150 (0 = off)
    # Half-price second spin: right after a full-price spin, a 90-second offer to spin again and pay half the number.
    # New York time; a blank end keeps it running until it is turned off.
    "half_start": "", "half_end": "",
    # Half-price blitz: every spin costs half its number during this window (New York time).
    "blitz_start": "", "blitz_end": "",
    # Chanukah dreidel: during this window anyone can spin a free dreidel once for a prize (see DREIDEL_PRIZES).
    "dreidel_start": "", "dreidel_end": "",
    "prizes_confirmed": True,
    "share_text": "The Golden Spin: win $300 at each of 10 of New York's best kosher restaurants, plus $1,500 in Uber rides. Enter from $1:",
    # ── legal & compliance (placeholders until verified; see legal.py) ──
    "org_legal_name": "Yismach Moshe of North Woodmere", "org_nonprofit_status": "a not-for-profit organization",
    "org_ein": "82-3156516", "org_address": "45 Centre St, Woodmere, NY 11598", "org_email": "yismachmosheow@gmail.com",
    "org_phone": "(347) 601-8741",
    "campaign_purpose": "Supporting the religious programs, growth and community activities of Yismach Moshe of North Woodmere.",
    "campaign_number": "YM-2026-01", "rules_version": "2026-1",
    "free_entry_enabled": True, "min_age": 18,
    "eligible_regions": "the 50 United States and the District of Columbia",
    "exclusions": ("Individuals directly responsible for administering the Giveaway or selecting the winner, and their immediate "
                   "family members (spouse, parents, children, siblings) and household members, are not eligible."),
    "entries_per_person": 0, "mailin_per_person": 1, "prize_arv": "$4,500 (preliminary)", "prize_cash_option": "",
    "prize_terms": ("Final gift card terms, including the issuer, expiration dates and any reservation requirements for each "
                    "restaurant, will be published on this page before the drawing."),
    "prize_source": ("The prize gift cards are purchased by the Sponsor or contributed by sponsors. The final source of each "
                     "gift card will be listed on this page before the drawing."),
    "drawing_method": "Conducted live on Zoom",
    "claim_days": 14, "governing_county": "Nassau",
    "privacy_retention": ("Entry, payment and consent records are kept for as long as required for the Sponsor's tax, audit and "
                          "fundraising record-keeping, and for at least three years after the drawing."),
    "winner_anonymous_allowed": True,
    "auth_language": ("I authorize {org} to charge my payment method the randomly assigned donation amount, not exceeding {max}. "
                      "I understand the donation amount will be determined randomly within the disclosed range of {min} to {max}."),
    "marketing_consent_text": "Keep me informed about future {org} events and fundraisers (optional).",
    "official_rules": "", "free_entry_instructions": "", "privacy_policy": "", "terms_text": "", "winner_info": "",
    "legal_approval_status": "not_started", "processor_approval_status": "not_started",
    "progress_min": 50,  # show the "entries claimed" bar once this many are claimed
    "notify_emails": "",  # staff who get an email for every new entry (comma-separated), set in the admin
    "email_subject": "Your {campaign} entry: #{number}",
    "email_body": ("Dear {name},\n\nThank you for supporting {org}. Your spin landed on number {number}.\n\n"
                   "Entry: #{number}\nDonation: {amount}\nConfirmation: {confirmation}\nDrawing date: {drawing_date}\n\n"
                   "Good luck. We hope to see you at the table!\n\n{org}"),
}

PUBLIC_CAMPAIGN_KEYS = ["org_name", "presents", "title", "subtitle", "headline", "intro", "tagline", "prize_title",
                        "prize_description", "dining_each", "prize_items", "progress_min", "prize_image", "reveal_image", "reveal_caption", "hero_images", "hero_source", "referral_enabled", "referral_threshold", "referral_reward", "referral_terms", "music_source", "music_autostart", "music_youtube", "music_title", "music_url", "restaurants", "transport", "winners", "drawing_date",
                        "start_at", "end_at", "promo_start", "promo_end", "promo_buy", "promo_get", "promo_free_cap", "guess_enabled", "guess_range_prize", "guess_exact_prize", "price_cap", "referral_free_every", "magen_fee", "magen_cap", "half_start", "half_end", "blitz_start", "blitz_end", "dreidel_start", "dreidel_end", "prizes_confirmed", "share_text",
                        "org_legal_name", "org_nonprofit_status", "org_ein", "org_address", "org_email", "org_phone",
                        "campaign_purpose", "campaign_number", "rules_version", "free_entry_enabled", "min_age",
                        "eligible_regions", "entries_per_person", "mailin_per_person", "prize_arv", "prize_cash_option", "winner_info", "drawing_method"]

APPROVAL_STATES = ('not_started', 'in_review', 'approved')
LEGAL_TEXT_KEYS = ['org_legal_name', 'org_nonprofit_status', 'org_ein', 'org_address', 'org_email', 'org_phone',
                   'campaign_purpose', 'campaign_number', 'rules_version', 'eligible_regions', 'exclusions', 'prize_arv', 'prize_cash_option',
                   'prize_terms', 'prize_source', 'drawing_method', 'governing_county', 'auth_language',
                   'marketing_consent_text', 'privacy_retention', 'official_rules', 'free_entry_instructions', 'privacy_policy', 'terms_text',
                   'winner_info']
LONG_TEXT_KEYS = {'official_rules', 'free_entry_instructions', 'privacy_policy', 'terms_text'}


def now_iso():
    return datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')


def money(cents):
    return f"${cents / 100:,.2f}".replace('.00', '')


def capped(campaign, n):
    """The number a spin is priced at: the drawn number, or the price cap when the number is above it."""
    cap = int(campaign.get('price_cap') or 0)
    return min(n, cap) if cap > 0 else n


def max_gross_cents(n, unit_cents):
    return unit_cents * n * (n + 1) // 2


# ───────────────────────────── database ─────────────────────────────

ENTRIES_V3 = '''CREATE TABLE entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    number INTEGER NOT NULL CHECK(number >= 1),
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    phone TEXT NOT NULL DEFAULT '',
    request_id TEXT UNIQUE NOT NULL,
    amount_cents INTEGER NOT NULL CHECK(amount_cents >= 0),
    status TEXT NOT NULL CHECK(status IN ('pending_capture','paid','capture_failed','refunded','released','free','disqualified')),
    payment_mode TEXT NOT NULL DEFAULT 'sandbox' CHECK(payment_mode IN ('sandbox','live')),
    authorization_id TEXT,
    capture_id TEXT,
    refund_id TEXT,
    created TEXT DEFAULT CURRENT_TIMESTAMP,
    updated TEXT DEFAULT CURRENT_TIMESTAMP,
    method TEXT NOT NULL DEFAULT 'donation' CHECK(method IN ('donation','free')),
    street TEXT, city TEXT, state TEXT, zip TEXT, country TEXT,
    consent_at TEXT, consent_text TEXT, rules_version TEXT, campaign_number TEXT,
    marketing_opt_in INTEGER NOT NULL DEFAULT 0,
    received_at TEXT, notes TEXT, ref_code TEXT)'''
ENTRIES_V3_COLS = ['id', 'number', 'name', 'email', 'phone', 'request_id', 'amount_cents', 'status', 'payment_mode',
                   'authorization_id', 'capture_id', 'refund_id', 'created', 'updated']

SCHEMA = [
    'CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)',
    '''CREATE TABLE IF NOT EXISTS ambassadors (
        id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT UNIQUE NOT NULL, name TEXT NOT NULL, email TEXT NOT NULL,
        phone TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT 'self', reward_status TEXT NOT NULL DEFAULT 'none',
        fulfilled_at TEXT, notes TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP)''',
    'CREATE UNIQUE INDEX IF NOT EXISTS ambassadors_email ON ambassadors(lower(email))',
    '''CREATE TABLE IF NOT EXISTS unsubscribed (
        email TEXT PRIMARY KEY, source TEXT NOT NULL DEFAULT 'admin', created TEXT DEFAULT CURRENT_TIMESTAMP)''',
    '''CREATE TABLE IF NOT EXISTS texts (
        id INTEGER PRIMARY KEY AUTOINCREMENT, phone TEXT NOT NULL, body TEXT NOT NULL, status TEXT NOT NULL,
        provider_ref TEXT, error TEXT, blast TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP)''',
    '''CREATE TABLE IF NOT EXISTS transactions (
        id INTEGER PRIMARY KEY AUTOINCREMENT, entry_id INTEGER, request_id TEXT, kind TEXT NOT NULL,
        amount_cents INTEGER NOT NULL, status TEXT NOT NULL, provider_ref TEXT, message TEXT,
        created TEXT DEFAULT CURRENT_TIMESTAMP)''',
    '''CREATE TABLE IF NOT EXISTS emails (
        id INTEGER PRIMARY KEY AUTOINCREMENT, entry_id INTEGER, to_addr TEXT NOT NULL, subject TEXT NOT NULL,
        body_text TEXT NOT NULL, body_html TEXT NOT NULL, status TEXT NOT NULL, error TEXT,
        created TEXT DEFAULT CURRENT_TIMESTAMP, sent_at TEXT)''',
    '''CREATE TABLE IF NOT EXISTS activity (
        id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL, action TEXT NOT NULL, detail TEXT,
        created TEXT DEFAULT CURRENT_TIMESTAMP)''',
    '''CREATE TABLE IF NOT EXISTS half_offers (
        token TEXT PRIMARY KEY, entry_id INTEGER NOT NULL, email TEXT NOT NULL, created REAL NOT NULL,
        claimed_at REAL, used_request_id TEXT, customer TEXT, payment_method TEXT, card TEXT)''',
    '''CREATE TABLE IF NOT EXISTS dreidel_spins (
        token TEXT PRIMARY KEY, email TEXT NOT NULL COLLATE NOCASE, name TEXT NOT NULL, phone TEXT, letter TEXT NOT NULL,
        created REAL NOT NULL, expires REAL NOT NULL, ip TEXT, marketing_opt_in INTEGER NOT NULL DEFAULT 0,
        used_request_id TEXT, used_entry_id INTEGER, free_number INTEGER)''',
    '''CREATE TABLE IF NOT EXISTS drawings (
        id INTEGER PRIMARY KEY AUTOINCREMENT, commitment TEXT NOT NULL, seed TEXT NOT NULL, committed_at TEXT NOT NULL,
        public_entropy TEXT, drawn_at TEXT, eligible TEXT, eligible_hash TEXT, winners TEXT, algorithm TEXT)''',
]


def connect(path):
    c = sqlite3.connect(path, timeout=15)
    c.row_factory = sqlite3.Row
    return c


def init_db(path):
    with connect(path) as c:
        for s in SCHEMA:
            c.execute(s)
        # dreidel: one spin every 24 hours per email (was once ever): drop the old UNIQUE on email, keep every spin
        old = c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='dreidel_spins'").fetchone()
        if old and 'UNIQUE' in old[0]:
            c.execute('ALTER TABLE dreidel_spins RENAME TO dreidel_spins_once')
            c.execute(next(s for s in SCHEMA if 'dreidel_spins' in s))
            c.execute('INSERT INTO dreidel_spins SELECT * FROM dreidel_spins_once')
            c.execute('DROP TABLE dreidel_spins_once')
        c.execute('CREATE INDEX IF NOT EXISTS dreidel_spins_email ON dreidel_spins(email COLLATE NOCASE, created)')
        c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('max_tickets',?)", (str(DEFAULT_MAX_TICKETS),))
        c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('campaign',?)", (json.dumps(DEFAULT_CAMPAIGN),))
        # 2026-12-01 18:30: organizer approved a 3-hour half-price blitz, once (admin can change or clear it afterwards)
        has_entries = c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='entries'").fetchone() and \
            c.execute("SELECT 1 FROM entries LIMIT 1").fetchone()
        if has_entries and not c.execute("SELECT 1 FROM settings WHERE key='blitz_20261201_approved'").fetchone():
            row = c.execute("SELECT value FROM settings WHERE key='campaign'").fetchone()
            camp = json.loads(row[0]) if row else {}
            camp.update(blitz_start='2026-12-01T18:30', blitz_end='2026-12-01T21:45')
            c.execute("UPDATE settings SET value=? WHERE key='campaign'", (json.dumps(camp),))
            c.execute("INSERT INTO settings(key,value) VALUES('blitz_20261201_approved','1')")
        if has_entries and not c.execute("SELECT 1 FROM settings WHERE key='blitz_20261201_end22'").fetchone():
            row = c.execute("SELECT value FROM settings WHERE key='campaign'").fetchone()
            camp = json.loads(row[0]) if row else {}
            if camp.get('blitz_end') == '2026-12-01T21:45':  # organizer: say "3 hours", run it until 10 PM
                camp['blitz_end'] = '2026-12-01T22:00'
                c.execute("UPDATE settings SET value=? WHERE key='campaign'", (json.dumps(camp),))
            c.execute("INSERT INTO settings(key,value) VALUES('blitz_20261201_end22','1')")
        if has_entries and not c.execute("SELECT 1 FROM settings WHERE key='blitz_20261201_restore'").fetchone():
            row = c.execute("SELECT value FROM settings WHERE key='campaign'").fetchone()
            camp = json.loads(row[0]) if row else {}
            camp.update(blitz_start='2026-12-01T18:30', blitz_end='2026-12-01T22:00')  # approved blitz: until 10 PM
            c.execute("UPDATE settings SET value=? WHERE key='campaign'", (json.dumps(camp),))
            c.execute("INSERT INTO settings(key,value) VALUES('blitz_20261201_restore','1')")
        if BOGO_END and has_entries and not c.execute("SELECT 1 FROM settings WHERE key='bogo_20261202'").fetchone():
            row = c.execute("SELECT value FROM settings WHERE key='campaign'").fetchone()
            camp = json.loads(row[0]) if row else {}
            start = datetime.now(TZ).strftime('%Y-%m-%dT%H:%M')
            if start < BOGO_END:  # approved: buy 1 get 1 from this deploy until 7 PM
                camp.update(promo_buy=1, promo_start=start, promo_end=BOGO_END)
                c.execute("UPDATE settings SET value=? WHERE key='campaign'", (json.dumps(camp),))
            c.execute("INSERT INTO settings(key,value) VALUES('bogo_20261202','1')")
        if has_entries and not c.execute("SELECT 1 FROM settings WHERE key='wheel_20261215'").fetchone():
            row = c.execute("SELECT value FROM settings WHERE key='campaign'").fetchone()
            camp = json.loads(row[0]) if row else {}
            changed = False  # the dreidel became the Rav's prize wheel: ticket emails no longer mention a dreidel
            for k in ('email_body', 'share_text'):
                v = camp.get(k)
                if isinstance(v, str) and 'dreidel' in v.lower():
                    camp[k] = v.replace('Your dreidel landed on', 'Your spin landed on').replace('Spin the dreidel', 'Spin the wheel').replace('spin the dreidel', 'spin the wheel')
                    changed = True
            if changed:
                c.execute("UPDATE settings SET value=? WHERE key='campaign'", (json.dumps(camp),))
            c.execute("INSERT INTO settings(key,value) VALUES('wheel_20261215','1')")
        if has_entries and not c.execute("SELECT 1 FROM settings WHERE key='dreidel_20261217'").fetchone():
            row = c.execute("SELECT value FROM settings WHERE key='campaign'").fetchone()
            camp = json.loads(row[0]) if row else {}
            changed = False  # the dreidel is back on the home page (12-17): undo the wheel wording in the share text and emails
            for k in ('email_body', 'share_text'):
                v = camp.get(k)
                if isinstance(v, str) and 'spin the wheel' in v.lower():
                    camp[k] = v.replace('Spin the wheel', 'Spin the dreidel').replace('spin the wheel', 'spin the dreidel')
                    changed = True
            if changed:
                c.execute("UPDATE settings SET value=? WHERE key='campaign'", (json.dumps(camp),))
            c.execute("INSERT INTO settings(key,value) VALUES('dreidel_20261217','1')")
        if BOGO2_END and has_entries and not c.execute("SELECT 1 FROM settings WHERE key='bogo_20261215'").fetchone():
            row = c.execute("SELECT value FROM settings WHERE key='campaign'").fetchone()
            camp = json.loads(row[0]) if row else {}
            start = datetime.now(TZ).strftime('%Y-%m-%dT%H:%M')
            if start < BOGO2_END:  # approved: buy 1 get 1 from this deploy until 4 PM
                camp.update(promo_buy=1, promo_start=start, promo_end=BOGO2_END)
                c.execute("UPDATE settings SET value=? WHERE key='campaign'", (json.dumps(camp),))
            c.execute("INSERT INTO settings(key,value) VALUES('bogo_20261215','1')")
        if DREIDEL_END and has_entries and not c.execute("SELECT 1 FROM settings WHERE key='dreidel_20261205'").fetchone():
            row = c.execute("SELECT value FROM settings WHERE key='campaign'").fetchone()
            camp = json.loads(row[0]) if row else {}
            start = datetime.now(TZ).strftime('%Y-%m-%dT%H:%M')
            if start < DREIDEL_END:  # approved: Chanukah dreidel for everyone from this deploy
                camp.update(dreidel_start=start, dreidel_end=DREIDEL_END)
                c.execute("UPDATE settings SET value=? WHERE key='campaign'", (json.dumps(camp),))
            c.execute("INSERT INTO settings(key,value) VALUES('dreidel_20261205','1')")
        if DREIDEL_EXTEND_TO and has_entries and not c.execute("SELECT 1 FROM settings WHERE key='dreidel_20261212_ext'").fetchone():
            row = c.execute("SELECT value FROM settings WHERE key='campaign'").fetchone()
            camp = json.loads(row[0]) if row else {}
            now_s = datetime.now(TZ).strftime('%Y-%m-%dT%H:%M')
            if now_s < DREIDEL_EXTEND_TO:  # approved: the dreidel runs until the end of Chanukah
                camp.update(dreidel_start=camp.get('dreidel_start') or now_s, dreidel_end=DREIDEL_EXTEND_TO)
                c.execute("UPDATE settings SET value=? WHERE key='campaign'", (json.dumps(camp),))
            c.execute("INSERT INTO settings(key,value) VALUES('dreidel_20261212_ext','1')")
        if has_entries:  # the dreidel prize table changed; earlier spins keep their old prizes
            c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('dreidel_v2_at',?)", (str(time.time()),))
        v2 = c.execute("SELECT value FROM settings WHERE key='dreidel_v2_at'").fetchone()
        if v2:
            global DREIDEL_V2_AT
            DREIDEL_V2_AT = float(v2[0])
        if DREIDEL_STOP and has_entries and not c.execute("SELECT 1 FROM settings WHERE key='dreidel_off_20261210'").fetchone():
            row = c.execute("SELECT value FROM settings WHERE key='campaign'").fetchone()
            camp = json.loads(row[0]) if row else {}
            now_s = datetime.now(TZ).strftime('%Y-%m-%dT%H:%M')
            if camp.get('dreidel_end') and now_s < camp['dreidel_end']:  # approved 2026-12-10: "Call your number" replaces the dreidel
                camp['dreidel_end'] = now_s  # prizes already won can still be used for their 2 hours
                c.execute("UPDATE settings SET value=? WHERE key='campaign'", (json.dumps(camp),))
            c.execute("INSERT INTO settings(key,value) VALUES('dreidel_off_20261210','1')")
        if GUESS_LAUNCH and has_entries and not c.execute("SELECT 1 FROM settings WHERE key='guess_20261210_on'").fetchone():
            row = c.execute("SELECT value FROM settings WHERE key='campaign'").fetchone()
            camp = json.loads(row[0]) if row else {}
            camp['guess_enabled'] = True  # approved 2026-12-10: launch "Call your number" with Gourmet Glatt gift cards
            c.execute("UPDATE settings SET value=? WHERE key='campaign'", (json.dumps(camp),))
            c.execute("INSERT INTO settings(key,value) VALUES('guess_20261210_on','1')")
        if GUESS_STOP and has_entries and not c.execute("SELECT 1 FROM settings WHERE key='guess_off_20261212'").fetchone():
            row = c.execute("SELECT value FROM settings WHERE key='campaign'").fetchone()
            camp = json.loads(row[0]) if row else {}
            camp['guess_enabled'] = False  # approved 2026-12-12: remove "Call your number"; calls already made are still honored
            c.execute("UPDATE settings SET value=? WHERE key='campaign'", (json.dumps(camp),))
            c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('guess_ended_at',?)", (datetime.now(TZ).strftime('%B %-d, %Y'),))
            c.execute("INSERT INTO settings(key,value) VALUES('guess_off_20261212','1')")
        ge = c.execute("SELECT value FROM settings WHERE key='guess_ended_at'").fetchone()
        if ge:
            global GUESS_ENDED
            GUESS_ENDED = ge[0]
        if has_entries and not c.execute("SELECT 1 FROM settings WHERE key='unsub_20261214'").fetchone():
            c.execute("INSERT OR IGNORE INTO unsubscribed(email,source) VALUES('ibegazed@aol.com','admin')")  # asked to be removed 2026-12-14
            c.execute("INSERT INTO settings(key,value) VALUES('unsub_20261214','1')")
        if has_entries and not c.execute("SELECT 1 FROM settings WHERE key='unsub_20261217'").fetchone():
            c.execute("INSERT OR IGNORE INTO unsubscribed(email,source) VALUES('mauricebstern@gmail.com','admin')")  # asked to be removed 2026-12-17
            c.execute("INSERT INTO settings(key,value) VALUES('unsub_20261217','1')")
        if CAP_LAUNCH and has_entries and not c.execute("SELECT 1 FROM settings WHERE key='cap_20261214_on'").fetchone():
            row = c.execute("SELECT value FROM settings WHERE key='campaign'").fetchone()
            camp = json.loads(row[0]) if row else {}
            camp.update(price_cap=180, magen_fee=0, referral_free_every=2)  # approved 2026-12-14: max $180 a spin, Shield off, free entry per 2 referred tickets
            c.execute("UPDATE settings SET value=? WHERE key='campaign'", (json.dumps(camp),))
            c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('referral_free_since',?)", (datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S'),))
            c.execute("INSERT INTO settings(key,value) VALUES('cap_20261214_on','1')")
        if GUARD_LAUNCH and has_entries and not c.execute("SELECT 1 FROM settings WHERE key='guard_20261216'").fetchone():
            row = c.execute("SELECT value FROM settings WHERE key='campaign'").fetchone()
            camp = json.loads(row[0]) if row else {}
            camp.update(price_cap=0, magen_fee=36, magen_cap=180)  # approved 2026-12-16: $180 cap off; Spin Guard = $36 up front, number never over $180 ($216 max)
            c.execute("UPDATE settings SET value=? WHERE key='campaign'", (json.dumps(camp),))
            c.execute("INSERT INTO settings(key,value) VALUES('guard_20261216','1')")
        if PROMO4_LAUNCH and has_entries and not c.execute("SELECT 1 FROM settings WHERE key='promo4_20261217'").fetchone():
            row = c.execute("SELECT value FROM settings WHERE key='campaign'").fetchone()
            camp = json.loads(row[0]) if row else {}
            camp.update(promo_buy=2, promo_get=3, promo_free_cap=30, promo_start=PROMO4_LAUNCH[0], promo_end=PROMO4_LAUNCH[1])  # approved 12-17: buy 2 get 4 (then 3), first 30 free only
            c.execute("UPDATE settings SET value=? WHERE key='campaign'", (json.dumps(camp),))
            c.execute("INSERT INTO settings(key,value) VALUES('promo4_20261217','1')")
        if PROMO4_LAUNCH and has_entries and not c.execute("SELECT 1 FROM settings WHERE key='promo3_20261217'").fetchone():
            row = c.execute("SELECT value FROM settings WHERE key='campaign'").fetchone()
            camp = json.loads(row[0]) if row else {}
            camp.update(promo_get=3)  # changed 12-17 1 PM: buy 2 get 3 free (5 for the price of 2), same end time and 30-free limit
            c.execute("UPDATE settings SET value=? WHERE key='campaign'", (json.dumps(camp),))
            c.execute("INSERT INTO settings(key,value) VALUES('promo3_20261217','1')")
        if PROMO5 and has_entries and not c.execute("SELECT 1 FROM settings WHERE key='promo5_20261221'").fetchone():
            row = c.execute("SELECT value FROM settings WHERE key='campaign'").fetchone()
            camp = json.loads(row[0]) if row else {}
            start = datetime.now(TZ).replace(second=0, microsecond=0)  # starts the moment this deploy boots, runs exactly 1 hour
            camp.update(promo_buy=1, promo_get=3, promo_free_cap=30, promo_start=start.strftime('%Y-%m-%dT%H:%M'),
                        promo_end=(start + timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M'))  # approved 12-21: buy 1 get 3 free, first 30 free only
            c.execute("UPDATE settings SET value=? WHERE key='campaign'", (json.dumps(camp),))
            c.execute("INSERT INTO settings(key,value) VALUES('promo5_20261221','1')")
        if PROMO5 and has_entries and not c.execute("SELECT 1 FROM settings WHERE key='promo6_20261221'").fetchone():
            row = c.execute("SELECT value FROM settings WHERE key='campaign'").fetchone()
            camp = json.loads(row[0]) if row else {}
            camp.update(promo_get=5)  # changed 12-21 mid-hour: buy 1 get 5 free (6 for the price of 1), same end time and 30-free limit
            c.execute("UPDATE settings SET value=? WHERE key='campaign'", (json.dumps(camp),))
            c.execute("INSERT INTO settings(key,value) VALUES('promo6_20261221','1')")
        if PROMO5 and has_entries and not c.execute("SELECT 1 FROM settings WHERE key='promo8_20261221'").fetchone():
            row = c.execute("SELECT value FROM settings WHERE key='campaign'").fetchone()
            camp = json.loads(row[0]) if row else {}
            start = datetime.now(TZ).replace(second=0, microsecond=0)  # another hour from the moment this deploy boots
            camp.update(promo_buy=1, promo_get=5, promo_free_cap=0, promo_start=start.strftime('%Y-%m-%dT%H:%M'),
                        promo_end=(start + timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M'))  # approved 12-21: buy 1 get 5 free, 1 more hour, time limit only
            c.execute("UPDATE settings SET value=? WHERE key='campaign'", (json.dumps(camp),))
            c.execute("INSERT INTO settings(key,value) VALUES('promo8_20261221','1')")
        if CASH_OPTION and has_entries and not c.execute("SELECT 1 FROM settings WHERE key='cash_20261221'").fetchone():
            row = c.execute("SELECT value FROM settings WHERE key='campaign'").fetchone()
            camp = json.loads(row[0]) if row else {}
            items = [i for i in (camp.get('prize_items') or []) if 'cash' not in i.lower()]
            camp.update(prize_cash_option='$3,600', prize_arv='$4,500',
                        prize_items=items + ["Or $3,600 in cash instead, the winner's choice."])  # approved 12-21 by the organizer
            c.execute("UPDATE settings SET value=? WHERE key='campaign'", (json.dumps(camp),))
            c.execute("INSERT INTO settings(key,value) VALUES('cash_20261221','1')")
        if GUARD_OFF and has_entries and not c.execute("SELECT 1 FROM settings WHERE key='guard_off_20261217'").fetchone():
            row = c.execute("SELECT value FROM settings WHERE key='campaign'").fetchone()
            camp = json.loads(row[0]) if row else {}
            camp.update(magen_fee=0)  # approved 12-17: Spin Guard off (no price cap either: numbers pay $1-$360, or fixed $180)
            c.execute("UPDATE settings SET value=? WHERE key='campaign'", (json.dumps(camp),))
            c.execute("INSERT INTO settings(key,value) VALUES('guard_off_20261217','1')")
        rs = c.execute("SELECT value FROM settings WHERE key='referral_free_since'").fetchone()
        if rs:
            global REFERRAL_SINCE
            REFERRAL_SINCE = rs[0]
        if HALF_GO_LIVE and has_entries and not c.execute("SELECT 1 FROM settings WHERE key='half_20261202_on'").fetchone():
            row = c.execute("SELECT value FROM settings WHERE key='campaign'").fetchone()
            camp = json.loads(row[0]) if row else {}
            camp.update(half_start=HALF_GO_LIVE, half_end='')  # approved: half-price popup from when buy-2-get-1 ends, until switched off
            c.execute("UPDATE settings SET value=? WHERE key='campaign'", (json.dumps(camp),))
            c.execute("INSERT INTO settings(key,value) VALUES('half_20261202_on','1')")
        row = c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='entries'").fetchone()
        if row is None:
            c.execute(ENTRIES_V3)
        elif 'amount_cents' not in row[0]:
            # Migrate v1 (250-ticket demo) or v2 (360 + sandbox auth) tables, keeping every issued number.
            cols = {r[1] for r in c.execute('PRAGMA table_info(entries)')}
            c.execute('ALTER TABLE entries RENAME TO entries_old')
            c.execute(ENTRIES_V3)
            auth = 'authorization_id' if 'authorization_id' in cols else "'SANDBOX-AUTH-MIGRATED-'||number"
            c.execute(f'''INSERT INTO entries(number,name,email,request_id,amount_cents,status,authorization_id,capture_id,created,updated)
                          SELECT number,name,email,request_id,number*100,'paid',{auth},'SANDBOX-CAP-MIGRATED-'||number,created,created
                          FROM entries_old''')
            c.execute('DROP TABLE entries_old')
            c.execute("INSERT INTO activity(actor,action,detail) VALUES('system','migrated_entries',?)",
                      (json.dumps({"from_columns": sorted(cols)}),))
        row = c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='entries'").fetchone()
        if 'marketing_opt_in' not in row[0]:  # v3 -> v4: free entries, consent record, mailing address
            cols = ','.join(ENTRIES_V3_COLS)
            c.execute('DROP INDEX IF EXISTS entries_number_active')
            c.execute('DROP INDEX IF EXISTS entries_email')
            c.execute('ALTER TABLE entries RENAME TO entries_v3')
            c.execute(ENTRIES_V3)
            c.execute(f'INSERT INTO entries({cols}) SELECT {cols} FROM entries_v3')
            c.execute('DROP TABLE entries_v3')
            c.execute("INSERT INTO activity(actor,action,detail) VALUES('system','migrated_entries','{\"to\": \"v4\"}')")
        row = c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='entries'").fetchone()
        if "payment_mode = 'sandbox'" in row[0]:  # v4 -> v5: allow live payments
            old = [r[1] for r in c.execute('PRAGMA table_info(entries)')]
            for ix in ('entries_number_active', 'entries_email', 'entries_ref'):
                c.execute(f'DROP INDEX IF EXISTS {ix}')
            c.execute('ALTER TABLE entries RENAME TO entries_v4')
            c.execute(ENTRIES_V3)
            new = {r[1] for r in c.execute('PRAGMA table_info(entries)')}
            cols = ','.join(k for k in old if k in new)
            c.execute(f'INSERT INTO entries({cols}) SELECT {cols} FROM entries_v4')
            c.execute('DROP TABLE entries_v4')
            c.execute("INSERT INTO activity(actor,action,detail) VALUES('system','migrated_entries','{\"to\": \"v5\"}')")
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS entries_number_active ON entries(number) WHERE status != 'released'")
        c.execute('CREATE INDEX IF NOT EXISTS entries_email ON entries(email)')
        if 'ref_code' not in {r[1] for r in c.execute('PRAGMA table_info(entries)')}:
            c.execute('ALTER TABLE entries ADD COLUMN ref_code TEXT')
        if 'package' not in {r[1] for r in c.execute('PRAGMA table_info(entries)')}:
            c.execute("ALTER TABLE entries ADD COLUMN package TEXT NOT NULL DEFAULT 'spin'")
        ecols = {r[1] for r in c.execute('PRAGMA table_info(entries)')}
        for col, typ in (('guess_range', 'INTEGER'), ('guess_exact', 'INTEGER'), ('guess_given_at', 'TEXT')):
            if col not in ecols:
                c.execute(f'ALTER TABLE entries ADD COLUMN {col} {typ}')
        c.execute('CREATE INDEX IF NOT EXISTS entries_ref ON entries(ref_code)')
        apply_design_v2(c)
        apply_prize_v3(c)


DESIGN_V2_OLD = {'title': 'Spin to Win', 'headline': '10 Restaurants. 10 Date Nights. One Unforgettable Year.', 'intro': "Imagine spending the next year dining for two at 10 of New York's most celebrated kosher restaurants, without worrying about the bill or the ride home.", 'share_text': "A year of date nights at NYC's finest kosher restaurants, with dinner and Uber rides covered. Spin the dreidel from $1:"}
DESIGN_V2_NEW = {'title': 'The Golden Spin', 'headline': 'A Year of Fine Dining. On Us.', 'intro': "One winner spends the next year dining for two at 10 of New York's most celebrated kosher restaurants, with dinner and the ride home taken care of.", 'share_text': "The Golden Spin: win a year of fine dining for two at 10 of New York's best kosher restaurants, rides included. Enter from $1:"}


PRIZE_V3 = {'intro': ("One winner spends the next year dining for two at 10 of New York's most celebrated kosher restaurants, with dinner and the ride home taken care of.", "One winner gets $300 to spend at each of 10 of New York's most celebrated kosher restaurants, plus a $150 Uber ride for every night out."),
            'prize_description': ('One lucky winner receives dinner for two at each of these 10 restaurants.', 'One lucky winner receives $300 to spend at each of these 10 restaurants: $3,000 in fine dining.'),
            'share_text': ("The Golden Spin: win a year of fine dining for two at 10 of New York's best kosher restaurants, rides included. Enter from $1:", "The Golden Spin: win $300 at each of 10 of New York's best kosher restaurants, plus $1,500 in Uber rides. Enter from $1:"),
            'prize_items': (['Dinner for two at 10 premier kosher restaurants.', 'A $150 Uber gift card for each restaurant night.', '$1,500 in total Uber gift cards.', 'One extraordinary year of fine dining.'], ['$300 at each of 10 premier kosher restaurants ($3,000 in dining).', 'A $150 Uber gift card for each restaurant night ($1,500 in rides).', 'Total prize value: $4,500.'])}


def apply_prize_v3(c):
    """$300 per restaurant: update the stored default prize wording once; hand-edited text stays as it is."""
    if c.execute("SELECT 1 FROM settings WHERE key='migration_prize_v3'").fetchone():
        return
    row = c.execute("SELECT value FROM settings WHERE key='campaign'").fetchone()
    if row:
        data = json.loads(row[0]); changed = []
        for k, (old, new) in PRIZE_V3.items():
            cur = data.get(k)
            if isinstance(cur, str):
                cur = cur.replace('\u2019', "'")
            if cur == old:
                data[k] = new; changed.append(k)
        c.execute("UPDATE settings SET value=? WHERE key='campaign'", (json.dumps(data),))
        if changed:
            log(c, 'system', 'prize_v3_applied', fields=changed)
    c.execute("INSERT INTO settings(key,value) VALUES('migration_prize_v3','1')")


def apply_design_v2(c):
    """The Golden Spin redesign: update stored default wording once; anything edited by hand stays as it is."""
    if c.execute("SELECT 1 FROM settings WHERE key='migration_design_v2'").fetchone():
        return
    row = c.execute("SELECT value FROM settings WHERE key='campaign'").fetchone()
    if row:
        data = json.loads(row[0]); changed = []
        for k, old in DESIGN_V2_OLD.items():
            if data.get(k, '').replace('\u2019', "'") == old:
                data[k] = DESIGN_V2_NEW[k]; changed.append(k)
        t = data.get('transport') or {}
        if t.get('title') == 'Your ride is on us!':
            t['title'] = 'Your ride is on us.'; changed.append('transport.title')
        c.execute("UPDATE settings SET value=? WHERE key='campaign'", (json.dumps(data),))
        if changed:
            log(c, 'system', 'design_v2_applied', fields=changed)
    c.execute("INSERT INTO settings(key,value) VALUES('migration_design_v2','1')")


def log(c, actor, action, **detail):
    c.execute('INSERT INTO activity(actor,action,detail) VALUES(?,?,?)', (actor, action, json.dumps(detail, default=str)))


def get_max_tickets(c):
    row = c.execute("SELECT value FROM settings WHERE key='max_tickets'").fetchone()
    return int(row[0]) if row else DEFAULT_MAX_TICKETS


def get_campaign(c):
    row = c.execute("SELECT value FROM settings WHERE key='campaign'").fetchone()
    data = copy.deepcopy(DEFAULT_CAMPAIGN)
    if row:
        data.update(json.loads(row[0]))
    return data


def active_numbers(c):
    return {r[0] for r in c.execute("SELECT number FROM entries WHERE status != 'released'")}


def sales_state(campaign, remaining):
    """Return (open, reason)."""
    now = datetime.now(TZ)

    def parse(v):
        try:
            return datetime.fromisoformat(v).replace(tzinfo=TZ) if v else None
        except ValueError:
            return None
    start, end = parse(campaign.get('start_at')), parse(campaign.get('end_at'))
    if campaign.get('sales_paused'):
        return False, 'Entries are paused.'
    if start and now < start:
        return False, f"Entries open {start.strftime('%B %-d, %Y at %-I:%M %p')}."
    if end and now >= end:
        return False, 'Entries are closed.'
    if remaining <= 0:
        return False, 'All entries have been claimed.'
    return True, ''


def summary(c):
    campaign = get_campaign(c)
    m = get_max_tickets(c)
    sold = c.execute("SELECT COUNT(*) FROM entries WHERE status IN ('paid','pending_capture','capture_failed')").fetchone()[0]
    free = c.execute("SELECT COUNT(*) FROM entries WHERE status='free'").fetchone()[0]
    taken = len(active_numbers(c))
    remaining = max(m - taken, 0)
    unit = int(campaign['unit_price_cents'])
    is_open, reason = sales_state(campaign, remaining)
    test_entries = test_entry_count(c)
    if PAYMENT_MODE == 'live' and test_entries and is_open:
        is_open, reason = False, 'Entries open soon.'  # test entries must be cleared before real donations are taken
    return dict(test_entries=test_entries, max_tickets=m, sold=sold, free_entries=free, remaining=remaining, unit_price_cents=unit,
                min_price=unit / 100, max_price=unit * capped(campaign, m) / 100, price_cap=int(campaign.get('price_cap') or 0),
                max_gross=sum(capped(campaign, i) for i in range(1, m + 1)) * unit / 100,
                payment_mode=PAYMENT_MODE, sales_open=is_open, sales_message=reason)


def test_entry_count(c):
    """Entries made while payments were in test/sandbox mode. In live mode they must be cleared before sales open."""
    if PAYMENT_MODE != 'live':
        return 0
    return c.execute("SELECT COUNT(*) FROM entries WHERE payment_mode='sandbox' AND status != 'released'").fetchone()[0]


ELIGIBLE_STATUSES = ('paid', 'free')

CODE_RE = re.compile(r'[a-z0-9-]{3,40}')


def ambassador_by_code(c, code):
    code = str(code or '').strip().lower()
    return c.execute('SELECT * FROM ambassadors WHERE code=?', (code,)).fetchone() if CODE_RE.fullmatch(code) else None


def new_ambassador_code(c, name):
    base = re.sub(r'[^a-z0-9]+', '-', str(name).lower()).strip('-')[:20] or 'friend'
    for _ in range(50):
        code = f"{base}-{secrets.token_hex(2)}"
        if not c.execute('SELECT 1 FROM ambassadors WHERE code=?', (code,)).fetchone():
            return code
    return 'friend-' + secrets.token_hex(5)


def get_or_create_ambassador(c, name, email, phone='', source='self'):
    row = c.execute('SELECT * FROM ambassadors WHERE lower(email)=lower(?)', (email,)).fetchone()
    if row:
        return row, False
    code = new_ambassador_code(c, name)
    # OR IGNORE: two simultaneous entries by the same person can't both create a link
    cur = c.execute('INSERT OR IGNORE INTO ambassadors(code,name,email,phone,source) VALUES(?,?,?,?,?)', (code, name, email, phone or '', source))
    row = c.execute('SELECT * FROM ambassadors WHERE lower(email)=lower(?)', (email,)).fetchone()
    return row, cur.rowcount == 1


def ambassador_stats(c, amb):
    """Paid entries for the challenge: the person's own tickets plus everything bought through their link."""
    r = c.execute("""SELECT COUNT(*), COALESCE(SUM(amount_cents),0) FROM entries
                     WHERE status='paid' AND (ref_code=? OR lower(email)=lower(?))""", (amb['code'], amb['email'])).fetchone()
    return r[0], r[1]


def update_reward(c, campaign, amb):
    """Mark the challenge reward as earned once the person reaches the goal."""
    if not amb or not (campaign.get('referral_reward') or '').strip():
        return
    sold, _ = ambassador_stats(c, amb)
    if sold >= int(campaign['referral_threshold']):
        cur = c.execute("UPDATE ambassadors SET reward_status='earned' WHERE id=? AND reward_status='none'", (amb['id'],))
        if cur.rowcount:
            log(c, 'system', 'referral_reward_earned', code=amb['code'], name=amb['name'], sold=sold)


def org_display(campaign):
    return campaign.get('org_legal_name') or campaign['org_name']


def auth_text(campaign, info):
    vals = _Safe(org=org_display(campaign), min=money(info['unit_price_cents']),
                 max=money(round(info['max_price'] * 100)))
    return campaign['auth_language'].format_map(vals)


def person_entry_count(c, email):
    return c.execute("SELECT COUNT(*) FROM entries WHERE lower(email)=lower(?) AND status NOT IN ('released','refunded','disqualified')",
                     (email,)).fetchone()[0]


def limit_reached(c, campaign, email):
    lim = int(campaign.get('entries_per_person') or 0)
    return lim > 0 and person_entry_count(c, email) >= lim


# ───────────────────────────── sandbox payments ─────────────────────────────

class SandboxGateway:
    """Simulated processor. No card data is collected or stored anywhere.

    Test scenarios (sandbox only): an email containing '+decline' is declined at authorization;
    an email containing '+capturefail' fails at capture.
    """

    name = 'simulated'
    publishable_key = None

    def authorize(self, amount_cents, email, payment_intent_id=None, request_id=None):
        if '+decline' in email.lower():
            return False, None, 'Sandbox: authorization declined.'
        return True, 'SANDBOX-AUTH-' + secrets.token_hex(8).upper(), 'Sandbox authorization approved.'

    def capture(self, authorization_id, amount_cents, email, attempt=1):
        if '+capturefail' in email.lower() and attempt == 1:
            return False, None, 'Sandbox: capture failed (test scenario).'
        return True, 'SANDBOX-CAP-' + secrets.token_hex(8).upper(), 'Sandbox capture succeeded.'

    def void(self, authorization_id):
        return True, 'SANDBOX-VOID-' + secrets.token_hex(6).upper(), 'Sandbox authorization voided.'

    def saved_card(self, authorization_id):
        return ('cus_sandbox', 'pm_sandbox', card_label('visa', '4242')) if authorization_id else None

    def charge_saved(self, customer, payment_method, amount_cents, email, request_id, description):
        if '+halfdecline' in email.lower():
            return False, None, None, 'Sandbox: saved card declined (test scenario).'
        return True, 'SANDBOX-PI-' + secrets.token_hex(6).upper(), 'SANDBOX-CAP-' + secrets.token_hex(8).upper(), 'Sandbox one-tap charge succeeded.'

    def refund(self, capture_id, amount_cents, key=None):
        return True, 'SANDBOX-REF-' + secrets.token_hex(8).upper(), 'Sandbox refund issued.'


class StripeError(Exception):
    pass


def _stripe_http(secret_key, method, path, params, idempotency_key=None):
    import base64, urllib.error, urllib.parse, urllib.request
    url = 'https://api.stripe.com' + path
    data = urllib.parse.urlencode(params).encode() if method == 'POST' else None
    if method == 'GET' and params:
        url += '?' + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header('Authorization', 'Basic ' + base64.b64encode((secret_key + ':').encode()).decode())
    if idempotency_key:
        req.add_header('Idempotency-Key', idempotency_key)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get('error', {}).get('message')
        except Exception:
            msg = None
        raise StripeError(msg or f'Stripe error {e.code}') from None
    except urllib.error.URLError as e:
        raise StripeError(f'Could not reach Stripe: {e.reason}') from None


class StripeGateway:
    """Stripe (test or live keys). Card details go from the visitor's browser straight to Stripe
    (Stripe Payment Element); this server only ever sees PaymentIntent and charge ids.

    Flow: a PaymentIntent for the maximum amount with capture_method=manual (an authorization hold),
    then a partial capture of exactly the assigned amount; Stripe releases the rest of the hold.
    """
    def __init__(self, secret_key, publishable_key, http=None, live=False):
        kind = 'live' if live else 'test'
        if not (secret_key.startswith((f'sk_{kind}_', f'rk_{kind}_')) and publishable_key.startswith(f'pk_{kind}_')):
            if live:
                raise ValueError('RAFFLE_LIVE_PAYMENTS=1 needs LIVE Stripe keys (sk_live_/rk_live_ and pk_live_).')
            raise ValueError('Stripe LIVE keys need RAFFLE_LIVE_PAYMENTS=1. Otherwise use TEST keys (sk_test_/rk_test_ and pk_test_).')
        self.live = live
        self.name = 'stripe_live' if live else 'stripe_test'
        self._kind = 'live' if live else 'test'
        self.secret_key, self.publishable_key = secret_key, publishable_key
        self.http = http or _stripe_http

    def _call(self, method, path, params=None, idem=None):
        return self.http(self.secret_key, method, path, params or {}, idem)

    def create_intent(self, amount_cents, request_id, email, description, save_card=False):
        params = {'amount': amount_cents, 'currency': 'usd', 'capture_method': 'manual',
                  'payment_method_types[]': 'card', 'description': description,
                  'metadata[request_id]': request_id, 'metadata[email]': email}
        if save_card:  # keep the card with Stripe so a follow-up offer is one tap; never blocks the payment
            try:
                cus = self._call('POST', '/v1/customers', {'email': email, 'metadata[request_id]': request_id}, idem='cus-' + request_id)
                params.update({'customer': cus['id'], 'setup_future_usage': 'off_session'})
            except (StripeError, KeyError):
                pass
        pi = self._call('POST', '/v1/payment_intents', params, idem='pi-' + request_id)
        return pi['id'], pi['client_secret']

    def saved_card(self, authorization_id):
        """(customer, payment_method, label) if this payment's card was saved for reuse, else None."""
        try:
            pi = self._call('GET', f'/v1/payment_intents/{authorization_id}', {'expand[]': 'payment_method'})
        except StripeError:
            return None
        pm = pi.get('payment_method') or {}
        if not (pi.get('customer') and isinstance(pm, dict) and pm.get('id') and pi.get('setup_future_usage')):
            return None
        card = pm.get('card') or {}
        return pi['customer'], pm['id'], card_label(card.get('brand', ''), card.get('last4', '????'))

    def charge_saved(self, customer, payment_method, amount_cents, email, request_id, description):
        """Charge the saved card right away (no hold). (ok, payment_intent_id, charge_id, message)."""
        try:
            pi = self._call('POST', '/v1/payment_intents', {
                'amount': amount_cents, 'currency': 'usd', 'customer': customer, 'payment_method': payment_method,
                'payment_method_types[]': 'card', 'confirm': 'true', 'off_session': 'true', 'description': description,
                'metadata[request_id]': request_id, 'metadata[email]': email}, idem='half-' + request_id)
        except StripeError as e:
            return False, None, None, str(e)
        if pi.get('status') != 'succeeded':
            return False, pi.get('id'), None, f"Card not charged (Stripe status: {pi.get('status')})."
        return True, pi['id'], pi.get('latest_charge') or pi['id'], f'Stripe {self._kind} one-tap charge succeeded.'

    def authorize(self, amount_cents, email, payment_intent_id=None, request_id=None):
        if not payment_intent_id or not re.fullmatch(r'pi_[A-Za-z0-9]+', str(payment_intent_id)):
            return False, None, 'No card authorization was provided.'
        try:
            pi = self._call('GET', f'/v1/payment_intents/{payment_intent_id}')
        except StripeError as e:
            return False, None, str(e)
        if (pi.get('metadata') or {}).get('request_id') != request_id:
            return False, None, 'This card authorization belongs to a different entry.'
        if pi.get('status') != 'requires_capture':
            return False, pi.get('id'), f"Card not authorized (Stripe status: {pi.get('status')})."
        if int(pi.get('amount_capturable') or 0) < amount_cents:
            return False, pi.get('id'), 'Card authorization is lower than the maximum entry amount.'
        return True, pi['id'], f'Stripe {self._kind} authorization confirmed.'

    def capture(self, authorization_id, amount_cents, email, attempt=1):
        try:
            pi = self._call('POST', f'/v1/payment_intents/{authorization_id}/capture',
                            {'amount_to_capture': amount_cents}, idem=f'cap-{authorization_id}-{attempt}')
        except StripeError as e:
            return False, None, str(e)
        if pi.get('status') != 'succeeded':
            return False, None, f"Capture not completed (Stripe status: {pi.get('status')})."
        return True, pi.get('latest_charge') or pi['id'], f'Stripe {self._kind} capture succeeded; the rest of the hold was released.'

    def void(self, authorization_id):
        if not authorization_id:
            return True, None, 'Nothing to void.'
        try:
            pi = self._call('POST', f'/v1/payment_intents/{authorization_id}/cancel', idem=f'void-{authorization_id}')
        except StripeError as e:
            return False, None, str(e)
        return True, pi.get('id'), 'Stripe authorization hold released.'

    def refund(self, capture_id, amount_cents, key=None):
        field = 'charge' if str(capture_id).startswith('ch_') else 'payment_intent'
        try:  # key: one refund per entry; a '2 for $300' purchase has two entries on one charge
            r = self._call('POST', '/v1/refunds', {field: capture_id, 'amount': amount_cents}, idem=f"refund-{key or capture_id}")
        except StripeError as e:
            return False, None, str(e)
        return True, r.get('id'), f'Stripe {self._kind} refund issued.'


def make_gateway(env):
    blank = lambda v: '' if v.strip().lower() in ('', 'none', '-', 'off') else v.strip()  # noqa: E731
    sk, pk = blank(env.get('STRIPE_SECRET_KEY', '')), blank(env.get('STRIPE_PUBLISHABLE_KEY', ''))
    live = env.get('RAFFLE_LIVE_PAYMENTS', '').strip() == '1'
    if sk or pk or live:
        return StripeGateway(sk, pk, live=live)
    return SandboxGateway()


def record_txn(c, kind, amount_cents, ok, ref, message, entry_id=None, request_id=None):
    c.execute('INSERT INTO transactions(entry_id,request_id,kind,amount_cents,status,provider_ref,message) VALUES(?,?,?,?,?,?,?)',
              (entry_id, request_id, kind, amount_cents, 'succeeded' if ok else 'failed', ref, message))


# ───────────────────────────── email ─────────────────────────────

class _Safe(dict):
    def __missing__(self, k):
        return '{' + k + '}'


def confirmation_code(number):
    return f'YM-{number:03d}'


def share_link(c, campaign, name, email, phone=''):
    """The person's personal share link (created on first use), or None when sharing is off."""
    if not campaign.get('referral_enabled') or not SITE_URL or not email:
        return None
    amb, created = get_or_create_ambassador(c, name, email, phone or '', 'entry')
    if created:
        log(c, 'system', 'ambassador_created', code=amb['code'], email=email)
    return f"{SITE_URL}/?ref={amb['code']}"


def share_block(campaign, link):
    """Share section for emails: (text, html)."""
    reward = (campaign.get('referral_reward') or '').strip()
    contest = (f" Reach {int(campaign.get('referral_threshold') or 10)} tickets (your own tickets count too) and you earn {reward}." if reward else '')
    wa = 'https://wa.me/?text=' + urllib.parse.quote(f"{campaign.get('share_text') or 'Spin the dreidel and win:'} {link}")
    every = int(campaign.get('referral_free_every') or 0)
    lead = ('Share it with friends and family on WhatsApp or social media. Every entry made through your link is credited to you '
            'in our ambassador challenge.' + contest)
    if every > 0:
        lead = (f"Share it with friends and family on WhatsApp or social media. For every {every} tickets bought through your link, "
                f"you get a FREE entry, automatically!" + contest)
    text = f"Share your personal link\n{lead}\n{link}\nShare on WhatsApp: {wa}"
    h = f'''<div style="border-top:1px solid #6b5426;margin-top:24px;padding-top:20px">
<p style="margin:0 0 6px;font-size:11px;letter-spacing:3px;color:#d4a64a;text-transform:uppercase">Share your personal link</p>
<p style="font-family:Arial,sans-serif;font-size:14px;line-height:1.6;color:#e6dccb;margin:0 0 12px">{html.escape(lead)}</p>
<p style="font-family:Arial,sans-serif;font-size:14px;margin:0 0 14px;word-break:break-all"><a href="{html.escape(link)}" style="color:#f2d084">{html.escape(link)}</a></p>
<a href="{html.escape(wa)}" style="display:inline-block;background:#25d366;color:#06140b;font-family:Arial,sans-serif;font-weight:bold;font-size:14px;text-decoration:none;padding:11px 20px;border-radius:999px">Share on WhatsApp</a></div>'''
    return text, h


def render_email(campaign, entry, link=None, group=None, max_tickets=None):
    group = group or [entry]
    amount = 'Free entry (no donation)' if entry['status'] == 'free' else money(sum(e['amount_cents'] for e in group))
    if entry['status'] == 'free' and 'package' in entry.keys() and entry['package'] == DREIDEL_PACKAGE:
        amount = 'Free entry: Chanukah dreidel prize'
    if entry['status'] == 'free' and 'package' in entry.keys() and entry['package'] == BONUS_PACKAGE:
        amount = f'Free bonus entry ({promo_label(campaign)})'
    if entry['status'] == 'free' and 'package' in entry.keys() and entry['package'] == REFERRAL_PACKAGE:
        amount = 'Free entry: thank you for sharing your link!'
    pkg = entry['package'] if 'package' in entry.keys() else 'spin'
    if (pkg in PACKAGES or pkg in OFFLINE_PACKAGES or pkg in (HALF_PACKAGE, MAGEN_PACKAGE)) and entry['status'] != 'free':
        amount += f" ({PACKAGE_LABELS[pkg]})"
    number = ' & #'.join(str(e['number']) for e in group)
    vals = _Safe(name=entry['name'], number=number, amount=amount,
                 confirmation=', '.join(confirmation_code(e['number']) for e in group), campaign=campaign['title'],
                 org=campaign['org_name'], drawing_date=campaign.get('drawing_date') or 'To be announced')
    subject = campaign['email_subject'].format_map(vals)
    text = campaign['email_body'].format_map(vals)
    esc = {k: html.escape(str(v)) for k, v in vals.items()}
    body = '<br>'.join(html.escape(line) for line in text.split('\n'))
    gl = guess_line(campaign, entry, max_tickets or DEFAULT_MAX_TICKETS)
    if gl:
        text += '\n\n' + gl
        body += ('<br><br><span style="display:block;border:1px solid #d4a64a;border-radius:12px;padding:12px 14px;background:#1d170b;color:#fff6e3">'
                 '&#127919; ' + html.escape(gl) + '</span>')
    share_t, share_h = share_block(campaign, link) if link else ('', '')
    if share_t:
        text += '\n\n' + share_t
    html_body = f'''<div style="background:#07080c;padding:32px 12px;font-family:Georgia,serif;color:#f4ecdc">
<div style="max-width:520px;margin:auto;border:1px solid #6b5426;border-radius:18px;padding:32px;background:#0f1118">
<p style="letter-spacing:4px;text-transform:uppercase;font-size:11px;color:#d4a64a;margin:0">{html.escape(campaign['presents'])}</p>
<h1 style="font-size:30px;color:#f2d084;margin:8px 0 18px">{html.escape(campaign['title'])}</h1>
<div style="border:1px dashed #d4a64a;border-radius:14px;padding:20px;text-align:center;margin-bottom:22px">
<p style="margin:0;font-size:11px;letter-spacing:3px;color:#a79f8f;text-transform:uppercase">Your entry</p>
<p style="margin:6px 0;font-size:56px;color:#f2d084;font-weight:bold">#{esc['number']}</p>
<p style="margin:0;color:#f4ecdc">{esc['amount']} · Confirmation {esc['confirmation']}</p></div>
<p style="font-family:Arial,sans-serif;font-size:15px;line-height:1.6;color:#e6dccb">{body}</p>
{share_h}
{'' if PAYMENT_MODE == 'live' else '<p style="font-family:Arial,sans-serif;font-size:11px;color:#8a8273;margin-top:24px">Test mode: no real charge was made.</p>'}
</div></div>'''
    return subject, text, html_body


def smtp_configured():
    """Real email needs a host, and a password whenever a username is set (Gmail: an app password)."""
    pw = os.environ.get('SMTP_PASSWORD', '').strip()
    pw = '' if pw.lower() in ('none', '-', 'off') else pw
    return bool(os.environ.get('SMTP_HOST')) and (not os.environ.get('SMTP_USER') or bool(pw))


def smtp_send(to, subject, text, html_body=None):
    """Returns (status, error, sent_at). Without SMTP settings the message is only kept in the admin outbox."""
    if not smtp_configured():
        return 'logged', None, None
    try:
        msg = EmailMessage()
        msg['Subject'], msg['To'] = subject, to
        msg['From'] = os.environ.get('SMTP_FROM', os.environ.get('SMTP_USER', 'raffle@localhost'))
        msg.set_content(text)
        if html_body:
            msg.add_alternative(html_body, subtype='html')
        with smtplib.SMTP(os.environ['SMTP_HOST'], int(os.environ.get('SMTP_PORT', '587')), timeout=15) as s:
            if os.environ.get('SMTP_STARTTLS', '1') == '1':
                s.starttls()
            if os.environ.get('SMTP_USER'):
                s.login(os.environ['SMTP_USER'], os.environ.get('SMTP_PASSWORD', ''))
            s.send_message(msg)
        return 'sent', None, now_iso()
    except Exception as e:  # keep the entry; surface the failure in the admin outbox
        return 'failed', str(e)[:300], None


def promo_window(campaign, at=None, keys=('promo_start', 'promo_end')):
    """(start, end) in UTC text if the buy-2-get-1-free promotion (or another dated window) is running now, else None."""
    try:
        start, end = (datetime.fromisoformat(campaign[k]).replace(tzinfo=TZ) for k in keys)
    except (KeyError, TypeError, ValueError):
        return None
    now = at or datetime.now(TZ)
    if not (start <= now < end):
        return None
    utc = lambda d: d.astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
    return utc(start), utc(end)


BLITZ_KEYS = ('blitz_start', 'blitz_end')
BLITZ_GRACE_SECONDS = 15 * 60  # someone who opened the card form just before the end still pays half


def blitz_window(campaign, at=None):
    return promo_window(campaign, at, BLITZ_KEYS)


def blitz_recently_ended(campaign):
    try:
        end = datetime.fromisoformat(campaign['blitz_end']).replace(tzinfo=TZ)
    except (KeyError, TypeError, ValueError):
        return False
    return 0 <= (datetime.now(TZ) - end).total_seconds() < BLITZ_GRACE_SECONDS


def promo_buy(campaign):
    """How many paid spins earn one free bonus entry (2 = buy 2 get 1, 1 = buy 1 get 1)."""
    try:
        return min(max(int(campaign.get('promo_buy') or 2), 1), 10)
    except (TypeError, ValueError):
        return 2


def promo_get(campaign):
    """How many free bonus entries each group of promo_buy paid spins earns."""
    try:
        return min(max(int(campaign.get('promo_get') or 1), 1), 10)
    except (TypeError, ValueError):
        return 1


def promo_free_cap(campaign):
    try:
        return max(int(campaign.get('promo_free_cap') or 0), 0)
    except (TypeError, ValueError):
        return 0


def promo_free_left(c, campaign):
    """Free bonus entries still available in the running promotion (None = no limit, 0 = all claimed)."""
    cap, w = promo_free_cap(campaign), promo_window(campaign)
    if not cap or not w:
        return None
    given = c.execute("SELECT COUNT(*) FROM entries WHERE package=? AND created>=? AND created<?", (BONUS_PACKAGE, *w)).fetchone()[0]
    return max(cap - given, 0)


def promo_label(campaign):
    return f'buy {promo_buy(campaign)}, get {promo_get(campaign)} free'


def promo_paid(c, campaign, email):
    """Paid online entries this person bought during the promotion."""
    w = promo_window(campaign)
    if not w:
        return 0
    return c.execute("""SELECT COUNT(*) FROM entries WHERE status='paid' AND package IN ('spin','chai','magen','half')
                        AND lower(email)=lower(?) AND created>=? AND created<?""", (email, *w)).fetchone()[0]


def bonus_owed(c, campaign, email):
    """Free bonus entries earned (1 for every 2 paid during the promotion) and not yet given."""
    w = promo_window(campaign)
    if not w:
        return 0
    given = c.execute("SELECT COUNT(*) FROM entries WHERE package=? AND lower(email)=lower(?) AND created>=?",
                      (BONUS_PACKAGE, email, w[0])).fetchone()[0]
    owed = max(promo_paid(c, campaign, email) // promo_buy(campaign) * promo_get(campaign) - given, 0)
    left = promo_free_left(c, campaign)
    return owed if left is None else min(owed, left)


MAKEUP_20261221 = (184,)  # paid #184: 5 more free entries, approved 12-21 1:5x PM (77 and 233 got theirs under 'makeup_20261221')


def makeup_bonus(c, campaign, who, per=5, key='makeup2_20261221'):
    """One time: give the buyer of each paid number `per` free bonus entries they missed. Returns the new entry ids."""
    if not who or c.execute('SELECT 1 FROM settings WHERE key=?', (key,)).fetchone():
        return []
    ids = []
    for number in who:
        src = c.execute("SELECT * FROM entries WHERE number=? AND status='paid' ORDER BY id DESC LIMIT 1", (number,)).fetchone()
        if not src:
            continue
        taken = active_numbers(c)
        available = [n for n in range(1, get_max_tickets(c) + 1) if n not in taken]
        for k in range(min(per, len(available))):
            n = secrets.choice(available); available.remove(n)
            cur = c.execute('''INSERT INTO entries(number,name,email,phone,request_id,amount_cents,status,method,consent_at,
                                 consent_text,rules_version,campaign_number,marketing_opt_in,payment_mode,package,notes)
                               VALUES(?,?,?,?,?,0,'free','free',?,?,?,?,?,?,?,?)''',
                            (n, src['name'], src['email'], src['phone'], f"{src['request_id']}-makeup{k + 1}", now_iso(),
                             'Free bonus entry: buy 1, get 5 free promotion. Eligibility and Official Rules accepted.',
                             campaign.get('rules_version'), campaign.get('campaign_number'), src['marketing_opt_in'], src['payment_mode'],
                             BONUS_PACKAGE, 'Buy 1, get 5 free'))
            ids.append(cur.lastrowid)
            log(c, 'system', 'bonus_entry_awarded', entry_id=cur.lastrowid, number=n, email=src['email'])
    c.execute('INSERT INTO settings(key,value) VALUES(?,?)', (key, '1'))
    return ids


def purchase_group(c, entry):
    """All entries bought in the same card payment (a '2 for $300' purchase), lowest id first."""
    if entry['method'] == 'free' or not entry['authorization_id']:
        return [entry]
    return c.execute('SELECT * FROM entries WHERE authorization_id=? ORDER BY id', (entry['authorization_id'],)).fetchall() or [entry]


def deliver_email(c, entry, campaign, actor='system'):
    link = share_link(c, campaign, entry['name'], entry['email'], entry['phone'] if 'phone' in entry.keys() else '')
    group = [e for e in purchase_group(c, entry) if e['status'] not in ('released', 'refunded', 'disqualified')] or [entry]
    subject, text, html_body = render_email(campaign, group[0], link, group, get_max_tickets(c))
    status, err, sent_at = smtp_send(entry['email'], subject, text, html_body)
    c.execute('INSERT INTO emails(entry_id,to_addr,subject,body_text,body_html,status,error,sent_at) VALUES(?,?,?,?,?,?,?,?)',
              (entry['id'], entry['email'], subject, text, html_body, status, err, sent_at))
    log(c, actor, 'email_' + status, entry_id=entry['id'], to=entry['email'], error=err)
    if link and status == 'sent':  # already has their link, so the one-off share email skips them
        mark_share_sent(c, entry['email'])
    return status


SHARE_SENT_KEY = 'share_links_sent'


# ─────────────── unsubscribe: no bulk emails or texts to these people (entry confirmations still go out) ───────────────
def unsubscribed(c):
    return {r[0] for r in c.execute('SELECT email FROM unsubscribed')}


def unsubscribe(c, email, source='admin'):
    e = (email or '').strip().lower()
    if not EMAIL_RE.fullmatch(e):
        return False
    c.execute('INSERT OR IGNORE INTO unsubscribed(email,source) VALUES(?,?)', (e, source))
    log(c, source, 'unsubscribed', email=e)
    return True


def unsub_token(c, email):
    row = c.execute("SELECT value FROM settings WHERE key='unsub_secret'").fetchone()
    if not row:
        c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('unsub_secret',?)", (secrets.token_hex(16),))
        row = c.execute("SELECT value FROM settings WHERE key='unsub_secret'").fetchone()
    return hmac.new(row[0].encode(), email.strip().lower().encode(), hashlib.sha256).hexdigest()[:24]


def add_unsub(c, email, text, html_body):
    """Unsubscribe link at the bottom of a bulk email."""
    if not SITE_URL or not email:
        return text, html_body
    url = f"{SITE_URL}/unsubscribe?e={urllib.parse.quote(email.strip().lower())}&t={unsub_token(c, email)}"
    text = f"{text}\n\nDon't want these emails? Unsubscribe: {url}"
    foot = (f'<p style="font-family:Arial,sans-serif;font-size:11px;color:#8a8273;margin:18px 0 0">Don&rsquo;t want these emails? '
            f'<a href="{html.escape(url)}" style="color:#8a8273">Unsubscribe</a></p>')
    i = html_body.rfind('</div></div>')
    html_body = html_body[:i] + foot + html_body[i:] if i >= 0 else html_body + foot
    return text, html_body


def share_recipients(c):
    """Everyone with an active entry who hasn't been sent the share-link email yet: [(email, name, phone, [numbers])]."""
    sent = set(json.loads((c.execute('SELECT value FROM settings WHERE key=?', (SHARE_SENT_KEY,)).fetchone() or ['[]'])[0]))
    people = {}
    sent |= unsubscribed(c)
    for r in c.execute("SELECT email, name, phone, number FROM entries WHERE status IN ('paid','free') ORDER BY id"):
        k = r['email'].strip().lower()
        if k in sent:
            continue
        p = people.setdefault(k, [r['email'], r['name'], r['phone'] or '', []])
        p[3].append(r['number'])
    return [tuple(v) for v in people.values()]


def send_share_email(c, campaign, email, name, phone, numbers):
    """One-off email with the person's share link. Returns the smtp status; records it in the outbox."""
    link = share_link(c, campaign, name, email, phone)
    if not link:
        return 'skipped'
    share_t, share_h = share_block(campaign, link)
    nums = ', '.join(f'#{n}' for n in sorted(numbers))
    first = (name or '').split()[0] if name else 'there'
    subject = f"Your personal share link for {campaign['title']}"
    intro = (f"Hi {first},\n\nThank you again for entering {campaign['title']} (your entry: {nums}). Many of you asked for a link "
             f"to share, so here is your own personal one.")
    text = intro + '\n\n' + share_t + f"\n\n{campaign['org_name']}"
    body = '<br>'.join(html.escape(line) for line in intro.split('\n'))
    html_body = f'''<div style="background:#07080c;padding:32px 12px;font-family:Georgia,serif;color:#f4ecdc">
<div style="max-width:520px;margin:auto;border:1px solid #6b5426;border-radius:18px;padding:32px;background:#0f1118">
<p style="letter-spacing:4px;text-transform:uppercase;font-size:11px;color:#d4a64a;margin:0">{html.escape(campaign['presents'])}</p>
<h1 style="font-size:30px;color:#f2d084;margin:8px 0 18px">{html.escape(campaign['title'])}</h1>
<p style="font-family:Arial,sans-serif;font-size:15px;line-height:1.6;color:#e6dccb">{body}</p>
{share_h}
<p style="font-family:Arial,sans-serif;font-size:13px;color:#a79f8f;margin-top:22px">{html.escape(campaign['org_name'])}</p>
</div></div>'''
    text, html_body = add_unsub(c, email, text, html_body)
    status, err, sent_at = smtp_send(email, subject, text, html_body)
    c.execute('INSERT INTO emails(entry_id,to_addr,subject,body_text,body_html,status,error,sent_at) VALUES(?,?,?,?,?,?,?,?)',
              (None, email, subject, text, html_body, status, err, sent_at))
    log(c, 'system', 'share_email_' + status, to=email, error=err)
    if status == 'sent':
        mark_share_sent(c, email)
    return status


def blast_id(subject, message):
    return 'blast:' + hashlib.sha256(f'{subject}\n{message}'.encode()).hexdigest()[:16]


def blast_recipients(c, bid):
    """Everyone with an active entry who hasn't received this announcement: [(email, name, phone)]."""
    sent = set(json.loads((c.execute('SELECT value FROM settings WHERE key=?', (bid,)).fetchone() or ['[]'])[0])) | unsubscribed(c)
    people = {}
    rows = list(c.execute("SELECT email, name, phone FROM entries WHERE status IN ('paid','free') AND email!='' ORDER BY id"))
    rows += list(c.execute("SELECT email, name, phone FROM ambassadors WHERE email!='' ORDER BY id"))
    for r in rows:
        k = r['email'].strip().lower()
        if k not in sent and k not in people:
            people[k] = (r['email'], r['name'], r['phone'] or '')
    return list(people.values())


# ─────────────── text messages (Twilio): sent from Yismach Moshe's own texting number, never a personal phone ───────────────
SMS_STOP = 'Reply STOP to opt out.'


def sms_configured():
    return bool(os.environ.get('TWILIO_ACCOUNT_SID') and os.environ.get('TWILIO_AUTH_TOKEN')
                and (os.environ.get('TWILIO_FROM') or os.environ.get('TWILIO_MESSAGING_SERVICE_SID')))


def sms_from_label():
    return os.environ.get('TWILIO_FROM') or ('messaging service' if os.environ.get('TWILIO_MESSAGING_SERVICE_SID') else '')


def sms_body(template, person):
    """The text for one person: {first} and {link} filled in, opt-out line added."""
    first = (person.get('name') or '').split()[0] if (person.get('name') or '').split() else 'there'
    body = template.replace('{first}', first).replace('{link}', person.get('link') or SITE_URL or 'https://spin.yismachmosheofwoodmere.com').strip()
    body = re.sub(r'\*([^*\n]+)\*', r'\1', body)  # WhatsApp *bold* shows as literal stars in a text
    return body if 'STOP' in body.upper() else f'{body}\n\n{SMS_STOP}'


def sms_send(to, body):
    """Send one text through Twilio. Returns (ok, message_sid, error)."""
    sid, tok = os.environ.get('TWILIO_ACCOUNT_SID', ''), os.environ.get('TWILIO_AUTH_TOKEN', '')
    data = {'To': to, 'Body': body}
    if os.environ.get('TWILIO_MESSAGING_SERVICE_SID'):
        data['MessagingServiceSid'] = os.environ['TWILIO_MESSAGING_SERVICE_SID']
    else:
        data['From'] = os.environ.get('TWILIO_FROM', '')
    req = urllib.request.Request(f'https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json',
                                 data=urllib.parse.urlencode(data).encode(), method='POST',
                                 headers={'Authorization': 'Basic ' + base64.b64encode(f'{sid}:{tok}'.encode()).decode()})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            d = json.loads(r.read() or b'{}')
        return True, d.get('sid'), None
    except urllib.error.HTTPError as e:
        try:
            d = json.loads(e.read() or b'{}')
            err = f"{d.get('code')}: {d.get('message')}"
        except Exception:  # noqa: BLE001
            err = f'HTTP {e.code}'
        return False, None, err[:300]
    except Exception as e:  # noqa: BLE001
        return False, None, str(e)[:300]


def sms_blast_id(message):
    return 'sms:' + hashlib.sha256(message.encode()).hexdigest()[:16]


def sms_recipients(c, bid):
    """Everyone with a phone number who hasn't had this text yet: [contact dict with 'to' = +E.164]."""
    done = {r[0] for r in c.execute("SELECT phone FROM texts WHERE blast=? AND status='sent'", (bid,))}
    out = []
    for p in contacts(c):
        to = '+' + p['wa']
        if to not in done:
            out.append(dict(p, to=to))
    return out


def record_text(c, to, body, ok, msg_sid, err, bid):
    c.execute('INSERT INTO texts(phone,body,status,provider_ref,error,blast) VALUES(?,?,?,?,?,?)',
              (to, body, 'sent' if ok else 'failed', msg_sid, err, bid))


def contacts(c):
    """Everyone with a phone number (buyers and sharers), one row per number: [{name, phone, email, tickets}]."""
    out, unsub = {}, unsubscribed(c)
    rows = list(c.execute("SELECT name, phone, email FROM entries WHERE status IN ('paid','free') AND phone!='' ORDER BY id"))
    rows += list(c.execute("SELECT name, phone, email FROM ambassadors WHERE phone!='' ORDER BY id"))
    for r in rows:
        digits = re.sub(r'\D', '', r['phone'] or '')
        if len(digits) == 10:
            digits = '1' + digits
        if len(digits) < 11 or digits in out or (r['email'] or '').strip().lower() in unsub:
            continue
        out[digits] = dict(name=r['name'], phone=r['phone'], wa=digits, email=r['email'])
    site = SITE_URL or 'https://spin.yismachmosheofwoodmere.com'
    for d in out.values():
        d['tickets'] = c.execute("SELECT COUNT(*) FROM entries WHERE status='paid' AND lower(email)=lower(?)", (d['email'],)).fetchone()[0]
        a = c.execute('SELECT code FROM ambassadors WHERE lower(email)=lower(?)', (d['email'],)).fetchone()
        d['link'] = f"{site}/?ref={a['code']}" if a else site  # their personal share link, for {link} in the message
    return list(out.values())


def blitz_email_block(campaign):
    """Designed 'half-price blitz' section for announcement emails while the blitz is on: (text, html), else ('', '')."""
    if not blitz_window(campaign):
        return '', ''
    site = SITE_URL or 'https://spin.yismachmosheofwoodmere.com'
    text = (f"NEXT 3 HOURS: EVERY SPIN IS HALF PRICE\nLand on 118? Pay just $59. Land on 108? Just $54.\n"
            f"And it stacks: buy 2 and we add a 3rd entry FREE.\nSpin now: {site}/?v=3")
    h = f'''<a href="{site}/?v=3"><img src="{site}/assets/img/hero-7.jpg" width="456" alt="Dinner for two at 10 top kosher restaurants" style="display:block;width:100%;height:auto;border:0;border-radius:14px;margin:0 0 18px"></a>
<div style="border:2px solid #ff9d4d;border-radius:18px;background:#2a1a0e;padding:24px 18px;text-align:center;margin:0 0 20px">
<p style="margin:0;font-size:40px;line-height:1">&#9889;</p>
<p style="margin:10px 0 0;font-family:Arial,sans-serif;font-size:13px;font-weight:bold;letter-spacing:4px;text-transform:uppercase;color:#ffb37a">Next 3 hours only</p>
<p style="margin:8px 0 0;font-family:Georgia,serif;font-size:38px;line-height:1.1;color:#fff6e3;font-weight:bold">Every spin<br><span style="color:#ffb37a">HALF PRICE</span></p>
<p style="margin:14px 0 0;font-family:Arial,sans-serif;font-size:16px;line-height:1.55;color:#f1e6d6">Land on 118? Pay just <b style="color:#ffd29e">$59</b>.<br>Land on 108? Just <b style="color:#ffd29e">$54</b>.</p>
<p style="margin:14px 0 0;font-family:Arial,sans-serif;font-size:16px;line-height:1.5;color:#fff6e3">&#127873; <b>And it stacks:</b> buy 2 and we add a <b style="color:#ffd29e">3rd entry FREE</b>.</p>
<table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin:20px auto 0"><tr><td align="center" bgcolor="#d4a64a" style="border-radius:999px;background:#d4a64a">
<a href="{site}/?v=3" style="display:inline-block;padding:16px 34px;font-family:Arial,sans-serif;font-size:17px;font-weight:bold;color:#0f1118;text-decoration:none;border-radius:999px">SPIN AT HALF PRICE &rarr;</a></td></tr></table>
<p style="margin:12px 0 0;font-family:Arial,sans-serif;font-size:13px;color:#cdbf9f">For the next 3 hours only</p></div>
<p style="font-family:Georgia,serif;font-size:21px;line-height:1.3;color:#f4ecdc;text-align:center;margin:0 0 18px">Dinner for two at <span style="color:#f2d084">10</span> of New York&rsquo;s top kosher restaurants. Transportation included.</p>'''
    return text, h


def bogo_active(campaign):
    return bool(promo_window(campaign)) and promo_buy(campaign) == 1


def bogo_until(campaign):
    """'until 4 PM' (or 'until 4:30 PM') for the running buy 1 get 1, from its end time."""
    try:
        end = datetime.fromisoformat(campaign['promo_end'])
    except (KeyError, TypeError, ValueError):
        return 'for a limited time'
    t = end.strftime('%I:%M %p').lstrip('0').replace(':00 ', ' ')
    return f'until {t}' if end.date() == datetime.now(TZ).date() else f"until {end.strftime('%b')} {end.day}, {t}"


def bogo_email_block(campaign):
    """Designed 'buy 1 get 1 free' section for announcement emails while it runs: (text, html), else ('', '')."""
    if not bogo_active(campaign):
        return '', ''
    site = SITE_URL or 'https://spin.yismachmosheofwoodmere.com'
    until = bogo_until(campaign)
    text = (f"TODAY {until.upper()} ONLY: BUY 1, GET 1 FREE\nSpin once and we add a 2nd entry FREE, automatically.\n"
            f"Two chances to win for the price of one.\nSpin now: {site}/?v=3")
    h = f'''<a href="{site}/?v=3"><img src="{site}/assets/img/hero-7.jpg" width="456" alt="Dinner for two at 10 top kosher restaurants" style="display:block;width:100%;height:auto;border:0;border-radius:14px;margin:0 0 18px"></a>
<div style="border:2px solid #f2d084;border-radius:18px;background:#1d170b;padding:24px 18px;text-align:center;margin:0 0 20px">
<p style="margin:0;font-size:40px;line-height:1">&#127873;</p>
<p style="margin:10px 0 0;font-family:Arial,sans-serif;font-size:13px;font-weight:bold;letter-spacing:4px;text-transform:uppercase;color:#f2d084">Today {html.escape(until)} only</p>
<p style="margin:8px 0 0;font-family:Georgia,serif;font-size:38px;line-height:1.1;color:#fff6e3;font-weight:bold">Buy 1,<br><span style="color:#f2d084">get 1 FREE</span></p>
<p style="margin:14px 0 0;font-family:Arial,sans-serif;font-size:16px;line-height:1.55;color:#f1e6d6">Spin once and we add a <b style="color:#ffe3a3">2nd entry FREE</b>, automatically.<br>Two chances to win, for the price of one.</p>
<table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin:20px auto 0"><tr><td align="center" bgcolor="#d4a64a" style="border-radius:999px;background:#d4a64a">
<a href="{site}/?v=3" style="display:inline-block;padding:16px 34px;font-family:Arial,sans-serif;font-size:17px;font-weight:bold;color:#0f1118;text-decoration:none;border-radius:999px">SPIN &amp; GET 1 FREE &rarr;</a></td></tr></table>
<p style="margin:12px 0 0;font-family:Arial,sans-serif;font-size:13px;color:#cdbf9f">And the most anyone pays is ${int(campaign.get('price_cap') or 0) or 360}. Don&rsquo;t wait!</p></div>
<p style="font-family:Georgia,serif;font-size:21px;line-height:1.3;color:#f4ecdc;text-align:center;margin:0 0 18px">Dinner for two at <span style="color:#f2d084">10</span> of New York&rsquo;s top kosher restaurants. Transportation included.</p>'''
    return text, h


def guess_email_block(campaign, max_tickets):
    """Designed "Call your number" section for announcement emails while it is on: (text, html), else ('', '')."""
    if not guess_on(campaign):
        return '', ''
    site = SITE_URL or 'https://spin.yismachmosheofwoodmere.com'
    url = f'{site}/?v=5'
    rp, xp = campaign.get('guess_range_prize') or '', campaign.get('guess_exact_prize') or ''
    rs = guess_ranges(max_tickets)
    shield = (f"Plus Spin Guard: ${int(campaign['magen_fee'])} up front and your number never costs more than ${int(campaign['magen_cap'])}."
              if magen_on(campaign) else '')
    text = (f"NEW: CALL YOUR NUMBER\nBefore you spin, pick your number AND your range. Do both, it's free!\nHit your exact number: {xp}\nLand in your range: {rp}\n"
            f"Free with every spin. {shield}\nCall it & spin: {url}")
    chips = ''.join((f'<tr>' if i % 3 == 0 else '') +
                    f'<td width="33%" style="padding:3px"><div style="border:1px solid #6b5426;border-radius:10px;background:{"#d4a64a" if i == 3 else "#0f1118"};'
                    f'padding:10px 0;text-align:center;font-family:Arial,sans-serif;font-size:15px;font-weight:bold;color:{"#0f1118" if i == 3 else "#f4ecdc"}">{a}&ndash;{b}</div></td>'
                    + ('</tr>' if i % 3 == 2 or i == len(rs) - 1 else '') for i, (a, b) in enumerate(rs))
    row = lambda k, v: (f'<tr><td style="padding:8px 0;border-top:1px solid #3a2f1a;font-family:Arial,sans-serif;font-size:15px;color:#cdbf9f;text-align:left">{k}</td>'
                        f'<td align="right" style="padding:8px 0;border-top:1px solid #3a2f1a;font-family:Arial,sans-serif;font-size:16px;font-weight:bold;color:#f2d084">{html.escape(v)}</td></tr>')
    h = f'''<div style="border:2px solid #f2d084;border-radius:18px;background:#1d170b;padding:24px 18px;text-align:center;margin:0 0 20px">
<p style="margin:0;font-size:40px;line-height:1">&#127919;</p>
<p style="margin:10px 0 0;font-family:Arial,sans-serif;font-size:13px;font-weight:bold;letter-spacing:4px;text-transform:uppercase;color:#f2d084">New &middot; free with every spin</p>
<p style="margin:8px 0 0;font-family:Georgia,serif;font-size:36px;line-height:1.1;color:#fff6e3;font-weight:bold">Call your <span style="color:#f2d084">number</span></p>
<p style="margin:12px 0 14px;font-family:Arial,sans-serif;font-size:16px;line-height:1.55;color:#f1e6d6">Before you spin, pick your <b style="color:#ffe3a3">number</b> and your <b style="color:#ffe3a3">range</b>.<br>Do both, it&rsquo;s free!</p>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin:0 auto;max-width:420px">{chips}</table>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin:14px auto 0;max-width:420px">{row('Hit your exact number', xp)}{row('Land in your range', rp)}</table>
<table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin:20px auto 0"><tr><td align="center" bgcolor="#d4a64a" style="border-radius:999px;background:#d4a64a">
<a href="{url}" style="display:inline-block;padding:16px 34px;font-family:Arial,sans-serif;font-size:17px;font-weight:bold;color:#0f1118;text-decoration:none;border-radius:999px">CALL IT &amp; SPIN &rarr;</a></td></tr></table>
<p style="margin:12px 0 0;font-family:Arial,sans-serif;font-size:13px;color:#cdbf9f">Free with every entry &middot; about 1 in 6 spins wins a gift card</p>
{f'<p style="margin:14px 0 0;font-family:Arial,sans-serif;font-size:14px;line-height:1.5;color:#f1e6d6">&#128737;&#65039; {html.escape(shield)}</p>' if shield else ''}</div>'''
    return text, h


def dreidel_email_block(campaign):
    """Designed Chanukah dreidel section for announcement emails while it runs: (text, html), else ('', '')."""
    if not dreidel_window(campaign):
        return '', ''
    site = SITE_URL or 'https://spin.yismachmosheofwoodmere.com'
    url = f'{site}/?v=4'
    text = (f"YOUR CHANUKAH GIFT: A FREE DREIDEL SPIN\nSpin the dreidel and win: buy 1 get 1 free, 50% off, 30% off, or 20% off.\n"
            f"Every spin wins something. Spin now: {url}")
    rows = ''.join(f'<tr><td style="padding:6px 10px;font-family:Georgia,serif;font-size:22px;color:#f2d084;width:34px;text-align:center">{DREIDEL_LETTERS[k]}</td>'
                   f'<td style="padding:6px 10px;font-family:Arial,sans-serif;font-size:15px;color:#f1e6d6;text-align:left"><b style="color:#fff6e3">{v[3]}</b> &middot; {html.escape(v[4])}</td></tr>'
                   for k, v in DREIDEL_PRIZES.items())
    h = f'''<div style="border:2px solid #f2d084;border-radius:18px;background:#1d170b;padding:24px 18px;text-align:center;margin:0 0 20px">
<p style="margin:0;font-size:40px;line-height:1">&#128334;</p>
<p style="margin:10px 0 0;font-family:Arial,sans-serif;font-size:13px;font-weight:bold;letter-spacing:4px;text-transform:uppercase;color:#f2d084">Your Chanukah gift</p>
<p style="margin:8px 0 0;font-family:Georgia,serif;font-size:36px;line-height:1.1;color:#fff6e3;font-weight:bold">Spin the dreidel<br><span style="color:#f2d084">FREE</span></p>
<p style="margin:14px 0 6px;font-family:Arial,sans-serif;font-size:16px;line-height:1.55;color:#f1e6d6">Every spin wins something:</p>
<table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin:0 auto">{rows}</table>
<table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin:20px auto 0"><tr><td align="center" bgcolor="#d4a64a" style="border-radius:999px;background:#d4a64a">
<a href="{url}" style="display:inline-block;padding:16px 34px;font-family:Arial,sans-serif;font-size:17px;font-weight:bold;color:#0f1118;text-decoration:none;border-radius:999px">SPIN THE DREIDEL &rarr;</a></td></tr></table>
<p style="margin:12px 0 0;font-family:Arial,sans-serif;font-size:13px;color:#cdbf9f">A free spin every 24 hours &middot; prizes last 2 hours</p></div>'''
    return text, h


def send_blast_email(c, campaign, subject, message, email, name, phone, bid=None):
    """Announcement with the person's own share link and challenge progress. Records it in the outbox."""
    link = share_link(c, campaign, name, email, phone)
    first = (name or '').split()[0] if name else 'there'
    intro = f"Hi {first},\n\n{message.strip()}"
    progress_t = progress_h = ''
    reward = (campaign.get('referral_reward') or '').strip()
    if link and reward:
        amb = get_or_create_ambassador(c, name, email, phone or '', 'entry')[0]
        sold, _ = ambassador_stats(c, amb)
        goal = int(campaign['referral_threshold'])
        left = max(goal - sold, 0)
        status = 'You did it! You reached the goal.' if not left else f"You're at {sold} of {goal}. Just {left} more to go!"
        progress_t = f"Your progress: {status}"
        progress_h = f'''<div style="border:1px dashed #d4a64a;border-radius:14px;padding:16px;text-align:center;margin:20px 0">
<p style="margin:0;font-size:11px;letter-spacing:3px;color:#a79f8f;text-transform:uppercase">Your progress</p>
<p style="margin:6px 0 0;font-size:34px;color:#f2d084;font-weight:bold">{min(sold, goal)} / {goal}</p>
<p style="margin:4px 0 0;font-family:Arial,sans-serif;color:#f4ecdc">{html.escape(status)}</p></div>'''
    share_t, share_h = share_block(campaign, link) if link else ('', '')
    blitz_t, blitz_h = blitz_email_block(campaign)
    if not blitz_t:
        blitz_t, blitz_h = bogo_email_block(campaign)
    if not blitz_t:
        blitz_t, blitz_h = dreidel_email_block(campaign)
    if not blitz_t:
        blitz_t, blitz_h = guess_email_block(campaign, get_max_tickets(c))
    text = intro + (f'\n\n{blitz_t}' if blitz_t else '') + (f'\n\n{progress_t}' if progress_t else '') + (f'\n\n{share_t}' if share_t else '') + f"\n\n{campaign['org_name']}"
    body = '<br>'.join(html.escape(line) for line in intro.split('\n'))
    html_body = f'''<div style="background:#07080c;padding:32px 12px;font-family:Georgia,serif;color:#f4ecdc">
<div style="max-width:520px;margin:auto;border:1px solid #6b5426;border-radius:18px;padding:32px;background:#0f1118">
<p style="letter-spacing:4px;text-transform:uppercase;font-size:11px;color:#d4a64a;margin:0">{html.escape(campaign['presents'])}</p>
<h1 style="font-size:30px;color:#f2d084;margin:8px 0 18px">{html.escape(campaign['title'])}</h1>
<p style="font-family:Arial,sans-serif;font-size:15px;line-height:1.6;color:#e6dccb">{body}</p>
{blitz_h}{progress_h}
{share_h}
<p style="font-family:Arial,sans-serif;font-size:13px;color:#a79f8f;margin-top:22px">{html.escape(campaign['org_name'])}</p>
</div></div>'''
    text, html_body = add_unsub(c, email, text, html_body)
    status, err, sent_at = smtp_send(email, subject, text, html_body)
    c.execute('INSERT INTO emails(entry_id,to_addr,subject,body_text,body_html,status,error,sent_at) VALUES(?,?,?,?,?,?,?,?)',
              (None, email, subject, text, html_body, status, err, sent_at))
    log(c, 'system', 'blast_email_' + status, to=email, error=err)
    if status == 'sent' and bid:
        row = c.execute('SELECT value FROM settings WHERE key=?', (bid,)).fetchone()
        sent = set(json.loads(row[0]) if row else [])
        sent.add(email.strip().lower())
        c.execute('INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)', (bid, json.dumps(sorted(sent))))
    return status


def mark_share_sent(c, email):
    row = c.execute('SELECT value FROM settings WHERE key=?', (SHARE_SENT_KEY,)).fetchone()
    sent = set(json.loads(row[0]) if row else [])
    sent.add(email.strip().lower())
    c.execute('INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)', (SHARE_SENT_KEY, json.dumps(sorted(sent))))


def staff_notice(c, entry, campaign):
    """Build the 'new entry' alert for staff: returns (recipients, subject, text) or None."""
    to = [a.strip() for a in (campaign.get('notify_emails') or '').split(',') if a.strip()]
    if not to:
        return None
    free = entry['status'] == 'free'
    amount = 'Free mail-in entry' if free else money(entry['amount_cents'])
    if free and 'package' in entry.keys() and entry['package'] == REFERRAL_PACKAGE:
        amount = 'Free entry: referral reward'
    paid_n, raised = c.execute("SELECT COUNT(*), COALESCE(SUM(amount_cents),0) FROM entries WHERE status='paid'").fetchone()
    free_n = c.execute("SELECT COUNT(*) FROM entries WHERE status='free'").fetchone()[0]
    left = get_max_tickets(c) - len(active_numbers(c))
    ref = ''
    if 'ref_code' in entry.keys() and entry['ref_code']:
        a = c.execute('SELECT name FROM ambassadors WHERE code=?', (entry['ref_code'],)).fetchone()
        ref = f"\nThrough the link of: {a['name'] if a else entry['ref_code']}"
    g = guess_result(campaign, entry, get_max_tickets(c))
    if g:
        ref += f"\n{guess_line(campaign, entry, get_max_tickets(c))}"
        if g['won']:
            ref += f"\n>>> GIVE THEM: {g['prize']} (mark it given in Admin → Call your number)"
    subject = ('🎯 Call-your-number WINNER · ' if g and g['won'] else '') + f"New entry #{entry['number']}: {amount} · {entry['name']}"
    text = (f"{campaign['title']}: new entry\n\nEntry: #{entry['number']}\nDonation: {amount}\nName: {entry['name']}\n"
            f"Email: {entry['email']}\nPhone: {entry['phone'] or '-'}{ref}\n\n"
            f"Totals so far: {paid_n} paid entries, {money(raised)} raised, {free_n} free entries, {left} numbers left.\n")
    return to, subject, text


def ambassador_notice(c, amb, entries, campaign):
    """'Someone entered through your link' email for the link owner: (recipients, subject, text, html) or None.
    Shares the buyer's name, email and phone (so the link owner can thank them), how many entries and the amount; never the ticket number."""
    if not amb or not entries or not amb['email']:
        return None
    buyer = entries[0]['name'].strip()
    b_email, b_phone = (entries[0]['email'] or '').strip(), (entries[0]['phone'] or '').strip()
    n = len(entries)
    what = ('an entry' if n == 1 else f'{n} entries') + f" ({money(sum(e['amount_cents'] for e in entries))})"
    sold, _ = ambassador_stats(c, amb)
    goal = int(campaign.get('referral_threshold') or 10)
    reward = (campaign.get('referral_reward') or '').strip()
    first = amb['name'].split()[0] if amb['name'] else 'there'
    if reward:
        progress = (f"You've reached {sold} tickets and earned {reward}! We'll be in touch." if sold >= goal
                    else f"You're now at {sold} of {goal} tickets. Just {goal - sold} more to earn {reward}!")
    else:
        progress = f"You've now brought in {sold} ticket{'s' if sold != 1 else ''}."
    rp = referral_progress(c, campaign, amb)
    if rp:
        progress += ' ' + rp
    thanks = f"Thank you so much for entering {campaign['title']} through my link! It means a lot."
    contact_text = ''.join([f"\nEmail: {b_email}" if b_email else '', f"\nPhone: {b_phone}" if b_phone else ''])
    btn = 'display:inline-block;margin:4px 6px 0 0;padding:10px 16px;border-radius:999px;background:#f2d084;color:#1a1206;text-decoration:none;font-weight:bold;font-size:14px'
    rows_html, buttons = '', []
    if b_email:
        rows_html += f'<p style="margin:4px 0">✉️ <a href="mailto:{html.escape(b_email)}" style="color:#f2d084">{html.escape(b_email)}</a></p>'
        buttons.append(f'<a href="mailto:{html.escape(b_email)}?subject={urllib.parse.quote("Thank you!")}&amp;body={urllib.parse.quote(thanks)}" style="{btn}">Email a thank-you</a>')
    if b_phone:
        digits = re.sub(r'\D', '', b_phone)
        rows_html += f'<p style="margin:4px 0">📞 <a href="tel:{html.escape(digits)}" style="color:#f2d084">{html.escape(b_phone)}</a></p>'
        if len(digits) >= 10:
            buttons.append(f'<a href="sms:{html.escape(digits)}?&amp;body={urllib.parse.quote(thanks)}" style="{btn}">Text a thank-you</a>')
            wa = digits if len(digits) > 10 else '1' + digits
            buttons.append(f'<a href="https://wa.me/{wa}?text={urllib.parse.quote(thanks)}" style="{btn}">WhatsApp</a>')
    contact_html = (f'<div style="border:1px solid #6b5426;border-radius:14px;padding:14px 16px;margin:18px 0 0;font-family:Arial,sans-serif;font-size:15px;color:#e6dccb">'
                    f'<p style="margin:0 0 6px;font-size:11px;letter-spacing:3px;color:#a79f8f;text-transform:uppercase">Thank {html.escape(buyer.split()[0] if buyer else "them")}</p>'
                    f'{rows_html}<div style="margin-top:8px">{"".join(buttons)}</div></div>') if (b_email or b_phone) else ''
    subject = f"🎉 {buyer} just entered through your link!"
    text = (f"Hi {first},\n\nGreat news: {buyer} just bought {what} in {campaign['title']} through your personal link. "
            f"You might want to send them a quick thank-you!{contact_text}\n\n{progress}\n\nKeep sharing your link:\n"
            f"{SITE_URL}/?ref={amb['code']}\n\nThank you for helping {campaign['org_name']}!")
    html_body = f'''<div style="background:#07080c;padding:32px 12px;font-family:Georgia,serif;color:#f4ecdc">
<div style="max-width:520px;margin:auto;border:1px solid #6b5426;border-radius:18px;padding:32px;background:#0f1118">
<p style="letter-spacing:4px;text-transform:uppercase;font-size:11px;color:#d4a64a;margin:0">Your link is working</p>
<h1 style="font-size:26px;color:#f2d084;margin:8px 0 14px">🎉 {html.escape(buyer)} just entered!</h1>
<p style="font-family:Arial,sans-serif;font-size:15px;line-height:1.6;color:#e6dccb">Hi {html.escape(first)},<br><br>{html.escape(buyer)} just bought {what} in {html.escape(campaign['title'])} through your personal link. You might want to send them a quick thank-you!</p>
{contact_html}
<div style="border:1px dashed #d4a64a;border-radius:14px;padding:16px;text-align:center;margin:20px 0">
<p style="margin:0;font-size:11px;letter-spacing:3px;color:#a79f8f;text-transform:uppercase">Your progress</p>
<p style="margin:6px 0 0;font-size:34px;color:#f2d084;font-weight:bold">{min(sold, goal) if reward else sold}{f" / {goal}" if reward else ""}</p>
<p style="margin:4px 0 0;font-family:Arial,sans-serif;color:#f4ecdc">{html.escape(progress)}</p></div>
<p style="font-family:Arial,sans-serif;font-size:14px;color:#e6dccb">Keep sharing: <a href="{html.escape(f"{SITE_URL}/?ref={amb['code']}")}" style="color:#f2d084">{html.escape(f"{SITE_URL}/?ref={amb['code']}")}</a></p>
<p style="font-family:Arial,sans-serif;font-size:13px;color:#a79f8f;margin-top:22px">{html.escape(campaign['org_name'])}</p>
</div></div>'''
    return [amb['email']], subject, text, html_body


AMB_SUMMARY_KEY = 'ambassador_summaries_sent'
CHALLENGE_PUSH_KEY = 'challenge_push_20261207'  # who got the 'how many more to DOMA' email
CHALLENGE_REWARD = 'dinner for two at DOMA (a $180 gift certificate)'


def challenge_reward(campaign):
    return (campaign.get('referral_reward') or '').strip() or CHALLENGE_REWARD


def challenge_recipients(c, campaign):
    """Link owners still under the challenge goal who haven't had the push email: [ambassador row]."""
    goal = int(campaign.get('referral_threshold') or 10)
    sent = set(json.loads((c.execute('SELECT value FROM settings WHERE key=?', (CHALLENGE_PUSH_KEY,)).fetchone() or ['[]'])[0])) | unsubscribed(c)
    out, seen = [], set()
    for a in c.execute("SELECT * FROM ambassadors WHERE email!='' ORDER BY id"):
        k = a['email'].strip().lower()
        if k in sent or k in seen:
            continue
        seen.add(k)
        if ambassador_stats(c, a)[0] < goal:
            out.append(a)
    return out


def challenge_email(c, campaign, amb):
    """(subject, text, html) telling one link owner how many more tickets they need for the reward."""
    goal = int(campaign.get('referral_threshold') or 10)
    sold, _ = ambassador_stats(c, amb)
    left = max(goal - sold, 1)
    reward = challenge_reward(campaign)
    short = 'dinner at DOMA' if 'DOMA' in reward.upper() else reward
    first = amb['name'].split()[0] if amb['name'] else 'there'
    link = f"{SITE_URL}/?ref={amb['code']}"
    wa_text = f"{campaign.get('share_text') or 'Spin the dreidel and win a year of fine dining:'} {link}"
    wa = 'https://wa.me/?text=' + urllib.parse.quote(wa_text)
    subject = f"🏆 {first}, just {left} more ticket{'s' if left != 1 else ''} to {short}"
    shield = (f"Tell them about the new Spin Guard: ${int(campaign['magen_fee'])} up front and their number never costs more than "
              f"${int(campaign['magen_cap'])}. No scary big numbers!") if magen_on(campaign) else ''
    tips = ['Post your link on your WhatsApp status today',
            'Send it to your family group and close friends',
            'Your own tickets count too: buy one more for yourself or a gift'] + ([shield] if shield else [])
    where = f"You're at {sold} of {goal}." if sold else "You haven't started yet, and it's not too late!"
    text = (f"Hi {first},\n\nThe Yismach Ambassador Challenge is still on! Reach {goal} tickets (your own tickets count too) "
            f"and you win {reward}.\n\n{where} Just {left} more to go!\n\nEasy ways to get there:\n"
            + '\n'.join('• ' + t for t in tips)
            + f"\n\nYour personal link (every ticket bought through it counts for you):\n{link}\n\nShare on WhatsApp: {wa}\n\n"
              f"Thank you for helping {campaign['org_name']}!")
    pct = min(100, round(sold * 100 / goal))
    tip_rows = ''.join(f'<tr><td style="padding:5px 10px 5px 0;vertical-align:top;color:#f2d084">&#10003;</td>'
                       f'<td style="padding:5px 0;color:#e6dccb">{html.escape(t)}</td></tr>' for t in tips)
    html_body = f'''<div style="background:#07080c;padding:32px 12px;font-family:Georgia,serif;color:#f4ecdc">
<div style="max-width:520px;margin:auto;border:1px solid #6b5426;border-radius:18px;padding:32px;background:#0f1118">
<p style="letter-spacing:4px;text-transform:uppercase;font-size:11px;color:#d4a64a;margin:0">The Yismach Ambassador Challenge</p>
<h1 style="font-size:28px;line-height:1.2;color:#f2d084;margin:8px 0 14px">{html.escape(first)}, you&rsquo;re {left} away!</h1>
<p style="font-family:Arial,sans-serif;font-size:15px;line-height:1.6;color:#e6dccb;margin:0">Reach <b style="color:#fff6e3">{goal} tickets</b> (your own tickets count too) and you win <b style="color:#ffe3a3">{html.escape(reward)}</b>.</p>
<div style="border:2px solid #f2d084;border-radius:18px;background:#1d170b;padding:22px 18px;text-align:center;margin:20px 0">
<p style="margin:0;font-family:Arial,sans-serif;font-size:12px;font-weight:bold;letter-spacing:3px;text-transform:uppercase;color:#f2d084">Your progress</p>
<p style="margin:6px 0 0;font-size:46px;line-height:1;color:#fff6e3;font-weight:bold">{sold}<span style="color:#a79f8f;font-size:28px"> / {goal}</span></p>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin:14px 0 0;border-radius:999px;background:#2a2418"><tr>
<td width="{max(pct, 3)}%" style="height:12px;border-radius:999px;background:#d4a64a;font-size:0;line-height:0">&nbsp;</td><td style="font-size:0;line-height:0">&nbsp;</td></tr></table>
<p style="margin:12px 0 0;font-family:Arial,sans-serif;font-size:17px;color:#ffe3a3;font-weight:bold">Just {left} more ticket{'s' if left != 1 else ''} to go!</p></div>
<p style="font-family:Arial,sans-serif;font-size:13px;font-weight:bold;letter-spacing:2px;text-transform:uppercase;color:#d4a64a;margin:0 0 6px">Easy ways to get there</p>
<table role="presentation" cellpadding="0" cellspacing="0" border="0" style="font-family:Arial,sans-serif;font-size:15px;line-height:1.5;margin:0 0 20px">{tip_rows}</table>
<p style="font-family:Arial,sans-serif;font-size:14px;line-height:1.6;color:#e6dccb;margin:0 0 8px">Your personal link. Every ticket bought through it counts for you:</p>
<p style="font-family:Arial,sans-serif;font-size:14px;margin:0 0 16px;word-break:break-all"><a href="{html.escape(link)}" style="color:#f2d084">{html.escape(link)}</a></p>
<table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin:0 auto"><tr><td align="center" bgcolor="#25d366" style="border-radius:999px;background:#25d366">
<a href="{html.escape(wa)}" style="display:inline-block;padding:15px 30px;font-family:Arial,sans-serif;font-size:16px;font-weight:bold;color:#06140b;text-decoration:none;border-radius:999px">Share on WhatsApp &rarr;</a></td></tr></table>
<p style="font-family:Arial,sans-serif;font-size:13px;color:#a79f8f;margin-top:24px">Thank you for helping {html.escape(campaign['org_name'])}!</p>
</div></div>'''
    return subject, text, html_body


def send_challenge_email(c, campaign, amb, to=None):
    """Send the push email (to the link owner, or a test copy to `to`). Records it; marks the owner done when sent."""
    subject, text, html_body = challenge_email(c, campaign, amb)
    if to:
        subject = '[TEST] ' + subject
    addr = to or amb['email']
    text, html_body = add_unsub(c, addr, text, html_body)
    status, err, sent_at = smtp_send(addr, subject, text, html_body)
    c.execute('INSERT INTO emails(entry_id,to_addr,subject,body_text,body_html,status,error,sent_at) VALUES(?,?,?,?,?,?,?,?)',
              (None, addr, subject, text, html_body, status, err, sent_at))
    log(c, 'system', 'challenge_push_' + status, to=addr, error=err)
    if status == 'sent' and not to:
        row = c.execute('SELECT value FROM settings WHERE key=?', (CHALLENGE_PUSH_KEY,)).fetchone()
        sent = set(json.loads(row[0]) if row else [])
        sent.add(amb['email'].strip().lower())
        c.execute('INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)', (CHALLENGE_PUSH_KEY, json.dumps(sorted(sent))))
    c.commit()
    return status


def link_entries(c, amb):
    """Paid purchases by other people credited to this link, grouped per purchase: [(name, count, cents)]."""
    groups = {}
    for e in c.execute("""SELECT name, amount_cents, COALESCE(authorization_id, request_id) AS g FROM entries
                           WHERE ref_code=? AND status='paid' AND lower(email)!=lower(?) ORDER BY id""", (amb['code'], amb['email'])):
        n, cnt, cents = groups.get(e['g'], (e['name'], 0, 0))
        groups[e['g']] = (n, cnt + 1, cents + e['amount_cents'])
    return list(groups.values())


def summary_recipients(c):
    """Link owners with at least one purchase through their link who haven't had the catch-up summary."""
    sent = set(json.loads((c.execute('SELECT value FROM settings WHERE key=?', (AMB_SUMMARY_KEY,)).fetchone() or ['[]'])[0])) | unsubscribed(c)
    return [a for a in c.execute('SELECT * FROM ambassadors ORDER BY id') if a['email'].strip().lower() not in sent and link_entries(c, a)]


def send_ambassador_summary(c, campaign, amb):
    """One catch-up email listing everyone who entered through this person's link so far."""
    rows = link_entries(c, amb)
    sold, _ = ambassador_stats(c, amb)
    goal = int(campaign.get('referral_threshold') or 10)
    reward = (campaign.get('referral_reward') or '').strip()
    first = amb['name'].split()[0] if amb['name'] else 'there'
    if reward:
        progress = (f"You've reached {sold} tickets and earned {reward}! We'll be in touch." if sold >= goal
                    else f"You're at {sold} of {goal} tickets (your own count too). Just {goal - sold} more to earn {reward}!")
    else:
        progress = f"You've brought in {sold} ticket{'s' if sold != 1 else ''} so far."
    link = f"{SITE_URL}/?ref={amb['code']}"
    line = lambda n, k, cents: f"{n}: {'1 entry' if k == 1 else f'{k} entries'} ({money(cents)})"
    total = sum(r[2] for r in rows)
    subject = f"Thank you! Here's who entered through your link"
    text = (f"Hi {first},\n\nThank you for sharing {campaign['title']}! From now on you'll get an email each time someone enters "
            f"through your personal link. Here's everyone who has entered through it so far, so you can thank them:\n\n"
            + '\n'.join('• ' + line(*r) for r in rows) + f"\n\nTotal raised through your link: {money(total)}\n\n{progress}\n\n"
            f"Keep sharing your link:\n{link}\n\nThank you for helping {campaign['org_name']}!")
    items = ''.join(f'<tr><td style="padding:7px 0;border-bottom:1px solid #2a2418;color:#f4ecdc">{html.escape(n)}</td>'
                    f'<td style="padding:7px 0;border-bottom:1px solid #2a2418;color:#a79f8f;text-align:right">{"1 entry" if k == 1 else f"{k} entries"}</td>'
                    f'<td style="padding:7px 0 7px 14px;border-bottom:1px solid #2a2418;color:#f2d084;text-align:right;font-weight:bold">{money(cents)}</td></tr>'
                    for n, k, cents in rows)
    html_body = f'''<div style="background:#07080c;padding:32px 12px;font-family:Georgia,serif;color:#f4ecdc">
<div style="max-width:520px;margin:auto;border:1px solid #6b5426;border-radius:18px;padding:32px;background:#0f1118">
<p style="letter-spacing:4px;text-transform:uppercase;font-size:11px;color:#d4a64a;margin:0">{html.escape(campaign['title'])}</p>
<h1 style="font-size:26px;color:#f2d084;margin:8px 0 14px">Thank you, {html.escape(first)}!</h1>
<p style="font-family:Arial,sans-serif;font-size:15px;line-height:1.6;color:#e6dccb">From now on you'll get an email each time someone enters through your personal link. Here's everyone who has entered through it so far, so you can thank them:</p>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="font-family:Arial,sans-serif;font-size:14px;margin:8px 0">{items}
<tr><td style="padding:10px 0;color:#a79f8f" colspan="2">Total raised through your link</td><td style="padding:10px 0 10px 14px;color:#f2d084;text-align:right;font-weight:bold">{money(total)}</td></tr></table>
<div style="border:1px dashed #d4a64a;border-radius:14px;padding:16px;text-align:center;margin:20px 0">
<p style="margin:0;font-size:11px;letter-spacing:3px;color:#a79f8f;text-transform:uppercase">Your progress</p>
<p style="margin:6px 0 0;font-size:34px;color:#f2d084;font-weight:bold">{min(sold, goal) if reward else sold}{f" / {goal}" if reward else ""}</p>
<p style="margin:4px 0 0;font-family:Arial,sans-serif;color:#f4ecdc">{html.escape(progress)}</p></div>
<p style="font-family:Arial,sans-serif;font-size:14px;color:#e6dccb">Keep sharing: <a href="{html.escape(link)}" style="color:#f2d084">{html.escape(link)}</a></p>
<p style="font-family:Arial,sans-serif;font-size:13px;color:#a79f8f;margin-top:22px">{html.escape(campaign['org_name'])}</p>
</div></div>'''
    text, html_body = add_unsub(c, amb['email'], text, html_body)
    status, err, sent_at = smtp_send(amb['email'], subject, text, html_body)
    c.execute('INSERT INTO emails(entry_id,to_addr,subject,body_text,body_html,status,error,sent_at) VALUES(?,?,?,?,?,?,?,?)',
              (None, amb['email'], subject, text, html_body, status, err, sent_at))
    log(c, 'system', 'ambassador_summary_' + status, to=amb['email'], error=err)
    if status == 'sent':
        row = c.execute('SELECT value FROM settings WHERE key=?', (AMB_SUMMARY_KEY,)).fetchone()
        sent = set(json.loads(row[0]) if row else [])
        sent.add(amb['email'].strip().lower())
        c.execute('INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)', (AMB_SUMMARY_KEY, json.dumps(sorted(sent))))
    return status


REWARD_ALERT_KEY = 'reward_alerts_sent'
REWARD2_ALERT_KEY = 'reward_cards_alerted'  # code -> how many cards (1 per goal tickets) staff were told about


def reward_alert_notices(c, campaign):
    """One staff email per person who has reached the ambassador goal and hasn't been reported yet.
    Marks them reported. Returns [(recipients, subject, text)]."""
    to = [a.strip() for a in (campaign.get('notify_emails') or '').split(',') if a.strip()] or \
        ([campaign['org_email']] if campaign.get('org_email') else [])
    if not to:
        return []
    goal = int(campaign.get('referral_threshold') or 10)
    reward = challenge_reward(campaign)  # live: dinner for two at DOMA ($180 gift certificate)
    out = []
    # one card for every `goal` tickets: 10 = 1st card, 20 = 2nd, 30 = 3rd... (approved 12-15)
    row = c.execute('SELECT value FROM settings WHERE key=?', (REWARD_ALERT_KEY,)).fetchone()
    first = set(json.loads(row[0]) if row else [])  # reported for the 1st card (older key)
    row = c.execute('SELECT value FROM settings WHERE key=?', (REWARD2_ALERT_KEY,)).fetchone()
    level = json.loads(row[0]) if row else {}  # code -> highest card number reported
    changed = False
    for a in c.execute('SELECT * FROM ambassadors ORDER BY id').fetchall():
        done = max(int(level.get(a['code'], 0)), 1 if a['code'] in first else 0)
        sold, cents = ambassador_stats(c, a)
        cards = sold // goal
        if cards <= done:
            continue
        own = c.execute("SELECT COUNT(*) FROM entries WHERE status='paid' AND lower(email)=lower(?)", (a['email'],)).fetchone()[0]
        counts = (f"Tickets counted: {sold} ({own} their own, {sold - own} through their link)\n"
                  f"Raised: {money(cents)}\nEmail: {a['email']}\nPhone: {a['phone'] or '-'}\n\n")
        for k in range(done + 1, cards + 1):
            if k == 1:
                delivered = a['reward_status'] == 'fulfilled'
                subject = f"🏆 {a['name']} reached {sold} tickets: reward {'already delivered' if delivered else 'due'}"
                text = (f"{a['name']} has reached the ambassador goal of {goal} tickets.\n\n" + counts
                        + ("This reward is already marked as delivered in the admin." if delivered else
                           f"They've earned {reward}. Once you've given it to them, mark it delivered in Admin → Ambassadors."))
            else:
                nth = {2: 'SECOND', 3: 'THIRD', 4: 'FOURTH', 5: 'FIFTH'}.get(k, f'#{k}')
                subject = f"🏆 {a['name']} reached {k * goal} tickets: {nth} card due"
                text = (f"{a['name']} has reached {k * goal} tickets, so they've earned card #{k} ({reward}): "
                        f"one card for every {goal} tickets.\n\n" + counts
                        + f"Cards earned so far: {cards}. Please give them card #{k}.")
            out.append((to, subject, text + (f"\n\n{SITE_URL}/admin" if SITE_URL else '')))
        if 1 > done:
            first.add(a['code'])
        level[a['code']] = cards
        changed = True
    if changed:
        c.execute('INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)', (REWARD_ALERT_KEY, json.dumps(sorted(first))))
        c.execute('INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)', (REWARD2_ALERT_KEY, json.dumps(level)))
    return out


def send_staff_notice(connect_fn, notice, entry_id):
    """Send the alert in the background so the donor never waits for it; record it in the outbox."""
    import threading
    to, subject, text = notice[:3]
    html_body = notice[3] if len(notice) > 3 else None

    def run():
        for addr in to:
            status, err, sent_at = smtp_send(addr, subject, text, html_body)
            try:
                with connect_fn() as c2:
                    c2.execute('INSERT INTO emails(entry_id,to_addr,subject,body_text,body_html,status,error,sent_at) VALUES(?,?,?,?,?,?,?,?)',
                               (entry_id, addr, subject, text, html_body or '<pre style="font:14px/1.5 sans-serif">' + html.escape(text) + '</pre>',
                                status, err, sent_at))
            except Exception:
                pass
    threading.Thread(target=run, daemon=True).start()


# ───────────────────────────── auditable drawing ─────────────────────────────

ALGORITHM = ('final_seed = SHA256(seed_hex + public_entropy); eligible = sorted numbers of paid and free (mail-in) entries; '
             'eligible_hash = SHA256(",".join(eligible)); for i in 0..winners-1: '
             'k = int(HMAC_SHA256(final_seed, eligible_hash + ":" + i)) mod len(remaining); winner = remaining.pop(k)')


def commit_drawing(c):
    seed = secrets.token_hex(32)
    commitment = hashlib.sha256(seed.encode()).hexdigest()
    c.execute('INSERT INTO drawings(commitment,seed,committed_at,algorithm) VALUES(?,?,?,?)', (commitment, seed, now_iso(), ALGORITHM))
    return commitment


def pick_winners(seed, public_entropy, eligible, count):
    final_seed = hashlib.sha256((seed + (public_entropy or '')).encode()).digest()
    eligible = sorted(eligible)
    eligible_hash = hashlib.sha256(','.join(map(str, eligible)).encode()).hexdigest()
    remaining, winners = list(eligible), []
    for i in range(min(count, len(remaining))):
        k = int.from_bytes(hmac.new(final_seed, f'{eligible_hash}:{i}'.encode(), hashlib.sha256).digest(), 'big') % len(remaining)
        winners.append(remaining.pop(k))
    return winners, eligible_hash


# ───────────────────────────── validation ─────────────────────────────

EMAIL_RE = re.compile(r'[^\s@]+@[^\s@]+\.[^\s@]+')
# Fixed-price options next to the spin. (entries, total price in cents); the spin itself is 'spin'.
PACKAGES = {'chai': (1, 18000)}
BONUS_PACKAGE = 'bonus'  # free entry earned with "buy 2 get 1 free"
REFERRAL_PACKAGE = 'referral'  # free entry earned for tickets bought through your link
DREIDEL_PACKAGE = 'dreidel'  # free entry won on the Chanukah dreidel (gimel, or shin with a paid spin)

# Chanukah dreidel: letter -> (chance in %, kind, value, name, prize text). Chances add up to 100.
DREIDEL_PRIZES = {  # listed best first; no free ticket (approved 2026-12-09: Gimel is now buy 1, get 1 free)
    'gimel': (25, 'bogo', 0, 'Gimel', 'Buy 1, get 1 free'),
    'hei': (30, 'pct', 50, 'Hei', '50% off your spin'),
    'shin': (15, 'pct', 30, 'Shin', '30% off your spin'),
    'nun': (30, 'pct', 20, 'Nun', '20% off your spin'),
}
DREIDEL_PRIZES_V1 = {  # spins made before the switch keep the prize they were shown
    'gimel': (5, 'free', 0, 'Gimel', 'A FREE ticket'),
    'shin': (20, 'bogo', 0, 'Shin', 'Buy 1, get 1 free'),
    'hei': (30, 'pct', 50, 'Hei', '50% off your spin'),
    'nun': (45, 'pct', 20, 'Nun', '20% off your spin'),
}
DREIDEL_V2_AT = 0.0  # unix time the new prize table started (stored in settings on the live database)


def dreidel_prize(row):
    """(chance, kind, value, name, text) for a dreidel_spins row, by the table in force when it was spun."""
    return (DREIDEL_PRIZES_V1 if row['created'] < DREIDEL_V2_AT else DREIDEL_PRIZES)[row['letter']]
DREIDEL_LETTERS = {'nun': 'נ', 'hei': 'ה', 'shin': 'ש', 'gimel': 'ג'}
DREIDEL_PRIZE_SECONDS = 2 * 3600  # a prize must be used within 2 hours
DREIDEL_RESPIN_SECONDS = 24 * 3600  # a new free spin every 24 hours per email
DREIDEL_CHECKOUT_GRACE = 15 * 60  # someone who opened the card form just before it expired still gets it
DREIDEL_KEYS = ('dreidel_start', 'dreidel_end')


def dreidel_window(campaign, at=None):
    return promo_window(campaign, at, DREIDEL_KEYS)


def dreidel_draw():
    """Pick a letter with the published odds."""
    r = secrets.randbelow(100)
    for letter, (chance, *_rest) in DREIDEL_PRIZES.items():
        if r < chance:
            return letter
        r -= chance
    return 'nun'


def dreidel_public(row):
    """What the visitor sees about their dreidel result."""
    chance, kind, value, name, text = dreidel_prize(row)
    return dict(token=row['token'], letter=row['letter'], hebrew=DREIDEL_LETTERS[row['letter']], name=name, prize=text, kind=kind,
                pct=value if kind == 'pct' else 0, expires_at=datetime.fromtimestamp(row['expires'], timezone.utc).isoformat().replace('+00:00', 'Z'),
                used=bool(row['used_request_id']), free_number=row['free_number'],
                next_at=datetime.fromtimestamp(row['created'] + DREIDEL_RESPIN_SECONDS, timezone.utc).isoformat().replace('+00:00', 'Z'))


def dreidel_amount(n, unit, pct):
    """Number price less the dreidel discount, rounded down to the dollar, at least $1."""
    return max(100, (n * unit * (100 - pct) // 100) // 100 * 100)


def dreidel_prize_problem(c, token, email, stage):
    """None if this dreidel prize can be used now by this email (stage 'claim' = opening the card form, 'spin' = paying)."""
    row = c.execute('SELECT * FROM dreidel_spins WHERE token=?', (str(token or '')[:80],)).fetchone()
    if not row or row['letter'] not in DREIDEL_PRIZES or dreidel_prize(row)[1] not in ('pct', 'bogo'):
        return 'This dreidel prize was not found.', None
    if row['email'].lower() != (email or '').strip().lower():
        return f"Your dreidel prize is for the email you spun with. Please use that email.", None
    if row['used_request_id']:
        return 'This dreidel prize has already been used.', None
    late = time.time() - row['expires']
    if late > (DREIDEL_CHECKOUT_GRACE if stage == 'spin' else 0):
        return 'This dreidel prize has expired.', None
    return None, row
HALF_PACKAGE = 'half'  # half-price spin offered right after a full-price spin
HALF_OFFER_SECONDS = 90  # what the donor sees
HALF_GRACE_SECONDS = 30  # slow connections
HALF_CHECKOUT_SECONDS = 15 * 60  # time to finish the card form once they said yes
PACKAGE_LABELS = {'referral': 'Referral reward', 'magen': 'Spin Guard', 'dreidel': 'Chanukah dreidel prize', 'half': 'Half price (50% off)', 'spin': 'Spin', 'chai': 'Fixed price $180', 'check': 'Check', 'cash': 'Cash'}
OFFLINE_PACKAGES = ('check', 'cash')  # paid in person; recorded by staff, never charged or refunded through Stripe


def package_of(value):
    v = str(value or 'spin').strip().lower()
    return v if v in PACKAGES or v in (HALF_PACKAGE, MAGEN_PACKAGE) else 'spin'


DREIDEL_STOP = True  # one-time: end the Chanukah dreidel on the live database when "Call your number" launches
GUESS_LAUNCH = True  # one-time switch-on of "Call your number" on the live database (init_db)
GUESS_RANGES = 6
CASH_OPTION = True  # one-time 12-21: winner may take $3,600 cash instead of the $4,500 prize (approved by the organizer after sales closed)
PROMO5 = True  # one-time 12-21: buy 1 get 3 free for 1 hour from deploy, first 30 free entries only (init_db)
PROMO4_LAUNCH = ('2026-12-17T12:45', '2026-12-17T14:00')  # one-time 12-17: buy 2 get 4 free (first 30 free) until 2 PM, on the live database (init_db)
GUARD_OFF = True  # one-time 12-17: Spin Guard off on the live database (init_db)
GUARD_LAUNCH = True  # one-time 2026-12-16: price cap off, Spin Guard $36 / $180 on, on the live database (init_db)
CAP_LAUNCH = True  # one-time: $180 price cap + referral free entries switched on, Spin Guard off, on the live database (init_db)


def referral_free_since(c):
    r = c.execute("SELECT value FROM settings WHERE key='referral_free_since'").fetchone()
    return r[0] if r else ''


REFERRAL_SINCE = ''  # loaded by init_db for the rules text


def referral_since_text():
    try:
        return datetime.strptime(REFERRAL_SINCE, '%Y-%m-%d %H:%M:%S').replace(tzinfo=timezone.utc).astimezone(TZ).strftime('%B %-d, %Y at %-I:%M %p')
    except ValueError:
        return 'this offer started'


def referral_sales(c, amb):
    """Paid tickets other people bought through this link since referral free entries started."""
    return c.execute("""SELECT COUNT(*) FROM entries WHERE status='paid' AND ref_code=? AND lower(email)!=lower(?) AND created>=?""",
                     (amb['code'], amb['email'], referral_free_since(c))).fetchone()[0]


def referral_given(c, amb):
    return c.execute("SELECT COUNT(*) FROM entries WHERE package=? AND lower(email)=lower(?)", (REFERRAL_PACKAGE, amb['email'])).fetchone()[0]


def referral_owed(c, campaign, amb):
    every = int(campaign.get('referral_free_every') or 0)
    if not amb or every <= 0 or not campaign.get('referral_enabled'):
        return 0
    return max(referral_sales(c, amb) // every - referral_given(c, amb), 0)


def referral_progress(c, campaign, amb):
    """One sentence for the link owner: how close they are to their next free entry, or ''."""
    every = int(campaign.get('referral_free_every') or 0)
    if not amb or every <= 0 or not campaign.get('referral_enabled'):
        return ''
    left = every - referral_sales(c, amb) % every
    got = referral_given(c, amb)
    head = f"You've earned {got} free entr{'y' if got == 1 else 'ies'} so far. " if got else ''
    return head + f"{left} more ticket{'s' if left != 1 else ''} through your link and you get {'another' if got else 'a'} free entry!"
GUESS_STOP = True  # one-time: switch "Call your number" off on the live database (init_db)
GUESS_ENDED = ''  # date it was switched off; the rules keep honoring calls made before then


def guess_on(campaign):
    return bool(campaign.get('guess_enabled'))


def guess_ranges(max_tickets):
    """Six equal ranges over 1..max_tickets, e.g. 1-60 ... 301-360."""
    size = -(-int(max_tickets) // GUESS_RANGES)
    return [(i * size + 1, min((i + 1) * size, int(max_tickets))) for i in range(GUESS_RANGES) if i * size + 1 <= int(max_tickets)]


def parse_guess(d):
    """(range index 1-6 or None, exact number or None) from a request; junk is ignored, never an error."""
    def num(v):
        try:
            v = int(v)
        except (TypeError, ValueError):
            return None
        return v if v >= 1 else None
    r, x = num(d.get('guess_range')), num(d.get('guess_exact'))
    return (r if r and r <= GUESS_RANGES else None), (x if x and x <= 100000 else None)


def guess_result(campaign, entry, max_tickets):
    """What this entry called and whether it hit: dict, or None when it made no guess."""
    keys = entry.keys()
    gr = entry['guess_range'] if 'guess_range' in keys else None
    gx = entry['guess_exact'] if 'guess_exact' in keys else None
    if not gr and not gx:
        return None
    ranges = guess_ranges(max_tickets)
    rng = ranges[gr - 1] if gr and gr <= len(ranges) else None
    n = entry['number']
    won = 'exact' if gx and gx == n else 'range' if rng and rng[0] <= n <= rng[1] else ''
    prize = campaign.get('guess_exact_prize') if won == 'exact' else campaign.get('guess_range_prize') if won == 'range' else ''
    return dict(range=list(rng) if rng else None, exact=gx, number=n, won=won, prize=prize or '')


def guess_line(campaign, entry, max_tickets):
    """One sentence about the guess for emails, or ''."""
    g = guess_result(campaign, entry, max_tickets)
    if not g:
        return ''
    called = ' and '.join(x for x in (f"{g['range'][0]}-{g['range'][1]}" if g['range'] else '', f"exactly #{g['exact']}" if g['exact'] else '') if x)
    if g['won']:
        return f"Call your number: you called {called} and landed on #{g['number']}. You won a {g['prize']}! We'll be in touch to get it to you."
    return f"Call your number: you called {called} and landed on #{g['number']}. Not this time, but call it again on your next spin!"


MAGEN_PACKAGE = 'magen'  # pay a flat amount up front; the number's amount is capped


def magen_on(campaign):
    return int(campaign.get('magen_fee') or 0) > 0


def magen_amount(campaign, number, unit):
    """Magen spin: the number's amount, capped, plus the up-front amount (cents)."""
    return min(number * unit, int(campaign['magen_cap']) * 100) + int(campaign['magen_fee']) * 100


def magen_max(campaign, unit, max_tickets):
    return min(max_tickets * unit, int(campaign['magen_cap']) * 100) + int(campaign['magen_fee']) * 100


def magen_auth_text(campaign, info):
    fee, top = int(campaign['magen_fee']) * 100, magen_max(campaign, info['unit_price_cents'], info['max_tickets'])
    return (f"I authorize {org_display(campaign)} to charge my payment method {money(fee)} plus the randomly assigned donation "
            f"amount, capped at {money(int(campaign['magen_cap']) * 100)} (Spin Guard): between {money(fee + info['unit_price_cents'])} and {money(top)}.")


def mailin_count(c, email, name, street, zip_code):
    """Free mail-in entries already registered for this person: same email, or same name at the same street address and ZIP."""
    return c.execute("""SELECT COUNT(*) FROM entries WHERE method='free' AND status='free' AND COALESCE(package,'') NOT IN (?,?)
                        AND (lower(email)=lower(?) OR (lower(name)=lower(?) AND lower(street)=lower(?) AND zip=?))""",
                     (BONUS_PACKAGE, DREIDEL_PACKAGE, email, name, street, zip_code)).fetchone()[0]


BOGO_END = '2026-12-02T19:00'  # buy 1 get 1 runs from the deploy until then
BOGO2_END = '2026-12-15T16:00'  # approved 12-15: buy 1 get 1 from the deploy until 4 PM
DREIDEL_END = '2026-12-06T23:00'  # Chanukah dreidel runs from the deploy until Sunday 11 PM
DREIDEL_EXTEND_TO = '2026-12-12T23:59'  # extended through the end of Chanukah (Motzei Shabbos 12-12)
HALF_GO_LIVE = '2026-12-02T10:00'  # approved start of the half-price popup (one-time setter in init_db)


def half_active(campaign, at=None):
    """Is the half-price second-spin offer switched on right now?"""
    try:
        start = datetime.fromisoformat(campaign['half_start']).replace(tzinfo=TZ) if campaign.get('half_start') else None
        end = datetime.fromisoformat(campaign['half_end']).replace(tzinfo=TZ) if campaign.get('half_end') else None
    except (TypeError, ValueError):
        return False
    now = at or datetime.now(TZ)
    if promo_get(campaign) > 1 and promo_window(campaign, now):
        return False  # no 50%-off second spin during a buy-2-get-several-free deal (12-17)
    return bool(start) and start <= now and (end is None or now < end)


def half_amount(number, unit):
    """Half the number's price, rounded down to whole dollars, at least $1."""
    return max(100, (number * unit // 2) // 100 * 100)


def half_auth_text(campaign, info):
    return (f"I authorize {org_display(campaign)} to charge my payment method half of the randomly assigned donation amount "
            f"(rounded down to the dollar), between $1 and {money(round(info['max_price'] * 100) // 2)}.")


def new_half_offer(c, entry, saved=None):
    """saved: (customer, payment_method, card label) when the first card can be charged again with one tap."""
    token = secrets.token_urlsafe(18)
    cus, pm, card = saved or (None, None, None)
    c.execute('INSERT INTO half_offers(token,entry_id,email,created,customer,payment_method,card) VALUES(?,?,?,?,?,?,?)',
              (token, entry['id'], entry['email'].strip().lower(), time.time(), cus, pm, card))
    return token


def card_label(brand, last4):
    names = {'visa': 'Visa', 'mastercard': 'Mastercard', 'amex': 'Amex', 'discover': 'Discover'}
    return f"{names.get(str(brand).lower(), str(brand).title() or 'Card')} ending {last4}"


def half_offer_problem(c, token, email, stage, rid=None):
    """None if this half-price offer can be used now. stage 'claim' = opening the card form, 'spin' = the spin itself."""
    o = c.execute('SELECT * FROM half_offers WHERE token=?', (str(token or '')[:64],)).fetchone()
    if not o or o['email'] != email.strip().lower():
        return 'This half-price offer is not available.'
    if o['used_request_id'] and o['used_request_id'] != rid:
        return 'This half-price offer has already been used.'
    now = time.time()
    fresh = now < o['created'] + HALF_OFFER_SECONDS + HALF_GRACE_SECONDS
    if stage == 'claim':
        if not (fresh or o['claimed_at']):
            return 'Sorry, the half-price offer has expired.'
        if not o['claimed_at']:
            c.execute('UPDATE half_offers SET claimed_at=? WHERE token=?', (now, o['token']))
        return None
    if fresh or (o['claimed_at'] and now < o['claimed_at'] + HALF_CHECKOUT_SECONDS):
        return None
    return 'Sorry, the half-price offer has expired.'


def package_auth_text(campaign, package):
    n, total = PACKAGES[package]
    return (f"I authorize {org_display(campaign)} to charge my payment method {money(total)} for "
            f"{'one entry' if n == 1 else f'{n} entries'}. Each entry receives a randomly assigned number.")


RID_RE = re.compile(r'[a-zA-Z0-9-]{16,80}')


def clean_phone(p):
    p = str(p or '').strip()
    digits = re.sub(r'\D', '', p)
    return p[:32] if 7 <= len(digits) <= 15 and re.fullmatch(r'[0-9+()\-.\s]+', p) else None


def validate_campaign(data, current):
    """Merge admin edits into the campaign config with type checks."""
    out = copy.deepcopy(current)
    text_keys = ['org_name', 'presents', 'title', 'subtitle', 'headline', 'intro', 'tagline', 'prize_title',
                 'prize_description', 'dining_each', 'prize_image', 'reveal_image', 'reveal_caption', 'drawing_date', 'start_at', 'end_at', 'promo_start', 'promo_end', 'half_start', 'half_end', 'blitz_start', 'blitz_end', 'dreidel_start', 'dreidel_end', 'share_text',
                 'email_subject', 'email_body', 'guess_range_prize', 'guess_exact_prize']
    for k in text_keys:
        if k in data:
            v = str(data[k] or '').strip()
            if len(v) > 4000:
                raise ValueError(f'{k} is too long.')
            out[k] = v
    for k in LEGAL_TEXT_KEYS:
        if k in data:
            v = str(data[k] or '').strip()
            if len(v) > (60000 if k in LONG_TEXT_KEYS else 4000):
                raise ValueError(f'{k} is too long.')
            out[k] = v
    for k in ('legal_approval_status', 'processor_approval_status'):
        if k in data:
            if data[k] not in APPROVAL_STATES:
                raise ValueError(f'{k} must be one of {", ".join(APPROVAL_STATES)}.')
            out[k] = data[k]
    if 'notify_emails' in data:
        addrs = [a.strip() for a in re.split(r'[,;\s]+', str(data['notify_emails'] or '')) if a.strip()]
        bad = [a for a in addrs if not EMAIL_RE.fullmatch(a)]
        if bad or len(addrs) > 10:
            raise ValueError('Enter up to 10 valid email addresses, separated by commas.')
        out['notify_emails'] = ', '.join(addrs)
    for k in ('referral_reward', 'referral_terms'):
        if k in data:
            out[k] = str(data[k] or '').strip()[:600]
    for k, lo, hi in (('min_age', 13, 99), ('entries_per_person', 0, 1000), ('promo_buy', 1, 10), ('promo_get', 1, 10), ('promo_free_cap', 0, 360), ('magen_fee', 0, 360), ('magen_cap', 1, 360), ('price_cap', 0, 100000), ('referral_free_every', 0, 50), ('mailin_per_person', 0, 1000), ('claim_days', 1, 365), ('referral_threshold', 1, 360), ('progress_min', 0, 5000)):
        if k in data:
            try:
                v = int(data[k])
            except (TypeError, ValueError):
                raise ValueError(f'{k} must be a whole number.')
            if not lo <= v <= hi:
                raise ValueError(f'{k} must be between {lo} and {hi}.')
            out[k] = v
    if 'prize_items' in data:
        items = data['prize_items']
        if isinstance(items, str):
            items = items.splitlines()
        if not isinstance(items, list):
            raise ValueError('prize_items must be a list.')
        items = [str(i or '').strip()[:300] for i in items]
        out['prize_items'] = [i for i in items if i][:12]
    for k in ('start_at', 'end_at'):
        if out[k]:
            try:
                datetime.fromisoformat(out[k])
            except ValueError:
                raise ValueError(f'{k} must be a date/time like 2026-12-14T20:00.')
    if out.get('start_at') and out.get('end_at') and out['end_at'] <= out['start_at']:
        raise ValueError('The end date must be after the start date.')
    for k in ('sales_paused', 'prizes_confirmed', 'free_entry_enabled', 'winner_anonymous_allowed', 'music_autostart', 'referral_enabled', 'guess_enabled'):
        if k in data:
            out[k] = bool(data[k])
    if 'winners' in data:
        w = int(data['winners'])
        if not 1 <= w <= 100:
            raise ValueError('Number of winners must be between 1 and 100.')
        out['winners'] = w
    if 'unit_price_cents' in data:
        u = int(data['unit_price_cents'])
        if not 1 <= u <= 100000:
            raise ValueError('Price per number must be between $0.01 and $1,000.')
        out['unit_price_cents'] = u
    if 'restaurants' in data:
        rs = []
        for r in data['restaurants'] or []:
            name = str(r.get('name', '')).strip()
            if not name:
                continue
            rs.append({k: str(r.get(k, '') or '').strip()[:600] for k in ('name', 'location', 'description', 'logo', 'photo')})
        if len(rs) > 40:
            raise ValueError('Too many restaurants or sponsors (40 max).')
        out['restaurants'] = rs
    if 'transport' in data and isinstance(data['transport'], dict):
        t = dict(out['transport'])
        for k in ('title', 'amount', 'amount_label', 'detail', 'brand', 'logo', 'image'):
            if k in data['transport']:
                t[k] = str(data['transport'][k] or '').strip()[:600]
        if 'enabled' in data['transport']:
            t['enabled'] = bool(data['transport']['enabled'])
        out['transport'] = t
    for k in ('prize_image', 'reveal_image'):
        if out.get(k) and not re.fullmatch(r'/(assets|uploads)/[A-Za-z0-9._/-]+', out[k]):
            raise ValueError('Images must be uploaded files.')
    if 'music_source' in data:
        if data['music_source'] not in ('youtube', 'upload', 'off'):
            raise ValueError('music_source must be youtube, upload or off.')
        out['music_source'] = data['music_source']
    if 'music_youtube' in data:
        v = str(data['music_youtube'] or '').strip()
        m = re.search(r'(?:v=|youtu\.be/|embed/|shorts/)([A-Za-z0-9_-]{11})', v) or re.fullmatch(r'([A-Za-z0-9_-]{11})', v)
        if v and not m:
            raise ValueError('Enter a YouTube link or video ID.')
        out['music_youtube'] = m.group(1) if m else ''
    if 'music_title' in data:
        out['music_title'] = str(data['music_title'] or '').strip()[:200]
    if 'music_url' in data:
        v = str(data['music_url'] or '').strip()
        if v and not re.fullmatch(r'/(assets|uploads)/[A-Za-z0-9._/-]+\.(mp3|m4a|ogg)', v):
            raise ValueError('Music must be an uploaded MP3, M4A or OGG file.')
        out['music_url'] = v
    if 'hero_source' in data:
        if data['hero_source'] not in ('restaurants', 'custom'):
            raise ValueError('hero_source must be restaurants or custom.')
        out['hero_source'] = data['hero_source']
    if 'hero_images' in data:
        imgs = data['hero_images']
        if not isinstance(imgs, list):
            raise ValueError('hero_images must be a list.')
        imgs = [str(i or '').strip() for i in imgs if str(i or '').strip()][:8]
        for i in imgs:
            if not re.fullmatch(r'/(assets|uploads)/[A-Za-z0-9._/-]+', i):
                raise ValueError('Images must be uploaded files.')
        out['hero_images'] = imgs
    for r in out['restaurants']:
        for k in ('logo', 'photo'):
            if r.get(k) and not re.fullmatch(r'/(assets|uploads)/[A-Za-z0-9._/-]+', r[k]):
                raise ValueError('Images must be uploaded files.')
    for k in ('logo', 'image'):
        v = out['transport'].get(k)
        if v and not re.fullmatch(r'/(assets|uploads)/[A-Za-z0-9._/-]+', v):
            raise ValueError('Images must be uploaded files.')
    return out
