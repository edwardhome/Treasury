import copy,unittest
from treasury.liabilities import apply,category

class LiabilityTests(unittest.TestCase):
    def report(self):
        return dict(as_of='2030-01-01',base_currency='TWD',analytics=dict(personal_finance=dict(owners=[dict(owner_id='alice',owner_label='合成人',as_of='2030-01-01',debts=[dict(debt_id='loan-a',label='合成信貸',currency='TWD',principal='70000'),dict(debt_id='loan-b',label='合成質押',currency='TWD',principal='50000')])]),finance=dict(fin_loans=[dict(owner_id='alice',debt_id='loan-a',rate='0.03')],contracts=[]),bank_overview=dict(card_observations=[dict(label='合成卡',amount='1200',overlap='unknown')])))
    def test_existing_loans_once_and_pending_card_excluded(self):
        r=self.report();before=copy.deepcopy(r);apply(r);a=r['analytics']['liabilities']
        self.assertEqual(a['totals']['TWD']['known_principal'],'120000')
        self.assertEqual([c['id'] for c in a['categories']],['card','mortgage','personal','pledge','other'])
        self.assertEqual([i['category'] for i in a['items']],['personal','pledge'])
        self.assertFalse(a['card_observations'][0]['included'])
        self.assertEqual(r['analytics']['personal_finance'],before['analytics']['personal_finance'])
        self.assertEqual(a['items'][0]['rate'],'0.03')
    def test_currency_and_unknown_not_combined_or_zero(self):
        r=self.report();r['analytics']['personal_finance']['owners'][0]['debts']=[dict(debt_id='u',label='合成房貸',currency='USD',principal='200'),dict(debt_id='x',label='未分類',currency='TWD',principal=None)]
        apply(r);a=r['analytics']['liabilities'];self.assertEqual(a['totals']['USD']['known_principal'],'200');self.assertIsNone(a['totals']['TWD']['known_principal']);self.assertEqual(a['items'][0]['category'],'mortgage')
    def test_card_and_explicit_type_legacy_once(self):
        self.assertEqual(category(dict(debt_id='card:a',label='合成')),'card')
        self.assertEqual(category(dict(debt_id='a',label='合成',liability_category='mortgage')),'mortgage')
        r=self.report();r['analytics']['personal_finance']['owners'][0]['debts'].append(dict(debt_id='legacy:old',label='舊',currency='TWD',principal=None))
        r['analytics']['finance']['contracts']=[dict(contract_id='old',label='合成舊質押',outstanding='600',verified=False)]
        apply(r);a=r['analytics']['liabilities'];self.assertEqual(len(a['items']),3);self.assertEqual(a['totals']['TWD']['known_principal'],'120000');self.assertEqual(a['totals']['TWD']['unknown_count'],1)
    def test_owner_rates_not_leaked_and_empty_is_unknown(self):
        r=self.report();r['analytics']['finance']['fin_loans'][0]['owner_id']='bob';apply(r);self.assertIsNone(r['analytics']['liabilities']['items'][0]['rate'])
        r={'analytics':{}};apply(r);self.assertEqual(r['analytics']['liabilities']['totals'],{})
