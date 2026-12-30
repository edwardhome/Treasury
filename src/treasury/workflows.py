"""Local-only orchestration and private read models for the HTTP viewer."""
import hashlib,json,os,queue,time,uuid
from datetime import datetime,date,timedelta
from pathlib import Path
from .analytics import TW,stamp,encoded,inputs,import_inputs,snapshot,backfill,active_snapshots,cash_state,scope_args,calendar,refresh_snapshots,source_revision
from .model import positions,get,number,text,ZERO,rows,today
from .portfolio import build_report
from .performance import monthly
from .comparison import cases,evaluate_case,create_case
from .live import PortfolioEngine,intraday
from .receiver import policy,ingest_fill,poll,reconcile_current
from .sync_core import LedgerError,ensure_account

def export_root(paths,scope):return paths.reports/('live-'+hashlib.sha256(scope.encode()).hexdigest()[:16])
def atomic_json(paths,scope,name,value):
    root=paths.output(export_root(paths,scope));root.mkdir(parents=True,mode=0o700,exist_ok=True)
    target=paths.output(root/name);temp=root/('.'+uuid.uuid4().hex)
    try:temp.write_text(encoded(value));temp.chmod(0o600);os.replace(temp,target)
    finally:
        if temp.exists():temp.unlink()

def export_read_models(db,paths,scope,on):
    data=monthly(db,scope,on,persist=True);data['ranges']={r:monthly(db,scope,on,persist=True,portfolio_range=r) for r in ('listed','exclude_0050')};db.commit();atomic_json(paths,scope,'monthly.json',data)
    for row in db.execute('SELECT DISTINCT day FROM portfolio_intraday WHERE scope=?',(scope,)):
        d=row[0];points=intraday(db,scope,d)
        atomic_json(paths,scope,'intraday-'+d+'.json',{'schema_version':4,'scope':scope,'as_of':d,'currency':'TWD','quality':'observed','revision':sum(p['revision'] for p in points),'points':points})

