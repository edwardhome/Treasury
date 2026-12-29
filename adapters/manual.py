"""Only normalized user records; no guessed broker CSV formats."""
import csv,json
from pathlib import Path
from treasury.sync_core import LedgerError

def read_records(path):
    path=Path(path)
    if path.suffix.lower()=='.json':
        data=json.loads(path.read_text(encoding='utf-8-sig'))
        return data if isinstance(data,list) else [data]
    if path.suffix.lower()=='.csv':
        with path.open(encoding='utf-8-sig',newline='') as f:
            reader=csv.DictReader(f)
            if not reader.fieldnames or 'entity' not in reader.fieldnames or len(set(reader.fieldnames))!=len(reader.fieldnames):raise LedgerError('invalid_csv_header')
            result=[]
            for row in reader:
                if None in row:raise LedgerError('invalid_csv_row')
                item={k:v for k,v in row.items() if v not in ('',None)}
                for name in ('history_complete','needs_review','liquidatable','adopted','comparable','net_confirmed'):
                    if name in item:
                        if item[name] not in ('true','false','1','0'):raise LedgerError('csv_boolean_invalid')
                        item[name]=item[name] in ('true','1')
                result.append(item)
            return result
    raise LedgerError('json_or_standard_csv_required')
