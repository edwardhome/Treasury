"""Counterfactual tracking only; never writes to holdings, fills or cash journals."""
import json
from decimal import Decimal,ROUND_FLOOR
from .analytics import inputs,encoded,stamp
from .model import get,number,text,ident,day,ZERO,rows
from .sync_core import LedgerError,now

def cases(db,scope='all'):
    query='SELECT c.* FROM comparison_cases c JOIN (SELECT case_id,max(revision) r FROM comparison_cases GROUP BY case_id) x ON x.case_id=c.case_id AND x.r=c.revision'
    return [dict(r,**{'data':json.loads(r['payload'])}) for r in db.execute(query) if scope=='all' or r['scope']==scope]

def create_case(db,record,commit=False):
    r=dict(record);case_id=ident(r['case_id']);scope=r.get('scope','all');links=r['links']
    if not links:raise LedgerError('comparison_sale_links_required')
    if r.get('status','active') not in ('active','stopped','archived'):raise LedgerError('comparison_status_invalid')
    if r.get('status') in ('stopped','archived') and not r.get('end'):raise LedgerError('comparison_end_required')
    if r.get('end'):day(r['end'])
    r.setdefault('status','active');r.setdefault('benchmark','0050');r.setdefault('currency','TWD')
    # Fee assumptions must be deliberate, including zero.
    number(r['buy_fee_rate']);number(r['minimum_buy_fee'])
    existing=next((c for c in cases(db) if c['case_id']==case_id),None)
    if existing and existing['data']==r:return {'case_id':case_id,'revision':existing['revision'],'duplicate':True}
    if existing and not r.get('revision_reason'):raise LedgerError('comparison_revision_reason_required')
    ids=set()
    for link in links:
        if link['event_id'] in ids:raise LedgerError('duplicate_sale_link')
        ids.add(link['event_id']);sale=get(db,'asset_events','event_id',link['event_id']);q=number(link['quantity'])
        if sale['kind']!='sell' or q<=0:raise LedgerError('verified_sale_required')
        if scope!='all' and sale['owner_id']!=scope:raise LedgerError('sale_scope_not_explicit')
        if sale['fee'] is None or sale['tax'] is None or sale['amount'] is None:raise LedgerError('sale_costs_must_be_known')
        allocated=ZERO
        for c in cases(db):
            if c['case_id']==case_id:continue
            allocated+=sum((number(l['quantity']) for l in c['data']['links'] if l['event_id']==link['event_id']),ZERO)
        if allocated+q>number(sale['quantity']):raise LedgerError('comparison_allocation_exceeds_sale')
        stamp(link['available_at'])
        for destination in link.get('destinations',[]):
            number(destination['paid']);stamp(destination['paid_at'])
            if destination.get('reference') is not None:number(destination['reference'])
        ratio=q/number(sale['quantity']);gross=number(sale['amount'])+(number(sale['fee'])+number(sale['tax']) if sale['net_confirmed'] else ZERO)
        net=(gross-number(sale['fee'])-number(sale['tax']))*ratio
        if sum((number(d['paid']) for d in link.get('destinations',[])),ZERO)>net:raise LedgerError('destination_exceeds_available_proceeds')
    revision=existing['revision']+1 if existing else 1
    if commit:
        with db:
            db.execute('INSERT INTO comparison_cases VALUES(?,?,?,?,?,?)',(case_id,revision,scope,r['status'],encoded(r),now()))
            for l in links:db.execute('INSERT INTO comparison_links VALUES(?,?,?,?)',(case_id,revision,l['event_id'],text(number(l['quantity']))))
    return {'case_id':case_id,'revision':revision,'committed':commit}

def price(db,symbol,on,exact=True):
    data=[r for r in inputs(db,'market_daily',end=on) if r['symbol']==symbol and (not exact or r['day']==on)]
    return data[-1] if data else None

def corporate_value(db,symbol,quantity,start,end,price_value):
    qty=quantity;cash=ZERO;receivable=ZERO
    for r in inputs(db,'corporate_action',end=end):
        if r['symbol']!=symbol or r['effective_at'][:10]<=start:continue
        if r['action']=='split':qty*=number(r['ratio'])
        else:
            value=qty*number(r['per_share'])
            if r.get('paid_at') and r['paid_at'][:10]<=end:cash+=value
            else:receivable+=value
    market=qty*price_value if price_value is not None else None
    return {'value':text(market+cash+receivable) if market is not None else None,'quantity':text(qty),'cash':text(cash),'receivable':text(receivable),'dividends':text(cash+receivable)}

