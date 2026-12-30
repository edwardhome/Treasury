"""Private archival trades, separate from position events. No automatic historical booking."""
import hashlib,json,os,sqlite3
from pathlib import Path
from datetime import date,timedelta
from decimal import Decimal
from .model import number,text,ZERO,positions,today
from .paths import check_path
from .sync_core import LedgerError,now

SCHEMA='''
CREATE TABLE IF NOT EXISTS history_accounts(account_id TEXT PRIMARY KEY,identity_hash TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS history_trades(trade_id TEXT PRIMARY KEY,account_id TEXT NOT NULL,day TEXT NOT NULL,symbol TEXT NOT NULL,payload TEXT NOT NULL,recorded_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS history_variants(trade_id TEXT NOT NULL,sha256 TEXT NOT NULL,payload TEXT NOT NULL,recorded_at TEXT NOT NULL,PRIMARY KEY(trade_id,sha256));
CREATE TABLE IF NOT EXISTS history_windows(account_id TEXT NOT NULL,start_day TEXT NOT NULL,end_day TEXT NOT NULL,status TEXT NOT NULL,row_count INTEGER NOT NULL,error TEXT,checked_at TEXT NOT NULL,PRIMARY KEY(account_id,start_day,end_day));
CREATE TABLE IF NOT EXISTS history_runs(account_id TEXT PRIMARY KEY,start_day TEXT NOT NULL,end_day TEXT NOT NULL,status TEXT NOT NULL,updated_at TEXT NOT NULL);
PRAGMA user_version=1;
'''
def encode(x):return json.dumps(x,sort_keys=True,ensure_ascii=False,separators=(',',':'))
def digest(x):return hashlib.sha256(encode(x).encode()).hexdigest()
def identity(account,r):return digest([account,r['day'],r['order_no'],r['filled_no']])

def connect_history(data,create=False):
    root=Path(data)/'history';p=root/'history.sqlite3'
    if not create and not p.exists():return None
    if root.is_symlink() or p.is_symlink():raise LedgerError('history_symlink')
    check_path(root,True);check_path(p,False)
    if create:
        root.mkdir(mode=0o700,exist_ok=True)
        if not p.exists():
            try:os.close(os.open(str(p),os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600))
            except FileExistsError:pass
    db=sqlite3.connect(p.as_uri()+('?mode=rw' if create else '?mode=ro'),uri=True,timeout=5);db.row_factory=sqlite3.Row
    if create:db.executescript(SCHEMA)
    elif db.execute('PRAGMA user_version').fetchone()[0]!=1:db.close();raise LedgerError('history_schema_unsupported')
    return db

def bind_account(db,account,identity_hash):
    old=db.execute('SELECT identity_hash FROM history_accounts WHERE account_id=?',(account,)).fetchone()
    if old and old[0]!=identity_hash:raise LedgerError('history_account_mismatch')
    with db:db.execute('INSERT OR IGNORE INTO history_accounts VALUES(?,?)',(account,identity_hash))

def windows(start,end):
    # Exact non-overlapping 30-day windows; do not stop after an empty window.
    while end>=start:
        begin=max(start,end-timedelta(days=29));yield begin,end;end=begin-timedelta(days=1)

def save_window(db,account,start,end,rows):
    with db:
        for row in rows:
            if not start<=row['day']<=end:raise LedgerError('history_out_of_range')
            if row['side'] not in ('B','S') or number(row['shares'])<=0 or number(row['price'])<=0:raise LedgerError('history_invalid_trade')
            tid=identity(account,row);body=encode(row)
            db.execute('INSERT OR IGNORE INTO history_trades VALUES(?,?,?,?,?,?)',(tid,account,row['day'],row['symbol'],body,now()))
            db.execute('INSERT OR IGNORE INTO history_variants VALUES(?,?,?,?)',(tid,digest(row),body,now()))
        db.execute('INSERT OR REPLACE INTO history_windows VALUES(?,?,?,?,?,?,?)',(account,start,end,'ok',len(rows),None,now()))

