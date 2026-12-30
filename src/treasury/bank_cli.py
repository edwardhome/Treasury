"""Explicit preview / stage; approval reuses FIN hash, revision and writer lock."""
import json,os,hashlib
from pathlib import Path
from .bank import normalize,plan,coverage
from .paths import check_path
from .storage import connect
from .sync_core import FileLock,LedgerError,now
from .fin_core import prepare,digest,encode

def archive_raw(paths,raw,suffix):
    root=paths.output(paths.imports/'bank-preview');root.mkdir(mode=0o700,parents=True,exist_ok=True)
    target=root/('raw-'+hashlib.sha256(raw).hexdigest()+suffix)
    check_path(target)
    if not target.exists():
        with target.open('xb') as f:f.write(raw)
        target.chmod(0o600)
    elif target.is_symlink() or target.read_bytes()!=raw:raise LedgerError('bank_original_conflict')

def save(paths,p):
    root=paths.output(paths.imports/'bank-preview');root.mkdir(mode=0o700,parents=True,exist_ok=True)
    file=root/('preview-'+digest([p['source']['owner_id'],p['source'].get('account_id'),p['source']['source_id'],p['source'].get('masked_scope')])+'.json')
    if file.exists():
        old=json.loads(file.read_text())['source'];new=p['source']
        if old.get('content_hash') and new.get('content_hash') and old['content_hash']!=new['content_hash']:
            new['blocked']=True;new['warnings'].append('同一原信識別內容衝突')
            file=file.with_name(file.stem+'-'+new['content_hash']+'.json')
    temp=file.with_suffix('.tmp');temp.write_text(encode(p));temp.chmod(0o600);os.replace(temp,file);return file

def previews(paths):
    root=paths.imports/'bank-preview'
    if not root.exists():return []
    check_path(root,True);out=[]
    for file in sorted(root.glob('preview-*.json'))[:1000]:
        check_path(file,False)
        if file.is_symlink() or file.stat().st_size>8*1024*1024:raise LedgerError('bank_preview_invalid')
        p=json.loads(file.read_text())
        source=p.get('source',{})
        if source.get('parser_version')=='esun-bank-v1':
            raw=root/('raw-'+source['sha256']+'.eml')
            if raw.exists():
                check_path(raw,False)
                from adapters.finance.esun_bank import parse
                updated=parse(raw.read_bytes(),dict(received_at=source.get('received_at')))
                p=dict(p,source=normalize(updated,source['owner_id'],source.get('account_id')))
        key=[p['source'].get(k) for k in ('owner_id','account_id','source_id','masked_scope')]
        previous=next((x for x in out if [x['source'].get(k) for k in ('owner_id','account_id','source_id','masked_scope')]==key),None)
        if previous:
            if previous['source'].get('content_hash')!=p['source'].get('content_hash'):
                p['source']['blocked']=True;p['source']['warnings'].append('同一原信識別內容衝突');out.append(p)
        else:out.append(p)
    attached={a['sha256'] for p in out for a in p['source'].get('attachments',[])}
    return [p for p in out if not(p['source'].get('source_type')=='unsupported' and p['source']['sha256'] in attached)]

def select_mask(source,mask):
    if not mask:return source
    selected=[r for r in source['rows'] if r.get('masked_account')==mask]
    if not selected:raise LedgerError('bank_mask_not_in_source')
    return dict(source,rows=selected,masked_scope=mask)

