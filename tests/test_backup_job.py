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
                reviews=p.data/'reviews';reviews.mkdir(mode=0o700)
                rdb=sqlite3.connect(str(reviews/'reconciliation.sqlite3'));rdb.execute('CREATE TABLE anchors(value TEXT)');rdb.execute("INSERT INTO anchors VALUES('synthetic confirmed balance')");rdb.commit();rdb.close()
                try:archive,result=create(p,key)
                finally:aux.close()
                self.assertTrue(result['projection_identical']);self.assertEqual(result['private_files'],3);self.assertEqual(result['auxiliary_databases'],2);self.assertNotIn(b'synthetic evidence',archive.read_bytes())
                self.assertTrue(verify(archive,key,p.backups)['projection_identical'])
            finally:os.umask(old)
    def test_archive_traversal_rejected(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t);a=p/'bad.tar.gz'
            with tarfile.open(a,'w:gz') as f:
                i=tarfile.TarInfo('../escape');i.size=1;f.addfile(i,io.BytesIO(b'x'))
            with self.assertRaises(LedgerError):unpack(a,p/'out')

class BackupDiagnosticTests(unittest.TestCase):
    def test_failure_classified_without_credentials_arguments_or_raw_output(self):
        import json,subprocess
        from unittest.mock import patch
        from treasury.backup_job import run,BackupCommandError
        secret='synthetic-secret-for-redaction'
        for stderr,code in [
            ('Permission denied (publickey) '+secret,'authentication_failed'),
            ('remote: No space left on device '+secret,'storage_full'),
            ('fatal: pack-objects died of signal 9 '+secret,'pack_process_killed'),
            ('Connection reset by peer '+secret,'connection_interrupted'),
            ('remote: arbitrary private response '+secret,'unclassified_process_failure')]:
            result=subprocess.CompletedProcess([],128,secret.encode(),stderr.encode())
            with patch('treasury.backup_job.subprocess.run',return_value=result):
                with self.assertRaises(BackupCommandError) as c:run(['git','push','https://user:'+secret+'@example.test/private'],cwd='/private/'+secret)
            d=c.exception.diagnostic;encoded=json.dumps(d)+str(c.exception)+repr(c.exception)
            self.assertIn(code,d['reason_codes']);self.assertEqual(d['stage'],'git_push')
            self.assertEqual(d['exit_code'],128);self.assertFalse(d['raw_output_logged'])
            for private in (secret,'example.test','/private/','arbitrary private response'):
                self.assertNotIn(private,encoded)
    def test_timeout_and_launch_failure_are_safe(self):
        import subprocess,json
        from unittest.mock import patch
        from treasury.backup_job import run,BackupCommandError
        for error,code in [(subprocess.TimeoutExpired(['private-token'],180,stderr=b'password=synthetic-secret'),'command_timeout'),
                           (FileNotFoundError(2,'private-secret'),'process_start_failed')]:
            with patch('treasury.backup_job.subprocess.run',side_effect=error):
                with self.assertRaises(BackupCommandError) as c:run(['gpg','--passphrase-file','/private/key','--decrypt'])
            self.assertIn(code,c.exception.diagnostic['reason_codes'])
            self.assertNotIn('secret',json.dumps(c.exception.diagnostic));self.assertEqual(c.exception.diagnostic['stage'],'gpg_decrypt')
    def test_signal_has_numeric_detail_only(self):
        import subprocess
        from unittest.mock import patch
        from treasury.backup_job import run,BackupCommandError
        with patch('treasury.backup_job.subprocess.run',return_value=subprocess.CompletedProcess([],-9,b'',b'')):
            with self.assertRaises(BackupCommandError) as c:run(['git','push','origin','main'])
        self.assertEqual(c.exception.diagnostic['signal'],9)
    def test_service_status_and_console_contain_safe_diagnostics_only(self):
        import json,runpy,contextlib
        from unittest.mock import patch
        from treasury.backup_job import BackupCommandError
        with tempfile.TemporaryDirectory() as root:
            old=os.umask(0o077)
            try:
                root=Path(root);p=Paths(str(root/'data'),{'XDG_CONFIG_HOME':str(root/'config'),'XDG_STATE_HOME':str(root/'state')});p.create()
                error=BackupCommandError('git','git_push',1.25,128,b'Permission denied password=synthetic-sensitive-value')
                output=io.StringIO()
                with patch('treasury.paths.Paths',return_value=p),patch('treasury.backup_job.execute',side_effect=error),contextlib.redirect_stdout(output):
                    with self.assertRaises(SystemExit) as c:runpy.run_path(str(Path(__file__).resolve().parents[1]/'scripts/backup_treasury.py'),run_name='__main__')
                self.assertEqual(c.exception.code,1)
                status=p.state/'backup-status.json';saved=json.loads(status.read_text())
                self.assertEqual(saved['diagnostic']['stage'],'git_push');self.assertEqual(saved['diagnostic']['exit_code'],128)
                self.assertEqual(status.stat().st_mode&0o777,0o600)
                self.assertNotIn('synthetic-sensitive-value',status.read_text()+output.getvalue())
                self.assertEqual(json.loads(output.getvalue()),saved)
            finally:os.umask(old)
