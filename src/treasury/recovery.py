"""Consistent backup, isolated restore, and rehearsed v2 migration."""
import hashlib,json,os,shutil,sqlite3,tempfile,uuid
from pathlib import Path
from .paths import contains,check_path
from .storage import connect,apply_v3,apply_v4,apply_v5,VERSION
from .model import apply_batch,rows,number,text,today,register
from .portfolio import build_report
from .sync_core import LedgerError,backup_database,now

def digest(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def integrity(db):
    if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok' or db.execute('PRAGMA foreign_key_check').fetchall():raise LedgerError('database_integrity_failed')
def counts(db):
    names=[r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    return {name:db.execute('SELECT COUNT(*) FROM "'+name.replace('"','""')+'"').fetchone()[0] for name in names}

def attach(db,paths,event_id,source,document_id,commit=False):
    from .model import get,ident
    get(db,'asset_events','event_id',event_id);ident(document_id)
    source=Path(source).resolve()
    if not source.is_file():raise LedgerError('attachment_file_missing')
    checksum=digest(source);relative=hashlib.sha256(document_id.encode()).hexdigest()[:16]+'-'+checksum+'.bin';target=paths.document(relative)
    old=db.execute('SELECT * FROM documents WHERE document_id=?',(document_id,)).fetchone()
    if old:
        if old['sha256']!=checksum or old['event_id']!=event_id:raise LedgerError('attachment_identity_conflict')
        return {'duplicate':True,'committed':False}
    if commit:
        paths.documents.mkdir(mode=0o700,exist_ok=True)
        if not target.exists():shutil.copyfile(source,target);target.chmod(0o600)
        if digest(target)!=checksum:raise LedgerError('attachment_hash_mismatch')
        with db:db.execute('INSERT INTO documents VALUES(?,?,?,?,?)',(document_id,relative,checksum,event_id,now()))
    return {'document_id':document_id,'sha256':checksum,'committed':commit}

def backup(db,paths,destination):
    target=paths.output(destination)
    if target.exists():raise LedgerError('backup_destination_exists')
    target.mkdir(mode=0o700,parents=True)
    try:
        backup_database(db,target/'ledger.sqlite3')
        snap=connect(target/'ledger.sqlite3',True)
        try:
            integrity(snap);asof=today();documents=rows(snap,'SELECT * FROM documents ORDER BY document_id')
            (target/'documents').mkdir(mode=0o700)
            for document in documents:
                original=paths.document(document['relative_path'])
                if digest(original)!=document['sha256']:raise LedgerError('attachment_hash_mismatch')
                dest=target/'documents'/document['relative_path'];dest.parent.mkdir(mode=0o700,parents=True,exist_ok=True);shutil.copyfile(original,dest);dest.chmod(0o600)
            manifest={'format':1,'schema':snap.execute('PRAGMA user_version').fetchone()[0],'as_of':asof,'database_sha256':digest(target/'ledger.sqlite3'),'counts':counts(snap),'documents':documents,'projection':build_report(snap,asof,scope='all')}
            (target/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2));(target/'manifest.json').chmod(0o600)
        finally:snap.close()
        return {'backup':str(target),'database_sha256':manifest['database_sha256']}
    except BaseException:shutil.rmtree(target);raise

def restore(bundle,paths):
    bundle=Path(bundle).resolve()
    if paths.db.exists():raise LedgerError('restore_database_already_exists')
    paths.create();manifest=json.loads((bundle/'manifest.json').read_text())
    if manifest.get('format')!=1 or manifest.get('schema') not in (3,4,5,6):raise LedgerError('backup_format_invalid')
    def read_backup(path):
        db=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True);db.row_factory=sqlite3.Row;db.execute('PRAGMA foreign_keys=ON')
        if db.execute('PRAGMA user_version').fetchone()[0]!=manifest['schema']:db.close();raise LedgerError('backup_schema_mismatch')
        return db
    source=(bundle/'ledger.sqlite3').resolve()
    if not contains(bundle,source) or digest(source)!=manifest['database_sha256']:raise LedgerError('backup_hash_mismatch')
    stage=Path(tempfile.mkdtemp(prefix='.restore-',dir=str(paths.data)))
    try:
        db=read_backup(source)
        try:integrity(db);backup_database(db,stage/'ledger.sqlite3')
        finally:db.close()
        candidate=read_backup(stage/'ledger.sqlite3')
        try:
            integrity(candidate)
            projection=build_report(candidate,manifest['as_of'],scope='all')
            if manifest['schema']==3:
                for row,old in zip(projection['ledger'],manifest['projection']['ledger']):
                    if 'net_confirmed' not in old:row.pop('net_confirmed',None)
            if counts(candidate)!=manifest['counts'] or projection!=manifest['projection']:raise LedgerError('restored_projection_mismatch')
            docs=rows(candidate,'SELECT * FROM documents ORDER BY document_id')
            if docs!=manifest['documents']:raise LedgerError('attachment_manifest_mismatch')
            for item in docs:
                relative=Path(item['relative_path']);dest=paths.document(str(relative));original=(bundle/'documents'/relative).resolve()
                if not contains(bundle/'documents',original) or digest(original)!=item['sha256']:raise LedgerError('attachment_hash_mismatch')
                dest.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
                if dest.exists() and digest(dest)!=item['sha256']:raise LedgerError('restore_attachment_conflict')
                shutil.copyfile(original,dest);dest.chmod(0o600)
        finally:candidate.close()
        os.replace(stage/'ledger.sqlite3',paths.db)
        return {'restored':str(paths.db),'integrity':'ok','projection_identical':True,'schema':manifest['schema'],'upgrade_required':manifest['schema'] not in (5,6)}
    finally:shutil.rmtree(stage)

