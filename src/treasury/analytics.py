"""Versioned local analytic inputs and daily, cash-flow-aware asset snapshots."""
import hashlib,json
from datetime import datetime,date,timedelta,timezone
from decimal import Decimal
from .model import number,text,day,ident,get,register,rows,today,ZERO
from .portfolio import build_report
from .sync_core import LedgerError,now
TW=timezone(timedelta(hours=8))
KINDS={'portfolio_observation','calendar','coverage','cash','settlement','broker_settlement','settlement_receipt','market_daily','benchmark_daily','corporate_action','flow_valuation','performance_endpoint'}

def stamp(value):
    try:
        result=datetime.fromisoformat(str(value).replace('Z','+00:00'))
        if result.tzinfo is None:raise ValueError()
        return result.astimezone(TW).isoformat(timespec='microseconds')
    except (ValueError,TypeError):raise LedgerError('timezone_aware_timestamp_required') from None

def encoded(value):return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'))
def fingerprint(value):return hashlib.sha256(encoded(value).encode()).hexdigest()
def amount(r,key,nullable=False,signed=False):
    value=number(r.get(key),nullable,signed)
    r[key]=text(value.normalize()) if value is not None else None;return r[key]

def inputs(db,kind,scope=None,end=None,portfolio_range='all'):
    data=[]
    for row in db.execute('SELECT payload FROM analytical_inputs WHERE kind=? ORDER BY effective_at,recorded_at,rowid',(kind,)):
        r=json.loads(row[0])
        if kind not in ('calendar','market_daily','benchmark_daily','corporate_action') and r.get('portfolio_range','all')!=portfolio_range:continue
        if scope not in (None,'all') and r['scope']!=scope:continue
        if end and r['effective_at'][:10]>end:continue
        data.append(r)
    superseded={r.get('supersedes') for r in data}
    return [r for r in data if r['record_id'] not in superseded]

def validate_input(db,record,retry=False):
    r=dict(record);kind=r['kind'];ident(r['record_id'])
    if kind not in KINDS:raise LedgerError('analytic_input_kind_invalid')
    r['effective_at']=stamp(r['effective_at']);r.setdefault('scope','market' if kind in ('calendar','market_daily','benchmark_daily','corporate_action') else 'all')
    ident(r['scope'])
    if r.get('portfolio_range','all') not in ('all','listed','exclude_0050'):raise LedgerError('portfolio_range_invalid')
    if r.get('account_id'):get(db,'accounts','account_id',r['account_id'])
    if r.get('supersedes'):
        old=db.execute('SELECT * FROM analytical_inputs WHERE record_id=?',(r['supersedes'],)).fetchone()
        if not old or old['kind']!=kind or old['scope']!=r['scope'] or old['account_id']!=r.get('account_id'):raise LedgerError('invalid_input_revision')
        if not retry and any(json.loads(x[0]).get('supersedes')==r['supersedes'] for x in db.execute('SELECT payload FROM analytical_inputs')):raise LedgerError('input_revision_already_superseded')
    if kind=='portfolio_observation':
        from .observations import validate
        validate(r)
    elif kind in ('broker_settlement','settlement_receipt'):
        amount(r,'amount',signed=True)
        from .settlements import validate
        validate(db,r)
    elif kind=='calendar':
        if type(r.get('is_open')) is not bool:raise LedgerError('calendar_open_flag_required')
        r.setdefault('exchange','TW');r.setdefault('source','manual_calendar')
    elif kind=='coverage':
        for k in ('cash_complete','fees_complete','holdings_complete'):
            if type(r.get(k)) is not bool:raise LedgerError('explicit_completeness_required')
    elif kind=='cash':
        if r.get('category') not in ('opening','deposit','withdrawal','dividend','interest','internal','adjustment'):raise LedgerError('cash_category_invalid')
        amount(r,'amount',signed=True)
        if r['category']=='deposit' and number(r['amount'],signed=True)<0:raise LedgerError('deposit_direction')
        if r['category']=='withdrawal' and number(r['amount'],signed=True)>0:raise LedgerError('withdrawal_direction')
        if r['category']=='internal' and not r.get('transfer_id'):raise LedgerError('internal_cash_requires_transfer_id')
        r.setdefault('currency','TWD')
    elif kind=='settlement':
        amount(r,'amount',signed=True)
        if type(r.get('fees_known')) is not bool:raise LedgerError('settlement_fee_state_required')
        if r.get('settled_at'):r['settled_at']=stamp(r['settled_at'])
        if r.get('settled_at') and r['settled_at']<r['effective_at']:raise LedgerError('settlement_precedes_trade')
        r.setdefault('currency','TWD')
    elif kind=='market_daily':
        ident(r['symbol']);r['day']=day(r.get('day',r['effective_at'][:10]));r.setdefault('exchange','TW');r.setdefault('source','manual_market')
        if r.get('adjusted') is not False:raise LedgerError('unadjusted_prices_required')
        for k in ('open','high','low','close'):amount(r,k)
        amount(r,'change',signed=True)
        o,h,l,c=(number(r[k]) for k in ('open','high','low','close'))
        if not ZERO<l<=min(o,c)<=max(o,c)<=h:raise LedgerError('invalid_ohlc')
        reference=c-number(r['change'],signed=True)
        if reference<=0:raise LedgerError('invalid_reference_price')
        r['reference_price']=text(reference);r['change_ratio']=text((c-reference)/reference)
        if r['day']!=r['effective_at'][:10]:raise LedgerError('market_day_mismatch')
    elif kind=='benchmark_daily':
        if r.get('basis') not in ('price','total_return'):raise LedgerError('benchmark_basis_required')
        ident(r['benchmark']);amount(r,'value')
        if number(r['value'])<=0:raise LedgerError('benchmark_positive_required')
        if not r.get('source'):raise LedgerError('benchmark_source_required')
        r.setdefault('currency','TWD')
    elif kind=='corporate_action':
        ident(r['symbol'])
        if r.get('action') not in ('split','dividend'):raise LedgerError('corporate_action_invalid')
        amount(r,'ratio' if r['action']=='split' else 'per_share')
        if r['action']=='split' and number(r['ratio'])<=0:raise LedgerError('split_ratio_invalid')
        if r.get('paid_at'):r['paid_at']=stamp(r['paid_at'])
        if r.get('eligibility_at'):r['eligibility_at']=stamp(r['eligibility_at'])
    elif kind=='flow_valuation':
        for key in ('before','after'):amount(r,key,nullable=True)
        amount(r,'flow',signed=True)
        if r['before'] is not None and r['after'] is not None and number(r['after'])-number(r['before'])!=number(r['flow'],signed=True):raise LedgerError('flow_valuation_does_not_balance')
    elif kind=='performance_endpoint':
        amount(r,'value',nullable=True);r.setdefault('quality','verified')
        if r['quality'] not in ('verified','estimated','partial','gap'):raise LedgerError('endpoint_quality_invalid')
        if type(r.get('official_close')) is not bool:raise LedgerError('official_close_flag_required')
    return r

