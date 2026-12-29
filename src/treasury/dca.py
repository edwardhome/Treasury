"""DCA history is analytical evidence; importing it never adds opening holdings."""
import json,math
from datetime import date
from decimal import Decimal
from .model import number,text,ZERO
from .finance import exists,entries

def xirr(flows):
    flows=sorted((date.fromisoformat(d),float(v)) for d,v in flows if v)
    if len(flows)<2 or flows[0][0]==flows[-1][0] or not any(v<0 for _,v in flows) or not any(v>0 for _,v in flows):return None
    signs=[v>0 for _,v in flows]
    if sum(a!=b for a,b in zip(signs,signs[1:]))!=1:return None
    start=flows[0][0]
    def npv(rate):return sum(v/(1+rate)**((d-start).days/365) for d,v in flows)
    low,high=-.9999,10.0
    if npv(low)*npv(high)>0:return None
    for _ in range(160):
        middle=(low+high)/2
        if npv(low)*npv(middle)<=0:high=middle
        else:low=middle
    return str((low+high)/2)

def analysis(db,report,symbol='0050'):
    if not exists(db) or report['scope_id']!='all':return None
    on=report['as_of'];transactions=[]
    for row in db.execute("SELECT payload,status FROM email_transactions WHERE status!='superseded'"):
        r=json.loads(row[0])
        if r['date']<=on and r['symbol']==symbol and r.get('formal'):transactions.append(dict(r,status=row[1]))
    buys=sorted([r for r in transactions if r['strategy']=='DCA' and r['side']=='BUY'],key=lambda r:(r['date'],r['transaction_id']))
    monthly={};curve=[];principal=ZERO;quantity=ZERO;fees=ZERO;flows=[]
    for r in buys:
        cost=-number(r['net_cashflow'],signed=True);principal+=cost;quantity+=number(r['quantity']);fees+=number(r['fee']);flows.append((r['date'],-cost))
        month=r['date'][:7];monthly[month]=monthly.get(month,ZERO)+cost;curve.append(dict(date=r['date'],invested=text(principal),quantity=text(quantity)))
    attempts={}
    for row in db.execute('SELECT payload FROM email_observations'):
        r=json.loads(row[0])
        if r['kind']=='dca' and r['symbol']==symbol and r['date']<=on:attempts[(r['date'],r.get('plan_id'))]=r
    settings=entries(db,'finance_settings',on);settings=settings[-1] if settings else {}
    complete=bool(settings.get('dca_history_complete')) and all(not r['reasons'] for r in transactions)
    group=next((a for a in report['assets'] if a['symbol']==symbol and a['reference_price'] is not None),None)
    sold=any(r['side']=='SELL' for r in transactions)
    reason=None if complete and group and not sold and buys else '歷史、股息或賣出歸屬待確認'
    value=quantity*number(group['reference_price']) if group and not sold else None
    dividends=[r for r in settings.get('dca_dividends',[]) if r['date']<=on]
    dividends_total=sum((number(r['amount']) for r in dividends),ZERO)
    returns=(value+dividends_total-principal)/principal if not reason and principal else None
    irr=xirr(flows+[(r['date'],number(r['amount'])) for r in dividends]+[(on,value)]) if not reason else None
    manual=sum((-number(r['net_cashflow'],signed=True) for r in transactions if r['strategy']=='MANUAL' and r['side']=='BUY'),ZERO)
    unknown=sum(1 for r in transactions if r['strategy']=='UNKNOWN')
    return dict(symbol=symbol,history_complete=complete,transaction_count=len(buys),invested=text(principal) if buys else None,quantity=text(quantity) if buys else None,average_cost=text(principal/quantity) if quantity else None,fees=text(fees) if buys else None,monthly=[dict(month=m,amount=text(v)) for m,v in sorted(monthly.items())],curve=curve,attempts=len(attempts),success_rate=text(Decimal(sum(r['executed'] for r in attempts.values()))/len(attempts)) if attempts else None,dca_share=text(principal/(principal+manual)) if complete and principal+manual and not unknown else None,manual_share=text(manual/(principal+manual)) if complete and principal+manual and not unknown else None,xirr=irr,total_return=text(returns),reason=reason,unverified_count=sum(bool(r['reasons']) for r in transactions),history_start=buys[0]['date'] if buys else None)
