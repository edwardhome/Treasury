"""Short-lock market recording. Never ingests fills or changes ledger quantities."""
from datetime import datetime
from .analytics import TW,encoded
from .live import PortfolioEngine,intraday
from .model import number,text,ZERO
from .storage import connect
from .sync_core import FileLock,LedgerError
from .workflows import atomic_json

class Recorder:
    def __init__(self,paths):self.paths=paths;self.db=None;self.engine=None;self.identity=None;self.pending=[];self.last_export=None
    def refresh(self,portfolio):
        report=portfolio['report'];holdings={};prices={}
        for a in report['assets']:
            if a['asset_class']!='listed_stock' or not a['symbol']:continue
            if a['currency']!='TWD':
                self.engine=None;self.identity=None;self.pending=[]
                raise LedgerError('minute_foreign_currency_not_supported')
            holdings[a['symbol']]=holdings.get(a['symbol'],ZERO)+number(a['quantity'])
            if a.get('reference_price') is not None:prices[a['symbol']]=a['reference_price']
        identity=(portfolio['as_of'][:10],tuple(sorted(holdings.items())))
        if self.identity==identity:return
        with FileLock(self.paths.lock):
            if self.db:self.db.close()
            self.db=connect(self.paths.db)
            self.engine=PortfolioEngine(self.db,'all',{s:text(q) for s,q in holdings.items()},prices,cash=None,previous_close=None,static_value=None)
            self.identity=identity
    def pump(self,events,connected,clock=None):
        self.pending.extend(events)
        if len(self.pending)>20000:self.pending=[];connected=False
        clock=clock or datetime.now(TW).isoformat()
        if not self.engine or clock[:10]!=self.identity[0]:return
        # Authenticate after hours, but never invent after-hours portfolio candles.
        if not '09:00:00'<=clock[11:19]<='13:31:00':self.pending=[];return
        try:
            with FileLock(self.paths.lock):
                self.engine.market_connected=connected
                for e in self.pending:
                    if e['exchange_at'][:10]==clock[:10]:self.engine.accept(e)
                self.pending=[]
                self.engine.advance(clock)
                update=self.engine.publication(clock)
                if update:
                    update['fills_mode']='ledger polling; quantity changes restart the minute baseline'
                    self.db.execute('INSERT INTO runtime_state VALUES(?,?,?) ON CONFLICT(scope) DO UPDATE SET revision=excluded.revision,payload=excluded.payload',('all',update['revision'],encoded(update)));self.db.commit()
                    atomic_json(self.paths,'all','live.json',update)
                if self.last_export!=clock[:16]:
                    bars=intraday(self.db,'all',clock[:10]);atomic_json(self.paths,'all','intraday-'+clock[:10]+'.json',dict(scope='all',as_of=clock[:10],points=bars,revision=sum(b['revision'] for b in bars),quality='observed'))
                    self.last_export=clock[:16]
        except LedgerError as exc:
            if exc.category!='already_running':raise
    def close(self):
        if self.db:self.db.close();self.db=None
