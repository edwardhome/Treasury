"""Private, encrypted SQLite backup to a dedicated NAS Git repository."""
import hashlib,json,os,shutil,subprocess,tarfile,tempfile,sqlite3,time,re
from datetime import datetime,timezone
from pathlib import Path
from .paths import Paths,check_path
from .storage import connect
from .recovery import backup,restore,backup_database
from .sync_core import FileLock,LedgerError

# Only fixed diagnostic labels leave the process. Neither argv nor raw process
# output is logged: errors can echo URLs, passwords, headers or private paths.
DIAGNOSTICS = (
    ('name_resolution', r'could not resolve|name or service not known|temporary failure in name resolution'),
    ('connection_refused', r'connection refused'),
    ('connection_timeout', r'connection timed out|operation timed out'),
    ('network_unreachable', r'network is unreachable|no route to host'),
    ('connection_interrupted', r'connection reset|connection closed|broken pipe|unexpected disconnect|early eof'),
    ('authentication_failed', r'permission denied.*publickey|authentication failed|could not read username'),
    ('host_key_rejected', r'host key verification failed|remote host identification has changed'),
    ('permission_denied', r'permission denied|insufficient permission|read-only file system'),
    ('storage_full', r'no space left on device|disk quota exceeded'),
    ('remote_missing', r'does not appear to be a git repository|repository not found'),
    ('branch_diverged', r'non-fast-forward|fetch first|tip of your current branch is behind'),
    ('repository_locked', r'cannot lock ref|unable to create.*lock|another git process'),
    ('remote_unpack_failed', r'remote unpack failed|unpack-objects abnormal exit|index-pack abnormal exit'),
    ('pack_process_killed', r'pack-objects died of signal|index-pack died of signal|killed by signal'),
    ('memory_exhausted', r'out of memory|cannot allocate memory|malloc failed'),
    ('remote_hook_rejected', r'pre-receive hook declined|hook declined'),
    ('decryption_failed', r'decryption failed|bad session key|bad passphrase'),
    ('gpg_unavailable', r'failed to start.*gpg-agent|no pinentry'),
)

class BackupCommandError(LedgerError):
    def __init__(self, program, stage, elapsed, returncode=None, stderr=b'', timed_out=False, os_errno=None):
        super().__init__('backup_command_timeout' if timed_out else 'backup_command_failed_'+program)
        # Exception.__new__ initially captures constructor arguments, including
        # stderr. Replace them so even an unexpected traceback cannot echo it.
        self.args=(self.category,)
        decoded=stderr.decode('utf-8','replace') if isinstance(stderr,bytes) else (stderr or '')
        codes=[name for name,pattern in DIAGNOSTICS if re.search(pattern,decoded,re.I)]
        if returncode is not None and returncode<0:codes.append('process_signalled')
        if timed_out:codes.append('command_timeout')
        if os_errno is not None:codes.append('process_start_failed')
        self.diagnostic=dict(program=program,stage=stage,exit_code=returncode,
            signal=-returncode if returncode is not None and returncode<0 else None,
            elapsed_seconds=round(elapsed,2),reason_codes=codes or ['unclassified_process_failure'],
            stderr_bytes=len(stderr or b''),os_errno=os_errno,raw_output_logged=False)

def run(args,cwd=None):
    program=Path(args[0]).name if Path(args[0]).name in ('git','gpg') else 'external'
    allowed={'init','symbolic-ref','remote','clone','add','ls-files','commit','push','rev-parse','ls-remote'}
    operation=next((x for x in args[1:] if x in allowed),'command') if program=='git' else ('decrypt' if '--decrypt' in args else 'encrypt')
    stage=program+'_'+operation;started=time.monotonic()
    try:
        p=subprocess.run(args,cwd=cwd,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=180)
    except subprocess.TimeoutExpired as e:
        err=BackupCommandError(program,stage,time.monotonic()-started,stderr=e.stderr,timed_out=True)
        err.diagnostic['timeout_seconds']=180
        raise err from None
    except OSError as e:
        raise BackupCommandError(program,stage,time.monotonic()-started,os_errno=e.errno) from None
    if p.returncode:
        raise BackupCommandError(program,stage,time.monotonic()-started,p.returncode,p.stderr)
    return p.stdout.decode().strip()

