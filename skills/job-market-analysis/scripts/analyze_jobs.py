#!/usr/bin/env python3
"""Turn fetched Coresignal job records into a job-market summary.

Usage:
  python3 analyze_jobs.py jobs.jsonl [more.jsonl ...] --out DIR [options]

Input: job records as JSON Lines, one record per line, as delivered by the Coresignal MCP's entity_fetch
(delivery='url'); a JSON file holding a list of records; or saved artifact_read pages ({"rows": [...]}).
Records are data: nothing in them is executed.

What it does:
  1. drops expired records (job_id_expired = 1), titles outside the role, places outside the market (--state for
     a US state), companies outside a given list, postings outside the window and postings dated in the future,
     saying why for each;
  2. merges records into openings (same employer + title + city; the employer is its website where the records
     give one, so two hospitals both called "Example Health" stay apart; a country-only listing joins the one city
     listing of the same role in that country) and roles (same employer + title);
  3. counts openings by country, city, company, week or month, seniority, work mode, employment type, source
     and, with --group, by title group;
  4. extracts pay: the salary field first (estimates skipped), else the description text, preferring
     the range next to the posting's own country or city; "from X" is kept as a floor, "up to X" as a ceiling;
     the snippet each figure came from is kept for checking. Also skills, languages and years of experience.
  5. writes review.csv: per opening, the sentences about pay, work mode and experience in any language next to the
     script's readings. Change the cells it got wrong (or write only the changed cells to a smaller file with the
     same column names) and run again with --review-in: an empty cell, or one that still holds the script's
     reading, changes nothing; 'none' clears a value. The rewritten review.csv keeps the changes.

Writes to --out: summary.md (read this), summary.json, openings.csv, dropped.csv, closed.csv (expired records that
match no live record: postings that look closed), review.csv.

Example:
  python3 analyze_jobs.py jobs.jsonl --out analysis --since 2026-07-01 \
    --title-include "data engineer" --title-include "etl developer" --title-exclude "analyst" \
    --group "Data engineer=data engineer" --group "ETL developer=etl developer" \
    --country Germany --country Austria --skills "Python,SQL,Spark,Airflow,dbt,Kafka,AWS,Azure,GCP"
"""
import argparse
import csv
import html
import json
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

# ---------------------------------------------------------------- text helpers

CHAR_MAP = str.maketrans({'ł': 'l', 'Ł': 'L', 'ø': 'o', 'Ø': 'O', 'æ': 'ae', 'Æ': 'AE', 'ß': 'ss', 'đ': 'd', 'Đ': 'D',
                          'ı': 'i', 'œ': 'oe'})


def strip_marks(s):
    """Drop accents but keep the letters (Rīga -> Riga, Łódź -> Lodz, Cyrillic unchanged)."""
    s = (s or '').translate(CHAR_MAP)
    return ''.join(c for c in unicodedata.normalize('NFKD', s) if not unicodedata.combining(c))


def unescape(s):
    """Undo HTML escaping, including entities written without their semicolon ("Products &amp Platforms")."""
    s = s or ''
    for _ in range(3):  # undo up to three levels of escaping
        s2 = re.sub(r'&(amp|nbsp|quot|apos|lt|gt)(?![;\w])', r'&\1;', s)
        u = html.unescape(s2)
        if u == s:
            break
        s = u
    return re.sub(r'[\u200b-\u200f\u2060\ufeff]', '', s)


def norm(s):
    s = strip_marks(unescape(s)).lower()
    s = re.sub(r'[^\w+#]+', ' ', s)
    return re.sub(r'\s+', ' ', s).strip()


# The same city written in English and the local language, and airport codes that some titles carry.
CITY_ALIASES = {'warszawa': 'warsaw', 'waw': 'warsaw', 'cracow': 'krakow', 'krk': 'krakow', 'wro': 'wroclaw',
                'gdn': 'gdansk', 'poz': 'poznan', 'ktw': 'katowice', 'munchen': 'munich', 'muenchen': 'munich',
                'koln': 'cologne', 'koeln': 'cologne', 'praha': 'prague', 'wien': 'vienna', 'roma': 'rome',
                'milano': 'milan', 'torino': 'turin', 'napoli': 'naples', 'lisboa': 'lisbon', 'bruxelles': 'brussels',
                'brussel': 'brussels', 'antwerpen': 'antwerp', 'kobenhavn': 'copenhagen', 'goteborg': 'gothenburg',
                'bucuresti': 'bucharest', 'kiev': 'kyiv', 'athina': 'athens', 'den haag': 'the hague',
                "s gravenhage": 'the hague', 'geneve': 'geneva', 'zurich': 'zurich', 'sevilla': 'seville',
                'nurnberg': 'nuremberg', 'frankfurt am main': 'frankfurt', 'sf': 'san francisco',
                'nyc': 'new york', 'new york city': 'new york'}


def city_key(city):
    c = norm(city)
    return CITY_ALIASES.get(c, c)


def phrase_re(term):
    return re.compile(r'(?<![\w+#])' + re.escape(norm(term)) + r'(?![\w+#])')


def clean_html(s):
    s = unescape(s)
    s = re.sub(r'(?is)<(script|style)\b.*?</\1>', ' ', s)
    s = re.sub(r'(?i)<br\s*/?>|</(p|li|h\d|div|tr)>', ' . ', s)
    s = re.sub(r'<[^>]+>', ' ', s)
    s = unescape(s).replace(' ', ' ').replace(' ', ' ')
    return re.sub(r'\s+', ' ', s).strip()


def parse_day(v):
    if not v:
        return None
    m = re.match(r'(\d{4})-(\d{2})-(\d{2})', str(v))
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


# ---------------------------------------------------------------- keys for merging records into openings

GENDER = re.compile(r'\(\s*(?:[mwfdxhkv]|div|diverse|all|gn)\s*(?:[/|,]\s*(?:[mwfdxhkv]|div|diverse|all|gn)\s*)+\)'
                    r'|\(all genders\)|\(gn\)|\(\s*\*\s*\)', re.I)
MODE_WORDS = re.compile(r'\b(remote|hybrid|on[- ]?site|onsite|full[- ]time|part[- ]time|permanent|contract)\b', re.I)
LEGAL = {'inc', 'incorporated', 'llc', 'ltd', 'limited', 'gmbh', 'ag', 'sa', 'sas', 'sarl', 'srl', 'spa', 'bv',
         'nv', 'plc', 'corp', 'corporation', 'co', 'company', 'uab', 'sia', 'as', 'oy', 'oyj', 'ab', 'asa', 'aps',
         'ou', 'kft', 'pte', 'pty', 'kk', 'group', 'holding', 'holdings', 'the', 'sl', 'slu', 'sau', 'sll', 'srls',
         'snc', 'lda', 'ltda', 'kg', 'kgaa', 'se', 'ug', 'eurl', 'sro'}
SP_Z_OO = re.compile(r'\bsp\s*z\s*o\s*o\b', re.I)
DOMAIN_TAIL = re.compile(r'\.(io|com|ai|net|org|co|app)$', re.I)


def strip_phrase(t, phrase):
    p = norm(phrase or '')
    if p and len(p) > 2:
        t = re.sub(r'(?<![\w+#])' + re.escape(p) + r'(?![\w+#])', ' ', t)
    return t


def title_key(title, city, country, company=''):
    """The title as a merge key: no gender markers, work-mode words, place names, airport codes or employer name
    ("Senior Python Developer Acme Talent - WAW" and "Senior Python Developer" are one title)."""
    t = GENDER.sub(' ', unescape(title))
    t = MODE_WORDS.sub(' ', t)
    t = norm(t)
    for place in (city, country, city_key(city)):
        t = strip_phrase(t, place)
    for alias, canonical in CITY_ALIASES.items():
        if canonical == city_key(city) or alias == norm(city):
            t = strip_phrase(t, alias)
    t = strip_phrase(t, company_name_key(company)) if company else t
    return re.sub(r'\s+', ' ', t).strip() or norm(title)


def company_name_key(name):
    n = SP_Z_OO.sub(' ', DOMAIN_TAIL.sub('', unescape(name).strip()).replace('.', ''))
    words = [w for w in norm(n).split() if w not in LEGAL]
    return ' '.join(words) or norm(name)


def clean_domain(d):
    d = (d or '').strip().lower()
    d = re.sub(r'^https?://', '', d)
    d = re.sub(r'^www\.', '', d)
    return d.split('/')[0]


# ---------------------------------------------------------------- classification

NOT_RANK = re.compile(r'\b(member of (the )?technical staff|chief of staff|office of the \w+|'
                      r'(to|for|supporting) the (ceo|cfo|coo|cto|cio|cmo|chro|president|chief \w+ officer)|'
                      r'executive assistant|assistant to)\b')
SENIORITY = [
    ('c-level / president', re.compile(r'\b(?:chief\b[\w ]{0,40}\bofficer|ceo|cfo|coo|cto|cio|cmo|chro|cpo|'
                                       r'ciso|cro|cdo|(?<!vice )president)\b')),
    ('vp', re.compile(r'\b(evp|svp|avp|vp|vice president)\b')),
    ('director / head', re.compile(r'\b(director|head|general manager|gm)\b')),
    ('lead / principal / staff', re.compile(r'\b(lead|principal|staff|group (?:product|engineering|program|design|data|'
                                            r'marketing)\b)')),
    ('senior', re.compile(r'\b(senior|sr|snr)\b')),
    ('junior / entry', re.compile(r'\b(junior|jr|graduate|grad|new grad|entry level|early career|trainee|intern|'
                                  r'internship|apprentice|associate|residency|resident|campus hire|campus recruit\w*)\b')),
]


SUPPORT = re.compile(r'\b(avp|assistant vice president|associate|executive director|analyst|assistant|coordinator|'
                     r'specialist|consultant|advisor|adviser|partner)\b')


def seniority_bucket(tnorm):
    t = NOT_RANK.sub(' ', tnorm)
    support = bool(SUPPORT.search(t))
    for name, rx in SENIORITY:
        if support and name == 'c-level / president':
            continue  # "AVP, Chief Data Officer's team", "Analyst to the CFO"
        if rx.search(t):
            return name
    return 'mid / not stated'


