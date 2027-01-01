"""Synthetic FIN-05 evidence tests. No real bank data or external connections."""
import json,unittest
from email.message import EmailMessage
from unittest.mock import patch
from tests.test_fin01 import FINTests
from treasury.bank_history import ingest,load,write,root,reconcile_candidates,summary,run
from treasury.bank_history_api import response
from adapters.banks.mime import unpack
from adapters.email.base import EmailError
from treasury.forecast_inputs import normalize

class HistoryTests(unittest.TestCase):
    setUp=FINTests.setUp;tearDown=FINTests.tearDown;r=FINTests.r;post=FINTests.post
    def mail(self,mid='source@example.test',body=None):
        m=EmailMessage();m['From']='service@info.esunbank.com';m['Subject']='玉山網路銀行每日帳務訊息通知';m['Date']='Tue, 01 Jan 2030 10:00:00 +0800';m['Message-ID']='<'+mid+'>'
        m.set_content(body or '2030/01/01 轉入新臺幣 120 元 帳號 **1234\n2030/01/01 轉入新臺幣 120 元 帳號 **1234');return m
    def save(self,index):write(root(self.paths)/'index.json',index)
    def test_forward_attachment_replay_and_ledger_unchanged(self):
        before=self.db.total_changes;index=load(self.paths);m=self.mail();outer=EmailMessage();outer['Subject']='轉寄歷史 .eml';outer['From']='forward@example.test';outer.set_content('歷史通知');outer.add_attachment(m.as_bytes(),maintype='application',subtype='octet-stream',filename='original.eml')
        ingest(self.paths,index,'g1',outer.as_bytes());ingest(self.paths,index,'g2',m.as_bytes());reconcile_candidates(index);self.save(index)
        self.assertEqual(len(index['sources']),1);source=next(iter(index['sources'].values()));self.assertEqual(len(source['rows']),2)
        self.assertEqual(len(source['gmail_ids']),2);self.assertEqual(self.db.total_changes,before)
        s=summary(self.paths,2030);b=next(b for b in s['banks'] if b['bank']=='esun');self.assertEqual(b['rows'],2);self.assertEqual(b['duplicate_rows'],0);self.assertEqual(b['duplicate_messages'],1)
        self.assertEqual({r['match_status'] for r in source['rows']},{'possible_overlap'})
        self.assertIsNone(b['confirmed_balance']);self.assertEqual(b['months'],['2030-01'])
    def test_big5_nested_mime_and_scripts(self):
        m=self.mail();m.set_content('2030/01/01 轉出新臺幣 20 元',charset='big5');outer=EmailMessage();outer.set_content('轉寄');outer.add_attachment(m)
        ms,ats=unpack(outer.as_bytes());self.assertIn('轉出',ms[-1]['text'])
        h=EmailMessage();h['Subject']='玉山銀行交易通知';h.set_content('<script>SECRET</script><p>通知</p><img src="https://example.test/a">',subtype='html');self.assertNotIn('SECRET',unpack(h.as_bytes())[0][0]['text'])
    def test_conflicting_original_retains_both(self):
        i=load(self.paths);ingest(self.paths,i,'a',self.mail().as_bytes());ingest(self.paths,i,'b',self.mail(body='2030/01/01 轉入新臺幣 999 元').as_bytes())
        self.assertEqual(len(i['sources']),2);self.assertTrue(any(s['status']=='conflict' for s in i['sources'].values()))
    def test_malformed_address_header_preserves_financial_source(self):
        raw=b'From: Broken <notice@example.test>, <>\r\nSubject: =?utf-8?b?5Y+w5YyX5a+M6YKm6YqA6KGM5bC96LOs5Zau?=\r\nMessage-ID: <malformed@example.test>\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nstatement'
        messages,_=unpack(raw);self.assertTrue(messages);self.assertIn('台北富邦',messages[0]['subject'])

    def test_limits_and_excluded_not_archived(self):
        m=self.mail();m.replace_header('Subject','玉山銀行OTP驗證碼');i=load(self.paths);ingest(self.paths,i,'a',m.as_bytes());self.assertEqual(i['messages'],{});self.assertFalse(list(root(self.paths).glob('*.eml')))
        m=self.mail()
        for _ in range(12):
            o=EmailMessage();o.add_attachment(m);m=o
        with self.assertRaises(EmailError):unpack(m.as_bytes())
    def test_strong_id_and_weak_id_are_different(self):
        def source(ref,amt='50'):return dict(bank='demo',rows=[dict(reference=ref,account_id='verified-demo-account',account_verified=True,masked_account='**1',date='2030-01-01',direction='out',currency='TWD',amount=amt)])
        i=dict(sources={'a':source('x'),'b':source('x'),'c':source('y'),'d':source(None)})
        reconcile_candidates(i);self.assertEqual(i['sources']['b']['rows'][0]['match_status'],'duplicate_evidence');self.assertIsNone(i['sources']['c']['rows'][0]['duplicate_of']);self.assertIsNone(i['sources']['d']['rows'][0]['duplicate_of'])
        i['sources']['b']['rows'][0]['amount']='51';reconcile_candidates(i);self.assertEqual(i['sources']['a']['rows'][0]['match_status'],'conflict')
    def test_missing_plugin_and_failure_isolation(self):
        m=self.mail();m.replace_header('From','notice@dbs.com');m.replace_header('Subject','DBS 電子帳單');m.set_content('未知版型 https://example.test/bank');i=load(self.paths);ingest(self.paths,i,'a',m.as_bytes());ingest(self.paths,i,'b',self.mail().as_bytes());self.save(i)
        self.assertEqual(len(i['sources']),2);self.assertTrue(next(s for s in i['sources'].values() if s['bank']=='dbs')['link_only']);self.assertTrue(list(root(self.paths).glob('*.eml')))
    def test_authenticated_review_is_not_posting(self):
        key=self.paths.config/'editor.key';key.write_text('x'*40);key.chmod(0o600)
        i=load(self.paths);ingest(self.paths,i,'a',self.mail().as_bytes());reconcile_candidates(i);self.save(i)
        self.assertEqual(response(self.paths,'all','GET',None)[0],401);self.assertEqual(response(self.paths,'other','GET','Bearer '+'x'*40)[0],403)
        code,data=response(self.paths,'all','GET','Bearer '+'x'*40);self.assertEqual(code,200);self.assertNotIn('original_message_id',json.dumps(data));s=next(iter(i['sources'].values()));before=self.db.total_changes
        body=dict(action='review',source_id=s['source_id'],content_hash=s['content_hash'],decision='reviewed',note='合成核對')
        self.assertEqual(response(self.paths,'all','POST','Bearer '+'x'*40,json.dumps(body).encode())[0],200);self.assertEqual(before,self.db.total_changes)
        preview=dict(action='preview',source_id=s['source_id'],content_hash=s['content_hash'],owner_id='self',account_id='bank')
        code,data=response(self.paths,'all','POST','Bearer '+'x'*40,json.dumps(preview).encode());self.assertEqual(code,200);self.assertEqual(data['ledger_writes'],0);self.assertEqual(before,self.db.total_changes)
        body['content_hash']='bad';self.assertEqual(response(self.paths,'all','POST','Bearer '+'x'*40,json.dumps(body).encode())[0],409)
    def test_scan_twice_and_reparse(self):
        raw=self.mail().as_bytes()
        class Client:
            def raw(self,mid,max_bytes):return raw
        meta=[dict(id='a',payload=dict(headers=[dict(name='Subject',value='玉山銀行帳務通知')]))]
        with patch('treasury.bank_history.time.sleep'):
            a=run(self.paths,client=Client(),metadata=meta);b=run(self.paths,client=Client(),metadata=meta)
        self.assertEqual(a['originals'],b['originals']);self.assertEqual(b['last_run']['new_sources'],0)
        c=run(self.paths,'reparse','esun');self.assertEqual(c['rows'],a['rows'])
    def test_verified_notification_shapes_are_candidates_only(self):
        from adapters.banks import PLUGINS
        samples={
            'taishin':('非約定轉帳結果通知','轉帳結果：交易成功\n轉出時間：2030/01/03\n轉帳金額：120\n轉出帳號：111***1234'),
            'fubon':('即時消費通知 - 台北富邦銀行','消費日期：119 年 01 月 03 日\n授權金額：NT$ 120 元\n消費卡號末四碼：1234 - VISA'),
            'line':('帳戶儲值交易成功','交易時間 : 2030/01/03 10:20\n交易金額 : $120\nLINE Bank 扣款帳號 : 12345')}
        for p in PLUGINS:
            if p.key not in samples:continue
            subject,text=samples[p.key];r=p.normalize(p.validate(p.parse(dict(subject=subject,text=text,sent_at=None),{})))
            self.assertEqual(r['rows'][0]['amount'],'120');self.assertEqual(r['rows'][0]['date'],'2030-01-03');self.assertEqual(r['rows'][0]['classification'],'unclassified')
        p=next(p for p in PLUGINS if p.key=='fubon');subject,text=samples['fubon'];self.assertEqual(p.parse(dict(subject=subject,text=text.replace('NT$','USD'),sent_at=None),{})['rows'][0]['currency'],'USD')

    def test_forecast_missing_amount_remains_unknown(self):
        r=normalize(dict(input_id='s',owner_id='self',scenario_id='base',source_id='manual',kind='salary',status='missing',currency='TWD',date='2030-01-01',amount=None,repeat='monthly',direction='in'))
        self.assertIsNone(r['amount']);self.assertEqual(r['version'],1)

del FINTests
