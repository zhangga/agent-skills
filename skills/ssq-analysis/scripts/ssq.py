"""Persistent SSQ analysis and prospective ledger. Python 3.10+, standard library only."""
from __future__ import annotations

import argparse
import csv
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hashlib
from html.parser import HTMLParser
import json
import math
import os
from pathlib import Path
import re
import secrets
import sqlite3
import sys
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

CN = timezone(timedelta(hours=8))
HISTORY = 'https://www.swlc.net.cn/lottery/ssq.html'
OFFICIAL_HOSTS = {'www.swlc.net.cn', 'www.scflcp.com.cn', 'www.cwl.gov.cn', 'www.bwlc.net', 'mzj.beijing.gov.cn', 'www.mof.gov.cn'}
DEFAULT_ROOT = Path(os.environ.get('SSQ_DATA_DIR', str(Path.home() / 'Documents' / 'Codex' / 'ssq-analysis-data')))
DEFAULTS = [
    {'id': 'hot50-v1', 'kind': 'hot', 'window': 50, 'tie_break': 'number_ascending'},
    {'id': 'cold50-v1', 'kind': 'cold', 'window': 50, 'tie_break': 'number_ascending'},
    {'id': 'overdue50-v1', 'kind': 'overdue', 'window': 50, 'tie_break': 'number_ascending'},
]


def now():
    return datetime.now(CN)


def stamp():
    return now().isoformat(timespec='seconds')


