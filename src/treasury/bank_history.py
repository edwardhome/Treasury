"""Private, replayable financial mail archive. No ledger writes or network links."""
import json,os,re,hashlib,collections,time
from pathlib import Path
from .paths import check_path
from .sync_core import FileLock,LedgerError,now
from adapters.banks import PLUGINS,detect
from adapters.banks.base import EXCLUDE,FINANCIAL
from adapters.banks.mime import unpack,sha,MAX_RAW


def root(paths):
    p=paths.output(paths.imports/'bank-history');p.mkdir(mode=0o700,parents=True,exist_ok=True)
    if p.is_symlink():raise LedgerError('history_symlink')
    return p

def write(p,value):
    check_path(p)
    if p.is_symlink():raise LedgerError('history_symlink')
    tmp=p.with_name(p.name+'.tmp');check_path(tmp)
    if tmp.is_symlink():raise LedgerError('history_symlink')
    with tmp.open('w') as f:os.chmod(str(tmp),0o600);json.dump(value,f,ensure_ascii=False);f.flush();os.fsync(f.fileno())
    os.replace(str(tmp),str(p))

def load(paths):
    p=paths.imports/'bank-history/index.json'
    if not p.exists():return dict(version=1,messages={},sources={},attachments={},runs=[],reviews={})
    check_path(p,False)
    if p.is_symlink() or p.stat().st_size>64*1024*1024:raise LedgerError('history_index_invalid')
    return json.loads(p.read_text())

def blob(paths,data,suffix):
    key=sha(data);p=root(paths)/(key+suffix);check_path(p)
    if p.is_symlink():raise LedgerError('history_symlink')
    if not p.exists():
        fd=os.open(str(p),os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,'wb') as f:f.write(data)
    elif sha(p.read_bytes())!=key:raise LedgerError('history_blob_conflict')
    return key

def metadata_candidate(h):
    s=h.get('subject','')
    return bool('玉山證券' not in s and not EXCLUDE.search(s) and (FINANCIAL.search(s) or re.search(r'\.eml\b',s,re.I)))

def choose(messages):
    matched=[(m,detect(m)) for m in messages if not EXCLUDE.search(m['subject']) and FINANCIAL.search(m['subject']) and detect(m)]
    # Wrappers are evidence, not another financial source. Prefer original bank headers.
    originals=[(m,p) for m,p in matched if any(m['sender'].split('@')[-1]==d or m['sender'].split('@')[-1].endswith('.'+d) for d in p.domains)]
    return originals or matched[-1:]

def pdf_info(paths,a,bank):
    from .bank_pdf import inspect
    p=root(paths)/(a['sha256']+'.bin')
    if a['bytes']>10*1024*1024:return dict(status='attachment_too_large',encrypted=None)
    return inspect(paths,p,bank)

