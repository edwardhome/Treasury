import unittest,copy
from email.message import EmailMessage
from adapters.email.cards import parse,VERSION
from treasury.card_mail import merge,posting,reconcile
from tests.test_fin01 import FINTests

SENDER='cards@synthetic.invalid'
def mail(kind='消費入帳通知',ref='txn-a',amount='120',mid='message-a'):
    m=EmailMessage();m['From']=SENDER;m['Subject']='信用卡 '+kind;m['Message-ID']='<'+mid+'>';m['Authentication-Results']='mx.google.com; dmarc=pass header.from=synthetic.invalid'
    m.set_content('卡號末四碼：1234\n幣別：TWD\n交易序號：'+ref+'\n入帳日期：2030-01-02\n交易金額：'+amount+'\n商店：合成商店\n本期應繳總額：'+amount+'\n帳單期間：2030-01\n繳款金額：'+amount)
    return m.as_bytes()
def parsed(**kw):return parse(mail(**kw),[SENDER],gmail=True,verified_templates=[VERSION])
class CardMailTests(unittest.TestCase):
    setUp=FINTests.setUp
    tearDown=FINTests.tearDown
    post=FINTests.post
    r=FINTests.r
    def cfg(self):return dict(auto_post=True,card_map={SENDER+':1234':dict(owner_id='self',card_id='synthetic-card',verified=True,cutover='2030-01-01')})
    def test_five_replays_and_authorization_settlement_single_charge(self):
        state={'messages':{},'records':{}};auth=parsed(kind='消費授權通知');merge(state,'first',auth)
        final=parsed(mid='settlement');self.assertEqual(merge(state,'second',final),'settled_revision')
        for n in range(5):merge(state,'replay'+str(n),final);posting(self.db,state['records'][final['transaction_key']],self.cfg())
        self.assertEqual(self.db.execute("SELECT count(*) FROM fin_events WHERE kind='card_charge'").fetchone()[0],1)
        self.assertEqual(posting(self.db,final,self.cfg()),'already_posted')
    def test_same_amount_distinct_ref_not_dropped(self):
        state={'messages':{},'records':{}}
        for ref in ('one','two'):
            r=parsed(ref=ref,mid=ref);merge(state,ref,r);posting(self.db,r,self.cfg())
        self.assertEqual(len(state['records']),2)
    def test_bill_and_payment_never_add_expense_or_cash(self):
        for kind in ('電子帳單','繳款通知','消費授權通知'):
            r=parsed(kind=kind);self.assertEqual(posting(self.db,r,self.cfg()),'evidence_only')
        self.assertEqual(self.db.execute("SELECT count(*) FROM fin_events WHERE kind IN ('card_charge','card_payment')").fetchone()[0],0)
        self.assertIsNone(reconcile(self.db,parsed(kind='電子帳單'),self.cfg())['ledger_balance'])
    def test_changed_original_and_missing_mapping_stay_review(self):
        s={'messages':{},'records':{}};a=parsed();merge(s,'a',a);merge(s,'b',parsed(amount='130'));self.assertEqual(posting(self.db,s['records'][a['transaction_key']],self.cfg()),'review')
        self.assertEqual(posting(self.db,parsed(),{}),'mapping_required')
    def test_unverified_template_never_posts(self):
        r=parse(mail(),[SENDER],gmail=True);self.assertFalse(r['trusted']);self.assertEqual(posting(self.db,r,self.cfg()),'review')
    def test_cutover_and_preview_preserve_existing_balances(self):
        r=parsed();cfg=self.cfg();cfg['card_map'][SENDER+':1234']['cutover']='2030-01-02';self.assertEqual(posting(self.db,r,cfg),'opening_covered')
        cfg=self.cfg();cfg['auto_post']=False;self.assertEqual(posting(self.db,r,cfg),'ready_for_review')

    def test_invalid_amount_and_date_stay_review(self):
        for amount in ('1,,20','12,34','1,234,56','-120'):
            r=parsed(amount=amount);self.assertIsNone(r['amount']);self.assertEqual(posting(self.db,r,self.cfg()),'review')
        r=parse(mail().replace(b'2030-01-02',b'2030-02-30'),[SENDER],gmail=True,verified_templates=[VERSION]);self.assertEqual(posting(self.db,r,self.cfg()),'review')
    def test_unknown_sender_never_downloads_body(self):
        import json
        from treasury.card_mail import poll
        cfg=self.paths.config/'card-email.json';cfg.write_text(json.dumps(dict(senders=[],forwarders=[])));cfg.chmod(0o600)
        class GmailStub:
            def get(self,path,query):
                if path=='messages':return {'messages':[{'id':'synthetic-message'}]}
                return {'payload':{'headers':[{'name':'Subject','value':'信用卡帳單'},{'name':'From','value':'unknown@synthetic.invalid'}]}}
            def raw(self,mid):raise AssertionError('unrelated body downloaded')
        status=poll(self.paths,GmailStub());self.assertEqual(status['candidates'],1);self.assertEqual(status['messages'],0);self.assertEqual(status['counts']['sender_configuration_required'],1)

del FINTests
