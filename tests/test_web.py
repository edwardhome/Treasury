import json,os,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from treasury.paths import Paths
from treasury.web import ReportViewer,bind_address,host_matches
from treasury.sync_core import LedgerError

class ViewerTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name);self.old_umask=os.umask(0o077)
        self.paths=Paths(str(self.root/'data'),{'XDG_CONFIG_HOME':str(self.root/'config'),'XDG_STATE_HOME':str(self.root/'state')})
        self.viewer=ReportViewer(self.paths,scope='all')
    def tearDown(self):os.umask(self.old_umask);self.temp.cleanup()
    def publish(self,scope_id='all'):
        target=self.viewer.root/'v-test';target.mkdir(parents=True,mode=0o700)
        (target/'report.json').write_text(json.dumps({'scope_id':scope_id}))
        (target/'index.html').write_text('synthetic report')
        (target/'assets.csv').write_text('name\nsynthetic\n')
        (self.viewer.root/'current').symlink_to(target.name)
        return target
    def test_missing_report_is_empty_ui_without_creating_data(self):
        status,kind,body=self.viewer.response('/')
        self.assertEqual(status,200);self.assertIn('尚未發布報表',body.decode())
        self.assertIn('尚無資料',body.decode());self.assertNotIn(' download',body.decode())
        self.assertFalse(self.paths.data.exists());self.assertFalse(self.paths.db.exists())
    def test_explicit_private_bind_and_scope(self):
        for address in ('8.8.8.8','::','localhost'):
            with self.assertRaises(LedgerError):bind_address(address)
        for address in ('0.0.0.0','127.0.0.1','192.168.1.10','100.64.0.10'):self.assertEqual(bind_address(address),address)
        with self.assertRaises(LedgerError):ReportViewer(self.paths)
    def test_wildcard_host_tracks_destination_interface(self):
        for addr in ('192.168.1.10','100.64.0.10','127.0.0.1'):
            self.assertTrue(host_matches(addr+':50003','0.0.0.0:50003',addr))
        self.assertTrue(host_matches('localhost:50003','0.0.0.0:50003','127.0.0.1'))
        for host in ('example.invalid:50003','192.168.1.10:50004','192.168.1.11:50003',None):
            self.assertFalse(host_matches(host,'0.0.0.0:50003','192.168.1.10'))
        self.assertFalse(host_matches('192.168.1.10:50003','127.0.0.1:50003','127.0.0.1'))

    def test_file_allowlist_and_no_directory_listing(self):
        self.publish()
        for path in ('/ledger.sqlite3','/../ledger.sqlite3','/%2e%2e/ledger.sqlite3','/current/','/.git/config','/documents/x','/assets.csv/../report.json'):
            self.assertEqual(self.viewer.response(path)[0],404)
        self.assertEqual(self.viewer.response('/assets.csv')[0],200)
    def test_mutations_always_rejected(self):
        for method in ('POST','PUT','DELETE','PATCH','OPTIONS'):
            self.assertEqual(self.viewer.response('/',method)[0],405)
        self.assertFalse(self.paths.data.exists())
    def test_other_scope_not_served(self):
        self.publish(scope_id='other-owner')
        self.assertEqual(self.viewer.response('/')[0],503)
    def test_current_and_file_symlinks_cannot_escape(self):
        target=self.publish();outside=self.root/'outside';outside.mkdir(mode=0o700)
        (outside/'report.json').write_text('{"scope_id":"all"}')
        (outside/'index.html').write_text('private sentinel')
        current=self.viewer.root/'current';current.unlink();current.symlink_to(outside)
        self.assertEqual(self.viewer.response('/')[0],503)
        current.unlink();current.symlink_to(target.name)
        (target/'index.html').unlink();(target/'index.html').symlink_to(outside/'index.html')
        response=self.viewer.response('/');self.assertEqual(response[0],503);self.assertNotIn(b'private sentinel',response[2])
    def test_refresh_picks_new_atomic_report(self):
        first=self.publish();self.assertEqual(self.viewer.response('/')[2],b'synthetic report')
        newer=self.viewer.root/'v-next';newer.mkdir(mode=0o700)
        (newer/'report.json').write_text('{"scope_id":"all"}');(newer/'index.html').write_text('updated report')
        pointer=self.viewer.root/'next';pointer.symlink_to(newer.name);pointer.replace(self.viewer.root/'current')
        self.assertEqual(self.viewer.response('/')[2],b'updated report')
    def test_permissions_fail_closed(self):
        target=self.publish();(target/'index.html').chmod(0o644)
        self.assertEqual(self.viewer.response('/')[0],503)
    def test_server_response_does_not_open_database(self):
        with patch('sqlite3.connect',side_effect=AssertionError('viewer must not open DB')):
            self.assertEqual(self.viewer.response('/')[0],200)
            self.publish();self.assertEqual(self.viewer.response('/report.json')[0],200)
