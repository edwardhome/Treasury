"""Standard CSV import. No native broker file format is inferred."""
import csv
import hashlib
from datetime import date, datetime, timezone, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

COLUMNS = ['event_id','kind','day','symbol','shares','price','side','order_no',
           'filled_no','total_cost','amount','transfer_id','fee','tax','net',
           'settlement_day','cutoff']
KINDS = {'opening','fill','dividend','transfer_in','transfer_out','adjustment','split'}
FILL_FIELDS = ['day','symbol','side','order_no','filled_no','shares','price','fee','tax','net','settlement_day']
EVENT_FIELDS = ['event_id','day','symbol','kind','shares','total_cost','amount','transfer_id','cutoff']

class ImportBlocked(ValueError):
    pass

def _decimal(value, optional=True, nonnegative=False):
    if value in ('', None):
        if optional:
            return None
        raise ValueError('missing_decimal')
    try:
        d = Decimal(value)
    except InvalidOperation:
        raise ValueError('invalid_decimal')
    if not d.is_finite() or (nonnegative and d < 0):
        raise ValueError('invalid_decimal')
    return format(d.normalize(), 'f')

def _day(value, optional=False, allow_future=False):
    if not value and optional:
        return None
    parsed = date.fromisoformat(value)
    if not allow_future and parsed > datetime.now(timezone(timedelta(hours=8))).date():
        raise ValueError('future_date')
    return parsed.isoformat()

def _normalise(row):
    kind = row.get('kind','').strip()
    if kind not in KINDS:
        raise ValueError('unsupported_kind')
    result = {k: (row.get(k) or '').strip() for k in COLUMNS}
    if not result['symbol'] or not result['symbol'].isascii() or not result['symbol'].isalnum():
        raise ValueError('invalid_symbol')
    result['day'] = _day(result['day'])
    result['settlement_day'] = _day(result['settlement_day'], optional=True, allow_future=True)
    shares = Decimal(result['shares'] or '0')
    if not shares.is_finite() or shares != int(shares):
        raise ValueError('invalid_shares')
    result['shares'] = int(shares)
    if kind != 'adjustment' and result['shares'] < 0:
        raise ValueError('negative_shares')
    if kind in {'fill','transfer_in','transfer_out','split'} and result['shares'] <= 0:
        raise ValueError('zero_shares')
    if kind == 'dividend' and result['shares'] != 0:
        raise ValueError('dividend_must_not_add_shares')
    for k in ('price','total_cost','fee','tax'):
        result[k] = _decimal(result[k], nonnegative=True)
    for k in ('amount','net'):
        result[k] = _decimal(result[k])
    result['cutoff'] = result['cutoff'] or 'end_of_day'
    if result['cutoff'] != 'end_of_day':
        raise ValueError('unsupported_cutoff')
    if kind == 'fill':
        if not result['order_no'] or not result['filled_no']:
            raise ValueError('missing_stable_fill_id_manual_review')
        if result['side'] not in ('B','S') or result['price'] is None or Decimal(result['price']) <= 0:
            raise ValueError('invalid_fill')
    elif not result['event_id']:
        raise ValueError('missing_stable_event_id_manual_review')
    if kind in ('transfer_in','transfer_out'):
        if not result['transfer_id'] or result['total_cost'] is None:
            raise ValueError('transfer_requires_id_and_exact_cost')
        if result['amount'] not in (None,'0'):
            raise ValueError('internal_transfer_has_no_external_cashflow')
    if kind == 'dividend' and result['amount'] is None:
        raise ValueError('dividend_amount_missing')
    return result

def _key(row):
    if row['kind'] == 'fill':
        return ('fill',) + tuple(row[k] for k in ('day','symbol','side','order_no','filled_no'))
    return ('event',row['event_id'])

def _equal(old, new):
    fields = FILL_FIELDS if new['kind'] == 'fill' else EVENT_FIELDS
    for field in fields:
        a,b = old[field],new[field]
        if field in ('price','total_cost','amount','fee','tax','net'):
            a = _decimal(a)
        if a != b:
            return False
    return True

def transfer_groups(events):
    """Whole groups pair only when both sides, symbol, quantities and costs agree."""
    groups = {}
    for event in events:
        if event['kind'] in ('transfer_in','transfer_out'):
            groups.setdefault(event['transfer_id'], []).append(dict(event))
    result = {}
    for transfer_id, rows in groups.items():
        ins = [r for r in rows if r['kind'] == 'transfer_in']
        outs = [r for r in rows if r['kind'] == 'transfer_out']
        qty_in,qty_out = sum(r['shares'] for r in ins),sum(r['shares'] for r in outs)
        cost_in = sum((Decimal(r['total_cost'] or '0') for r in ins), Decimal(0))
        cost_out = sum((Decimal(r['total_cost'] or '0') for r in outs), Decimal(0))
        accounts_disjoint = not ({r['account_id'] for r in ins} & {r['account_id'] for r in outs})
        paired = bool(ins and outs and accounts_disjoint and len({r['symbol'] for r in rows}) == 1
                      and qty_in == qty_out and cost_in == cost_out
                      and all(r['total_cost'] is not None for r in rows))
        result[transfer_id] = {'status':'paired' if paired else 'in_transit',
                              'shares_in':qty_in,'shares_out':qty_out,
                              'cost_in':format(cost_in,'f'),'cost_out':format(cost_out,'f'),
                              'symbol': rows[0]['symbol'], 'rows':rows}
    return result