def migrate_v2(source,paths):
    source=Path(source).resolve();same=source==paths.db.resolve()
    if paths.db.exists() and not same:raise LedgerError('migration_destination_exists')
    paths.create();old=sqlite3.connect(source.as_uri()+'?mode=ro',uri=True);old.row_factory=sqlite3.Row
    stage=Path(tempfile.mkdtemp(prefix='.migrate-',dir=str(paths.data)))
    try:
        if old.execute('PRAGMA user_version').fetchone()[0]!=2:raise LedgerError('only_explicit_v2_migration_supported')
        integrity(old);original_counts=counts(old)
        from .legacy_report import portfolio_view
        previous=portfolio_view(old)
        backup_path=paths.backups/('before-v3-'+uuid.uuid4().hex+'.sqlite3');backup_database(old,backup_path)
        backup_database(old,stage/'ledger.sqlite3')
        candidate=sqlite3.connect(str(stage/'ledger.sqlite3'));candidate.row_factory=sqlite3.Row;candidate.execute('PRAGMA foreign_keys=ON')
        try:
            apply_v3(candidate)
            apply_v4(candidate)
            apply_v5(candidate)
            with candidate:
                candidate.execute("INSERT INTO sources VALUES('manual','manual','本機手動登錄')")
                candidate.execute("INSERT INTO sources VALUES('migration-v2','migration','舊版帳本待核期初')")
                for item in previous:
                    if item['shares'] is None or item['shares']<=0:
                        if item['shares'] is None:candidate.execute('INSERT INTO reviews VALUES(?,?,?,?,?,?,?)',(uuid.uuid4().hex,item['account_id'],None,None,'legacy_quantity_unknown','pending',now()))
                        continue
                    instrument='legacy-'+item['symbol'];lot_id='legacy-'+hashlib.sha256((item['account_id']+':'+item['symbol']).encode()).hexdigest()[:24]
                    register(candidate,{'entity':'instrument','instrument_id':instrument,'name':item['symbol'],'asset_class':'listed_stock','currency':'TWD','unit':'股','market':'TW','symbol':item['symbol']})
                    register(candidate,{'entity':'lot','lot_id':lot_id,'instrument_id':instrument,'original_quantity':str(item['shares']),'original_cost':item['total_cost'],'needs_review':True})
                    register(candidate,{'entity':'event','event_id':lot_id+':opening','account_id':item['account_id'],'instrument_id':instrument,'lot_id':lot_id,'kind':'opening','effective_date':today(),'quantity':str(item['shares']),'amount':item['total_cost'],'source_id':'migration-v2'})
                    candidate.execute('INSERT INTO reviews VALUES(?,?,?,?,?,?,?)',(uuid.uuid4().hex,item['account_id'],lot_id,None,'legacy_original_date_and_ownership_unknown','pending',now()))
            integrity(candidate)
            if any(counts(candidate).get(k)!=n for k,n in original_counts.items()):raise LedgerError('legacy_row_count_changed')
            after=build_report(candidate,today(),scope='all')
            expected=sorted((r['account_id'],r['symbol'],str(r['shares']),r['total_cost']) for r in previous if r['shares'] is not None and r['shares']>0)
            actual=sorted((r['account_id'],r['symbol'],r['quantity'],r['cost']) for r in after['assets'])
            if expected!=actual:raise LedgerError('migration_quantity_cost_mismatch')
            result={'backup':str(backup_path),'original_counts':original_counts,'quantity_cost_identical':True,'review_count':candidate.execute('SELECT COUNT(*) FROM reviews').fetchone()[0],'ownership_inferred':False}
        finally:candidate.close()
        old.close();old=None
        os.replace(stage/'ledger.sqlite3',paths.db)
        return result
    finally:
        if old:old.close()
        shutil.rmtree(stage)


