"""Bank evidence, deterministic matching and coverage atop the shared FIN ledger."""
import json,re
from collections import Counter
from decimal import Decimal
from .fin_core import facts,exists,digest,money,account,encode
from .model import day,text
from .sync_core import LedgerError
KINDS={'bank_source','bank_observation','bank_cash'}
FIELDS=('date','direction','amount','summary','counterparty','balance','opening','closing','interest','fee')
CATALOG=[('玉山銀行','存款'),('台新銀行','薪轉戶'),('台北富邦銀行','交割戶'),('永豐銀行','存款'),('匯豐銀行','產品待辨識'),('LINE Bank','零用錢帳戶'),('郵局','存款'),('中信銀行','存款'),('樂天銀行','存款'),('永豐銀行','信用卡'),('星展銀行','信用卡'),('玉山銀行','信用卡')]

def fingerprint(r):return digest([r['account_id'],r['date'],r['direction'],r['currency'],text(money(r['amount'])),' '.join(r.get('summary','').split())])
def normalize(source,owner,aid=None):
    s=dict(source,owner_id=owner,account_id=aid);s['warnings']=list(s.get('warnings',[]));rows=[]
    if s.get('product') not in ('存款','薪轉戶','交割戶','零用錢帳戶') or s.get('source_type') not in ('notification','statement','manual'):
        s['blocked']=True;s['warnings'].append('產品或來源待辨識；信用卡、信託不得混入銀行存款')
    for i,raw in enumerate(s.get('rows',[]),1):
        r=dict(raw);r['row_no']=int(r.get('row_no',i));r['date']=day(r['date']);r['amount']=text(money(r['amount']));r['currency']=r.get('currency') or 'TWD';r['account_id']=aid
        if r['direction'] not in ('in','out') or not re.fullmatch('[A-Z]{3}',r['currency']):raise LedgerError('bank_direction_currency')
        for key in ('balance','interest','fee'):
            r[key]=text(money(r[key])) if r.get(key) not in (None,'') else None
        r['summary']=str(r.get('summary',''));r['row_key']=digest([s.get('original_id') or s['sha256'],r['row_no']]);rows.append(r)
    if len({r['row_no'] for r in rows})!=len(rows):raise LedgerError('bank_source_row_identity_conflict')
    s['rows']=rows
    if s.get('period'):day(s['period']+'-01')
    # Document periods never come from receipt dates.
    s['periods']=sorted({r['date'][:7] for r in rows}|({s['period']} if s.get('period') else set()))
    for k in ('opening','closing'):s[k]=text(money(s[k])) if s.get(k) is not None else None
    s['reconciliation']=reconcile(s);return s

def reconcile(s):
    if s.get('opening') is None or s.get('closing') is None:return {'status':'待補','expected':None,'difference':None}
    if not s.get('complete') or len({r['currency'] for r in s['rows']})>1:return {'status':'明細不完整','expected':None,'difference':None}
    expected=money(s['opening'])+sum((money(r['amount'])*(1 if r['direction']=='in' else -1) for r in s['rows']),Decimal(0))
    diff=expected-money(s['closing'])
    return {'status':'一致' if diff==0 else '差額待核','expected':text(expected),'difference':text(diff)}

