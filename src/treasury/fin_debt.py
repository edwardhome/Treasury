"""Pure Decimal debt projections. Never posts entries or changes paid facts."""
import calendar
from datetime import date,timedelta
from decimal import Decimal,ROUND_HALF_UP,ROUND_DOWN,ROUND_HALF_EVEN
from .fin_core import money,ZERO
from .model import text
from .sync_core import LedgerError

def latest(rows,kind,did,on):
    found=[r for r in rows if r['kind']==kind and r.get('debt_id')==did and r['date']<=on]
    return found[-1] if found else None

def payment_date(rows,p):
    if p['kind']=='debt_allocate':return next(r['bank_date'] for r in rows if r['event_id']==p['payment_id'])
    return p['bank_date']

def current_principal(rows,did,on):
    snapshots=[r for r in rows if r['kind']=='debt_balance' and r['debt_id']==did and r['date']<=on and r.get('verified')]
    intents={r['event_id']:r for r in rows if r['kind']=='refinance_intent'}
    settlements=[r for r in rows if r['kind']=='refinance_settlement' and r['bank_date']<=on]
    draws=[r for r in settlements if intents[r['intent_id']]['new_debt_id']==did]
    if not snapshots and not draws:return None
    anchor=max(enumerate(snapshots),key=lambda item:(item[1]['date'],item[0]))[1] if snapshots else None
    p=money(anchor['principal']) if anchor else ZERO
    start=anchor['date'] if anchor else '0001-01-01'
    for r in rows:
        if r['kind']=='refinance_settlement' and start<r['bank_date']<=on:
            link=intents[r['intent_id']]
            if link['debt_id']==did:p-=money(r['old_principal_paid'])
            if link['new_debt_id']==did:p+=money(r['new_principal'])
        if r.get('debt_id')!=did:continue
        if r['kind'] in ('debt_payment','debt_allocate') and start<payment_date(rows,r)<=on:
            p-=sum((money(a['principal']) for a in r['allocations']),ZERO)
        elif r['kind'] in ('debt_draw','borrow') and start<r['bank_date']<=on:p+=money(r['amount'])
    if p<0:raise LedgerError('fin_negative_principal')
    return p

def due_remaining(rows,due,on):
    used={k:ZERO for k in ('principal','interest','fees')}
    for p in rows:
        if p['kind'] not in ('debt_payment','debt_allocate','refinance_settlement') or payment_date(rows,p)>on:continue
        for a in p.get('allocations',[]):
            if a['due_id']==due['due_id']:
                for k in used:used[k]+=money(a[k])
    return {k:money(due[k])-v for k,v in used.items()}

def outstanding_dues(rows,did,on):
    return sum((sum(due_remaining(rows,r,on).values(),ZERO) for r in rows if r['kind']=='debt_due' and r['debt_id']==did and r['due_date']<=on),ZERO)

def month(d,n,anchor=None):
    total=d.year*12+d.month-1+n;y,m=divmod(total,12);m+=1
    day=anchor or d.day
    return date(y,m,min(day,calendar.monthrange(y,m)[1]))

def business(d,c):
    if c.get('business_rule') not in (None,'none','following'):raise LedgerError('fin_business_rule')
    if c.get('business_rule')=='following':
        holidays=set(c.get('holidays',[]))
        for _ in range(32):
            if d.weekday()<5 and d.isoformat() not in holidays:return d
            d+=timedelta(days=1)
        raise LedgerError('fin_holiday_calendar_invalid')
    return d

