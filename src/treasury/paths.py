"""One fail-closed XDG resolver for all private paths."""
import hashlib
import os
from pathlib import Path
from .sync_core import LedgerError

SOURCE_ROOT=Path(__file__).resolve().parents[2]

def contains(root,path):
    try: path.relative_to(root);return True
    except ValueError:return False

def private_path(value):
    p=Path(value).expanduser()
    if not p.is_absolute():raise LedgerError('private_path_must_be_absolute')
    p=p.resolve()
    if contains(SOURCE_ROOT,p):raise LedgerError('private_path_inside_source')
    return p

def check_path(path,directory=None):
    resolved=private_path(path)
    if path.exists():
        if directory is True and not path.is_dir():raise LedgerError('directory_required')
        if directory is False and not path.is_file():raise LedgerError('file_required')
        if path.stat().st_mode & 0o077:raise LedgerError('private_permissions_required')
        if path.stat().st_uid!=os.getuid():raise LedgerError('private_path_owner_mismatch')
    return resolved

class Paths:
    def __init__(self,data=None,env=None):
        env=os.environ if env is None else env
        home=Path.home()
        def xdg(name,fallback):
            value=env.get(name) or str(home/fallback)
            return private_path(value)/'treasury'
        selected=data if data is not None else env['TREASURY_DATA_DIR'] if 'TREASURY_DATA_DIR' in env else xdg('XDG_DATA_HOME','.local/share')
        self.data=private_path(selected)
        self.config=private_path(xdg('XDG_CONFIG_HOME','.config'))
        self.state=private_path(xdg('XDG_STATE_HOME','.local/state'))
        self.db=self.data/'ledger.sqlite3'
        self.documents=self.data/'documents'
        self.imports=self.data/'imports'
        self.reports=self.data/'reports'
        self.backups=self.data/'backups'
        self.runtime=self.state/('runtime-'+hashlib.sha256(str(self.data).encode()).hexdigest()[:16])
        self.lock=self.state/('ledger-'+hashlib.sha256(str(self.data).encode()).hexdigest()[:16]+'.lock')
    def check(self,require_db=True):
        for root in (self.data,self.config,self.state):
            check_path(root,True)
            if root.exists():
                for p in root.rglob('*'):
                    check_path(p)
                    if not contains(root,p.resolve()):raise LedgerError('private_symlink_escapes_root')
        if require_db and not self.db.is_file():raise LedgerError('database_missing_run_init_or_restore')
        check_path(self.db,False)
        return self
    def create(self):
        self.check(False)
        for p in (self.data,self.config,self.state,self.documents,self.imports,self.reports,self.backups,self.runtime):
            p.mkdir(mode=0o700,parents=True,exist_ok=True)
            check_path(p,True)
        return self
    def output(self,path):
        p=check_path(Path(path).expanduser())
        if not contains(self.data,p):raise LedgerError('output_must_be_inside_private_data')
        return p
    def document(self,relative):
        r=Path(relative)
        if r.is_absolute() or '..' in r.parts:raise LedgerError('attachment_path_escape')
        p=(self.documents/r).resolve()
        if not contains(self.documents,p):raise LedgerError('attachment_path_escape')
        check_path(p,False)
        return p