# Work mode is read from text, and job ads use the same words for perks, products and the hiring process ("work from
# anywhere for 30 days", "on-site gym", "hybrid PM/design role", "hybrid billing", "a fully remote process"). Only
# phrases about where the job is done count, and each reading keeps the phrase it came from, so it can be checked.
REMOTE_LOC = re.compile(r'\b(remote|anywhere|work from home|homeoffice)\b', re.I)
NOT_MODE = re.compile(r'(work from anywhere\s+(?:for|up to|\d)|workation|remote\s+(?:interview\w*|recruit\w*|hiring|'
                      r'onboarding|selection)|(?:fully\s+)?remote\s+process|on[- ]?site\s+(?:gym|workouts?|consult\w*|'
                      r'canteen|parking|childcare|doctor|clinic|cafeteria|fitness|lunch|catering|massage|events?|'
                      r'kitchen|cafe)|on[- ]?site\s+(?:with|at)\s+(?:our\s+)?(?:customers?|clients?)|'
                      r'(?:customer|client)\s+sites?|\b(?:not|no|non)[- ](?:an?\s+)?remote\b(?:\s+(?:position|role|job|work\w*))?|'
                      r'remote(?:\s+(?:job|work\w*|position|option))?\s*[:=]\s*(?:no|none|not)\b|remote work is not\b|'
                      r"isn't (?:a |an )?remote\b|not (?:be )?(?:a |an )?remote\b)", re.I)
CHOICE = re.compile(r'(remote\s*,\s*(?:hybrid|office[- ]based|on[- ]?site)\s*,?\s*or\s+\w+|'
                    r'\b(?:office|hybrid|on[- ]?site)\s+or\s+remote(?:ly)?\b|\bremote(?:ly)?\s+or\s+(?:from\s+)?(?:the\s+)?'
                    r'(?:office|hybrid|on[- ]?site)\b|choose (?:where|how) (?:you|to) work|flexible (?:work(?:ing)?\s+)?'
                    r'(?:location|model|arrangement)|remote work (?:is )?(?:possible|possibilit\w*|option\w*))', re.I)
HYBRID = re.compile(r'(\bhybrid\s+(?:work\w*|model|schedule|set-?up|arrangement|office|policy|environment|position|job|'
                    r'mode|format|basis|location|by design)\b|\bhybrid\s*[.;)!]|[(:]\s*hybrid\b|\b(?:work\w*|role is|'
                    r'position is|job is|offer(?:s|ing)?|on a|in a)\s+(?:an?\s+)?hybrid\b|\b(?:office|remote|on[- ]?site)'
                    r'\s+(?:or|/|and|with)\s+hybrid\b|\bhybrid\s+(?:in|from)\s+[A-Z]|\b(?:\d|one|two|three|four)\s+'
                    r'remote days?\b|hibridin\w*|hibrīd\w*|hübriid\w*|hybryd\w*|praca:\s*hybryda|\bibrid[oa]\b|h[ií]brid[oa]\b|'
                    r'\bhybride\b|smart working(?!\s+(?:full|100))|lavoro agile|mobiles arbeiten|teilweise remote)', re.I)
OFFICE_DAYS = re.compile(r'\b([1-5]|one|two|three|four|five)\s*(?:\+\s*)?days?\s*(?:a|per|each)?\s*(?:week\s*)?'
                         r'(?:in|at|from)\s+(?:the|our)\s+office\b', re.I)
REMOTE_TXT = re.compile(r'(\bfully remote\b|\b100% remote\b|\bremote[- ]first\b|\bremote (?:position|role|job|'
                        r'opportunity)\b|\bwork(?:ing)? remotely\b|\bwork from (?:home|anywhere)\b|\bthis is a remote\b|'
                        r'nuotolin\w*|attālināt\w*|kaugtöö\w*|zdaln\w*|100% zdalnie|full[- ]remote|da remoto|telelavoro|'
                        r'smart working (?:full|100)\w*|teletrabajo|en remoto|100% remoto|télétravail (?:complet|total|100)|'
                        r'100% télétravail|full télétravail|100% homeoffice|komplett remote)', re.I)
ONSITE = re.compile(r'(\bon[- ]?site\b(?=\s*(?:role|position|job|work\w*|presence|in\b|at\b|based|\(|,|\.|$))|'
                    r'\bin[- ]office (?:role|position|job|work\w*)\b|\boffice[- ]based\b|\bvor ort\b|stacjonarn\w*|'
                    r'\bfrom (?:our|the) office (?:in|at)\b|in sede\b|in presenza|presencial\b|sur site|présentiel|im büro\b)', re.I)
WORDS = {'one': 1, 'two': 2, 'three': 3, 'four': 4, 'five': 5}


def snippet_of(text, m, pad=40):
    return re.sub(r'\s+', ' ', text[max(0, m.start() - pad):m.end() + pad]).strip()


def work_mode(title, location, desc, accepts_remote):
    """Return (mode, evidence): remote, hybrid, choice (remote or office, the employee picks), on-site or not stated."""
    if accepts_remote is True:
        return 'remote', 'accepts_remote flag'
    for field in (title, location):
        m = REMOTE_LOC.search(field or '')
        if m:
            return 'remote', f'title or location: "{field}"'
    d = NOT_MODE.sub(' ', desc or '')
    m = OFFICE_DAYS.search(d)
    if m:
        tok = m.group(1).lower()
        n = int(tok) if tok.isdigit() else WORDS.get(tok, 0)
        return ('on-site' if n >= 5 else 'hybrid'), snippet_of(d, m)
    for mode, rx in (('choice', CHOICE), ('hybrid', HYBRID), ('remote', REMOTE_TXT), ('on-site', ONSITE)):
        m = rx.search(d)
        if m:
            return mode, snippet_of(d, m)
    return 'not stated', ''


# ---------------------------------------------------------------- pay

SYMBOLS = [('US$', 'USD'), ('CA$', 'CAD'), ('A$', 'AUD'), ('S$', 'SGD'), ('€', 'EUR'), ('£', 'GBP'), ('$', 'USD'),
           ('zł', 'PLN'), ('₹', 'INR'), ('kč', 'CZK')]
CODES = {'eur': 'EUR', 'euro': 'EUR', 'euros': 'EUR', 'eurų': 'EUR', 'eurai': 'EUR', 'eiro': 'EUR', 'eurot': 'EUR',
         'usd': 'USD', 'gbp': 'GBP', 'pln': 'PLN', 'sek': 'SEK', 'nok': 'NOK', 'dkk': 'DKK', 'chf': 'CHF',
         'czk': 'CZK', 'huf': 'HUF', 'ron': 'RON', 'bgn': 'BGN', 'cad': 'CAD', 'aud': 'AUD', 'nzd': 'NZD',
         'inr': 'INR', 'sgd': 'SGD', 'jpy': 'JPY', 'uah': 'UAH', 'ils': 'ILS', 'aed': 'AED', 'brl': 'BRL',
         'mxn': 'MXN', 'zar': 'ZAR', 'hkd': 'HKD'}
COUNTRY_CURRENCY = {'united states': 'USD', 'united kingdom': 'GBP', 'poland': 'PLN', 'switzerland': 'CHF',
                    'sweden': 'SEK', 'norway': 'NOK', 'denmark': 'DKK', 'czechia': 'CZK', 'hungary': 'HUF',
                    'romania': 'RON', 'bulgaria': 'BGN', 'canada': 'CAD', 'australia': 'AUD', 'new zealand': 'NZD',
                    'india': 'INR', 'singapore': 'SGD', 'japan': 'JPY', 'ukraine': 'UAH', 'israel': 'ILS',
                    'united arab emirates': 'AED', 'brazil': 'BRL', 'mexico': 'MXN', 'south africa': 'ZAR'}
EURO_COUNTRIES = {'austria', 'belgium', 'croatia', 'cyprus', 'estonia', 'finland', 'france', 'germany', 'greece',
                  'ireland', 'italy', 'latvia', 'lithuania', 'luxembourg', 'malta', 'netherlands', 'portugal',
                  'slovakia', 'slovenia', 'spain'}
SYM_RX = r'(?:US\$|CA\$|A\$|S\$|€|£|\$|zł|₹|kč)'
CODE_RX = r'(?:' + '|'.join(CODES) + r')'
CUR_RX = re.compile(r'(' + SYM_RX + r'|\b' + CODE_RX + r'\b)', re.I)
NUM = r'\d{1,3}(?:[ ,.’\']\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?'
# an amount: optional symbol before, the number, optional k, optional symbol or code after ("4400 EUR")
AMT = (r'(?:(?:' + SYM_RX + r'|\b' + CODE_RX + r')\s?)?(?:' + NUM + r')(?:\s?[kK](?![a-zA-Z]))?(?:\s?(?:' + SYM_RX + r'|' + CODE_RX +
       r'\b))?(?:\s?(?:gross|brutto|bruto|net|netto|neto))?')
# "to" between two figures, in the languages job ads use most ("30.000 a 35.000", "40 000 à 50 000 €")
SEP = r'\s*(?:-|–|—|to|iki|līdz|lidz|kuni|bis|do|until|and|a|à|y|e|och|tot|og)\s*'
RANGE_RX = re.compile(r'(?:\b(?:from|between|nuo|no|alates|von|od|da|de|desde|entre|tra|fra|mellan|van)\s+)?(?P<a>' + AMT + r')'
                      + SEP + r'(?P<b>' + AMT + r')', re.I)
FLOOR_RX = re.compile(r'\b(?:from|starting at|starts at|starting from|starts from|starting salary(?: of)?|at least|minimum(?: of)?|'
                      r'min\.?|nuo|no|alates|ab|od|a partire da|da|à partir de|dès|desde|a partir de|mindestens|'
                      r'vanaf|från|fra)\s+(?P<a>' + AMT + r')', re.I)
CEIL_RX = re.compile(r'\b(?:up to|max\.?|maximum(?: of)?|maks\.?|iki|līdz|kuni|bis zu|bis|do|fino a|jusqu.à|hasta|'
                     r'tot|upp till|opp til)\s+(?P<a>' + AMT + r')', re.I)
LABEL_RX = re.compile(r'\b(?:pay|salary|rate|wage|compensation|retribuzione|stipendio|salario|sueldo|salaire|gehalt|'
                      r'wynagrodzenie|atlyginimas|palk)\b[^:\n\d]{0,20}[:=]\s*(?P<a>' + AMT + r')', re.I)
# labelled pairs: "Min Pay Rate: $35.00 Max Pay Rate: $52.00"
MINMAX_RX = re.compile(r'\bmin(?:imum)?\.?\s*(?:pay|salary|rate|wage)?\s*(?:rate)?\s*[:=]?\s*(?P<a>' + AMT + r')[^0-9]{0,40}?'
                       r'\bmax(?:imum)?\.?\s*(?:pay|salary|rate|wage)?\s*(?:rate)?\s*[:=]?\s*(?P<b>' + AMT + r')', re.I | re.S)
POINT_RX = re.compile(r'(?P<a>' + AMT + r')\s*(?=(?:/|per|a|an)\s*(?:year|yr|annum|month|mo|hour|hr|h|day|week)\b|'
                      r'(?:per|a)\s+(?:year|month|hour)\b|mėn|mēn|kuus)', re.I)
