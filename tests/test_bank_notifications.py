"""Synthetic notification lifecycle and cursor acceptance; no personal fixtures."""
import unittest,json
from unittest.mock import patch
from tests.test_bank_history import HistoryTests
from treasury.bank_history import load,root,write,run
from treasury.bank_reconciliation import project,binding_key
from treasury.bank_history_api import response
from adapters.banks import PLUGINS

class NotificationTests(unittest.TestCase):
    def parse(self,bank,subject,text):
        p=next(p for p in PLUGINS if p.key==bank)
        return p.normalize(p.validate(p.parse(dict(subject=subject,text=text,sent_at=None),{})))
    def test_labelled_lifecycle_all_banks(self):
        for bank in ('taishin','fubon','sinopac','hsbc','line'):
            for subject,event,direction in [('信用卡退款通知','card_refund','in'),('取消授權通知','card_authorization_cancel','none'),('信用卡繳款入帳通知','card_payment','in')]:
                r=self.parse(bank,subject,'交易日期：2030/01/03\n交易金額：TWD 120\n卡號：****9876\n交易編號：event-demo\n原交易編號：original-demo')['rows'][0]
                self.assertEqual((r['event_type'],r['direction'],r['amount']),(event,direction,'120'))
        self.assertEqual(self.parse('hsbc','交易失敗通知','交易日期：2030/01/03\n交易金額：TWD 120')['rows'],[])
    def test_real_template_structures_with_synthetic_values(self):
        r=self.parse('hsbc','匯豐(台灣)海外刷卡消費通知','您的合成卡末四碼9876，於2030/01/03，消費<日圓 JPY>1,234元')['rows'][0]
        self.assertEqual((r['currency'],r['amount']),('JPY','1234'))
        r=self.parse('sinopac','永豐銀行網路消費通知','您的信用卡末四碼 9876 於 2030-01-03 10:20 消費新臺幣120，商店名稱:合成')['rows'][0]
        self.assertEqual(r['amount'],'120')
        r=self.parse('line','帳戶提領交易成功','交易時間 : 2030/01/03 10:20\nLINE Bank 帳戶末五碼 : 98765\n交易金額 : $120')['rows'][0]
        self.assertEqual(r['direction'],'in')
    def test_taishin_pay_and_fx_preserve_both_currencies(self):
        r=self.parse('taishin','台新Pay 交易成功結果通知','支付工具：台新銀行帳戶\n交易時間：2030-01-03 星期四 12:20:00\n交易金額：NT$120\n訂單編號：synthetic')['rows'][0]
        self.assertEqual(r['event_type'],'bank_payment_notification');self.assertIsNone(r['masked_account'])
        rows=self.parse('taishin','台新銀行行動銀行外幣轉帳/換匯交易成功通知','交易時間 2030/01/03 12:20:00\n轉出帳號 ****1111\n轉出金額 新臺幣 300元\n轉入帳號 ****2222\n轉入金額 人民幣 10元\n交易序號 demo')['rows']
        self.assertEqual([(r['currency'],r['direction'],r['amount']) for r in rows],[('TWD','out','300'),('CNY','in','10')])
    def test_payment_templates_keep_missing_account_unknown(self):
        for bank,text in [('hsbc','已收到2030/01/03信用卡繳款，金額<新臺幣TWD >120元'),('sinopac','收到 2030/01/03 【信用卡】新台幣繳款　120 圓整。')]:
            row=self.parse(bank,'信用卡繳款入帳通知',text)['rows'][0]
            self.assertEqual(row['amount'],'120');self.assertIsNone(row['masked_account']);self.assertEqual(row['event_type'],'card_payment')
    def test_no_boilerplate_refund_or_unknown_currency_guess(self):
        r=self.parse('fubon','即時消費通知 - 台北富邦銀行','消費日期：2030/01/03\n授權金額：NT$ 120\n卡號末四碼：9876\n提醒刷退繳款未計入')['rows'][0]
        self.assertEqual(r['event_type'],'card_authorization')
        self.assertEqual(self.parse('hsbc','網路刷卡消費通知','交易日期：2030/01/03\n交易金額：120\n卡號：9876')['rows'],[])

