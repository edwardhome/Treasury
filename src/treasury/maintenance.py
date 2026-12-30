"""Explicit financial record maintenance. No broker/network operations."""
import json, sqlite3, uuid
from .finance import TABLES, record, entries, latest, summary
from .model import today, number
from .portfolio import build_report
from .sync_core import FileLock, LedgerError
from .storage import connect
from .review_editor import ReviewError, fingerprint, store

# key, label, type; optional values remain null, never inferred as zero.
SCHEMAS={
 'review_note':('待補充事項與核對備註',[('note_id','事項代號','id'),('label','事項名稱','text'),('detail','補充資料與核對結果','text'),('verified','此備註內容已確認','bool')]),
 'pledge_contract':('借款契約',[('contract_id','契約代號','id'),('label','契約名稱','text'),('principal','原始借款本金','number'),('start_date','起借日','date'),('maturity','到期日','date'),('interest_basis','計息天數','basis'),('call_ratio','追繳門檻（1.3 表示 130%）','number'),('collateral_factor','擔保品計價比例（1 表示 100%）','number'),('include_interest','維持率分母包含應付利息','nullable_bool'),('verified','契約條件已核實','bool'),('history_complete','歷次利率及還款已補齊','bool')]),
 'collateral':('質押擔保品',[('collateral_id','擔保品代號','id'),('contract_id','借款契約','contract'),('account_id','保管帳戶','account'),('lot_id','持股批次','lot'),('quantity','質押股數','number'),('custodian','質押保管機構','text')]),
 'rate':('利率歷史',[('contract_id','借款契約','contract'),('annual_rate','年利率（0.04 表示 4%）','number'),('verified','利率已核實','bool')]),
 'loan_payment':('借款還款紀錄',[('contract_id','借款契約','contract'),('principal','已還本金','number'),('interest','已付利息','number'),('fees','相關費用','number')]),
 'receivable':('私人應收款（借給他人）',[('claim_id','債權代號','id'),('borrower','借款人代稱','text'),('original_principal','原始本金','number'),('start_date','借出日','date'),('due_date','到期日','date'),('annual_rate','約定年利率（0.04 表示 4%）','number'),('interest_receivable','應收未收利息','number'),('impairment','減損比例（0.2 表示 20%）','number'),('funding_source','關聯資金來源','text'),('linked_lot','已登錄資產批次（防止重計）','lot'),('verified','本金及估值已核實','bool'),('history_complete','歷史還款已補齊','bool')]),
 'receivable_payment':('債權收款紀錄',[('claim_id','私人債權','claim'),('principal','已收回本金','number'),('interest','已收到利息','number'),('fees','相關費用','number'),('cash_event_id','已記帳利息事件（防止重計）','cash_event')]),
 'settings':('完整性確認',[('assets_complete','全部資產範圍已確認','bool'),('liabilities_complete','全部負債範圍已確認','bool'),('funding_cost_complete','本年度資金成本紀錄已補齊','bool'),('dca_history_complete','定期定額全歷史及股息已核對','bool')])
}
from .liability_editor import SCHEMA as LIABILITY_SCHEMA
SCHEMAS['liability']=LIABILITY_SCHEMA
IDENTITIES={'pledge_contract':'contract_id','collateral':'collateral_id','receivable':'claim_id'}

def notes(paths):
    db=store(paths)
    try:
        db.execute('CREATE TABLE IF NOT EXISTS maintenance_notes(record_id TEXT PRIMARY KEY,payload TEXT NOT NULL)');db.commit()
        return [json.loads(r[0]) for r in db.execute('SELECT payload FROM maintenance_notes ORDER BY rowid')]
    finally:db.close()

def combined_version(db,paths):return fingerprint([version(db),notes(paths)])

def version(db):
    return fingerprint({t:[tuple(r) for r in db.execute('SELECT * FROM '+t+' ORDER BY rowid')] for t in list(TABLES.values())+['holding_states','asset_events','lots','allocations']+(['fin_meta'] if db.execute("SELECT 1 FROM sqlite_master WHERE name='fin_meta'").fetchone() else [])})