def plan(db,source,reviewed=False,resolutions=None):
    s=dict(source,reconciliation=reconcile(source));resolutions=resolutions or {};owner=s['owner_id'];aid=s.get('account_id')
    fs=facts(db,owner) if exists(db) else [];posted=[r for r in fs if r['kind']=='bank_cash'];links=[r for r in fs if r['kind']=='bank_observation']
    for x in fs:
        if x['kind'] in ('bank_in','bank_out','salary_receipt','expense','card_payment','investment_settlement','transfer_in','transfer_out') and x.get('amount'):
            cash=sum((Decimal(l[0]) for l in db.execute("SELECT amount FROM fin_entries WHERE event_id=? AND category='deposit'",(x['event_id'],))),Decimal(0))
            if cash:posted.append(dict(x,direction='in' if cash>0 else 'out',amount=text(abs(cash)),date=x['bank_date']))
    multiplicity=Counter(fingerprint(r) for r in s['rows']);decisions=[];records=[]
    sid='bank-source-'+digest([owner,aid,s['source_id'],s['sha256']])
    source_date=max([r['date'] for r in s['rows']] or [(s.get('period') or '1970-01')+'-01'])
    base=dict(owner_id=owner,currency='TWD',date=source_date)
    records.append(dict(base,event_id=sid,kind='bank_source',data=s))
    for row in s['rows']:
        r=dict(row);choice=resolutions.get(r['row_key'],{});fp=fingerprint(r);eid='bank-flow-'+digest([owner,aid,s['sha256'],r['row_no']]);reason=None;target=None
        exact=[x for x in links if (x.get('source_sha')==s['sha256'] and x['row_no']==r['row_no'] or x.get('data',{}).get('row_key')==r['row_key']) and x.get('account_id')==aid]
        matches=[x for x in posted if fingerprint(x)==fp]
        near=[x for x in posted if x.get('account_id')==aid and x['date']==r['date'] and x['direction']==r['direction'] and x['currency']==r['currency'] and x['amount']==r['amount']]
        conflicts=[x for x in posted if r.get('summary') and x.get('account_id')==aid and x['date']==r['date'] and x['direction']==r['direction'] and x['currency']==r['currency'] and x.get('summary')==r['summary'] and x['amount']!=r['amount']]
        classification=choice.get('classification') or ('financing' if '不限用途' in r['summary'] else 'unclassified')
        if exact:target=exact[0]['canonical_event_id'];reason='同一來源列重播'
        elif choice.get('link_event_id'):
            target=choice['link_event_id'];reason='人工核對關聯既有流水'
        elif choice.get('distinct_id'):pass
        elif multiplicity[fp]==1 and len(matches)==1:
            target=matches[0]['event_id'];reason='同戶日期方向幣別金額摘要唯一匹配'
        elif len(matches)>0 or multiplicity[fp]>1:
            if not choice.get('distinct_id'):reason='同日同額或匹配不唯一，待核'
        elif near and not choice.get('distinct_id'):reason='同戶同額但摘要不同，待核'
        elif conflicts:reason='同戶同日摘要相同但金額衝突，保留兩邊來源待核'
        if not aid:reason='完整帳戶對應待核；遮罩尾碼不能辨識帳戶'
        elif len({x.get('masked_account') for x in s['rows'] if x.get('masked_account')})>1:reason='同封多帳戶，須分別指定遮罩帳戶與正式帳戶'
        elif not reviewed:reason='預覽待人工核准'
        if s.get('blocked'):reason='整份來源未通過版型或筆數檢查'
        if s['reconciliation']['difference'] not in (None,'0'):reason='期初期末不平，禁止自動調平'
        blocked=reason and reason not in ('同一來源列重播','人工核對關聯既有流水','同戶日期方向幣別金額摘要唯一匹配')
        if not blocked:
            if account(db,aid,owner,r['currency']).get('account_type','bank')!='bank':raise LedgerError('bank_deposit_account_required')
            if target:
                existing=next((x for x in fs if x['event_id']==target),None)
                if not existing or existing.get('account_id')!=aid or existing['currency']!=r['currency'] or existing['bank_date']!=r['date']:raise LedgerError('bank_link_identity')
                cash=sum((Decimal(x[0]) for x in db.execute("SELECT amount FROM fin_entries WHERE event_id=? AND category='deposit'",(target,))),Decimal(0))
                if cash!=money(r['amount'])*(1 if r['direction']=='in' else -1):raise LedgerError('bank_link_cash_mismatch')
            else:
                target=eid;reason='人工確認新流水'
                records.append({**base,**r,'event_id':eid,'kind':'bank_cash','owner_id':owner,'classification':classification,'verified':True,'related_event_id':choice.get('related_event_id'),'transfer_id':choice.get('transfer_id'),'card_id':choice.get('card_id'),'source_reference':sid})
            if not exact:records.append({**base,'event_id':'bank-row-'+digest([sid,r['row_no']]),'kind':'bank_observation','account_id':aid,'currency':r['currency'],'date':r['date'],'canonical_event_id':target,'source_sha':s['sha256'],'source_event_id':sid,'row_no':r['row_no'],'data':r,'reason':reason})
        decisions.append(dict(r,classification=classification,status='待核' if blocked else '已配對' if target!=eid else '可登錄',reason=reason,canonical_event_id=target if not blocked else None))
    issues=[]
    if reviewed and aid and s.get('closing') is not None and s.get('period') and not s.get('blocked') and s['reconciliation']['difference'] in (None,'0'):
        import calendar
        y,m=map(int,s['period'].split('-'));on=s['period']+'-%02d'%calendar.monthrange(y,m)[1]
        a=next((x for x in fs if x['kind']=='account' and x['account_id']==aid),None)
        if not a or a.get('account_type','bank')!='bank':raise LedgerError('bank_deposit_account_required')
        old=[x for x in fs if x['kind']=='deposit_snapshot' and x.get('account_id')==aid and x['date']==on and x.get('verified')]
        if any(x['balance']!=s['closing'] for x in old):issues.append('已核期末餘額衝突；保留兩邊來源，不覆寫')
        elif not old:records.append({**base,'event_id':'bank-balance-'+digest([sid,on]),'kind':'deposit_snapshot','account_id':aid,'balance':s['closing'],'verified':True,'details_complete':bool(s['complete']),'available':None,'date':on,'currency':a['currency']})
    return dict(source=s,decisions=decisions,records=records,pending=sum(r['status']=='待核' for r in decisions)+len(issues),issues=issues,posted=False)

