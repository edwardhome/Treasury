"""One canonical writer shared by fill callbacks, polling and restart backfill."""
from datetime import date
from .model import get,register,number,text,positions,ownership,validate_balances,day,ZERO
from .sync_core import LedgerError,insert_fill,now,day_windows,ensure_account,store_snapshot
from .analytics import fingerprint,stamp,put_input

def policy(db,account_id,start_day,owner_id=None,cost_method='explicit',baseline_confirmed=False,cash_complete=False):
    get(db,'accounts','account_id',account_id);start_day=day(start_day)
    if owner_id:get(db,'parties','party_id',owner_id)
    if cost_method not in ('explicit','fifo'):raise LedgerError('cost_method_requires_explicit_choice')
    old=db.execute('SELECT * FROM account_policies WHERE account_id=?',(account_id,)).fetchone()
    values=(account_id,start_day,owner_id,cost_method,int(baseline_confirmed),int(cash_complete))
    if old:
        if tuple(old)[:6]!=values:raise LedgerError('account_policy_change_requires_migration')
        return 'duplicate'
    with db:db.execute('INSERT INTO account_policies VALUES(?,?,?,?,?,?,?)',values+(now(),))
    return 'new'

def ingest_fill(db,account_id,row,channel='polling',commit=True):
    if channel not in ('callback','polling','manual'):raise LedgerError('personal_fill_source_required')
    config=db.execute('SELECT * FROM account_policies WHERE account_id=?',(account_id,)).fetchone()
    if not config:
        if not commit:return {'status':'preview_only','reason':'api_start_day_missing'}
        raise LedgerError('api_start_day_missing')
    if row.get('account_id',account_id)!=account_id:
        if commit:
            with db:db.execute('INSERT INTO receiver_quarantine(account_id,category,received_at) VALUES(?,?,?)',(account_id,'account_mismatch',now()))
        raise LedgerError('account_mismatch')
    if day(row['day'])<config['start_day']:return {'status':'before_cutover','booked':False}
    if not config['baseline_confirmed']:raise LedgerError('confirmed_opening_required')
    db.execute('BEGIN IMMEDIATE')
    try:
        fresh=insert_fill(db,account_id,row)
        key=(account_id,)+tuple(row[k] for k in ('day','symbol','side','order_no','filled_no'))
        fill=db.execute('SELECT * FROM fills WHERE account_id=? AND day=? AND symbol=? AND side=? AND order_no=? AND filled_no=?',key).fetchone()
        receipt=db.execute('SELECT * FROM fill_receipts WHERE fill_id=?',(fill['id'],)).fetchone()
        if receipt and receipt['booked']:
            db.commit() if commit else db.rollback();return {'status':'duplicate','booked':False}
        received=stamp(row.get('received_at',now()));event_time=stamp(row['event_time']) if row.get('event_time') else None
        db.execute('INSERT INTO fill_receipts VALUES(?,?,?,?,0,NULL) ON CONFLICT(fill_id) DO NOTHING',(fill['id'],event_time,received,channel))
        code=row['symbol'];iid='api-'+code
        instruments=db.execute("SELECT instrument_id FROM instruments WHERE symbol=? AND asset_class='listed_stock'",(code,)).fetchall()
        if len(instruments)>1:raise LedgerError('ambiguous_instrument_requires_mapping')
        if instruments:iid=instruments[0][0]
        else:register(db,{'entity':'instrument','instrument_id':iid,'name':code,'asset_class':'listed_stock','currency':'TWD','unit':'股','symbol':code,'liquidatable':True})
        register(db,{'entity':'source','source_id':'api-fubon-fill','kind':'broker','label':'富邦唯讀成交（回報／輪詢去重）'})
        identity=fingerprint(key);quantity=number(row['shares']);gross=quantity*number(row['price']);fee=number(fill['fee'],True);tax=number(fill['tax'],True);known=fee is not None and tax is not None
        net=number(fill['net'],True,True)
        signed_net=(-gross if row['side']=='B' else gross)-(fee or ZERO)-(tax or ZERO)
        if net is not None:signed_net=-abs(net) if row['side']=='B' else abs(net)
        portions=[]
        if row['side']=='B':
            lot='buy-'+identity;cost=abs(signed_net) if known or net is not None else None
            register(db,{'entity':'lot','lot_id':lot,'instrument_id':iid,'original_quantity':text(quantity),'original_cost':text(cost),'acquired_on':row['day'],'history_complete':known,'needs_review':not known})
            portions=[(lot,quantity)]
        else:
            if config['cost_method']!='fifo':raise LedgerError('sale_lot_mapping_required')
            remaining=quantity;ps=positions(db,row['day'])
            for lot in db.execute('SELECT * FROM lots WHERE instrument_id=? ORDER BY acquired_on,created_at,lot_id',(iid,)):
                capacity=ps.get((account_id,lot['lot_id']),{}).get('quantity',ZERO)
                if config['owner_id']:capacity=min(capacity,ownership(db,lot['lot_id'],row['day']).get(config['owner_id'],{}).get('quantity',ZERO))
                part=min(capacity,remaining)
                if part>0:portions.append((lot['lot_id'],part));remaining-=part
                if remaining==0:break
            if remaining:raise LedgerError('sale_quantity_exceeds_confirmed_lots')
        for index,(lot,q) in enumerate(portions):
            f=q/quantity;eid='api-fill-'+identity+':'+str(index)
            register(db,{'entity':'event','event_id':eid,'account_id':account_id,'instrument_id':iid,'lot_id':lot,'kind':'acquire' if row['side']=='B' else 'sell','effective_date':row['day'],'quantity':text(q),'amount':text(gross*f),'fee':text(fee*f) if fee is not None else None,'tax':text(tax*f) if tax is not None else None,'source_id':'api-fubon-fill','owner_id':config['owner_id']})
            if row['side']=='B' and config['owner_id']:register(db,{'entity':'allocation','allocation_id':'allocation-'+identity,'lot_id':lot,'owner_id':config['owner_id'],'quantity':text(q),'effective_date':row['day']})
        # A due date is not evidence that settlement has actually occurred.
        put_input(db,{'record_id':'settlement-'+identity,'kind':'settlement','effective_at':event_time or row['day']+'T13:30:00+08:00','scope':config['owner_id'] or 'all','account_id':account_id,'amount':text(signed_net),'fees_known':known or net is not None,'due_date':fill['settlement_day'],'settled_at':None,'source_fill_id':fill['id']})
        validate_balances(db);db.execute('UPDATE fill_receipts SET booked=1 WHERE fill_id=?',(fill['id'],))
        db.commit() if commit else db.rollback()
        return {'status':'new' if fresh else 'booked_existing','booked':commit,'fill_id':fill['id'],'event_time':event_time,'received_at':received,'symbol':code,'side':row['side'],'quantity':text(quantity),'price':str(row['price']),'fee':text(fee),'tax':text(tax)}
    except BaseException as exc:
        db.rollback()
        if commit:
            category=getattr(exc,'category','fill_invalid')
            with db:
                db.execute('INSERT INTO receiver_quarantine(account_id,category,received_at) VALUES(?,?,?)',(account_id,category,now()))
                if category in ('sale_lot_mapping_required','sale_quantity_exceeds_confirmed_lots','ambiguous_instrument_requires_mapping'):
                    insert_fill(db,account_id,row)
                    raw=db.execute('SELECT id FROM fills WHERE account_id=? AND day=? AND symbol=? AND side=? AND order_no=? AND filled_no=?',(account_id,)+tuple(row[k] for k in ('day','symbol','side','order_no','filled_no'))).fetchone()
                    db.execute('INSERT INTO fill_receipts VALUES(?,?,?,?,0,?) ON CONFLICT(fill_id) DO UPDATE SET reason=excluded.reason',(raw['id'],event_time,received,channel,category))
        raise