def enrich(db,data):
    scope=data['scope_id'];on=data['as_of'];snapshots=[r for r in active_snapshots(db,scope) if r['day']<=on]
    for item in snapshots:
        if item.get('source_revision')!=source_revision(db,item['day']):
            item.update(quality='stale',items=[],reasons=['來源已更正，待執行 analytics rebuild'])
            for key in ('stock_value','priced_assets','subtotal','total_value','cash','receivable','payable','net_flow','cumulative_net_flow','daily_pnl','daily_return'):item[key]=None
    runtime=db.execute('SELECT payload FROM runtime_state WHERE scope=?',(scope,)).fetchone()
    live=json.loads(runtime[0]) if runtime else {'schema_version':4,'scope':scope,'as_of':None,'currency':data['base_currency'],'quality':'offline','revision':0,'stock_value':None,'total_value':None,'daily_pnl':None,'daily_return':None,'market_connected':False,'fills_connected':False,'reasons':['尚未啟用行情與成交接收器']}
    all_bars={r[0]:intraday(db,scope,r[0]) for r in db.execute('SELECT DISTINCT day FROM portfolio_intraday WHERE scope=? AND day<=? ORDER BY day',(scope,on))}
    comparisons=[]
    for case in cases(db,scope):
        result=evaluate_case(db,case['case_id'],on)
        result['links']=[{'event_id':l['event_id']} for l in case['data']['links']]
        result['points']=[{'day':r['day'],'plan':r['plan'],**json.loads(r['payload'])} for r in db.execute('SELECT * FROM comparison_points WHERE case_id=? AND revision=? AND day<=? ORDER BY day,plan',(case['case_id'],case['revision'],on))]
        comparisons.append(result)
    # Group same instruments across accounts using already-scoped quantities.
    grouped={}
    current_prices={r['symbol']:r for r in inputs(db,'market_daily',end=on) if r['day']==on}
    for a in data['assets']:
        key=a['instrument_id'];g=grouped.setdefault(key,{'id':key,'name':a['name'],'symbol':a['symbol'],'asset_class':a['asset_class'],'currency':a['currency'],'quantity':ZERO,'cost':ZERO,'value':ZERO,'unrealized':ZERO,'realized':ZERO,'locked':ZERO,'reference_price':a['reference_price'],'lots':[],'daily_pnl':None,'change_ratio':None})
        g['quantity']+=number(a['quantity']);g['locked']+=number(a['locked_quantity']);g['lots'].append(a)
        for dest,field in (('cost','cost'),('value','converted_value'),('unrealized','unrealized_change'),('realized','realized_pnl')):
            g[dest]=g[dest]+number(a[field],signed=True) if g[dest] is not None and a[field] is not None else None
        if a['symbol'] in current_prices:g['change_ratio']=current_prices[a['symbol']]['change_ratio']
    groups=[];priced=number(data['totals']['priced_assets'])
    for g in grouped.values():
        g['average_cost']=text(g['cost']/g['quantity']) if g['cost'] is not None and g['quantity'] else None
        g['weight']=text(g['value']/priced) if g['value'] is not None and priced else None
        g['available']=text(max(g['quantity']-g['locked'],ZERO)) if all(not x['warnings'] for x in g['lots']) else None
        for k,v in list(g.items()):
            if hasattr(v,'as_tuple'):g[k]=text(v)
        groups.append(g)
    groups.sort(key=lambda g:(g['value'] is None,-number(g['value'] or '0'),g['id']))
    # Individual daily P&L requires both adjacent complete snapshots; do not use end shares * price change.
    prior=(date.fromisoformat(on)-timedelta(days=1)).isoformat();previous=next((s for s in snapshots if s['day']==prior and s['total_value'] is not None),None)
    current=next((s for s in snapshots if s['day']==on and s['total_value'] is not None),None)
    if previous and current:
        for g in groups:
            old=sum((number(a['converted_value']) for a in previous['items'] if a['instrument_id']==g['id'] and a['converted_value'] is not None),ZERO)
            events=[e for e in data['ledger'] if e['date']==on and any(l['lot_id']==e['lot_id'] for l in g['lots'])]
            known=all(e['amount'] is not None and (e['kind'] not in ('sell','acquire') or e.get('net_confirmed') or e['fee'] is not None and e['tax'] is not None) for e in events)
            if any(e['kind'] in ('opening','transfer_in','transfer_out','adjustment') for e in events):known=False
            if known and g['value'] is not None:
                cash=ZERO
                for e in events:
                    v=number(e['amount'],True) or ZERO
                    if e['kind']=='sell':cash+=v if e.get('net_confirmed') else v-number(e['fee'])-number(e['tax'])
                    elif e['kind']=='acquire':cash-=v+number(e['fee'])+number(e['tax'])
                    elif e['kind'] in ('dividend','interest'):cash+=v
                g['daily_pnl']=text(number(g['value'])-old+cash)
    by_account={}
    for g in groups:
        for aid in {l['account_id'] for l in g['lots']}:
            lots=[l for l in g['lots'] if l['account_id']==aid]
            copy=dict(g,lots=lots,daily_pnl=None,weight=None)
            for dest,field in (('quantity','quantity'),('cost','cost'),('value','converted_value'),('unrealized','unrealized_change'),('realized','realized_pnl'),('locked','locked_quantity')):
                copy[dest]=None if any(l[field] is None for l in lots) else text(sum((number(l[field],signed=True) for l in lots),ZERO))
            copy['average_cost']=text(number(copy['cost'])/number(copy['quantity'])) if copy['cost'] is not None and number(copy['quantity']) else None
            copy['available']=text(max(number(copy['quantity'])-number(copy['locked']),ZERO)) if all(not l['warnings'] for l in lots) else None
            by_account.setdefault(aid,[]).append(copy)
    performance=monthly(db,scope,on);performance['ranges']={r:monthly(db,scope,on,portfolio_range=r) for r in ('listed','exclude_0050')}
    data['live_api']=True
    data['analytics']={'daily':snapshots,'live':live,'intraday':all_bars,'performance':performance,'comparisons':comparisons,'holdings':groups,'holdings_by_account':by_account,'benchmark_intraday':[json.loads(r[0]) for r in db.execute('SELECT payload FROM benchmark_intraday WHERE day=? ORDER BY minute',(on,))],'offline':True}
    from .fin_report import scoped
    from .observations import daily as observed_daily
    data['analytics']['observed_daily']=observed_daily(db,scope,on)
    data['analytics']['personal_finance']=scoped(db,scope,on)
    from .settlements import report as settlement_report
    data['analytics']['settlements']=settlement_report(db,scope,on)
    from .bank import coverage
    data['analytics']['bank_coverage']=coverage(db,scope,on)
    from .finance import summary
    from .dca import analysis
    data['analytics']['finance']=summary(db,data)
    data['analytics']['dca']=analysis(db,data)
    from .trade_history import report_history
    data['analytics']['trade_history']=report_history(db,data)
    from .finance import exists
    data['analytics']['sources']=[dict(r) for r in db.execute('SELECT source_id,checked_at,status FROM source_health')] if exists(db) and scope=='all' else []
    return data