def upgrade_v3(paths):
    """Backup and validate a candidate before replacing the original database."""
    paths.check(True)
    checkpoint=sqlite3.connect(paths.db.as_uri()+'?mode=rw',uri=True,timeout=.2)
    try:
        if checkpoint.execute('PRAGMA user_version').fetchone()[0]!=3:raise LedgerError('upgrade_requires_v3')
        if checkpoint.execute('PRAGMA journal_mode').fetchone()[0]=='wal':
            if checkpoint.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()[0]:raise LedgerError('upgrade_checkpoint_busy')
            if checkpoint.execute('PRAGMA journal_mode=DELETE').fetchone()[0]!='delete':raise LedgerError('upgrade_checkpoint_busy')
    finally:checkpoint.close()
    old=sqlite3.connect(paths.db.as_uri()+'?mode=ro',uri=True);old.row_factory=sqlite3.Row
    stage=Path(tempfile.mkdtemp(prefix='.upgrade-',dir=str(paths.data)))
    try:
        if old.execute('PRAGMA user_version').fetchone()[0]!=3:raise LedgerError('upgrade_requires_v3')
        integrity(old);original_counts=counts(old);previous=build_report(old,scope='all')
        bundle=paths.backups/('before-analytics-'+uuid.uuid4().hex);bundle.mkdir(mode=0o700);saved=bundle/'ledger.sqlite3';backup_database(old,saved)
        documents=rows(old,'SELECT * FROM documents ORDER BY document_id');(bundle/'documents').mkdir(mode=0o700)
        for item in documents:
            source=paths.document(item['relative_path'])
            if digest(source)!=item['sha256']:raise LedgerError('attachment_hash_mismatch')
            target=bundle/'documents'/item['relative_path'];target.parent.mkdir(mode=0o700,parents=True,exist_ok=True);shutil.copyfile(source,target);target.chmod(0o600)
        manifest={'format':1,'schema':3,'as_of':previous['as_of'],'database_sha256':digest(saved),'counts':original_counts,'documents':documents,'projection':previous}
        (bundle/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False));(bundle/'manifest.json').chmod(0o600)
        backup_database(old,stage/'ledger.sqlite3')
        candidate=sqlite3.connect(str(stage/'ledger.sqlite3'));candidate.row_factory=sqlite3.Row
        try:
            candidate.execute('PRAGMA foreign_keys=ON');apply_v4(candidate);apply_v5(candidate);integrity(candidate)
            if any(counts(candidate)[k]!=v for k,v in original_counts.items() if k!='schema_migrations'):raise LedgerError('upgrade_row_count_changed')
            if build_report(candidate,previous['as_of'],scope='all')!=previous:raise LedgerError('upgrade_projection_changed')
        finally:candidate.close()
        old.close();old=None;os.replace(stage/'ledger.sqlite3',paths.db)
        return {'schema':VERSION,'backup':str(saved),'projection_identical':True}
    finally:
        if old:old.close()
        shutil.rmtree(stage)
