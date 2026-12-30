"""Immutable multi-asset events and explicitly dated ownership."""
import json
import re
import uuid
from datetime import date,datetime,timedelta,timezone
from decimal import Decimal,InvalidOperation,getcontext
from .sync_core import LedgerError,now,ensure_account
getcontext().prec=50
ZERO=Decimal(0)
CLASSES={'listed_stock','fund','unlisted_equity','cash','deposit','private_debt','real_estate','other'}
KINDS={'opening','acquire','sell','planned','payment','dividend','interest','principal_return','transfer_in','transfer_out','adjustment','cash_deposit','cash_withdrawal','cash_payment','cash_income','estimated_income','reversal'}

def number(value,optional=False,signed=False):
    if value in (None,'') and optional:return None
    try:d=Decimal(str(value))
    except (InvalidOperation,ValueError):raise LedgerError('decimal_required') from None
    # Projections may contain repeating proportional costs at the working precision.
    if d.is_finite() and not d:d=ZERO
    if not d.is_finite() or (not signed and d<0) or len(d.as_tuple().digits)>50 or abs(d.as_tuple().exponent)>50:raise LedgerError('invalid_decimal')
    return d

def text(value):return None if value is None else format(value,'f')
def day(value):
    try:return date.fromisoformat(str(value)).isoformat()
    except (ValueError,TypeError):raise LedgerError('invalid_date') from None

def today():return datetime.now(timezone(timedelta(hours=8))).date().isoformat()
def ident(value):
    if not isinstance(value,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}',value):raise LedgerError('stable_identifier_required')
    return value

def currency(value):
    if not isinstance(value,str) or not re.fullmatch('[A-Z]{3}',value):raise LedgerError('currency_code_required')
    return value

def boolean(value):
    if value not in (True,False,0,1):raise LedgerError('boolean_required')
    return int(bool(value))

def rows(db,sql,args=()):return [dict(r) for r in db.execute(sql,args)]
def get(db,table,key,value):
    row=db.execute('SELECT * FROM '+table+' WHERE '+key+'=?',(value,)).fetchone()
    if row is None:raise LedgerError('referenced_record_missing')
    return dict(row)

def immutable(db,table,key,record):
    old=db.execute('SELECT * FROM '+table+' WHERE '+key+'=?',(record[key],)).fetchone()
    if old:
        if any(old[k]!=v for k,v in record.items() if k not in ('recorded_at','created_at')):raise LedgerError('immutable_record_conflict')
        return 'duplicate'
    fields=list(record)
    db.execute('INSERT INTO '+table+' ('+','.join(fields)+') VALUES ('+','.join('?' for _ in fields)+')',tuple(record[k] for k in fields))
    return 'new'

def active_events(db,as_of=None):
    end=day(as_of or today())
    data=rows(db,'SELECT rowid AS sequence,* FROM asset_events WHERE effective_date<=? ORDER BY effective_date,recorded_at,rowid',(end,))
    reversed_ids={r['related_event_id'] for r in data if r['kind']=='reversal'}
    from .source_policy import current
    retired=set(current(db,end).get('retired_lots',[]))
    return [r for r in data if r['kind']!='reversal' and r['event_id'] not in reversed_ids and r['lot_id'] not in retired]

def transfers(events):
    groups={}
    for e in events:
        if e['kind'] in ('transfer_in','transfer_out'):groups.setdefault(e['transfer_id'],[]).append(e)
    out={}
    for key,rs in groups.items():
        incoming=[r for r in rs if r['kind']=='transfer_in'];outgoing=[r for r in rs if r['kind']=='transfer_out']
        qi=sum((number(r['quantity']) for r in incoming),ZERO);qo=sum((number(r['quantity']) for r in outgoing),ZERO)
        valid=bool(qi and qi==qo and len({r['lot_id'] for r in rs})==1 and not ({r['account_id'] for r in incoming}&{r['account_id'] for r in outgoing}))
        out[key]={'status':'matched' if valid else 'in_transit','rows':rs,'quantity_in':qi,'quantity_out':qo}
    return out