def ingest(paths,index,mid,raw,received=None,bank=None):
    messages,attachments=unpack(raw);selected=choose(messages)
    if not selected:return
    digest=blob(paths,raw,'.eml');previous=index['messages'].get(mid)
    item=dict(sha256=digest,received_at=received,sources=[],status='saved')
    if previous and previous['sha256']!=digest:
        item['status']='conflict';item['previous_sha256']=previous['sha256']
    index['messages'][mid]=item
    try:
        if not selected:
            item['status']='unmatched';return
        for a in attachments:
            blob(paths,a['data'],'.bin')
            index['attachments'].setdefault(a['sha256'],{k:v for k,v in a.items() if k!='data'})
        for m,plugin in selected:
            if bank and plugin.key!=bank:
                item['sources'] += [k for k,v in index['sources'].items() if mid in v.get('gmail_ids',[]) and v['bank']==plugin.key]
                continue
            content=sha(json.dumps([m['subject'],m['text'],[a['sha256'] for a in m['attachments']]],ensure_ascii=False).encode())
            oid=sha(m['message_id'].encode()) if m['message_id'] else content
            key=plugin.key+':'+oid
            old=index['sources'].get(key)
            if old and old['content_hash']!=content:
                old['status']='conflict';old['reason']='original_id_content_conflict';key+=':'+content
            try:
                result=plugin.normalize(plugin.validate(plugin.parse(m,dict(raw=m.get('raw') or raw))))
            except Exception:
                result=dict(bank=plugin.key,parser_version=plugin.parser_version,kind='unknown',product='unknown',period=None,rows=[],balances=[],status='missing',reason='parser_failed',original_date=m.get('sent_at'))
            pdfs=[]
            for a in m['attachments']:
                if a['pdf']:
                    info=pdf_info(paths,a,plugin.key);index['attachments'][a['sha256']].update(info);pdfs.append(dict(sha256=a['sha256'],**info))
            result.update(source_id=key,content_hash=content,original_id=oid,original_sender=m['sender'],original_subject=m['subject'],original_message_id=m['message_id'],
                          raw_sha256=digest,attachments=[a['sha256'] for a in m['attachments']],pdfs=pdfs,html_attachments=sum(a['mime']=='text/html' or a['data'].lstrip().lower().startswith((b'<!doctype html',b'<html')) for a in m['attachments']),link_only=bool(result['kind']=='statement' and not any(not a['mime'].startswith('image/') for a in m['attachments']) and (any(re.search(r'帳單|statement',label,re.I) for label in m.get('links',[])) or re.search(r'https?://',m['text']))),
                          gmail_ids=sorted(set((old or {}).get('gmail_ids',[])+[mid])),parsed_at=now())
            if old and old.get('status')=='conflict':result.update(status='conflict',reason=old['reason'])
            index['sources'][key]=result;item['sources'].append(key)
        item['status']='parsed' if item['sources'] else 'unmatched'
    except Exception as exc:
        item.update(status='failed',reason=getattr(exc,'category','mime_parse_failed'))

def reconcile_candidates(index):
    strong={};possible={}
    for sid,s in sorted(index['sources'].items()):
        if not s.get('active',True):continue
        for n,r in enumerate(s['rows']):
            key=sha(json.dumps([sid,n],sort_keys=True).encode());r['candidate_id']=key;r['duplicate_of']=None;r['match_status']='pending'
            account=r.get('account_id') if r.get('account_verified') else None;ref=r.get('reference')
            if account and ref:
                ident=(s['bank'],account,ref,r.get('event_type','bank'))
                if ident in strong:
                    old=strong[ident]
                    if all(old.get(k)==r.get(k) for k in ('date','direction','amount','currency')):r.update(duplicate_of=old['candidate_id'],match_status='duplicate_evidence')
                    else:r['match_status']=old['match_status']='conflict'
                else:strong[ident]=r
            if r.get('masked_account'):
                weak=(s['bank'],r.get('masked_account'),r['date'],r.get('direction'),r['currency'],r['amount'])
                possible.setdefault(weak,[]).append(r)
    for group in possible.values():
        if len(group)>1:
            if all(r.get('account_verified') and r.get('reference') for r in group) and len({(r['account_id'],r['reference']) for r in group})==len(group):continue
            for r in group:
                if r['match_status']=='pending':r['match_status']='possible_overlap'

