"""Dated, scope-first projections. No credentials or unselected owners are exported."""
from decimal import Decimal
from datetime import date
from .model import ZERO,number,text,day,today,rows,get,positions,ownership,active_events,transfers,cost_state
from .sync_core import LedgerError


def fx(db,base,quote,end):
    if base==quote:return Decimal(1),end
    row=db.execute("SELECT * FROM fx_rates WHERE base_currency=? AND quote_currency=? AND effective_date<=? AND verification='verified' ORDER BY effective_date DESC,recorded_at DESC,rowid DESC LIMIT 1",(base,quote,end)).fetchone()
    return (number(row['rate']),row['effective_date']) if row else (None,None)


def selected_fraction(db,lot_id,end,owner=None,unassigned=False):
    ps=positions(db,end);capacity=sum((p['quantity']+p['pending_quantity'] for (a,l),p in ps.items() if l==lot_id),ZERO)
    if owner is None and not unassigned:return Decimal(1)
    allocation=ownership(db,lot_id,end)
    q=(max(capacity-sum((v['quantity'] for v in allocation.values()),ZERO),ZERO) if unassigned else allocation.get(owner,{}).get('quantity',ZERO))
    return q/capacity if capacity else ZERO


def event_fraction(db,event,end,owner=None,unassigned=False):
    if owner is None and not unassigned:return Decimal(1)
    if event['owner_id']:
        return Decimal(1) if event['owner_id']==owner and not unassigned else ZERO
    return selected_fraction(db,event['lot_id'],min(event['effective_date'],end),owner,unassigned)


