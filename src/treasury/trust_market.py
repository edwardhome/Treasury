"""Separate CSV-derived trust scenarios. Never added to investment totals."""
import json
from collections import defaultdict
from datetime import date
from decimal import Decimal
from .model import text,ZERO

def mapping(db,on):
    result={}
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='finance_settings'").fetchone():
        for r in db.execute("SELECT payload FROM finance_settings WHERE effective_date<=? ORDER BY effective_date,created_at,rowid",(on,)):
            for aid,items in json.loads(r[0]).get('trust_market_symbols',{}).items():result[aid]=items
    return result

def projected(db,aid,rows,on):
    instruments=mapping(db,on).get(aid,{})
    groups=defaultdict(lambda:dict(company=ZERO,self=ZERO))
    costs=defaultdict(lambda:dict(company=ZERO,self=ZERO));withdrawn=defaultdict(lambda:ZERO)
    for r in rows:
        if r['section'] not in ('purchase','withdrawal'):continue
        value=Decimal(r['quantity']) if r['section']=='purchase' else -Decimal(r['sold'])-Decimal(r['withdrawn'])
        key=(r['symbol'],r['currency']);groups[key][r['fund']]+=value
        if r['section']=='purchase':costs[key][r['fund']]+=Decimal(r['amount'])
        else:withdrawn[key]+=Decimal(r['sold'])+Decimal(r['withdrawn'])
    out=[]
    for (name,currency),funds in sorted(groups.items()):
        i=db.execute('SELECT symbol,currency,asset_class FROM instruments WHERE instrument_id=?',(instruments.get(name),)).fetchone()
        symbol=i['symbol'] if i and i['currency']==currency and i['asset_class']=='listed_stock' else None
        out.append(dict(source_symbol=name,symbol=symbol,currency=currency,company_quantity=text(funds['company']),self_quantity=text(funds['self']),quantity=text(sum(funds.values(),ZERO)),purchase_costs=dict(personal=text(costs[(name,currency)]['self']),account=text(sum(costs[(name,currency)].values(),ZERO))),transferred_or_sold_quantity=text(withdrawn[(name,currency)]),balance_verified=False))
    return out

def requested_symbols(db,on):
    # Only mapped sources with actual owner-scoped observations; unknown mappings do not guess.
    from .fin_report import scoped
    return {p['symbol'] for owner in (scoped(db,'all',on) or {}).get('owners',[]) for source in owner.get('ctbc_trust',[]) for p in source.get('market_positions',[]) if p['symbol'] and p['currency']=='TWD'}

def mark(report,market):
    on=report['as_of'];quotes=market.get('quotes',{})
    for owner in (report.get('analytics',{}).get('personal_finance') or {}).get('owners',[]):
        for source in owner.get('ctbc_trust',[]):
            for p in source.get('market_positions',[]):
                q=quotes.get(p['symbol']) if p['currency']=='TWD' else None
                valid=bool(q and q.get('price') is not None and q.get('price_day') and q['price_day']<=on)
                company=Decimal(p['company_quantity']);self_=Decimal(p['self_quantity'])
                price=Decimal(q['price']) if valid else None
                valid=valid and price.is_finite() and price>=0 and company>=0 and self_>=0
                p.update(price=text(price) if valid else None,price_at=q.get('price_at') if valid else None,price_day=q.get('price_day') if valid else None,
                         company_value=text(company*price) if valid else None,self_value=text(self_*price) if valid else None,
                         total_value=text((company+self_)*price) if valid else None,
                         resignation_scenario=text(company*price) if valid else None,actual_resignation_loss=None,
                         quote_status='行情日期逾期' if valid and (date.fromisoformat(on)-date.fromisoformat(q['price_day'])).days>3 else '快取行情，更新待確認' if valid and market.get('status')!='ok' else '最新已知行情' if valid else '待補行情或股數核對',
                         basis='CSV 購入減已賣出及已領回，假設期初為零；未核實現有餘額',
                         scenario_note='假設剩餘公司提撥全數收回；未含現金、費用、稅及實際歸屬條款。不是確定離職損失。')