def positions(db,as_of=None):
    events=active_events(db,as_of);paired={k for k,v in transfers(events).items() if v['status']=='matched'}
    result={}
    for e in events:
        if not e['lot_id']:continue
        key=(e['account_id'],e['lot_id']);p=result.setdefault(key,{'quantity':ZERO,'pending_quantity':ZERO,'pending_cost':ZERO,'sold':ZERO,'planned':ZERO})
        qty=number(e['quantity'],optional=True,signed=True) or ZERO; amount=number(e['amount'],optional=True) or ZERO
        kind=e['kind']
        if kind=='planned':p['planned']+=qty
        elif kind=='payment':p['pending_quantity']+=qty;p['pending_cost']+=amount
        elif kind in ('opening','acquire','cash_deposit','cash_income'):
            p['quantity']+=qty
            if kind=='acquire' and p['pending_quantity']:
                settled=min(qty,p['pending_quantity']);fraction=settled/p['pending_quantity']
                p['pending_cost']-=p['pending_cost']*fraction;p['pending_quantity']-=settled
        elif kind in ('sell','principal_return','cash_withdrawal','cash_payment'):
            p['quantity']-=qty
            if kind in ('sell','principal_return'):p['sold']+=qty
        elif kind=='adjustment':p['quantity']+=qty
        elif kind.startswith('transfer_') and e['transfer_id'] in paired:p['quantity']+=qty*(1 if kind=='transfer_in' else -1)
    return result

def ownership(db,lot_id,as_of=None):
    end=day(as_of or today());events=active_events(db,end);latest={}
    for r in rows(db,'SELECT rowid AS sequence,* FROM allocations WHERE lot_id=? AND effective_date<=? ORDER BY effective_date,recorded_at,rowid',(lot_id,end)):latest[r['owner_id']]=r
    out={}
    for owner,r in latest.items():
        quantity=number(r['quantity']);locked=number(r['locked_quantity'])
        for e in events:
            if e['lot_id']!=lot_id or e['owner_id']!=owner or (e['effective_date'],e['recorded_at'])<=(r['effective_date'],r['recorded_at']):continue
            q=number(e['quantity'],optional=True,signed=True) or ZERO
            if e['kind'] in ('sell','principal_return','cash_withdrawal','cash_payment'):quantity-=q
            elif e['kind'] in ('cash_income','cash_deposit','adjustment'):quantity+=q
        out[owner]={'quantity':quantity,'locked_quantity':min(locked,max(quantity,ZERO))}
    return out

def validate_balances(db):
    dates={r[0] for r in db.execute('SELECT effective_date FROM asset_events UNION SELECT effective_date FROM allocations')}
    for end in sorted(dates):
        ps=positions(db,end);totals={}
        for (_,lot_id),p in ps.items():
            if p['quantity']<0 or p['pending_quantity']<0:raise LedgerError('negative_position_requires_review')
            totals[lot_id]=totals.get(lot_id,ZERO)+p['quantity']+p['pending_quantity']
        for lot_id,total in totals.items():
            lot=get(db,'lots','lot_id',lot_id);instrument=get(db,'instruments','instrument_id',lot['instrument_id'])
            adjustments=sum((number(e['quantity'],True,True) or ZERO for e in active_events(db,end) if e['lot_id']==lot_id and e['kind']=='adjustment'),ZERO)
            if instrument['asset_class']!='cash' and total>number(lot['original_quantity'])+adjustments:raise LedgerError('holding_exceeds_declared_acquisition')
            owned=ownership(db,lot_id,end)
            if any(r['quantity']<0 for r in owned.values()) or sum((r['quantity'] for r in owned.values()),ZERO)>total:raise LedgerError('ownership_exceeds_holding')
        for r in db.execute('SELECT DISTINCT lot_id FROM allocations WHERE effective_date<=?',(end,)):
            if r[0] not in totals and sum((v['quantity'] for v in ownership(db,r[0],end).values()),ZERO)>0:raise LedgerError('ownership_without_holding')

