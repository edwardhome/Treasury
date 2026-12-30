"""Noninteractive local CLI; init is the sole new-empty-ledger entry."""
import argparse,contextlib,json,os,re,signal,sqlite3,sys,tempfile
from pathlib import Path
from .paths import Paths
from .storage import initialize,open_store,connect
from .sync_core import LedgerError,FileLock
from . import model

def parser():
    p=argparse.ArgumentParser(description='Treasury v0.3 個人自架多資產帳本')
    sub=p.add_subparsers(dest='command',required=True)
    for name in ('init','doctor','record','correct','report','sync','reconcile','link-fill','backup','restore','migrate','attach','demo','serve','upgrade','analytics','email','finance','fin','bank'):
        c=sub.add_parser(name);c.add_argument('--data-dir')
        if name=='bank':
            c.add_argument('action',choices=('preview','stage','coverage','poll'));c.add_argument('--file',type=Path);c.add_argument('--owner');c.add_argument('--account');c.add_argument('--institution',default='待確認');c.add_argument('--source-id');c.add_argument('--masked-account');c.add_argument('--sender',action='append');c.add_argument('--forwarder',action='append');c.add_argument('--config-dir',type=Path);c.add_argument('--reviewed',action='store_true');c.add_argument('--resolutions',type=Path)
        if name=='fin':
            c.add_argument('action',choices=('upgrade','prepare','approve','summary','restore','candidates','history','ctbc-preview','ctbc-prepare'))
            c.add_argument('--files',nargs='+',type=Path);c.add_argument('--envelopes',type=Path);c.add_argument('--account');c.add_argument('--source-id',default='ctbc-employee-trust');c.add_argument('--query-start');c.add_argument('--query-end');c.add_argument('--mode',choices=('history','after_cutover'),default='history');c.add_argument('--cutover');c.add_argument('--mapping',type=Path)
            c.add_argument('--file',type=Path);c.add_argument('--destination',type=Path);c.add_argument('--batch');c.add_argument('--content-hash');c.add_argument('--owner');c.add_argument('--as-of');c.add_argument('--scenario',type=Path)
        if name in ('email','finance'):
            c.add_argument('action', choices=('import','reparse','poll','book','status') if name=='email' else ('record','summary','upgrade','rollback'))
            c.add_argument('--file',type=Path);c.add_argument('--config-dir',type=Path);c.add_argument('--account');c.add_argument('--cutover');c.add_argument('--transaction');c.add_argument('--destination',type=Path)
            g=c.add_mutually_exclusive_group();g.add_argument('--dry-run',action='store_true');g.add_argument('--commit',action='store_true')
        if name=='analytics':
            c.add_argument('action',choices=('import','policy','snapshot','backfill','compare','performance','replay','receive','close','rebuild','demo'))
            c.add_argument('--file',type=Path);c.add_argument('--account');c.add_argument('--start');c.add_argument('--end');c.add_argument('--as-of');c.add_argument('--reason');c.add_argument('--estimated',action='store_true')
            g=c.add_mutually_exclusive_group();g.add_argument('--owner');g.add_argument('--scope',choices=('all','unassigned'),default='all')
            g=c.add_mutually_exclusive_group();g.add_argument('--commit',action='store_true');g.add_argument('--dry-run',action='store_true')
            c.add_argument('--cost-method',choices=('explicit','fifo'),default='explicit');c.add_argument('--baseline-confirmed',action='store_true');c.add_argument('--cash-complete',action='store_true')
            c.add_argument('--credentials-dir',type=Path);c.add_argument('--allow-live',action='store_true');c.add_argument('--market',action='store_true');c.add_argument('--stop-after',type=float)
        if name=='doctor':c.add_argument('--offline',action='store_true')
        if name in ('record','correct'):c.add_argument('--file',type=Path,required=True)
        if name in ('record','correct','attach','link-fill','sync'):
            group=c.add_mutually_exclusive_group(required=name!='sync');group.add_argument('--dry-run',action='store_true');group.add_argument('--commit',action='store_true')
        if name=='correct':c.add_argument('--event',required=True)
        if name=='serve':
            c.add_argument('--bind',default='127.0.0.1');c.add_argument('--port',type=int,default=50003)
            g=c.add_mutually_exclusive_group(required=True);g.add_argument('--owner');g.add_argument('--scope',choices=('all','unassigned'))
        if name=='report':
            g=c.add_mutually_exclusive_group(required=True);g.add_argument('--owner');g.add_argument('--scope',choices=('all','unassigned'))
            c.add_argument('--as-of');c.add_argument('--base-currency',default='TWD')
        if name in ('sync','reconcile'):c.add_argument('--account',required=True)
        if name=='sync':
            c.add_argument('--credentials-dir',type=Path);c.add_argument('--allow-live',action='store_true');c.add_argument('--start');c.add_argument('--end')
        if name=='link-fill':
            c.add_argument('--fill-id',type=int,required=True);c.add_argument('--lot',required=True);c.add_argument('--owner')
        if name=='backup':c.add_argument('--name',required=True)
        if name=='restore':c.add_argument('--bundle',type=Path,required=True)
        if name=='migrate':c.add_argument('--legacy-db',type=Path,required=True)
        if name=='attach':
            c.add_argument('--event',required=True);c.add_argument('--file',type=Path,required=True);c.add_argument('--document-id',required=True)
    return p

