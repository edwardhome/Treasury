"""Authenticated email review drafts. Ledger is opened read-only; never books trades."""
import hashlib
import hmac
import json
import os
import re
import sqlite3
from datetime import date
from decimal import Decimal, InvalidOperation
from .paths import check_path
from .sync_core import LedgerError, now
from .storage import connect

FIELDS = ('date','symbol','side','strategy','quantity','price','amount','fee','tax','net_cashflow')
STATUSES = ('draft','reviewed','excluded')

class ReviewError(Exception):
    def __init__(self, code, status=400, field=None):
        self.code, self.status, self.field = code, status, field

def fingerprint(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False).encode()).hexdigest()

def authorize(paths, value):
    key = paths.config/'editor.key'
    try:
        check_path(key,False)
        if key.is_symlink():raise ValueError()
        expected=key.read_text().strip()
        if len(expected)<32:raise ValueError()
    except (OSError,ValueError,LedgerError):raise ReviewError('editor_not_configured',503)
    if not isinstance(value,str) or not hmac.compare_digest(value.encode(),('Bearer '+expected).encode()):
        raise ReviewError('editor_key_required',401)

def store(paths):
    root=paths.data/'reviews'
    check_path(root,True)
    if not root.is_dir() or root.is_symlink():raise ReviewError('editor_not_configured',503)
    path=root/'reviews.sqlite3'
    for file in root.iterdir():
        check_path(file)
        if file.is_symlink():raise ReviewError('review_storage_invalid',503)
    # O_EXCL ensures owner-only mode even outside a service with private umask.
    if not path.exists():
        try:os.close(os.open(str(path),os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600))
        except FileExistsError:pass
    db=sqlite3.connect(str(path),timeout=5);db.row_factory=sqlite3.Row
    db.execute('CREATE TABLE IF NOT EXISTS review_history (revision INTEGER PRIMARY KEY, transaction_id TEXT NOT NULL, source_version TEXT NOT NULL, status TEXT NOT NULL, values_json TEXT NOT NULL, note TEXT NOT NULL, created_at TEXT NOT NULL)')
    db.execute('CREATE INDEX IF NOT EXISTS review_transaction ON review_history(transaction_id,revision)')
    db.commit()
    return db

def source_rows(paths):
    check_path(paths.db,False)
    if paths.db.is_symlink():raise ReviewError('review_storage_invalid',503)
    db=connect(paths.db,readonly=True)
    try:
        from .source_policy import email_history
        from .model import today
        history=email_history(db,today())
        return [dict(r,reference_only=r['transaction_id'] in history) for r in db.execute("SELECT transaction_id,payload,status,event_id FROM email_transactions WHERE status!='superseded'")]
    finally:db.close()

def view(row, history):
    source=json.loads(row['payload']);original={k:source.get(k) for k in FIELDS}
    version=fingerprint([row['payload'],row['status'],row['event_id']])
    latest=history[-1] if history else None
    stale=bool(latest and latest['source_version']!=version)
    return dict(id=row['transaction_id'],source_version=version,revision=latest['revision'] if latest else 0,
                original=original,values=json.loads(latest['values_json']) if latest else original,
                status='source_changed' if stale else latest['status'] if latest else 'pending',
                note=latest['note'] if latest else '',source_changed=stale,booked=bool(row['event_id']),
                formal=bool(source.get('formal')),reasons=source.get('reasons',[]),
                reference_only=bool(row.get('reference_only')),approval_required=not row.get('reference_only',False) and not row['event_id'] and (stale or not latest or latest['status']=='draft'),
                history=[dict(revision=r['revision'],status=r['status'],values=json.loads(r['values_json']),note=r['note'],at=r['created_at']) for r in reversed(history)])

def listing(paths):
    rows=source_rows(paths);db=store(paths)
    try:
        histories={}
        for r in db.execute('SELECT * FROM review_history ORDER BY revision'):
            histories.setdefault(r['transaction_id'],[]).append(r)
        items=[view(r,histories.get(r['transaction_id'],[])) for r in rows]
        items.sort(key=lambda r:(r['values'].get('date') or '',r['id']),reverse=True)
        return dict(items=items,book_writes=0,approval_required=sum(r['approval_required'] for r in items),historical_count=sum(r['reference_only'] for r in items))
    finally:db.close()

