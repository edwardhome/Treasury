"""Local finance and email commands; background polling only stages evidence."""
import json,sqlite3,hashlib,os,tempfile
from pathlib import Path
from .storage import connect
from .sync_core import FileLock,LedgerError,now
from .model import today
from .finance import record,summary
from .portfolio import build_report
from .workflows import enrich,atomic_json,export_root
from .email_ingest import ingest,preview,book

def safe_summary(db):
    from .source_policy import email_history
    history=email_history(db,today())
    return dict(messages=db.execute('SELECT count(*) FROM email_messages').fetchone()[0],transactions=db.execute("SELECT count(*) FROM email_transactions WHERE status!='superseded'").fetchone()[0],formal_transactions=sum(bool(json.loads(r[0]).get('formal')) for r in db.execute("SELECT payload FROM email_transactions WHERE status!='superseded'")),pending=sum(r[0] not in history for r in db.execute("SELECT transaction_id FROM email_transactions WHERE status='review'")),historical_count=len(history),book_writes=0)

def publish_current(db,paths):
    from .unified import build_unified
    from .report import publish
    market=export_root(paths,'all')/'broker.json'
    if market.exists():
        from .paths import check_path
        check_path(market)
        data=json.loads(market.read_text());data['revision']=max(data['revision'],int(__import__('time').time()*1000000))
        atomic_json(paths,'all','portfolio.json',build_unified(db,data,today()))
    publish(db,paths,scope='all')

def fetch_poll(args,paths):
    # Network waits must not hold the writer lock needed by the broker poller.
    from adapters.email.gmail import Gmail,secure
    root=args.config_dir or paths.config/'gmail'
    options=json.loads(secure(root/'email-settings.json').read_text())
    forwarders=options.get('approved_forwarders',[])
    client=Gmail(root);messages=[];size=0
    read=connect(paths.db,readonly=True)
    try:
        for mid in client.messages(sorted(set(forwarders+options.get('candidate_forwarders',[])))):
            if read.execute('SELECT 1 FROM email_messages WHERE message_id=?',(mid,)).fetchone():continue
            raw=client.raw(mid)
            if len(messages)>=100 or size+len(raw)>32*1024*1024:break
            messages.append((mid,raw));size+=len(raw)
    finally:read.close()
    return options,forwarders,messages

def dispatch(args,paths):
    if args.command=='finance' and args.action=='rollback':
        from .upgrade_finance import rollback
        if not args.file or not args.destination:raise LedgerError('rollback_paths_required')
        return rollback(args.file,args.destination)
    paths.check(True)
    fetched=fetch_poll(args,paths) if args.command=='email' and args.action=='poll' else None
    with FileLock(paths.lock):
        if args.command=='finance' and args.action=='upgrade':
            if not args.commit:raise LedgerError('explicit_upgrade_commit_required')
            from .upgrade_finance import migrate
            db=sqlite3.connect(paths.db.as_uri()+'?mode=rw',uri=True)
            try:return migrate(db,paths.backups/('before-finance-'+__import__('uuid').uuid4().hex+'.sqlite3'))
            finally:db.close()
        db=connect(paths.db)
        try:
            if args.command=='finance':
                if args.action=='summary':return summary(db,enrich(db,build_report(db,scope='all')))
                if not args.file or not (args.commit or args.dry_run):raise LedgerError('finance_file_and_mode_required')
                data=json.loads(args.file.read_text());data=data if isinstance(data,list) else [data]
                clone=sqlite3.connect(':memory:');clone.row_factory=sqlite3.Row;db.backup(clone)
                try:
                    with clone:
                        for r in data:record(clone,r,True)
                    if not args.commit:return dict(preview=True,records=len(data),book_writes=0)
                finally:clone.close()
                with db:
                    results=[record(db,r,True) for r in data]
                publish_current(db,paths);return dict(records=results)
            if args.action=='status':return safe_summary(db)
            if args.action=='book':
                if not args.commit or not all((args.transaction,args.account,args.cutover)):raise LedgerError('explicit_booking_mapping_required')
                result=book(db,args.transaction,args.account,args.cutover);publish_current(db,paths);return result
            if not (args.commit or args.dry_run):raise LedgerError('email_mode_required')
            messages=[];forwarders=[];gmail=False
            if args.action=='poll':
                options,forwarders,messages=fetched;gmail=True
                if args.commit:
                    archive=paths.imports/'email';archive.mkdir(mode=0o700,exist_ok=True)
                    for mid,raw in messages:
                        target=archive/(mid+'.eml')
                        if target.exists() and target.read_bytes()!=raw:raise LedgerError('email_archive_conflict')
                        if not target.exists():
                            with open(str(target),'xb') as f:f.write(raw)
                            target.chmod(0o600)
            else:
                if not args.file:raise LedgerError('email_file_required')
                inputs=sorted(args.file.glob('*.eml')) if args.file.is_dir() else [args.file]
                if len(inputs)>500:raise LedgerError('email_batch_limit')
                for p in inputs:
                    if p.is_symlink() or not p.is_file():raise LedgerError('email_input_invalid')
                    raw=p.read_bytes();messages.append(('eml-'+hashlib.sha256(raw).hexdigest(),raw))
            if args.dry_run:
                result=preview(db,messages,approved_forwarders=forwarders,gmail=gmail,reparse=args.action=='reparse')
                # IDs, headers and mail body stay out of command output and service logs.
                return dict(message_count=len(result['messages']),transactions=[{k:r.get(k) for k in ('broker','symbol','date','side','strategy','quantity','price','amount','fee','tax','net_cashflow','formal','reasons')} for r in result['transactions']],book_writes=0)
            errors=[]
            with db:
                for mid,raw in messages:
                    db.execute('SAVEPOINT one_email')
                    try:ingest(db,mid,raw,forwarders,gmail,args.action=='reparse');db.execute('RELEASE one_email')
                    except Exception as exc:
                        db.execute('ROLLBACK TO one_email');db.execute('RELEASE one_email');errors.append(getattr(exc,'category','email_parse_failed'))
                status='review' if errors else 'ok'
                health=dict(errors=sorted(set(errors)),processed=len(messages),book_writes=0)
                db.execute('INSERT INTO source_health VALUES(?,?,?,?) ON CONFLICT(source_id) DO UPDATE SET checked_at=excluded.checked_at,status=excluded.status,payload=excluded.payload',('gmail-esun',now(),status,json.dumps(health)))
            booked=0
            if args.action=='poll' and options.get('booking_enabled') is True:
                if not options.get('account_id') or not options.get('cutover'):raise LedgerError('email_booking_mapping_required')
                for row in db.execute("SELECT transaction_id,payload FROM email_transactions WHERE status='ready'").fetchall():
                    if json.loads(row['payload'])['date']<options['cutover']:continue
                    result=book(db,row['transaction_id'],options['account_id'],options['cutover']);booked+=int(result['status']=='booked')
            publish_current(db,paths)
            result=safe_summary(db);result['book_writes']=booked
            return dict(result,errors=sorted(set(errors)),status=status)
        finally:db.close()
