"""FIN CLI: all mutations share the existing ledger writer lock."""
import json,sqlite3,uuid,hashlib,os
from .sync_core import FileLock,LedgerError
from .storage import connect
from .fin_core import prepare,approve
from .fin_report import report
from .model import today

def dispatch(args,paths):
    if args.action=='restore':
        from .fin_migrate import rollback
        return rollback(args.file,args.destination)
    paths.check(True)
    with FileLock(paths.lock):
        db=connect(paths.db,readonly=args.action in ('summary','candidates','history','ctbc-preview'))
        try:
            if args.action=='upgrade':
                from .fin_migrate import migrate
                return migrate(db,paths.backups/('before-fin01-'+uuid.uuid4().hex+'.sqlite3'))
            if args.action in ('ctbc-preview','ctbc-prepare'):
                from .ctbc_import import envelope,load,plan,stage
                if not args.owner or not args.account:raise LedgerError('ctbc_owner_account_required')
                if bool(args.files)==bool(args.envelopes):raise LedgerError('ctbc_choose_files_or_envelopes')
                if args.files and len(args.files)>1 and (args.query_start or args.query_end):raise LedgerError('ctbc_multi_file_ranges_require_envelopes')
                envelopes=json.loads(args.envelopes.read_text()) if args.envelopes else [envelope(p,args.source_id,args.query_start,args.query_end) for p in args.files]
                loaded=load(envelopes,args.account);mapping=json.loads(args.mapping.read_text()) if args.mapping else {}
                result=plan(db,loaded,args.owner,args.account,args.mode,args.cutover,mapping) if args.action=='ctbc-preview' else stage(db,paths,loaded,args.owner,args.account,args.mode,args.cutover,mapping)
                return {k:v for k,v in result.items() if k!='records'}
            if args.action=='candidates':
                return [dict(batch_id=r['batch_id'],content_hash=r['content_hash'],base_revision=r['base_revision'],expires_at=r['expires_at'],status=r['status'],records=len(json.loads(r['payload']))) for r in db.execute('SELECT * FROM fin_batches ORDER BY created_at DESC')]
            if args.action=='history':
                if not args.owner:raise LedgerError('fin_owner_required')
                from .fin_core import facts
                return [{k:r.get(k) for k in ('event_id','kind','date','bank_date','period','account_id','currency','amount','principal','payroll_id','debt_id','lot_id','relationship_id','new_debt_id','approval_id','approved_principal','refinance_id','intent_id','settlement_id','old_principal_paid','new_principal','interest','fees','net_cash','verified','claim_id','candidate_id','receipt_id')} for r in facts(db,args.owner,args.as_of or today())]
            if args.action=='prepare':
                from adapters.finance.manual import read
                parsed=read(args.file)
                # Originals are private documents, included in the existing backup manifest.
                raw=args.file.read_bytes();checksum=hashlib.sha256(raw).hexdigest()
                relative='finance/'+checksum+args.file.suffix.lower();dest=paths.document(relative)
                dest.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
                if dest.exists():
                    if dest.is_symlink() or dest.read_bytes()!=raw:raise LedgerError('fin_archive_conflict')
                else:
                    fd=os.open(str(dest),os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
                    with os.fdopen(fd,'wb') as file:file.write(raw)
                from .sync_core import now
                with db:db.execute('INSERT OR IGNORE INTO documents VALUES(?,?,?,?,?)',('fin:'+checksum,relative,checksum,None,now()))
                parsed['evidence']['document_id']='fin:'+checksum
                for r in parsed['candidates']:r.setdefault('evidence',[]).append(parsed['evidence'])
                return prepare(db,parsed['candidates'])
            if args.action=='approve':return approve(db,args.batch,args.content_hash)
            if args.action=='summary':
                if not args.owner:raise LedgerError('fin_owner_required')
                return report(db,args.owner,args.as_of or today(),json.loads(args.scenario.read_text()) if args.scenario else None)
        finally:db.close()
