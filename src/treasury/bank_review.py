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
            if r.get('bank_balance_confirmation_id'):
                # A separately confirmed bank balance already includes the old
                # receipt. A broker revision can reopen only the difference.
                received=R.amount(r['amount']);formal=R.amount(g['received'])
                if abs(formal)>abs(received):received=formal
                remaining=R.amount(g['amount'])-received
                g.update(received=R.text(received),remaining=R.text(remaining),bank_verification_due=bool(remaining and g['evidence']['due_date']<=report['as_of']))
                g.update(status='交割資料更新，僅差額待核' if remaining else '銀行已確認入帳；券商資料更新',manual_conflict=bool(remaining))
            else:g.update(status='交割資料已更新，請重新審核',manual_conflict=True)
    report['receivable']=R.text(sum((R.amount(g['remaining']) for g in report['groups'] if g['active'] and R.amount(g['remaining'])>0),R.amount('0')))
    report['bank_verification_count']=sum(g['bank_verification_due'] for g in report['groups'])
    report['note']='確認交割時可一併核對入帳銀行的目前實際餘額；銀行餘額採取代舊值，不重複加款。若只標記入帳，銀行餘額不會更新。'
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
    from .bank_profiles import load as load_profiles
    profiles=load_profiles(paths)
    account_profiles={p['account_key']:p for p in profiles if p.get('account_key')}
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
        balances.append(dict(id=a['id'],profile=account_profiles.get(a['id']),label=a['label'],institution=candidate['institution'] if candidate else None,owner_id=a['owner_id'],currency=a['currency'],amount=actual,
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
    for g in settlements['groups']:
        g['bank_choices']=[]
        for a in balances:
            if a['owner_id']!=g['scope'] or a['currency']!=g['currency']:continue
            # A dated older snapshot permits a suggestion, never an automatic
            # confirmation. Same-day ordering and already-posted cash are unknown.
            safe=(a['amount'] is not None and a['as_of'] and a['as_of'][:10]<g['evidence']['due_date']
                  and R.amount(g['review_base']['received'])==0)
            suggested=R.text(R.amount(a['amount'])+R.amount(g['review_base']['remaining'])) if safe else None
            g['bank_choices'].append(dict(id=a['id'],label=a['label'],institution=a['institution'],amount=a['amount'],as_of=a['as_of'],suggested=suggested))
        previous=next((r for r in reversed(state['settlements']) if r.get('broker_account_id')==g['account_id'] and r.get('bank_account_key')),None)
        g['suggested_bank_key']=previous['bank_account_key'] if previous and any(a['id']==previous['bank_account_key'] for a in g['bank_choices']) else None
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
    update=body.get('balance_update');old=g.get('manual_review',{})
    if body['status']=='received' and R.amount(g['remaining'])==0 and not (update and g.get('manually_received')):
        raise ReviewError('settlement_already_received',409)
    if body['status']=='pending' and not g.get('manually_received'):raise ReviewError('settlement_not_manual')
    if update and body['status']!='received':raise ReviewError('invalid_request')
    rows=None
    row=dict(group_key=g['group_key'],source_version=group_version(g),status=body['status'],amount=g['amount'],
             owner_id=g['scope'],broker_account_id=g['account_id'],recorded_at=R.now(),actor='local-editor',version=state['version']+1,
             note='本人確認銀行已入帳；未連動銀行餘額' if body['status']=='received' else '本人撤回入帳狀態；人工確認銀行餘額保留')
    if update:
        if not isinstance(update,dict) or set(update)!={'account_key','actual'}:raise ReviewError('invalid_request')
        if old.get('bank_balance_confirmation_id') and old['source_version']==group_version(g):raise ReviewError('settlement_balance_already_updated',409)
        a=next((a for a in view['balances'] if a['id']==update['account_key']),None)
        if not a or a['owner_id']!=g['scope'] or a['currency']!=g['currency']:raise ReviewError('settlement_bank_mismatch')
        actual=R.text(R.amount(update['actual']));cutoff=R.now()
        r=dict(account_key=a['id'],actual=actual,cutoff=cutoff,action='hold',note='本人確認交割已入帳及目前實際銀行餘額；取代舊值，不重複加款')
        same=next((v for v in R.active_versions(state['versions']) if v['account_key']==a['id'] and v['cutoff']==cutoff),None)
        if same:r['revise']=same['confirmation_id']
        rows=[r]
        row.update(bank_account_key=a['id'],bank_label=((a['institution']+' · ') if a['institution'] else '')+a['label'],
                   bank_balance_confirmation_id=r.get('revise') or body['request_id']+'-0',bank_balance_before=a['amount'],
                   bank_balance_actual=actual,note=r['note'])
    elif old.get('bank_balance_confirmation_id'):
        # Revoking a status must not silently subtract money from a separately
        # confirmed actual bank balance, including after later bank reviews.
        for key in ('bank_account_key','bank_label','bank_balance_confirmation_id','bank_balance_before','bank_balance_actual'):
            row[key]=old[key]
    db.execute('INSERT INTO reconciliation_settlements(payload) VALUES(?)',(json.dumps(row,ensure_ascii=False),))
    return rows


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
