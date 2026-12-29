"""Retain the v2 query-only sync engine and its immutable fill identities."""
import uuid
from .sync_core import sync_account,ensure_account,now
from .model import get,rows

def synchronize(db,account_id,start,end,broker):
    account=get(db,'accounts','account_id',account_id)
    if account['broker']!='fubon':
        from .sync_core import LedgerError
        raise LedgerError('only_fubon_live_adapter_enabled')
    ensure_account(db,account_id,'fubon',account['alias'],broker.identity_hash)
    result=sync_account(db,account_id,start,end,broker.history,broker.holdings,already_locked=True)
    # Do not invent cost lots or beneficial ownership from account registration.
    # Fills remain in their canonical query ledger until the user links a lot.
    with db:
        for fill in rows(db,'SELECT id FROM fills WHERE account_id=?',(account_id,)):
            review_id='fill-lot:'+account_id+':'+str(fill['id'])
            if not db.execute('SELECT 1 FROM reviews WHERE review_id=?',(review_id,)).fetchone():
                db.execute('INSERT INTO reviews VALUES(?,?,?,?,?,?,?)',(review_id,account_id,None,None,'fill_needs_explicit_lot_and_ownership','pending',now()))
    return result

def link_fill(db,fill_id,lot_id,owner_id=None,commit=False):
    import hashlib,json
    from .model import apply_batch,number,text
    from .sync_core import LedgerError
    fill=get(db,'fills','id',fill_id);lot=get(db,'lots','lot_id',lot_id);instrument=get(db,'instruments','instrument_id',lot['instrument_id'])
    if instrument['symbol']!=fill['symbol'] or instrument['currency']!='TWD':raise LedgerError('fill_lot_instrument_mismatch')
    key=hashlib.sha256(json.dumps([fill[k] for k in ('account_id','day','symbol','side','order_no','filled_no')]).encode()).hexdigest()
    net=number(fill['net'],True,True)
    amount=abs(net) if net is not None else number(fill['price'])*fill['shares']
    records=[{'entity':'source','source_id':'broker-fubon','kind':'broker','label':'富邦唯讀成交'},
             {'entity':'event','event_id':'fill:'+key,'external_id':key,'account_id':fill['account_id'],'instrument_id':instrument['instrument_id'],'lot_id':lot_id,'kind':'acquire' if fill['side']=='B' else 'sell','effective_date':fill['day'],'quantity':str(fill['shares']),'amount':text(amount),'currency':'TWD','fee':fill['fee'],'tax':fill['tax'],'net_confirmed':net is not None,'source_id':'broker-fubon','owner_id':owner_id}]
    result=apply_batch(db,records,commit)
    if commit:
        with db:db.execute("UPDATE reviews SET status='resolved',lot_id=?,event_id=? WHERE review_id=?",(lot_id,'fill:'+key,'fill-lot:'+fill['account_id']+':'+str(fill_id)))
    return result