BENEFIT = re.compile(r'(match\w*|donat\w*|non-?profit|charit\w*|401\s?\(?k\)?|tuition|reimburs\w*|stipend|allowance|'
                     r'relocation|sign[- ]?on|referral|bonus|equity|stock|rsus?\b|learning|education|training budget|'
                     r'wellness|well-being|gym|insurance|pension|retirement|parental|vacation|credit|budget|grant|prize|fund\w*|'
                     r'home[- ]?office|internet|equipment|lunch|meal|multisport|medical|voucher|card|dofinans\w*|dodat\w*|'
                     r'fundusz\w*|świadcz\w*|kompensat\w*|kafeteri\w*|mileage|per mile|cpm\b|differential|housing|lodging|'
                     r'uniform|scrubs|ceu\b|buoni pasto|tickets? restaurant|welfare|cheque|mutuelle|primes?\b)', re.I)
PAY_WORDS = re.compile(r'(salary|salaries|pay\b|pay range|compensation|remuneration|wage|base|ote\b|gross|net\b|'
                       r'brutto|bruto|netto|neto|atlygin\w*|alga|atalgojum\w*|palk\w*|wynagrodzeni\w*|gehalt|'
                       r'per (?:year|month|hour|annum)|annual|monthly|hourly|\brate\b|\bb2b\b|\buop\b|umow\w*|stawk\w*|'
                       r'\bral\b|retribuzione|stipendio|compenso|lord[oi]|salaire|rémunération|\bbrut\b|sueldo|salario|'
                       r'retribuci[oó]n|vergütung|lohn|pensja|płaca|lön|lønn|løn|palkka|salaris|\bloon\b|mzda|'
                       r'fizetés|salariu)', re.I)
NOT_PAY = re.compile(r'(raised|funding|valuation|revenue|turnover|arr\b|investment|investors|capital|budget|assets|'
                     r'aum\b|customers|users|employees|people|clients|transactions|downloads|followers|series [a-e]\b|'
                     r'bonus pool|equity of|loans?)', re.I)
BIG_UNIT = re.compile(r'^\s*(m\b|mn\b|mln|million|b\b|bn\b|billion|milijon\w*|mlrd|tūkst)', re.I)
PERIODS = [
    ('YEAR', re.compile(r'(per year|a year|/\s?year|/\s?yr|\byr\b|yearly|annual\w*|per annum|p\.?\s?a\.?\b|annum|'
                        r'jährlich|metin\w*|metams|gadā|aastas|rocznie|\bral\b|all.anno|annu[oiae]\b|annual[ei]|'
                        r'par an\b|annuel\w*|al año|anual\w*|pro jahr|im jahr|per år|årslön|vuodessa|per jaar|ročně|'
                        r'\bk€|k€)', re.I)),
    ('MONTH', re.compile(r'(per month|a month|/\s?month|/\s?mo\b|monthly|\bmonth\b|mėn\w*|mēn\w*|kuus|kuu\b|'
                         r'monatlich|miesięcznie|mies\b|\bmc\b|al mese|mensil\w*|par mois|mensuel\w*|al mes\b|'
                         r'mensual\w*|pro monat|im monat|per månad|månadslön|kuukaudessa|per maand|měsíčně)', re.I)),
    ('HOUR', re.compile(r'(per hour|an hour|/\s?h(?:ou)?r\b|/\s?h\b|hourly|\bhour\b|valand\w*|val\.|stundā|tunnis|'
                        r'godz\w*|stunde|all.ora|l.heure|par heure|por hora|pro stunde|na godzinę|per timme|tunnissa|'
                        r'per uur)', re.I)),
    ('DAY', re.compile(r'(per day|a day|/\s?day|daily|dien\w*|päev\w*|dzień|al giorno|par jour|por d[ií]a|pro tag|'
                       r'dziennie)', re.I)),
    ('WEEK', re.compile(r'(per week|a week|/\s?week|weekly|/\s?wk\b|per wk|a settimana|par semaine|por semana|'
                        r'pro woche)', re.I)),
]
GROSS = re.compile(r'(gross|brutto|bruto|before tax\w*|pre-tax|lord[oi]|\bbrut\b|bruts|före skatt|\bral\b)', re.I)
NET = re.compile(r'((?<![.\w])net(?!\w)|netto|neto|after tax\w*|į rankas|i rankas|in hand|nett[oi]|\bnets\b|'
                 r'efter skatt)', re.I)
ANNUAL = {'YEAR': 1, 'MONTH': 12}
# Upper bound of a plausible monthly figure, by currency, for guessing the period when the ad doesn't say.
MONTH_MAX = {'EUR': 15000, 'USD': 15000, 'GBP': 15000, 'CHF': 20000, 'CAD': 20000, 'AUD': 20000, 'SGD': 20000,
             'NZD': 30000, 'PLN': 60000, 'RON': 60000, 'BGN': 40000, 'AED': 120000, 'ILS': 100000, 'BRL': 100000,
             'SEK': 200000, 'NOK': 200000, 'DKK': 200000, 'CZK': 300000, 'ZAR': 300000, 'MXN': 300000,
             'HKD': 300000, 'HUF': 6000000, 'INR': 2000000, 'JPY': 5000000, 'UAH': 500000}


def country_currency(country):
    c = norm(country)
    return 'EUR' if c in EURO_COUNTRIES else COUNTRY_CURRENCY.get(c)


def to_number(raw):
    s = re.sub(r'(?i)(gross|brutto|bruto|netto|neto|net)\s*$', '', raw.strip()).strip()
    s = re.sub(r'(?i)\s*(' + SYM_RX + r'|' + CODE_RX + r')\s*$', '', s).strip()
    k = bool(re.search(r'[kK]$', s))
    s = re.sub(r'[^\d,.’\' ]', '', s).strip().replace(' ', '').replace('’', '').replace("'", '')
    if not s:
        return None
    if ',' in s and '.' in s:
        dec = max(s.rfind(','), s.rfind('.'))
        s = re.sub(r'[,.]', '', s[:dec]) + '.' + s[dec + 1:]
    elif ',' in s or '.' in s:
        sep = ',' if ',' in s else '.'
        tail = s.split(sep)[-1]
        s = s.replace(sep, '') if len(tail) == 3 else s.replace(sep, '.')
    try:
        v = float(s)
    except ValueError:
        return None
    return v * 1000 if k else v


def currency_of(text):
    m = CUR_RX.search(text or '')
    if not m:
        return None
    tok = m.group(1)
    for sym, code in SYMBOLS:
        if tok.lower() == sym.lower():
            return code
    return CODES.get(tok.lower())


def guess_period(cur, hi):
    if hi <= 300:
        return 'HOUR'
    if hi <= MONTH_MAX.get(cur, 25000):
        return 'MONTH'
    return 'YEAR'


# Rough euro values, only to judge whether a figure can be pay at all (a PLN 120 monthly allowance can't) and to
# check its scale ("10" against "10 000").
EUR_RATE = {'EUR': 1, 'USD': 0.92, 'GBP': 1.17, 'CHF': 1.05, 'CAD': 0.67, 'AUD': 0.6, 'NZD': 0.55, 'SGD': 0.68,
            'PLN': 0.23, 'SEK': 0.087, 'NOK': 0.085, 'DKK': 0.134, 'CZK': 0.04, 'HUF': 0.0025, 'RON': 0.2,
            'BGN': 0.51, 'INR': 0.011, 'JPY': 0.006, 'UAH': 0.022, 'ILS': 0.25, 'AED': 0.25, 'BRL': 0.17,
            'MXN': 0.05, 'ZAR': 0.05, 'HKD': 0.12}
EUR_BOUNDS = {'HOUR': (4, 1000), 'DAY': (30, 5000), 'WEEK': (150, 20000), 'MONTH': (250, 80000),
              'YEAR': (3000, 3000000)}


def plausible(period, cur, lo, hi):
    if lo <= 0 or hi < lo or hi / lo > 5:
        return False
    rate = EUR_RATE.get(cur)
    if rate is None:
        return True
    a, b = EUR_BOUNDS[period]
    return a <= lo * rate and hi * rate <= b


def pay_from_text(desc, places=()):
    """Return the most salary-like figure in a description, with its snippet.

    kind: 'range' (min-max), 'floor' ("from X": min only) or 'ceiling' ("up to X": max only). A figure preceded by
    the posting's own country or city wins over others (ads that list pay for several countries); a yearly or
    monthly figure wins over an hourly one when an ad gives both."""
    if not desc:
        return None
    places = [p for p in (norm(x) for x in places) if p and len(p) > 2]
    found = []
    taken = []
    for rx, kind in ((MINMAX_RX, 'range'), (RANGE_RX, 'range'), (FLOOR_RX, 'floor'), (CEIL_RX, 'ceiling'),
                     (POINT_RX, 'point'), (LABEL_RX, 'point')):
        for m in rx.finditer(desc):
            if any(m.start() < e and s < m.end() for s, e in taken):
                continue  # a range already covers this figure
            a = m.group('a')
            b = m.group('b') if kind == 'range' else a
            if not re.search(r'\d', a) or not re.search(r'\d', b):
                continue
            before = desc[max(0, m.start() - 100):m.start()]
            after = desc[m.end():m.end() + 60]
            if BIG_UNIT.search(after):
                continue
            if NOT_PAY.search(desc[max(0, m.start() - 60):m.start()]) and not PAY_WORDS.search(before[-60:]):
                continue
            plus_extras = re.match(r'\s*(?:\+|plus|and)\s*(?:equity|bonus\w*|benefits|stock|rsus?)\b', after, re.I)
            # only the words after the last pay word or sentence end count: "6% match. Pay range $120,000 - ..."
            lead = before[-25:]
            cuts = [x.end() for x in PAY_WORDS.finditer(lead)] + [x.end() for x in re.finditer(r'[.;!?]\s', lead)]
            lead = lead[max(cuts):] if cuts else lead
            if BENEFIT.search(lead) or (not plus_extras and not PAY_WORDS.search(before[-40:] + m.group(0))
                                        and BENEFIT.search(after[:30])):
                continue  # "idea fund up to PLN 1,000,000", "up to $10,000 match": a benefit, not pay
            per_unit = CUR_RX.search(m.group(0)) and re.match(
                r'\s*(?:/|per\b|an?\b)\s*(?:hour|hr|h|year|yr|annum|month|mo|day|week|wk)\b', after, re.I)
            if kind in ('ceiling', 'point') and not PAY_WORDS.search(before[-80:] + m.group(0) + after[:40]) \
                    and rx is not LABEL_RX and not per_unit:  # "Up to $90/hr" needs no pay word
                continue
            cur = currency_of(m.group(0)) or currency_of(after[:20]) or currency_of(before[-15:])
            if not cur:
                continue
            lo, hi = to_number(a), to_number(b)
            if lo is None or hi is None:
                continue
            if re.search(r'[kK]\b', a) and hi < 1000 <= lo:
                hi *= 1000
            if re.search(r'[kK]\b', b) and lo < 1000 <= hi:
                lo *= 1000
            lo, hi = min(lo, hi), max(lo, hi)
            near = m.group(0) + ' ' + after[:45]
            period = (next((p for p, prx in PERIODS if prx.search(near)), None)
                      or next((p for p, prx in PERIODS if prx.search(before[-30:])), None))  # "Weekly gross: $2,020"
            guessed = period is None
            period = period or guess_period(cur, hi)
            if not plausible(period, cur, lo, hi):
                continue
            context = before[-100:] + m.group(0) + after
            if not (PAY_WORDS.search(context) or CUR_RX.search(m.group(0))):
                continue
            if kind in ('range', 'floor', 'ceiling'):
                taken.append((m.start(), m.end()))
            gn = 'gross' if GROSS.search(context) else ('net' if NET.search(context) else '')
            here = any(re.search(r'(?<!\w)' + re.escape(p) + r'(?!\w)', norm(desc[max(0, m.start() - 80):m.start()]))
                       for p in places)
            score = ((4 if here else 0) + (2 if kind == 'range' else 0) + (2 if PAY_WORDS.search(context) else 0)
                     + (2 if period in ('YEAR', 'MONTH') else 0))
            snippet = desc[max(0, m.start() - 70):m.end() + 50]
            found.append((score, -m.start(), dict(
                min=lo if kind != 'ceiling' else '', max=hi if kind != 'floor' else '', currency=cur, period=period,
                gross_net=gn, kind=kind, source='text' + (' (period guessed)' if guessed else ''),
                snippet=re.sub(r'\s+', ' ', snippet).strip())))
    if not found:
        return None
    found.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return found[0][2]