def validate(db,r):
    if r['kind']=='bank_source':
        if r['data']['owner_id']!=r['owner_id']:raise LedgerError('bank_source_owner')
        return []
    if account(db,r.get('account_id'),r['owner_id'],r['currency']).get('account_type','bank')!='bank':raise LedgerError('bank_deposit_account_required')
    if r['kind']=='bank_observation':
        target=next((x for x in facts(db,r['owner_id']) if x['event_id']==r['canonical_event_id']),None)
        if not target or target.get('account_id')!=r['account_id'] or target['currency']!=r['currency']:raise LedgerError('bank_link_identity')
        value=money(r['data']['amount'])*(1 if r['data']['direction']=='in' else -1)
        cash=sum((Decimal(x[0]) for x in db.execute("SELECT amount FROM fin_entries WHERE event_id=? AND category='deposit'",(r['canonical_event_id'],))),Decimal(0))
        if cash!=value or target['bank_date']!=r['date']:raise LedgerError('bank_link_cash_mismatch')
        return []
    value=money(r['amount'])*(1 if r['direction']=='in' else -1)
    if r['direction'] not in ('in','out') or not r.get('verified'):raise LedgerError('bank_cash_unverified')
    c=r.get('classification');category={'financing':'financing_unallocated','unclassified':'unidentified_inflow' if value>0 else 'unallocated_payment','salary':'salary_income'}.get(c)
    if c=='salary' and value<=0:raise LedgerError('bank_salary_direction')
    if c=='internal_transfer':
        if not r.get('transfer_id'):raise LedgerError('bank_transfer_link_required')
        category='transfer:'+r['transfer_id']
        for p in facts(db,r['owner_id']):
            if p['kind']=='bank_cash' and p.get('transfer_id')==r['transfer_id']:
                if p['currency']!=r['currency'] or p['account_id']==r['account_id'] or p['direction']==r['direction'] or p['amount']!=r['amount']:raise LedgerError('bank_transfer_mismatch')
    if c=='card_payment':
        if value>=0 or not r.get('card_id'):raise LedgerError('bank_card_link_required')
        category='card:'+r['card_id']
    if c=='investment_settlement':
        trade=db.execute('SELECT * FROM asset_events WHERE event_id=?',(r.get('related_event_id'),)).fetchone()
        if not trade or trade['owner_id']!=r['owner_id'] or trade['currency']!=r['currency']:raise LedgerError('bank_trade_link_required')
        if any(x.get('related_event_id')==r.get('related_event_id') or x.get('trade_event_id')==r.get('related_event_id') for x in facts(db,r['owner_id'])):raise LedgerError('bank_trade_already_matched')
        if trade['cash_account_id']:raise LedgerError('bank_trade_already_has_cash_ledger')
        category='investment_settlement:'+r['related_event_id']
    if not category:raise LedgerError('bank_classification_invalid')
    return [dict(category='deposit',amount=text(value),account_id=r['account_id'],currency=r['currency']),dict(category=category,amount=text(-value),account_id=None,currency=r['currency'])]

def months(start,end):
    y,m=map(int,start.split('-'));result=[]
    while '%04d-%02d'%(y,m)<=end and len(result)<1200:
        result.append('%04d-%02d'%(y,m));m+=1
        if m==13:y+=1;m=1
    return result

