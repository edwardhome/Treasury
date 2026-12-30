"""Scoped manual-source read models. No raw documents, full accounts, or downloader sessions."""
import json
from decimal import Decimal
from collections import defaultdict
from datetime import date,timedelta
from .ctbc_import import summaries,month_after
from .fin_core import facts
from .model import text

def combined_timeline(timeline):
    """Presentation groups only; original funding provenance remains immutable."""
    grouped={}
    for row in timeline:
        key=tuple(row.get(k) for k in ('type','start','end','transfer_date','symbol','currency','status'))
        grouped.setdefault(key,[]).append(row)
    result=[]
    for group in grouped.values():
        r={k:v for k,v in group[0].items() if k!='fund'}
        for k in ('quantity','amount','fee','cost'):
            r[k]=text(sum((Decimal(x[k]) for x in group),Decimal(0))) if all(x.get(k) is not None for x in group) else None
        r['price']=text(sum((Decimal(x['price'])*Decimal(x['quantity']) for x in group),Decimal(0))/Decimal(r['quantity'])) if r['type']=='purchase' and Decimal(r['quantity']) and all(x.get('price') is not None for x in group) else None
        result.append(r)
    return result

def source_status(db,owner,on):
    fs=facts(db,owner,on);by_account=defaultdict(list);sources=defaultdict(list);matches=[]
    for r in fs:
        if r['kind']=='ctbc_observation':by_account[r['account_id']].append(r)
        elif r['kind']=='ctbc_source':sources[r['account_id']].append(r)
        elif r['kind']=='ctbc_transfer_match':matches.append(r)
    results=[];d=date.fromisoformat(on)
    for aid,observations in by_account.items():
        receipts=sources[aid];order={r[0]:i for i,r in enumerate(db.execute('SELECT event_id FROM fin_events ORDER BY rowid'))};receipts.sort(key=lambda r:order[r['event_id']]);latest=receipts[-1] if receipts else {};rows=[r['data'] for r in observations]
        summary=summaries(rows,latest.get('opening'),latest.get('fee_source'))
        for month in summary['months']:month['contributions']=text(Decimal(month['company'])+Decimal(month['self']))
        active=[r for r in rows if not (r['section']=='income_expense' and r['all_zero'])]
        last=max((r['end'] for r in active),default=None);intervals=[]
        for receipt in receipts:
            if not receipt.get('coverage_confirmed'):continue
            for f in receipt['files']:
                if f.get('query_start'):intervals.append([f['query_start'],f['query_end']])
        merged=[]
        for start,end in sorted(intervals):
            if merged and date.fromisoformat(start)<=date.fromisoformat(merged[-1][1])+timedelta(days=1):merged[-1][1]=max(end,merged[-1][1])
            else:merged.append([start,end])
        gaps=[]
        for a,b in zip(merged,merged[1:]):gaps.append([(date.fromisoformat(a[1])+timedelta(days=1)).isoformat(),(date.fromisoformat(b[0])-timedelta(days=1)).isoformat()])
        cadence=latest.get('cadence','monthly');span=3 if cadence=='quarterly' else 1
        current=d.replace(day=1)
        if span==3:current=current.replace(month=((d.month-1)//3)*3+1)
        expected_end=(current-timedelta(days=1)).isoformat();expected_start=month_after(current,-span).isoformat()
        through=merged[-1][1] if merged else None
        status='待補檔' if last is None or last<expected_start or (through and through<expected_end) else '手動來源 · 期間完整性待核' if not through else '手動來源 · 已核期間'
        if through:
            start=date.fromisoformat(through)+timedelta(days=1)
        elif last:
            start=date.fromisoformat(last).replace(day=1)
            if span==3:start=start.replace(month=((start.month-1)//3)*3+1)
        else:start=month_after(current,-span)
        end=month_after(start,span)-timedelta(days=1)
        if not merged:
            gaps=[dict(start=min(r['start'] for r in rows),end=max(r['end'] for r in rows),status='僅有交易日期，完整覆蓋待確認')]
        else:gaps=[dict(start=a,end=b,status='尚未覆蓋') for a,b in gaps]
        linked={eid:m for m in matches for eid in m['observation_ids']}
        timeline=[]
        for r in observations:
            x=r['data'];section=x['section']
            if section=='purchase':timeline.append(dict(type='purchase',start=x['start'],end=x['end'],fund=x['fund'],symbol=x['symbol'],currency=x['currency'],quantity=x['quantity'],amount=x['amount'],price=x['price'],cost_basis='來源購股金額',fee=None,status='已登錄信託批次' if any(p.get('source_observation')==r['event_id'] and p['kind']=='trust_buy' for p in fs) else '歷史參考，不另加持股'))
            elif section=='withdrawal':
                for k in ('sold','withdrawn'):
                    if Decimal(x[k])!=0:timeline.append(dict(type='sale' if k=='sold' else 'transfer',start=x['start'],end=x['end'],transfer_date=x['transfer_date'],fund=x['fund'],symbol=x['symbol'],currency=x['currency'],quantity=x[k],amount=x['sale_amount'] if k=='sold' else None,fee=x['effective_fee'] if not (Decimal(x['sold']) and Decimal(x['withdrawn'])) else None,cost=None,status='已連結既有入庫，未增加股數' if r['event_id'] in linked else '歷史匯撥 · 入庫對應待核' if k=='withdrawn' else '賣出證據，費稅與成本待核'))
        created=max((x['created_at'] for x in db.execute("SELECT created_at,payload FROM fin_events WHERE owner_id=? AND kind='ctbc_source'",(owner,)) if json.loads(x['payload']).get('account_id')==aid),default=None)
        pending=[]
        if any(b['calculated_cash'] is None for b in summary['balances']):pending.append('期初與期末現金餘額待核')
        if any(b['calculated_quantity'] is None for b in summary['balances']):pending.append('目前信託持股待專戶總覽核對')
        if any(Decimal(b['unassigned_fees']) for b in summary['balances']):pending.append('費用扣款來源待核')
        if not through or gaps:pending.append('查詢期間完整性待核')
        if latest.get('company_rights','unknown')=='unknown':pending.append('公司提撥權益與解鎖條款待核')
        if any(r['data']['section']=='withdrawal' and Decimal(r['data']['withdrawn'])>0 and r['event_id'] not in linked for r in observations):pending.append('領回與既有券商入庫的對應待核')
        from .trust_market import projected
        results.append(dict(combined_timeline=combined_timeline(timeline),market_positions=projected(db,aid,rows,on),approval_required=0,pending_reviews=pending,history_only=latest.get('mode','history')=='history',observation_count=len(observations),file_count=len({f['sha256'] for receipt in receipts for f in receipt['files']}),account_id=aid,label=next((r.get('alias','員工信託') for r in reversed(fs) if r['kind'] in ('account','account_update') and r.get('account_id')==aid),'員工信託'),last_import=created,last_transaction=last,verified_through=through,status=status,cadence=cadence,covered=merged,gaps=gaps,suggested=dict(start=start.isoformat(),end=end.isoformat(),available_after=(end+timedelta(days=1)).isoformat()),summary=summary,timeline=timeline,mode=latest.get('mode','history'),unmatched_transfers=sum(r['data']['section']=='withdrawal' and r['event_id'] not in linked for r in observations),downloader='手動下載；無自動登入'))
    return results
