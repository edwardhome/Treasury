"""Broker settlement evidence; no orders, guessed due dates or bank postings."""
from .analytics import inputs, put_input, fingerprint
from .model import number, text, ZERO, day
from .sync_core import LedgerError


def capture(db, account, rows, checked_at):
    policy = db.execute('SELECT * FROM account_policies WHERE account_id=?', (account,)).fetchone()
    if not policy or not policy['baseline_confirmed']:
        raise LedgerError('confirmed_opening_required')
    count = 0
    with db:
        for raw in rows:
            if raw.get('total_settlement_amount') is None:
                continue  # API's empty day is not a zero receivable.
            r = dict(raw)
            day(r['source_date']); day(r['due_date'])
            if r.get('currency') != 'TWD':
                raise LedgerError('settlement_currency_unsupported')
            if any(r.get(k) is None for k in ('buy_value','sell_value','total_fee','total_tax')):
                raise LedgerError('settlement_components_missing')
            net = number(r['total_settlement_amount'], signed=True)
            if number(r['sell_value'])-number(r['buy_value'])-number(r['total_fee'])-number(r['total_tax']) != net:
                raise LedgerError('settlement_components_mismatch')
            key = fingerprint([account,r['source_date'],r['currency']])
            previous = [p for p in inputs(db,'broker_settlement') if p.get('group_key')==key]
            previous = previous[-1] if previous else None
            if previous and previous['evidence']==r:
                continue
            # Before a verified opening, historic sales must not change historic holdings.
            effective = max(r['source_date'],policy['start_day'])
            from .trade_history import report_history
            history=report_history(db,dict(scope_id='all',as_of=checked_at[:10]))
            trades=[t for t in history['rows'] if t['account_id']==account and t['date']==r['source_date'] and t['status'] not in ('conflict','unsupported_type')]
            matched=all(sum((number(t['amount']) for t in trades if t['side']==side),ZERO)==number(r[field]) for side,field in [('BUY','buy_value'),('SELL','sell_value')])
            record = dict(matched_trade_ids=[t['id'] for t in trades] if matched else [],trade_match='matched' if matched else 'pending',record_id='broker-settlement-'+fingerprint([key,r,previous['record_id'] if previous else None]), kind='broker_settlement',
                          scope=policy['owner_id'] or 'all', account_id=account, group_key=key,
                          effective_at=effective+'T13:30:00+08:00', checked_at=checked_at,
                          currency=r['currency'], amount=text(net), evidence=r)
            if previous:record['supersedes']=previous['record_id']
            put_input(db,record);count+=1
    return count


def reconcile(db, scope, on):
    """Replace same-account/day fill receivables as one net group, never allocate fees."""
    legacy=inputs(db,'settlement',scope,on)
    groups=[];covered=set()
    for r in inputs(db,'broker_settlement',scope,on):
        e=r['evidence']; candidates=[];blocked=False
        for p in legacy:
            if p.get('account_id')!=r['account_id'] or p.get('currency','TWD')!=r['currency'] or p['effective_at'][:10]!=e['source_date']:continue
            # An already-cleared legacy amount needs explicit reconciliation, not revival.
            if p.get('settled_at'):blocked=True
            candidates.append(p)
        # API itself is the authority for the complete day's net amount.
        # Same broker/day legacy entries are all covered, including multiple fills.
        if blocked:
            status='既有交割已結清，API 差異待核'
        else:
            covered.update(p['record_id'] for p in candidates)
            status='交割日已過，銀行入帳待核' if e['due_date']<on else '預計交割'
        links=[]
        for match in inputs(db,'settlement_receipt',scope,on):
            if match['group_key']==r['group_key']:links.append(match)
        received=sum((number(p['amount'],signed=True) for p in links),ZERO)
        net=number(r['amount'],signed=True)
        if any(p.get('due_date')!=e['due_date'] for p in links) or len({p['bank_account_id'] for p in links})>1 or received and (received*net<0 or abs(received)>abs(net)):
            status='銀行入帳差額待核';received=ZERO
        remaining=net-received
        if not blocked and received:status='已核對入帳' if remaining==0 else '部分入帳，餘額待核'
        groups.append(dict(r,status=status,active=not blocked,bank_verification_due=bool(not blocked and remaining and e['due_date']<on),received=text(received),remaining=text(remaining),
                           covered_records=[p['record_id'] for p in candidates],bank_account=links[0]['bank_account_id'] if links else None))
    return groups,[r for r in legacy if r['record_id'] not in covered]