def summary(paths,year=None):
    index=load(paths);sources=[s for s in index['sources'].values() if s.get('active',True)];years=[s['original_date'][:4] for s in sources if s.get('original_date')];year=year or (int(collections.Counter(years).most_common(1)[0][0]) if years else __import__('datetime').date.today().year)
    expected={}
    expected_path=paths.config/'bank-history-expected.json'
    if expected_path.exists():check_path(expected_path,False);expected=json.loads(expected_path.read_text())
    banks=[]
    for p in PLUGINS:
        ss=[s for s in sources if s['bank']==p.key];rows=[r for s in ss for r in s['rows']]
        months=sorted({r['date'][:7] for r in rows}|{s['period'] for s in ss if s.get('period')})
        original_months=sorted({s['original_date'][:7] for s in ss if s.get('original_date')})
        bymonth={mo:dict(sources=sum(any(r['date'].startswith(mo) for r in s['rows']) or s.get('period')==mo for s in ss),rows=sum(r['date'].startswith(mo) for r in rows)) for mo in months}
        pdfs={a['sha256']:a for s in ss for a in s.get('pdfs',[])}
        banks.append(dict(bank=p.key,label=p.label,messages=len({g for s in ss for g in s['gmail_ids']}),originals=len(ss),
                          parsed=sum(bool(s['rows'] or s['balances']) for s in ss),pending=sum(not(s['rows'] or s['balances']) for s in ss),
                          duplicate_messages=sum(max(0,len(s['gmail_ids'])-1) for s in ss),duplicate_rows=sum(bool(r.get('duplicate_of')) for r in rows),
                          rows=len(rows),unique_candidates=sum(not r.get('duplicate_of') for r in rows),
                          types=dict(collections.Counter(s['kind'] for s in ss)),expected=expected.get(p.key),missing_expected=max(0,expected[p.key]-len(ss)) if p.key in expected else None,original_month_counts={mo:dict(collections.Counter(s['kind'] for s in ss if (s.get('original_date') or '').startswith(mo))) for mo in original_months},months=months,original_months=original_months,by_month=bymonth,
                          missing_months=['%s-%02d'%(year,m) for m in range(1,13) if '%s-%02d'%(year,m) not in months],
                          encrypted=sum(a.get('encrypted') is True for a in pdfs.values()),pdf_pending=sum(a['status']!='readable' for a in pdfs.values()),pdfs=len(pdfs),
                          link_only=sum(s.get('link_only',False) for s in ss),html_attachments=sum(s.get('html_attachments',0) for s in ss),failed=sum(s.get('reason')=='parser_failed' for s in ss),
                          support='observations_only' if rows else 'archive_only',first_date=min([r['date'] for r in rows],default=None),last_date=max([r['date'] for r in rows],default=None),
                          confirmed_balance=None,estimated_balance=None,unreconciled_amount=None,last_reconciled_at=None,
                          last_effective_date=max([r['date'] for r in rows],default=None),completeness='partial' if ss else 'missing'))
    result=dict(banks=banks,messages=len(index['messages']),originals=len(sources),rows=sum(b['rows'] for b in banks),
                failed_messages=sum(v['status']=='failed' for v in index['messages'].values()),unmatched=sum(v['status']=='unmatched' for v in index['messages'].values()),
                last_run=index['runs'][-1] if index['runs'] else None,last_successful_sync=next((r['finished_at'] for r in reversed(index['runs']) if r['action'] in ('scan','poll') and r['status']=='ok'),None),ledger_writes=0,year=year)
    from .bank_sync import settings
    result['sync_config']={k:v for k,v in settings(paths).items() if k!='expected_mailbox'}
    from .bank_reconciliation import project
    result['reconciliation']=project(index)
    for b in banks:
        ss=[s for s in sources if s['bank']==b['bank'] and s['kind']=='notification']
        b['notification_count']=len(ss);b['parsed_notifications']=sum(bool(s['rows']) for s in ss)
        b['last_updated_at']=max([s['parsed_at'] for s in sources if s['bank']==b['bank']],default=None)
        b['unreconciled_count']=sum(e['bank']==b['bank'] and e['status'] not in ('confirmed','cancelled') for e in result['reconciliation']['events'])
    job=paths.state/'bank-history-job.json'
    if job.exists():check_path(job,False);result['job']=json.loads(job.read_text())
    return result