def schedule(rows,did,on,scenario=None):
    scenario=scenario or {};c=latest(rows,'debt_contract',did,on)
    if not c:raise LedgerError('fin_debt_required')
    from .liability_editor import profile
    c=profile(rows,c,on)
    p=current_principal(rows,did,on);result=dict(debt_id=did,label=c.get('label','負債'),currency=c['currency'],principal=text(p),maturity=c.get('maturity'),estimated_end=None,actual_end=None,status='未定',rows=[],assumptions=[],regular_payment=c.get('regular_payment'),scenario=scenario,remaining_interest=None)
    from .liabilities import category
    result['liability_category']=category(c)
    rates=[r for r in rows if r['kind']=='debt_rate' and r['debt_id']==did and r['date']<=on and r.get('verified')]
    result['rate']=rates[-1]['rate'] if rates else None
    close=latest(rows,'debt_close',did,on)
    if close:result.update(status='已結清',actual_end=close['date']);return result
    if p is None:return result
    if p==0:result['status']='待結清';return result
    due=[r for r in rows if r['kind']=='debt_due' and r['debt_id']==did]
    # Past confirmed payments and unpaid bank dues remain facts under every scenario.
    for d in sorted((r for r in due if r['due_date']<=on),key=lambda r:r['due_date']):
        rem=due_remaining(rows,d,on);total=sum(rem.values(),ZERO)
        paid={k:money(d[k])-rem[k] for k in rem}
        payment_rows=[dict(date=payment_date(rows,p),**a) for p in rows if p['kind'] in ('debt_payment','debt_allocate','refinance_settlement') and payment_date(rows,p)<=on for a in p.get('allocations',[]) if a['due_id']==d['due_id']]
        paid_day=max((x['date'] for x in payment_rows),default=None)
        closing=current_principal(rows,did,paid_day) if paid_day else None
        opening=closing+paid['principal'] if closing is not None else None
        result['rows'].append(dict(actual=bool(payment_rows),paid={k:text(v) for k,v in paid.items()},payments=payment_rows,date=d['due_date'],installment=d.get('installment'),principal=d['principal'],interest=d['interest'],fees=d['fees'],payment=d['total'],remaining_due=text(total),closing=text(closing),opening=text(opening),source='bank',status='已付' if total==0 else '逾期' if d.get('delinquency_evidence') else '待確認',evidence=d['event_id']))
    if c['method']=='custom':
        remaining=p;interest_total=ZERO
        for d in sorted((x for x in due if x['due_date']>on),key=lambda x:x['due_date']):
            rem=due_remaining(rows,d,on);principal=rem['principal']
            if principal>remaining:result['assumptions'].append('自訂表本金超過已核餘額，待核對');return result
            opening=remaining;remaining-=principal;interest_total+=rem['interest']
            result['rows'].append(dict(date=d['due_date'],installment=d.get('installment'),opening=text(opening),closing=text(remaining),principal=text(principal),interest=text(rem['interest']),fees=text(rem['fees']),payment=text(sum(rem.values(),ZERO)),source='bank',status='銀行應繳',remaining_due=text(sum(rem.values(),ZERO)),evidence=d['event_id']))
        if remaining==0 and result['rows']:result.update(estimated_end=result['rows'][-1]['date'],status='預計可結清',remaining_interest=text(interest_total))
        result['assumptions'].append('自訂表只顯示銀行已知期別；未提供部分不外推')
        return result
    first=date.fromisoformat(c['next_due']) if c.get('next_due') else None
    basis=c.get('basis');method=c['method'];terms=c.get('terms');start_n=int(c.get('next_installment',1))
    balances=[r for r in rows if r['kind']=='debt_balance' and r['debt_id']==did and r['date']<=on and r.get('verified')]
    anchor=max(enumerate(balances),key=lambda item:(item[1]['date'],item[0]))[1] if balances else {}
    snapshot_installment=int(anchor.get('next_installment',start_n))
    if not first or not terms or basis is None or method=='unknown':
        for d in due:
            if d['due_date']>on:result['rows'].append(dict(date=d['due_date'],installment=d.get('installment'),principal=d['principal'],interest=d['interest'],fees=d['fees'],payment=d['total'],opening=None,closing=None,source='bank',status='銀行應繳',remaining_due=d['total'],evidence=d['event_id']))
        return result
    anchor_day=int(c.get('anchor_day',first.day));offset=0
    while business(month(first,offset,anchor_day),c)<=date.fromisoformat(on):offset+=1
    first=month(first,offset,anchor_day);start_n=max(start_n+offset,snapshot_installment)
    count=int(terms)-start_n+1
    if count<=0:return result
    rate_rows=[r for r in rows if r['kind']=='debt_rate' and r['debt_id']==did and r.get('verified')]
    def rate_at(d):
        eligible=[r for r in rate_rows if r['date']<=d.isoformat()]
        return max(ZERO,money(max(eligible,key=lambda r:r['date'])['rate'])+Decimal(str(scenario.get('rate_delta','0')))) if eligible else None
    if rate_at(date.fromisoformat(on)) is None:return result
    q=Decimal(c.get('quantum','1'));mode={'half_up':ROUND_HALF_UP,'down':ROUND_DOWN,'half_even':ROUND_HALF_EVEN}[c.get('rounding','half_up')]
    rounded=lambda x:x.quantize(q,rounding=mode)
    regular=money(c['regular_payment']) if c.get('regular_payment') is not None else None
    initial=p;equal=initial/count;prev=date.fromisoformat(on);interest_total=ZERO;prepaid=False;pre=money(scenario.get('prepayment','0'))
    predate=date.fromisoformat(scenario.get('prepayment_date',first.isoformat()));pre_mode=scenario.get('prepayment_mode','shorten')
    if pre_mode not in ('shorten','reduce'):raise LedgerError('fin_prepayment_mode')
    if pre and predate<prev:raise LedgerError('fin_prepayment_in_past')
    if abs(Decimal(str(scenario.get('rate_delta','0'))))>1:raise LedgerError('fin_scenario_rate')
    result['assumptions']=['情境不寫帳；已核應繳優先；未提供的未來費用假設為零','利率依已知生效／觀測日期延續，未來未公告變動不保證','假日僅按合約提供的日曆順延' if c.get('business_rule')=='following' else '未套用假日順延']
    if pre and basis=='monthly':result['assumptions'].append('月計息情境：本期提前款不回沖本期利息，次期起按剩餘本金計息')
    def annuity(balance,rate,n):
        r=rate/12
        return rounded(balance/n if r==0 else balance*r/(1-(1+r)**(-n)))
    for idx in range(count):
        d=business(month(first,idx,anchor_day),c);opening=p;rate=rate_at(prev)
        if rate is None:break
        pp=min(p,pre) if pre and not prepaid and predate<=d else ZERO
        if basis=='monthly':interest=rounded(p*rate/12)
        else:
            interest=ZERO;cursor=prev
            while cursor<d:
                r=rate_at(cursor)
                if r is None:break
                principal=p-pp if pp and cursor>=predate else p
                interest+=principal*r/(365 if basis=='actual365' else 360);cursor+=timedelta(days=1)
            interest=rounded(interest)
        if pp:
            p-=pp;prepaid=True
            if pre_mode=='reduce':
                regular=annuity(p,rate,count-idx) if method=='annuity' else regular;equal=p/(count-idx)
        known=next((x for x in due if x['due_date']==d.isoformat()),None)
        source='model';fees=ZERO
        if known and not (pp or scenario.get('rate_delta') or (prepaid and pre_mode=='reduce')):
            outstanding=due_remaining(rows,known,on)
            interest=outstanding['interest'];principal=min(p,outstanding['principal']);fees=outstanding['fees'];source='bank'
        elif method=='annuity':
            if regular is None:regular=annuity(p,rate,count-idx)
            principal=min(p,max(regular-interest,ZERO))
            if principal==0 and p>0:result['assumptions'].append('月付不足以攤還本金');break
        elif method=='equal_principal':principal=min(p,rounded(equal))
        elif method=='interest_only':principal=p if idx==count-1 else ZERO
        else:
            result['assumptions'].append('自訂表缺少後續期別');break
        if idx==count-1 and source=='model':principal=p
        p=max(ZERO,p-principal);fee=money(scenario.get('prepayment_fee','0')) if pp else ZERO;fees+=fee
        paid_rows=[dict(date=payment_date(rows,payment),**a) for payment in rows if payment['kind'] in ('debt_payment','debt_allocate') and payment_date(rows,payment)<=on for a in payment['allocations'] if known and a['due_id']==known['due_id']]
        actual_paid={k:text(sum((money(a[k]) for a in paid_rows),ZERO)) for k in ('principal','interest','fees')} if paid_rows else None
        result['rows'].append(dict(actual=False,paid=actual_paid,payments=paid_rows,date=d.isoformat(),installment=start_n+idx,opening=text(opening),principal=text(principal+pp),interest=text(interest),fees=text(fees),payment=text(principal+pp+interest+fees),closing=text(p),source=source,status=('部分已付，餘額應繳' if paid_rows else '銀行應繳') if source=='bank' else '預估',remaining_due=text(sum(due_remaining(rows,known,on).values(),ZERO)) if known else None,evidence=known['event_id'] if source=='bank' else None,prepayment=text(pp)))
        interest_total+=interest;prev=d
        if p==0:result.update(estimated_end=d.isoformat(),status='預計可結清',remaining_interest=text(interest_total));break
    result['regular_payment']=text(regular) if method=='annuity' else c.get('regular_payment')
    forecast=[r for r in result['rows'] if r.get('closing') is not None and not r.get('payments')]
    if method!='annuity' and len(forecast)>1:result['regular_payment']=forecast[-2]['payment']
    return result

def release_summary(schedules,on):
    unresolved=[x for x in schedules if not x.get('actual_end') and not x.get('estimated_end')]
    rows=[];year=int(on[:4]);first=date.fromisoformat(on)
    for s in schedules:
        end=s.get('actual_end') or s.get('estimated_end');payment=s.get('regular_payment')
        if not end or payment is None:continue
        # A last balloon is never treated as a recurring payment.
        start=month(date.fromisoformat(end).replace(day=1),1)
        amount=money(payment)
        months=sum(1 for m in range(1,13) if date(year,m,1)>=start)
        future=sum(1 for n in range(12) if month(first.replace(day=1),n)>=start)
        rows.append(dict(debt_id=s['debt_id'],currency=s['currency'],from_month=start.isoformat()[:7],monthly=text(amount),this_year=text(amount*months),next_12_months=text(amount*future),status='已確認' if s.get('actual_end') else '預計'))
    ends=[s.get('estimated_end') or s.get('actual_end') for s in schedules if s.get('estimated_end') or s.get('actual_end')]
    return dict(overall_end=None if unresolved else max(ends) if ends else None,scheduled_latest=max(ends) if ends else None,unknown_count=len(unresolved),releases=rows)