def summary(db):
    return dict(windows=db.execute("SELECT count(*) FROM history_windows WHERE status='ok'").fetchone()[0],failed_windows=db.execute("SELECT count(*) FROM history_windows WHERE status!='ok'").fetchone()[0],trades=db.execute('SELECT count(*) FROM history_trades').fetchone()[0],earliest=db.execute('SELECT min(day) FROM history_trades').fetchone()[0],latest=db.execute('SELECT max(day) FROM history_trades').fetchone()[0],conflicts=db.execute('SELECT count(*) FROM (SELECT trade_id FROM history_variants GROUP BY trade_id HAVING count(*)>1)').fetchone()[0],runs=[dict(r) for r in db.execute('SELECT * FROM history_runs')])

def event_row(account,r,source,tid):
    q=number(r['shares']);price=number(r['price']);gross=q*price
    fee=number(r.get('fee'),True);tax=number(r.get('tax'),True)
    net=number(r.get('net'),True,True)
    total=abs(net) if net is not None else gross+fee+tax if r['side']=='B' and fee is not None and tax is not None else gross-fee-tax if fee is not None and tax is not None else None
    return dict(id=tid,account_id=account,broker='fubon',date=r['day'],symbol=r['symbol'],side='BUY' if r['side']=='B' else 'SELL',quantity=text(q),price=text(price),amount=text(gross),fee=text(fee),tax=text(tax),total=text(total),amount_basis='quantity_x_price',currency='TWD',sources=[source],status='queried',order_type=r.get('order_type','Stock'),booked=False)

