"""Time weighted performance from dated, pre/post cash-flow valuations."""
import calendar as month_calendar,json
from datetime import date,timedelta
from decimal import Decimal
from .analytics import inputs,encoded,stamp,active_snapshots,source_revision
from .model import number,text,ZERO,day
from .sync_core import LedgerError
ONE=Decimal(1)

def twr(start,end,flows):
    if start is None or end is None:return None,'端點估值待補'
    base=number(start);result=ONE
    if base<=0:return None,'非正期初估值'
    for f in sorted(flows,key=lambda r:r['effective_at']):
        if f.get('before') is None or f.get('after') is None:return None,'金流時點估值待補'
        before=number(f['before']);after=number(f['after'])
        if base<=0 or after<=0:return None,'非正分段估值'
        if after-before!=number(f['flow'],signed=True):return None,'金流估值不平衡'
        result*=before/base;base=after
    return result*number(end)/base-ONE,None

def geometric(returns):
    result=ONE
    for value in returns:
        if value is None:return None
        result*=ONE+Decimal(str(value))
    return result-ONE

def max_drawdown(values):
    peak=None;worst=ZERO
    for raw in values:
        if raw is None:return None
        value=Decimal(str(raw))
        if value<=0:return None
        peak=value if peak is None else max(peak,value);worst=min(worst,value/peak-ONE)
    return worst if peak is not None else None

