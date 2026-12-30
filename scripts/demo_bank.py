#!/usr/bin/env python3
"""Bank coverage demo: new temporary ledger and entirely invented samples."""
import sys,json,hashlib,tempfile,os
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path[:0]=[str(ROOT/'src'),str(ROOT)]
from treasury.storage import initialize,connect
from treasury.paths import Paths
from treasury.model import apply_batch
from treasury.fin_migrate import migrate
from treasury.fin_core import prepare,approve
from treasury.bank import normalize,plan,coverage
from treasury.workflows import enrich
from treasury.portfolio import build_report
from treasury.ui import render
os.umask(0o077);root=Path(tempfile.mkdtemp(prefix='treasury-bank-demo-'));paths=Paths(str(root/'data'),{'XDG_CONFIG_HOME':str(root/'config'),'XDG_STATE_HOME':str(root/'state')});initialize(paths);db=connect(paths.db)
apply_batch(db,[dict(entity='party',party_id='demo',name='合成人')],True);migrate(db,paths.backups/'before.sqlite3')
r=dict(kind='account',event_id='account-demo',date='2030-01-01',owner_id='demo',currency='TWD',account_id='demo-bank',alias='合成生活帳戶',institution='合成銀行',ownership='self');p=prepare(db,[r]);approve(db,p['batch_id'],p['content_hash'])
source=normalize(dict(source_id='synthetic-statement',sha256=hashlib.sha256(b'synthetic-statement').hexdigest(),parser_version='synthetic-v1',source_type='statement',institution='合成銀行',product='存款',received_at='2030-02-03',period='2030-01',rows=[dict(date='2030-01-05',direction='in',currency='TWD',amount='4200',summary='不限用途'),dict(date='2030-01-06',direction='out',currency='TWD',amount='1800',summary='合成提款')],opening='21000',closing='23400',complete=True,trusted=False,blocked=False,warnings=[]),'demo','demo-bank')
p=plan(db,source,True);q=prepare(db,p['records']);approve(db,q['batch_id'],q['content_hash'])
d=enrich(db,build_report(db,'2030-03-31',scope='all'));d['synthetic']=True;d['live_api']=False
path=paths.reports/'index.html';path.write_text(render(d));db.close();print(json.dumps({'synthetic':True,'report':str(path)}))