def dumps(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def digest(obj):
    return hashlib.sha256(dumps(obj).encode('utf-8')).hexdigest()


def official_url(value):
    parsed = urlparse(value)
    if parsed.scheme != 'https' or parsed.hostname not in OFFICIAL_HOSTS:
        raise ValueError('Use a verified official HTTPS source; supported hosts are listed in the script.')
    return value


def valid_issue(value):
    value = str(value)
    if not re.fullmatch(r'20\d{5}', value) or int(value[-3:]) == 0:
        raise ValueError(f'Invalid issue: {value}')
    return value


def numbers(red, blue):
    if not isinstance(red, list) or any(type(x) is not int for x in red):
        raise ValueError('Red numbers must be a list of integers.')
    if len(red) != 6 or len(set(red)) != 6 or not all(1 <= x <= 33 for x in red):
        raise ValueError('Require six DISTINCT red numbers in 1..33.')
    if type(blue) is not int or not 1 <= blue <= 16:
        raise ValueError('Require one blue number in 1..16; overlap with a red number IS allowed.')
    return sorted(red), blue


def read_request(path):
    value = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if not isinstance(value, dict):
        raise ValueError('Request must be a JSON object.')
    return value


def connect(root):
    root.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(root / 'ssq.sqlite3', timeout=20)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA foreign_keys=ON')
    con.executescript('''
        CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS draws(issue TEXT PRIMARY KEY,draw_date TEXT UNIQUE NOT NULL,payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS forecasts(issue TEXT PRIMARY KEY,target_date TEXT NOT NULL,created_at TEXT NOT NULL,payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS feedback(id INTEGER PRIMARY KEY,issue TEXT NOT NULL,created_at TEXT NOT NULL,payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS strategies(id TEXT PRIMARY KEY,created_at TEXT NOT NULL,payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS promotions(id INTEGER PRIMARY KEY,effective_issue TEXT NOT NULL,created_at TEXT NOT NULL,payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY,kind TEXT NOT NULL,created_at TEXT NOT NULL,payload TEXT NOT NULL);
    ''')
    for table in ('draws', 'forecasts', 'feedback', 'strategies', 'promotions', 'events'):
        for op in ('UPDATE', 'DELETE'):
            con.execute(f"CREATE TRIGGER IF NOT EXISTS immutable_{table}_{op} BEFORE {op} ON {table} BEGIN SELECT RAISE(ABORT,'Append-only ledger: do not rewrite historical records'); END")
    with con:
        for strategy in DEFAULTS:
            con.execute('INSERT OR IGNORE INTO strategies VALUES(?,?,?)', (strategy['id'], stamp(), dumps(strategy)))
        settings = {'timezone': 'Asia/Shanghai', 'reminder_time': '18:00', 'reminder_weekdays': ['MO','WE','SA'], 'primary_strategy': 'hot50-v1', 'checkpoint_every': 30, 'min_common_prospective_before_promotion': 60}
        con.execute('INSERT OR IGNORE INTO meta VALUES(?,?)', ('settings', dumps(settings)))
    return con


def event(con, kind, payload):
    con.execute('INSERT INTO events(kind,created_at,payload) VALUES(?,?,?)', (kind, stamp(), dumps(payload)))


def get_meta(con, key, default=None):
    row = con.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()
    return json.loads(row[0]) if row else default


def set_meta(con, key, value):
    con.execute('INSERT INTO meta VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', (key, dumps(value)))


def get_draws(con):
    return [json.loads(r[0]) for r in con.execute('SELECT payload FROM draws ORDER BY draw_date')]


def clean_draw(d):
    issue = valid_issue(d['issue'])
    dt = date.fromisoformat(d['date'])
    if str(dt.year) != issue[:4] or dt > now().date():
        raise ValueError('Future draw or issue/date year mismatch.')
    red, blue = numbers(d['red'], d['blue'])
    return {'issue': issue, 'date': dt.isoformat(), 'red': red, 'blue': blue,
            'source_url': official_url(d['source_url']), 'verified_at': d.get('verified_at', stamp())}


def merge_draws(con, draws):
    cleaned = [clean_draw(d) for d in draws]
    additions = []
    seen = {}
    for d in cleaned:
        old = seen.get(d['issue'])
        row = con.execute('SELECT payload FROM draws WHERE issue=?', (d['issue'],)).fetchone()
        old = json.loads(row[0]) if row else old
        if old:
            if any(old[k] != d[k] for k in ('date','red','blue')):
                raise ValueError(f"Source conflict for {d['issue']}; preserve prior data and verify official correction.")
        else:
            additions.append(d)
            seen[d['issue']] = d
    with con:
        for d in additions:
            con.execute('INSERT INTO draws VALUES(?,?,?)', (d['issue'], d['date'], dumps(d)))
        event(con, 'draw_import', {'count': len(additions), 'issues': [d['issue'] for d in additions]})
    return len(additions)


class HistoryParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows, self.row, self.cell = [], None, None

    def handle_starttag(self, tag, attrs):
        if tag == 'tr':
            self.row = []
        elif tag == 'td' and self.row is not None:
            self.cell = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag == 'td' and self.cell is not None:
            self.row.append(' '.join(' '.join(self.cell).split()))
            self.cell = None
        elif tag == 'tr' and self.row is not None:
            if self.row and re.fullmatch(r'20\d{5}', self.row[0]):
                self.rows.append(self.row)
            self.row = None


def parse_history(html, source):
    parser = HistoryParser()
    parser.feed(html)
    result = []
    for row in parser.rows:
        if len(row) < 4:
            raise ValueError('Official table layout changed.')
        red = [int(x) for x in re.findall(r'\d{1,2}', row[2])]
        result.append(clean_draw({'issue': row[0], 'date': row[1][:10], 'red': red, 'blue': int(row[3]), 'source_url': source}))
    if not result:
        raise ValueError('Official page contains no valid draw rows; do not treat this as an empty history.')
    return sorted(result, key=lambda d: d['date'])


def fetch_url(url):
    req = Request(url, headers={'User-Agent': 'Mozilla/5.0 SSQ-personal-analysis', 'Accept': 'text/html'})
    with urlopen(req, timeout=25) as response:
        return response.read().decode('utf-8')


def refresh(con, root, fetcher=fetch_url):
    cutoff = (now().date() - timedelta(days=366)).isoformat()
    params = {'view': 'previous', 'limit': 100}
    all_rows, pages = [], []
    previous_earliest = None
    cache = root / 'source-cache'
    cache.mkdir(exist_ok=True)
    for _ in range(6):
        url = HISTORY + '?' + urlencode(params)
        html = fetcher(url)
        rows = parse_history(html, url)
        if previous_earliest is not None and rows[0]['date'] >= previous_earliest:
            raise ValueError('Historical pagination did not advance; data is incomplete.')
        previous_earliest = rows[0]['date']
        all_rows.extend(rows)
        pages.append(url)
        (cache / (hashlib.sha256(html.encode()).hexdigest()[:20] + '.html')).write_text(html, encoding='utf-8')
        if rows[0]['date'] <= cutoff:
            break
        oldest = rows[0]['issue']
        params['end_issue'] = str(int(oldest) - 1) if int(oldest[-3:]) > 1 else f'{int(oldest[:4])-1}999'
    if not all_rows or min(d['date'] for d in all_rows) > cutoff:
        raise ValueError('Could not obtain a full year. Keep previous records and report incomplete refresh.')
    count = merge_draws(con, all_rows)
    snapshot = {'at': stamp(), 'urls': pages, 'latest_issue': max(all_rows,key=lambda d:d['date'])['issue'], 'added': count}
    with con:
        set_meta(con, 'last_refresh', snapshot)
    return snapshot


def analyze(draws):
    cutoff = (now().date() - timedelta(days=365)).isoformat()
    year = [d for d in draws if d['date'] >= cutoff]
    def frequency(values, size):
        c = Counter(values)
        return {f'{i:02}': c[i] for i in range(1,size+1)}
    return {'periods': len(year), 'first': year[0]['date'] if year else None,
            'last': year[-1]['date'] if year else None,
            'red_frequency': frequency((n for d in year for n in d['red']),33),
            'blue_frequency': frequency((d['blue'] for d in year),16),
            'red_expected_each': len(year)*6/33, 'blue_expected_each': len(year)/16,
            'consecutive_pair_periods': sum(any(b-a == 1 for a,b in zip(d['red'],d['red'][1:])) for d in year),
            'warning': 'Descriptive history; no established increase in future winning probability.'}


def select(draws, strategy):
    window = draws[-strategy['window']:]
    if len(window) != strategy['window']:
        raise ValueError(f"Need {strategy['window']} draws for {strategy['id']}.")
    def pick(size, count, getter):
        counts = Counter(x for d in window for x in getter(d))
        if strategy['kind'] == 'overdue':
            last = {i: -1 for i in range(1,size+1)}
            for index,d in enumerate(window):
                for x in getter(d):
                    last[x] = index
            order = sorted(last,key=lambda x:(last[x],x))
        else:
            direction = -1 if strategy['kind'] == 'hot' else 1
            order = sorted(range(1,size+1),key=lambda x:(direction*counts[x],x))
        return sorted(order[:count]), {f'{i:02}':counts[i] for i in range(1,size+1)}
    red, rc = pick(33,6,lambda d:d['red'])
    blue, bc = pick(16,1,lambda d:[d['blue']])
    return {'red': red, 'blue': blue[0], 'window': len(window), 'window_start_issue': window[0]['issue'], 'red_frequency': rc, 'blue_frequency': bc}


def primary_for(con, issue):
    primary = get_meta(con,'settings')['primary_strategy']
    for row in con.execute('SELECT payload FROM promotions WHERE effective_issue<=? ORDER BY effective_issue,id',(issue,)):
        primary = json.loads(row[0])['strategy_id']
    return primary


def forecast(con, request):
    issue = valid_issue(request['issue'])
    target = date.fromisoformat(request['target_date'])
    if issue[:4] != str(target.year):
        raise ValueError('Target issue and date must have the same year.')
    existing = con.execute('SELECT payload FROM forecasts WHERE issue=?',(issue,)).fetchone()
    if existing:
        payload = json.loads(existing[0])
        if payload['target_date'] != target.isoformat():
            raise ValueError('Existing forecast has a different target date; do not overwrite it.')
        return {'existing': True, 'forecast': payload}
    if now() >= datetime.combine(target,time(21,15),CN):
        raise ValueError('Target draw time has passed; historical forecasts cannot be manufactured.')
    if request.get('calendar_checked') is not True or not request.get('calendar_note'):
        raise ValueError('First check official draw schedule and holiday closure notices.')
    official_url(request['calendar_source'])
    if request.get('issue_status') not in ('official','derived_from_latest_official'):
        raise ValueError('Disclose whether the target issue is officially announced or derived from the latest official result.')
    fresh = get_meta(con,'last_refresh')
    if not fresh or now() - datetime.fromisoformat(fresh['at']) > timedelta(hours=24):
        raise ValueError('Refresh official data before generating a new forecast.')
    draws = [d for d in get_draws(con) if d['date'] < target.isoformat()]
    if not draws or con.execute('SELECT 1 FROM draws WHERE issue=?',(issue,)).fetchone():
        raise ValueError('No eligible history or target already drawn.')
    last = draws[-1]
    if target.year not in (int(last['issue'][:4]),int(last['issue'][:4])+1):
        raise ValueError('Target year is not adjacent to the latest official draw.')
    expected_issue = str(int(last['issue'])+1) if target.year == int(last['issue'][:4]) else f'{target.year}001'
    if issue != expected_issue:
        raise ValueError('Target must be the next issue after the latest verified draw; resolve any missing results first.')
    if (target-date.fromisoformat(last['date'])).days > 7 and not request.get('verified_gap_reason'):
        raise ValueError('History appears stale. A holiday gap needs a sourced explanation.')
    for year in sorted({d['issue'][:4] for d in draws}):
        serials = sorted(int(d['issue'][-3:]) for d in draws if d['issue'].startswith(year))
        if serials != list(range(serials[0],serials[-1]+1)):
            raise ValueError('Missing issue inside stored history; resolve it before issuing a forecast.')
    methods = [json.loads(r[0]) for r in con.execute('SELECT payload FROM strategies ORDER BY id')]
    predictions = {m['id']: select(draws,m) for m in methods}
    rng = secrets.SystemRandom()
    predictions['random-v1'] = {'red': sorted(rng.sample(range(1,34),6)), 'blue': rng.randrange(1,17)}
    primary = primary_for(con,issue)
    if primary not in predictions:
        raise ValueError('Active strategy definition is missing.')
    payload = {'schema':1,'issue':issue,'target_date':target.isoformat(),'created_at':stamp(),
        'timing':'day_before' if (target-now().date()).days==1 else 'same_day' if target==now().date() else 'earlier',
        'origin':request.get('origin','new_forecast'), 'cutoff_issue':last['issue'], 'cutoff_date':last['date'],
        'history_sha256':digest([{k:d[k] for k in ('issue','date','red','blue')} for d in draws]),
        'history_periods':len(draws),'strategy_id':primary,'predictions':predictions,'analysis':analyze(draws),
        'calendar_source':request['calendar_source'],'calendar_note':request['calendar_note'],
        'issue_status':request['issue_status'],'purchase_status':'unknown'}
    with con:
        con.execute('INSERT INTO forecasts VALUES(?,?,?,?)',(issue,target.isoformat(),payload['created_at'],dumps(payload)))
        event(con,'forecast_created',{'issue':issue,'primary':primary,'history_sha256':payload['history_sha256']})
    return {'existing':False,'forecast':payload}


def yuan(value):
    if value is None:
        return None
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        raise ValueError('Money must be a decimal amount.') from None
    if not amount.is_finite() or amount < 0 or amount != amount.quantize(Decimal('0.01')):
        raise ValueError('Money must be nonnegative with at most two decimal places.')
    return format(amount,'.2f')


def record_feedback(con, request):
    issue = valid_issue(request['issue'])
    allowed = {'issue','purchase_status','tickets','spent_yuan','prize_yuan','message','use_forecast_numbers','copies'}
    if set(request)-allowed or not request.get('message'):
        raise ValueError('Unknown fields, or missing original user feedback in message.')
    row = con.execute('SELECT payload FROM feedback WHERE issue=? ORDER BY id DESC LIMIT 1',(issue,)).fetchone()
    prior = json.loads(row[0]) if row else {'issue':issue,'purchase_status':'unknown','tickets':None,'spent_yuan':None,'prize_yuan':None}
    payload = dict(prior)
    for k in ('purchase_status','tickets','spent_yuan','prize_yuan'):
        if k in request:
            payload[k] = request[k]
    if request.get('use_forecast_numbers'):
        row = con.execute('SELECT payload FROM forecasts WHERE issue=?',(issue,)).fetchone()
        if not row:
            raise ValueError('No saved forecast for the specified issue.')
        f = json.loads(row[0]); pick = f['predictions'][f['strategy_id']]
        payload['tickets'] = [{'red':pick['red'],'blue':pick['blue'],'copies':request.get('copies')}]
    if payload['purchase_status'] not in ('unknown','bought','not_bought'):
        raise ValueError('purchase_status must be unknown, bought, or not_bought.')
    if payload['tickets'] is not None:
        if not isinstance(payload['tickets'],list) or not payload['tickets']:
            raise ValueError('Tickets must be a nonempty list or null.')
        for t in payload['tickets']:
            t['red'],t['blue'] = numbers(t['red'],t['blue'])
            if t.get('copies') is not None and (type(t['copies']) is not int or t['copies']<1):
                raise ValueError('Copies must be a positive integer or null if not known.')
    payload['spent_yuan'] = yuan(payload['spent_yuan'])
    payload['prize_yuan'] = yuan(payload['prize_yuan'])
    if payload['purchase_status']=='not_bought' and (payload['tickets'] or any(payload[k] not in (None,'0.00') for k in ('spent_yuan','prize_yuan'))):
        raise ValueError('Not-bought feedback conflicts with tickets or positive amounts.')
    payload['message'] = request['message']
    payload['updated_at'] = stamp()
    payload['prize_source'] = 'user_reported' if payload['prize_yuan'] is not None else 'unknown'
    with con:
        con.execute('INSERT INTO feedback(issue,created_at,payload) VALUES(?,?,?)',(issue,stamp(),dumps(payload)))
    return payload


def hits(pick, actual):
    return {'red_hits':len(set(pick['red']) & set(actual['red'])),'blue_hit':int(pick['blue']==actual['blue'])}


def tail_binomial(k,n,p):
    return min(1.0,sum(math.exp(math.lgamma(n+1)-math.lgamma(j+1)-math.lgamma(n-j+1)+j*math.log(p)+(n-j)*math.log1p(-p)) for j in range(k,n+1)))


def red_tail(k,n):
    one = [math.comb(6,j)*math.comb(27,6-j)/math.comb(33,6) for j in range(7)]
    mass = [1.0]
    for _ in range(n):
        new = [0.0]*(len(mass)+6)
        for i,v in enumerate(mass):
            for j,p in enumerate(one):
                new[i+j] += v*p
        mass = new
    return min(1.0,sum(mass[k:]))


def holm(ps):
    out = [0.0]*len(ps)
    running = 0.0
    for rank,index in enumerate(sorted(range(len(ps)),key=lambda i:ps[i])):
        running = max(running,(len(ps)-rank)*ps[index])
        out[index] = min(1.0,running)
    return out


def latest_feedback(con):
    return {r[0]: json.loads(r[1]) for r in con.execute('SELECT issue,payload FROM feedback ORDER BY id')}


def review(con):
    draws = {d['issue']:d for d in get_draws(con)}
    forecasts = [json.loads(r[0]) for r in con.execute('SELECT payload FROM forecasts ORDER BY target_date')]
    results, by_method = [], {}
    for f in forecasts:
        if f['issue'] not in draws:
            continue
        scores = {name:hits(pick,draws[f['issue']]) for name,pick in f['predictions'].items()}
        results.append({'issue':f['issue'],'date':f['target_date'],'primary_strategy':f['strategy_id'],'scores':scores})
        for name,score in scores.items():
            by_method.setdefault(name,[]).append(score)
    stats = []
    for name,scores in sorted(by_method.items()):
        n = len(scores); red = sum(s['red_hits'] for s in scores); blue = sum(s['blue_hit'] for s in scores)
        stats.append({'strategy_id':name,'n':n,'red_hits':red,'red_mean':red/n,'blue_hits':blue,'blue_rate':blue/n,
            'red_p_exploratory':red_tail(red,n),'blue_p_exploratory':tail_binomial(blue,n,1/16)})
    tested = [s for s in stats if s['strategy_id']!='random-v1']
    adjusted = holm([s[k] for s in tested for k in ('red_p_exploratory','blue_p_exploratory')])
    for i,s in enumerate(tested):
        s['red_p_holm'] = adjusted[2*i]; s['blue_p_holm'] = adjusted[2*i+1]
    current = latest_feedback(con)
    matched_money = [p for p in current.values() if p['purchase_status']=='bought' and p['spent_yuan'] is not None and p['prize_yuan'] is not None]
    spent = sum((Decimal(p['spent_yuan']) for p in matched_money),Decimal(0))
    prize = sum((Decimal(p['prize_yuan']) for p in matched_money),Decimal(0))
    actual_checks = []
    for issue,p in current.items():
        if issue in draws and p.get('tickets'):
            ticket_hits = [hits(t,draws[issue]) for t in p['tickets']]
            actual_checks.append({'issue':issue,'ticket_hits':ticket_hits,'reported_prize_yuan':p['prize_yuan'],
                'needs_receipt_check':p['purchase_status']=='bought' and p['prize_yuan']=='0.00' and any(s['blue_hit'] for s in ticket_hits)})
    n = len(results)
    return {'analysis':analyze(list(draws.values())), 'forecast_count':len(forecasts),'settled_forecasts':n,
        'pending_issues':[f['issue'] for f in forecasts if f['issue'] not in draws],
        'strategies':stats, 'results':results, 'actual_ticket_checks':actual_checks,
        'next_checkpoint':(n//30+1)*30,'checkpoint_due':n>0 and n%30==0,
        'reported_purchase_issues':sum(p['purchase_status']=='bought' for p in current.values()),
        'financials':{'complete_issues':len(matched_money),'spent_yuan':format(spent,'.2f'),'prize_yuan':format(prize,'.2f'),'net_yuan':format(prize-spent,'.2f'),
            'incomplete_bought_issues':[p['issue'] for p in current.values() if p['purchase_status']=='bought' and (p['spent_yuan'] is None or p['prize_yuan'] is None)]},
        'interpretation':'Prospective saved predictions only; money is user-reported, incomplete amounts are excluded. Repeated-look p-values remain exploratory; no automatic proof of an edge or automatic promotion.'}


def financial_summary(entries):
    bought = [p for p in entries if p['purchase_status'] == 'bought']
    complete = [p for p in bought if p['spent_yuan'] is not None and p['prize_yuan'] is not None]
    def total(records, key):
        values = [Decimal(p[key]) for p in records if p[key] is not None]
        return format(sum(values, Decimal(0)), '.2f') if values else None
    spent, prize = total(complete, 'spent_yuan'), total(complete, 'prize_yuan')
    return {
        'bought_issues': len(bought), 'complete_issues': len(complete),
        'reported_winning_issues': sum(p['prize_yuan'] is not None and Decimal(p['prize_yuan']) > 0 for p in bought),
        'known_spent_yuan': total(bought, 'spent_yuan'), 'known_prize_yuan': total(bought, 'prize_yuan'),
        'complete_spent_yuan': spent, 'complete_prize_yuan': prize,
        'net_yuan': format(Decimal(prize) - Decimal(spent), '.2f') if complete else None,
        'missing_spent_issues': [p['issue'] for p in bought if p['spent_yuan'] is None],
        'missing_prize_issues': [p['issue'] for p in bought if p['prize_yuan'] is None],
        'missing_ticket_issues': [p['issue'] for p in bought if not p.get('tickets')],
    }


def weekly_report(con, week_start=None):
    today = now().date()
    start = date.fromisoformat(week_start) if week_start else today - timedelta(days=today.weekday() + 7)
    if start.weekday() != 0 or start > today:
        raise ValueError('week-start must be a Monday no later than today in Asia/Shanghai.')
    end = start + timedelta(days=6)
    draws = {d['issue']: d for d in get_draws(con)}
    forecasts = {r[0]: json.loads(r[1]) for r in con.execute('SELECT issue,payload FROM forecasts')}
    feedback = latest_feedback(con)
    dated, unassigned = [], []
    for issue in sorted(draws.keys() | forecasts.keys() | feedback.keys()):
        actual, forecast_row, purchase = draws.get(issue), forecasts.get(issue), feedback.get(issue)
        draw_date = actual['date'] if actual else forecast_row['target_date'] if forecast_row else None
        if draw_date is None:
            unassigned.append({'issue': issue, 'purchase_status': purchase['purchase_status'],
                               'reason': 'No official draw date or saved forecast date; excluded from dated totals.'})
            continue
        entry = {'issue': issue, 'draw_date': draw_date, 'date_source': 'official_draw' if actual else 'saved_forecast',
                 'purchase_status': 'unknown', 'tickets': None, 'spent_yuan': None, 'prize_yuan': None,
                 'feedback_updated_at': None, 'actual': actual, 'forecast': None}
        if purchase:
            entry.update({k: purchase[k] for k in ('purchase_status', 'tickets', 'spent_yuan', 'prize_yuan')})
            entry['feedback_updated_at'] = purchase['updated_at']
        if forecast_row:
            pick = forecast_row['predictions'][forecast_row['strategy_id']]
            entry['forecast'] = {'strategy_id': forecast_row['strategy_id'], 'red': pick['red'], 'blue': pick['blue'],
                                 'hits': hits(pick, actual) if actual else None}
        entry['ticket_hits'] = [hits(t, actual) for t in entry['tickets']] if actual and entry['tickets'] else None
        entry['needs_receipt_check'] = (entry['purchase_status'] == 'bought' and entry['prize_yuan'] == '0.00'
                                       and any(s['blue_hit'] for s in entry['ticket_hits'] or []))
        entry['net_yuan'] = (format(Decimal(entry['prize_yuan']) - Decimal(entry['spent_yuan']), '.2f')
                             if entry['purchase_status'] == 'bought' and entry['spent_yuan'] is not None
                             and entry['prize_yuan'] is not None else None)
        dated.append(entry)
    entries = sorted((p for p in dated if start.isoformat() <= p['draw_date'] <= end.isoformat()),
                     key=lambda p: (p['draw_date'], p['issue']))
    scored = [p['forecast']['hits'] for p in entries if p['forecast'] and p['forecast']['hits'] is not None]
    fresh = get_meta(con, 'last_refresh')
    latest = max(draws.values(), key=lambda d: d['date']) if draws else None
    return {
        'schema': 1, 'type': 'ssq_weekly_report', 'timezone': 'Asia/Shanghai', 'generated_at': stamp(),
        'week_start': start.isoformat(), 'week_end': end.isoformat(), 'week_complete': end < today,
        'date_basis': 'draw_date', 'last_refresh': fresh,
        'refresh_stale': not fresh or now() - datetime.fromisoformat(fresh['at']) > timedelta(hours=24),
        'latest_draw': {k: latest[k] for k in ('issue', 'date')} if latest else None,
        'entries': entries, 'financials': financial_summary(entries),
        'cumulative_financials': financial_summary([p for p in dated if p['draw_date'] <= end.isoformat()]),
        'forecast_summary': {'saved': sum(p['forecast'] is not None for p in entries), 'settled': len(scored),
                             'red_mean': sum(s['red_hits'] for s in scored) / len(scored) if scored else None,
                             'blue_hits': sum(s['blue_hit'] for s in scored)},
        'purchase_unknown_issues': [p['issue'] for p in entries if p['purchase_status'] == 'unknown'],
        'pending_draw_issues': [p['issue'] for p in entries if p['actual'] is None],
        'receipt_check_issues': [p['issue'] for p in entries if p['needs_receipt_check']],
        'unassigned_feedback': unassigned,
    }


def weekly_markdown(report):
    def money(value):
        return f'{value}元' if value is not None else '待补充'
    def selection(ticket):
        return ' '.join(f'{n:02}' for n in ticket['red']) + f" + 蓝{ticket['blue']:02}"
    def score(value):
        return f"红{value['red_hits']} / 蓝{value['blue_hit']}"
    f, cumulative = report['financials'], report['cumulative_financials']
    lines = [f"# 双色球购买与中奖周报：{report['week_start']} 至 {report['week_end']}", '',
             f"生成时间：{report['generated_at']}（北京时间）。按开奖日期归周，采用生成时最新的用户反馈。",
             '周期：完整自然周。' if report['week_complete'] else '周期：本周尚未结束，当前为阶段报告。', '',
             f"已确认购买 {f['bought_issues']} 期；用户报告中奖 {f['reported_winning_issues']} 期。",
             f"已报告支出：{money(f['known_spent_yuan'])}；已报告奖金：{money(f['known_prize_yuan'])}。",
             f"收支完整的 {f['complete_issues']} 期：支出 {money(f['complete_spent_yuan'])}，"
             f"奖金 {money(f['complete_prize_yuan'])}，净额 {money(f['net_yuan'])}。",
             '净额仅统计同一期支出与奖金均已确认的记录；未反馈不等于没买或没中。', '']
    if not f['bought_issues']:
        lines += ['本周暂无已确认购买记录，不能据此判断是否购买彩票。', '']
    lines += ['## 逐期明细', '', '| 期号 / 开奖日期 | 购买状态 | 实际号码与份数 | 花费 | 奖金 | 净额 | 实际票命中 |',
              '| --- | --- | --- | --- | --- | --- | --- |']
    for entry in report['entries']:
        status = {'bought': '已买', 'not_bought': '未买', 'unknown': '待确认'}[entry['purchase_status']]
        tickets = '<br>'.join(selection(t) + f" ×{t['copies']}" if t.get('copies') is not None
                             else selection(t) + '（份数待补充）' for t in entry['tickets'] or []) or '—'
        hit_text = '<br>'.join(score(s) for s in entry['ticket_hits']) if entry['ticket_hits'] is not None else '待开奖/补号码'
        values = [entry['issue'] + ' / ' + entry['draw_date'], status, tickets,
                  money(entry['spent_yuan']), money(entry['prize_yuan']), money(entry['net_yuan']), hit_text]
        lines.append('| ' + ' | '.join(values) + ' |')
    if not report['entries']:
        lines += ['', '此周期没有可归入的开奖、预测或反馈记录。']
    lines += ['', '## 待补充与核对', '']
    gaps = [('购买状态待确认', report['purchase_unknown_issues']), ('花费待补充', f['missing_spent_issues']),
            ('奖金待补充', f['missing_prize_issues']), ('实际号码待补充', f['missing_ticket_issues']),
            ('官方开奖结果待补充', report['pending_draw_issues']), ('奖金与命中情况需核对票据', report['receipt_check_issues']),
            ('开奖日期未确定，未计入周报或累计金额', [p['issue'] for p in report['unassigned_feedback']])]
    lines += [f"- {label}：{'、'.join(issues)}。" for label, issues in gaps if issues] or ['暂无待补充项。']
    forecast_info = report['forecast_summary']
    lines += ['', '## 参考号表现与累计收支', '',
              f"本周保存参考号 {forecast_info['saved']} 期，已有结果 {forecast_info['settled']} 期。"]
    if forecast_info['settled']:
        lines += [f"主预测平均命中红球 {forecast_info['red_mean']:.2f} 个，蓝球命中 {forecast_info['blue_hits']} 期。"]
    lines += ['预测命中与实际购票、奖金分别统计；历史分析尚未证明比机选更容易中奖。',
              f"按开奖日期累计至 {report['week_end']}：已确认购买 {cumulative['bought_issues']} 期，"
              f"已报告支出 {money(cumulative['known_spent_yuan'])}，已报告奖金 {money(cumulative['known_prize_yuan'])}；"
              f"收支完整的 {cumulative['complete_issues']} 期净额 {money(cumulative['net_yuan'])}。", '']
    latest = report['latest_draw']
    lines += [f"本地开奖数据截至 {latest['issue']} 期（{latest['date']}）。" if latest else '本地尚无官方开奖数据。']
    if report['refresh_stale']:
        lines += ['最近24小时内没有成功刷新官方数据；开奖核对可能不完整，金额仍按用户已报告值统计。']
    return '\n'.join(lines) + '\n'


def weekly_report_content(report):
    """Compare weekly ledger results independently of refresh and provenance metadata."""
    content = {k: v for k, v in report.items()
               if k not in ('generated_at', 'last_refresh', 'refresh_stale', 'latest_draw')}
    content['entries'] = []
    for entry in report['entries']:
        value = {k: v for k, v in entry.items() if k != 'feedback_updated_at'}
        if entry['actual'] is not None:
            value['actual'] = {k: entry['actual'][k] for k in ('issue', 'date', 'red', 'blue')}
        content['entries'].append(value)
    return content


def save_weekly_report(root, report):
    content = weekly_report_content(report)
    fingerprint = digest(content)
    data_status = {'checked_at': report['generated_at'],
                   **{k: report[k] for k in ('last_refresh', 'refresh_stale', 'latest_draw')}}
    folder = root / 'reports' / 'weekly'
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{report['week_start']}-{fingerprint}"
    json_path = folder / f'{stem}.json'
    if not json_path.exists():
        # Older filenames included refresh metadata. Reuse their snapshots without rewriting them.
        matches = []
        for candidate in folder.glob(f"{report['week_start']}-*.json"):
            saved = json.loads(candidate.read_text(encoding='utf-8'))
            if weekly_report_content(saved) == content:
                matches.append((saved['generated_at'], candidate))
        if matches:
            json_path = min(matches)[1]
    markdown_path = json_path.with_suffix('.md')
    existing = json_path.exists()
    if existing:
        report = json.loads(json_path.read_text(encoding='utf-8'))
    else:
        with json_path.open('x', encoding='utf-8') as output:
            output.write(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    if not markdown_path.exists():
        with markdown_path.open('x', encoding='utf-8') as output:
            output.write(weekly_markdown(report))
    return {'report': report, 'existing': existing, 'content_sha256': fingerprint, 'data_status': data_status,
            'artifacts': {'json': str(json_path.resolve()), 'markdown': str(markdown_path.resolve())}}


def change_strategy(con, request):
    action = request['action']
    if action=='register':
        strategy = {k:request[k] for k in ('id','kind','window')}
        if not re.fullmatch(r'[a-z0-9][a-z0-9-]{2,63}',strategy['id']) or strategy['id']=='random-v1':
            raise ValueError('Use a unique versioned strategy id.')
        if strategy['kind'] not in ('hot','cold','overdue') or type(strategy['window']) is not int or not 10<=strategy['window']<=365:
            raise ValueError('Unsupported strategy definition.')
        if not request.get('rationale') or not request.get('evaluation_plan'):
            raise ValueError('Register the rationale and future evaluation plan before testing.')
        strategy.update(tie_break='number_ascending',rationale=request['rationale'],evaluation_plan=request['evaluation_plan'])
        with con:
            con.execute('INSERT INTO strategies VALUES(?,?,?)',(strategy['id'],stamp(),dumps(strategy)))
        return strategy
    if action!='promote':
        raise ValueError('Action must be register or promote.')
    issue = valid_issue(request['effective_issue'])
    name = request['strategy_id']
    if not con.execute('SELECT 1 FROM strategies WHERE id=?',(name,)).fetchone():
        raise ValueError('Register a candidate before promotion.')
    if con.execute('SELECT 1 FROM forecasts WHERE issue>=?',(issue,)).fetchone() or con.execute('SELECT 1 FROM draws WHERE issue>=?',(issue,)).fetchone():
        raise ValueError('Promotion must start after every already issued forecast and published draw.')
    common = sum(name in f['scores'] and f['primary_strategy'] in f['scores'] for f in review(con)['results'])
    if common<60 and request.get('explicit_user_override') is not True:
        raise ValueError('Fewer than 60 common prospective results; keep the candidate on paper unless the user explicitly requests a rule change.')
    if not request.get('reason') or not request.get('evidence'):
        raise ValueError('Record the decision and evidence; no automatic promotion on a single win.')
    payload = dict(request,common_prospective_results=common,created_at=stamp())
    with con:
        con.execute('INSERT INTO promotions(effective_issue,created_at,payload) VALUES(?,?,?)',(issue,stamp(),dumps(payload)))
    return payload


def plan(from_date, count=4):
    result=[]; day=from_date
    while len(result)<count:
        if day.weekday() in (1,3,6):
            result.append({'draw_date':day.isoformat(),'reminder_date':(day-timedelta(days=1)).isoformat(),'reminder_time':'18:00','timezone':'Asia/Shanghai','status':'regular_schedule_only_verify_official_holidays'})
        day+=timedelta(days=1)
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir',type=Path,default=DEFAULT_ROOT)
    sub=parser.add_subparsers(dest='command',required=True)
    sub.add_parser('init'); sub.add_parser('refresh'); sub.add_parser('review')
    p=sub.add_parser('import-csv');p.add_argument('path');p.add_argument('--source-url',required=True)
    for name in ('forecast','feedback','strategy'):
        p=sub.add_parser(name);p.add_argument('--request',required=True)
    p=sub.add_parser('plan');p.add_argument('--from-date',default=now().date().isoformat());p.add_argument('--count',type=int,default=4)
    p=sub.add_parser('weekly-report',help='Report the previous completed Monday-Sunday week in Asia/Shanghai.')
    p.add_argument('--week-start',help='Monday in YYYY-MM-DD; defaults to the previous completed week.')
    p.add_argument('--save',action='store_true',help='Save versioned JSON and Markdown under the data directory.')
    args=parser.parse_args()
    if args.command=='plan':
        result=plan(date.fromisoformat(args.from_date),args.count)
    else:
        con=connect(args.data_dir)
        try:
            if args.command=='init':
                result={'data_dir':str(args.data_dir),'settings':get_meta(con,'settings')}
            elif args.command=='import-csv':
                official_url(args.source_url)
                with Path(args.path).open(encoding='utf-8-sig',newline='') as f:
                    rows=[{'issue':r['issue'],'date':r['date'],'red':[int(r[f'red{i}']) for i in range(1,7)],'blue':int(r['blue']),'source_url':args.source_url} for r in csv.DictReader(f)]
                result={'added':merge_draws(con,rows),'total':len(get_draws(con))}
            elif args.command=='refresh':
                result=refresh(con,args.data_dir)
            elif args.command=='forecast':
                result=forecast(con,read_request(args.request))
            elif args.command=='feedback':
                result=record_feedback(con,read_request(args.request))
            elif args.command=='strategy':
                result=change_strategy(con,read_request(args.request))
            elif args.command=='weekly-report':
                report=weekly_report(con,args.week_start)
                result=save_weekly_report(args.data_dir,report) if args.save else report
            else:
                result=review(con)
        finally:
            con.close()
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=='__main__':
    if hasattr(sys.stdout,'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
    try:
        main()
    except (ValueError,KeyError,sqlite3.Error,OSError) as e:
        print(json.dumps({'error':str(e),'action':'Keep previous records; resolve the missing or conflicting evidence before continuing.'},ensure_ascii=False),file=sys.stderr)
        sys.exit(1)