def monthly(db,scope='all',as_of=None,benchmark='TAIEX_TR',persist=False,portfolio_range='all'):
    if portfolio_range not in ('all','listed','exclude_0050'):raise LedgerError('portfolio_range_invalid')
    cache_scope=scope if portfolio_range=='all' else scope+':'+portfolio_range
    as_of=day(as_of or date.today().isoformat());endpoints={}
    for s in active_snapshots(db,scope) if portfolio_range=='all' else []:
        if s['day']<=as_of:endpoints[s['day']]={'value':s['total_value'],'quality':s['quality'] if s.get('source_revision')==source_revision(db,s['day']) else 'stale','official_close':s.get('is_open') is True,'effective_at':s['day']+'T13:30:00+08:00'}
    for r in inputs(db,'performance_endpoint',scope,as_of,portfolio_range):endpoints[r['effective_at'][:10]]=r
    months=sorted({d[:7] for d in endpoints})
    calendars=inputs(db,'calendar',end=as_of)
    trading=sorted({r['effective_at'][:10] for r in calendars if r['is_open']})
    baselines=inputs(db,'benchmark_daily',end=as_of);flow_records=inputs(db,'flow_valuation',scope,as_of,portfolio_range)
    cash=inputs(db,'cash',scope,as_of,portfolio_range);results=[]
    for month in months:
        year,mon=map(int,month.split('-'));first=date(year,mon,1);last=date(year,mon,month_calendar.monthrange(year,mon)[1]);end_limit=min(last.isoformat(),as_of)
        previous=[d for d in trading if d<first.isoformat()]
        current=[d for d in trading if first.isoformat()<=d<=end_limit]
        if not current:continue
        start_day=previous[-1] if previous else None;end_day=current[-1]
        if start_day is None and end_day==last.isoformat() and len([d for d in endpoints if d.startswith(month)])==1:continue
        start=endpoints.get(start_day);end=endpoints.get(end_day)
        known_calendar={r['effective_at'][:10]:r for r in calendars}
        tail=[(date.fromisoformat(end_day)+timedelta(days=i)).isoformat() for i in range(1,(date.fromisoformat(end_limit)-date.fromisoformat(end_day)).days+1)]
        # Never silently call an earlier close month-end when the calendar tail is missing.
        missing_calendar=any(d not in known_calendar or known_calendar[d]['is_open'] for d in tail)
        partial=missing_calendar or not(start and end and start['official_close'] and end['official_close'] and start['quality']=='verified' and end['quality']=='verified')
        # MTD uses the latest date common to the selected benchmark and portfolio.
        selected_days={r['effective_at'][:10] for r in baselines if r['benchmark']==benchmark}
        if last.isoformat()>as_of:
            common=[d for d in current if d in endpoints and d in selected_days]
            if common:end_day=common[-1];end=endpoints.get(end_day)
            else:partial=True
            partial=partial or not(end and end['quality']=='verified' and end['official_close'])
        flows=[r for r in flow_records if start_day and start_day<r['effective_at'][:10]<=end_day]
        external=[r for r in cash if r['category'] in ('deposit','withdrawal') and start_day and start_day<r['effective_at'][:10]<=end_day]
        missing_flow=any(not any(f.get('cash_id')==r['record_id'] or (f['effective_at']==r['effective_at'] and f['flow']==r['amount']) for f in flows) for r in external)
        rate,why=twr(start['value'] if start else None,end['value'] if end else None,flows)
        if missing_flow:rate=None;why='外部金流缺前後估值'
        if partial:why=why or '部分期間或非正式端點';rate=None
        net=sum((number(r['flow'],signed=True) for r in flows),ZERO)
        pnl=number(end['value'])-number(start['value'])-net if start and end and start['value'] is not None and end['value'] is not None and not missing_flow else None
        benchmarks={}
        for name in sorted({r['benchmark'] for r in baselines}):
            a=next((r for r in reversed(baselines) if r['benchmark']==name and r['effective_at'][:10]==start_day),None)
            b=next((r for r in reversed(baselines) if r['benchmark']==name and r['effective_at'][:10]==end_day),None)
            required='price' if name=='TAIEX_PRICE' else 'total_return'
            ok=a and b and a['basis']==b['basis']==required and a['currency']==b['currency']=='TWD'
            benchmarks[name]={'return':text(number(b['value'])/number(a['value'])-ONE) if ok else None,'basis':required,'reason':None if ok else '缺同口徑正式基準端點','source':b['source'] if b else None}
        selected=benchmarks.get(benchmark,{'return':None})['return']
        complete=last.isoformat()<=as_of and not partial and rate is not None and selected is not None
        item={'month':month,'scope':scope,'start':start_day,'end':end_day,'mtd':last.isoformat()>as_of,'quality':'complete' if complete else 'mtd' if last.isoformat()>as_of and rate is not None else 'partial','net_flow':text(net),'pnl':text(pnl),'twr':text(rate),'benchmarks':benchmarks,'selected_benchmark':benchmark,'excess_pp':text((rate-number(selected,signed=True))*100) if rate is not None and selected is not None else None,'reason':why,'complete_for_win_rate':complete}
        if persist:
            old=db.execute('SELECT revision,payload FROM performance_monthly WHERE scope=? AND month=? ORDER BY revision DESC LIMIT 1',(cache_scope,month)).fetchone()
            if not old or json.loads(old['payload'])!=item:db.execute('INSERT INTO performance_monthly VALUES(?,?,?,?)',(cache_scope,month,old['revision']+1 if old else 1,encoded(item)))
        results.append(item)
    valid=[r for r in results if r['complete_for_win_rate']];wins=sum(Decimal(r['excess_pp'])>0 for r in valid);ties=sum(Decimal(r['excess_pp'])==0 for r in valid)
    chain=[];wealth=ONE;chain_known=True;last_month=None
    for r in results:
        ym=date.fromisoformat(r['month']+'-01')
        if last_month and (ym.year-last_month.year)*12+ym.month-last_month.month!=1:chain_known=False
        last_month=ym
        if r['twr'] is None:chain_known=False
        if not chain_known:chain.append(None)
        else:wealth*=ONE+Decimal(r['twr']);chain.append(text(wealth))
    years={};quarters={}
    for r in results:
        years.setdefault(r['month'][:4],[]).append(r['twr']);q=r['month'][:4]+'-Q'+str((int(r['month'][5:])-1)//3+1);quarters.setdefault(q,[]).append(r['twr'])
    return {'schema_version':4,'scope':scope,'portfolio_range':portfolio_range,'reason':None if results else '此範圍缺已歸屬現金、跨界金流與正式端點','currency':'TWD','as_of':as_of,'quality':'partial' if any(r['quality']=='partial' for r in results) else 'available','revision':db.execute('SELECT count(*) FROM analytical_inputs WHERE scope IN (?,?)',(scope,'market')).fetchone()[0]+db.execute('SELECT count(*) FROM daily_snapshots WHERE scope=?',(scope,)).fetchone()[0],'months':results,'cumulative_return':text(wealth-ONE) if results and chain_known else None,'yearly':{k:text(geometric(v)) for k,v in years.items()},'quarterly':{k:text(geometric(v)) for k,v in quarters.items()},'win_rate':text(Decimal(wins)/len(valid)) if valid else None,'complete_months':len(valid),'ties':ties,'max_drawdown':text(max_drawdown([text(ONE)]+chain)) if chain else None,'drawdown_basis':'已知月末、扣除外部金流的累計報酬端點','xirr':None,'xirr_reason':'尚未提供可獨立判定的完整投資人金流'}
