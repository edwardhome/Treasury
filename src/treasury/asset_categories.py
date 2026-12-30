"""Private presentation categories. Changing a category never changes the ledger."""
import json,re
from .paths import check_path
from .model import number,text,ZERO
from .sync_core import LedgerError
DEFAULTS=[dict(id='bank',label='銀行',view='bank'),dict(id='stocks',label='股票',view='holdings'),dict(id='trust',label='信託',view='trust'),dict(id='us',label='美股',view='holdings'),dict(id='other',label='其他',view='holdings')]
US_MARKETS={'US','USA','NASDAQ','NYSE','NYSE ARCA','NYSEARCA','AMEX','ARCA','BATS','XNAS','XNYS','XASE','XARC'}

def config(paths):
    file=paths.config/'asset-categories.json'
    if not file.exists():return [dict(c) for c in DEFAULTS],{}
    check_path(file,False)
    if file.is_symlink() or file.stat().st_size>65536:raise LedgerError('asset_category_config_invalid')
    try:data=json.loads(file.read_text())
    except (ValueError,UnicodeError):raise LedgerError('asset_category_config_invalid') from None
    if not isinstance(data,dict):raise LedgerError('asset_category_config_invalid')
    categories=data.get('categories',[]);overrides=data.get('instrument_overrides',{})
    if not isinstance(categories,list) or not 5<=len(categories)<=20 or not isinstance(overrides,dict):raise LedgerError('asset_category_config_invalid')
    ids=[]
    for c in categories:
        if not isinstance(c,dict) or not isinstance(c.get('id'),str) or not re.fullmatch('[a-z][a-z0-9-]{0,30}',c['id']) or not isinstance(c.get('label'),str) or not 1<=len(c['label'])<=30:raise LedgerError('asset_category_identity_invalid')
        if c.get('view') not in ('bank','trust','holdings'):raise LedgerError('asset_category_view_invalid')
        ids.append(c['id'])
    if len(set(ids))!=len(ids) or not {'bank','stocks','trust','us','other'}<=set(ids):raise LedgerError('asset_category_defaults_required')
    for c in categories:
        expected=next((d['view'] for d in DEFAULTS if d['id']==c['id']),'holdings')
        if c['view']!=expected:raise LedgerError('asset_category_builtin_view')
    if any(not isinstance(k,str) or not isinstance(v,str) or v not in ids or v in ('bank','trust') for k,v in overrides.items()):raise LedgerError('asset_category_assignment_invalid')
    return categories,overrides

def category(group,overrides):
    if group['id'] in overrides:return overrides[group['id']]
    market=str(group.get('market') or next((l.get('market') for l in group.get('lots',[]) if l.get('market')),'')).upper().strip()
    kind=group['asset_class']
    if kind in ('listed_stock','fund') and market in US_MARKETS:return 'us'
    if kind=='listed_stock':return 'stocks'
    if kind in ('cash','deposit'):return 'bank'
    return 'other'

def apply(paths,report):
    categories,overrides=config(paths);analytics=report.setdefault('analytics',{})
    groups=analytics.get('holdings',[])
    for g in groups:g['asset_category']=category(g,overrides)
    for account_groups in analytics.get('holdings_by_account',{}).values():
        for g in account_groups:g['asset_category']=category(g,overrides)
    result=[]
    for c in categories:
        selected=[g for g in groups if g['asset_category']==c['id'] and (number(g['quantity'])>0 or any(number(l.get('pending_quantity','0'))>0 for l in g.get('lots',[])))]
        known=[g for g in selected if g.get('value') is not None]
        result.append(dict(c,count=len(selected),priced_subtotal=text(sum((number(g['value']) for g in known),ZERO)) if known else None,unpriced_count=len(selected)-len(known)))
    analytics['asset_categories']=result
    return report