def crypt(source,target,key,decrypt=False):
    check_path(key,False)
    run(['gpg','--batch','--yes','--pinentry-mode','loopback','--passphrase-file',str(key),'--output',str(target)]+(['--decrypt',str(source)] if decrypt else ['--symmetric','--cipher-algo','AES256',str(source)]))
    target.chmod(0o600)

def unpack(archive,target):
    with tarfile.open(archive,'r:gz') as f:
        members=f.getmembers()
        if sum(m.size for m in members)>2*1024**3:raise LedgerError('backup_archive_too_large')
        for m in members:
            p=Path(m.name)
            if p.is_absolute() or '..' in p.parts or not (m.isfile() or m.isdir()):raise LedgerError('backup_archive_path_invalid')
            dest=target/p;dest.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
            if m.isdir():dest.mkdir(exist_ok=True,mode=0o700)
            else:
                with f.extractfile(m) as src,dest.open('xb') as out:shutil.copyfileobj(src,out)
                dest.chmod(0o600)

def verify(archive,key,root):
    with tempfile.TemporaryDirectory(prefix='verify-',dir=str(root)) as temp:
        temp=Path(temp);plain=temp/'bundle.tar.gz';crypt(archive,plain,key,True);tree=temp/'unpacked';tree.mkdir(mode=0o700);unpack(plain,tree)
        paths=Paths(str(temp/'restore'),{'XDG_CONFIG_HOME':str(temp/'config'),'XDG_STATE_HOME':str(temp/'state')})
        result=restore(tree/'bundle',paths)
        metadata=json.loads((tree/'private-files.json').read_text())
        for name,sha in metadata.items():
            p=tree/name
            if not p.is_file() or hashlib.sha256(p.read_bytes()).hexdigest()!=sha:raise LedgerError('backup_private_file_mismatch')
            if name.startswith('auxiliary/'):
                aux=sqlite3.connect(p.as_uri()+'?mode=ro',uri=True)
                try:
                    if aux.execute('PRAGMA integrity_check').fetchone()[0]!='ok' or aux.execute('PRAGMA foreign_key_check').fetchall():raise LedgerError('backup_auxiliary_integrity')
                finally:aux.close()
        return dict(integrity=result['integrity'],projection_identical=result['projection_identical'],private_files=len(metadata),auxiliary_databases=sum(n.startswith('auxiliary/') for n in metadata))

def create(paths,key):
    stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ');target=paths.backups/('auto-'+stamp+'.tar.gz.gpg')
    with tempfile.TemporaryDirectory(prefix='automatic-',dir=str(paths.backups)) as temp:
        temp=Path(temp);tree=temp/'tree';tree.mkdir(mode=0o700)
        # The shared writer lock covers only the consistent copy, never network or encryption.
        with FileLock(paths.lock), FileLock(paths.state/'bank-history.lock'):
            db=connect(paths.db,readonly=True)
            try:backup(db,paths,tree/'bundle')
            finally:db.close()
            private={}
            def copy_file(src,name):
                check_path(src,False)
                if src.is_symlink():raise LedgerError('backup_symlink_rejected')
                dest=tree/name;dest.parent.mkdir(parents=True,exist_ok=True,mode=0o700);shutil.copyfile(src,dest);dest.chmod(0o600);private[name]=hashlib.sha256(dest.read_bytes()).hexdigest()
            for src in paths.imports.rglob('*'):
                if src.is_file():copy_file(src,'imports/'+src.relative_to(paths.imports).as_posix())
            for relative in ('history/history.sqlite3','reviews/reviews.sqlite3','reviews/reconciliation.sqlite3'):
                src=paths.data/relative
                if src.exists():
                    check_path(src,False);dest=tree/'auxiliary'/relative;dest.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
                    aux=sqlite3.connect(src.as_uri()+'?mode=ro',uri=True)
                    try:backup_database(aux,dest)
                    finally:aux.close()
                    private['auxiliary/'+relative]=hashlib.sha256(dest.read_bytes()).hexdigest()
            for name in ('asset-categories.json','card-email.json','bank-history-expected.json','bank-sync.json','gmail/email-settings.json'):
                src=paths.config/name
                if src.exists():copy_file(src,'config/'+name)
            (tree/'private-files.json').write_text(json.dumps(private));(tree/'private-files.json').chmod(0o600)
        plain=temp/'bundle.tar.gz'
        with tarfile.open(plain,'w:gz') as f:
            for item in tree.iterdir():f.add(item,arcname=item.name)
        crypt(plain,target,key)
        result=verify(target,key,paths.backups)
    return target,result

