"""Three-stage evidence projection. Never writes the financial journal."""
from collections import defaultdict,Counter
from decimal import Decimal
STAGES={'realtime':0,'daily':1,'monthly':2}
CARD={'card_authorization','card_charge','card_authorization_cancel','card_refund','card_payment'}

def binding_key(source,mask):return source+'|'+(mask or '')

def project(index):
    events={};accounts={};unmapped=0
    for sid,s in sorted(index.get('sources',{}).items()):
        if not s.get('active',True):continue
        review=index.get('reviews',{}).get(sid,{})
        verified=review.get('decision')=='reviewed' and review.get('content_hash')==s.get('content_hash') and review.get('parser_version')==s.get('parser_version')
        if review.get('decision')=='excluded' and review.get('content_hash')==s.get('content_hash') and review.get('parser_version')==s.get('parser_version'):continue
        stage='monthly' if s['kind']=='statement' else 'daily' if s.get('stage')=='daily' or '每日' in s.get('original_subject','') else 'realtime'
        for n,r in enumerate(s.get('rows',[])):
            cid=r.get('candidate_id') or sid+':'+str(n)
            binding=index.get('bindings',{}).get(binding_key(sid,r.get('masked_account')),{})
            if binding.get('content_hash')!=s.get('content_hash') or binding.get('parser_version')!=s.get('parser_version'):binding={}
            acct=binding.get('account_id');currency=r['currency'];kind=r.get('event_type','bank_notification')
            # Card lifecycle shares an identity; a refund is a distinct economic event.
            family='card_purchase' if kind in ('card_authorization','card_charge','card_authorization_cancel') else kind if kind in CARD else 'bank_movement'
            ref=(r.get('related_reference') or r.get('reference')) if kind in ('card_authorization_cancel','card_charge') else r.get('reference');key=(s['bank'],binding.get('owner_id'),acct,currency,ref,family) if acct and ref else ('candidate',cid)
            e=dict(candidate_id=cid,source_id=sid,bank=s['bank'],account_id=acct,owner_id=binding.get('owner_id'),currency=currency,
                   amount=r['amount'],date=r['date'],direction=r.get('direction'),event_type=kind,stage=stage,
                   verified=verified,status='pending' if kind=='card_authorization' else 'provisional',
                   transfer_reference=r.get('transfer_reference'),related_reference=r.get('related_reference'),
                   match_status='conflict' if s.get('status')=='conflict' else r.get('match_status'),reference=ref,updated_at=s.get('parsed_at'))
            events.setdefault(key,[]).append(e)
            if not acct:unmapped+=1
            else:accounts.setdefault((s['bank'],acct,currency,binding.get('owner_id')),dict(bank=s['bank'],account_id=acct,currency=currency,owner_id=binding.get('owner_id'),confirmed_balance=None,confirmed_at=None,confirmed_source=None))
        # Only a verified monthly closing figure establishes a confirmed baseline.
        if verified and stage=='monthly' and s.get('status')!='conflict':
            for b in s.get('balances',[]):
                bind=index.get('bindings',{}).get(binding_key(sid,b.get('masked_account')),{})
                if bind.get('content_hash')!=s.get('content_hash') or bind.get('parser_version')!=s.get('parser_version') or not bind.get('account_id') or b.get('closing') is None or not b.get('date'):continue
                k=(s['bank'],bind['account_id'],b['currency'],bind.get('owner_id'));a=accounts.setdefault(k,dict(bank=k[0],account_id=k[1],currency=k[2],owner_id=k[3],confirmed_balance=None,confirmed_at=None,confirmed_source=None))
                if a['confirmed_at']==b['date'] and a['confirmed_balance']!=b['closing']:a['balance_conflict']=True
                if not a['confirmed_at'] or b['date']>a['confirmed_at']:a.update(confirmed_balance=b['closing'],confirmed_at=b['date'],confirmed_source=sid,balance_conflict=False)
    consolidated=[]
    for copies in events.values():
        e=dict(max(copies,key=lambda x:(STAGES[x['stage']],x['verified'],x['date'])));e['sources']=sorted({r['source_id'] for r in copies});kinds={r['event_type'] for r in copies}
        if len({(r['amount'],r['date'],r['currency']) for r in copies})>1 or len({r['direction'] for r in copies if r['direction']!='none'})>1 or any(r['match_status']=='conflict' for r in copies):e['status']='conflict'
        elif 'card_authorization_cancel' in kinds:
            e['status']='conflict' if 'card_charge' in kinds else 'cancelled';e['event_type']='card_authorization_cancel'
        else:
            if 'card_charge' in kinds:e['event_type']='card_charge'
            e['status']='confirmed' if e['verified'] and e['stage']=='monthly' else 'daily_reconciled' if e['verified'] and e['stage']=='daily' else 'pending' if e['event_type']=='card_authorization' else 'provisional'
        e['cash_delta']=None;e['liability_delta']=None;e['income_expense']=None
        if e['status'] not in ('conflict','cancelled'):
            amount=Decimal(e['amount'])
            if e['event_type'] in CARD:
                if e['event_type'] in ('card_charge','card_refund','card_payment'):e['liability_delta']=str(amount if e['event_type']=='card_charge' else -amount)
            elif e['direction'] in ('in','out'):e['cash_delta']=str(amount if e['direction']=='in' else -amount)
        consolidated.append(e)
    transfers=defaultdict(list)
    for e in consolidated:
        if e['transfer_reference'] and e['account_id'] and e['event_type'] not in CARD:transfers[(e['owner_id'],e['currency'],e['transfer_reference'])].append(e)
    for group in transfers.values():
        if len(group)==2 and group[0]['account_id']!=group[1]['account_id'] and group[0]['amount']==group[1]['amount'] and {e['direction'] for e in group}=={'in','out'} and all(e['status']!='conflict' for e in group):
            for e in group:e['classification']='internal_transfer';e['income_expense']='0'
    for k,a in accounts.items():
        rows=[e for e in consolidated if (e['bank'],e['account_id'],e['currency'],e['owner_id'])==k]
        a.update(last_updated_at=max([r['updated_at'] for r in rows if r['updated_at']],default=None),unreconciled_count=sum(r['status'] not in ('confirmed','cancelled') for r in rows),stages=dict(Counter(r['stage'] for r in rows)),estimated_balance=None,completeness='partial',estimate_reason='confirmed_balance_missing')
        if a.get('balance_conflict'):a.update(confirmed_balance=None,estimate_reason='balance_conflict');continue
        if a['confirmed_balance'] is None:continue
        after=[r for r in rows if r['date']>a['confirmed_at']]
        if any(r['status']=='conflict' or r['match_status']=='possible_overlap' for r in after):a['estimate_reason']='unresolved_overlap';continue
        # Closing date includes that day's movements: never apply them again.
        a['estimated_balance']=str(Decimal(a['confirmed_balance'])+sum((Decimal(r['cash_delta']) for r in after if r['cash_delta'] is not None),Decimal(0)))
        a['estimate_reason']='known_notifications_only'
    return dict(accounts=list(accounts.values()),events=consolidated,unmapped_count=unmapped,stages=dict(Counter(r['stage'] for r in consolidated)),ledger_writes=0,
                note='通知為暫估；每日彙整核對；月結經核實才確認餘額。推估只涵蓋已收通知，並非銀行即時餘額。')
