import sqlite3
import os,tempfile,unittest,shutil,tarfile,io
from pathlib import Path
from treasury.paths import Paths
from treasury.storage import initialize
from treasury.backup_job import create,verify,unpack
from treasury.sync_core import LedgerError
class BackupJobTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('gpg'),'GPG required')
    def test_encrypted_roundtrip_and_private_allowlist(self):
        with tempfile.TemporaryDirectory() as root:
            old=os.umask(0o077)
            try:
                root=Path(root);p=Paths(str(root/'data'),{'XDG_CONFIG_HOME':str(root/'config'),'XDG_STATE_HOME':str(root/'state')});initialize(p)
                key=p.config/'backup.key';key.write_text('synthetic-passphrase-only');(p.config/'token.json').write_text('not-in-backup');(p.imports/'sample.eml').write_text('synthetic evidence')
                side=p.data/'history';side.mkdir(mode=0o700);aux=sqlite3.connect(str(side/'history.sqlite3'));aux.execute('PRAGMA journal_mode=WAL');aux.execute('CREATE TABLE evidence(value TEXT)');aux.execute("INSERT INTO evidence VALUES('synthetic history')");aux.commit()
                try:archive,result=create(p,key)
                finally:aux.close()
                self.assertTrue(result['projection_identical']);self.assertEqual(result['private_files'],2);self.assertEqual(result['auxiliary_databases'],1);self.assertNotIn(b'synthetic evidence',archive.read_bytes())
                self.assertTrue(verify(archive,key,p.backups)['projection_identical'])
            finally:os.umask(old)
    def test_archive_traversal_rejected(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t);a=p/'bad.tar.gz'
            with tarfile.open(a,'w:gz') as f:
                i=tarfile.TarInfo('../escape');i.size=1;f.addfile(i,io.BytesIO(b'x'))
            with self.assertRaises(LedgerError):unpack(a,p/'out')
