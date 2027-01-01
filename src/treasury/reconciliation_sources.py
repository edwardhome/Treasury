"""Read-only FIN/CARD and bank evidence bridge; no inferred identity or balance."""
import json
import sqlite3
from collections import Counter
from decimal import Decimal
from .storage import connect
from .paths import check_path
from .review_editor import fingerprint
from .account_reconciliation import now, instant


def key(owner, account, kind, currency='TWD'):
    return fingerprint([owner,account,currency,kind])


def definition(owner, acct, kind, label, group=None, level='single'):
    return dict(id=key(owner,acct,kind),owner_id=owner,account_id=acct,currency='TWD',kind=kind,
                label=label,group=group or acct,level=level)


def owners(paths):
    if not paths.db.exists():
        return []
    db=connect(paths.db,readonly=True)
    try:
        return [dict(id=r[0],label=r[1]) for r in db.execute('SELECT party_id,name FROM parties ORDER BY party_id')]
    finally:
        db.close()


def canonical(rows):
    """Only explicit identity merges sources. Conflicts remain pending."""
    groups={}
    for r in rows:
        groups.setdefault(r['identity'],[]).append(r)
    out=[]
    for identity, rr in sorted(groups.items()):
        r=dict(max(rr,key=lambda x:x.get('rank',0)))
        signatures={(x.get('delta'),x.get('at') or x.get('date')) for x in rr}
        r['sources']=sorted({s for x in rr for s in x.get('sources',[])})
        if len(signatures)>1:
            r.update(effective=False,ambiguous=True,reason='source_conflict')
        out.append(r)
    return out


def match_atm(rows):
    """A setup is not a withdrawal. Require a unique linked success and validity."""
    result=[]
    for r in rows:
        if r.get('kind')!='atm_success':
            continue
        setups=[s for s in rows if s.get('kind')=='atm_setup' and s.get('account')==r.get('account')
                and s.get('reference') and s['reference']==r.get('reference')
                and s.get('amount') and s.get('valid_from') and s.get('valid_until') and r.get('at')
                and instant(s['valid_from'])<=instant(r['at'])<=instant(s['valid_until'])]
        successes=[s for s in rows if s.get('kind')=='atm_success' and s.get('account')==r.get('account') and s.get('reference')==r.get('reference')]
        unique={fingerprint(s) for s in setups}
        identity_times={s.get('at') for s in successes}
        if len(unique)==1 and len(identity_times)==1:
            result.append(dict(r,delta=str(-abs(Decimal(setups[0]['amount']))),effective=True,
                               identity=fingerprint([r['account'],r['reference'],'withdrawal'])))
        else:
            result.append(dict(r,delta=None,effective=False,reason='atm_match_incomplete',identity=fingerprint(r)))
    return canonical(result)


