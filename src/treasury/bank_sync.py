"""Configurable readonly incremental Gmail polling, with recoverable cursors."""
import time
from datetime import datetime
from .paths import check_path
from .sync_core import LedgerError
DEFAULTS=dict(interval_seconds=300)

def settings(paths):
    import json
    p=paths.config/'bank-sync.json';v=dict(DEFAULTS)
    if p.exists():
        check_path(p,False)
        if p.is_symlink() or p.stat().st_size>4096:raise LedgerError('bank_sync_config_invalid')
        v.update(json.loads(p.read_text()))
    for k,lo,hi in [('interval_seconds',60,86400)]:
        if type(v[k]) is not int or not lo<=v[k]<=hi:raise LedgerError('bank_sync_interval_invalid')
    return v

def due(index,config):
    last=next((r for r in reversed(index.get('runs',[])) if r['action'] in ('scan','poll')),None)
    return not last or time.time()-datetime.fromisoformat(last['started_at']).timestamp()>=config['interval_seconds']

def added(client,cursor):
    ids=set();page=None;latest=cursor
    for _ in range(100):
        args={'startHistoryId':cursor,'historyTypes':'messageAdded','maxResults':100}
        if page:args['pageToken']=page
        batch=client.get('history',args)
        for h in batch.get('history',[]):
            for e in h.get('messagesAdded',[]):ids.add(e['message']['id'])
        latest=batch.get('historyId',latest);page=batch.get('nextPageToken')
        if not page:return sorted(ids),latest
    raise LedgerError('gmail_history_page_limit')
