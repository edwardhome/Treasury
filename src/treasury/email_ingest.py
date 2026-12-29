"""Two-level deduplication and provenance review, separate from booked positions."""
import json,hashlib,sqlite3
from decimal import Decimal
from collections import defaultdict
from .model import number,text,ZERO
from .sync_core import LedgerError,now
from adapters.email.esun import parse,VERSION,key

def encoded(x):return json.dumps(x,sort_keys=True,ensure_ascii=False,separators=(',',':'))
def reconcile(db):
    observations={}
    for r in db.execute('SELECT payload FROM email_observations'):
        item=json.loads(r[0]);observations[item['observation_id']]=item
    groups=defaultdict(list)
    for r in observations.values():groups[(r['date'],r['symbol'],r['side'])].append(r)
    desired={}
    for (on,symbol,side),rows in groups.items():
        formal=[r for r in rows if r['kind']=='statement'];fills=defaultdict(list);executions={};conflicts=set()
        for r in rows:
            if r['kind']!='fill':continue
            execution=(r['order_id'],r.get('fill_id'))
            old=executions.get(execution)
            if old and (old['quantity'],old['price'])!=(r['quantity'],r['price']):conflicts.add(r['order_id'])
            if not old:executions[execution]=r
        for r in executions.values():fills[r['order_id']].append(r)
        orders=[]
        for order,parts in fills.items():
            quantity=sum((number(p['quantity']) for p in parts),ZERO)
            gross=sum((number(p['quantity'])*number(p['price']) for p in parts),ZERO)
            orders.append(dict(order_id=order,quantity=quantity,price=gross/quantity if quantity else ZERO,parts=parts))
        used=set()
        for index,statement in enumerate(sorted(formal,key=lambda x:x['observation_id'])):
            qty=number(statement['quantity']);price=number(statement['price'])
            matches=[o for o in orders if o['quantity']==qty and abs(o['price']-price)<=Decimal('.005')]
            exact=matches[0] if len(matches)==1 else None
            dca=[r for r in rows if r['kind']=='dca' and r['executed'] and number(r['quantity'])==qty and number(r['price'])==price]
            ambiguous=len(matches)>1 or len(dca)>1 or sum(1 for s in formal if s['quantity']==statement['quantity'] and s['price']==statement['price'])>1
            strategy='DCA' if len(dca)==1 and not ambiguous else 'MANUAL' if exact and not dca else 'UNKNOWN'
            identity=key(['ESUN',on,symbol,side,exact['order_id'] if exact else 'statement-'+str(index)])
            sources=[statement]+(exact['parts'] if exact else [])+(dca if strategy=='DCA' else [])
            trusted=all(r['trusted'] for r in sources)
            gross=number(statement['amount']);fee=number(statement['fee']);tax=number(statement['tax']);net=number(statement['net_cashflow'],signed=True)
            expected=(-gross if side=='BUY' else gross)-fee-tax
            consistent=expected==net and abs(gross-qty*price)<Decimal(1)
            reasons=[]
            if not trusted:reasons.append('forwarded_original_requires_review')
            if ambiguous or not exact:reasons.append('transaction_identity_requires_review')
            if not consistent:reasons.append('statement_amount_mismatch')
            if conflicts:reasons.append('execution_key_conflict')
            if exact and any(not p.get('fill_id') for p in exact['parts']):reasons.append('execution_identity_missing')
            transaction={**statement,'transaction_id':identity,'strategy':strategy,'order_id':exact['order_id'] if exact else None,'fill_count':len(exact['parts']) if exact else 0,'sources':sorted(r['observation_id'] for r in sources),'reasons':reasons,'formal':True}
            desired[identity]=transaction
            if exact:used.add(exact['order_id'])
        for order in orders:
            if order['order_id'] in used:continue
            identity=key(['ESUN',on,symbol,side,order['order_id']])
            desired[identity]=dict(order['parts'][0],transaction_id=identity,quantity=text(order['quantity']),price=text(order['price']),fill_count=len(order['parts']),formal=False,strategy='UNKNOWN',reasons=['formal_statement_required'],sources=[p['observation_id'] for p in order['parts']])
    # Retain superseded records as audit evidence; never silently change booked trades.
    for row in db.execute('SELECT * FROM email_transactions').fetchall():
        if row['transaction_id'] not in desired:
            db.execute("UPDATE email_transactions SET status=? WHERE transaction_id=?",('review' if row['event_id'] else 'superseded',row['transaction_id']))
    for tid,r in desired.items():
        old=db.execute('SELECT * FROM email_transactions WHERE transaction_id=?',(tid,)).fetchone()
        status='review' if r['reasons'] else 'ready'
        if old and old['event_id']:status='booked' if old['event_fingerprint']==key({k:r.get(k) for k in ('date','symbol','side','quantity','price','amount','fee','tax','net_cashflow')}) else 'review'
        db.execute('INSERT INTO email_transactions(transaction_id,payload,status,updated_at) VALUES(?,?,?,?) ON CONFLICT(transaction_id) DO UPDATE SET payload=excluded.payload,status=excluded.status,updated_at=excluded.updated_at',(tid,encoded(r),status,now()))
    return list(desired.values())

