"""One-click bank checks. Store acknowledgements, never initiate bank transfers."""
import copy
import json
import sqlite3
from . import account_reconciliation as R
from .review_editor import ReviewError,authorize,fingerprint
from .storage import connect
from .sync_core import LedgerError


def group_version(g):
    return fingerprint([g['record_id'],g['group_key'],g['amount'],g['evidence']])


def apply_settlements(state,report):
    if 'groups' not in report:return report
    latest={}
    for r in state['settlements']:
        if r['recorded_at'][:10]<=report['as_of']:latest[r['group_key']]=r
    for g in report['groups']:
        # Cached published reports may already contain an older overlay. Restore
        # the broker/bank result first, including after an acknowledgement undo.
        fields=('status','remaining','received','bank_verification_due')
        base=g.setdefault('review_base',{k:g[k] for k in fields})
        g.update(base)
        for k in ('manual_review','manually_received','manual_conflict'):g.pop(k,None)
        r=latest.get(g['group_key'])
        if not r:continue
        g['manual_review']=r
        if r['status']=='received' and r['source_version']==group_version(g) and g['active']:
            g.update(status='本人確認已入帳',remaining='0',received=g['amount'],bank_verification_due=False,manually_received=True)
        elif r['status']=='received':
            g.update(status='交割資料已更新，請重新審核',manual_conflict=True)
    report['receivable']=R.text(sum((R.amount(g['remaining']) for g in report['groups'] if g['active'] and R.amount(g['remaining'])>0),R.amount('0')))
    report['bank_verification_count']=sum(g['bank_verification_due'] for g in report['groups'])
    report['note']='可由本人確認交割已入帳；這只核銷待交割狀態，不會自動加減銀行餘額。銀行餘額應包含已入帳款項。'
    return report


def listing(paths,state=None,source=None):
    from .reconciliation_sources import load,key
    from .balance_observations import load_preview
    state=R.read(paths) if state is None else state
    source=load(paths) if source is None else source
    m=R.model(state,source)
    preview=load_preview(paths,'all',overlay=False)
    observations={}
    for r in (preview or {}).get('rows',[]):
        if r['product']=='bank' and r['currency']=='TWD':
            observations[key(r['owner_id'],r.get('account_id') or 'candidate:'+r['scope_key'],'book')]=r
    balances=[]
    for row in m['items']:
        a=row['account']
        if a['kind']!='book' or a['level']=='reference':continue
        candidate=observations.get(a['id'])
        actual=row['estimate']
        as_of=row['confirmed_at'];basis='人工確認後推算'
        if actual is None and candidate:
            actual=candidate['amount'];as_of=candidate['date']+('T'+candidate['time']+':00+08:00' if candidate.get('time') else '')
            basis='原有餘額快照'
        last=row['history'][-1] if row['history'] else None
        balances.append(dict(id=a['id'],label=a['label'],owner_id=a['owner_id'],currency=a['currency'],amount=actual,
            basis=basis if actual is not None else '尚無餘額',as_of=as_of,kind='帳面餘額',
            reviewed=bool(last and not row['flows'] and actual==row['confirmed']),reviewed_at=last['recorded_at'] if last else None,
            pending_differences=sum(h['difference_state']=='pending' for h in row['history']),pending_flows=len(row['pending'])))
    db=connect(paths.db,readonly=True)
    try:
        from .settlements import report
        settlements=report(db,'all',R.now()[:10])
    finally:db.close()
    versions=[dict(group_key=g['group_key'],version=group_version(g),remaining=g['remaining'],active=g['active']) for g in settlements['groups']]
    apply_settlements(state,settlements)
    # Ignore rendering timestamps, but include every value the user is approving.
    version=fingerprint([R.token(state,source),balances,versions])
    return dict(balances=balances,settlements=settlements,token=version,version=state['version'],formal_ledger_writes=0)


def approval_rows(view,body):
    selected=body.get('accounts')
    if not isinstance(selected,list) or not 1<=len(selected)<=100:raise ReviewError('no_accounts_selected')
    known={a['id']:a for a in view['balances']};seen=set();rows=[];cutoff=R.now()
    for item in selected:
        if not isinstance(item,dict) or set(item)-{'id','actual'}:raise ReviewError('invalid_request')
        ident=item.get('id')
        if ident not in known or ident in seen:raise ReviewError('invalid_account')
        seen.add(ident);a=known[ident];actual=item.get('actual',a['amount'])
        if actual in (None,''):raise ReviewError('actual_balance_required')
        actual=R.text(R.amount(actual))
        rows.append(dict(account_key=ident,actual=actual,cutoff=cutoff,action='hold',
                         note='銀行頁面人工校正並審核' if 'actual' in item else '本人核對目前顯示餘額無誤'))
    return rows