def pay_from_field(salary, country, skip_sources=()):
    """The salary field holds one entry per source; skip estimated entries and any sources asked to skip."""
    good = []
    for s in salary or []:
        if not isinstance(s, dict):
            continue
        text = str(s.get('text') or '')
        src = str(s.get('source') or '')
        if 'estimat' in text.lower() or src.lower() in skip_sources:
            continue
        lo, hi = s.get('min_value'), s.get('max_value')
        if lo in (None, '') and hi in (None, ''):
            continue
        try:
            lo = float(lo if lo not in (None, '') else hi)
            hi = float(hi if hi not in (None, '') else lo)
        except (TypeError, ValueError):
            continue
        cur = (s.get('currency') or '').upper() or currency_of(text) or ''
        inferred = False
        if not cur:
            cur, inferred = country_currency(country) or '', True
        period = (s.get('type') or '').upper()
        guessed = period not in ('YEAR', 'MONTH', 'WEEK', 'DAY', 'HOUR')
        if guessed:
            period = guess_period(cur, hi)
        lo, hi = min(lo, hi), max(lo, hi)
        if lo <= 0 or not plausible(period, cur, lo, hi):
            continue
        good.append(dict(min=lo, max=hi, currency=cur, period=period, gross_net='', kind='range' if hi > lo else 'point',
                         source='field:' + src + (' (currency from country)' if inferred else '')
                                + (' (period guessed)' if guessed else ''), snippet=text[:160]))
    if not good:
        return None
    counts = Counter((g['min'], g['max'], g['currency'], g['period']) for g in good)
    best = counts.most_common(1)[0][0]
    return next(g for g in good if (g['min'], g['max'], g['currency'], g['period']) == best)


BOARD_RX = re.compile(r'\b(jobs?|careers?|recruit\w*|staffing|talent|hiring|headhunt\w*|executive search|times|'
                      r'job ?board|placement|agency|hire)\b', re.I)


STAFFING_INDUSTRY = re.compile(r'(staffing|recruit|employment services|temporary help|executive search|placement)', re.I)


def employer_flag(company, title, industry=''):
    c = norm(company)
    if not c:
        return 'no employer name'
    if STAFFING_INDUSTRY.search(industry or ''):
        return 'staffing or recruiting firm (industry label)'
    if re.search(r'human resources services', industry or '', re.I):
        return 'HR services firm (industry label): may hire for clients'
    if BOARD_RX.search(company or ''):
        return 'looks like a job board or recruiter'
    words = norm(title).split()
    initials = ''.join(w[0] for w in words if w)
    if (2 <= len(c) <= 5 and c in initials) or c in {'engineer', 'developer', 'manager', 'jobs', 'hiring', 'confidential',
                                                     'company', 'employer', 'client', 'stealth', 'n a', 'na'}:
        return 'looks like a placeholder'
    return ''


# ---------------------------------------------------------------- skills, languages, experience

LANGUAGES = ['English', 'German', 'French', 'Spanish', 'Italian', 'Portuguese', 'Dutch', 'Polish', 'Russian',
             'Ukrainian', 'Lithuanian', 'Latvian', 'Estonian', 'Finnish', 'Swedish', 'Norwegian', 'Danish', 'Czech',
             'Hungarian', 'Romanian', 'Greek', 'Turkish', 'Arabic', 'Hebrew', 'Hindi', 'Chinese', 'Mandarin',
             'Japanese', 'Korean']
LANG_CONTEXT = re.compile(r'(language|speak|spoken|fluent|fluency|native|proficien|written|verbal|level|\b[abc][12]\b)', re.I)
EXPERIENCE = re.compile(r'(\d{1,2})\s*(?:\+|plus)?\s*(?:(?:-|–|to)\s*\d{1,2}\s*)?\+?\s*(?:years?|yrs?|metų|metus|gadu|gadi|'
                        r'aastat|jahre|jahren|lat|anni|anno|años|ans|années|år|vuotta|jaar)\b', re.I)
EXP_CONTEXT = re.compile(r'(experience|patirt\w*|pieredz\w*|kogemus\w*|erfahrung|doświadczeni\w*|esperienz\w*|'
                         r'experiencia|expérience|erfarenhet|kokemus\w*|ervaring)', re.I)


def skill_rx(skill):
    k = skill.strip()
    flags = 0 if (k.isupper() and len(k) <= 3) else re.I
    return re.compile(r'(?<![A-Za-z0-9])' + re.escape(k) + r'(?:s|es)?(?![A-Za-z0-9+#])', flags)


def years_asked(desc):
    best = None
    for m in EXPERIENCE.finditer(desc or ''):
        window = desc[max(0, m.start() - 60):m.end() + 60]
        if not EXP_CONTEXT.search(window):
            continue
        n = int(m.group(1))
        if 0 < n <= 25:
            best = n if best is None else min(best, n)
    return best


def years_bucket(n):
    if n is None or n == '':
        return 'not stated'
    return '1' if n <= 1 else '2-3' if n <= 3 else '4-5' if n <= 5 else '6-9' if n <= 9 else '10+'


# ---------------------------------------------------------------- the review file
# The script reads English best. For each opening the review file holds the sentences a reader needs to judge pay,
# work mode and experience in any language, next to the script's guesses, so the agent can correct them.

MODE_CUES = re.compile(r'(remote\w*|hybrid\w*|on[- ]?site|in[- ]office|office[- ]based|work from home|\bwfh\b|home ?office|'
                       r'smart ?working|lavoro agile|telelavoro|da remoto|ibrid\w*|in sede|in presenza|télétravail|'
                       r'teletravail|hybride|sur site|présentiel|teletrabajo|remoto|h[ií]brid\w*|presencial|homeoffice|'
                       r'mobiles arbeiten|vor ort|im büro|zdaln\w*|hybryd\w*|stacjonarn\w*|nuotolin\w*|hibridin\w*|biure|'
                       r'attālināt\w*|hibrīd\w*|birojā|kaugtöö\w*|hübriid\w*|kontoris|distans\w*|på plats|etätyö\w*|'
                       r'thuiswerk\w*|op kantoor|travel(?:ling|ing)? to (?:customer|client)s?)', re.I)
YEARS_CUE = re.compile(r'\d{1,2}\s*\+?\s*(?:-|–|to|a|à)?\s*\d{0,2}\s*\+?\s*(?:years?|yrs?|anni|anno|ans|années|años|jahre\w*|lat\b|'
                       r'lata|metų|metus|gadu|gadi|aastat|år|vuotta|jaar|roky|let\b|év)', re.I)
SENTENCE_SPLIT = re.compile(r'(?<=[.!?;•])\s+|\s+\.\s+|\n+')