def emit(value):print(json.dumps(value,ensure_ascii=False,default=str))
def main(argv=None):
    os.umask(0o077);args=parser().parse_args(argv)
    try:
        if args.command=='analytics' and args.action=='demo':
            if args.data_dir:raise LedgerError('demo_uses_temporary_directory_only')
            from .demo_analytics import build_demo
            emit(build_demo());return 0
        if args.command=='demo':
            # Always isolated, never a user-selected live directory.
            if args.data_dir:raise LedgerError('demo_uses_temporary_directory_only')
            root=Path(tempfile.mkdtemp(prefix='treasury-demo-'))
            paths=Paths(str(root/'data'),{'XDG_CONFIG_HOME':str(root/'config'),'XDG_STATE_HOME':str(root/'state')})
            initialize(paths)
            from adapters.manual import read_records
            from .paths import SOURCE_ROOT
            from .report import publish
            db=open_store(paths)
            try:model.apply_batch(db,read_records(SOURCE_ROOT/'examples/synthetic.json'),True);out=publish(db,paths,scope='all')
            finally:db.close()
            emit({'synthetic_only':True,'temporary_root':str(root),'report':str(out)});return 0
        paths=Paths(args.data_dir)
        if args.command=='bank':
            from .bank_cli import dispatch
            emit(dispatch(args,paths));return 0
        if args.command=='fin':
            from .fin_cli import dispatch
            emit(dispatch(args,paths));return 0
        if args.command in ('email','finance'):
            from .v04_cli import dispatch
            emit(dispatch(args,paths));return 0
        if args.command=='serve':
            from .web import serve
            serve(paths,args.bind,args.port,args.owner,args.scope);return 0
        if args.command=='upgrade':
            from .recovery import upgrade_v3
            paths.check(True)
            with FileLock(paths.lock):emit(upgrade_v3(paths))
            return 0
        if args.command=='init':emit({'initialized':str(initialize(paths))});return 0
        if args.command=='doctor':
            paths.check(False)
            emit({'version':'0.3','offline':True,'sdk_imported':False,'data':str(paths.data),'config':str(paths.config),'state':str(paths.state),'database_exists':paths.db.is_file()});return 0
        if args.command in ('restore','migrate'):
            from .recovery import restore,migrate_v2
            paths.create()
            with FileLock(paths.lock):emit(restore(args.bundle,paths) if args.command=='restore' else migrate_v2(args.legacy_db,paths))
            return 0
        paths.check(True)
        with FileLock(paths.lock):
            db=open_store(paths)
            try:
                if args.command=='analytics':
                    from .workflows import dispatch
                    result=dispatch(args,paths,db);db.commit();emit(result)
                elif args.command in ('record','correct'):
                    from adapters.manual import read_records
                    records=read_records(args.file)
                    if args.command=='record':result=model.apply_batch(db,records,args.commit)
                    else:
                        if len(records)!=1:raise LedgerError('one_replacement_event_required')
                        result=model.correct(db,args.event,records[0],args.commit)
                    if args.commit:
                        import hashlib,shutil
                        checksum=hashlib.sha256(args.file.read_bytes()).hexdigest();target=paths.imports/(checksum+args.file.suffix.lower())
                        if not target.exists():shutil.copyfile(args.file,target);target.chmod(0o600)
                    emit(result)
                elif args.command=='report':
                    from .report import publish
                    emit({'report':str(publish(db,paths,args.as_of,args.base_currency,args.owner,args.scope))})
                elif args.command=='backup':
                    from .recovery import backup
                    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}',args.name):raise LedgerError('backup_name_invalid')
                    emit(backup(db,paths,paths.backups/args.name))
                elif args.command=='attach':
                    from .recovery import attach
                    emit(attach(db,paths,args.event,args.file,args.document_id,args.commit))
                elif args.command=='link-fill':
                    from .sync import link_fill
                    emit(link_fill(db,args.fill_id,args.lot,args.owner,args.commit))
                elif args.command=='reconcile':
                    from .sync_core import reconcile
                    emit(reconcile(db,args.account))
                elif args.command=='sync':
                    if not args.allow_live or args.credentials_dir is None:raise LedgerError('explicit_live_query_and_credentials_required')
                    if not (args.dry_run or args.commit):raise LedgerError('choose_dry_run_or_commit')
                    from adapters.fubon import FubonBroker
                    from .sync import synchronize
                    credential_dir=args.credentials_dir.resolve();previous=Path.cwd()
                    target=db
                    if args.dry_run:
                        target=sqlite3.connect(':memory:');target.row_factory=sqlite3.Row;db.backup(target)
                    def timeout(signum,frame):raise LedgerError('query_timeout')
                    old_signal=signal.signal(signal.SIGALRM,timeout);signal.alarm(150)
                    try:
                        os.chdir(paths.runtime)
                        emit({'read_only_broker_queries':True,'login_may_occur':True,'dry_run':args.dry_run})
                        with FubonBroker(credential_dir,allow_live=True) as broker:emit(synchronize(target,args.account,args.start,args.end,broker))
                    finally:
                        signal.alarm(0);signal.signal(signal.SIGALRM,old_signal);os.chdir(previous)
                        if target is not db:target.close()
            finally:db.close()
        return 0
    except Exception as exc:
        code=getattr(exc,'category','invalid_input' if isinstance(exc,(KeyError,ValueError,TypeError)) else 'operation_failed')
        if not re.fullmatch('[A-Za-z0-9_]{1,100}',str(code)):code='operation_failed'
        emit({'status':'BLOCKED','category':code});return 2
