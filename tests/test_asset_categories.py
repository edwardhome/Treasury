import copy,json,os,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from treasury.asset_categories import DEFAULTS,apply,category,config
from treasury.sync_core import LedgerError

class CategoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.paths=SimpleNamespace(config=Path(self.tmp.name));self.file=self.paths.config/'asset-categories.json'
    def tearDown(self):self.tmp.cleanup()
    def save(self,data):
        self.file.write_text(json.dumps(data));self.file.chmod(0o600)
    def test_market_not_currency_decides_us(self):
        g=dict(id='test',asset_class='listed_stock',currency='USD',lots=[])
        self.assertEqual(category(g,{}),'stocks')
        self.assertEqual(category(dict(g,market='NASDAQ'),{}),'us')
        self.assertEqual(category(dict(g,asset_class='fund',lots=[{'market':'NYSE ARCA'}]),{}),'us')
        self.assertEqual(category(dict(g,asset_class='private_equity',market='US'),{}),'other')
    def test_custom_label_assignment_and_scope(self):
        cats=copy.deepcopy(DEFAULTS);cats[1]['label']='台股';cats.append(dict(id='property',label='不動產',view='holdings'))
        self.save(dict(categories=cats,instrument_overrides={'visible':'property','private-unexported':'other'}))
        g=dict(id='visible',asset_class='property',quantity='1',cost='1200',value='1500',lots=[])
        report={'analytics':{'holdings':[g], 'holdings_by_account':{'a':[copy.deepcopy(g)]}}}
        apply(self.paths,report)
        self.assertEqual(report['analytics']['holdings'][0]['asset_category'],'property')
        self.assertEqual((g['quantity'],g['cost']),('1','1200'))
        self.assertEqual(report['analytics']['asset_categories'][-1]['priced_subtotal'],'1500')
        self.assertNotIn('private-unexported',json.dumps(report))
    def test_missing_value_and_empty_category_not_zero(self):
        report={'analytics':{'holdings':[dict(id='test',asset_class='listed_stock',quantity='10',value=None,lots=[])]}}
        apply(self.paths,report);cats={c['id']:c for c in report['analytics']['asset_categories']}
        self.assertEqual(list(cats),['bank','stocks','trust','us','other'])
        self.assertIsNone(cats['stocks']['priced_subtotal']);self.assertEqual(cats['stocks']['unpriced_count'],1)
        self.assertIsNone(cats['us']['priced_subtotal'])
    def test_reserved_routes_and_unsafe_settings_rejected(self):
        for change in ('duplicate','view','assign','invalid'):
            cats=copy.deepcopy(DEFAULTS);data=dict(categories=cats,instrument_overrides={})
            if change=='duplicate':cats.append(cats[0])
            if change=='view':cats[0]['view']='holdings'
            if change=='assign':data['instrument_overrides']={'x':'trust'}
            if change=='invalid':cats[0]['id']='bad/id'
            self.save(data)
            with self.assertRaises(LedgerError):config(self.paths)
        self.save(dict(categories=DEFAULTS));self.file.chmod(0o644)
        with self.assertRaises(LedgerError):config(self.paths)