def execute(paths,verify_remote=False):
    mask=os.umask(0o077)
    try:return _execute(paths,verify_remote)
    finally:os.umask(mask)

def _execute(paths,verify_remote=False):
    paths.check();config_path=paths.config/'backup.json';check_path(config_path,False);cfg=json.loads(config_path.read_text());remote=cfg['remote']
    if not remote.startswith('nas:') or any(c in remote for c in ('\n','\r',' ')):raise LedgerError('backup_private_nas_remote_required')
    key=paths.config/'backup.key';check_path(key,False)
    with FileLock(paths.state/'backup-job.lock'):
        repo=paths.state/'backup-git';repo.mkdir(mode=0o700,exist_ok=True)
        if not (repo/'.git').exists():
            run(['git','init'],repo);run(['git','symbolic-ref','HEAD','refs/heads/main'],repo);run(['git','remote','add','origin',remote],repo)
        if run(['git','remote','get-url','origin'],repo)!=remote:raise LedgerError('backup_remote_changed')
        if verify_remote:
            with tempfile.TemporaryDirectory(prefix='nas-restore-',dir=str(paths.backups)) as tmp:
                clone=Path(tmp)/'git';run(['git','clone','--depth=1',remote,str(clone)])
                info=json.loads((clone/'backup-info.json').read_text())
                archive=clone/'snapshot.tar.gz.gpg'
                if hashlib.sha256(archive.read_bytes()).hexdigest()!=info['encrypted_sha256']:
                    raise LedgerError('backup_remote_checksum_mismatch')
                head=run(['git','rev-parse','HEAD'],clone)
                return dict(status='ok',remote_verified=True,remote_restored=True,commit=head,
                            backup_created_at=info['created_at'],**verify(archive,key,paths.backups))
        archive,result=create(paths,key)
        shutil.copyfile(archive,repo/'snapshot.tar.gz.gpg');(repo/'snapshot.tar.gz.gpg').chmod(0o600)
        info=dict(format=1,created_at=datetime.now(timezone.utc).isoformat(timespec='seconds'),encrypted_sha256=hashlib.sha256(archive.read_bytes()).hexdigest(),restore_checked=result)
        (repo/'backup-info.json').write_text(json.dumps(info));(repo/'backup-info.json').chmod(0o600)
        run(['git','add','--','snapshot.tar.gz.gpg','backup-info.json'],repo)
        if run(['git','ls-files'],repo).splitlines()!=['backup-info.json','snapshot.tar.gz.gpg']:raise LedgerError('backup_git_unexpected_files')
        run(['git','-c','user.name=Treasury Backup','-c','user.email=treasury@localhost','commit','-m','Encrypted daily backup '+info['created_at']],repo)
        run(['git','push','origin','main'],repo)
        head=run(['git','rev-parse','HEAD'],repo)
        if run(['git','ls-remote','origin','refs/heads/main'],repo).split()[0]!=head:raise LedgerError('backup_remote_verification_failed')
        # Retention applies only to this job's local ciphertext files, after successful push.
        for old in sorted(paths.backups.glob('auto-*.tar.gz.gpg'))[:-max(2,int(cfg.get('keep_local',7)))]:old.unlink()
        return dict(status='ok',remote_verified=True,commit=head,**result)
