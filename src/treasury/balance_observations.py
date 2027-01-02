"""Private, non-posting balance observations; explicit scope and revision identity."""
import json
from decimal import Decimal
from datetime import datetime
from .fin_core import money,digest
from .model import day,text,ZERO
from .paths import check_path
from .sync_core import LedgerError


def normalize(raw):
    r=dict(raw)
    for key in ('observation_id','owner_id','institution','label','source','scope_key'):
        if not isinstance(r.get(key),str) or not r[key].strip():raise LedgerError('balance_identity_required')
    day(r['date'])
    if r.get('time') is not None:
        datetime.strptime(r['time'],'%H:%M')
    if r.get('balance_kind') not in ('book','available','mixed','points'):raise LedgerError('balance_kind_required')
    if r.get('product') not in ('bank','emoney','candidate','points'):raise LedgerError('balance_product_required')
    if r.get('currency') not in ('TWD','POINTS'):raise LedgerError('balance_currency_required')
    if type(r.get('revision')) is not int or r['revision']<1:raise LedgerError('balance_revision_required')
    r['amount']=text(money(r['amount'])) if r.get('amount') is not None else None
    r['verified']=r.get('verified') is True
    r['user_confirmed']=r.get('user_confirmed') is True
    if r['user_confirmed'] and (r.get('ownership')!='self' or r['amount'] is None or r['product']!='bank'):
        raise LedgerError('balance_user_confirmation_incomplete')
    if r['verified'] and (not r.get('account_id') or not r.get('time') or r.get('ownership')!='self'):
        raise LedgerError('balance_confirmation_incomplete')
    r['identity']=digest([r.get('account_id') or r['scope_key'],r['currency'],r['date'],r.get('time'),r['balance_kind'],r['source'],r['revision']])
    return r


def summarize(records):
    rows=[normalize(r) for r in records]
    ids={}
    for r in rows:
        key=(r['owner_id'],r['scope_key'],r['currency'],r['source'])
        old=ids.get(key)
        if old and old['revision']==r['revision'] and old!=r:raise LedgerError('balance_revision_conflict')
        if not old or r['revision']>old['revision']:ids[key]=r
    active=list(ids.values());scopes={(r['owner_id'],r['scope_key']) for r in active}
    included=[r for r in active if not r.get('review_reference_only') and not any((r['owner_id'],p) in scopes for p in r.get('aggregate_parents',[]))]
    def total(products):
        selected=[r for r in included if r['product'] in products and r['currency']=='TWD']
        if len({(r['owner_id'],r['scope_key'],r['currency']) for r in selected})!=len(selected):return None
        return text(sum((money(r['amount']) for r in selected),ZERO)) if selected and all(r['amount'] is not None for r in selected) else None
    return dict(rows=active,scenarios=dict(bank_only=total(('bank',)),bank_emoney=total(('bank','emoney')),bank_candidate=total(('bank','candidate')),all_candidates=total(('bank','emoney','candidate'))),
                pending=sum(not (r['verified'] or r['user_confirmed']) for r in active),posted=False,emoney=total(('emoney',)),candidate=total(('candidate',)),
                note='截圖範圍試算，混合帳面與可用餘額；不是總現金。缺少的帳戶不補零，同日流水順序未知時待核。')


def after_snapshot(snapshot, flows):
    """No historic flow can be added again; same-day ordering needs real evidence."""
    balance=money(snapshot['amount']) if snapshot.get('amount') is not None else None
    pending=[]
    for r in flows:
        if r['date']<snapshot['date']:continue
        if r['date']==snapshot['date'] and (not r.get('time') or not snapshot.get('time')):pending.append(r);continue
        if (r['date'],r.get('time',''))<=(snapshot['date'],snapshot.get('time','')):continue
        if balance is not None:
            from .fin_core import signed
            balance+=signed(r['amount'])
    return dict(balance=text(balance),pending=pending)


def card_difference(amount, charges, coverage_confirmed=False):
    # Unknown overlap cannot be treated as additional debt.
    if not coverage_confirmed:return None
    known=sum((money(r['amount']) for r in charges),ZERO)
    return text(money(amount)-known)