def evaluate_case(db,case_id,on,revision=None,persist=False):
    on=day(on)
    raw=db.execute('SELECT * FROM comparison_cases WHERE case_id=? '+('AND revision=?' if revision else 'ORDER BY revision DESC LIMIT 1'),(case_id,revision) if revision else (case_id,)).fetchone()
    if not raw:raise LedgerError('comparison_case_missing')
    r=json.loads(raw['payload']);revision=raw['revision']
    if r.get('end') and on>r['end']:on=r['end']
    plans={p:{'value':ZERO,'cash':ZERO,'receivable':ZERO,'dividends':ZERO,'fees':ZERO,'reasons':[]} for p in ('actual','hold','benchmark')};principal=ZERO;started=True
    for link in r['links']:
        sale=get(db,'asset_events','event_id',link['event_id']);instrument=get(db,'instruments','instrument_id',sale['instrument_id']);start=sale['effective_date']
        if on<start:started=False;continue
        quantity=number(link['quantity']);ratio=quantity/number(sale['quantity']);fees=(number(sale['fee'])+number(sale['tax']))*ratio
        gross=number(sale['amount'])*ratio+(fees if sale['net_confirmed'] else ZERO);net=gross-fees;principal+=gross
        # Explicit pre-sale entitlements apply equally to each path.
        shared=sum((number(x['amount']) for x in link.get('shared_entitlements',[]) if x['date']<=on),ZERO)
        actual=plans['actual'];actual['fees']+=fees;actual['dividends']+=shared
        destinations=link.get('destinations')
        if destinations is None:actual['reasons'].append('實際去向未分配')
        else:
            paid=ZERO;invested=ZERO
            for d in destinations:
                if d['paid_at'][:10]>on:continue
                paid+=number(d['paid']);value=number(d['paid'])
                if d.get('verified') is True and d.get('comparable') is True and d.get('adopted') is True and d.get('valuation_date','9999')<=on and d.get('reference') is not None:value=number(d['reference'])
                elif d.get('reference') is not None:actual['reasons'].append('成本暫列，非核定估值')
                invested+=value
            available=link['available_at'][:10]<=on
            if paid and not available:raise LedgerError('destination_before_settlement')
            remaining=net-paid;actual['value']+=invested+remaining+shared
            actual['cash']+=(remaining if available else ZERO)+shared;actual['receivable']+=ZERO if available else remaining
        quote=price(db,instrument['symbol'],on)
        held=corporate_value(db,instrument['symbol'],quantity,start,on,number(quote['close']) if quote else None)
        if held['value'] is None:plans['hold']['reasons'].append('續抱行情待補或停牌')
        else:plans['hold']['value']+=number(held['value'])+shared
        for k in ('cash','receivable','dividends'):plans['hold'][k]+=number(held[k])+(shared if k in ('cash','dividends') else ZERO)
        benchmark=plans['benchmark'];benchmark['fees']+=fees
        available=stamp(link['available_at']);sessions=sorted(r['effective_at'][:10] for r in inputs(db,'calendar',end=on) if r['is_open'] and r['effective_at'][:10]+'T13:30:00.000000+08:00'>=available)
        if not sessions:
            benchmark['value']+=net+shared;benchmark['receivable']+=net;benchmark['cash']+=shared
            if available[:10]<=on:benchmark['reasons'].append('基準預定交易日待補')
        else:
            intended=sessions[0];entry=price(db,r['benchmark'],intended);exit_price=price(db,r['benchmark'],on)
            from datetime import date,timedelta
            first=date.fromisoformat(available[:10]);limit=date.fromisoformat(intended);known_days={c['effective_at'][:10] for c in inputs(db,'calendar',end=on)}
            if any((first+timedelta(days=i)).isoformat() not in known_days for i in range((limit-first).days+1)):entry=None
            if not entry or not exit_price:benchmark['reasons'].append('基準預定日或截止日行情待補')
            else:
                p=number(entry['close']);rate=number(r['buy_fee_rate']);minimum=number(r['minimum_buy_fee'])
                q=max(ZERO,min((net/(p*(1+rate))).to_integral_value(rounding=ROUND_FLOOR),((net-minimum)/p).to_integral_value(rounding=ROUND_FLOOR)))
                fee=max(minimum,q*p*rate) if q else ZERO;cash=net-q*p-fee
                simulated=corporate_value(db,r['benchmark'],q,intended,on,number(exit_price['close']))
                benchmark['value']+=number(simulated['value'])+cash+shared;benchmark['cash']+=number(simulated['cash'])+cash+shared;benchmark['receivable']+=number(simulated['receivable']);benchmark['dividends']+=number(simulated['dividends'])+shared;benchmark['fees']+=fee
    output={}
    for plan,values in plans.items():
        unknown=not started or any(x in ('實際去向未分配','續抱行情待補或停牌','基準預定交易日待補','基準預定日或截止日行情待補') for x in values['reasons'])
        value=None if unknown else values['value'];output[plan]={k:text(v) if isinstance(v,Decimal) else sorted(set(v)) for k,v in values.items()};output[plan]['value']=text(value);output[plan]['return']=text(value/principal-1) if value is not None and principal>0 else None
        if persist:
            db.execute('INSERT INTO comparison_points VALUES(?,?,?,?,?) ON CONFLICT(case_id,revision,day,plan) DO UPDATE SET payload=excluded.payload',(case_id,revision,on,plan,encoded(output[plan])))
    a=output['actual']['value'];differences={p:text(number(a)-number(output[p]['value'])) if a is not None and output[p]['value'] is not None else None for p in ('hold','benchmark')}
    return {'case_id':case_id,'revision':revision,'scope':raw['scope'],'day':on,'status':raw['status'],'currency':r['currency'],'principal':text(principal),'benchmark':r['benchmark'],'plans':output,'differences':differences,'assumptions':{'buy_fee_rate':r['buy_fee_rate'],'minimum_buy_fee':r['minimum_buy_fee'],'price_basis':'未還原價與公司行動','not_in_ledger':True},'title':r.get('title','賣出後比較')}