def report_history(db,report):
    # Full personal trades must never enter an owner-filtered static export.
    if report['scope_id']!='all':return None
    file=db.execute('PRAGMA database_list').fetchone()[2]
    data=Path(file).parent if file else None
    hist=connect_history(data) if data else None
    trades={};coverage=None
    try:
        if hist:
            coverage=summary(hist)
            conflicts={r[0] for r in hist.execute('SELECT trade_id FROM history_variants GROUP BY trade_id HAVING count(*)>1')}
            for row in hist.execute('SELECT * FROM history_trades WHERE day<=?',(report['as_of'],)):
                r=json.loads(row['payload']);item=event_row(row['account_id'],r,'富邦歷史 API',row['trade_id'])
                if row['trade_id'] in conflicts:item['status']='conflict'
                if item['order_type']!='Stock':item['status']='unsupported_type'
                trades[row['trade_id']]=item
    finally:
        if hist:hist.close()
    # Polling and historical evidence refer to the same fill, never add it twice.
    for row in db.execute("SELECT f.*,a.broker FROM fills f JOIN accounts a ON a.account_id=f.account_id WHERE a.broker='fubon' AND day<=?",(report['as_of'],)):
        r=dict(row);tid=identity(r['account_id'],r)
        fresh=event_row(r['account_id'],r,'富邦日常同步',tid)
        receipt=db.execute('SELECT booked FROM fill_receipts WHERE fill_id=?',(r['id'],)).fetchone();fresh['booked']=bool(receipt and receipt[0])
        if tid in trades:
            old=trades[tid]
            if any(old[k]!=fresh[k] for k in ('date','symbol','side')) or any(number(old[k])!=number(fresh[k]) for k in ('quantity','price')):old['status']='conflict'
            else:
                fresh['sources']=old['sources']+fresh['sources'];fresh['status']=old['status'];trades[tid]=fresh
        else:trades[tid]=fresh
    # ESUN and Fubon are separate custodians, even for identical-looking trades.
    overrides={};review=data/'reviews/reviews.sqlite3' if data else None
    if review and review.exists():
        check_path(review,False)
        if review.is_symlink():raise LedgerError('review_symlink')
        rd=sqlite3.connect(review.as_uri()+'?mode=ro',uri=True);rd.row_factory=sqlite3.Row
        try:
            for r in rd.execute('SELECT * FROM review_history ORDER BY revision'):overrides[r['transaction_id']]=dict(r)
        finally:rd.close()
    emails=[]
    for row in db.execute("SELECT * FROM email_transactions WHERE status!='superseded'"):
        r=json.loads(row['payload']);tid=row['transaction_id'];override=overrides.get(tid);reviewed=False
        if override:
            from .review_editor import fingerprint
            valid=override['source_version']==fingerprint([row['payload'],row['status'],row['event_id']])
            if valid and override['status']=='excluded':continue
            if valid and override['status']=='reviewed':r=dict(r,**json.loads(override['values_json']));reviewed=True
        if r['date']>report['as_of']:continue
        total=abs(number(r['net_cashflow'],signed=True)) if r.get('net_cashflow') is not None else None
        matches=[a for a in db.execute("SELECT account_id FROM accounts WHERE lower(broker)='esun'")]
        aid=matches[0][0] if len(matches)==1 else None
        emails.append(dict(id='email-'+tid,account_id=aid,broker='esun',date=r['date'],symbol=r['symbol'],side=r['side'],quantity=r['quantity'],price=r['price'],amount=r.get('amount') or text(number(r['quantity'])*number(r['price'])),fee=r.get('fee'),tax=r.get('tax'),total=text(total),amount_basis='formal_mail' if r.get('formal') else 'quantity_x_price',currency='TWD',sources=['玉山郵件'+(' · 人工核對' if reviewed else '')],status='reviewed' if reviewed else 'mail_review',booked=bool(row['event_id']),order_type='Stock',strategy=r.get('strategy','UNKNOWN')))
    rows=list(trades.values())+emails
    accounts={r['account_id']:dict(r) for r in db.execute('SELECT * FROM accounts')}
    for r in rows:
        r['account']=accounts.get(r['account_id'],{}).get('alias','帳戶待確認')
        policy=db.execute('SELECT start_day FROM account_policies WHERE account_id=?',(r['account_id'],)).fetchone() if r['account_id'] else None
        r['before_cutover']=bool(policy and r['date']<policy[0])
        r['position_effect']='已由日常流程入帳' if r['booked'] else '歷史參考，不再加入持倉'
    rows.sort(key=lambda r:(r['date'],r['id']),reverse=True)
    # Quantity residual is evidence of missing transfers/corporate actions, not an adjustment.
    reconciliations=[];ps=positions(db,report['as_of'])
    for aid in {r['account_id'] for r in trades.values()}:
        symbols={r['symbol'] for r in trades.values() if r['account_id']==aid}
        for (account,lot),p in ps.items():
            if account==aid:
                sym=db.execute('SELECT i.symbol FROM lots l JOIN instruments i USING(instrument_id) WHERE lot_id=?',(lot,)).fetchone()[0]
                if sym:symbols.add(sym)
        for symbol in sorted(symbols):
            source=[r for r in trades.values() if r['account_id']==aid and r['symbol']==symbol]
            valid=[r for r in source if r['status'] not in ('conflict','unsupported_type')]
            net=sum((number(r['quantity'])*(1 if r['side']=='BUY' else -1) for r in valid),ZERO)
            qty=ZERO
            for (account,lot),p in ps.items():
                if account==aid and db.execute('SELECT i.symbol FROM lots l JOIN instruments i USING(instrument_id) WHERE lot_id=?',(lot,)).fetchone()[0]==symbol:qty+=p['quantity']
            reconciliations.append(dict(account_id=aid,symbol=symbol,historical_net_quantity=text(net),ledger_quantity=text(qty),residual=text(qty-net),status='quantity_matches' if qty==net and len(valid)==len(source) else 'review',note='僅核對成交淨股數；配股、分割、移轉及資料保留範圍仍須確認'))
    return dict(rows=rows,coverage=coverage,reconciliation=reconciliations,accounts={aid:dict(broker=a['broker'],alias=a['alias']) for aid,a in accounts.items()},position_writes=0,cost_method='現有持倉沿用帳本批次剩餘成本；歷史成交只供核對，不重算或覆寫期初成本。',fee_note='富邦歷史成交未提供手續費、交易稅與淨交割金額；未知欄位保留待確認。')


def mark_broker(history,market):
    if not history:return
    observed={r['symbol']:r for r in market.get('holdings',[])}
    complete=market.get('status')=='ok' and all(r.get('quantity_verified') for r in market.get('holdings',[]))
    accounts=[aid for aid,a in history.get('accounts',{}).items() if a['broker']=='fubon']
    for item in history['reconciliation']:
        if len(accounts)!=1 or item['account_id']!=accounts[0]:
            item['broker_quantity']=None;item['broker_as_of']=None;continue
        r=observed.get(item['symbol'])
        item['broker_quantity']=r.get('quantity') if r else '0' if complete else None
        item['broker_as_of']=market.get('as_of')
