"""Manual anchors and interval differences in an isolated, append-only review store.

No function in this module writes the formal ledger. Adjustments explain anchor
intervals; they are never added to the next anchor or exported as expenses.
"""
import json
import os
import re
import sqlite3
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from pathlib import Path
from .paths import check_path
from .review_editor import ReviewError, fingerprint, authorize
from .sync_core import FileLock, LedgerError

TZ = timezone(timedelta(hours=8))
KINDS = {'book': '帳面餘額', 'available': '可用餘額', 'unbilled': '未出帳卡款',
         'card_debt': '信用卡欠款', 'loan_principal': '貸款本金'}
DEBT = {'unbilled', 'card_debt', 'loan_principal'}
DEFAULT_POLICY = dict(small='50', warning='500', investigate='3000', ratio=None,
                      same_sign=None, cumulative=None)


def now():
    return datetime.now(TZ).isoformat(timespec='seconds')


def instant(value):
    if not isinstance(value, str) or len(value) > 40:
        raise ReviewError('invalid_cutoff')
    try:
        d = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if d.tzinfo is None:
            raise ValueError()
        return d.astimezone(TZ)
    except ValueError:
        raise ReviewError('invalid_cutoff')


def amount(value):
    if not isinstance(value, str) or not re.fullmatch(r'-?\d{1,14}(?:\.\d{1,2})?', value):
        raise ReviewError('invalid_amount')
    return Decimal(value)


def text(value):
    return None if value is None else format(value, 'f')


def policy(raw):
    if not isinstance(raw, dict) or set(raw) - set(DEFAULT_POLICY):
        raise ReviewError('invalid_policy')
    p = dict(DEFAULT_POLICY, **raw)
    if not 0 <= amount(p['small']) <= amount(p['warning']) <= amount(p['investigate']):
        raise ReviewError('invalid_policy')
    for key in ('ratio', 'cumulative'):
        if p[key] in ('', None):
            p[key] = None
        elif amount(p[key]) <= 0:
            raise ReviewError('invalid_policy')
    if p['same_sign'] in ('', None):
        p['same_sign'] = None
    elif type(p['same_sign']) is not int or not 2 <= p['same_sign'] <= 24:
        raise ReviewError('invalid_policy')
    return p


def severity(diff, p):
    if diff is None:
        return 'opening'
    a = abs(diff)
    return ('balanced' if a == 0 else 'small' if a <= amount(p['small']) else
            'warning' if a <= amount(p['warning']) else
            'investigate' if a <= amount(p['investigate']) else 'priority')


def account(raw):
    required = {'id', 'owner_id', 'account_id', 'currency', 'kind', 'label', 'group', 'level'}
    if not isinstance(raw, dict) or set(raw) != required:
        raise ReviewError('invalid_account')
    if any(not isinstance(raw[k], str) or not raw[k].strip() or len(raw[k]) > 160 for k in required):
        raise ReviewError('invalid_account')
    if raw['currency'] != 'TWD' or raw['kind'] not in KINDS or raw['level'] not in ('single', 'aggregate', 'child', 'reference'):
        raise ReviewError('invalid_account')
    return dict(raw, id=fingerprint([raw['owner_id'],raw['account_id'],raw['currency'],raw['kind']]))


def empty():
    return dict(version=0, accounts=[], versions=[], bindings=[], settlements=[], draft=[], policy=dict(DEFAULT_POLICY))


def dbpath(paths):
    return paths.data / 'reviews' / 'reconciliation.sqlite3'


def read(paths, db=None):
    if db is None:
        path = dbpath(paths)
        check_path(path, False)
        if path.is_symlink():
            raise ReviewError('review_storage_invalid')
        if not path.exists():
            return empty()
        conn = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)
        try:
            return read(paths, conn)
        finally:
            conn.close()
    schema=db.execute('PRAGMA user_version').fetchone()[0]
    if schema not in (1,2):
        raise ReviewError('reconciliation_version_unsupported')
    def one(table, default):
        row = db.execute('SELECT payload FROM ' + table + ' WHERE id=1').fetchone()
        return json.loads(row[0]) if row else default
    return dict(version=db.execute('SELECT version FROM reconciliation_meta').fetchone()[0],
                accounts=[json.loads(r[0]) for r in db.execute('SELECT payload FROM reconciliation_accounts ORDER BY id')],
                settlements=[json.loads(r[0]) for r in db.execute('SELECT payload FROM reconciliation_settlements ORDER BY seq')] if schema>=2 else [],
                bindings=[json.loads(r[0]) for r in db.execute('SELECT payload FROM reconciliation_bindings ORDER BY id')],
                versions=[json.loads(r[0]) for r in db.execute('SELECT payload FROM reconciliation_versions ORDER BY seq')],
                draft=one('reconciliation_draft', []), policy=one('reconciliation_policy', dict(DEFAULT_POLICY)))