def mark_groups(groups,prices):
    result=[]
    for g in groups:
        item=dict(g)
        if g['asset_class']=='listed_stock' and g['currency']=='TWD' and g['symbol'] in prices:
            value=number(g['quantity'])*prices[g['symbol']]
            item.update(reference_price=text(prices[g['symbol']]),value=text(value),unrealized=text(value-number(g['cost'])) if g['cost'] is not None else None)
            if g['daily_pnl'] is not None and g['value'] is not None:item['daily_pnl']=text(value-number(g['value'])+number(g['daily_pnl'],signed=True))
        result.append(item)
    return result

def universe(db,on):
    symbols=set()
    for (account,lot_id),p in positions(db,on).items():
        lot=get(db,'lots','lot_id',lot_id);i=get(db,'instruments','instrument_id',lot['instrument_id'])
        if i['asset_class']=='listed_stock' and p['quantity']>0 and i['symbol']:symbols.add(i['symbol'])
    for r in db.execute('SELECT DISTINCT symbol FROM fills WHERE day=?',(on,)):symbols.add(r[0])
    for c in cases(db):
        if c['status']!='active':continue
        symbols.add(c['data']['benchmark'])
        for link in c['data']['links']:
            e=get(db,'asset_events','event_id',link['event_id']);i=get(db,'instruments','instrument_id',e['instrument_id']);symbols.add(i['symbol'])
    symbols.add('0050');return {s for s in symbols if s}

def close_day(db,paths,on,scope='all',broker=None):
    on=on or today();cal=calendar(db,on)
    if cal is None:raise LedgerError('calendar_required_for_close')
    if broker and cal['is_open']:
        for symbol in universe(db,on):import_inputs(db,broker.daily(symbol,date.fromisoformat(on),date.fromisoformat(on)),True)
    refresh_snapshots(db)
    result=snapshot(db,on,scope,quality='verified',reason='daily close or source correction')
    for c in cases(db,scope):
        if c['status']=='active':evaluate_case(db,c['case_id'],on,persist=True)
    db.commit();export_read_models(db,paths,scope,on)
    from .report import publish
    out=publish(db,paths,on,**scope_args(scope));return {'snapshot_quality':result['quality'],'report':str(out)}

def replay(db,paths,record,scope='all'):
    engine=PortfolioEngine(db,scope,**record['initial'])
    for event in record['events']:
        if event['kind']=='clock':engine.advance(event['at'])
        else:
            engine.accept(event)
            update=engine.publication(event.get('received_at',event['exchange_at']))
            if update:atomic_json(paths,scope,'live.json',update)
    engine.advance(record['end']);atomic_json(paths,scope,'live.json',engine.snapshot(record['end']));export_read_models(db,paths,scope,record['end'][:10])
    return {'events':len(record['events']),'minutes':len(intraday(db,scope,record['end'][:10])),'revision':engine.revision}