def validate(db,r):
    policy=db.execute('SELECT * FROM account_policies WHERE account_id=?',(r['account_id'],)).fetchone()
    if not policy or r['scope']!=(policy['owner_id'] or 'all'):raise LedgerError('settlement_owner_mismatch')
    if r['kind']=='broker_settlement':
        e=r['evidence'];day(e['source_date']);day(e['due_date'])
        if e['currency']!=r['currency']:raise LedgerError('settlement_currency_mismatch')
        if r['group_key']!=fingerprint([r['account_id'],e['source_date'],r['currency']]):raise LedgerError('settlement_group_identity')
        if number(e['sell_value'])-number(e['buy_value'])-number(e['total_fee'])-number(e['total_tax'])!=number(r['amount'],signed=True):raise LedgerError('settlement_components_mismatch')
        if e.get('source')!='fubon_settlement_query':raise LedgerError('settlement_source_required')
        if number(r['amount'],signed=True)!=number(e['total_settlement_amount'],signed=True):raise LedgerError('settlement_amount_mismatch')
    else:
        from .fin_core import facts, account, signed
        if r.get('verified') is not True:raise LedgerError('settlement_receipt_verification_required')
        account(db,r['bank_account_id'],r['scope'],r['currency'])
        day(r['due_date'])
        if r['group_key']!=fingerprint([r['account_id'],day(r['source_date']),r['currency']]):raise LedgerError('settlement_group_identity')
        if r['effective_at'][:10]<r['source_date']:raise LedgerError('settlement_receipt_precedes_trade')
        flow=next((p for p in facts(db,r['scope']) if p['event_id']==r['bank_event_id']),None)
        if not flow or flow.get('kind') not in ('bank_in','bank_out','bank_cash') or flow.get('account_id')!=r['bank_account_id'] or flow['currency']!=r['currency'] or flow['bank_date']!=r['effective_at'][:10]:raise LedgerError('settlement_bank_evidence_required')
        if any(p.get('bank_flow_id')==r['bank_event_id'] or r['bank_event_id'] in p.get('bank_flow_ids',[]) or p.get('receipt_id')==r['bank_event_id'] or p.get('payment_id')==r['bank_event_id'] for p in facts(db,r['scope'])):raise LedgerError('settlement_bank_flow_already_allocated')
        value=sum((signed(row[0]) for row in db.execute("SELECT amount FROM fin_entries WHERE event_id=? AND category='deposit'",(r['bank_event_id'],))),ZERO)
        if value!=number(r['amount'],signed=True) or not value:raise LedgerError('settlement_receipt_amount_mismatch')
        if any(p['bank_event_id']==r['bank_event_id'] and p['record_id']!=r['record_id'] for p in inputs(db,'settlement_receipt')):raise LedgerError('settlement_receipt_already_used')
        # Bank-first is allowed as evidence. It affects no receivable until a group exists.
    return r


def report(db,scope,on):
    groups,_=reconcile(db,scope,on)
    return dict(groups=groups,as_of=on,bank_verification_count=sum(r['bank_verification_due'] for r in groups),receivable=text(sum((number(r['remaining'],signed=True) for r in groups if r['active'] and number(r['remaining'],signed=True)>0),ZERO)),
                note='券商交割淨額不等於可用存款；僅銀行實際入帳佐證可沖銷。費稅保留日彙總，不分攤成交。')