def coverage(db,scope,on,previews=()):
    fs=facts(db,None if scope=='all' else scope,on) if exists(db) and scope!='unassigned' else []
    sources=[]
    byid={r['event_id']:r for r in fs}
    for r in fs:
        if r['kind']!='bank_source':continue
        decisions=[]
        for link in fs:
            if link['kind']=='bank_observation' and link['source_event_id']==r['event_id']:
                target=byid.get(link['canonical_event_id'],{})
                decisions.append(dict(link['data'],classification=target.get('classification',target.get('kind','待確認')),reason=link['reason'],canonical_event_id=link['canonical_event_id']))
        sources.append(dict(r['data'],approved=True,decisions=decisions))
    sources += [dict(p['source'],approved=False,decisions=p.get('decisions',[])) for p in previews if scope!='unassigned' and (scope=='all' or p['source']['owner_id']==scope)]
    unique={}
    for s in sources:
        if any(x>on[:7] for x in s.get('periods',[])):continue
        key=(s['owner_id'],s.get('account_id'),s['source_id'],s['sha256'])
        if key not in unique or s.get('approved'):unique[key]=s
    groups={}
    accounts={r['account_id']:r for r in fs if r['kind'] in ('account','account_update') and r.get('account_type','bank')=='bank'}
    for a in accounts.values():groups[(a['owner_id'],a.get('institution','待確認'),a.get('product','存款'),a['account_id'],a['currency'])]=[]
    for s in unique.values():
        currencies={r['currency'] for r in s['rows']} or {'TWD'}
        for c in currencies:
            masks={r.get('masked_account') for r in s['rows'] if r['currency']==c} if not s.get('account_id') else {None}
            for mask in masks or {None}:
                part=dict(s,rows=[r for r in s['rows'] if r['currency']==c and (s.get('account_id') or r.get('masked_account')==mask)])
                key=s.get('account_id') or ('unmapped:'+mask if mask else None)
                groups.setdefault((s['owner_id'],s.get('institution','待確認'),s.get('product','存款'),key,c),[]).append(part)
    output=[]
    for (owner,bank,product,aid,currency),ss in groups.items():
        rs=[dict(r,source_id=s['source_id'],source_type=s['source_type'],received_at=s.get('received_at'),verified=s.get('approved',False)) for s in ss for r in s['rows'] if r['currency']==currency]
        periods=sorted({m for s in ss for m in s.get('periods',[])})
        snaps=[r for r in fs if r['kind']=='deposit_snapshot' and r.get('account_id')==aid and r.get('verified')]
        snap=snaps[-1] if snaps else None
        fields={}
        for k in FIELDS:
            samples=[(s.get(k),s.get('approved',False)) for s in ss] if k in ('opening','closing') else [(r.get(k),r['verified']) for r in rs]
            fields[k]='已驗證' if any(v is not None and v!='' and ok for v,ok in samples) else '僅有樣本' if any(v is not None and v!='' for v,ok in samples) else '待補'
        output.append(dict(owner_id=owner,institution=bank,product=product,account_id=aid,alias=accounts.get(aid,{}).get('alias','帳戶對應待核'+(' · '+aid[9:] if aid and aid.startswith('unmapped:') else '')),currency=currency,last_transaction=max([r['date'] for r in rs] or [None]),balance=snap['balance'] if snap else None,balance_as_of=snap['date'] if snap else None,months=periods,missing_months=[m for m in months(periods[0],on[:7]) if m not in periods] if periods else [],pending=sum(len(s['rows']) if not s.get('approved') else 0 for s in ss),fields=fields,rows=rs,sources=[dict(source_id=s['source_id'],source_type=s['source_type'],received_at=s.get('received_at'),periods=s.get('periods',[]),status='已驗證' if s.get('approved') else '僅有樣本',warnings=s.get('warnings',[]),reconciliation=s['reconciliation'],decisions=s.get('decisions',[]),parser_version=s.get('parser_version')) for s in ss]))
    return dict(scope=scope,as_of=on,accounts=output,missing=[dict(institution=b,product=p,status='待補' if p!='信用卡' else '不適用',note='信用卡走 CARD 流程；非存款流水' if p=='信用卡' else '尚無可驗證附件；主信箱線索不等於此帳本已接入') for b,p in CATALOG if not any(x['institution']==b and x['product']==p for x in output)])