def model(db,paths):
    rows=notes(paths)
    for kind,table in TABLES.items():
        allrows=entries(db,table,'9999-12-31','all')
        for r in allrows:rows.append(dict(r,kind=kind))
    from .liability_editor import records
    from .fin_core import facts,exists
    from .liabilities import CATEGORIES
    history=[dict(r,effective_date=r['date'],maintenance_note=r.get('maintenance_note','')) for r in facts(db) if r['kind'] in ('debt_profile','debt_balance','debt_close','card_balance') and r.get('maintenance_note')] if exists(db) else []
    rows+=records(db)
    options={
     'party':[dict(value=r['party_id'],label=r['name']) for r in db.execute('SELECT * FROM parties')],
     'liability_category':[dict(value=k,label=v) for k,v in CATEGORIES],
     'account':[dict(value=r['account_id'],label=r['alias']) for r in db.execute('SELECT * FROM accounts')],
     'lot':[dict(value=r['lot_id'],label=r['name']+' · '+r['lot_id']) for r in db.execute('SELECT l.lot_id,i.name FROM lots l JOIN instruments i USING(instrument_id)')],
     'contract':[dict(value=r['contract_id'],label=r.get('label') or r['contract_id']) for r in latest([r for r in rows if r['kind']=='pledge_contract'],'contract_id')],
     'claim':[dict(value=r['claim_id'],label=r['borrower']) for r in latest([r for r in rows if r['kind']=='receivable'],'claim_id')],
     'cash_event':[dict(value=r['event_id'],label=r['effective_date']+' · '+r['amount']+' · '+r['event_id']) for r in db.execute("SELECT event_id,effective_date,amount FROM asset_events WHERE kind='interest'")]}
    return dict(schemas=SCHEMAS,records=rows,liability_history=history,options=options,version=combined_version(db,paths),today=today())

def normalize(db,body,paths):
    if not isinstance(body,dict) or set(body)!={'version','kind','base_id','values','effective_date','note','request_id'}:raise ReviewError('invalid_request')
    kind=body['kind']
    if kind not in SCHEMAS:raise ReviewError('invalid_fields')
    if not isinstance(body['request_id'],str) or len(body['request_id'])!=32:
        raise ReviewError('invalid_request')
    try:uuid.UUID(body['request_id'])
    except ValueError:raise ReviewError('invalid_request')
    if not isinstance(body['note'],str) or not 1<=len(body['note'].strip())<=1000:raise ReviewError('note_required',field='note')
    fields=SCHEMAS[kind][1];values=body['values']
    if not isinstance(values,dict) or set(values)!={f[0] for f in fields}:raise ReviewError('invalid_fields')
    if kind=='liability':
        for key,label,typ in fields:
            v=values[key]
            if typ=='bool' and type(v) is not bool:raise ReviewError('invalid_field',field=key)
            if typ!='bool' and v is not None and (not isinstance(v,str) or len(v)>200):raise ReviewError('invalid_field',field=key)
        return dict(kind=kind,body=body)
    base={}
    if body['base_id']:
        if kind in ('loan_payment','receivable_payment'):raise ReviewError('payment_append_only')
        row=next((dict(payload=json.dumps(n),scope='all') for n in notes(paths) if n['record_id']==body['base_id']),None) if kind=='review_note' else db.execute('SELECT * FROM '+TABLES[kind]+' WHERE record_id=?',(body['base_id'],)).fetchone()
        if not row or row['scope']!='all':raise ReviewError('source_missing',409)
        base=json.loads(row['payload'])
        if kind in IDENTITIES and values[IDENTITIES[kind]]!=base[IDENTITIES[kind]]:raise ReviewError('identity_immutable')
    for key,label,typ in fields:
        v=values[key]
        if typ in ('bool','nullable_bool'):
            if type(v) is not bool and not (typ=='nullable_bool' and v is None):raise ReviewError('invalid_field',field=key)
        elif typ=='basis':
            if v not in (None,360,365):raise ReviewError('invalid_field',field=key)
        elif v is not None and (not isinstance(v,str) or len(v)>200):raise ReviewError('invalid_field',field=key)
        base[key]=v
    for key in ('label','borrower'):
        if key in base and not base[key]:raise ReviewError('field_required',field=key)
    for key in ('quantity','annual_rate'):
        if kind in ('collateral','rate') and base.get(key) is None:raise ReviewError('field_required',field=key)
    base.update(kind=kind,record_id='web-'+body['request_id'],effective_date=body['effective_date'],scope='all',maintenance_note=body['note'].strip())
    return base