def _preview(db, account_id, path):
    if db.execute('SELECT 1 FROM accounts WHERE account_id=?',(account_id,)).fetchone() is None:
        raise ImportBlocked('unknown_account')
    raw = Path(path).read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    import io
    reader = csv.DictReader(io.StringIO(raw.decode('utf-8-sig'), newline=''))
    if reader.fieldnames is None or not {'kind','day','symbol','shares'}.issubset(reader.fieldnames):
        raise ImportBlocked('invalid_header')
    if len(set(reader.fieldnames)) != len(reader.fieldnames) or set(reader.fieldnames) - set(COLUMNS):
        raise ImportBlocked('unknown_or_duplicate_columns')
    summary = {'source_hash':digest,'new':0,'duplicate':0,'conflict':0,'unpaired':0,
               'invalid':0,'rows':[], 'committed':False}
    seen = {}
    additions = []
    for number, rawrow in enumerate(reader, 2):
        try:
            if None in rawrow:
                raise ValueError('too_many_columns')
            row = _normalise(rawrow)
            row.update(account_id=account_id,source='standard_csv',source_hash=digest,source_row=number)
            key = _key(row)
            if key in seen:
                old = seen[key]
            elif row['kind'] == 'fill':
                old = db.execute('SELECT * FROM fills WHERE account_id=? AND day=? AND symbol=? AND side=? AND order_no=? AND filled_no=?',
                                 (account_id,)+key[1:]).fetchone()
            else:
                old = db.execute('SELECT * FROM ledger_events WHERE account_id=? AND event_id=?',(account_id,row['event_id'])).fetchone()
            status = 'new' if old is None else ('duplicate' if _equal(old,row) else 'conflict')
            # Different event IDs cannot silently stack two opening baselines at the same cutoff.
            if status == 'new' and row['kind'] == 'opening':
                other = db.execute("SELECT 1 FROM ledger_events WHERE account_id=? AND symbol=? AND day=? AND kind='opening'",(account_id,row['symbol'],row['day'])).fetchone()
                if other or any(r['kind']=='opening' and r['symbol']==row['symbol'] and r['day']==row['day'] for r in additions):
                    status = 'conflict'
            seen[key] = row
            summary[status] += 1
            summary['rows'].append({'row':number,'status':status,'kind':row['kind'],'symbol':row['symbol'],'day':row['day']})
            if status == 'new':
                additions.append(row)
        except (ValueError, InvalidOperation, KeyError, TypeError):
            summary['invalid'] += 1
            # Raw source values and exception text are intentionally excluded.
            summary['rows'].append({'row':number,'status':'invalid','error_class':'invalid_or_missing_identity'})
    existing = [dict(r) for r in db.execute('SELECT * FROM ledger_events')]
    groups = transfer_groups(existing + [r for r in additions if r['kind'] != 'fill'])
    summary['unpaired'] = sum(1 for row in additions if row['kind'] in ('transfer_in','transfer_out') and groups[row['transfer_id']]['status'] != 'paired')
    summary['ready'] = not (summary['invalid'] or summary['conflict'])
    return summary,additions

def preview_import(db, account_id, path):
    return _preview(db, account_id, path)[0]

def import_csv(db, account_id, path, commit=False):
    if not commit:
        return preview_import(db,account_id,path)
    # Re-read under the write transaction, so stale preview results cannot race a writer.
    db.execute('BEGIN IMMEDIATE')
    try:
        summary, additions = _preview(db,account_id,path)
        if not summary['ready']:
            raise ImportBlocked('batch_contains_conflict_or_invalid_rows')
        for row in additions:
            if row['kind'] == 'fill':
                fields = ['account_id'] + FILL_FIELDS + ['source','source_hash','source_row']
                db.execute('INSERT INTO fills ('+','.join(fields)+') VALUES ('+','.join('?' for _ in fields)+')',tuple(row[f] for f in fields))
            else:
                fields = ['account_id'] + EVENT_FIELDS + ['source','source_hash','source_row']
                db.execute('INSERT INTO ledger_events ('+','.join(fields)+') VALUES ('+','.join('?' for _ in fields)+')',tuple(row[f] for f in fields))
        db.commit()
        summary['committed'] = True
        return summary
    except BaseException:
        db.rollback()
        raise
