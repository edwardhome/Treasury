"""Explicit trust integration through the existing stock model, in the same transaction."""
from .model import register,positions,validate_balances,text,number,ZERO
from .finance import record as holding_record
from .fin_core import facts,lookup
from .sync_core import LedgerError

def sync(db,r):
    kind=r['kind'];owner=r['owner_id'];on=r['date'];aid=r.get('account_id')
    if kind=='trust_buy':
        if r.get('stock_mode')!='create':return
        if r['rights']!='vested':raise LedgerError('fin_trust_rights_not_vested')
        instrument=db.execute('SELECT * FROM instruments WHERE instrument_id=?',(r['instrument_id'],)).fetchone()
        if not instrument or instrument['symbol']!=r['symbol'] or instrument['currency']!=r['currency']:raise LedgerError('fin_trust_instrument_mismatch')
        cost=text(number(r['amount'])+number(r['fees']))
        for x in [dict(entity='lot',lot_id=r['lot_id'],instrument_id=r['instrument_id'],acquired_on=r['acquired_on'],original_quantity=r['quantity'],original_cost=cost,funder_id=owner,history_complete=False),dict(entity='event',event_id='fin:'+r['event_id'],account_id=aid,instrument_id=r['instrument_id'],lot_id=r['lot_id'],kind='acquire',effective_date=on,quantity=r['quantity'],amount=cost,fee=r['fees'],owner_id=owner),dict(entity='allocation',allocation_id='fin:'+r['event_id'],lot_id=r['lot_id'],owner_id=owner,quantity=r['quantity'],effective_date=on)]:register(db,x)
        lot=r
    elif kind in ('trust_unlock','trust_transfer_out','trust_transfer_in'):
        lot=lookup(db,owner,'trust_buy','lot_id',r['lot_id'])
        if not lot or lot.get('stock_mode')!='create':return
        if kind.startswith('trust_transfer_'):
            register(db,dict(entity='event',event_id='fin:'+r['event_id'],account_id=aid,instrument_id=lot['instrument_id'],lot_id=lot['lot_id'],kind='transfer_out' if kind=='trust_transfer_out' else 'transfer_in',effective_date=on,quantity=r['quantity'],transfer_id='fin:'+r['transfer_id'],owner_id=owner))
    else:return
    validate_balances(db)
    fs=facts(db,owner)+[r]
    outgoing=sum((number(x['quantity']) for x in fs if x['kind']=='trust_transfer_out' and x['lot_id']==lot['lot_id']),ZERO)
    incoming=sum((number(x['quantity']) for x in fs if x['kind']=='trust_transfer_in' and x['lot_id']==lot['lot_id']),ZERO)
    unlocked=sum((number(x['quantity']) for x in fs if x['kind']=='trust_unlock' and x['lot_id']==lot['lot_id']),ZERO)
    for (account,lot_id),held in positions(db,on).items():
        if lot_id!=lot['lot_id']:continue
        quantity=held['quantity'];states=[]
        if account==lot['account_id']:
            transit=min(quantity,max(outgoing-incoming,ZERO));available=min(quantity-transit,max(unlocked-outgoing,ZERO));locked=quantity-transit-available
            states=[dict(status=k,quantity=text(v)) for k,v in [('AVAILABLE',available),('TRUST',locked),('IN_TRANSIT',transit)] if v]
        else:states=[dict(status='AVAILABLE',quantity=text(quantity))]
        if not states:states=[dict(status='AVAILABLE',quantity='0')]
        holding_record(db,dict(kind='holding_state',record_id='fin:'+r['event_id']+':'+account,account_id=account,lot_id=lot_id,effective_date=on,states=states),True)
