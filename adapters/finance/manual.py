"""Versioned, explicit manual input; parsing has no database or network access."""
import csv,json,hashlib
from pathlib import Path
from treasury.sync_core import LedgerError
VERSION='manual-v1'

def detect(envelope,document):
    return envelope.get('format') in ('csv','json') and envelope.get('source')=='manual'

def parse(document,context):
    text=document.decode('utf-8-sig') if isinstance(document,bytes) else document
    if context.get('format')=='csv':
        rows=list(csv.DictReader(text.splitlines()))
        candidates=[]
        for row in rows:
            r=json.loads(row['payload']);r['kind']=row['kind'];r['event_id']=row['event_id'];candidates.append(r)
    elif context.get('format')=='json':candidates=json.loads(text)
    else:raise LedgerError('finance_format_disabled')
    if not isinstance(candidates,list) or not 0<len(candidates)<=1000:raise LedgerError('finance_batch_size')
    checksum=hashlib.sha256(document if isinstance(document,bytes) else document.encode()).hexdigest()
    return {'candidates':candidates,'evidence':{'source':VERSION,'sha256':checksum},'warnings':['人工輸入需核准，銀行／信託原始格式尚未啟用']}

def read(path):
    p=Path(path)
    if p.is_symlink() or p.stat().st_size>4*1024*1024:raise LedgerError('finance_input_invalid')
    return parse(p.read_bytes(),{'format':p.suffix.lstrip('.')})