def save_settlement(db,view,body,state):
    if body.get('status') not in ('received','pending'):raise ReviewError('invalid_status')
    g=next((g for g in view['settlements']['groups'] if g['group_key']==body.get('group_key')),None)
    if not g or not g['active']:raise ReviewError('settlement_not_available')
    if body['status']=='received' and R.amount(g['remaining'])==0:raise ReviewError('settlement_already_received',409)
    if body['status']=='pending' and not g.get('manually_received'):raise ReviewError('settlement_not_manual')
    row=dict(group_key=g['group_key'],source_version=group_version(g),status=body['status'],amount=g['amount'],
             owner_id=g['scope'],recorded_at=R.now(),actor='local-editor',version=state['version']+1,
             note='本人確認銀行已入帳；不自動加減銀行餘額' if body['status']=='received' else '本人撤回入帳確認')
    db.execute('INSERT INTO reconciliation_settlements(payload) VALUES(?)',(json.dumps(row,ensure_ascii=False),))


def overlay_balances(paths,preview,scope,on=None):
    """Replace the same bank snapshot with the reviewed value; never add it twice."""
    from .reconciliation_sources import load,key
    from .balance_observations import summarize
    state=R.read(paths)
    if not state['versions']:return preview
    cutoff=R.now() if not on or on>=R.now()[:10] else on+'T23:59:59+08:00'
    m=R.model(state,load(paths),cutoff,scope)
    items={r['account']['id']:r for r in m['items'] if r['account']['kind']=='book' and r['estimate'] is not None}
    by_key={key(r['account']['owner_id'],r['account']['account_id'],'book'):r for r in items.values()}
    used=set();rows=copy.deepcopy(preview['rows'])
    scope_keys={}
    for r in rows:
        if r['product']!='bank':continue
        k=key(r['owner_id'],r.get('account_id') or 'candidate:'+r['scope_key'],'book')
        scope_keys[k]=r['scope_key']
        if k not in by_key:continue
        item=by_key[k];used.add(item['account']['id'])
        r['review_reference_only']=item['account']['level']=='reference'
        r.update(amount=item['estimate'],date=cutoff[:10],time=cutoff[11:16],reviewed_at=item['history'][-1]['recorded_at'],
                 confirmed_at=item['confirmed_at'],user_confirmed=r.get('ownership')=='self',review_basis='人工確認後推算')
    for k,item in items.items():
        if k in used:continue
        a=item['account'];scope_keys[k]='review:'+a['id']
        rows.append(dict(observation_id='review:'+a['id'],owner_id=a['owner_id'],account_id=a['account_id'],institution=a['label'],label=a['label'],
             source='manual_review',scope_key=scope_keys[k],currency='TWD',product='bank',balance_kind='book',ownership='self',
             amount=item['estimate'],date=cutoff[:10],time=cutoff[11:16],revision=state['version'],verified=True,user_confirmed=True,
             confirmed_at=item['confirmed_at'],reviewed_at=item['history'][-1]['recorded_at'],review_basis='人工確認後推算',
             review_reference_only=a['level']=='reference'))
    aggregates={(r['account']['owner_id'],r['account']['group']):scope_keys.get(k) for k,r in items.items() if r['account']['level']=='aggregate'}
    for r in rows:
        k=key(r['owner_id'],r.get('account_id') or 'candidate:'+r['scope_key'],'book')
        a=by_key.get(k,{}).get('account',{})
        if a.get('level')=='child' and aggregates.get((a['owner_id'],a['group'])):
            r['aggregate_parents']=[aggregates[(a['owner_id'],a['group'])]]
    preview.update(summarize(rows));preview['snapshot_dates']=sorted({r['date'] for r in rows if r['product']=='bank'})
    preview['has_manual_reviews']=True
    preview['note']='人工審核餘額優先；已確認值加上後續有效異動推算。未審核帳戶保留原有快照，缺值不補零。'
    from .bank_freshness import project
    preview['freshness']=project(paths,scope,preview['rows'])
    return preview


def response(paths,scope,method,authorization,raw=b''):
    try:
        if scope!='all':raise ReviewError('not_available_for_scope',404)
        authorize(paths,authorization)
        if method=='GET':return 200,listing(paths)
        if method not in ('PUT','POST'):raise ReviewError('method_not_allowed',405)
        body=json.loads(raw)
        if not isinstance(body,dict) or body.get('action') not in ('bank_approve','bank_settlement'):raise ReviewError('invalid_action')
        return 200,R.handle(paths,method,raw)
    except ReviewError as e:return e.status,dict(error=e.code)
    except (OSError,ValueError,TypeError,KeyError,sqlite3.Error,LedgerError):return 503,dict(error='bank_review_unavailable')