def receive(db,paths,account,credentials,allow_live=False,allow_market=False,stop_after=None):
    if not allow_live:raise LedgerError('explicit_live_permission_required')
    config=db.execute('SELECT * FROM account_policies WHERE account_id=?',(account,)).fetchone()
    if not config:raise LedgerError('api_start_day_missing')
    on=today();cal=calendar(db,on)
    if cal is None:raise LedgerError('calendar_required_for_receiver')
    if not cal['is_open']:return {'status':'non_trading_day','book_unchanged':True}
    from adapters.fubon_stream import FubonStream
    scope=config['owner_id'] or 'all';engine=None;attempt=0;started=time.monotonic();previous_cwd=Path.cwd()
    os.chdir(paths.runtime)
    try:
        while True:
            try:
                with FubonStream(credentials,allow_live=True) as broker:
                    ensure_account(db,account,'fubon',get(db,'accounts','account_id',account)['alias'],broker.identity_hash)
                    poll(db,account,broker,max(config['start_day'],(date.fromisoformat(on)-timedelta(days=6)).isoformat()),on)
                    reconcile_current(db,account,broker.holdings(),on)
                    if allow_market:broker.start_market(universe(db,on))
                    report=build_report(db,on,**scope_args(scope));groups=enrich(db,report)['analytics']['holdings'];holdings={};prices={}
                    for a in report['assets']:
                        if a['asset_class']=='listed_stock' and a['symbol']:
                            holdings[a['symbol']]=holdings.get(a['symbol'],ZERO)+number(a['quantity'])
                            if a['reference_price'] is not None:prices[a['symbol']]=a['reference_price']
                    cs=cash_state(db,scope,on);past=[s for s in active_snapshots(db,scope) if s['day']<on and s['total_value'] is not None]
                    ref=next((r['reference_price'] for r in reversed(inputs(db,'market_daily',end=on)) if r['symbol']=='0050' and r['day']==on),None)
                    other=None if any(a['converted_value'] is None for a in report['assets'] if a['asset_class'] not in ('listed_stock','cash')) else text(sum((number(a['converted_value']) for a in report['assets'] if a['asset_class'] not in ('listed_stock','cash')),ZERO))
                    engine=PortfolioEngine(db,scope,{k:text(v) for k,v in holdings.items()},prices,static_value=other,benchmark_reference=ref,cash=text(cs['cash']) if not cs['reasons'] else None,previous_close=past[-1]['total_value'] if past else None)
                    engine.state['claims']=cs['receivable']-cs['payable'];engine.state['external']=cs['external']
                    if cs['external']:engine.state['segment_start']=None
                    engine.baseline=__import__('copy').deepcopy(engine.state)
                    last_poll=time.monotonic();closed=False;last_export=None;heartbeat=time.monotonic()
                    while True:
                        now_dt=datetime.now(TW);clock=now_dt.isoformat()
                        if now_dt.date().isoformat()!=on:return {'status':'day_changed_restart_with_new_baseline'}
                        if stop_after is not None and time.monotonic()-started>=stop_after:return {'status':'stopped','revision':engine.revision}
                        if now_dt.strftime('%H:%M')>='18:40':return {'status':'session_complete'}
                        book_changed=False
                        for kind,payload in broker.drain():
                            if kind=='quote':engine.market_connected=True;heartbeat=time.monotonic();engine.accept(payload)
                            elif kind=='heartbeat':engine.market_connected=True;heartbeat=time.monotonic()
                            elif kind=='connection':raise ConnectionError('market_disconnected')
                            elif kind=='fill':
                                result=ingest_fill(db,account,payload,'callback');engine.fills_connected=True;book_changed=book_changed or result.get('booked',False)
                                if result.get('booked'):engine.accept({'kind':'fill','event_id':'fill-'+str(result['fill_id']),'symbol':result['symbol'],'side':result['side'],'quantity':result['quantity'],'price':result['price'],'fee':result['fee'],'tax':result['tax'],'exchange_at':result['event_time'] or clock,'received_at':clock})
                        if time.monotonic()-last_poll>=600 or broker.overflow:
                            for result in poll(db,account,broker,on,on):
                                book_changed=book_changed or result.get('booked',False)
                                if result.get('booked'):engine.accept({'kind':'fill','event_id':'fill-'+str(result['fill_id']),'symbol':result['symbol'],'side':result['side'],'quantity':result['quantity'],'price':result['price'],'fee':result['fee'],'tax':result['tax'],'exchange_at':result['event_time'] or clock,'received_at':clock})
                            engine.fills_at=clock;last_poll=time.monotonic();broker.overflow=False
                            reconcile_current(db,account,broker.holdings(),on)
                        if book_changed:groups=enrich(db,build_report(db,on,**scope_args(scope)))['analytics']['holdings']
                        if allow_market:broker.subscribe(universe(db,on))
                        if allow_market and time.monotonic()-heartbeat>65:raise ConnectionError('market_heartbeat_timeout')
                        update=engine.publication(clock)
                        if update:engine.advance(clock)
                        if update:
                            update['holdings']=mark_groups(groups,engine.state['prices']);atomic_json(paths,scope,'live.json',update)
                        if clock[:16]!=last_export:
                            export_read_models(db,paths,scope,on);last_export=clock[:16]
                        if now_dt.strftime('%H:%M')>='18:30' and not closed:close_day(db,paths,on,scope,broker if allow_market else None);closed=True
                        time.sleep(.1)
            except Exception as exc:
                if engine is not None:
                    at=datetime.now(TW).isoformat();engine.accept({'kind':'connection','market':False,'fills':False,'exchange_at':at});engine.advance(at);atomic_json(paths,scope,'live.json',engine.snapshot(at))
                retryable=isinstance(exc,(ConnectionError,TimeoutError)) or getattr(exc,'retryable',False)
                if not retryable or attempt>=3:raise
                attempt+=1;time.sleep(min(2**attempt,8))
    finally:os.chdir(previous_cwd)