def trial(db,r):
    clone=sqlite3.connect(':memory:');clone.row_factory=sqlite3.Row;db.backup(clone)
    try:
        with clone:record(clone,r,True)
        # Check every dated principal version against already recorded repayments.
        for ck,pk,identity,amount in [('pledge_contracts','loan_payments','contract_id','principal'),('receivables','receivable_payments','claim_id','original_principal')]:
            payments=entries(clone,pk,'9999-12-31')
            for c in entries(clone,ck,'9999-12-31'):
                if c.get(amount) is not None and sum((number(p['principal']) for p in payments if p[identity]==c[identity]),number('0'))>number(c[amount]):raise LedgerError('repayment_exceeds_principal')
        return summary(clone,build_report(clone,scope='all'))
    finally:clone.close()

def handle(paths,method,raw):
    if method=='GET':
        db=connect(paths.db,readonly=True)
        try:return model(db,paths)
        finally:db.close()
    try:body=json.loads(raw)
    except (ValueError,UnicodeError):raise ReviewError('invalid_json')
    with FileLock(paths.lock):
        db=connect(paths.db,readonly=method=='POST')
        try:
            if not isinstance(body,dict) or body.get('version')!=combined_version(db,paths):raise ReviewError('review_conflict',409)
            r=normalize(db,body,paths)
            if r['kind']=='liability':
                from .liability_editor import events,trial as liability_trial,post as liability_post
                items=events(db,body);after=liability_trial(db,items)
                if method=='POST':return dict(preview=True,liability=True,record=body['values'],after_items=after,ledger_writes=0)
                if method!='PUT':raise ReviewError('method_not_allowed',405)
                from .sync_core import backup_database
                destination=paths.backups/('before-web-liability-'+body['request_id']+'.sqlite3')
                if destination.exists():raise ReviewError('review_conflict',409)
                backup_database(db,destination)
                result=liability_post(db,items);published=True
                try:
                    from .v04_cli import publish_current
                    publish_current(db,paths)
                except Exception:published=False
                return dict(saved=True,published=published,result=result,book_writes=len(items),cash_writes=0,position_writes=0,version=version(db))
            if r['kind']=='review_note':
                if not r.get('note_id') or not r.get('detail'):raise ReviewError('field_required',field='detail')
                if method=='POST':return dict(preview=True,note_only=True,record=r,ledger_writes=0)
                nd=store(paths)
                try:
                    with nd:nd.execute('INSERT INTO maintenance_notes VALUES(?,?)',(r['record_id'],json.dumps(r,ensure_ascii=False)))
                finally:nd.close()
                return dict(saved=True,note_only=True,book_writes=0)
            after=trial(db,r)
            if method=='POST':return dict(preview=True,record=r,after=after,ledger_writes=0)
            if method!='PUT':raise ReviewError('method_not_allowed',405)
            destination=paths.backups/('before-web-maintenance-'+body['request_id']+'.sqlite3')
            if destination.exists():raise ReviewError('review_conflict',409)
            backup=sqlite3.connect(str(destination))
            try:db.backup(backup)
            finally:backup.close()
            destination.chmod(0o600)
            with db:result=record(db,r,True)
            published=True
            try:
                from .v04_cli import publish_current
                publish_current(db,paths)
            except Exception:published=False
            return dict(saved=True,published=published,result=result,book_writes=0,version=version(db))
        finally:db.close()