def validate(body):
    if not isinstance(body,dict) or set(body)!={'id','source_version','revision','values','note','status'}:raise ReviewError('invalid_request')
    if not isinstance(body['id'],str) or not re.fullmatch(r'[a-f0-9]{64}',body['id']):raise ReviewError('invalid_request')
    if type(body['revision']) is not int or body['revision']<0:raise ReviewError('invalid_request')
    if not isinstance(body['source_version'],str) or not re.fullmatch(r'[a-f0-9]{64}',body['source_version']):raise ReviewError('invalid_request')
    if body['status'] not in STATUSES:raise ReviewError('invalid_status',400,'status')
    if not isinstance(body['note'],str) or not 1<=len(body['note'].strip())<=1000:raise ReviewError('note_required',field='note')
    values=body['values']
    if not isinstance(values,dict) or set(values)!=set(FIELDS):raise ReviewError('invalid_fields')
    out={}
    for k,v in values.items():
        if v is not None and not isinstance(v,str):raise ReviewError('invalid_field',field=k)
        if v is not None:v=v.strip()
        if not v:
            if body['status']=='reviewed':raise ReviewError('field_required',field=k)
            out[k]=None;continue
        if k=='date':
            try:
                if not re.fullmatch(r'\d{4}-\d{2}-\d{2}',v):raise ValueError()
                date.fromisoformat(v)
            except ValueError:raise ReviewError('invalid_date',field=k)
        elif k=='symbol':
            if not re.fullmatch(r'[A-Za-z0-9.-]{1,20}',v):raise ReviewError('invalid_symbol',field=k)
        elif k in ('side','strategy'):
            if v not in (('BUY','SELL') if k=='side' else ('DCA','MANUAL','UNKNOWN')):raise ReviewError('invalid_field',field=k)
        else:
            if not re.fullmatch(r'-?\d{1,16}(\.\d{1,8})?',v):raise ReviewError('invalid_decimal',field=k)
            n=Decimal(v)
            if k!='net_cashflow' and n<0:raise ReviewError('negative_value',field=k)
            if k in ('quantity','price') and n<=0:raise ReviewError('positive_value_required',field=k)
            v=format(n,'f')
        out[k]=v
    if body['status']=='reviewed':
        if out['strategy']=='UNKNOWN':raise ReviewError('classification_required',field='strategy')
        expected=(Decimal(out['amount'])*(-1 if out['side']=='BUY' else 1))-Decimal(out['fee'])-Decimal(out['tax'])
        if Decimal(out['net_cashflow'])!=expected:raise ReviewError('cashflow_mismatch',field='net_cashflow')
        if abs(Decimal(out['quantity'])*Decimal(out['price'])-Decimal(out['amount']))>=1:raise ReviewError('amount_mismatch',field='amount')
    return out

def save(paths,body):
    values=validate(body)
    db=store(paths)
    try:
        db.execute('BEGIN IMMEDIATE')
        row=next((r for r in source_rows(paths) if r['transaction_id']==body['id']),None)
        if not row:raise ReviewError('source_missing',409)
        history=list(db.execute('SELECT * FROM review_history WHERE transaction_id=? ORDER BY revision',(body['id'],)))
        current=view(row,history)
        if current['booked']:raise ReviewError('booked_read_only',409)
        if current['revision']!=body['revision'] or current['source_version']!=body['source_version']:raise ReviewError('review_conflict',409)
        db.execute('INSERT INTO review_history(transaction_id,source_version,status,values_json,note,created_at) VALUES(?,?,?,?,?,?)',(body['id'],body['source_version'],body['status'],json.dumps(values,ensure_ascii=False),body['note'].strip(),now()))
        history=list(db.execute('SELECT * FROM review_history WHERE transaction_id=? ORDER BY revision',(body['id'],)))
        db.commit()
        return dict(item=view(row,history),book_writes=0)
    finally:db.close()

def response(paths,scope,method,authorization,raw=b'',maintenance=False):
    try:
        if scope!='all':raise ReviewError('not_available_for_scope',404)
        authorize(paths,authorization)
        if maintenance:
            from .maintenance import handle
            data=handle(paths,method,raw)
        elif method=='GET':data=listing(paths)
        elif method=='PUT':
            try:body=json.loads(raw)
            except (ValueError,UnicodeError):raise ReviewError('invalid_json')
            data=save(paths,body)
        else:raise ReviewError('method_not_allowed',405)
        return 200,data
    except ReviewError as e:return e.status,dict(error=e.code,field=e.field)
    except LedgerError as e:return 400,dict(error=e.category)
    except (OSError,sqlite3.Error,ValueError,TypeError,KeyError,InvalidOperation):return 503,dict(error='review_unavailable')