def register(db,record):
    r=dict(record);entity=r.pop('entity',None)
    if entity=='party':
        ident(r['party_id']);kind=r.get('kind','person')
        if kind not in ('person','organization'):raise LedgerError('party_kind_invalid')
        return immutable(db,'parties','party_id',{'party_id':r['party_id'],'name':str(r['name']),'kind':kind})
    if entity=='account':
        account_id=ident(r['account_id']);broker=r.get('broker','offline')
        if broker not in ('fubon','esun','offline'):raise LedgerError('broker_invalid')
        registrant=r.get('registrant_id')
        if registrant:get(db,'parties','party_id',registrant)
        return immutable(db,'accounts','account_id',dict(account_id=account_id,broker=broker,alias=str(r['alias']),identity_hash=None,created_at=now(),registrant_id=registrant,custodian=str(r.get('custodian','自管'))))
    if entity=='instrument':
        ident(r['instrument_id']);asset_class=r['asset_class'];currency(r['currency'])
        if asset_class not in CLASSES:raise LedgerError('asset_class_invalid')
        if r.get('symbol') is not None and not isinstance(r['symbol'],str):raise LedgerError('symbol_must_be_text')
        stale=int(r.get('stale_after_days',30))
        if stale<0:raise LedgerError('stale_days_invalid')
        return immutable(db,'instruments','instrument_id',dict(instrument_id=r['instrument_id'],name=str(r['name']),asset_class=asset_class,currency=r['currency'],unit=str(r['unit']),market=r.get('market'),symbol=r.get('symbol'),share_class=r.get('share_class'),liquidatable=boolean(r.get('liquidatable',False)),stale_after_days=stale))
    if entity=='source':
        return immutable(db,'sources','source_id',dict(source_id=ident(r['source_id']),kind=str(r['kind']),label=str(r['label'])))
    if entity=='lot':
        instrument=get(db,'instruments','instrument_id',r['instrument_id']);qty=number(r['original_quantity']);locked=number(r.get('locked_quantity','0'))
        if (qty==0 and instrument['asset_class']!='cash') or locked>qty:raise LedgerError('lot_quantity_invalid')
        if qty==0 and number(r.get('original_cost'),True) not in (None,ZERO):raise LedgerError('empty_cash_cost_invalid')
        if r.get('funder_id'):get(db,'parties','party_id',r['funder_id'])
        return immutable(db,'lots','lot_id',dict(lot_id=ident(r['lot_id']),instrument_id=instrument['instrument_id'],acquired_on=day(r['acquired_on']) if r.get('acquired_on') else None,original_quantity=text(qty),original_cost=text(number(r.get('original_cost'),True)),currency=instrument['currency'],funder_id=r.get('funder_id'),locked_quantity=text(locked),lock_until=day(r['lock_until']) if r.get('lock_until') else None,lock_condition=r.get('lock_condition'),history_complete=boolean(r.get('history_complete',False)),needs_review=boolean(r.get('needs_review',False)),created_at=now()))
    if entity=='allocation':
        get(db,'lots','lot_id',r['lot_id']);get(db,'parties','party_id',r['owner_id']);qty=number(r['quantity']);locked=number(r.get('locked_quantity','0'))
        if locked>qty:raise LedgerError('allocation_lock_exceeds_quantity')
        return immutable(db,'allocations','allocation_id',dict(allocation_id=ident(r['allocation_id']),lot_id=r['lot_id'],owner_id=r['owner_id'],quantity=text(qty),locked_quantity=text(locked),effective_date=day(r['effective_date']),recorded_at=now()))
    if entity=='valuation':
        instrument=get(db,'instruments','instrument_id',r['instrument_id']);price=number(r['price']);verification=r.get('verification','unverified');method=r.get('method','reference');adopted=boolean(r.get('adopted',False));comparable=boolean(r.get('comparable',False))
        if verification not in ('verified','unverified','scenario','user_supplied') or method not in ('cost','market','nav','reference','manual'):raise LedgerError('valuation_method_invalid')
        if currency(r['currency'])!=instrument['currency']:raise LedgerError('valuation_currency_mismatch')
        source=get(db,'sources','source_id',r.get('source_id','manual'))
        supplied=verification=='user_supplied' and instrument['asset_class']=='listed_stock' and method=='market' and source['kind']=='manual'
        if verification=='user_supplied' and not supplied:raise LedgerError('user_quote_requires_manual_listed_stock')
        if adopted and (verification!='verified' and not supplied or not comparable or r.get('share_class')!=instrument['share_class']):raise LedgerError('valuation_requires_verified_comparable_rights')
        if adopted and instrument['asset_class']=='fund' and method!='nav':raise LedgerError('fund_requires_nav')
        if adopted and instrument['asset_class']=='listed_stock' and method!='market':raise LedgerError('stock_requires_dated_market_price')
        get(db,'sources','source_id',r.get('source_id','manual'))
        return immutable(db,'valuations','valuation_id',dict(valuation_id=ident(r['valuation_id']),instrument_id=r['instrument_id'],effective_date=day(r['effective_date']),recorded_at=now(),price=text(price),currency=r['currency'],method=method,source_id=r.get('source_id','manual'),verification=verification,comparable=comparable,adopted=adopted,share_class=r.get('share_class')))
    if entity=='fx':
        a,b=currency(r['base_currency']),currency(r['quote_currency']);rate=number(r['rate']);verification=r.get('verification','unverified')
        if a==b or rate<=0 or verification not in ('verified','unverified'):raise LedgerError('fx_invalid')
        get(db,'sources','source_id',r.get('source_id','manual'))
        return immutable(db,'fx_rates','rate_id',dict(rate_id=ident(r['rate_id']),base_currency=a,quote_currency=b,rate=text(rate),effective_date=day(r['effective_date']),recorded_at=now(),source_id=r.get('source_id','manual'),verification=verification))
    if entity=='event':return record_event(db,r)
    raise LedgerError('entity_invalid')