def sentences_with(desc, rx, n, width):
    out = []
    for sent in SENTENCE_SPLIT.split(desc or ''):
        m = rx.search(sent)
        if m:
            start = max(0, m.start() - width // 2)
            out.append(re.sub(r'\s+', ' ', sent[start:start + width]).strip())
            if len(out) >= n:
                break
    return out


def pay_snippets(desc, n=3):
    """Text around each figure that sits next to a currency or a pay word, in any language."""
    spots = []
    for m in CUR_RX.finditer(desc or ''):
        if re.search(r'\d', desc[max(0, m.start() - 16):m.end() + 16]):
            spots.append(m.start())
    for m in PAY_WORDS.finditer(desc or ''):
        if re.search(r'\d{2}', desc[m.end():m.end() + 60]):
            spots.append(m.start())
    out, last = [], -1000
    for pos in sorted(spots):
        if pos - last < 90:
            continue
        out.append(re.sub(r'\s+', ' ', desc[max(0, pos - 80):pos + 90]).strip())
        last = pos
        if len(out) >= n:
            break
    return out


def field_pay_text(rs):
    parts = []
    for r in rs:
        for x in r.get('salary') or []:
            if isinstance(x, dict) and (x.get('min_value') not in (None, '') or x.get('max_value') not in (None, '')):
                est = ' estimated' if 'estimat' in str(x.get('text') or '').lower() else ''
                parts.append(f"{x.get('min_value')}-{x.get('max_value')} {x.get('currency') or '?'} "
                             f"{x.get('type') or '?'}{est} ({x.get('source') or '?'})")
    return '; '.join(dict.fromkeys(parts))[:300]


REVIEW_VALUES = ['employer', 'employer_flag', 'exclude', 'pay_kind', 'pay_min', 'pay_max', 'pay_currency', 'pay_period',
                 'pay_gross_net', 'work_mode', 'years_min']
PAY_CELLS = ('pay_kind', 'pay_min', 'pay_max', 'pay_currency', 'pay_period', 'pay_gross_net')
MODE_VALUES = {'remote': 'remote', 'hybrid': 'hybrid', 'choice': 'choice', 'on-site': 'on-site', 'onsite': 'on-site',
               'on site': 'on-site', 'office': 'on-site', 'not stated': 'not stated', 'none': 'not stated'}


def display_name(names):
    """One name for an employer whose openings carry several ("Example Health North", "Example Health South"
    under one careers site): the longest run of first words that at least half its openings start with, else the
    commonest name, with the count of names."""
    if len(names) == 1:
        return next(iter(names))
    total = sum(names.values())
    words = {n: [w.strip(',.;:') for w in n.split()] for n in names}
    best = ''
    for n, ws in words.items():
        for i in range(1, len(ws) + 1):
            head = [w.lower() for w in ws[:i]]
            covered = sum(c for m, c in names.items() if [w.lower() for w in words[m][:i]] == head)
            cand = ' '.join(ws[:i])
            if covered * 2 >= total and len(cand) >= 4 and len(cand) > len(best):
                best = cand
    return f'{best or names.most_common(1)[0][0]} ({len(names)} names)'


def review_guess(o):
    """The value cells as the script filled them: a reviewed cell counts only where it differs from these."""
    return dict(employer=o['company'], employer_flag=o['employer_flag'], exclude='', pay_kind=o['salary_kind'],
                pay_min=o['salary_min'], pay_max=o['salary_max'], pay_currency=o['salary_currency'],
                pay_period=o['salary_period'], pay_gross_net=o['salary_gross_net'], work_mode=o['work_mode'],
                years_min=o['years_experience_min'])


def same_cell(a, b):
    a, b = str('' if a is None else a).strip(), str('' if b is None else b).strip()
    try:
        return float(a.replace(',', '')) == float(b.replace(',', ''))
    except ValueError:
        return a.lower() == b.lower()


# ---------------------------------------------------------------- loading

def load_records(paths):
    out, seen = [], set()

    def add(rec):
        if not isinstance(rec, dict):
            return
        for key in ('rows', 'records'):
            if isinstance(rec.get(key), list):
                for r in rec[key]:
                    add(r)
                return
        rid = rec.get('id')
        if rid is not None and rid in seen:
            return
        if rid is not None:
            seen.add(rid)
        out.append(rec)

    for p in paths:
        text = Path(p).read_text(encoding='utf-8', errors='replace').strip()
        if not text:
            continue
        if text[0] == '[':
            for rec in json.loads(text):
                add(rec)
            continue
        try:
            add(json.loads(text))
            continue
        except json.JSONDecodeError:
            pass
        for line in text.splitlines():
            line = line.strip()
            if line:
                try:
                    add(json.loads(line))
                except json.JSONDecodeError:
                    print(f'skipped an unreadable line in {p}', file=sys.stderr)
    return out


# ---------------------------------------------------------------- output helpers

US_STATES = {'AL': 'Alabama', 'AK': 'Alaska', 'AZ': 'Arizona', 'AR': 'Arkansas', 'CA': 'California', 'CO': 'Colorado',
             'CT': 'Connecticut', 'DE': 'Delaware', 'DC': 'District of Columbia', 'FL': 'Florida', 'GA': 'Georgia',
             'HI': 'Hawaii', 'ID': 'Idaho', 'IL': 'Illinois', 'IN': 'Indiana', 'IA': 'Iowa', 'KS': 'Kansas',
             'KY': 'Kentucky', 'LA': 'Louisiana', 'ME': 'Maine', 'MD': 'Maryland', 'MA': 'Massachusetts',
             'MI': 'Michigan', 'MN': 'Minnesota', 'MS': 'Mississippi', 'MO': 'Missouri', 'MT': 'Montana',
             'NE': 'Nebraska', 'NV': 'Nevada', 'NH': 'New Hampshire', 'NJ': 'New Jersey', 'NM': 'New Mexico',
             'NY': 'New York', 'NC': 'North Carolina', 'ND': 'North Dakota', 'OH': 'Ohio', 'OK': 'Oklahoma',
             'OR': 'Oregon', 'PA': 'Pennsylvania', 'RI': 'Rhode Island', 'SC': 'South Carolina', 'SD': 'South Dakota',
             'TN': 'Tennessee', 'TX': 'Texas', 'UT': 'Utah', 'VT': 'Vermont', 'VA': 'Virginia', 'WA': 'Washington',
             'WV': 'West Virginia', 'WI': 'Wisconsin', 'WY': 'Wyoming', 'PR': 'Puerto Rico'}
TOMORROW = date.fromordinal(date.today().toordinal() + 1)
COUNTRY_ALIASES = {'usa': 'united states', 'us': 'united states', 'u s': 'united states',
                   'united states of america': 'united states', 'uk': 'united kingdom', 'great britain': 'united kingdom',
                   'england': 'united kingdom', 'czech republic': 'czechia', 'the netherlands': 'netherlands',
                   'holland': 'netherlands', 'korea': 'south korea', 'uae': 'united arab emirates'}
SOURCE_RANK = {'ats': 0}  # any other source ranks 1, after ats


def pct(values, q):
    vs = sorted(v for v in values if v not in (None, ''))
    if not vs:
        return None
    if len(vs) == 1:
        return vs[0]
    pos = (len(vs) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(vs) - 1)
    return vs[lo] + (vs[hi] - vs[lo]) * (pos - lo)


def fmt(v):
    if v in (None, ''):
        return ''
    return f'{v:,.0f}'


def md_table(headers, rows):
    rows = list(rows)
    if not rows:
        return '_none_'
    lines = ['| ' + ' | '.join(headers) + ' |', '|' + '|'.join('---' for _ in headers) + '|']
    for r in rows:
        lines.append('| ' + ' | '.join(str(x).replace('|', '/') for x in r) + ' |')
    return '\n'.join(lines)


def group_by(rows, keyf):
    g = defaultdict(list)
    for r in rows:
        g[keyf(r)].append(r)
    return g


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('inputs', nargs='+', help='JSONL / JSON files of job records')
    ap.add_argument('--out', required=True, help='output folder')
    ap.add_argument('--title-include', action='append', default=[],
                    help='phrase a kept title must contain (any of them); prefix re: for a regex')
    ap.add_argument('--title-exclude', action='append', default=[], help='phrase that removes a title; re: for a regex')
    ap.add_argument('--group', action='append', default=[],
                    help='LABEL=phrase: title group for the split tables (repeat a label to add phrases; '
                         're: for a regex); first matching group wins')
    ap.add_argument('--country', action='append', default=[], help='keep postings in this country (any of them)')
    ap.add_argument('--city', action='append', default=[], help='keep postings in this city (any of them)')
    ap.add_argument('--place-text', action='append', default=[],
                    help='keep postings whose location text contains this, e.g. "greater boston"')
    ap.add_argument('--company', action='append', default=[], help='keep only these companies (name or domain)')
    ap.add_argument('--companies-file', help='file with one company name or domain per line')
    ap.add_argument('--since', help='keep postings dated on or after YYYY-MM-DD')
    ap.add_argument('--until', help='keep postings dated on or before YYYY-MM-DD')
    ap.add_argument('--state', action='append', default=[],
                    help='keep postings in this state or region (name or US code, e.g. FL); narrows --country')
    ap.add_argument('--skills', default='', help='comma-separated skills and tools to count in descriptions')
    ap.add_argument('--skip-pay-source', action='append', default=[],
                    help='ignore salary-field entries from this source')
    ap.add_argument('--review-out', help='write the review file (default: <out>/review.csv)')
    ap.add_argument('--review-in', help='a filled review file: its non-empty value cells replace the script\'s guesses')
    ap.add_argument('--top', type=int, default=15, help='rows in the top-N tables')
    a = ap.parse_args()

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    recs = load_records(a.inputs)
    since, until = parse_day(a.since), parse_day(a.until)

    def matcher(terms):
        return [('raw', re.compile(t[3:], re.I)) if t.startswith('re:') else ('norm', phrase_re(t)) for t in terms]

    def title_hits(rules, raw, normed):
        return any(rx.search(raw if kind == 'raw' else normed) for kind, rx in rules)

    inc, exc = matcher(a.title_include), matcher(a.title_exclude)
    groups_def = []
    for g in a.group:
        label, _, phrases = g.partition('=')
        label = label.strip()
        parts = [phrases.strip()] if phrases.strip().startswith('re:') else [x for x in phrases.split('|') if x.strip()]
        rules = matcher(parts)
        for i, (lab, old_rules) in enumerate(groups_def):
            if lab == label:
                groups_def[i] = (lab, old_rules + rules)
                break
        else:
            groups_def.append((label, rules))
    countries = {COUNTRY_ALIASES.get(norm(c), norm(c)) for c in a.country}
    cities = {city_key(c) for c in a.city}
    state_names, state_codes = set(), set()
    for st in a.state:
        code = st.strip().upper()
        if code in US_STATES:
            state_codes.add(code)
            state_names.add(norm(US_STATES[code]))
        else:
            state_names.add(norm(st))
            state_codes.update(c for c, n in US_STATES.items() if norm(n) == norm(st))
    states = state_names
    city_variants = sorted(cities | {k for k, v in CITY_ALIASES.items() if v in cities})
    place_texts = [norm(p) for p in a.place_text]
    company_terms = list(a.company)
    if a.companies_file:
        company_terms += [l.strip() for l in Path(a.companies_file).read_text(encoding='utf-8').splitlines() if l.strip()]
    company_domains = {clean_domain(c) for c in company_terms if '.' in c and ' ' not in c.strip()}
    company_keys = {company_name_key(c) for c in company_terms if not ('.' in c and ' ' not in c.strip())}
    skip_pay = {s.lower() for s in a.skip_pay_source}

    # An employer is its website where the record has one; a record without one joins the website its name has
    # elsewhere, if that name has only one. Two organisations with one name ("Example Health") stay apart.
    name_domains = defaultdict(set)
    for r in recs:
        d, nk = clean_domain(r.get('company_domain') or r.get('company_url')), company_name_key(r.get('company_name'))
        if d and nk:
            name_domains[nk].add(d)

    def employer_key(d, nk):
        if d:
            return 'site:' + d
        doms = name_domains.get(nk)
        return 'site:' + next(iter(doms)) if doms and len(doms) == 1 else 'name:' + nk

    def word_in(phrase, text):
        return re.search(r'(?<!\w)' + re.escape(phrase) + r'(?!\w)', text) is not None

    def in_place(r):
        """In one of the countries (if any were given) and in one of the cities, states or place texts (if any)."""
        country, loc = norm(r.get('country')), norm(r.get('location'))
        country = COUNTRY_ALIASES.get(country, country)
        raw_loc = r.get('location') or ''
        country_ok = not countries or country in countries or any(word_in(c, loc) for c in countries)
        local = []
        if cities:
            local.append(city_key(r.get('city')) in cities or any(word_in(c, loc) for c in city_variants))
        if states:
            st = norm(r.get('state'))
            local.append(st in state_names or any(word_in(n, loc) for n in state_names)
                         or any(re.search(r',\s*' + code + r'\b', raw_loc) for code in state_codes))
        if place_texts:
            local.append(any(p in loc for p in place_texts))
        return country_ok and (not local or any(local))

    kept, dropped, retired = [], [], []
    for r in recs:
        title = unescape(r.get('title'))
        raw_title = strip_marks(title).lower()
        tn = norm(title)
        posted = parse_day(r.get('date_posted')) or parse_day(r.get('created_at'))
        d = clean_domain(r.get('company_domain') or r.get('company_url'))
        nk = company_name_key(r.get('company_name'))
        ckey = employer_key(d, nk)
        reason = None
        if inc and not title_hits(inc, raw_title, tn):
            reason = 'title outside the role'
        elif exc and title_hits(exc, raw_title, tn):
            reason = 'title excluded'
        elif (countries or cities or place_texts or states) and not in_place(r):
            reason = 'place outside the market'
        elif (company_domains or company_keys) and not (d in company_domains or ckey in company_keys or nk in company_keys):
            reason = 'company not on the list'
        elif posted and posted > TOMORROW:
            reason = 'dated in the future'
        elif since and (posted is None or posted < since):
            reason = 'posted before the window' if posted else 'no posting date'
        elif until and posted and posted > until:
            reason = 'posted after the window'
        if reason:
            dropped.append((r, reason))
            continue
        r['_title'] = title
        r['_title_norm'] = tn
        r['_raw_title'] = raw_title
        r['_ckey'] = ckey
        r['_tkey'] = title_key(title, r.get('city'), r.get('country'), r.get('company_name'))
        r['_country'] = norm(r.get('country'))
        city = city_key(r.get('city')) or city_key((r.get('location') or '').split(',')[0])
        r['_city'] = '' if (not city or city == r['_country']) else city
        r['_posted'] = posted
        (retired if str(r.get('job_id_expired')) == '1' else kept).append(r)

    # ---------------------------------------------------------------- merge into openings
    groups = defaultdict(list)
    for r in kept:
        groups[(r['_ckey'], r['_tkey'], r['_country'], r['_city'])].append(r)
    # a listing with only a country joins the one city listing of the same role in that country
    by_role_country = defaultdict(list)
    for k in groups:
        by_role_country[(k[0], k[1], k[2])].append(k)
    for k in list(groups):
        if k[3] == '' and k in groups:
            others = [o for o in by_role_country[(k[0], k[1], k[2])] if o[3] != '' and o in groups]
            if len(others) == 1:
                groups[others[0]].extend(groups.pop(k))

    # One opening advertised under two employer names (a brand's and its company's, for example): same title and
    # place, identical ad text. It counts once.
    def ad_signature(rs):
        texts = [clean_html(r.get('description')) for r in rs if r.get('description')]
        t = norm(max(texts, key=len)) if texts else ''
        return t[:600] if len(t) >= 300 else ''
    seen_ads, merged_by_text = {}, 0
    for k in sorted(groups, key=lambda k: (not any(r.get('company_domain') for r in groups[k]), -len(groups[k]))):
        sig = ad_signature(groups[k])
        if not sig:
            continue
        ad = (k[1], k[2], k[3], sig)
        target = seen_ads.get(ad)
        if target and target in groups and target[0] != k[0]:
            groups[target].extend(groups.pop(k))
            merged_by_text += 1
        else:
            seen_ads[ad] = k

    # An expired record (job_id_expired = 1) that shares its opening or its source posting with a live record joins
    # that opening. One that matches no live record looks closed: counted apart, not as an opening.
    live_ident = {}
    for k, rs in groups.items():
        for r in rs:
            for src in r.get('job_sources') or []:
                if isinstance(src, dict):
                    for ident in (src.get('url'), (src.get('source'), src.get('source_id'))):
                        if ident and ident != (None, None):
                            live_ident[ident] = k
    closed, retired_merged = defaultdict(list), 0
    for r in retired:
        k = (r['_ckey'], r['_tkey'], r['_country'], r['_city'])
        hit = k if k in groups else None
        for src in (r.get('job_sources') or []) if not hit else []:
            if isinstance(src, dict):
                hit = live_ident.get(src.get('url')) or live_ident.get((src.get('source'), src.get('source_id')))
                if hit:
                    break
        if hit:
            groups[hit].append(r)
            retired_merged += 1
        else:
            closed[k].append(r)

    skills = [s for s in (x.strip() for x in a.skills.split(',')) if s]
    skill_rxs = [(s, skill_rx(s)) for s in skills]
    lang_rxs = [(l, re.compile(r'\b' + l + r'\b')) for l in LANGUAGES]

    openings, review_info = [], {}
    for (ckey, tkey, _country, _city), rs in groups.items():
        rs.sort(key=lambda r: (r['_posted'] or date.max))
        titles = Counter(r['_title'] for r in rs)
        first = rs[0]
        sources, urls = set(), []
        for r in rs:
            for s in r.get('job_sources') or []:
                if isinstance(s, dict):
                    sources.add(s.get('source') or '?')
                    if s.get('url'):
                        urls.append((SOURCE_RANK.get(s.get('source'), 1), s.get('url')))
        open_now = any(str(r.get('status')) == '1' for r in rs) or (
            all(r.get('status') in (None, '') for r in rs) and any(
                isinstance(s, dict) and s.get('status') == 'active' for r in rs for s in (r.get('job_sources') or [])))
        descs = [clean_html(r.get('description')) for r in rs if r.get('description')]
        desc = max(descs, key=len) if descs else ''
        pay = None
        for r in rs:
            pay = pay_from_field(r.get('salary'), r.get('country'), skip_pay)
            if pay:
                break
        text_pay = None
        if not pay or pay['kind'] == 'point':
            for dsc in descs:
                text_pay = pay_from_text(dsc, (first.get('city'), first.get('country')))
                if text_pay:
                    break
        if (pay and pay['kind'] == 'point' and text_pay and text_pay['kind'] == 'range'
                and text_pay['currency'] == pay['currency'] and text_pay['min'] <= pay['min'] <= text_pay['max']):
            pay = dict(text_pay, source='text (the salary field gave one figure inside this range)')
        elif not pay:
            pay = text_pay
        company_name = unescape(first.get('company_name'))
        desc_for_skills = re.sub(re.escape(company_name), ' ', desc, flags=re.I) if len(company_name) >= 3 else desc
        mode, mode_evidence = work_mode(first['_title'], first.get('location'), desc, first.get('accepts_remote'))
        review_info[first.get('id')] = dict(
            pay_snippets=' ‖ '.join(pay_snippets(desc)), field_pay=field_pay_text(rs),
            mode_snippets=' ‖ '.join(sentences_with(desc, MODE_CUES, 2, 200)),
            years_snippet=' ‖ '.join(sentences_with(desc, YEARS_CUE, 1, 160)))
        emp = Counter()
        for r in rs:
            et = r.get('employment_type')
            for e in (et if isinstance(et, list) else [et]):
                if e:
                    emp[e] += 1
        yrs = years_asked(desc)
        langs = sorted({l for l, rx in lang_rxs for m in rx.finditer(desc)
                        if LANG_CONTEXT.search(desc[max(0, m.start() - 80):m.end() + 80])})
        sk = sorted({s for s, rx in skill_rxs if rx.search(desc_for_skills) or rx.search(first['_title'])})
        applicants = [str(r.get('applicants_count')) for r in rs if r.get('applicants_count')]
        group = next((label for label, rules in groups_def if title_hits(rules, first['_raw_title'], first['_title_norm'])),
                     'other' if groups_def else '')
        mid = ''
        if pay and pay['period'] in ANNUAL and pay['kind'] in ('range', 'point'):
            mid = round((pay['min'] + pay['max']) / 2 * ANNUAL[pay['period']])
        city_disp = Counter(r.get('city') for r in rs if r.get('city'))
        o = dict(
            opening_id=first.get('id'), company=company_name, company_key=ckey,
            employer_flag=employer_flag(company_name, first['_title'], first.get('company_industry') or ''),
            also_posted_as=';'.join(sorted({unescape(r.get('company_name')) for r in rs} - {company_name})),
            company_domain=clean_domain(first.get('company_domain') or first.get('company_url')),
            title=titles.most_common(1)[0][0], title_key=tkey, title_group=group,
            city=city_disp.most_common(1)[0][0] if city_disp else '', country=first.get('country') or '',
            location=first.get('location') or '', first_posted=str(rs[0]['_posted'] or ''),
            last_posted=str(max((r['_posted'] for r in rs if r['_posted']), default='') or ''),
            open_now='yes' if open_now else 'no', records=len(rs),
            retired_copies=sum(1 for r in rs if str(r.get('job_id_expired')) == '1'),
            record_ids=';'.join(str(r.get('id')) for r in rs),
            sources=';'.join(sorted(sources)), url=sorted(urls)[0][1] if urls else '',
            seniority=seniority_bucket(strip_phrase(first['_title_norm'], company_name_key(company_name))),
            seniority_field=first.get('seniority') or '',
            work_mode=mode, work_mode_evidence=mode_evidence[:160],
            employment_type=';'.join(e for e, _ in emp.most_common()),
            salary_kind=pay['kind'] if pay else '', salary_min=pay['min'] if pay else '',
            salary_max=pay['max'] if pay else '', salary_currency=pay['currency'] if pay else '',
            salary_period=pay['period'] if pay else '', salary_gross_net=pay['gross_net'] if pay else '',
            salary_from=pay['source'] if pay else '', salary_annual_mid=mid,
            salary_snippet=pay['snippet'] if pay else '',
            years_experience_min=yrs if yrs is not None else '', languages=';'.join(langs), skills=';'.join(sk),
            applicants=applicants[0] if applicants else '', has_description='yes' if desc else 'no',
            company_industry=first.get('company_industry') or '', company_employees=first.get('company_employees_count') or '',
            company_hq_country=first.get('company_hq_country') or '')
        openings.append(o)

    openings.sort(key=lambda o: (o['company'].lower(), o['title'].lower(), o['city'].lower()))

    # ---------------------------------------------------------------- review
    review_applied, review_excluded, review_cells = 0, [], {}
    if a.review_in:
        with open(a.review_in, newline='', encoding='utf-8') as f:
            filled = {str(row.get('opening_id', '')).strip(): row for row in csv.DictReader(f)}
        key_by_name = defaultdict(Counter)
        for o in openings:
            key_by_name[company_name_key(o['company'])][o['company_key']] += 1
        kept_openings = []
        for o in openings:
            row = filled.get(str(o['opening_id'])) or {}
            guess = review_guess(o)
            # an empty cell, or one that still holds the script's guess, changes nothing
            vals = {k: v if v and not same_cell(v, guess[k]) else ''
                    for k, v in ((k, (row.get(k) or '').strip()) for k in REVIEW_VALUES)}
            if not any(vals.values()):
                kept_openings.append(o)
                continue
            review_applied += 1
            review_cells[o['opening_id']] = {k: v for k, v in vals.items() if v}
            if vals['exclude']:
                review_excluded.append((o, vals['exclude']))
                continue
            if vals['employer']:
                nk = company_name_key(vals['employer'])
                o['company'] = vals['employer']
                # a renamed opening joins the employer that already goes by that name
                o['company_key'] = (key_by_name[nk].most_common(1)[0][0] if key_by_name.get(nk) else 'name:' + nk)
                if not vals['employer_flag']:
                    o['employer_flag'] = employer_flag(vals['employer'], o['title'])
            if vals['employer_flag']:
                o['employer_flag'] = '' if vals['employer_flag'].lower() == 'none' else vals['employer_flag']
            if vals['work_mode']:
                o['work_mode'] = MODE_VALUES.get(vals['work_mode'].lower(), vals['work_mode'].lower())
                o['work_mode_evidence'] = 'review'
            if vals['years_min']:
                try:
                    o['years_experience_min'] = ('' if vals['years_min'].lower() == 'none'
                                                 else int(float(vals['years_min'])))
                except ValueError:
                    pass
            if vals['pay_kind'].lower() == 'none':
                for k in ('salary_kind', 'salary_min', 'salary_max', 'salary_currency', 'salary_period',
                          'salary_gross_net', 'salary_snippet', 'salary_annual_mid'):
                    o[k] = ''
                o['salary_from'] = 'review: no pay stated'
            elif any(vals[k] for k in PAY_CELLS):
                def num(x, default):
                    try:
                        return float(x.replace(',', '')) if x else default
                    except ValueError:
                        return default
                kind = vals['pay_kind'] or o['salary_kind'] or 'range'
                lo = num(vals['pay_min'], o['salary_min'] if o['salary_min'] != '' else '')
                hi = num(vals['pay_max'], o['salary_max'] if o['salary_max'] != '' else '')
                if kind == 'point' and lo != '' and hi == '':
                    hi = lo
                gn = vals['pay_gross_net'] or o['salary_gross_net']
                o.update(salary_kind=kind, salary_min=lo, salary_max=hi,
                         salary_currency=(vals['pay_currency'] or o['salary_currency']).upper(),
                         salary_period=(vals['pay_period'] or o['salary_period']).upper(),
                         salary_gross_net='' if gn.lower() == 'none' else gn, salary_from='review')
                o['salary_annual_mid'] = (round((o['salary_min'] + o['salary_max']) / 2 * ANNUAL[o['salary_period']])
                                          if o['salary_period'] in ANNUAL and kind in ('range', 'point')
                                          and o['salary_min'] != '' and o['salary_max'] != '' else '')
            kept_openings.append(o)
        openings = kept_openings
        for o, why in review_excluded:
            dropped.append(({'id': o['opening_id'], 'title': o['title'], 'company_name': o['company'], 'city': o['city'],
                             'country': o['country'], 'location': o['location'], 'date_posted': o['first_posted']},
                            'excluded in review: ' + why))
    # the review file always holds the current state, excluded rows included, so running again with
    # --review-in on it gives the same result
    review_path = Path(a.review_out) if a.review_out else out / 'review.csv'
    with open(review_path, 'w', newline='', encoding='utf-8') as f:
        cols = ['opening_id', 'company', 'title', 'city', 'country', 'records', 'url', 'pay_snippets', 'field_pay',
                'pay_from', 'mode_snippets', 'mode_from', 'years_snippet'] + REVIEW_VALUES
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for o, why in [(o, '') for o in openings] + review_excluded:
            info = review_info.get(o['opening_id'], {})
            w.writerow(dict(opening_id=o['opening_id'], company=o['company'], title=o['title'], city=o['city'],
                            country=o['country'], records=o['records'], url=o['url'],
                            pay_snippets=info.get('pay_snippets', ''), field_pay=info.get('field_pay', ''),
                            pay_from=o['salary_from'], mode_snippets=info.get('mode_snippets', ''),
                            mode_from=o['work_mode_evidence'][:100], years_snippet=info.get('years_snippet', ''),
                            **{**review_guess(o), **review_cells.get(o['opening_id'], {}), 'exclude': why}))

    # ---------------------------------------------------------------- write files
    if openings:
        with open(out / 'openings.csv', 'w', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=list(openings[0].keys()))
            w.writeheader()
            w.writerows(openings)
    with open(out / 'dropped.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f)
        w.writerow(['record_id', 'title', 'company', 'city', 'country', 'location', 'date_posted', 'reason'])
        for r, why in dropped:
            w.writerow([r.get('id'), unescape(r.get('title')), unescape(r.get('company_name')), r.get('city'),
                        r.get('country'), r.get('location'), r.get('date_posted'), why])
    with open(out / 'closed.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f)
        w.writerow(['company', 'title', 'city', 'country', 'first_posted', 'records', 'record_ids'])
        for k, rs in sorted(closed.items(), key=lambda x: (unescape(x[1][0].get('company_name')).lower(), x[0][1])):
            w.writerow([unescape(rs[0].get('company_name')), unescape(rs[0].get('title')), rs[0].get('city') or '',
                        rs[0].get('country') or '', str(min((r['_posted'] for r in rs if r['_posted']), default='')),
                        len(rs), ';'.join(str(r.get('id')) for r in rs)])

    # ---------------------------------------------------------------- summary
    n_open = len(openings)
    roles = {(o['company_key'], o['title_key']) for o in openings}
    companies = Counter(o['company_key'] for o in openings)
    comp_names, comp_info, comp_flag, comp_cities = defaultdict(Counter), defaultdict(lambda: ['', '', '']), {}, defaultdict(set)
    for o in openings:
        k = o['company_key']
        comp_names[k][o['company']] += 1
        info = comp_info[k]
        for i, v in enumerate((o['company_industry'], o['company_employees'], o['company_hq_country'])):
            info[i] = info[i] or v
        if o['employer_flag']:
            comp_flag.setdefault(k, o['employer_flag'])
        comp_cities[k].add(o['city'] or o['country'])
    comp_name = {k: display_name(v) for k, v in comp_names.items()}
    comp_roles = Counter(k for k, _ in roles)
    with_desc = sum(1 for o in openings if o['has_description'] == 'yes')
    dates = sorted(o['first_posted'] for o in openings if o['first_posted'])
    span_days = (parse_day(dates[-1]) - parse_day(dates[0])).days if len(dates) > 1 else 0

    def week_of(d):
        day = parse_day(d)
        if not day:
            return 'no date'
        monday = date.fromordinal(day.toordinal() - day.weekday())
        return 'w/c ' + monday.isoformat()

    city_key_disp = {}
    for o in openings:
        k = norm(o['city']) or '(country only) ' + o['country']
        city_key_disp.setdefault(k, o['city'] or f'{o["country"]} (no city)')
    by_city = Counter(norm(o['city']) or '(country only) ' + o['country'] for o in openings)

    per_country = []
    for c, rows in sorted(group_by(openings, lambda o: o['country'] or 'not stated').items(), key=lambda x: -len(x[1])):
        per_country.append(dict(country=c, openings=len(rows), roles=len({(o['company_key'], o['title_key']) for o in rows}),
                                companies=len({o['company_key'] for o in rows}),
                                with_pay=sum(1 for o in rows if o['salary_kind'])))

    pay_openings = [o for o in openings if o['salary_kind']]
    role_pay = {}
    for o in pay_openings:
        role_pay.setdefault((o['company_key'], o['title_key']), o)
    pay_rows = list(role_pay.values())  # one per role, so a role posted in several places counts once
    ranged = [o for o in pay_rows if o['salary_period'] in ANNUAL and o['salary_kind'] in ('range', 'point')]
    floors = [o for o in pay_rows if o['salary_kind'] == 'floor']
    other_period = [o for o in pay_rows if o['salary_period'] not in ANNUAL and o['salary_kind'] in ('range', 'point')]

    def pay_stats(rows):
        mids = [o['salary_annual_mid'] for o in rows]
        los = [o['salary_min'] * ANNUAL[o['salary_period']] for o in rows]
        his = [o['salary_max'] * ANNUAL[o['salary_period']] for o in rows]
        return dict(n=len(rows), annual_mid_p25=pct(mids, .25), annual_mid_median=pct(mids, .5),
                    annual_mid_p75=pct(mids, .75), annual_low_median=pct(los, .5), annual_high_median=pct(his, .5),
                    periods=dict(Counter(o['salary_period'] for o in rows)),
                    from_field=sum(1 for o in rows if o['salary_from'].startswith('field')),
                    from_text=sum(1 for o in rows if o['salary_from'].startswith('text')))

    summary = dict(
        records_read=len(recs), records_kept=len(kept), records_dropped=len(dropped),
        retired_records=len(retired), retired_merged_into_openings=retired_merged,
        closed_openings=len(closed), closed_records=sum(len(v) for v in closed.values()),
        merged_by_identical_ad_text=merged_by_text,
        review_rows_applied=review_applied, review_excluded=len(review_excluded),
        employer_flags=dict(Counter(o['employer_flag'] for o in openings if o['employer_flag']).most_common()),
        dropped_by_reason=dict(Counter(why for _, why in dropped)),
        openings=n_open, open_now=sum(1 for o in openings if o['open_now'] == 'yes'), roles=len(roles),
        companies=len(companies), duplicates_merged=len(kept) + retired_merged - n_open, openings_with_description=with_desc,
        posting_dates=dict(first=dates[0] if dates else '', last=dates[-1] if dates else '', span_days=span_days),
        per_country=per_country,
        by_title_group=dict(Counter(o['title_group'] for o in openings).most_common()) if groups_def else {},
        by_title_group_and_country={f'{g} / {c}': n for (g, c), n in Counter(
            (o['title_group'], o['country']) for o in openings).most_common()} if groups_def else {},
        by_city={city_key_disp[k]: n for k, n in by_city.most_common(a.top)},
        by_week=dict(sorted(Counter(week_of(o['first_posted']) for o in openings).items())),
        by_month=dict(sorted(Counter((o['first_posted'] or '')[:7] or 'no date' for o in openings).items())),
        by_seniority=dict(Counter(o['seniority'] for o in openings).most_common()),
        by_work_mode=dict(Counter(o['work_mode'] for o in openings).most_common()),
        work_mode_evidence={f'{m} ← "{e}"': n for (m, e), n in Counter(
            (o['work_mode'], re.sub(r'\s+', ' ', o['work_mode_evidence'].lower())[:70]) for o in openings
            if o['work_mode_evidence']).most_common(40)},
        by_employment_type=dict(Counter(o['employment_type'] or 'not stated' for o in openings).most_common()),
        by_source=dict(Counter(s for o in openings for s in o['sources'].split(';') if s).most_common()),
        only_one_source=dict(Counter(o['sources'] for o in openings if ';' not in o['sources']).most_common(5)),
        records_per_opening=dict(sorted(Counter(o['records'] for o in openings).items())),
        top_companies=[dict(company=comp_name[k], openings=c, roles=comp_roles[k], places=len(comp_cities[k]),
                            industry=comp_info[k][0], employees=comp_info[k][1], hq_country=comp_info[k][2],
                            flag=comp_flag.get(k, ''))
                       for k, c in companies.most_common(a.top)],
        pay=dict(openings_with_pay=len(pay_openings), share=round(len(pay_openings) / n_open, 3) if n_open else 0,
                 roles_with_pay=len(pay_rows), roles_share=round(len(pay_rows) / len(roles), 3) if roles else 0,
                 ranges=len(ranged), floors_only=len(floors), ceilings_only=sum(1 for o in pay_rows if o['salary_kind'] == 'ceiling'),
                 hourly_daily_weekly=len(other_period),
                 where_figures_came_from=dict(Counter(o['salary_from'].split(' (')[0] for o in pay_rows).most_common()),
                 by_currency={f'{c} ({gn})': pay_stats(rs) for (c, gn), rs in sorted(
                     group_by(ranged, lambda o: (o['salary_currency'], o['salary_gross_net'] or 'not stated')).items(),
                     key=lambda x: -len(x[1]))},
                 by_seniority={f'{s} / {c}': pay_stats(rs) for (s, c), rs in sorted(
                     group_by(ranged, lambda o: (o['seniority'], o['salary_currency'])).items(), key=lambda x: -len(x[1]))
                     if len(rs) >= 3},
                 by_country={f'{k} / {c}': pay_stats(rs) for (k, c), rs in sorted(
                     group_by(ranged, lambda o: (o['country'], o['salary_currency'])).items(), key=lambda x: -len(x[1]))
                     if len(rs) >= 3},
                 floors={f'{c} / {p}': dict(n=len(rs), median_floor=pct([o['salary_min'] for o in rs], .5))
                         for (c, p), rs in group_by(floors, lambda o: (o['salary_currency'], o['salary_period'])).items()},
                 hourly_etc={f'{c} / {p}': dict(n=len(rs), median_mid=pct([(o['salary_min'] + o['salary_max']) / 2 for o in rs], .5))
                             for (c, p), rs in group_by(other_period, lambda o: (o['salary_currency'], o['salary_period'])).items()}),
        years_experience=dict(Counter(years_bucket(o['years_experience_min']) for o in openings).most_common()),
        languages=dict(Counter(l for o in openings for l in o['languages'].split(';') if l).most_common()),
        skills=dict(Counter(s for o in openings for s in o['skills'].split(';') if s).most_common()),
        kept_titles=dict(Counter(o['title_key'] for o in openings).most_common(30)),
        titles_dropped=dict(Counter(unescape(r.get('title')) for r, why in dropped
                                    if why in ('title outside the role', 'title excluded')).most_common(25)),
        places_dropped=dict(Counter(r.get('location') or r.get('country') or '' for r, why in dropped
                                    if why == 'place outside the market').most_common(15)),
    )
    (out / 'summary.json').write_text(json.dumps(summary, indent=2, ensure_ascii=False, default=str), encoding='utf-8')

    # ---------------------------------------------------------------- summary.md
    md = ['# Job postings summary', '',
          f'{len(recs)} records read; {len(kept) + retired_merged} kept; **{n_open} openings** ({summary["open_now"]} '
          f'open now) in {len(roles)} roles at {len(companies)} companies; {summary["duplicates_merged"]} '
          f'records merged into openings ({retired_merged} of them expired records matching a live one, '
          f'{merged_by_text} openings merged because the same ad ran under two employer names). '
          f'Posted {summary["posting_dates"]["first"]} to {summary["posting_dates"]["last"]}.', '',
          (f'**Review applied:** {review_applied} rows from `{a.review_in}`, {len(review_excluded)} of them excluded. '
           if a.review_in else
           '**Not reviewed yet.** `review.csv` lists each opening with the sentences about pay, work mode and experience '
           'and the script\'s guesses: correct the rows that need it and run again with `--review-in`. ') + '\n\n' +
          f'**{len(closed)} more postings look closed:** records with `job_id_expired` = 1 that match no live record, '
          f'{summary["closed_records"]} records, listed in `closed.csv`. They are not in the openings; say so, and give '
          f'both numbers if they matter.', '',
          '## Check these first', '',
          'Kept titles (normalised; check that every one is the role):', '',
          md_table(['title', 'openings'], summary['kept_titles'].items()), '',
          'Titles dropped (check that none is the role):', '',
          md_table(['title', 'records'], summary['titles_dropped'].items()), '',
          'Records dropped, by reason:', '', md_table(['reason', 'records'], summary['dropped_by_reason'].items()), '',
          'Locations dropped as outside the market:', '', md_table(['location', 'records'], summary['places_dropped'].items()), '',
          'Sources (an opening can have several). When one source holds most openings, give pay with and without it:', '',
          md_table(['source', 'openings'], summary['by_source'].items()), '',
          'Employer names that look like a job board, a recruiter or a placeholder (find the employer in the ad, or '
          'keep them out of the top-companies table):', '',
          md_table(['flag', 'openings'], summary['employer_flags'].items()), '',
          'Work mode, with the phrase each reading came from (the weakest table: read these, and correct any phrase '
          'that is not about where the job is done):', '',
          md_table(['reading ← phrase', 'openings'], summary['work_mode_evidence'].items()), '',
          'Pay snippets (check a few: is each a pay figure for this job, with the right period and country?):', '']
    for o in pay_rows[:15]:
        rng = (f'{fmt(o["salary_min"])}–{fmt(o["salary_max"])}' if o['salary_kind'] in ('range', 'point')
               else (f'from {fmt(o["salary_min"])}' if o['salary_kind'] == 'floor' else f'up to {fmt(o["salary_max"])}'))
        md.append(f'- {o["company"]} · {o["title"]} · {o["city"] or o["country"]}: {rng} {o["salary_currency"]} '
                  f'/{o["salary_period"].lower()} {o["salary_gross_net"]} ({o["salary_from"]}) — "{o["salary_snippet"][:150]}"')
    md += ['', '## By country', '',
           md_table(['country', 'openings', 'roles', 'companies', 'with pay'],
                    [(p['country'], p['openings'], p['roles'], p['companies'], p['with_pay']) for p in per_country])]
    if groups_def:
        md += ['', '## By title group', '', md_table(['group', 'openings'], summary['by_title_group'].items()), '',
               md_table(['group / country', 'openings'], summary['by_title_group_and_country'].items())]
    md += ['', '## Top hiring companies', '',
           'A company with many openings and one role has posted one job in many places. Company size and HQ come from '
           'the job record; check them before quoting them.', '',
           md_table(['company', 'openings', 'roles', 'places', 'industry', 'employees', 'HQ', 'flag'],
                    [(t['company'], t['openings'], t['roles'], t['places'], t['industry'], t['employees'], t['hq_country'],
                      t['flag']) for t in summary['top_companies']]), '',
           '## Cities', '', md_table(['city', 'openings'], summary['by_city'].items()), '',
           '## When first posted', '',
           ('By week:' if span_days <= 70 else 'By month:'), '',
           md_table(['week' if span_days <= 70 else 'month', 'openings'],
                    (summary['by_week'] if span_days <= 70 else summary['by_month']).items()), '',
           'Counts for weeks further back are a floor, so a rising line is not by itself growth.', '',
           '## Seniority (from the title)', '', md_table(['level', 'openings'], summary['by_seniority'].items()), '',
           '## Work mode (from location and description text)', '',
           md_table(['mode', 'openings'], summary['by_work_mode'].items()), '',
           f'Descriptions present for {with_desc} of {n_open} openings; without one, work mode, pay text, skills and '
           'experience read as "not stated".', '',
           '## Employment type', '', md_table(['type', 'openings'], summary['by_employment_type'].items()), '',
           '## Pay', '',
           f'{len(pay_openings)} of {n_open} openings state pay ({summary["pay"]["share"]:.0%}); as roles, '
           f'{len(pay_rows)} of {len(roles)} ({summary["pay"]["roles_share"]:.0%}). The figures below count each role '
           f'once: {len(ranged)} yearly or monthly ranges, {len(floors)} "from" only, {summary["pay"]["ceilings_only"]} '
           f'"up to" only, {len(other_period)} hourly, daily or weekly. Where the figures came from: '
           f'{json.dumps(summary["pay"]["where_figures_came_from"])}.', '',
           'Yearly and monthly ranges, annualised midpoints (monthly = annual / 12):', '']
    rows = [(k, s['n'], fmt(s['annual_mid_p25']), fmt(s['annual_mid_median']), fmt(s['annual_mid_p75']),
             fmt((s['annual_mid_median'] or 0) / 12), json.dumps(s['periods']), f"{s['from_field']} / {s['from_text']}")
            for k, s in summary['pay']['by_currency'].items()]
    md.append(md_table(['currency (gross/net)', 'n', 'p25', 'median', 'p75', 'median / month', 'periods stated',
                        'field / text'], rows))
    for label, key in (('By seniority', 'by_seniority'), ('By country', 'by_country')):
        if summary['pay'][key]:
            md += ['', f'{label} (groups with 3+ ranges):', '',
                   md_table(['group / currency', 'n', 'p25', 'median', 'p75'],
                            [(k, s['n'], fmt(s['annual_mid_p25']), fmt(s['annual_mid_median']), fmt(s['annual_mid_p75']))
                             for k, s in summary['pay'][key].items()])]
    if floors:
        md += ['', '"From" figures only (a floor, not a range):', '',
               md_table(['currency / period', 'n', 'median floor'],
                        [(k, v['n'], fmt(v['median_floor'])) for k, v in summary['pay']['floors'].items()])]
    if other_period:
        md += ['', 'Hourly, daily or weekly rates (not annualised):', '',
               md_table(['currency / period', 'n', 'median midpoint'],
                        [(k, v['n'], fmt(v['median_mid'])) for k, v in summary['pay']['hourly_etc'].items()])]
    md += ['', '## Asked for', '', 'Years of experience (minimum stated):', '',
           md_table(['years', 'openings'], summary['years_experience'].items()), '',
           'Languages:', '', md_table(['language', 'openings'], summary['languages'].items()), '', 'Skills and tools:', '',
           md_table(['skill', 'openings'], summary['skills'].items()) if skills else '_no --skills given_', '',
           'Records per opening:', '', md_table(['records', 'openings'], summary['records_per_opening'].items()), '']
    (out / 'summary.md').write_text('\n'.join(md), encoding='utf-8')

    print(f'{len(recs)} records read, {len(kept)} kept, {n_open} openings ({summary["open_now"]} open now), '
          f'{len(roles)} roles, {len(companies)} companies; {len(pay_openings)} openings with pay.')
    print(f'Dropped: {summary["dropped_by_reason"]}')
    print(f'{len(closed)} postings look closed (expired, no live match): closed.csv')
    print((f'Review: {review_applied} rows changed from {a.review_in}, {len(review_excluded)} of them excluded.'
           if a.review_in else 'Not reviewed yet: read review.csv, write changes, run again with --review-in.'))
    print(f'Wrote {out}/summary.md, summary.json, openings.csv, dropped.csv, closed.csv; {review_path}')


if __name__ == '__main__':
    main()