class ProjectionTests(unittest.TestCase):
    def setUp(self):self.i=dict(sources={},reviews={},bindings={})
    def source(self,sid,stage='realtime',kind='bank_notification',ref='tx',amount='30',direction='out',account='a',verified=False,date='2030-01-03',**kw):
        row=dict(candidate_id=sid,date=date,amount=amount,currency='TWD',direction=direction,event_type=kind,reference=ref,masked_account='****9999',**kw)
        s=dict(bank='demo',kind='statement' if stage=='monthly' else 'notification',stage=stage,rows=[row],balances=[],content_hash=sid,parsed_at='2030-01-05',original_subject='synthetic')
        self.i['sources'][sid]=s
        self.i['bindings'][binding_key(sid,'****9999')]=dict(account_id=account,owner_id='self',content_hash=sid)
        if verified:self.i['reviews'][sid]=dict(decision='reviewed',content_hash=sid)
        return s
    def test_three_stages_one_event_and_baseline_cutoff(self):
        self.source('instant');self.source('daily','daily',verified=True);s=self.source('monthly','monthly',verified=True)
        s['balances']=[dict(masked_account='****9999',currency='TWD',date='2030-01-03',closing='100')]
        self.source('next',ref='new',date='2030-01-04',amount='10')
        p=project(self.i);self.assertEqual(len(p['events']),2);a=p['accounts'][0]
        self.assertEqual(a['confirmed_balance'],'100');self.assertEqual(a['estimated_balance'],'90');self.assertEqual(p['events'][0]['status'],'confirmed')
    def test_same_reference_opposite_direction_is_conflict(self):
        self.source('out');self.source('in',direction='in')
        self.assertEqual(project(self.i)['events'][0]['status'],'conflict')
    def test_same_amount_distinct_refs_not_merged(self):
        self.source('a',ref='one');self.source('b',ref='two')
        self.assertEqual(len(project(self.i)['events']),2)
    def test_authorization_cancel_no_cash_then_refund_separate(self):
        self.source('auth',kind='card_authorization');self.source('cancel',kind='card_authorization_cancel',ref='cancel',related_reference='tx',direction='none')
        e=project(self.i)['events'];self.assertEqual(len(e),1);self.assertEqual(e[0]['status'],'cancelled');self.assertIsNone(e[0]['cash_delta'])
        self.source('charge',kind='card_charge');self.assertEqual(project(self.i)['events'][0]['status'],'conflict')
        self.source('refund',kind='card_refund',ref='refund',related_reference='tx',direction='in')
        self.assertEqual(len(project(self.i)['events']),2)
    def test_payment_and_own_transfer_do_not_create_income(self):
        self.source('out',ref='out',transfer_reference='transfer',account='a');self.source('in',ref='in',transfer_reference='transfer',account='b',direction='in')
        e=project(self.i)['events'];self.assertEqual({r['income_expense'] for r in e},{'0'})
        self.source('card',kind='card_payment',direction='in');e=next(r for r in project(self.i)['events'] if r['event_type']=='card_payment');self.assertIsNone(e['cash_delta']);self.assertEqual(e['liability_delta'],'-30')
    def test_conflict_and_stale_review_never_confirm_balance(self):
        s=self.source('m','monthly',verified=True);s['balances']=[dict(masked_account='****9999',currency='TWD',date='2030-01-03',closing='100')]
        s['content_hash']='changed';p=project(self.i);self.assertEqual(p['accounts'],[]);self.assertEqual(p['unmapped_count'],1)