def reconcile_current(db,account_id,broker_rows,on):
    actual={r['symbol']:int(r['shares']) for r in broker_rows};expected={}
    for (account,lot_id),p in positions(db,on).items():
        if account!=account_id:continue
        lot=get(db,'lots','lot_id',lot_id);instrument=get(db,'instruments','instrument_id',lot['instrument_id'])
        if instrument['symbol']:expected[instrument['symbol']]=expected.get(instrument['symbol'],ZERO)+p['quantity']
    differences={s:text(expected.get(s,ZERO)-actual.get(s,0)) for s in expected.keys()|actual.keys() if expected.get(s,ZERO)!=actual.get(s,0)}
    with db:
        for symbol,delta in differences.items():db.execute('INSERT INTO reconciliation(account_id,symbol,basis,expected_shares,actual_shares,difference,reason,status,created_at) VALUES(?,?,?,?,?,?,?,?,?)',(account_id,symbol,'event_ledger_cutover',int(expected.get(symbol,ZERO)),actual.get(symbol,0),int(number(delta,signed=True)),'position_mismatch','pending',now()))
    return {'matched':not differences,'differences':differences}

def poll(db,account_id,broker,start,end):
    config=db.execute('SELECT * FROM account_policies WHERE account_id=?',(account_id,)).fetchone()
    if not config:raise LedgerError('api_start_day_missing')
    first=max(day(start),config['start_day']);last=day(end);results=[]
    for a,b in day_windows(first,last):
        for row in broker.history(a,b):results.append(ingest_fill(db,account_id,row,'polling'))
    return results
