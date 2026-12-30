"""Persist daily close evidence without guessing missing prices, cash, or calendar."""
import json
from datetime import datetime,timedelta
from .analytics import TW,put_input,snapshot,fingerprint
from .model import register,rows
from .paths import check_path
from .storage import connect
from .sync_core import FileLock,LedgerError
from .workflows import export_root,export_read_models,atomic_json

def collect(db,broker,on):
    quotes=broker.get('quotes',{}) if broker.get('status')=='ok' else {};verified=[q for q in quotes.values() if q.get('price_day')==on and q.get('is_close') is True]
    with db:
        if verified:put_input(db,dict(record_id='session-observed-'+on,kind='calendar',effective_at=on+'T18:30:00+08:00',is_open=True,exchange='TW',source='Fubon actual close session'))
        for q in verified:
            register(db,dict(entity='source',source_id='broker-close',kind='market',label='券商正式收盤價'))
            for i in rows(db,"SELECT * FROM instruments WHERE symbol=? AND asset_class='listed_stock' AND currency='TWD'",(q['symbol'],)):
                register(db,dict(entity='valuation',valuation_id='close-'+fingerprint([on,i['instrument_id'],q['price']]),instrument_id=i['instrument_id'],effective_date=on,price=q['price'],currency='TWD',method='market',source_id='broker-close',verification='verified',comparable=True,adopted=True,share_class=i['share_class']))
        result=snapshot(db,on,scope='all',reason='scheduled close; missing evidence remains partial')
    return dict(day=on,quality=result['quality'],revision=result['revision'],close_quotes=len(verified),reasons=result['reasons'])

def execute(paths,on=None):
    paths.check();now=datetime.now(TW)
    on=on or (now.date() if now.hour>=18 else now.date()-timedelta(days=1)).isoformat()
    file=export_root(paths,'all')/'broker.json';check_path(file,False);broker=json.loads(file.read_text()) if file.exists() else {}
    with FileLock(paths.lock):
        db=connect(paths.db)
        try:
            result=collect(db,broker,on);export_read_models(db,paths,'all',on)
            from .v04_cli import publish_current
            publish_current(db,paths)
        finally:db.close()
    return result