def put_input(db,record):
    # Idempotence is checked before the supersession guard.
    previous=db.execute('SELECT payload FROM analytical_inputs WHERE record_id=?',(record['record_id'],)).fetchone()
    if previous:
        normalized=validate_input(db,record,retry=True)
        old=json.loads(previous[0])
        if any(old.get(k)!=v for k,v in normalized.items()):raise LedgerError('analytic_input_conflict')
        return 'duplicate'
    r=validate_input(db,record)
    db.execute('INSERT INTO analytical_inputs VALUES(?,?,?,?,?,?,?)',(r['record_id'],r['kind'],r['effective_at'],r['scope'],r.get('account_id'),encoded(r),now()))
    if r['kind']=='market_daily':
        sid='market-'+fingerprint(r['source'])[:16]
        register(db,{'entity':'source','source_id':sid,'kind':'market','label':r['source']})
        for instrument in rows(db,"SELECT * FROM instruments WHERE symbol=? AND asset_class='listed_stock'",(r['symbol'],)):
            register(db,{'entity':'valuation','valuation_id':'price-'+fingerprint([r['record_id'],instrument['instrument_id']]),'instrument_id':instrument['instrument_id'],'effective_date':r['day'],'price':r['close'],'currency':instrument['currency'],'method':'market','source_id':sid,'verification':'verified','comparable':True,'adopted':True,'share_class':instrument['share_class']})
    if r['kind'] not in ('calendar','benchmark_daily','portfolio_observation'):
        db.execute('INSERT OR IGNORE INTO recalculation_queue VALUES(?,?,?)',(r['scope'],r['effective_at'][:10],r['kind']))
    return 'new'

def import_inputs(db,records,commit=False):
    db.execute('BEGIN IMMEDIATE');result={'new':0,'duplicate':0,'committed':commit}
    try:
        for r in records:result[put_input(db,r)]+=1
        if commit:
            db.commit();result['rebuilt_snapshots']=refresh_snapshots(db)
        else:db.rollback()
        return result
    except BaseException:db.rollback();raise

def calendar(db,on):
    rs=[r for r in inputs(db,'calendar',end=on) if r['effective_at'][:10]==on]
    return rs[-1] if rs else None