def record_event(db,r):
    kind=r['kind'];eid=ident(r['event_id']);effective=day(r['effective_date'])
    from .source_policy import current
    if r.get('lot_id') in current(db,effective).get('retired_lots',[]):raise LedgerError('retired_baseline_not_bookable')
    if kind not in KINDS:raise LedgerError('event_kind_invalid')
    if kind=='reversal':raise LedgerError('use_correct_for_reversals')
    account=get(db,'accounts','account_id',r['account_id']);instrument=get(db,'instruments','instrument_id',r['instrument_id']);lot=get(db,'lots','lot_id',r['lot_id'])
    if lot['instrument_id']!=instrument['instrument_id']:raise LedgerError('lot_instrument_mismatch')
    if currency(r.get('currency',instrument['currency']))!=instrument['currency']:raise LedgerError('event_currency_mismatch')
    qty=number(r.get('quantity'),True,kind=='adjustment');amount=number(r.get('amount'),True)
    if kind in ('opening','acquire','sell','payment','planned','transfer_in','transfer_out','cash_deposit','cash_withdrawal','cash_payment','cash_income','principal_return') and (qty is None or (qty<=0 and not (qty==0 and kind=='opening' and instrument['asset_class']=='cash'))):raise LedgerError('positive_event_quantity_required')
    if kind in ('dividend','interest','estimated_income') and qty not in (None,ZERO):raise LedgerError('income_does_not_create_units')
    if kind in ('payment','dividend','interest','estimated_income','cash_deposit','cash_withdrawal','principal_return') and amount is None:raise LedgerError('actual_amount_required')
    if kind in ('transfer_in','transfer_out') and (not r.get('transfer_id') or amount not in (None,ZERO)):raise LedgerError('internal_transfer_requires_id_no_cashflow')
    if kind=='adjustment' and amount not in (None,ZERO):raise LedgerError('share_adjustment_does_not_change_cost')
    if kind in ('opening','acquire') and lot['acquired_on'] and lot['acquired_on']>effective:raise LedgerError('acquisition_before_original_date')
    if kind.startswith('cash_') and (instrument['asset_class']!='cash' or amount!=qty):raise LedgerError('cash_event_requires_matching_cash_amount')
    if kind=='acquire' and qty>number(lot['original_quantity']):raise LedgerError('acquisition_exceeds_lot_quantity')
    if r.get('owner_id'):get(db,'parties','party_id',r['owner_id'])
    if r.get('cash_account_id'):get(db,'accounts','account_id',r['cash_account_id'])
    get(db,'sources','source_id',r.get('source_id','manual'))
    record=dict(event_id=eid,account_id=account['account_id'],instrument_id=instrument['instrument_id'],lot_id=lot['lot_id'],kind=kind,effective_date=effective,recorded_at=now(),quantity=text(qty),amount=text(amount),currency=instrument['currency'],fee=text(number(r.get('fee'),True)),tax=text(number(r.get('tax'),True)),source_id=r.get('source_id','manual'),external_id=ident(r.get('external_id',eid)),transfer_id=r.get('transfer_id'),related_event_id=r.get('related_event_id'),owner_id=r.get('owner_id'),cash_account_id=r.get('cash_account_id'),net_confirmed=boolean(r.get('net_confirmed',False)))
    existing=db.execute('SELECT * FROM asset_events WHERE source_id=? AND account_id=? AND external_id=?',(record['source_id'],record['account_id'],record['external_id'])).fetchone()
    if existing and existing['event_id']!=eid:
        if any(existing[k]!=v for k,v in record.items() if k not in ('event_id','recorded_at')):raise LedgerError('immutable_record_conflict')
        return 'duplicate'
    status=immutable(db,'asset_events','event_id',record)
    if status=='new' and r.get('cash_account_id'):
        cash_link(db,record)
    return status

