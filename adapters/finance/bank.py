"""Explicit normalized bank imports; unsupported attachments remain inventory only."""
import csv,json,hashlib
from . import esun_bank
from treasury.sync_core import LedgerError
VERSION='bank-normalized-v1'
def read(path,context):
    if path.is_symlink() or path.stat().st_size>5*1024*1024:raise LedgerError('bank_input_invalid')
    raw=path.read_bytes();suffix=path.suffix.lower()
    if suffix=='.eml':return esun_bank.parse(raw,context)
    source=dict(source_id=context.get('source_id') or hashlib.sha256(raw).hexdigest(),sha256=hashlib.sha256(raw).hexdigest(),parser_version=VERSION,source_type='manual',institution=context.get('institution','待確認'),product='存款',received_at=context.get('received_at'),period=None,rows=[],trusted=False,blocked=False,warnings=[],opening=None,closing=None,complete=False)
    if suffix=='.json':
        data=json.loads(raw);allowed={'source_type','institution','product','period','rows','opening','closing','complete','received_at'}
        if not isinstance(data,dict) or set(data)-allowed:raise LedgerError('bank_normalized_envelope')
        source.update(data)
    elif suffix=='.csv':source['rows']=list(csv.DictReader(raw.decode('utf-8-sig').splitlines()))
    else:source.update(source_type='unsupported',blocked=True,warnings=['附件格式尚未驗證；加密 PDF、簽章或連結不代表可用流水'])
    if not isinstance(source['rows'],list) or len(source['rows'])>500:raise LedgerError('bank_rows_limit')
    return source