def run(paths,action='scan',bank=None,client=None,metadata=None):
    if action not in ('scan','poll','reparse'):raise LedgerError('history_action_invalid')
    if bank and bank not in {p.key for p in PLUGINS}:raise LedgerError('history_bank_invalid')
    with FileLock(paths.state/'bank-history.lock'):
        index=load(paths);before=set(index['sources']);started=now();errors=0;seen=0;truncated=False
        from .bank_sync import settings,due,added
        config=settings(paths)
        if action=='poll' and not due(index,config):return dict(skipped=True,reason='interval_not_due',ledger_writes=0)
        checkpoint=None;checkpoint_at=None;incremental_ids=None
        write(paths.state/'bank-history-job.json',dict(status='running',pid=os.getpid(),started_at=started,action=action,bank=bank))
        if action=='reparse':
            entries=list(index['messages'].items())
            for mid,item in entries:
                if not item.get('sha256'):continue
                if bank and not any(index['sources'].get(s,{}).get('bank')==bank for s in item['sources']):continue
                p=root(paths)/(item['sha256']+'.eml');check_path(p,False)
                try:ingest(paths,index,mid,p.read_bytes(),item['received_at'],bank)
                except Exception as exc:
                    errors+=1;index['messages'][mid].update(status='failed',reason=getattr(exc,'category',type(exc).__name__))
            seen=len(entries)
        else:
            from adapters.email.gmail import Gmail
            client=client or Gmail(paths.config/'gmail');page=None
            if metadata is None:
                profile=client.get('profile')
                if config.get('expected_mailbox') and profile.get('emailAddress','').lower()!=config['expected_mailbox'].lower():raise LedgerError('gmail_mailbox_mismatch')
                checkpoint=profile.get('historyId');checkpoint_at=started
                if action=='poll' and index.get('gmail_cursor'):
                    try:incremental_ids,checkpoint=added(client,index['gmail_cursor'])
                    except Exception as exc:
                        if getattr(exc,'category','')!='gmail_history_expired':raise
                        # Full financial scan on expired cursor: never skip a gap.
                        incremental_ids=None
            def items():
                nonlocal page,truncated
                if metadata is not None:
                    yield from metadata;return
                if incremental_ids is not None:
                    for mid in incremental_ids:
                        if mid in index['messages'] and index['messages'][mid].get('status')!='failed':continue
                        try:yield client.get('messages/'+mid,{'format':'metadata','metadataHeaders':['From','Subject','Date','Message-ID']})
                        except Exception:yield dict(id=mid,metadata_error=True)
                        time.sleep(.4)
                    return
                for _ in range(100):
                    args={'maxResults':100,'q':'{對帳單 帳單 交易 轉帳 轉入 轉出 扣款 入帳 繳款 消費 匯款 帳務 statement transaction 刷退 退款 取消授權 授權取消 提款 提領 filename:eml}'}
                    if page:args['pageToken']=page
                    try:batch=client.get('messages',args)
                    except Exception:
                        truncated=True;yield {'metadata_error':True,'id':'listing'};return
                    for item in batch.get('messages',[]):
                        if item['id'] in index['messages'] and index['messages'][item['id']].get('status')!='failed':continue
                        time.sleep(.4)
                        try:yield client.get('messages/'+item['id'],{'format':'metadata','metadataHeaders':['From','Subject','Date','Message-ID']})
                        except Exception as exc:
                            yield dict(id=item['id'],metadata_error=True)
                            if getattr(exc,'category','')=='gmail_rate_limited':truncated=True;return
                    page=batch.get('nextPageToken')
                    if not page:return
                truncated=True
            for meta in items():
                seen+=1;mid=meta['id']
                if meta.get('metadata_error'):errors+=1;continue
                hs={h['name'].lower():h['value'] for h in meta.get('payload',{}).get('headers',[])}
                if not metadata_candidate(hs):continue
                if mid in index['messages'] and index['messages'][mid].get('status')!='failed':continue
                if meta.get('sizeEstimate',0)>MAX_RAW:
                    index['messages'][mid]=dict(sha256=None,received_at=meta.get('internalDate'),sources=[],status='failed',reason='email_too_large');continue
                raw=None
                try:
                    raw=client.raw(mid,max_bytes=MAX_RAW)
                    ingest(paths,index,mid,raw,meta.get('internalDate'))
                except Exception as exc:
                    errors+=1
                    if getattr(exc,'category','')=='gmail_rate_limited':
                        truncated=True;break
                    # Keep recoverable failed financial sources, never raw unrelated mail.
                    if detect(dict(sender=hs.get('from',''),subject=hs.get('subject',''))):
                        index['messages'][mid]=dict(sha256=blob(paths,raw,'.eml') if raw else None,received_at=meta.get('internalDate'),sources=[],status='failed',reason=getattr(exc,'category',type(exc).__name__))
                write(root(paths)/'index.json',index)
                time.sleep(.4)
        if checkpoint and not errors and not truncated:
            index['gmail_cursor']=checkpoint;index['cursor_at']=checkpoint_at
        active={s for item in index['messages'].values() for s in item.get('sources',[])}
        for key,s in index['sources'].items():s['active']=key in active
        reconcile_candidates(index)
        result=dict(started_at=started,finished_at=now(),action=action,bank=bank,metadata_checked=seen,new_sources=len(set(index['sources'])-before),errors=errors,truncated=truncated,ledger_writes=0,status='partial' if errors or truncated else 'ok')
        index['runs']=(index['runs']+[result])[-40:];write(root(paths)/'index.json',index)
        return summary(paths)