def cash_state(db,scope,on,currency='TWD'):
    coverage=inputs(db,'coverage',scope,on);coverage=coverage[-1] if coverage else {}
    cash=ZERO;external=ZERO;cum_external=ZERO;missing=[]
    for r in inputs(db,'cash',scope,on):
        if r['currency']!=currency:missing.append('現金匯率待補');continue
        v=number(r['amount'],signed=True);cash+=v
        if r['category'] in ('deposit','withdrawal'):
            cum_external+=v
            if r['effective_at'][:10]==on:external+=v
    receivable=ZERO;payable=ZERO
    from .settlements import reconcile
    groups,legacy = reconcile(db,scope,on)
    for group in groups:
        if '待核' in group['status']:missing.append(group['status'])
        if not group['active']:continue
        if group['currency']!=currency:missing.append('交割匯率待補');continue
        value=number(group['remaining'],signed=True)
        # Receipt links refer to existing FIN cash, counted once here in analytic cash.
        cash+=number(group['received'],signed=True)
        if value>=0:receivable+=value
        else:payable-=value
    for r in legacy:
        if r['currency']!=currency:missing.append('交割匯率待補');continue
        v=number(r['amount'],signed=True)
        if not r['fees_known']:missing.append('交割費稅待補')
        if r.get('settled_at') and r['settled_at'][:10]<=on:cash+=v
        elif v>=0:receivable+=v
        else:payable-=v
    if not coverage.get('cash_complete'):missing.append('現金與範圍歸屬待補')
    if not coverage.get('fees_complete'):missing.append('費稅覆蓋待補')
    if not coverage.get('holdings_complete'):missing.append('期初持倉覆蓋待補')
    return dict(cash=cash,receivable=receivable,payable=payable,external=external,cumulative_external=cum_external,reasons=sorted(set(missing)))

def scope_args(scope):return {'scope':scope} if scope in ('all','unassigned') else {'owner':scope}
def active_snapshots(db,scope,currency='TWD'):
    return [json.loads(r[0]) for r in db.execute('SELECT payload FROM daily_snapshots WHERE scope=? AND currency=? AND active=1 ORDER BY day',(scope,currency))]

def source_revision(db,on):
    # Inputs and events are immutable; new revisions get new rows, including late corrections.
    values=[]
    for table in ('asset_events','valuations','fx_rates','allocations'):
        values.append(tuple(db.execute('SELECT count(*),coalesce(max(rowid),0) FROM '+table+' WHERE effective_date<=?',(on,)).fetchone()))
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='holding_states'").fetchone():
        for table in ('holding_states','pledge_contracts','pledge_collateral','loan_interest_history','loan_payments','receivables','receivable_payments','finance_settings'):
            count=tuple(db.execute('SELECT count(*),coalesce(max(rowid),0) FROM '+table+' WHERE effective_date<=?',(on,)).fetchone())
            if count[0]:values.append((table,)+count)
    values.append(tuple(db.execute("SELECT count(*),coalesce(max(rowid),0) FROM analytical_inputs WHERE substr(effective_at,1,10)<=? AND kind IN ('calendar','coverage','cash','settlement','broker_settlement','settlement_receipt','market_daily','corporate_action') AND coalesce(json_extract(payload,'$.portfolio_range'),'all')='all'",(on,)).fetchone()))
    return fingerprint(values)

def refresh_snapshots(db):
    changed=0
    for scope in [r[0] for r in db.execute('SELECT DISTINCT scope FROM daily_snapshots WHERE active=1')]:
        for old in active_snapshots(db,scope):
            if old.get('source_revision')!=source_revision(db,old['day']):
                snapshot(db,old['day'],scope,old['currency'],old.get('source_type','estimated'),'source input or event correction');changed+=1
    db.commit();return changed

