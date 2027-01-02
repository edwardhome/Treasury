import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from treasury.bank_freshness import project


class FreshnessTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.paths=SimpleNamespace(imports=Path(self.tmp.name))
        self.bank=dict(institution='LINE Bank',product='bank',label='合成帳戶',amount='80',currency='TWD',date='2030-01-10',time=None,user_confirmed=True)
        self.index=dict(messages={'private-id':dict(received_at='1894320000000')},sources={
            'deposit':dict(bank='line',kind='statement',product='bank',period='2029-12',balances=[],gmail_ids=['private-id'],original_subject='PRIVATE_SENTINEL'),
            'card':dict(bank='taishin',kind='statement',product='card',period='2030-01',balances=[],gmail_ids=[])},
            runs=[dict(action='poll',status='ok',finished_at='2030-01-11T08:00:00+08:00')])

    def tearDown(self):self.tmp.cleanup()

    def test_sync_and_statement_dates_never_replace_balance_date(self):
        with patch('treasury.bank_freshness.load',return_value=self.index):r=project(self.paths,'all',[self.bank])
        line=next(b for b in r['banks'] if b['bank']=='line')
        self.assertEqual(line['balances'][0]['as_of'],'2030-01-10')
        self.assertEqual(line['last_statement_period'],'2029-12')
        self.assertIsNotNone(line['last_mail_received_at'])
        self.assertEqual(r['last_successful_sync'],'2030-01-11T08:00:00+08:00')
        self.assertNotIn('PRIVATE_SENTINEL',json.dumps(r));self.assertNotIn('private-id',json.dumps(r))
        self.assertIn('尚待解析',line['reason'])

    def test_credit_card_statement_is_not_a_deposit_balance(self):
        with patch('treasury.bank_freshness.load',return_value=self.index):r=project(self.paths,'all',[self.bank])
        self.assertNotIn('taishin',[b['bank'] for b in r['banks']])
        self.assertIn('card',self.index['sources'])  # Source remains available to CARD.
        with patch('treasury.bank_freshness.load',return_value=self.index):
            known=project(self.paths,'all',[dict(self.bank,institution='台新銀行')])
        card=next(b for b in known['banks'] if b['bank']=='taishin')
        self.assertEqual(card['card_statements'],1);self.assertEqual(card['deposit_statements'],0)
        self.assertEqual(len(card['balances']),1)
        from treasury.bank import CATALOG
        self.assertFalse(any(product=='信用卡' for _,product in CATALOG))

    def test_other_scope_does_not_read_global_mail(self):
        with patch('treasury.bank_freshness.load',side_effect=AssertionError('global mail must not be read')):
            r=project(self.paths,'synthetic-owner',[self.bank])
        self.assertEqual(len(r['banks']),1);self.assertIsNone(r['last_successful_sync'])
        self.assertIsNone(r['banks'][0]['notifications'])

    def test_absent_mail_and_excluded_wallet_are_not_zero_balance(self):
        with patch('treasury.bank_freshness.load',return_value=dict(messages={},sources={},runs=[])):
            r=project(self.paths,'all',[dict(self.bank,amount=None),dict(self.bank,product='emoney')])
        self.assertEqual(len(r['banks'][0]['balances']),1)
        self.assertIsNone(r['banks'][0]['balances'][0]['amount'])
        self.assertIsNone(r['banks'][0]['last_mail_received_at'])
        self.assertEqual(r['sync_status'],'not_synced')

    def test_failed_poll_keeps_success_time_and_shows_decryption_block(self):
        self.index['runs'].append(dict(action='poll',status='error',finished_at='2030-01-12T08:00:00+08:00'))
        self.index['sources']['deposit']['pdfs']=[dict(status='password_rejected')]
        with patch('treasury.bank_freshness.load',return_value=self.index):r=project(self.paths,'all',[self.bank])
        self.assertEqual(r['sync_status'],'error');self.assertIn('2030-01-11',r['last_successful_sync'])
        self.assertIn('密碼待處理',r['banks'][0]['reason'])
