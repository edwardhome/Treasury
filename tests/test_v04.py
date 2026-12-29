"""Entirely synthetic examples; no fixtures copied from personal email or ledger."""
import json,os,sqlite3,tempfile,unittest,re
from pathlib import Path
from email.message import EmailMessage
from decimal import Decimal
from treasury.paths import Paths
from treasury.storage import initialize,connect
from treasury.model import apply_batch,positions
from treasury.portfolio import build_report
from treasury.finance import record,summary,accrued
from treasury.email_ingest import ingest,preview,book
from treasury.upgrade_finance import migrate,rollback,signature
from treasury.dca import xirr
from treasury.sync_core import LedgerError
from adapters.email.esun import parse
from adapters.email.base import EmailError
from adapters.email.gmail import Gmail
from tests.test_v03 import setup_records,quote


def message(kind,qty='20',price='10.50',order='SYNTH1',executed=True,formal_amount='210',fee='2',net='-212',html=True,fill_time=None):
    msg=EmailMessage();msg['From']='esun@esunsec.com.tw';msg['To']='synthetic@example.invalid'
    msg['Authentication-Results']='mx.google.com; dmarc=pass header.from=esunsec.com.tw'
    if kind=='fill':
        msg['Subject']='成交回報通知';body='委託書序號：'+order+' 股票名稱：0042合成股票 委託類別：零股買進 成交股數：'+qty+' 股 成交價格：NT$'+price+'元 成交日期：2025/02/03 回報時間：09:30:'+(fill_time or ('01' if qty=='10' else '02'))
    elif kind=='dca':
        msg['Subject']='股票e指存委託狀況通知';cells=['SYNTHPLAN','日日存','03','合成股票 (0042)','300','2025/01/01','成交' if executed else '未成交',price if executed else '- ',qty if executed else '-']
        body='2025/02/03委託狀況如下表 '+('<table><tr>'+''.join('<td>'+c+'</td>' for c in cells)+'</tr></table>' if html else ' '.join(cells))
    else:
        msg['Subject']='交易明細通知';cells=['現股買進','0042合成股票',qty,price,formal_amount,fee,'0','0','0','0','0','0','0',net]
        body='2025/02/03 的交易明細 '+('<table><tr>'+''.join('<td>'+c+'</td>' for c in cells)+'</tr></table>' if html else ' '.join(cells))
    msg.set_content(body,subtype='html' if html else 'plain');return msg.as_bytes()

