"""Synthetic editor tests: authorization, immutable drafts, source conflicts, maintenance."""
import json,os,sqlite3,tempfile,unittest,uuid,io
from email.message import Message
from types import SimpleNamespace
from treasury.web import handler_for
from pathlib import Path
from treasury.paths import Paths
from treasury.storage import initialize,connect
from treasury.email_ingest import ingest,reconcile
from treasury.review_editor import response,save,listing,ReviewError
from treasury.maintenance import model,handle,SCHEMAS
from tests.test_v04 import message
from tests.test_v03 import setup_records,quote
from treasury.model import apply_batch,positions

class EditorTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.mask=os.umask(0o077);root=Path(self.tmp.name)
        self.p=Paths(str(root/'data'),{'XDG_CONFIG_HOME':str(root/'config'),'XDG_STATE_HOME':str(root/'state')});initialize(self.p)
        (self.p.data/'reviews').mkdir(mode=0o700);(self.p.config/'editor.key').write_text('x'*40)
        self.db=connect(self.p.db);apply_batch(self.db,setup_records('100','1000','listed_stock',symbol='0042')+[quote('q','12',True,True,method='market')],True)
        with self.db:
            for kind in ('fill','dca','statement'):ingest(self.db,kind,message(kind),gmail=True)
    def tearDown(self):self.db.close();self.tmp.cleanup();os.umask(self.mask)
    def payload(self):
        row=listing(self.p)['items'][0]
        return dict(id=row['id'],source_version=row['source_version'],revision=row['revision'],values=row['values'],note='Synthetic review',status='reviewed')
    def finance_body(self,kind,values,base=''):
        return dict(version=model(self.db,self.p)['version'],kind=kind,base_id=base,values={k:values.get(k,False if t=='bool' else None) for k,l,t in SCHEMAS[kind][1]},effective_date='2025-02-01',note='Synthetic terms',request_id=uuid.uuid4().hex)
    def test_authorization_scope_and_private_key_modes(self):
        self.assertEqual(response(self.p,'all','GET',None)[0],401)
        self.assertEqual(response(self.p,'other','GET','Bearer '+'x'*40)[0],404)
        self.assertEqual(response(self.p,'all','GET','Bearer '+'x'*40)[0],200)
        (self.p.config/'editor.key').chmod(0o644)
        self.assertEqual(response(self.p,'all','GET','Bearer '+'x'*40)[0],503)
    def test_save_audit_original_and_ledger_unchanged(self):
        before=positions(self.db);source=self.db.execute('SELECT payload FROM email_transactions').fetchone()[0]
        p=self.payload();p['values']['strategy']='MANUAL';first=save(self.p,p)['item']
        self.assertEqual(first['values']['strategy'],'MANUAL');self.assertEqual(first['original']['strategy'],'DCA')
        second=self.payload();second['note']='Another synthetic correction';save(self.p,second)
        self.assertEqual(len(listing(self.p)['items'][0]['history']),2)
        self.assertEqual(positions(self.db),before);self.assertEqual(self.db.execute('SELECT payload FROM email_transactions').fetchone()[0],source)
        with self.db:reconcile(self.db)
        self.assertEqual(listing(self.p)['items'][0]['values']['strategy'],'MANUAL')
    def test_stale_edit_and_replay_cannot_overwrite(self):
        p=self.payload();save(self.p,p)
        with self.assertRaises(ReviewError) as e:save(self.p,p)
        self.assertEqual(e.exception.status,409)
    def test_source_change_requires_refresh(self):
        p=self.payload();save(self.p,p)
        with self.db:self.db.execute("UPDATE email_transactions SET status='review'")
        self.assertTrue(listing(self.p)['items'][0]['source_changed'])
        with self.assertRaises(ReviewError):save(self.p,dict(self.payload(),source_version=p['source_version']))
    def test_invalid_cashflow_decimal_and_missing_note(self):
        for field,val in [('quantity','NaN'),('quantity','0'),('price','1e5'),('date','2025-02-30'),('net_cashflow','999')]:
            p=self.payload();p['values'][field]=val
            with self.assertRaises(ReviewError):save(self.p,p)
        p=self.payload();p['note']=''
        with self.assertRaises(ReviewError):save(self.p,p)
    def test_missing_draft_values_stay_null(self):
        p=self.payload();p['status']='draft';p['values']['fee']=None
        self.assertIsNone(save(self.p,p)['item']['values']['fee'])
    def test_booked_record_cannot_edit(self):
        with self.db:self.db.execute("UPDATE email_transactions SET event_id=(SELECT event_id FROM asset_events LIMIT 1)")
        with self.assertRaises(ReviewError):save(self.p,self.payload())
    def test_finance_preview_commit_backup_and_history(self):
        p=self.finance_body('pledge_contract',dict(contract_id='synthetic-contract',label='Synthetic loan',principal='500',start_date='2025-02-01',interest_basis=365,verified=True))
        before=positions(self.db);raw=json.dumps(p).encode()
        self.assertTrue(handle(self.p,'POST',raw)['preview']);self.assertEqual(self.db.execute('SELECT count(*) FROM pledge_contracts').fetchone()[0],0)
        self.assertTrue(handle(self.p,'PUT',raw)['saved']);self.assertEqual(positions(self.db),before)
        self.assertEqual(len(list(self.p.backups.glob('before-web-maintenance-*'))),1)
        with self.assertRaises(ReviewError):handle(self.p,'PUT',raw)
    def test_finance_failures_do_not_write(self):
        p=self.finance_body('pledge_contract',dict(contract_id='synthetic-contract',label='Synthetic loan',principal='500',verified=True))
        status,_=response(self.p,'all','PUT','Bearer '+'x'*40,json.dumps(p).encode(),True)
        self.assertEqual(status,400);self.assertEqual(self.db.execute('SELECT count(*) FROM pledge_contracts').fetchone()[0],0)
    def test_note_saved_without_changing_ledger(self):
        p=self.finance_body('review_note',dict(note_id='synthetic-note',label='Missing cost',detail='Synthetic source needed'))
        raw=json.dumps(p).encode();before=positions(self.db)
        self.assertTrue(handle(self.p,'POST',raw)['note_only']);self.assertTrue(handle(self.p,'PUT',raw)['saved'])
        self.assertEqual(positions(self.db),before);self.assertEqual(model(self.db,self.p)['records'][0]['detail'],'Synthetic source needed')

    def test_http_origin_content_type_and_size_guards(self):
        viewer=SimpleNamespace(paths=self.p,scope_id='all')
        cls=handler_for(viewer,'127.0.0.1:50103')
        def request(method='PUT',origin='http://127.0.0.1:50103',ctype='application/json',length='2'):
            h=object.__new__(cls);h.command=method;h.path='/v1/email/reviews';h.headers=Message()
            h.headers['Host']='127.0.0.1:50103';h.headers['Authorization']='Bearer '+'x'*40
            if origin is not None:h.headers['Origin']=origin
            h.headers['Content-Type']=ctype;h.headers['Content-Length']=length;h.rfile=io.BytesIO(b'{}')
            return h.reviews()[0]
        self.assertEqual(request(origin='http://untrusted.invalid'),403)
        self.assertEqual(request(origin=None),403)
        self.assertEqual(request(ctype='text/plain'),415)
        self.assertEqual(request(length='20000'),413)
        self.assertEqual(request(method='DELETE'),405)
        self.assertEqual(request(method='GET',origin=None),200)