def ingest(db,message_id,raw,approved_forwarders=(),gmail=False,reparse=False):
    checksum=hashlib.sha256(raw).hexdigest()
    old=db.execute('SELECT * FROM email_messages WHERE message_id=?',(message_id,)).fetchone()
    if old and old['sha256']!=checksum:raise LedgerError('email_message_id_conflict')
    if old and old['parser_version']==VERSION and not reparse:return {'status':'duplicate'}
    result=parse(raw,approved_forwarders,gmail)
    db.execute('INSERT INTO email_revisions(message_id,sha256,parser_version,payload,recorded_at) VALUES(?,?,?,?,?)',(message_id,checksum,VERSION,encoded(result),now()))
    db.execute('INSERT INTO email_messages VALUES(?,?,?,?,?,?) ON CONFLICT(message_id) DO UPDATE SET parser_version=excluded.parser_version,status=excluded.status,payload=excluded.payload',(message_id,checksum,VERSION,'parsed' if result['trusted'] else 'review',encoded(result),now()))
    db.execute('DELETE FROM email_observations WHERE message_id=?',(message_id,))
    for row in result['observations']:db.execute('INSERT INTO email_observations VALUES(?,?,?)',(message_id,row['observation_id'],encoded(row)))
    reconcile(db)
    return {'status':'parsed','kind':result['kind'],'observations':len(result['observations']),'verification':result['verification']}

def preview(db,messages,**kwargs):
    clone=sqlite3.connect(':memory:');clone.row_factory=sqlite3.Row;db.backup(clone)
    try:
        with clone:
            results=[ingest(clone,mid,raw,**kwargs) for mid,raw in messages]
        transactions=[json.loads(r[0]) for r in clone.execute("SELECT payload FROM email_transactions WHERE status!='superseded'")]
        return dict(messages=results,transactions=transactions,book_writes=0)
    finally:clone.close()

def book(db,transaction_id,account_id,cutover):
    # Explicit local approval only. Mail polling does not invoke this function.
    from .model import register,validate_balances,day,get
    record=db.execute('SELECT * FROM email_transactions WHERE transaction_id=?',(transaction_id,)).fetchone()
    if not record:raise LedgerError('email_transaction_missing')
    if record['event_id']:return {'status':'duplicate'}
    r=json.loads(record['payload']);day(cutover)
    if r['date']<cutover:raise LedgerError('email_before_opening_cutover')
    if record['status']!='ready' or not r['formal']:raise LedgerError('email_review_required')
    config=db.execute('SELECT * FROM account_policies WHERE account_id=?',(account_id,)).fetchone()
    if not config or not config['baseline_confirmed']:raise LedgerError('confirmed_email_opening_required')
    if r['date']<config['start_day']:raise LedgerError('email_before_opening_cutover')
    if get(db,'accounts','account_id',account_id)['broker']!='esun':raise LedgerError('email_account_mismatch')
    instruments=db.execute("SELECT instrument_id FROM instruments WHERE symbol=? AND currency='TWD'",(r['symbol'],)).fetchall()
    if len(instruments)!=1:raise LedgerError('email_instrument_mapping_required')
    iid=instruments[0][0];eid='email-'+transaction_id[:40];quantity=number(r['quantity']);net=number(r['net_cashflow'],signed=True)
    portions=[]
    with db:
        register(db,dict(entity='source',source_id='email-esun',kind='email',label='玉山郵件正式明細'))
        if r['side']=='BUY':
            register(db,dict(entity='lot',lot_id=eid,instrument_id=iid,original_quantity=r['quantity'],original_cost=text(-net),acquired_on=r['date'],history_complete=True))
            portions=[(eid,quantity)]
        elif r['side']=='SELL':
            if config['cost_method']!='fifo':raise LedgerError('email_sale_lot_mapping_required')
            from .model import positions,ownership
            from .finance import state_at
            remaining=quantity;ps=positions(db,r['date'])
            for lot in db.execute('SELECT * FROM lots WHERE instrument_id=? ORDER BY acquired_on,created_at,lot_id',(iid,)):
                capacity=ps.get((account_id,lot['lot_id']),{}).get('quantity',ZERO)
                states=state_at(db,account_id,lot['lot_id'],r['date'])
                if states:capacity=min(capacity,sum((number(x['quantity']) for x in states if x['status']=='AVAILABLE'),ZERO))
                if config['owner_id']:capacity=min(capacity,ownership(db,lot['lot_id'],r['date']).get(config['owner_id'],{}).get('quantity',ZERO))
                take=min(capacity,remaining)
                if take>0:portions.append((lot['lot_id'],take));remaining-=take
                if not remaining:break
            if remaining:raise LedgerError('email_sale_quantity_requires_review')
        else:raise LedgerError('email_trade_side_invalid')
        allocated=ZERO
        for index,(lot,q) in enumerate(portions):
            amount=abs(net)-allocated if index==len(portions)-1 else abs(net)*q/quantity;allocated+=amount
            register(db,dict(entity='event',event_id=eid+':'+str(index),account_id=account_id,instrument_id=iid,lot_id=lot,kind='acquire' if r['side']=='BUY' else 'sell',effective_date=r['date'],quantity=text(q),amount=text(amount),net_confirmed=True,fee='0',tax='0',source_id='email-esun',external_id=transaction_id+':'+str(index),owner_id=config['owner_id']))
            if r['side']=='BUY' and config['owner_id']:register(db,dict(entity='allocation',allocation_id=eid,lot_id=lot,owner_id=config['owner_id'],quantity=text(q),effective_date=r['date']))
        from .analytics import put_input
        put_input(db,dict(record_id=eid+'-settlement',kind='settlement',effective_at=r['date']+'T13:30:00+08:00',scope=config['owner_id'] or 'all',account_id=account_id,amount=text(net),fees_known=True,due_date=None,settled_at=None))
        validate_balances(db)
        db.execute("UPDATE email_transactions SET status='booked',event_id=?,event_fingerprint=? WHERE transaction_id=?",(eid+':0',key({k:r.get(k) for k in ('date','symbol','side','quantity','price','amount','fee','tax','net_cashflow')}),transaction_id))
    return {'status':'booked','event_id':eid}
