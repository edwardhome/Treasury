"""Observed portfolio market values, distinct from complete daily performance."""
from .analytics import inputs,put_input,fingerprint
from .model import number,text,day
from .sync_core import LedgerError

def validate(record):
    if record.get('source')!='portfolio_quote_observation':raise LedgerError('observation_source_invalid')
    if record.get('official_close') is not False:raise LedgerError('observation_not_official_close')
    for k in ('stock_value','priced_assets'):record[k]=text(number(record[k],True))
    if record.get('price_day'):day(record['price_day'])

def capture(db,portfolio):
    if portfolio.get('status')!='ok':return 'skipped'
    report=portfolio['report'];u=report['analytics']['unified'];stamp=portfolio['as_of']
    listed=[a for a in report['assets'] if a['asset_class']=='listed_stock']
    priced=[a for a in listed if a.get('converted_value') is not None]
    stock=sum((number(a['converted_value']) for a in priced),number('0')) if priced or not listed else None
    record=dict(record_id='observation-'+fingerprint([portfolio['scope'],stamp[:16]]),kind='portfolio_observation',effective_at=stamp,scope=portfolio['scope'],source='portfolio_quote_observation',official_close=False,stock_value=text(stock),priced_assets=report['totals']['priced_assets'] if any(a.get('converted_value') is not None for a in report['assets']) or not report['assets'] else None,price_day=u.get('price_day'),unpriced_count=report['totals']['excluded_asset_count'])
    # First observed value per minute; restarts in the same minute do not overwrite it.
    if db.execute('SELECT 1 FROM analytical_inputs WHERE record_id=?',(record['record_id'],)).fetchone():return 'duplicate'
    with db:return put_input(db,record)

def daily(db,scope,on):
    last={}
    for r in inputs(db,'portfolio_observation',scope,on):
        if r['scope']==scope:last[r['effective_at'][:10]]=r
    return [dict(day=k,stock_value=r['stock_value'],priced_assets=r['priced_assets'],as_of=r['effective_at'],price_day=r.get('price_day'),unpriced_count=r.get('unpriced_count',0),quality='observed',daily_pnl=None,total_value=None,reasons=['行情市值觀測；不是收盤損益'],items=[]) for k,r in sorted(last.items())]
