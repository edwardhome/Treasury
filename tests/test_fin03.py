"""FIN-03 offline tests; invented amounts, identifiers and email bodies only."""
import unittest,json,hashlib
from email.message import EmailMessage
from pathlib import Path
import test_fin01 as fixture
from treasury.bank import normalize,plan,reconcile,coverage
from treasury.fin_core import facts
from treasury.sync_core import LedgerError
from adapters.finance.esun_bank import parse,SUBJECT
from adapters.finance.bank import read

class BankTests(unittest.TestCase):
    setUp=fixture.FINTests.setUp;tearDown=fixture.FINTests.tearDown
    post=fixture.FINTests.post;r=fixture.FINTests.r;view=fixture.FINTests.view;snap=fixture.FINTests.snap
    def source(self,key='first',rows=None,**kw):
        s=dict(source_id=key,sha256=hashlib.sha256(key.encode()).hexdigest(),parser_version='synthetic-v1',source_type='notification',institution='合成銀行',product='存款',received_at='2030-02-03',period=None,rows=rows if rows is not None else [dict(date='2030-01-05',direction='in',currency='TWD',amount='4200',summary='不限用途')],trusted=False,blocked=False,warnings=[],opening=None,closing=None,complete=False)
        s.update(kw);return normalize(s,'self','bank')
    def approve(self,s,resolutions=None):
        p=plan(self.db,s,True,resolutions);self.assertEqual(p['pending'],0);self.post(*p['records']);return p
    def test_B01_alternative_footer_and_count(self):
        m=EmailMessage();m['Subject']=SUBJECT;m['From']='notice@example.test';m.set_content('薪資說明，不是交易')
        rows='<tr><th>類別</th><th>通知訊息</th></tr><tr><td>帳務</td><td>2030/01/05 帳號 ***0123 轉入新臺幣 4,200 元 不限用途</td></tr><tr><td>帳務</td><td>2030/01/06 帳號 ***0123 轉出新臺幣 1,800 元</td></tr>'
        m.add_alternative('<table>'+rows+'</table><p>共2筆。服務包含薪資通知。</p>',subtype='html')
        s=parse(m.as_bytes(),{});self.assertEqual(len(s['rows']),2);self.assertFalse(s['blocked']);self.assertEqual(s['rows'][0]['summary'],'不限用途');self.assertFalse(s['trusted'])
        n=EmailMessage();n['Subject']=SUBJECT;n.set_content('類別|通知訊息\n帳務|2030/01/05 ***0123 轉入 TWD 4,200 元\n共2筆')
        self.assertTrue(parse(n.as_bytes(),{})['blocked'])
    def test_B01_nested_forward_remains_unverified(self):
        inner=EmailMessage();inner['Subject']=SUBJECT;inner['From']='notice@example.test';inner.set_content('類別|通知訊息\n帳務|2030/01/05 ***1234 轉入 TWD 300 元\n共1筆')
        outer=EmailMessage();outer['From']='forward@example.test';outer['Subject']='Fwd';outer.set_type('multipart/mixed');part=EmailMessage();part.set_type('message/rfc822');part.set_payload([inner]);outer.attach(part)
        s=parse(outer.as_bytes(),{'gmail':True,'senders':['notice@example.test'],'forwarders':['forward@example.test']});self.assertEqual(len(s['rows']),1);self.assertFalse(s['trusted'])
    def test_B02_replay_forward_statement_manual_one_cash(self):
        self.post(self.snap('21000'))
        for key in ['manual','statement','forward','original','original']:
            self.approve(self.source(key))
        f=facts(self.db,'self');self.assertEqual(sum(r['kind']=='bank_cash' for r in f),1);self.assertEqual(sum(r['kind']=='bank_observation' for r in f),4)
        self.assertEqual(self.view()['deposits'][0]['balance'],'25200');self.assertNotIn('TWD:salary_income',self.view()['journal_balances'])
    def test_B03_legitimate_same_amount_and_account_identity(self):
        source=self.source();source['rows']=[source['rows'][0],dict(source['rows'][0],row_no=2)];source=normalize(source,'self','bank')
        p=plan(self.db,source,True);self.assertEqual(p['pending'],2)
        choices={r['row_key']:{'distinct_id':str(i)} for i,r in enumerate(source['rows'])};self.approve(source,choices)
        self.assertEqual(plan(self.db,self.source('later'),True)['pending'],1)
        self.post(self.r('account',account_id='another',alias='同尾碼不同戶',ownership='self'))
        other=normalize(self.source('another-bank'),'self','another');self.approve(other)
        self.assertEqual(sum(r['kind']=='bank_cash' for r in facts(self.db)),3)
    def test_B04_current_loan_and_historical_cash_independent(self):
        self.post(self.r('debt_contract',debt_id='one',method='unknown'),self.r('debt_balance',debt_id='one',principal='105000',verified=True),self.snap('9000',date='2030-01-10'))
        self.approve(self.source())
        self.assertEqual(self.view()['debt_totals']['TWD']['principal_known'],'105000');self.assertEqual(self.view()['deposits'][0]['balance'],'9000')
        self.assertEqual(self.db.execute('SELECT count(*) FROM asset_events').fetchone()[0],0)
    def test_B05_partial_months_and_unsupported(self):
        self.approve(self.source())
        v=coverage(self.db,'self','2030-03-31');a=next(a for a in v['accounts'] if a['sources']);self.assertEqual(a['missing_months'],['2030-02','2030-03']);self.assertIsNone(a['balance']);self.assertEqual(a['fields']['balance'],'待補')
        p=self.root/'encrypted.pdf';p.write_bytes(b'%PDF encrypted synthetic');s=read(p,{});self.assertTrue(s['blocked']);self.assertEqual(s['rows'],[])
        self.assertEqual(coverage(self.db,'other','2030-03-31')['accounts'],[])
    def test_B06_reconciliation_and_balance_only(self):
        rows=self.source()['rows']+[dict(date='2030-01-06',direction='out',amount='1800',currency='TWD',summary='提款')]
        s=self.source(rows=rows,opening='21000',closing='23400',complete=True,source_type='statement');self.assertEqual(reconcile(s)['difference'],'0')
        s['closing']='23364';self.assertEqual(reconcile(s)['difference'],'36');self.assertEqual(plan(self.db,s,True)['pending'],2)
        s=self.source(rows=[],closing='23400',complete=False,period='2030-01');self.assertEqual(reconcile(s)['status'],'待補');self.assertEqual(plan(self.db,s,True)['records'][0]['kind'],'bank_source')
    def test_B07_internal_card_salary_no_duplicate_expenses(self):
        self.post(self.r('account',account_id='second',ownership='self'))
        out=self.source('move-out',rows=[dict(date='2030-01-05',direction='out',amount='300',currency='TWD',summary='本人互轉')]);inn=normalize(self.source('move-in',rows=[dict(date='2030-01-05',direction='in',amount='300',currency='TWD',summary='本人互轉')]),'self','second')
        for s in [out,inn]:self.approve(s,{s['rows'][0]['row_key']:{'classification':'internal_transfer','transfer_id':'own-transfer'}})
        self.post(self.r('card_charge',card_id='card',amount='200'))
        s=self.source('card-pay',rows=[dict(date='2030-01-06',direction='out',amount='200',currency='TWD',summary='繳卡費')]);self.approve(s,{s['rows'][0]['row_key']:{'classification':'card_payment','card_id':'card'}})
        s=self.source('payroll',rows=[dict(date='2030-01-06',direction='in',amount='700',currency='TWD',summary='薪資')]);choice={s['rows'][0]['row_key']:{'classification':'salary'}};self.approve(s,choice);self.approve(s,choice)
        b=self.view()['journal_balances'];self.assertEqual(b.get('TWD:expense:purchase'),'200');self.assertEqual(b.get('TWD:salary_income'),'-700');self.assertEqual(b.get('TWD:transfer:own-transfer','0'),'0');self.assertEqual(b.get('TWD:card:card','0'),'0')
    def test_missing_mapping_and_unreviewed_cannot_post(self):
        s=normalize(self.source(),'self',None);self.assertEqual(plan(self.db,s,True)['pending'],1)
        self.assertEqual(plan(self.db,self.source())['pending'],1)
    def test_manual_existing_flow_link(self):
        event=self.r('bank_in',account_id='bank',amount='4200',date='2030-01-05',bank_id='manual-bank-id');self.post(event)
        s=self.source();self.approve(s,{s['rows'][0]['row_key']:{'link_event_id':event['event_id']}})
        self.assertEqual(sum(r['kind']=='bank_cash' for r in facts(self.db)),0)
        with self.assertRaisesRegex(LedgerError,'mismatch'):
            s=self.source('conflict',rows=[dict(date='2030-01-05',direction='in',amount='4201',currency='TWD',summary='不限用途')]);plan(self.db,s,True,{s['rows'][0]['row_key']:{'link_event_id':event['event_id']}})
    def test_summary_snapshot_conflict_and_scope_preview(self):
        s=self.source(rows=[],period='2030-01',source_type='statement',closing='23400');self.approve(s)
        self.assertEqual(self.view()['deposits'][0]['balance'],'23400')
        s=self.source('conflicting',rows=[],period='2030-01',source_type='statement',closing='23300');self.assertEqual(plan(self.db,s,True)['pending'],1)
        p=plan(self.db,self.source('private'))
        self.assertEqual(coverage(self.db,'other','2030-02-01',[p])['accounts'],[])
        self.assertNotIn('不限用途',json.dumps(coverage(self.db,'other','2030-02-01',[p]),ensure_ascii=False))
    def test_B07_investment_link_does_not_reacquire(self):
        from treasury.model import apply_batch
        apply_batch(self.db,[dict(entity='instrument',instrument_id='demo-fund',name='合成基金',asset_class='fund',currency='TWD',unit='unit')],True)
        # Existing asset ledger event, independent from its bank settlement.
        event=dict(entity='event',kind='acquire',event_id='trade-demo',effective_date='2030-01-03',account_id='bank',instrument_id='demo-fund',lot_id='demo-lot',owner_id='self',quantity='10',amount='600',currency='TWD',fee='0',tax='0')
        apply_batch(self.db,[dict(entity='lot',lot_id='demo-lot',instrument_id='demo-fund',original_quantity='10',original_cost='600'),event],True)
        s=self.source('settlement',rows=[dict(date='2030-01-05',direction='out',amount='600',currency='TWD',summary='交割')]);choice={s['rows'][0]['row_key']:{'classification':'investment_settlement','related_event_id':'trade-demo'}}
        self.approve(s,choice);self.approve(s,choice)
        self.assertEqual(self.db.execute('SELECT count(*) FROM asset_events').fetchone()[0],1)
        self.assertNotIn('TWD:expense:purchase',self.view()['journal_balances'])
    def test_cli_preview_stage_approve_archives_and_no_preview_post(self):
        from types import SimpleNamespace
        from treasury.bank_cli import dispatch
        from treasury.fin_core import approve
        file=self.root/'statement.json';file.write_text(json.dumps({'source_type':'manual','rows':[dict(date='2030-01-05',direction='in',amount='300',currency='TWD',summary='合成入款')]}))
        args=SimpleNamespace(action='preview',owner='self',account='bank',file=file,institution='合成銀行',sender=[],source_id=None,resolutions=None,reviewed=False)
        n=self.db.execute('SELECT count(*) FROM fin_events').fetchone()[0]
        p=dispatch(args,self.paths);self.assertFalse(p['posted']);self.assertEqual(self.db.execute('SELECT count(*) FROM fin_events').fetchone()[0],n)
        args.action='stage';args.file=Path(p['preview']);args.reviewed=True
        stage=dispatch(args,self.paths);self.assertEqual(self.db.execute('SELECT count(*) FROM fin_events').fetchone()[0],n)
        approve(self.db,stage['batch_id'],stage['content_hash'])
        self.assertEqual(self.db.execute('SELECT count(*) FROM documents').fetchone()[0],2)
        self.assertTrue(list(self.paths.documents.glob('finance/*.json')))
    def test_explicit_distinct_transaction_not_silently_merged(self):
        self.approve(self.source())
        s=self.source('genuinely-another');self.approve(s,{s['rows'][0]['row_key']:{'distinct_id':'distinct-confirmed'}})
        self.assertEqual(sum(r['kind']=='bank_cash' for r in facts(self.db)),2)
    def test_statement_conflict_preserves_original(self):
        self.approve(self.source())
        s=self.source('different',rows=[dict(date='2030-01-05',direction='in',amount='4201',currency='TWD',summary='不限用途')]);p=plan(self.db,s,True)
        self.assertEqual(p['pending'],1);self.assertIn('衝突',p['decisions'][0]['reason'])
        self.assertEqual([r['amount'] for r in facts(self.db) if r['kind']=='bank_cash'],['4200'])
    def test_web_bank_scope_and_no_writes(self):
        from treasury.web import ReportViewer
        from treasury.bank_cli import save
        save(self.paths,plan(self.db,self.source()))
        count=self.db.execute('SELECT count(*) FROM fin_events').fetchone()[0]
        code,_,body=ReportViewer(self.paths,owner='other').read_model('/v1/banks')
        self.assertEqual(code,200);self.assertNotIn('不限用途',body.decode());self.assertEqual(json.loads(body)['accounts'],[])
        self.assertEqual(ReportViewer(self.paths,owner='self').read_model('/v1/banks?owner=other')[0],400)
        self.assertEqual(self.db.execute('SELECT count(*) FROM fin_events').fetchone()[0],count)
    def test_credit_card_and_trust_not_bank_deposits(self):
        s=normalize(self.source(product='信用卡'),'self','bank');self.assertTrue(s['blocked']);self.assertEqual(plan(self.db,s,True)['pending'],1)
        self.post(self.r('account',account_id='trust-only',account_type='trust',ownership='self'))
        with self.assertRaisesRegex(LedgerError,'deposit_account'):
            plan(self.db,normalize(self.source(),'self','trust-only'),True)
    def test_foreign_currency_and_bad_grouping_not_assumed_twd(self):
        from adapters.finance.esun_bank import extract
        self.assertIsNone(extract('2030/01/05 轉入 USD 金額 300 元'))
        self.assertIsNone(extract('2030/01/05 轉入 TWD 1,2 元'))
    def test_actual_layout_synthetic_values_and_multi_account(self):
        m=EmailMessage();m['Subject']=SUBJECT;m['From']='service@example.test'
        m.set_content('此為合成雙格式')
        m.add_alternative('<p>謹通知 您有 2 筆帳務通知</p><table><tr><th>類別</th><th>通知訊息</th><th>帳號</th><th>日期</th><th>幣別/金額</th><th>備註</th></tr><tr><td>帳務異動</td><td>帳務異動-轉入</td><td>111***001</td><td>2030/01/05</td><td>交易金額：NTD 4,200</td><td>不限用途</td></tr><tr><td>帳務異動</td><td>帳務異動-轉入</td><td>222***001</td><td>2030/01/05</td><td>交易金額：NTD 4,200</td><td>不限用途</td></tr></table><p>轉入包含薪資轉帳</p>',subtype='html')
        s=parse(m.as_bytes(),{});self.assertEqual(len(s['rows']),2);self.assertFalse(s['blocked']);self.assertEqual(s['rows'][0]['summary'],'不限用途')
        s=normalize(s,'self','bank');self.assertEqual(plan(self.db,s,True)['pending'],2)
        p=plan(self.db,normalize(s,'self',None));v=coverage(self.db,'self','2030-02-01',[p]);self.assertEqual(len([a for a in v['accounts'] if a['sources']]),2)
        from treasury.bank_cli import select_mask
        selected=normalize(select_mask(s,'222***001'),'self','bank');self.assertEqual(selected['rows'][0]['row_no'],2);self.approve(selected)
    def test_gmail_verified_bank_organizational_domain(self):
        m=EmailMessage();m['Subject']=SUBJECT;m['From']='Service@info.esunbank.com';m['Authentication-Results']='mx.google.com; dmarc=pass header.from=esunbank.com';m.set_content('2030/01/05 ***0123 轉入 NTD 300 元\n共1筆')
        self.assertTrue(parse(m.as_bytes(),{'gmail':True,'senders':['service@info.esunbank.com']})['trusted'])
        self.assertFalse(parse(m.as_bytes(),{'gmail':False,'senders':['service@info.esunbank.com']})['trusted'])