def dispatch(args,paths):
    paths.check(True)
    if args.action=='poll':return poll(args,paths)
    if args.action in ('preview','stage') and not args.file:raise LedgerError('bank_file_required')
    with FileLock(paths.lock):
        db=connect(paths.db,readonly=args.action!='stage')
        try:
            if args.action=='coverage':
                from .model import today
                return coverage(db,args.owner or 'all',today(),previews(paths))
            if not args.owner:raise LedgerError('bank_owner_required')
            if not db.execute('SELECT 1 FROM parties WHERE party_id=?',(args.owner,)).fetchone():raise LedgerError('fin_owner_required')
            if args.action=='stage':
                if not args.reviewed:raise LedgerError('bank_manual_review_required')
                source=select_mask(json.loads(args.file.read_text())['source'],getattr(args,'masked_account',None))
                if source['owner_id']!=args.owner:raise LedgerError('bank_owner_mismatch')
                if args.account:source=normalize(source,args.owner,args.account)
                resolutions=json.loads(args.resolutions.read_text()) if args.resolutions else {}
                p=plan(db,source,True,resolutions)
                if p['pending'] or source.get('blocked') or not source.get('account_id'):raise LedgerError('bank_unresolved_rows')
                # Evidence remains in the same private document backup manifest.
                raw=encode(source).encode();sha=hashlib.sha256(raw).hexdigest();relative='finance/'+sha+'.json';dest=paths.document(relative);dest.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
                if not dest.exists():
                    with dest.open('xb') as f:f.write(raw)
                    dest.chmod(0o600)
                with db:db.execute('INSERT OR IGNORE INTO documents VALUES(?,?,?,?,?)',('bank:'+sha,relative,sha,None,now()))
                evidence=[dict(source='bank-preview',sha256=sha,document_id='bank:'+sha)]
                for original in (paths.imports/'bank-preview').glob('raw-'+source['sha256']+'.*'):
                    check_path(original,False)
                    if original.is_symlink() or hashlib.sha256(original.read_bytes()).hexdigest()!=source['sha256']:raise LedgerError('bank_original_conflict')
                    rel='finance/'+source['sha256']+original.suffix;dst=paths.document(rel)
                    if not dst.exists():
                        with dst.open('xb') as f:f.write(original.read_bytes())
                        dst.chmod(0o600)
                    with db:db.execute('INSERT OR IGNORE INTO documents VALUES(?,?,?,?,?)',('bank-raw:'+source['sha256'],rel,source['sha256'],None,now()))
                    evidence.append(dict(source='bank-original',sha256=source['sha256'],document_id='bank-raw:'+source['sha256']))
                for r in p['records']:r['evidence']=evidence
                return prepare(db,p['records'])
            from adapters.finance.bank import read
            source=read(args.file,dict(institution=args.institution,senders=args.sender or [],source_id=args.source_id))
            archive_raw(paths,args.file.read_bytes(),args.file.suffix.lower())
            p=plan(db,normalize(select_mask(source,getattr(args,'masked_account',None)),args.owner,args.account));file=save(paths,p)
            return dict(preview=str(file),rows=len(source['rows']),pending=p['pending'],posted=False,warnings=source['warnings'])
        finally:db.close()

def poll(args,paths):
    from adapters.email.gmail import Gmail
    from adapters.finance.esun_bank import SUBJECT,parse
    from adapters.finance.bank_mail import STATEMENT,statement,original
    from email.utils import parseaddr
    if not args.owner:raise LedgerError('bank_owner_required')
    db=connect(paths.db,readonly=True)
    try:
        if not db.execute('SELECT 1 FROM parties WHERE party_id=?',(args.owner,)).fetchone():raise LedgerError('fin_owner_required')
    finally:db.close()
    gmail=Gmail(args.config_dir or paths.config/'gmail');page=None;count=0;rows=0;candidates=0;unapproved=0
    for _ in range(20):
        q={'q':'{subject:'+SUBJECT+' subject:'+STATEMENT+'}','maxResults':100}
        if page:q['pageToken']=page
        batch=gmail.get('messages',q)
        for item in batch.get('messages',[]):
            meta=gmail.get('messages/'+item['id'],{'format':'metadata','metadataHeaders':['From','Subject']})
            hs={h['name'].lower():h['value'] for h in meta.get('payload',{}).get('headers',[])}
            if not any(s in hs.get('subject','') for s in (SUBJECT,STATEMENT)):continue
            candidates+=1
            # Only explicitly authorized senders/forwarders have bodies fetched.
            if parseaddr(hs.get('from',''))[1].lower() not in set((args.sender or [])+(args.forwarder or [])):
                unapproved+=1;continue
            raw=gmail.raw(item['id']);original(raw);parser=parse if SUBJECT in hs.get('subject','') else statement
            source=parser(raw,dict(gmail=True,senders=args.sender or [],forwarders=args.forwarder or [],source_id='gmail:'+item['id'],received_at=meta.get('internalDate')))
            archive_raw(paths,raw,'.eml')
            with FileLock(paths.lock):
                db=connect(paths.db,readonly=True)
                try:p=plan(db,normalize(source,args.owner,args.account));save(paths,p)
                finally:db.close()
            count+=1;rows+=len(source['rows'])
        page=batch.get('nextPageToken')
        if not page:break
    result=dict(messages=count,subject_candidates=candidates,unapproved_senders=unapproved,rows=rows,posted=False,truncated=bool(page),checked_at=now(),scope='Rock Pi 專用信箱；主信箱尚未驗證')
    root=paths.output(paths.imports/'bank-preview');root.mkdir(mode=0o700,parents=True,exist_ok=True)
    temp=root/'mailbox-status.tmp';temp.write_text(encode(result));temp.chmod(0o600);os.replace(temp,root/'mailbox-status.json')
    return result

def mailbox_status(paths):
    p=paths.imports/'bank-preview/mailbox-status.json'
    if not p.exists():return None
    check_path(p,False)
    if p.is_symlink() or p.stat().st_size>8192:raise LedgerError('bank_status_invalid')
    value=json.loads(p.read_text())
    primary=p.with_name('primary-status.json')
    if primary.exists():
        check_path(primary,False)
        if primary.is_symlink() or primary.stat().st_size>8192:raise LedgerError('bank_status_invalid')
        value['primary']=json.loads(primary.read_text())
    return value