def build_report(db,as_of=None,base_currency='TWD',owner=None,scope=None):
    end=day(as_of or today())
    from .source_policy import current
    source_policy=current(db,end)
    if (owner is None)==(scope is None) or scope not in (None,'all','unassigned'):raise LedgerError('explicit_ownership_scope_required')
    label=get(db,'parties','party_id',owner)['name'] if owner else ('全部帳戶持有量（非歸屬加總）' if scope=='all' else '未分配／待確認歸屬')
    events=active_events(db,end);ps=positions(db,end);items=[];ledger=[];warnings=[];monthly={};selected_lots=set();selected_accounts=set();totals={k:ZERO for k in ('priced_assets','liquidatable_value','available_cash','annual_income','principal_return')};excluded=0;income_excluded=0
    for (account_id,lot_id),p in ps.items():
        lot=get(db,'lots','lot_id',lot_id);instrument=get(db,'instruments','instrument_id',lot['instrument_id']);account=get(db,'accounts','account_id',account_id)
        source_basis=source_policy.get('accepted_lots',{}).get(lot_id)
        lot_review=lot['needs_review'] and not source_basis
        fraction=selected_fraction(db,lot_id,end,owner,scope=='unassigned')
        related=[e for e in events if e['lot_id']==lot_id and e['account_id']==account_id]
        scoped_history=[e for e in related if event_fraction(db,e,end,owner,scope=='unassigned')>0]
        if fraction<=0 and not scoped_history:continue
        selected_lots.add(lot_id);selected_accounts.add(account_id)
        qty=p['quantity']*fraction;pending_qty=p['pending_quantity']*fraction
        original=number(lot['original_quantity']);cost=number(lot['original_cost'],True)
        basis=cost_state(db,lot_id,end)
        carrying=basis['remaining_cost']*qty/basis['quantity'] if basis['remaining_cost'] is not None and basis['quantity']>0 else ZERO if qty==0 else None
        pending_cost=p['pending_cost']*fraction
        quotation=db.execute("SELECT * FROM valuations WHERE instrument_id=? AND effective_date<=? AND adopted=1 AND verification IN ('verified','user_supplied') AND comparable=1 ORDER BY effective_date DESC,recorded_at DESC,rowid DESC LIMIT 1",(instrument['instrument_id'],end)).fetchone()
        method='待補價格';price_day=None;reference=None;quote_price=None;stale=False
        if instrument['asset_class']=='cash':reference=qty;method='現金面額';price_day=end;quote_price=Decimal(1)
        elif quotation:
            quote_price=number(quotation['price']);reference=qty*quote_price;price_day=quotation['effective_date'];method=quotation['method'];stale=(date.fromisoformat(end)-date.fromisoformat(price_day)).days>instrument['stale_after_days']
            if quotation['verification']=='user_supplied':method='手動參考價（待核對）'
        elif instrument['asset_class'] in ('unlisted_equity','deposit','private_debt','real_estate','other'):
            reference=carrying;method='成本暫列';price_day=lot['acquired_on']
        if not qty and pending_qty:reference=ZERO
        if reference is not None:reference+=pending_cost
        if carrying is not None:carrying+=pending_cost
        realized=ZERO;realized_unknown=False
        for e in related:
            if e['kind']!='sell':continue
            f=event_fraction(db,e,end,owner,scope=='unassigned')
            if not f:continue
            if basis['disposals'].get(e['event_id']) is None or e['amount'] is None or not (e['net_confirmed'] or (e['fee'] is not None and e['tax'] is not None)):
                realized_unknown=True;continue
            proceeds=number(e['amount']) if e['net_confirmed'] else number(e['amount'])-number(e['fee'])-number(e['tax'])
            realized+=(proceeds-basis['disposals'][e['event_id']])*f
        if realized_unknown:realized=None
        unrealized=reference-carrying if reference is not None and carrying is not None else None
        allocation=ownership(db,lot_id,end)
        total_capacity=sum((v['quantity']+v['pending_quantity'] for (a,l),v in ps.items() if l==lot_id),ZERO)
        lot_locked=min(number(lot['locked_quantity']),total_capacity)
        if lot['lock_until'] and lot['lock_until']<end and not lot['lock_condition']:lot_locked=ZERO
        if lot['lock_condition']:lot_locked=total_capacity
        scope_locked=(allocation.get(owner,{}).get('locked_quantity',ZERO) if owner else sum((v['locked_quantity'] for v in allocation.values()),ZERO))
        account_fraction=(p['quantity']+p['pending_quantity'])/total_capacity if total_capacity else ZERO
        locked=min(qty,max(lot_locked*fraction*account_fraction,scope_locked*account_fraction))
        ratio,fx_day=fx(db,instrument['currency'],base_currency,end)
        converted=reference*ratio if reference is not None and ratio is not None else None
        liquid=ZERO
        if (instrument['asset_class']=='cash' or instrument['liquidatable']) and not stale and not lot_review and quote_price is not None and (quotation is None or quotation['verification']=='verified'):
            liquid=max(qty-locked,ZERO)*quote_price
        liquid_converted=liquid*ratio if ratio is not None else None
        available=(max(qty-locked,ZERO)*ratio if instrument['asset_class']=='cash' and ratio is not None else ZERO)
        status=('已付款待交割' if pending_qty and not qty else '部分退出' if p['sold'] and qty else '已持有' if qty else '結清' if p['sold'] else '預計')
        if converted is not None:totals['priced_assets']+=converted
        elif qty or pending_qty:excluded+=1
        if liquid_converted is not None:totals['liquidatable_value']+=liquid_converted
        totals['available_cash']+=available
        reasons=[]
        if reference is None:reasons.append('缺估值')
        if ratio is None:reasons.append('缺匯率：'+instrument['currency']+' → '+base_currency)
        if quotation and quotation['verification']=='user_supplied':reasons.append('手動參考股價，尚未與行情或券商核對')
        if stale:reasons.append('價格逾期：'+price_day)
        if lot_review:reasons.append('歷史批次待核')
        if carrying is None:reasons.append('缺成本')
        if scope=='all' and sum((v['quantity'] for v in allocation.values()),ZERO)<total_capacity:reasons.append('部分歸屬待確認')
        for reason in reasons:warnings.append({'lot_id':lot_id,'instrument':instrument['name'],'reason':reason})
        timeline=[]
        for q in rows(db,'SELECT * FROM valuations WHERE instrument_id=? AND effective_date<=? ORDER BY effective_date,recorded_at',(instrument['instrument_id'],end)):
            timeline.append({**{k:q[k] for k in ('effective_date','recorded_at','price','currency','method','verification','comparable','adopted','share_class')},'source':get(db,'sources','source_id',q['source_id'])['label']})
        items.append(dict(account=account['alias'],account_id=account_id,instrument_id=instrument['instrument_id'],name=instrument['name'],asset_class=instrument['asset_class'],currency=instrument['currency'],unit=instrument['unit'],symbol=instrument['symbol'],market=instrument['market'],share_class=instrument['share_class'],lot_id=lot_id,acquired_on=lot['acquired_on'],quantity=text(qty),average_cost=text((carrying-pending_cost)/qty) if carrying is not None and qty else None,reference_price=text(quote_price),pending_quantity=text(pending_qty),cost=text(carrying),reference_value=text(reference),unrealized_change=text(unrealized),realized_pnl=text(realized),converted_value=text(converted),locked_quantity=text(locked),lock_until=lot['lock_until'],lock_condition=lot['lock_condition'],liquidatable_value=text(liquid_converted),available_cash=text(available),valuation_method=method,valuation_date=price_day,fx_date=fx_day,fx_direction=instrument['currency']+'/'+base_currency,status=status,history_complete=bool(lot['history_complete']),warnings=reasons,valuations=timeline))
        if source_basis:items[-1]['source_basis']=source_basis
    for e in events:
        if e['lot_id'] not in selected_lots:continue
        fraction=event_fraction(db,e,end,owner,scope=='unassigned')
        if fraction<=0:continue
        instrument=get(db,'instruments','instrument_id',e['instrument_id']);account=get(db,'accounts','account_id',e['account_id']);source=get(db,'sources','source_id',e['source_id'])
        q=number(e['quantity'],True,True);amount=number(e['amount'],True)
        ledger.append({'event_id':e['event_id'],'date':e['effective_date'],'recorded_at':e['recorded_at'],'kind':e['kind'],'account':account['alias'],'name':instrument['name'],'lot_id':e['lot_id'],'quantity':text(q*fraction) if q is not None else None,'amount':text(amount*fraction) if amount is not None else None,'currency':e['currency'],'fee':text(number(e['fee'])*fraction) if e['fee'] is not None else None,'tax':text(number(e['tax'])*fraction) if e['tax'] is not None else None,'source':source['label'],'net_confirmed':bool(e['net_confirmed'])})
        if e['kind'] not in ('dividend','interest','estimated_income','principal_return','cash_deposit','cash_withdrawal'):continue
        month=e['effective_date'][:7];key=(month,e['currency']);m=monthly.setdefault(key,{'month':month,'currency':e['currency'],'actual_income':ZERO,'estimated_income':ZERO,'principal_return':ZERO,'external_deposit':ZERO,'external_withdrawal':ZERO})
        field={'dividend':'actual_income','interest':'actual_income','estimated_income':'estimated_income','principal_return':'principal_return','cash_deposit':'external_deposit','cash_withdrawal':'external_withdrawal'}[e['kind']]
        value=(amount or ZERO)*fraction;m[field]+=value
        if e['effective_date'][:4]==end[:4] and field in ('actual_income','principal_return'):
            rate,_=fx(db,e['currency'],base_currency,e['effective_date'])
            if rate is None:income_excluded+=1
            else:totals['annual_income' if field=='actual_income' else 'principal_return']+=value*rate
    monthly_output=[{k:text(v) if isinstance(v,Decimal) else v for k,v in m.items()} for _,m in sorted(monthly.items())]
    in_transit=[]
    for tid,group in transfers(events).items():
        if group['status']=='in_transit' and any(e['lot_id'] in selected_lots for e in group['rows']):
            in_transit.append({'transfer_id':tid,'status':'在途待核'});warnings.append({'reason':'移倉雙邊尚未平衡','transfer_id':tid})
    fees_complete=all(e['net_confirmed'] or (e['fee'] is not None and e['tax'] is not None) for e in events if e['lot_id'] in selected_lots and e['kind'] in ('opening','acquire','sell','payment') and event_fraction(db,e,end,owner,scope=='unassigned')>0)
    cumulative=None
    if fees_complete and items and all(i['history_complete'] and i['realized_pnl'] is not None and i['unrealized_change'] is not None for i in items) and excluded==0 and not warnings:
        cumulative=ZERO
        for i in items:
            rate,_=fx(db,i['currency'],base_currency,end);cumulative+=(number(i['realized_pnl'],signed=True)+number(i['unrealized_change'],signed=True))*rate
    if cumulative is not None:
        for e in events:
            if e['kind'] not in ('dividend','interest') or e['lot_id'] not in selected_lots:continue
            fraction=event_fraction(db,e,end,owner,scope=='unassigned')
            if not fraction:continue
            rate,_=fx(db,e['currency'],base_currency,e['effective_date'])
            if rate is None:cumulative=None;break
            cumulative+=number(e['amount'])*fraction*rate
    management=[]
    for account_id in sorted(selected_accounts):
        account=get(db,'accounts','account_id',account_id)
        run=db.execute('SELECT status,finished_at FROM sync_runs WHERE account_id=? ORDER BY started_at DESC LIMIT 1',(account_id,)).fetchone()
        management.append({'account':account['alias'],'broker':account['broker'],'sync_status':run['status'] if run else '尚未同步','updated_at':run['finished_at'] if run else None})
    stock_activity=[];stock_reconciliation=[]
    if scope=='all':
        from .sync_core import latest_snapshot,latest_positions
        for account in rows(db,'SELECT account_id,alias,broker FROM accounts ORDER BY account_id'):
            if account['account_id'] not in selected_accounts:
                run=db.execute('SELECT status,finished_at FROM sync_runs WHERE account_id=? ORDER BY started_at DESC LIMIT 1',(account['account_id'],)).fetchone()
                management.append({'account':account['alias'],'broker':account['broker'],'sync_status':run['status'] if run else '尚未同步','updated_at':run['finished_at'] if run else None})
            for fill in rows(db,'SELECT * FROM fills WHERE account_id=? AND day<=?',(account['account_id'],end)):
                stock_activity.append(dict(account=account['alias'],**{k:fill[k] for k in ('day','symbol','side','shares','price')}))
            snapshot=db.execute("SELECT * FROM position_snapshots WHERE account_id=? AND broker_day<=? AND status IN ('valid','baseline') ORDER BY broker_day DESC,snapshot_id DESC LIMIT 1",(account['account_id'],end)).fetchone()
            if snapshot and snapshot['broker_day']<=end:
                for symbol,qty in [(r['symbol'],r['shares']) for r in db.execute('SELECT symbol,shares FROM position_rows WHERE snapshot_id=?',(snapshot['snapshot_id'],))]:stock_reconciliation.append({'account':account['alias'],'day':snapshot['broker_day'],'symbol':symbol,'shares':qty,'snapshot_status':snapshot['status']})
        for conflict in rows(db,'SELECT category FROM event_conflicts'):
            warnings.append({'reason':'來源識別衝突待核：'+conflict['category']});cumulative=None
        for review in rows(db,"SELECT category FROM reviews WHERE status='pending'"):
            warnings.append({'reason':review['category']})
        if stock_activity and db.execute("SELECT 1 FROM reviews WHERE status='pending' LIMIT 1").fetchone():cumulative=None
    result = {'version':'0.3','scope':label,'scope_id':owner or scope,'as_of':end,'base_currency':base_currency,'totals':{**{k:text(v) for k,v in totals.items()},'cumulative_pnl':text(cumulative),'excluded_asset_count':excluded,'excluded_income_count':income_excluded},'assets':items,'ledger':ledger,'cashflow':monthly_output,'warnings':warnings,'in_transit':in_transit,'management':management,'stock_activity':stock_activity,'stock_reconciliation':stock_reconciliation,'incomplete_history':any(not i['history_complete'] for i in items),'note':'未建立負債資料；本報表為總資產。缺成本、費稅或歷史覆蓋時，不宣稱完整累積獲利。'}

    from .finance import apply_holdings
    return apply_holdings(db,result)
