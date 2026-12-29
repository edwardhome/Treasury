"""Deterministic fictional acceptance data. Always isolated from the user's book."""
import json,os,tempfile,math
from pathlib import Path
from datetime import date,timedelta
from decimal import Decimal
from .paths import Paths
from .storage import initialize,open_store
from .model import apply_batch,text
from .analytics import import_inputs,snapshot
from .comparison import create_case,evaluate_case
from .workflows import replay,enrich
from .portfolio import build_report
from .report import publish,render

def at(d,t='13:30:00'):return d+'T'+t+'+08:00'
def market(d,s,p,change='0'):
    p=str(p);return dict(record_id='demo-price-'+s+'-'+d,kind='market_daily',effective_at=at(d),symbol=s,open=p,high=p,low=p,close=p,change=str(change),adjusted=False,source='FICTIONAL fixture')
def build_demo():
    os.umask(0o077);root=Path(tempfile.mkdtemp(prefix='treasury-analytics-demo-'))
    paths=Paths(str(root/'data'),{'XDG_CONFIG_HOME':str(root/'config'),'XDG_STATE_HOME':str(root/'state')});initialize(paths);db=open_store(paths)
    records=[dict(entity='account',account_id='demo-a',alias='合成證券帳戶'),dict(entity='account',account_id='demo-b',alias='合成第二帳戶')]
    names=['曙光半導體','青嶼科技','星河永續電力','森境醫療','遠山材料','澄海數位','禾光精密','沐嶼全球智慧製造長期投資','晨星電信']
    initial=[100,80,70,60,50,40,40,30,30];final=[160,112,112,84,45,40,60,39,48]
    for n,name in enumerate(names):
        symbol='S%03d'%(n+1);iid='i'+str(n)
        records.append(dict(entity='instrument',instrument_id=iid,name=name,asset_class='listed_stock',currency='TWD',unit='股',symbol=symbol,liquidatable=True))
        for suffix,q,account in ([('a',600,'demo-a'),('b',400,'demo-b')] if n==0 else [('a',1000,'demo-a')]):
            lot='lot-'+str(n)+suffix;records.extend([dict(entity='lot',lot_id=lot,instrument_id=iid,original_quantity=str(q),original_cost=str(q*initial[n]),acquired_on='2024-12-31',history_complete=True),dict(entity='event',event_id='open-'+lot,account_id=account,instrument_id=iid,lot_id=lot,kind='opening',effective_date='2024-12-31',quantity=str(q),amount=str(q*initial[n]),fee='0',tax='0')])
    apply_batch(db,records,True)
    feed=[dict(record_id='coverage',kind='coverage',effective_at=at('2024-12-31','00:00:00'),cash_complete=True,fees_complete=True,holdings_complete=True),dict(record_id='cash-start',kind='cash',effective_at=at('2024-12-31','00:00:00'),category='opening',amount='500000'),dict(record_id='deposit',kind='cash',effective_at=at('2025-01-15','10:00:00'),category='deposit',amount='900000'),dict(record_id='flow',kind='flow_valuation',effective_at=at('2025-01-15','10:00:00'),cash_id='deposit',before='1100000',after='2000000',flow='900000')]
    for offset in range(32):
        d=(date(2024,12,31)+timedelta(days=offset)).isoformat();op=date.fromisoformat(d).weekday()<5
        feed.append(dict(record_id='cal-'+d,kind='calendar',effective_at=at(d,'00:00:00'),is_open=op,source='fictional weekday calendar, not exchange calendar'))
        if not op:continue
        fraction=Decimal(offset)/31
        for n,p in enumerate(initial):
            value=Decimal(p)+Decimal(final[n]-p)*fraction
            feed.append(market(d,'S%03d'%(n+1),text(value.quantize(Decimal('.0001'))),'0' if n==5 else '0.15' if n!=4 else '-0.1'))
        for index,basis,factor in [('TAIEX_TR','total_return','0.12'),('TAIEX_PRICE','price','0.10'),('0050_TR','total_return','0.115')]:
            feed.append(dict(record_id=index+d,kind='benchmark_daily',effective_at=at(d),benchmark=index,basis=basis,value=text((Decimal(100)*(1+Decimal(factor)*fraction)).quantize(Decimal('.000001'))),source='FICTIONAL index'))
    import_inputs(db,feed,True)
    for offset in range(32):snapshot(db,(date(2024,12,31)+timedelta(days=offset)).isoformat(),quality='verified')
    db.commit()
    subset=[]
    for scope_range in ('listed','exclude_0050'):
        for d,v in [('2024-12-31','1000000'),('2025-01-31','2100000')]:subset.append(dict(record_id='endpoint-'+scope_range+d,kind='performance_endpoint',portfolio_range=scope_range,effective_at=at(d),value=v,official_close=True,quality='verified'))
        subset.append(dict(record_id='flow-'+scope_range,kind='flow_valuation',portfolio_range=scope_range,effective_at=at('2025-01-15','10:00:00'),before='1100000',after='2000000',flow='900000'))
    import_inputs(db,subset,True)
    # All event valuation drives the minute collector. No screenshot-only OHLC values.
    events=[]
    for minute in range(270):
        hour=9+minute//60;mi=minute%60
        for seq,delta in enumerate([0,.7,-.3,.25]):
            value=Decimal(str(round(145+minute/18+math.sin(minute/11)*2+delta,4)))
            events.append(dict(kind='quote',event_id='tick-%d-%d'%(minute,seq),symbol='S001',price=text(value),exchange_at=at('2025-01-31','%02d:%02d:%02d'%(hour,mi,seq*10))))
        events.append(dict(kind='clock',at=at('2025-01-31','%02d:%02d:59'%(hour,mi))))
    events.insert(0,dict(kind='connection',market=True,fills=True,exchange_at=at('2025-01-31','08:59:59')))
    replay(db,paths,dict(initial={'holdings':{'S%03d'%(n+1):'1000' for n in range(9)},'prices':{'S%03d'%(n+1):str(p) for n,p in enumerate(final)},'cash':'1400000','previous_close':'2090000'},events=events,end=at('2025-01-31','13:30:01')))
    out=publish(db,paths,'2025-01-31',scope='all').resolve();data=json.loads(out.with_name('report.json').read_text());data.update(synthetic=True,live_api=False)
    out.write_text(render(data));out.with_name('report.json').write_text(json.dumps(data,ensure_ascii=False))
    edge=[]
    for iid,name,kind,currency,q,cost,lock in [('fund','海灣美元基金（合成缺匯率）','fund','USD','12.5','100','0'),('private','雲岫未上市（合成鎖定）','unlisted_equity','TWD','800','4000','800'),('missing','山嶼缺價標的','listed_stock','TWD','100','1000','0'),('closed','晨露已清倉','listed_stock','TWD','10','300','0')]:
        edge.extend([dict(entity='instrument',instrument_id=iid,name=name,asset_class=kind,currency=currency,unit='單位',symbol='S999' if iid=='missing' else None),dict(entity='lot',lot_id=iid,instrument_id=iid,original_quantity=q,original_cost=cost,acquired_on='2025-02-01',locked_quantity=lock,lock_condition='合成限制，待核定解除' if lock!='0' else None,history_complete=True),dict(entity='event',event_id='edge-'+iid,account_id='demo-a',instrument_id=iid,lot_id=iid,kind='opening',effective_date='2025-02-01',quantity=q,amount=cost,currency=currency,fee='0',tax='0')])
    edge.extend([dict(entity='valuation',valuation_id='nav',instrument_id='fund',effective_date='2025-02-01',price='8',currency='USD',method='nav',verification='verified',comparable=True,adopted=True),dict(entity='event',event_id='closed-sale',account_id='demo-a',instrument_id='closed',lot_id='closed',kind='sell',effective_date='2025-02-01',quantity='10',amount='400',fee='0',tax='0')]);apply_batch(db,edge,True)
    import_inputs(db,[dict(record_id='cal-edge',kind='calendar',effective_at=at('2025-02-01','00:00:00'),is_open=False),dict(record_id='edge-coverage',kind='coverage',effective_at=at('2025-02-01','00:00:00'),cash_complete=False,fees_complete=True,holdings_complete=True)],True);snapshot(db,'2025-02-01',quality='estimated');db.commit()
    eout=publish(db,paths,'2025-02-01',scope='all').resolve();edata=json.loads(eout.with_name('report.json').read_text());edata.update(synthetic=True,live_api=False);eout.write_text(render(edata));eout.with_name('report.json').write_text(json.dumps(edata,ensure_ascii=False));db.close()
    # Independent C1 fixture: a different demonstration book, never merged into the main assets.
    cp=Paths(str(root/'comparison'),{'XDG_CONFIG_HOME':str(root/'compare-config'),'XDG_STATE_HOME':str(root/'compare-state')});initialize(cp);cdb=open_store(cp)
    apply_batch(cdb,[dict(entity='account',account_id='a',alias='合成追蹤帳戶'),dict(entity='instrument',instrument_id='i',name='遠岫精密（合成案例）',asset_class='listed_stock',currency='TWD',unit='股',symbol='SIM'),dict(entity='lot',lot_id='lot',instrument_id='i',original_quantity='150',original_cost='7500',acquired_on='2025-01-01',history_complete=True),dict(entity='event',event_id='opening',account_id='a',instrument_id='i',lot_id='lot',kind='opening',effective_date='2025-01-01',quantity='150',amount='7500',fee='0',tax='0'),dict(entity='event',event_id='sale',account_id='a',instrument_id='i',lot_id='lot',kind='sell',effective_date='2025-01-02',quantity='100',amount='5000',fee='20',tax='0')],True)
    feed=[]
    for d in ['2025-01-02','2025-01-03','2025-01-04']:feed.append(dict(record_id='cal'+d,kind='calendar',effective_at=at(d,'00:00:00'),is_open=True,source='FICTIONAL acceptance calendar'))
    feed.extend([market('2025-01-02','SIM',50),market('2025-01-03','SIM',51),market('2025-01-04','SIM',53),market('2025-01-03','0050',40),market('2025-01-04','0050',42),dict(record_id='div',kind='corporate_action',effective_at=at('2025-01-04','09:00:00'),symbol='SIM',action='dividend',per_share='2',paid_at=at('2025-01-04','10:00:00'))]);import_inputs(cdb,feed,True)
    create_case(cdb,dict(case_id='fictional-c1',title='遠岫精密 → 未上市股權',scope='all',links=[{'event_id':'sale','quantity':'100','available_at':at('2025-01-03','09:00:00'),'destinations':[{'paid':'4000','paid_at':at('2025-01-03','10:00:00'),'reference':'4400','valuation_date':'2025-01-04','verified':True,'comparable':True,'adopted':True}]}],buy_fee_rate='0',minimum_buy_fee='0',benchmark='0050'),True)
    for d in ['2025-01-02','2025-01-03','2025-01-04']:evaluate_case(cdb,'fictional-c1',d,persist=True)
    cdb.commit();cout=publish(cdb,cp,'2025-01-04',scope='all');data=json.loads(cout.with_name('report.json').read_text());data.update(synthetic=True,live_api=False);cout.write_text(render(data));cout.with_name('report.json').write_text(json.dumps(data,ensure_ascii=False));cdb.close()
    return {'synthetic_only':True,'temporary_root':str(root),'report':str(out),'comparison_report':str(cout),'edge_report':str(eout)}