class V04Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.mask=os.umask(0o077)
        self.paths=Paths(str(self.root/'data'),{'XDG_CONFIG_HOME':str(self.root/'config'),'XDG_STATE_HOME':str(self.root/'state')});initialize(self.paths);self.db=connect(self.paths.db)
        apply_batch(self.db,setup_records('100','1000','listed_stock',symbol='0042')+[quote('q','12',True,True,method='market')],True)
    def tearDown(self):self.db.close();self.tmp.cleanup();os.umask(self.mask)
    def transaction_rows(self):return [json.loads(r[0]) for r in self.db.execute("SELECT payload FROM email_transactions WHERE status!='superseded'")]
    def load(self,kind,mid=None,**kw):
        with self.db:return ingest(self.db,mid or kind,message(kind,**kw),gmail=True)
    def finance(self,kind,rid,**kw):
        with self.db:return record(self.db,dict(kind=kind,record_id=rid,effective_date='2025-02-01',**kw),True)
    def test_three_notices_five_replays_one_formal_and_no_holdings_write(self):
        before=positions(self.db)
        for _ in range(5):
            for kind in ('fill','dca','statement'):self.load(kind)
        rows=self.transaction_rows();self.assertEqual(len(rows),1);self.assertEqual(rows[0]['strategy'],'DCA');self.assertEqual(rows[0]['net_cashflow'],'-212');self.assertEqual(positions(self.db),before)
    def test_dry_run_isolated(self):
        result=preview(self.db,[(k,message(k)) for k in ('fill','dca','statement')],gmail=True)
        self.assertEqual(len(result['transactions']),1);self.assertEqual(self.db.execute('select count(*) from email_messages').fetchone()[0],0)
    def test_unexecuted_does_not_create_transaction(self):
        self.load('dca',executed=False);self.assertEqual(self.transaction_rows(),[])
    def test_partial_fills_same_order_combine(self):
        self.load('fill','f1',qty='10');self.load('fill','f2',qty='10',price='11.50',fill_time='03')
        self.load('statement',qty='20',price='11',formal_amount='220',net='-222')
        self.assertEqual(len(self.transaction_rows()),1);self.assertEqual(self.transaction_rows()[0]['fill_count'],2)
    def test_manual_and_dca_separate(self):
        for kind in ('fill','dca','statement'):self.load(kind)
        self.load('fill','manual',qty='30',order='SYNTH2')
        self.load('statement','manual-summary',qty='30',formal_amount='315',net='-317')
        self.assertEqual({r['strategy'] for r in self.transaction_rows()},{'DCA','MANUAL'})
    def test_ambiguous_identical_orders_require_review(self):
        self.load('fill','first');self.load('fill','second',order='SYNTH2');self.load('statement')
        self.assertTrue(any('transaction_identity_requires_review' in r['reasons'] for r in self.transaction_rows()))
    def test_same_execution_id_different_price_requires_review(self):
        self.load('fill','first');self.load('fill','conflict',price='11.50')
        self.load('statement')
        self.assertIn('execution_key_conflict',next(r for r in self.transaction_rows() if r.get('formal'))['reasons'])

    def test_same_message_changed_content_rejected(self):
        self.load('fill')
        with self.assertRaises(LedgerError):self.load('fill',qty='30')
    def test_reparse_is_idempotent(self):
        self.load('fill');self.load('statement')
        with self.db:ingest(self.db,'fill',message('fill'),gmail=True,reparse=True)
        self.assertEqual(len(self.transaction_rows()),1)
    def test_nested_forward_stays_review_even_with_claimed_auth_headers(self):
        outer=EmailMessage();outer['From']='synthetic@example.invalid';outer.set_content('forward');outer.add_attachment(__import__('email').message_from_bytes(message('fill')))
        r=parse(outer.as_bytes(),['synthetic@example.invalid'],gmail=True)
        self.assertFalse(r['trusted']);self.assertEqual(r['verification'],'forwarded_original_requires_review')
    def test_plain_text_and_html_parse_equally(self):
        for k in ('fill','dca','statement'):
            a=parse(message(k));b=parse(message(k,html=False));self.assertEqual(a['observations'],b['observations'])
    def test_formal_rounding_and_fee_take_precedence(self):
        self.load('fill',price='10.51');self.load('statement',price='10.51')
        r=self.transaction_rows()[0];self.assertEqual(r['amount'],'210');self.assertEqual(r['fee'],'2');self.assertEqual(r['net_cashflow'],'-212')
    def test_invalid_net_requires_review(self):
        self.load('fill');self.load('statement',net='-999');self.assertIn('statement_amount_mismatch',self.transaction_rows()[0]['reasons'])
    def test_booking_before_cutover_blocked(self):
        self.load('fill');self.load('statement');tid=self.transaction_rows()[0]['transaction_id']
        with self.assertRaises(LedgerError):book(self.db,tid,'a','2025-02-04')
    def test_booked_buy_is_idempotent_and_cutover_policy_is_enforced(self):
        from treasury.receiver import policy
        with self.db:self.db.execute("UPDATE accounts SET broker='esun' WHERE account_id='a'")
        policy(self.db,'a','2025-02-03',baseline_confirmed=True,cost_method='fifo')
        self.load('fill');self.load('statement');tid=self.transaction_rows()[0]['transaction_id']
        self.assertEqual(book(self.db,tid,'a','2025-02-03')['status'],'booked')
        self.assertEqual(book(self.db,tid,'a','2025-02-03')['status'],'duplicate')
        report=build_report(self.db,'2025-02-03',scope='all')
        self.assertEqual(sum(Decimal(a['quantity']) for a in report['assets']),120)
        self.assertEqual(sum(Decimal(a['cost']) for a in report['assets']),1212)
        self.assertEqual(self.db.execute("SELECT count(*) FROM analytical_inputs WHERE kind='settlement'").fetchone()[0],1)

    def test_fractional_cost_split_remains_exact_and_renderable(self):
        from treasury.workflows import enrich
        with self.db:
            self.db.execute("UPDATE lots SET original_quantity='101' WHERE lot_id='lot'")
            self.db.execute("UPDATE asset_events SET quantity='101' WHERE event_id='open'")
        apply_batch(self.db,[dict(entity='event',event_id='out',account_id='a',instrument_id='i',lot_id='lot',kind='transfer_out',effective_date='2025-02-01',quantity='33',transfer_id='split'),dict(entity='event',event_id='in',account_id='b',instrument_id='i',lot_id='lot',kind='transfer_in',effective_date='2025-02-01',quantity='33',transfer_id='split')],True)
        result=enrich(self.db,build_report(self.db,'2025-02-02',scope='all'))
        self.assertEqual(sum(Decimal(a['cost']) for a in result['assets']),1000)
        self.assertEqual(sum(Decimal(a['quantity']) for a in result['assets']),101)

    def test_verified_contract_threshold_and_scenario(self):
        self.finance('holding_state','state',account_id='a',lot_id='lot',states=[dict(status='PLEDGED',quantity='100')])
        self.finance('pledge_contract','contract',contract_id='c',principal='500',start_date='2025-02-01',interest_basis=365,verified=True,history_complete=True,include_interest=False,collateral_factor='1',call_ratio='1.5')
        self.finance('rate','rate',contract_id='c',annual_rate='.0365',verified=True)
        self.finance('collateral','col',contract_id='c',collateral_id='stock',account_id='a',lot_id='lot',quantity='100')
        r=summary(self.db,build_report(self.db,'2025-02-03',scope='all'))['contracts'][0]
        self.assertEqual((r['collateral_value'],r['maintenance_ratio'],r['trigger_price']),('1200','2.4','7.5'))
        self.assertEqual(r['interest_accrued'],'0.1000')
        self.assertEqual(r['scenarios'][0]['maintenance_ratio'],'2.16')
        with self.assertRaises(LedgerError):self.finance('collateral','duplicate',contract_id='c',collateral_id='double',account_id='a',lot_id='lot',quantity='1')

    def test_email_network_fetch_does_not_lock_broker_writer(self):
        from treasury.v04_cli import dispatch
        from treasury.sync_core import FileLock
        from unittest.mock import patch
        from types import SimpleNamespace
        args=SimpleNamespace(command='email',action='poll',config_dir=None,commit=False,dry_run=True)
        def fetch(*args):
            with FileLock(self.paths.lock):pass
            return {},[],[]
        with patch('treasury.v04_cli.fetch_poll',side_effect=fetch):
            result=dispatch(args,self.paths)
        self.assertEqual(result['book_writes'],0)

    def test_unrelated_and_large_mail_rejected(self):
        with self.assertRaises(EmailError):parse(b'From: other@example.invalid\nSubject: hello\n\nhello')
        with self.assertRaises(EmailError):parse(b'x'*(5*1024*1024+1))
    def test_pledge_and_release_preserve_cost_quantity_pnl(self):
        before=build_report(self.db,'2025-02-02',scope='all')['assets'][0]
        self.finance('holding_state','pledge',account_id='a',lot_id='lot',states=[dict(status='PLEDGED',quantity='70',custodian=None),dict(status='AVAILABLE',quantity='30')])
        after=build_report(self.db,'2025-02-02',scope='all')['assets'][0]
        self.assertEqual(after['locked_quantity'],'70')
        for key in ('cost','quantity','realized_pnl'):self.assertEqual(before[key],after[key])
        with self.db:record(self.db,dict(kind='holding_state',record_id='release',effective_date='2025-02-03',account_id='a',lot_id='lot',states=[dict(status='AVAILABLE',quantity='100')]),True)
        self.assertEqual(build_report(self.db,'2025-02-03',scope='all')['assets'][0]['locked_quantity'],'0')
    def test_state_cannot_exceed_holding(self):
        with self.assertRaises(LedgerError):self.finance('holding_state','bad',account_id='a',lot_id='lot',states=[dict(status='PLEDGED',quantity='101')])
    def test_unknown_contract_does_not_fabricate_liabilities_or_net_assets(self):
        self.finance('pledge_contract','loan',contract_id='contract',principal='300',start_date='2025-02-01',verified=False)
        r=summary(self.db,build_report(self.db,'2025-02-03',scope='all'));self.assertIsNone(r['total_liabilities']);self.assertIsNone(r['net_assets']);self.assertEqual(r['unverified_contracts'],1)
    def test_rates_and_principal_payments_are_date_sensitive(self):
        c=dict(start_date='2025-01-01',principal='3650',interest_basis=365,verified=True,history_complete=True)
        rates=[dict(effective_date='2025-01-01',annual_rate='.1',verified=True),dict(effective_date='2025-01-03',annual_rate='.2',verified=True)]
        payments=[dict(effective_date='2025-01-03',principal='1825')]
        self.assertEqual(accrued(c,rates,payments,'2025-01-05'),Decimal(4))
        self.assertIsNone(accrued(c,[],[],'2025-01-05'))
    def test_receivable_face_and_conservative_value_separate(self):
        self.finance('receivable','claim',claim_id='c',borrower='合成借款人',original_principal='1000',impairment='.2',start_date='2025-01-01',interest_receivable='50',verified=True,history_complete=True,due_date='2025-01-10')
        self.finance('receivable_payment','payment',claim_id='c',principal='100',interest='10',fees='2')
        r=summary(self.db,build_report(self.db,'2025-02-03',scope='all'));c=r['receivables'][0]
        self.assertEqual((c['outstanding'],c['conservative_value'],c['interest_received']),('900','720.0','10'));self.assertEqual(r['receivable_annual_received'],'10');self.assertTrue(c['overdue'])
    def test_receivable_overpayment_rejected(self):
        self.finance('receivable','c',claim_id='c',borrower='Synthetic',original_principal='100',start_date='2025-01-01')
        with self.assertRaises(LedgerError):self.finance('receivable_payment','bad',claim_id='c',principal='101')
    def test_scope_does_not_export_other_owners_finance(self):
        self.finance('receivable','private',scope='bob',claim_id='private',borrower='PRIVATE_CLAIM_SENTINEL',original_principal='100',start_date='2025-01-01')
        result=summary(self.db,build_report(self.db,'2025-02-03',owner='alice'));self.assertNotIn('PRIVATE_CLAIM_SENTINEL',json.dumps(result))
    def test_xirr_and_missing_history(self):
        self.assertAlmostEqual(float(xirr([('2025-01-01',-100),('2026-01-01',110)])),.1)
        self.assertIsNone(xirr([('2025-01-01',-100)]))
    def test_migration_and_isolated_rollback(self):
        for name in reversed(re.findall(r'CREATE TABLE (\w+)',Path('migrations/005_email_finance.sql').read_text())):self.db.execute('DROP TABLE '+name)
        self.db.execute('DELETE FROM schema_migrations WHERE version=5');self.db.execute('PRAGMA user_version=4');self.db.commit()
        before=signature(self.db);saved=self.root/'backup.sqlite3';migrate(self.db,saved)
        self.assertEqual({k:signature(self.db)[k] for k in before},before)
        target=self.root/'restore.sqlite3';rollback(saved,target);r=sqlite3.connect(str(target));self.assertEqual(r.execute('pragma user_version').fetchone()[0],4);self.assertEqual(signature(r),before);r.close()

class GmailTests(unittest.TestCase):
    def test_metadata_filters_before_raw_and_only_get(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);root.chmod(0o700);(root/'token.json').write_text('{}');(root/'token.json').chmod(0o600)
            calls=[]
            class Session:
                def get(self,url,params,timeout):
                    calls.append((url,params))
                    data={'messages':[{'id':'a'},{'id':'b'}]} if url.endswith('/messages') else {'payload':{'headers':[{'name':'From','value':'esun@esunsec.com.tw'},{'name':'Subject','value':'成交回報通知' if url.endswith('/a') else 'irrelevant'}]}}
                    class Response:
                        status_code=200
                        def json(self):return data
                    return Response()
            g=Gmail(root,Session());self.assertEqual(list(g.messages()),['a']);self.assertFalse(any(c[1].get('format')=='raw' for c in calls))