def dispatch(args,paths,db):
    action=args.action;scope=args.owner or args.scope
    if action=='rebuild':return {'rebuilt_snapshots':refresh_snapshots(db)}
    if action in ('import','policy','compare','replay','receive') and not (args.commit or args.dry_run):raise LedgerError('choose_dry_run_or_commit')
    payload=json.loads(args.file.read_text()) if args.file else None
    if action=='import':return import_inputs(db,payload,args.commit)
    if action=='policy':
        if not args.commit:return {'preview':True,'account':args.account,'start':args.start}
        return {'policy':policy(db,args.account,args.start,args.owner,args.cost_method,args.baseline_confirmed,args.cash_complete)}
    if action=='snapshot':return snapshot(db,args.as_of or today(),scope,quality='estimated' if args.estimated else 'verified',reason=args.reason)
    if action=='backfill':return {'days':len(backfill(db,args.start,args.end,scope,reason=args.reason or 'explicit backfill'))}
    if action=='compare':return create_case(db,payload,args.commit)
    if action=='performance':return monthly(db,scope,args.as_of,persist=True)
    if action=='replay':
        if not args.commit:return {'preview':True,'events':len(payload['events'])}
        return replay(db,paths,payload,scope)
    if action=='receive':
        if args.dry_run:return {'preview':True,'would_login':True,'account':args.account}
        return receive(db,paths,args.account,args.credentials_dir,args.allow_live,args.market,args.stop_after)
    if action=='close':return close_day(db,paths,args.as_of,scope)
    raise LedgerError('analytics_action_invalid')