def load_preview(paths,scope,on=None,overlay=True):
    path=paths.imports/'balance-preview.json'
    if not path.exists():return None
    check_path(path,False)
    if path.is_symlink() or path.stat().st_size>1024*1024:raise LedgerError('balance_preview_invalid')
    data=json.loads(path.read_text())
    records=[r for r in data['observations'] if scope=='all' or r['owner_id']==scope]
    if on:records=[r for r in records if r['date']<=on]
    include_emoney=data.get('include_emoney',True) is not False
    if not include_emoney:records=[r for r in records if r.get('product')!='emoney']
    result=summarize(records)
    from .bank_freshness import project
    result['freshness']=project(paths,scope,result['rows'])
    result['include_emoney']=include_emoney
    result['card_observations']=[r for r in data.get('card_observations',[]) if scope=='all' or r['owner_id']==scope]
    result['include_in_overview']=data.get('include_in_overview') is True
    result['snapshot_dates']=sorted({r['date'] for r in records if r['product'] in ('bank','emoney')})
    result['scenario_requests']=[r for r in data.get('scenario_requests',[]) if scope=='all' or r['owner_id']==scope]
    result['missing']=data.get('missing',[]) if scope=='all' else []
    if overlay:
        from .bank_review import overlay_balances
        overlay_balances(paths,result,scope,on)
    from .bank_profiles import load as load_profiles
    result['account_directory']=load_profiles(paths,scope)
    return result


def settlement_scenarios(preview,settlements):
    if not preview:return
    values=[]
    for s in preview.pop('scenario_requests',[]):
        groups=[g for g in settlements['groups'] if g['account_id']==s['broker_account_id'] and g['active']]
        net=sum((Decimal(g['remaining']) for g in groups),ZERO)
        if s.get('observation_id'):
            row=next((r for r in preview['rows'] if r['observation_id']==s['observation_id']),None)
            base=row['amount'] if row and row['currency']=='TWD' else None
        else:base=preview['scenarios'].get(s.get('scenario'))
        values.append(dict(label=s['label'],amount=text(money(base)+net) if base is not None and groups else None,
                           note='假設沒有其他異動；僅情境試算，未確認交割銀行，不寫入快照。'))
    preview['settlement_scenarios']=values


def apply_overview(paths, report):
    """User-selected snapshot presentation; never changes cash or performance history."""
    from .bank_review import apply_settlements
    from .account_reconciliation import read
    settlements=report.get('analytics',{}).get('settlements')
    if settlements:apply_settlements(read(paths),settlements)
    preview=load_preview(paths,report['scope_id'],report.get('as_of'))
    if not preview:return report
    analytics=report.setdefault('analytics',{})
    analytics['bank_overview']=preview
    finance=analytics.get('finance')
    if not finance or not preview.get('include_in_overview'):return report
    # Filter by report date before summing; never import future balances into history.
    eligible=[r for r in preview['rows'] if r['date']<=report['as_of']]
    current=summarize(eligible)
    balance=current['scenarios']['bank_emoney']
    dates=sorted({r['date'] for r in eligible if r['product'] in ('bank','emoney')})
    preview.update(current)
    preview['snapshot_dates']=dates
    # A complete total or already tracked cash must not receive a second cash layer.
    if finance.get('total_assets') is not None:return report
    if analytics.get('unified',{}).get('available_cash') is not None or any(r.get('asset_class')=='cash' for r in report.get('assets',[])):
        preview['total_reason']='現金已由其他來源追蹤，餘額快照重疊待核'
        return report
    receivable=analytics.get('settlements',{}).get('receivable')
    if balance is None or finance.get('priced_assets') is None or receivable is None:return report
    finance['display_total_assets']=text(money(finance['priced_assets'])+money(receivable)+money(balance))
    finance['display_total_basis']='bank_snapshot'
    exclusions='未確認候選與點數' if any(r['product']=='candidate' for r in current['rows']) else '點數'
    finance['display_total_note']=('銀行與電支依 ' if preview['include_emoney'] else '銀行依 ')+ '、'.join(dates)+' 快照；含待交割應收，排除'+exclusions+'。'
    finance['display_total_components']=dict(priced_assets=finance['priced_assets'],settlement_receivable=receivable,bank_and_emoney=balance)
    return report