def cash_link(db,event):
    kind=event['kind']
    if kind not in ('acquire','payment','sell','dividend','interest','principal_return'):raise LedgerError('unsupported_linked_cash_event')
    amount=number(event['amount'],True)
    if amount is None:raise LedgerError('linked_cash_amount_required')
    if not amount:return
    candidates=[]
    for (account,lot_id),p in positions(db,event['effective_date']).items():
        if account!=event['cash_account_id']:continue
        lot=get(db,'lots','lot_id',lot_id);instrument=get(db,'instruments','instrument_id',lot['instrument_id'])
        if instrument['asset_class']=='cash' and instrument['currency']==event['currency']:candidates.append(lot)
    if len(candidates)!=1:raise LedgerError('exact_cash_lot_required')
    lot=candidates[0]
    if event['cash_account_id']==event['account_id'] and lot['lot_id']==event['lot_id']:raise LedgerError('self_cash_link')
    child=dict(event_id=event['event_id']+':cash',account_id=event['cash_account_id'],instrument_id=lot['instrument_id'],lot_id=lot['lot_id'],kind='cash_payment' if kind in ('acquire','payment') else 'cash_income',effective_date=event['effective_date'],quantity=text(amount),amount=text(amount),currency=event['currency'],source_id=event['source_id'],external_id=event['external_id']+':cash',related_event_id=event['event_id'],owner_id=event['owner_id'],net_confirmed=True)
    record_event(db,child)

def apply_batch(db,records,commit=False):
    if isinstance(records,dict):records=[records]
    if not isinstance(records,list) or not records:raise LedgerError('nonempty_records_required')
    result={'new':0,'duplicate':0,'committed':False}
    db.execute('BEGIN IMMEDIATE')
    try:
        for record in records:result[register(db,record)]+=1
        validate_balances(db)
        if commit:db.commit();result['committed']=True
        else:db.rollback()
        return result
    except BaseException as exc:
        db.rollback()
        if commit and isinstance(exc,LedgerError) and exc.category=='immutable_record_conflict':
            with db:db.execute('INSERT INTO event_conflicts VALUES(?,?,?,?)',(uuid.uuid4().hex,str(record.get('event_id','record')),exc.category,now()))
        raise

def correct(db,event_id,replacement,commit=False):
    old=get(db,'asset_events','event_id',event_id)
    if old['kind']=='reversal' or db.execute("SELECT 1 FROM asset_events WHERE kind='reversal' AND related_event_id=?",(event_id,)).fetchone():raise LedgerError('already_reversed')
    if replacement.get('event_id')==event_id:raise LedgerError('replacement_needs_new_id')
    db.execute('BEGIN IMMEDIATE')
    try:
        originals=[old]+rows(db,"SELECT * FROM asset_events WHERE related_event_id=? AND kind!='reversal'",(event_id,))
        for original in originals:
            reversal=dict(original);reversal.update(event_id='reversal:'+replacement['event_id']+':'+original['event_id'],kind='reversal',related_event_id=original['event_id'],recorded_at=now(),external_id='reversal:'+replacement['event_id']+':'+original['event_id'],quantity=None,amount=None,cash_account_id=None)
            immutable(db,'asset_events','event_id',reversal)
        register(db,dict(replacement,entity='event',related_event_id=event_id));validate_balances(db)
        if commit:db.commit()
        else:db.rollback()
        return {'reversed':event_id,'replacement':replacement['event_id'],'committed':commit}
    except BaseException:db.rollback();raise

def cost_state(db,lot_id,as_of=None):
    """One lot's remaining cost: share-only adjustments preserve total cost."""
    lot=get(db,'lots','lot_id',lot_id);instrument=get(db,'instruments','instrument_id',lot['instrument_id'])
    quantity=ZERO;cost=ZERO;disposals={};pending_q=ZERO;pending_cost=ZERO
    for e in active_events(db,as_of):
        if e['lot_id']!=lot_id:continue
        q=number(e['quantity'],True,True) or ZERO;amount=number(e['amount'],True);kind=e['kind']
        if kind=='payment':pending_q+=q;pending_cost+=(amount or ZERO)
        elif kind in ('opening','acquire'):
            if kind=='acquire' and pending_q:
                part=min(q,pending_q);paid=pending_cost*part/pending_q;pending_cost-=paid;pending_q-=part
                addition=paid
                if part<q:
                    original=number(lot['original_cost'],True)
                    addition=None if original is None else addition+original*(q-part)/number(lot['original_quantity'])
            else:
                original=number(lot['original_cost'],True)
                addition=q if instrument['asset_class']=='cash' else original*q/number(lot['original_quantity']) if original is not None else None
            quantity+=q;cost=cost+addition if cost is not None and addition is not None else None
        elif kind in ('sell','principal_return','cash_withdrawal','cash_payment'):
            disposed=cost*q/quantity if cost is not None and quantity>0 else None
            disposals[e['event_id']]=disposed
            quantity-=q;cost=cost-disposed if cost is not None and disposed is not None else None
        elif kind=='adjustment':quantity+=q
        elif kind in ('cash_deposit','cash_income'):quantity+=q;cost=quantity if instrument['asset_class']=='cash' else None
    if instrument['asset_class']=='cash':cost=quantity
    return {'quantity':quantity,'remaining_cost':cost,'disposals':disposals}