def load(paths):
    accounts, flows, known_refs, balances={}, {}, {}, []
    def add(a):
        accounts.setdefault(a['id'],a)
    def flow(k,r):
        flows.setdefault(k,[]).append(r)
    people=owners(paths)
    if paths.db.exists():
        from .fin_core import facts
        db=connect(paths.db,readonly=True)
        try:
            tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if 'fin_accounts' in tables:
                for r in db.execute('SELECT owner_id,account_id,currency,payload FROM fin_accounts'):
                    p=json.loads(r[3])
                    if r[2]=='TWD' and p.get('account_type','bank') in ('bank','cash','deposit'):
                        add(definition(r[0],r[1],'book',p.get('alias') or r[1]))
                ff=facts(db)
                byid={r['event_id']:r for r in ff}
                for r in ff:
                    if r.get('currency')!='TWD':continue
                    if r['kind'] in ('debt_contract','debt_balance','debt_profile'):
                        acct='debt:'+r['debt_id'];add(definition(r['owner_id'],acct,'loan_principal',r.get('label') or '貸款 '+r['debt_id']))
                    elif r['kind']=='card_balance':
                        acct='card:'+r['card_id'];add(definition(r['owner_id'],acct,'card_debt',r.get('label') or '信用卡 '+r['card_id']))
                for e in db.execute('SELECT event_id,line_no,account_id,category,amount,currency FROM fin_entries ORDER BY event_id,line_no'):
                    r=byid.get(e[0])
                    if not r or e[5]!='TWD' or r['kind'] in ('deposit_snapshot','debt_balance','card_balance'):continue
                    category=e[3]
                    if category=='deposit':
                        acct,kind,delta=e[2],'book',e[4]
                    elif category.startswith('debt:') or category.startswith('card:'):
                        acct,kind,delta=category,('loan_principal' if category.startswith('debt:') else 'card_debt'),str(-Decimal(e[4]))
                        add(definition(r['owner_id'],acct,kind,category))
                    else:continue
                    k=key(r['owner_id'],acct,kind)
                    ref=r.get('bank_id') or r.get('source_reference')
                    if ref:known_refs[(r['owner_id'],acct,ref)]=(delta,r.get('bank_date') or r['date'])
                    flow(k,dict(identity='formal:'+e[0]+':'+str(e[1]),delta=delta,date=r.get('bank_date') or r['date'],
                                at=r.get('posted_at'),effective=True,kind=r['kind'],sources=['正式帳務'],rank=3,
                                reference=ref))
        finally:
            db.close()
    # Screenshot observations remain candidates, NEVER anchors.
    path=paths.imports/'balance-preview.json'
    if path.exists():
        check_path(path,False)
        if path.is_symlink() or path.stat().st_size>1024*1024:raise ValueError('invalid_candidates')
        data=json.loads(path.read_text())
        parents={p for r in data.get('observations',[]) for p in r.get('aggregate_parents',[])}
        for r in data.get('observations',[]):
            if r.get('product')!='bank' or r.get('currency')!='TWD':continue
            acct=r.get('account_id') or 'candidate:'+r['scope_key']
            a=definition(r['owner_id'],acct,'book',r['label'],
                         'candidate:'+(r.get('aggregate_parents') or [r['scope_key']])[0],
                         'child' if r.get('aggregate_parents') else 'aggregate' if r['scope_key'] in parents else 'single')
            # A catalog candidate carries no numeric value into the estimate.
            add(a)
    from .bank_history import load as bank_load
    from .bank_reconciliation import project
    index=bank_load(paths)
    from .account_reconciliation import read
    state=read(paths)
    candidate_bindings={}
    rules={b['id']:b for b in state['bindings']}
    # Explicit bank + masked account mapping is reusable for future mail. Empty
    # identifiers cannot be mapped automatically across unrelated notifications.
    for sid,s in index.get('sources',{}).items():
        if not s.get('active',True) or s.get('product') not in ('bank','card'):continue
        for row in s.get('rows',[])+s.get('balances',[])+s.get('atm_evidence',[]):
            mask=row.get('masked_account')
            if not mask or row.get('currency')!='TWD':continue
            bid=fingerprint([s['bank'],s.get('product'),mask,row['currency']])
            b=candidate_bindings.setdefault(bid,dict(id=bid,bank=s['bank'],product=s.get('product'),
                masked_account=mask,currency=row['currency'],count=0,mapped=bid in rules))
            b['count']+=1
            rule=rules.get(bid)
            if rule:
                index.setdefault('bindings',{})[sid+'|'+mask]=dict(owner_id=rule['owner_id'],account_id=rule['account_id'],
                    content_hash=s['content_hash'],parser_version=s.get('parser_version'))
    strong_groups={}
    for sid,s in index.get('sources',{}).items():
        for row in s.get('rows',[]):
            bind=index.get('bindings',{}).get(sid+'|'+(row.get('masked_account') or ''),{})
            if not bind.get('account_id') or bind.get('content_hash')!=s.get('content_hash') or bind.get('parser_version')!=s.get('parser_version'):continue
            group=(s['bank'],bind.get('owner_id'),bind['account_id'],row['currency'],row['date'],row['amount'],row.get('direction'))
            strong_groups.setdefault(group,[]).append(row)
    for group in strong_groups.values():
        if all(r.get('reference') for r in group):
            for r in group:
                if r.get('match_status')=='possible_overlap':r['match_status']='pending'
    projection=project(index)
    for a in state['accounts']:add(a)
    for r in projection['events']:
        owner,acct=r.get('owner_id'),r.get('account_id')
        if not owner or not acct or r['currency']!='TWD' or index['sources'].get(r['source_id'],{}).get('product') not in ('bank','card'):continue
        card=r['event_type'].startswith('card_')
        kind='card_debt' if card else 'book'
        a=definition(owner,acct,kind,acct);add(a)
        delta=r.get('liability_delta') if card else r.get('cash_delta')
        matched=known_refs.get((owner,acct,r.get('reference')))
        if matched and delta is not None and Decimal(matched[0])==Decimal(delta) and matched[1]==r['date']:continue
        possible=bool(matched) or any(x.get('date')==r['date'] and x.get('delta')==delta
            and not (x.get('reference') and r.get('reference')) for x in flows.get(a['id'],[]) if x.get('rank')==3)
        effective=bool(delta is not None and r.get('candidate_id') and r['status'] not in ('pending','conflict','cancelled')
                       and r.get('match_status') not in ('possible_overlap','conflict') and not possible)
        # Missing explicit posting time keeps boundary-day rows pending.
        identity=fingerprint([owner,acct,r['currency'],r.get('reference') or r['candidate_id'],
                              'card_purchase' if r['event_type'] in ('card_charge','card_authorization','card_authorization_cancel') else r['event_type']])
        flow(a['id'],dict(identity='bank:'+identity,date=r['date'],at=None,delta=delta,effective=effective,
                          ambiguous=possible or r['status']=='conflict',kind=r['event_type'],
                          reason='possible_overlap' if possible else r['status'],sources=['銀行郵件 · '+r['bank']],rank=1))
    atm_rows=[]
    for sid,s in index.get('sources',{}).items():
        if not s.get('active',True) or s.get('status')=='conflict':continue
        for e in s.get('atm_evidence',[]):
            bind=index.get('bindings',{}).get(sid+'|'+(e.get('masked_account') or ''),{})
            if not bind.get('account_id') or e.get('currency')!='TWD':continue
            a=definition(bind['owner_id'],bind['account_id'],'book',bind['account_id']);add(a)
            atm_rows.append(dict(e,account=a['id'],sources=['台新無卡提款通知'],date=e['at'][:10] if e.get('at') else None))
    for e in match_atm(atm_rows):
        if e.get('effective') and any(x.get('reference')==e.get('reference') for x in flows.get(e['account'],[]) if x.get('reference')):
            e.update(effective=False,ambiguous=True,reason='possible_overlap')
        flow(e['account'],e)
    for r in projection['accounts']:
        if r.get('confirmed_balance') is not None:
            balances.append(dict(account_key=key(r['owner_id'],r['account_id'],'book',r['currency']),
                                 date=r['confirmed_at'],amount=r['confirmed_balance']))
    card_parents={a['account_id'].rsplit(':',1)[0] for a in accounts.values()
                  if a['kind']=='card_debt' and a['account_id'].startswith('card:') and a['account_id'].count(':')>1}
    for a in accounts.values():
        if a['kind']=='card_debt' and a['account_id'] in card_parents:a.update(level='aggregate',group=a['account_id'])
        elif a['kind']=='card_debt' and a['account_id'].rsplit(':',1)[0] in card_parents:
            a.update(level='child',group=a['account_id'].rsplit(':',1)[0])
    sources=[s for s in index.get('sources',{}).values() if s.get('active',True)]
    stats={}
    for s in sources:
        st=stats.setdefault(s['bank'],dict(received=0,parsed=0,rows=0,reviewed=0,balance_rows=0))
        st['received']+=1;st['parsed']+=bool(s.get('rows'));st['rows']+=len(s.get('rows',[]));st['balance_rows']+=len(s.get('balances',[]))
    for r in projection['events']:
        if r.get('verified'):stats[r['bank']]['reviewed']+=1
    runs=[r for r in index.get('runs',[]) if r.get('action') in ('poll','scan')]
    last=next((r.get('finished_at') for r in reversed(runs) if r.get('status')=='ok'),None)
    stale=not last or (instant(now())-instant(last)).total_seconds()>900
    return dict(accounts=sorted(accounts.values(),key=lambda a:a['id']),owners=[r['id'] for r in people],
                flows={k:canonical(v) for k,v in sorted(flows.items())},balances=balances,
                freshness=dict(last_success=last,status=runs[-1].get('status') if runs else 'missing',stale=stale),
                binding_candidates=list(candidate_bindings.values()),
                coverage=dict(banks=stats,unmapped=projection['unmapped_count'],
                              effective=sum(f.get('effective',False) for rr in flows.values() for f in rr),
                              note='已解析不等於已核對；未綁定帳戶、同日順序與疑似重複均不自動加減餘額。'))