def writable(paths):
    root = paths.data / 'reviews'
    check_path(root, True)
    if root.is_symlink():
        raise ReviewError('review_storage_invalid')
    root.mkdir(mode=0o700, exist_ok=True)
    path = dbpath(paths)
    check_path(path, False)
    if path.is_symlink():
        raise ReviewError('review_storage_invalid')
    new = not path.exists()
    if new:
        os.close(os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    db = sqlite3.connect(str(path), timeout=10)
    if new:
        sql = Path(__file__).resolve().parents[2] / 'migrations' / 'reconciliation_001.sql'
        db.executescript('BEGIN IMMEDIATE;\n' + sql.read_text() + '\nCOMMIT;')
    else:
        # A consistent backup precedes every mutation of review history.
        dest = paths.backups / ('reconciliation-' + datetime.now(TZ).strftime('%Y%m%dT%H%M%S%f') + '.sqlite3')
        os.close(os.open(str(dest), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        backup = sqlite3.connect(str(dest))
        try:
            db.backup(backup)
        finally:
            backup.close()
    if db.execute('PRAGMA user_version').fetchone()[0]==1:
        sql=Path(__file__).resolve().parents[2]/'migrations'/'reconciliation_002.sql'
        db.executescript('BEGIN IMMEDIATE;\n'+sql.read_text()+'\nCOMMIT;')
    return db


def active_versions(versions):
    last = {}
    for r in versions:
        last[r['confirmation_id']] = r
    return sorted((r for r in last.values() if not r.get('revoked')), key=lambda r: (r['cutoff'], r['confirmation_id']))


def interval(flows, start, end):
    """Left-open/right-closed posting interval; date-only boundary rows stay pending."""
    lo, hi = instant(start), instant(end)
    valid, pending = [], []
    for f in flows:
        if f.get('at'):
            t = instant(f['at'])
            if not lo < t <= hi:
                continue
        else:
            day = f.get('date')
            if not day or day < lo.date().isoformat() or day > hi.date().isoformat():
                continue
            if day in (lo.date().isoformat(), hi.date().isoformat()):
                pending.append(dict(f, reason='same_day_order_unknown'))
                continue
        if f.get('effective') is not True or f.get('ambiguous') or f.get('delta') is None:
            pending.append(f)
        else:
            valid.append(f)
    return sum((amount(f['delta']) for f in valid), Decimal(0)), valid, pending


def warnings(diff, estimate, previous, p):
    out = []
    if diff is None:
        return out
    if p['ratio'] and estimate and abs(diff / estimate) >= amount(p['ratio']):
        out.append('ratio')
    diffs = [amount(r['remaining']) for r in previous if r.get('remaining') is not None] + [diff]
    n = p['same_sign']
    if n and len(diffs) >= n and (all(x > 0 for x in diffs[-n:]) or all(x < 0 for x in diffs[-n:])):
        out.append('same_sign')
    small = [x for x in diffs[-3:] if abs(x) <= amount(p['small'])]
    if p['cumulative'] and len(small) == 3 and sum(abs(x) for x in small) >= amount(p['cumulative']):
        out.append('cumulative')
    return out


def project(a, versions, flows, cutoff, p):
    selected = [r for r in active_versions(versions) if r['account_key'] == a['id'] and instant(r['cutoff']) <= instant(cutoff)]
    rows, previous = [], None
    for r in selected:
        initial = r.get('initial_difference')
        if previous:
            delta, included, pending = interval(flows, previous['cutoff'], r['cutoff'])
            estimate = amount(previous['actual']) + delta
            remaining = amount(r['actual']) - estimate
        else:
            estimate, remaining, included, pending = None, None, [], []
        crossed = initial is not None and remaining is not None and amount(initial) * remaining < 0
        state = ('opening' if remaining is None else 'balanced' if remaining == 0 else
                 'closed' if r['action'] == 'close' and severity(remaining, p) == 'small' and not crossed and not pending else 'pending')
        rows.append(dict(r, recalculated_estimate=text(estimate), remaining=text(remaining),
                         difference_state=state, review_required=bool(crossed or pending), flows=included,
                         pending=pending, gap_days=(instant(r['cutoff']) - instant(previous['cutoff'])).days if previous else None,
                         warnings=warnings(remaining, estimate, rows, p)))
        previous = r
    delta, included, pending = interval(flows, previous['cutoff'], cutoff) if previous else (Decimal(0), [], flows)
    return dict(account=a, confirmed=previous['actual'] if previous else None,
                confirmed_at=previous['cutoff'] if previous else None,
                estimate=text(amount(previous['actual']) + delta) if previous else None,
                balance_state='missing' if not previous else 'estimated' if instant(cutoff)>instant(previous['cutoff']) else 'confirmed',
                source_status='partial' if flows else 'manual_only',
                history=rows, flows=included, pending=pending,
                last_transaction=max((f.get('at') or f.get('date') for f in flows if f.get('at') or f.get('date')), default=None))


def catalog(state, source):
    rows = {a['id']: a for a in source.get('accounts', [])}
    rows.update({a['id']: a for a in state['accounts']})
    return list(rows.values())


def model(state, source, cutoff=None, scope='all'):
    cutoff = cutoff or now()
    accounts = [a for a in catalog(state, source) if scope == 'all' or a['owner_id'] == scope]
    items = [project(a, state['versions'], source.get('flows', {}).get(a['id'], []), cutoff, state['policy']) for a in accounts]
    # Select a single level per group; book and available must never be added.
    aggregates = {(a['owner_id'], a['group'], a['currency']) for a in accounts if a['level'] == 'aggregate'}
    def total_eligible(a):
        return (a['kind'] in ('book', 'card_debt', 'loan_principal') and a['level'] != 'reference' and
                not (a['level'] == 'child' and (a['owner_id'], a['group'], a['currency']) in aggregates))
    eligible = [r for r in items if total_eligible(r['account'])]
    covered = [r for r in eligible if r['estimate'] is not None]
    def total(debt, key):
        rr = [r for r in covered if (r['account']['kind'] in DEBT) == debt]
        return text(sum((amount(r[key]) for r in rr), Decimal(0))) if rr else None
    cash, debt = total(False, 'estimate'), total(True, 'estimate')
    summary = dict(cash=cash, debt=debt, net=text(amount(cash)-amount(debt)) if cash is not None and debt is not None else None,
                   confirmed_cash=total(False, 'confirmed'), confirmed_debt=total(True, 'confirmed'),
                   covered=len(covered), missing=[r['account']['label'] for r in eligible if r['estimate'] is None],
                   last_confirmed_at=max((r['confirmed_at'] for r in covered), default=None),
                   pending_intervals=sum(h['difference_state']=='pending' for r in items for h in r['history']))
    for r in items:
        r['audit']=[v for v in state['versions'] if v['account_key']==r['account']['id']]
        r['bank_balance_conflicts']=[b for b in source.get('balances',[]) if b['account_key']==r['account']['id']
            and r['confirmed_at'] and b['date']==r['confirmed_at'][:10] and amount(b['amount'])!=amount(r['confirmed'])]
    return dict(items=items, summary=summary, cutoff=cutoff, version=state['version'], policy=state['policy'],
                draft=state['draft'] if scope=='all' else [], freshness=source.get('freshness', {}),
                source_coverage=source.get('coverage', {}) if scope=='all' else {},
                binding_candidates=source.get('binding_candidates',[]) if scope=='all' else [], formal_ledger_writes=0)


def token(state, source):
    return fingerprint([state, source.get('accounts', []), source.get('flows', {}), source.get('balances', [])])


def preview(state, source, rows):
    if not isinstance(rows, list) or len(rows) > 100:
        raise ReviewError('invalid_rows')
    accounts = {a['id']: a for a in catalog(state, source)}
    versions = state['versions']
    out, seen = [], set()
    for raw in rows:
        if not isinstance(raw, dict):
            raise ReviewError('invalid_rows')
        if raw.get('actual') in ('', None) and not raw.get('revoke'):
            continue
        key = raw.get('account_key')
        if key not in accounts or key in seen:
            raise ReviewError('invalid_account')
        seen.add(key)
        cutoff = instant(raw.get('cutoff')).isoformat(timespec='seconds')
        if instant(cutoff) > instant(now()) + timedelta(minutes=1):
            raise ReviewError('future_cutoff')
        a = accounts[key]
        actual = None if raw.get('revoke') else text(amount(raw.get('actual')))
        if a['kind'] in DEBT and actual is not None and amount(actual) < 0:
            raise ReviewError('negative_debt')
        revise = raw.get('revise')
        existing = next((r for r in active_versions(versions) if r['confirmation_id'] == revise and r['account_key'] == key), None)
        if (revise and not existing) or (raw.get('revoke') and not existing):
            raise ReviewError('revision_missing')
        if existing and existing['cutoff'] != cutoff:
            raise ReviewError('revision_cutoff_immutable')
        if any(r['account_key']==key and r['cutoff']==cutoff and r['confirmation_id']!=revise for r in active_versions(versions)):
            raise ReviewError('cutoff_already_confirmed')
        history = [r for r in versions if r['confirmation_id'] != revise]
        m = project(a, history, source.get('flows', {}).get(key, []), cutoff, state['policy'])
        estimate = m['estimate']
        diff = amount(actual)-amount(estimate) if actual is not None and estimate is not None else None
        sev = severity(diff, state['policy'])
        action = raw.get('action', 'hold')
        if action not in ('close', 'hold') or (action == 'close' and sev not in ('opening','balanced','small')):
            raise ReviewError('large_difference_requires_review')
        if action=='close' and m['pending']:
            raise ReviewError('ambiguous_difference_requires_review')
        note = raw.get('note', '')
        if not isinstance(note, str) or len(note) > 1000 or (revise and not note.strip()):
            raise ReviewError('note_required')
        out.append(dict(account_key=key, label=a['label'], cutoff=cutoff, actual=actual,
                        original_estimate=estimate, initial_difference=text(diff), severity=sev,
                        action=action, note=note, revise=revise, revoked=bool(raw.get('revoke')),
                        warnings=warnings(diff, amount(estimate) if estimate else None, m['history'], state['policy']),
                        pending_count=len(m['pending']), previous_cutoff=m['confirmed_at']))
    return dict(rows=out, token=token(state, source), count=len(out),
                adjustment_total=text(sum((amount(r['initial_difference']) for r in out if r['initial_difference'] is not None),Decimal(0))),
                pending_count=sum(bool(r['pending_count']) or (r['initial_difference'] not in (None,'0','0.00') and r['action']!='close') for r in out),
                formal_ledger_writes=0)


def handle(paths, method, raw=b''):
    from .reconciliation_sources import load
    if method == 'GET':
        return model(read(paths), load(paths))
    body = json.loads(raw)
    if not isinstance(body, dict):
        raise ReviewError('invalid_request')
    action = body.get('action')
    if action == 'preview':
        return preview(read(paths), load(paths), body.get('rows'))
    if action not in ('confirm', 'draft', 'account', 'policy', 'bind', 'bank_approve', 'bank_settlement'):
        raise ReviewError('invalid_action')
    request_id = body.get('request_id')
    if not isinstance(request_id,str) or not re.fullmatch(r'[a-zA-Z0-9_-]{16,80}',request_id):
        raise ReviewError('idempotency_key_required')
    with FileLock(paths.lock), FileLock(paths.state/'bank-history.lock'):
        db = writable(paths)
        try:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT request_hash,result FROM reconciliation_requests WHERE request_id=?',(request_id,)).fetchone()
            if old:
                if old[0] != fingerprint(body):
                    raise ReviewError('idempotency_conflict',409)
                return json.loads(old[1])
            state, source = read(paths,db), load(paths)
            confirmation_rows=None
            if action in ('bank_approve','bank_settlement'):
                from .bank_review import listing,approval_rows,save_settlement
                view=listing(paths,state,source)
                if body.get('token')!=view['token']:
                    raise ReviewError('reconciliation_conflict',409)
                if action=='bank_approve':
                    confirmation_rows=approval_rows(view,body)
                    for row in confirmation_rows:
                        old=next((r for r in active_versions(state['versions']) if r['account_key']==row['account_key'] and r['cutoff']==row['cutoff']),None)
                        if old:row['revise']=old['confirmation_id']
                else:confirmation_rows=save_settlement(db,view,body,state)
            elif action == 'confirm':
                if body.get('token') != token(state, source):
                    raise ReviewError('reconciliation_conflict',409)
                confirmation_rows=body.get('rows')
            if confirmation_rows is not None:
                p = preview(state, source, confirmation_rows)
                if not p['count']:
                    raise ReviewError('no_actual_values')
                for i,r in enumerate(p['rows']):
                    r = dict(r, confirmation_id=r['revise'] or request_id+'-'+str(i),
                             recorded_at=now(), actor='local-editor', source='manual_bank_review' if action=='bank_approve' else 'manual_settlement_balance' if action=='bank_settlement' else 'manual_actual',
                             version=state['version']+1)
                    db.execute('INSERT INTO reconciliation_versions(confirmation_id,payload) VALUES(?,?)',
                               (r['confirmation_id'],json.dumps(r,ensure_ascii=False)))
                # Explicitly persist source catalog entries used for confirmation.
                keys={r['account_key'] for r in p['rows']}
                for a in catalog(state, source):
                    if a['id'] in keys:
                        db.execute('INSERT OR IGNORE INTO reconciliation_accounts VALUES(?,?)',(a['id'],json.dumps(a,ensure_ascii=False)))
                if action=='confirm':db.execute('DELETE FROM reconciliation_draft')
            elif action!='bank_settlement':
                if body.get('version') != state['version']:
                    raise ReviewError('reconciliation_conflict',409)
                if action == 'draft':
                    rows = body.get('rows')
                    if not isinstance(rows,list) or len(rows)>100:
                        raise ReviewError('invalid_rows')
                    valid_keys={a['id'] for a in catalog(state,source)}
                    for row in rows:
                        if not isinstance(row,dict) or row.get('account_key') not in valid_keys:
                            raise ReviewError('invalid_rows')
                        instant(row.get('cutoff'))
                        if row.get('actual') not in ('',None):amount(row['actual'])
                        if not isinstance(row.get('note',''),str) or len(row.get('note',''))>1000:
                            raise ReviewError('invalid_rows')
                    db.execute('INSERT OR REPLACE INTO reconciliation_draft VALUES(1,?)',(json.dumps(rows,ensure_ascii=False),))
                elif action == 'bind':
                    target=next((a for a in catalog(state,source) if a['id']==body.get('account_key')),None)
                    candidate=next((r for r in source.get('binding_candidates',[]) if r['id']==body.get('binding_id')),None)
                    if not target or not candidate or candidate['product'] not in ('bank','card') or candidate['currency']!=target['currency'] or (candidate['product']=='card')!=(target['kind'] in DEBT):
                        raise ReviewError('invalid_binding')
                    if target['kind'] not in ('book','card_debt'):
                        raise ReviewError('invalid_binding')
                    binding=dict(candidate,owner_id=target['owner_id'],account_id=target['account_id'],account_key=target['id'],recorded_at=now())
                    db.execute('INSERT OR REPLACE INTO reconciliation_bindings VALUES(?,?)',(binding['id'],json.dumps(binding,ensure_ascii=False)))
                elif action == 'policy':
                    db.execute('INSERT OR REPLACE INTO reconciliation_policy VALUES(1,?)',(json.dumps(policy(body.get('policy'))),))
                else:
                    a=account(body.get('account'))
                    if a['owner_id'] not in source.get('owners',[]):
                        raise ReviewError('invalid_owner')
                    all_accounts=catalog(state,source)
                    if any(x['id']==a['id'] or (x['owner_id'],x['account_id'],x['currency'],x['kind'])==(a['owner_id'],a['account_id'],a['currency'],a['kind']) for x in all_accounts):
                        raise ReviewError('duplicate_account')
                    db.execute('INSERT INTO reconciliation_accounts VALUES(?,?)',(a['id'],json.dumps(a,ensure_ascii=False)))
            db.execute('UPDATE reconciliation_meta SET version=version+1')
            result=dict(version=state['version']+1, formal_ledger_writes=0, saved=True)
            db.execute('INSERT INTO reconciliation_requests VALUES(?,?,?)',(request_id,fingerprint(body),json.dumps(result)))
            db.commit()
            return result
        finally:
            db.close()


def response(paths, scope, method, authorization, raw=b''):
    try:
        if scope!='all':
            raise ReviewError('not_available_for_scope',404)
        authorize(paths,authorization)
        data=handle(paths,method,raw)
        if method=='GET':
            from .reconciliation_sources import owners
            data['owners']=owners(paths)
        return 200,data
    except ReviewError as e:
        return e.status,dict(error=e.code)
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, LedgerError):
        return 503,dict(error='reconciliation_unavailable')