def snapshot(db,on,scope='all',currency='TWD',quality='verified',reason=None,commit=True):
    on=day(on)
    if quality not in ('verified','estimated'):raise LedgerError('snapshot_source_quality_required')
    report=build_report(db,on,currency,**scope_args(scope));cs=cash_state(db,scope,on,currency)
    cal=calendar(db,on);reasons=list(cs['reasons']);assets=report['assets']
    if cal is None:reasons.append('交易日曆待補')
    if report['totals']['excluded_asset_count']:reasons.append('資產估值或匯率待補')
    for a in assets:
        if a['asset_class']=='listed_stock' and number(a['quantity'])>0:
            if cal and cal['is_open'] and a['valuation_date']!=on:reasons.append('缺當日收盤行情')
            if a['valuation_method'].startswith('手動'):reasons.append('行情來源待核')
    stock=sum((number(a['converted_value']) for a in assets if a['asset_class']=='listed_stock' and a['converted_value'] is not None),ZERO)
    priced=number(report['totals']['priced_assets'])
    # Cash instrument lots and the separate cash journal are mutually exclusive views.
    book_cash=sum((number(a['converted_value']) for a in assets if a['asset_class']=='cash' and a['converted_value'] is not None),ZERO)
    if book_cash and any(inputs(db,k,scope,on) for k in ('cash','settlement')):reasons.append('現金帳本重疊需明確配對')
    subtotal=priced+cs['cash']+cs['receivable']-cs['payable']
    before=(date.fromisoformat(on)-timedelta(days=1)).isoformat()
    from .source_policy import current
    if current(db,on)!=current(db,before):reasons.append('持倉來源切換日，不計投資損益')
    complete=None if reasons else subtotal
    previous=next((s for s in active_snapshots(db,scope,currency) if s['day']==before),None)
    pnl=complete-number(previous['total_value'])-cs['external'] if complete is not None and previous and previous['total_value'] is not None else None
    data={'schema_version':4,'source_revision':source_revision(db,on),'scope':scope,'day':on,'as_of':on+'T18:30:00+08:00','currency':currency,'source_type':quality,'quality':'partial' if reasons else quality,'stock_value':text(stock),'priced_assets':text(priced),'subtotal':text(subtotal),'total_value':text(complete),'cash':text(cs['cash']) if not any('現金' in x for x in reasons) else None,'receivable':text(cs['receivable']),'payable':text(cs['payable']),'net_flow':text(cs['external']),'cumulative_net_flow':text(cs['cumulative_external']),'daily_pnl':text(pnl),'reasons':sorted(set(reasons)),'items':assets,'is_open':cal['is_open'] if cal else None}
    from .performance import twr
    flow=[f for f in inputs(db,'flow_valuation',scope,on) if f['effective_at'][:10]==on]
    external=[f for f in inputs(db,'cash',scope,on) if f['effective_at'][:10]==on and f['category'] in ('deposit','withdrawal')]
    known=all(any(f.get('cash_id')==c['record_id'] or f['effective_at']==c['effective_at'] and f['flow']==c['amount'] for f in flow) for c in external)
    rate,why=twr(previous['total_value'] if previous else None,complete,flow) if known else (None,'金流前後估值待補')
    data['daily_return']=text(rate);data['return_reason']=why
    digest=fingerprint(data);old=db.execute('SELECT * FROM daily_snapshots WHERE scope=? AND day=? AND currency=? AND active=1',(scope,on,currency)).fetchone()
    if old and old['input_hash']==digest:return json.loads(old['payload'])
    if old and old['quality']=='verified' and quality=='estimated':raise LedgerError('estimated_cannot_replace_verified_snapshot')
    if old and not reason:raise LedgerError('snapshot_revision_reason_required')
    revision=old['revision']+1 if old else 1;data['revision']=revision
    if not commit:return data
    db.execute('SAVEPOINT daily_snapshot')
    try:
        if old:db.execute('UPDATE daily_snapshots SET active=0 WHERE snapshot_id=?',(old['snapshot_id'],))
        cursor=db.execute('INSERT INTO daily_snapshots(scope,day,currency,revision,active,input_hash,quality,reason,payload,recorded_at) VALUES(?,?,?,?,1,?,?,?,?,?)',(scope,on,currency,revision,digest,data['quality'],reason,encoded(data),now()))
        for i,item in enumerate(assets):db.execute('INSERT INTO daily_snapshot_items VALUES(?,?,?)',(cursor.lastrowid,i,encoded(item)))
        db.execute('RELEASE daily_snapshot')
    except BaseException:db.execute('ROLLBACK TO daily_snapshot');db.execute('RELEASE daily_snapshot');raise
    return data

def backfill(db,start,end,scope='all',currency='TWD',reason='historical reconstruction'):
    result=[];current=date.fromisoformat(day(start));last=date.fromisoformat(day(end))
    if current>last:raise LedgerError('invalid_date_range')
    while current<=last:
        on=current.isoformat()
        first=db.execute('SELECT min(effective_date) FROM asset_events').fetchone()[0]
        if first is None or on<first:result.append({'day':on,'quality':'gap','reasons':['缺可信期初']})
        else:
            try:result.append(snapshot(db,on,scope,currency,'estimated',reason))
            except LedgerError as exc:
                if exc.category!='estimated_cannot_replace_verified_snapshot':raise
                result.append(next(s for s in active_snapshots(db,scope,currency) if s['day']==on))
        current+=timedelta(days=1)
    return result
