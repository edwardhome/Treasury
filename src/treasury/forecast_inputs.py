"""Versioned planning inputs, isolated from actual receipts and ledger entries."""
from datetime import date
from decimal import Decimal
KINDS=('salary','bonus','loan_payment','pledge_interest','pledge_maturity','card_payment','dca','insurance','tax','dividend','living_expense','one_off','receivable')
STATUSES=('confirmed','provisional','pending','missing','conflict')
def normalize(row):
    r=dict(row)
    if r.get('kind') not in KINDS or r.get('status') not in STATUSES:raise ValueError('forecast_kind_status')
    for field in ('input_id','owner_id','scenario_id','currency','source_id'):
        if not isinstance(r.get(field),str) or not r[field]:raise ValueError('forecast_identity')
    date.fromisoformat(r['date'])
    if r.get('repeat') not in ('once','monthly','annual'):raise ValueError('forecast_repeat')
    if r.get('amount') is not None:
        d=Decimal(r['amount'])
        if not d.is_finite() or d<0:raise ValueError('forecast_amount')
        r['amount']=format(d,'f')
    if r.get('direction') not in ('in','out'):raise ValueError('forecast_direction')
    r['version']=int(r.get('version',1))
    if r['version']<1:raise ValueError('forecast_version')
    return r

def store(paths,row):
    """Append a planning version to a private file, not the actual accounting book."""
    from .bank_history import write
    from .paths import check_path
    from .sync_core import FileLock
    import json
    p=paths.output(paths.imports/'forecast-inputs.json')
    with FileLock(paths.state/'forecast-inputs.lock'):
        rows=[]
        if p.exists():check_path(p,False);rows=json.loads(p.read_text())
        r=normalize(row);key=lambda x:(x['owner_id'],x['scenario_id'],x['input_id'],x['version'])
        matches=[x for x in rows if key(x)==key(r)]
        if matches:
            if matches[0]!=r:raise ValueError('forecast_version_conflict')
            return dict(saved=False,ledger_writes=0)
        write(p,rows+[r]);return dict(saved=True,ledger_writes=0)

def inputs(paths,owner,scenario):
    from .paths import check_path
    import json
    p=paths.imports/'forecast-inputs.json'
    if not p.exists():return []
    check_path(p,False);latest={}
    for r in json.loads(p.read_text()):
        r=normalize(r)
        if r['owner_id']!=owner or r['scenario_id']!=scenario:continue
        if r['input_id'] not in latest or r['version']>latest[r['input_id']]['version']:latest[r['input_id']]=r
    return list(latest.values())