class IncrementalTests(unittest.TestCase):
    setUp=HistoryTests.setUp;tearDown=HistoryTests.tearDown;mail=HistoryTests.mail;post=HistoryTests.post;r=HistoryTests.r
    def test_cursor_poll_and_interval(self):
        raw=self.mail().as_bytes();calls=[]
        class Client:
            def get(self,path,args=None):
                calls.append((path,args))
                if path=='profile':return dict(historyId='11',emailAddress='synthetic@example.test')
                if path=='history':return dict(historyId='12',history=[dict(messagesAdded=[dict(message=dict(id='a'))])])
                return dict(id='a',payload=dict(headers=[dict(name='Subject',value='玉山銀行帳務通知')]))
            def raw(self,mid,max_bytes):return raw
        i=load(self.paths);i['gmail_cursor']='10';write(root(self.paths)/'index.json',i)
        with patch('treasury.bank_history.time.sleep'):
            r=run(self.paths,'poll',client=Client());self.assertEqual(r['messages'],1)
            skipped=run(self.paths,'poll',client=Client());self.assertTrue(skipped['skipped'])
        self.assertEqual(load(self.paths)['gmail_cursor'],'12');self.assertTrue(any(c[0]=='history' for c in calls));self.assertFalse(any(c[0]=='messages' for c in calls))
    def test_read_failure_keeps_cursor(self):
        class Client:
            def get(self,path,args=None):
                if path=='profile':return dict(historyId='11')
                if path=='history':return dict(historyId='12',history=[dict(messagesAdded=[dict(message=dict(id='a'))])])
                raise RuntimeError('synthetic failure')
        i=load(self.paths);i['gmail_cursor']='10';write(root(self.paths)/'index.json',i)
        with patch('treasury.bank_history.time.sleep'):r=run(self.paths,'poll',client=Client())
        self.assertEqual(r['last_run']['status'],'partial');self.assertEqual(load(self.paths)['gmail_cursor'],'10')
    def test_expired_cursor_full_rescan_and_mailbox_guard(self):
        from adapters.email.base import EmailError
        class Client:
            def get(self,path,args=None):
                if path=='profile':return dict(historyId='20',emailAddress='synthetic@example.test')
                if path=='history':raise EmailError('gmail_history_expired')
                if path=='messages':return dict(messages=[])
                raise AssertionError(path)
        i=load(self.paths);i['gmail_cursor']='old';write(root(self.paths)/'index.json',i)
        run(self.paths,'poll',client=Client());self.assertEqual(load(self.paths)['gmail_cursor'],'20')
        write(self.paths.config/'bank-sync.json',dict(expected_mailbox='other@example.test'))
        with self.assertRaisesRegex(Exception,'mailbox_mismatch'):run(self.paths,'scan',client=Client())
    def test_binding_checks_owner_product_and_version(self):
        from treasury.bank_history import ingest,reconcile_candidates
        key=self.paths.config/'editor.key';key.write_text('x'*40);key.chmod(0o600)
        i=load(self.paths);ingest(self.paths,i,'a',self.mail().as_bytes());reconcile_candidates(i);write(root(self.paths)/'index.json',i)
        source=next(iter(i['sources'].values()));body=dict(action='bind',source_id=source['source_id'],content_hash=source['content_hash'],owner_id='self',account_id='bank')
        self.assertEqual(response(self.paths,'all','POST','Bearer '+'x'*40,json.dumps(body).encode())[0],200)
        body['owner_id']='other';self.assertEqual(response(self.paths,'all','POST','Bearer '+'x'*40,json.dumps(body).encode())[0],400)
        body['content_hash']='stale';self.assertEqual(response(self.paths,'all','POST','Bearer '+'x'*40,json.dumps(body).encode())[0],409)
    def test_settings_auth_and_limits(self):
        k=self.paths.config/'editor.key';k.write_text('x'*40);k.chmod(0o600)
        for interval,status in [(60,200),(300,200),(0,400),(True,400),(86401,400)]:
            self.assertEqual(response(self.paths,'all','POST','Bearer '+'x'*40,json.dumps(dict(action='sync_settings',interval_seconds=interval)).encode())[0],status)
        self.assertEqual(response(self.paths,'all','POST',None,b'{}')[0],401)

del HistoryTests
