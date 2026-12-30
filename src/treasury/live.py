"""Receiver-owned Decimal valuation and all-event minute bars; no browser dependency."""
import copy,json
from datetime import datetime,timedelta
from decimal import Decimal
from .analytics import stamp,encoded,TW
from .model import number,text,ZERO
from .sync_core import LedgerError
SERIES=('stock_value','total_value','daily_pnl','daily_return')

def minute_key(timestamp,session='regular'):
    dt=datetime.fromisoformat(stamp(timestamp))
    if session=='regular' and dt.hour==13 and dt.minute==30 and dt.second==0 and dt.microsecond==0:dt-=timedelta(minutes=1)
    return dt.replace(second=0,microsecond=0).isoformat()

def persist_bar(db,scope,currency,session,minute,series,bar):
    key=(scope,currency,minute[:10],session,minute,series)
    old=db.execute('SELECT revision,payload FROM portfolio_intraday WHERE scope=? AND currency=? AND day=? AND session=? AND minute=? AND series=?',key).fetchone()
    if old and json.loads(old['payload'])==bar:return old['revision']
    revision=old['revision']+1 if old else 1
    db.execute('INSERT INTO portfolio_intraday VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(scope,currency,day,session,minute,series) DO UPDATE SET revision=excluded.revision,payload=excluded.payload',key+(revision,encoded(bar)))
    db.execute('INSERT INTO intraday_revisions VALUES(?,?,?,?,?)',(scope,minute,series,revision,encoded(bar)))
    return revision

class PortfolioEngine:
    def __init__(self,db,scope,holdings,prices=None,cash=None,previous_close=None,static_value='0',currency='TWD',max_quote_age=30,benchmark_reference=None):
        self.benchmark_reference=number(benchmark_reference,True)
        self.db=db;self.scope=scope;self.currency=currency;self.max_quote_age=max_quote_age
        self.state={'holdings':{k:number(v) for k,v in holdings.items()},'prices':{k:number(v) for k,v in (prices or {}).items()},'cash':number(cash,True,True),'claims':ZERO,'external':ZERO,'chain':Decimal(1),'segment_start':number(previous_close,True),'static':number(static_value,True),'fees_known':True}
        self.previous=number(previous_close,True);self.market_connected=False;self.fills_connected=False;self.market_at=None;self.fills_at=None
        self.day=None;self.price_times={};self.buffer=[];self.baseline=copy.deepcopy(self.state);self.seen=set();self.bars={};self.latest=None;self.last_publish=None;self.last_advance=None;self.cash_markers=[];self.pnl_high=None;self.pnl_low=None
        old=db.execute('SELECT revision,payload FROM runtime_state WHERE scope=?',(scope,)).fetchone()
        self.revision=old['revision'] if old else 0
        if old:
            prior=json.loads(old['payload']);when=prior.get('as_of')
            if when and prior.get('forming'):
                minute=minute_key(when)
                with db:
                    for series in SERIES:persist_bar(db,scope,currency,'regular',minute,series,{'open':None,'high':None,'low':None,'close':None,'observations':0,'first_event':None,'last_event':None,'quality':'restart_incomplete','forming':False})
    def values(self,state=None):
        s=state or self.state
        missing=[symbol for symbol,q in s['holdings'].items() if q and symbol not in s['prices']]
        stock=None if missing else sum((q*s['prices'].get(symbol,ZERO) for symbol,q in s['holdings'].items()),ZERO)
        total=stock+s['cash']+s['claims']+s['static'] if stock is not None and s['cash'] is not None and s['static'] is not None else None
        pnl=total-self.previous-s['external'] if total is not None and self.previous is not None else None
        rate=s['chain']*total/s['segment_start']-1 if total is not None and s['segment_start'] is not None and s['segment_start']>0 else None
        return {'stock_value':stock,'total_value':total,'daily_pnl':pnl,'daily_return':rate,'missing_symbols':missing}
    def _apply(self,e):
        s=self.state;kind=e['kind']
        if kind=='quote':s['prices'][e['symbol']]=number(e['price'])
        elif kind=='fill':
            q=number(e['quantity']);sign=1 if e['side']=='B' else -1
            s['holdings'][e['symbol']]=s['holdings'].get(e['symbol'],ZERO)+q*sign
            if s['holdings'][e['symbol']]<0:raise LedgerError('live_negative_holding')
            gross=q*number(e['price']);fee=number(e.get('fee'),True);tax=number(e.get('tax'),True)
            if fee is None or tax is None:s['fees_known']=False
            s['claims']+=(-gross if sign==1 else gross)-(fee or ZERO)-(tax or ZERO)
        elif kind=='settle':
            value=number(e['amount'],signed=True);s['claims']-=value
            if s['cash'] is not None:s['cash']+=value
        elif kind=='cash':
            value=number(e['amount'],signed=True);before=self.values()['total_value']
            if s['cash'] is not None:s['cash']+=value
            if e.get('external',False):
                after=self.values()['total_value'];base=s['segment_start']
                if before is not None and after is not None and base is not None and base>0 and after>0:s['chain']*=before/base;s['segment_start']=after
                else:s['segment_start']=None
                s['external']+=value
        return self.values()
    def _observe(self,e,values):
        minute=minute_key(e['exchange_at'],e.get('session','regular'));session=e.get('session','regular')
        for series in SERIES:
            value=values[series]
            if value is None:continue
            key=(session,minute,series);bar=self.bars.setdefault(key,{'open':text(value),'high':text(value),'low':text(value),'close':text(value),'observations':0,'first_event':e['exchange_at'],'last_event':e['exchange_at'],'quality':'observed','forming':True})
            bar['high']=text(max(Decimal(bar['high']),value));bar['low']=text(min(Decimal(bar['low']),value));bar['close']=text(value);bar['last_event']=e['exchange_at'];bar['observations']+=1
        pnl=values['daily_pnl']
        if pnl is not None:self.pnl_high=pnl if self.pnl_high is None else max(self.pnl_high,pnl);self.pnl_low=pnl if self.pnl_low is None else min(self.pnl_low,pnl)
    def accept(self,event):
        e=dict(event);kind=e['kind']
        if kind not in ('quote','fill','cash','settle','connection'):raise LedgerError('unknown_receiver_event')
        e['exchange_at']=stamp(e['exchange_at']);e['received_at']=stamp(e.get('received_at',e['exchange_at']))
        if self.day is not None and e['exchange_at'][:10]!=self.day:raise LedgerError('new_day_requires_daily_baseline')
        self.day=e['exchange_at'][:10]
        if kind=='connection':
            self.market_connected=e.get('market',self.market_connected);self.fills_connected=e.get('fills',self.fills_connected);self.revision+=1;return True
        identity=str(e['event_id'])
        if identity in self.seen:return False
        if kind=='quote':
            if e.get('trial') or number(e['price'])<=0:return False
            age=(datetime.fromisoformat(e['received_at'])-datetime.fromisoformat(e['exchange_at'])).total_seconds()
            if age< -5 or age>self.max_quote_age:return False
            self.market_at=max(self.market_at or e['exchange_at'],e['exchange_at']);self.price_times[e['symbol']]=max(self.price_times.get(e['symbol'],e['exchange_at']),e['exchange_at'])
        elif kind=='fill':self.fills_at=max(self.fills_at or e['exchange_at'],e['exchange_at'])
        self.seen.add(identity)
        minute=minute_key(e['exchange_at'],e.get('session','regular'))
        if self.latest and datetime.fromisoformat(e['exchange_at'])<datetime.fromisoformat(self.latest)-timedelta(minutes=2):
            with self.db:
                for series in SERIES:persist_bar(self.db,self.scope,self.currency,e.get('session','regular'),minute,series,{'open':None,'high':None,'low':None,'close':None,'observations':0,'first_event':None,'last_event':None,'quality':'late_incomplete','forming':False})
            # A late fill affects the current book, but does not fabricate past extremes.
            if kind!='quote':
                saved=self.state;self.state=copy.deepcopy(self.baseline);self._apply(e);self.baseline=copy.deepcopy(self.state);self.state=saved;self._apply(e);self.state['segment_start']=None;self.baseline['segment_start']=None;self.revision+=1
            return False
        ordered=kind=='quote' and (not self.buffer or (e['exchange_at'],e['event_id'])>=(self.buffer[-1]['exchange_at'],self.buffer[-1]['event_id'])) and (not self.latest or e['exchange_at']>=self.latest)
        if ordered:
            self.buffer.append(e);affected={minute};self._observe(e,self._apply(e))
        else:
            self.buffer.append(e);self.buffer.sort(key=lambda r:(r['exchange_at'],r['event_id']))
            self.state=copy.deepcopy(self.baseline)
            affected={minute_key(x['exchange_at'],x.get('session','regular')) for x in self.buffer}
            for key in list(self.bars):
                if key[1] in affected:del self.bars[key]
            self.pnl_high=None;self.pnl_low=None
            for key,b in self.bars.items():
                if key[2]=='daily_pnl' and b['high'] is not None:
                    high=Decimal(b['high']);low=Decimal(b['low']);self.pnl_high=high if self.pnl_high is None else max(high,self.pnl_high);self.pnl_low=low if self.pnl_low is None else min(low,self.pnl_low)
            for item in self.buffer:self._observe(item,self._apply(item))
        if self.last_advance:
            with self.db:
                for (session,m,series),bar in self.bars.items():
                    if m in affected and m<self.last_advance:
                        bar['forming']=False;persist_bar(self.db,self.scope,self.currency,session,m,series,bar)
        self.latest=max(self.latest or e['exchange_at'],e['exchange_at']);self.revision+=1
        if kind=='quote' and e['symbol']=='0050' and self.benchmark_reference and self.benchmark_reference>0:
            previous=self.db.execute('SELECT payload FROM benchmark_intraday WHERE benchmark=? AND day=? AND minute=?',('0050',minute[:10],minute)).fetchone()
            point={'minute':minute,'price':e['price'],'return':text(number(e['price'])/self.benchmark_reference-1),'as_of':e['exchange_at'],'basis':'price','source':'Fubon trades or synthetic replay'}
            if not previous or json.loads(previous[0])['as_of']<=e['exchange_at']:
                with self.db:self.db.execute('INSERT INTO benchmark_intraday VALUES(?,?,?,?) ON CONFLICT(benchmark,day,minute) DO UPDATE SET payload=excluded.payload',('0050',minute[:10],minute,encoded(point)))
        if kind=='cash' and e.get('external'):self.cash_markers.append({'at':e['exchange_at'],'amount':text(number(e['amount'],signed=True))})
        return True
    def advance(self,clock):
        clock=stamp(clock)
        if self.day is not None and clock[:10]!=self.day:raise LedgerError('new_day_requires_daily_baseline')
        limit=datetime.fromisoformat(clock).replace(second=0,microsecond=0)
        if self.latest is None:return
        first=datetime.fromisoformat(self.last_advance or minute_key(self.buffer[0]['exchange_at']))
        with self.db:
            cursor=first
            while cursor<limit:
                if cursor.hour<9 or cursor.hour>13 or (cursor.hour==13 and cursor.minute>=30):cursor+=timedelta(minutes=1);continue
                minute=cursor.isoformat()
                for series in SERIES:
                    key=('regular',minute,series);bar=self.bars.get(key)
                    if bar:bar['forming']=False;bar=dict(bar)
                    else:
                        previous=self.db.execute('SELECT payload FROM portfolio_intraday WHERE scope=? AND day=? AND series=? AND minute<? ORDER BY minute DESC LIMIT 1',(self.scope,minute[:10],series,minute)).fetchone()
                        v=json.loads(previous[0])['close'] if previous else None
                        if not self.market_connected:v=None
                        bar={'open':v,'high':v,'low':v,'close':v,'observations':0,'first_event':None,'last_event':None,'quality':'carry' if v is not None else 'gap','forming':False}
                    persist_bar(self.db,self.scope,self.currency,'regular',minute,series,bar)
                cursor+=timedelta(minutes=1)
            for (session,minute,series),bar in self.bars.items():
                if session!='regular' and minute<limit.isoformat():
                    bar['forming']=False;persist_bar(self.db,self.scope,self.currency,session,minute,series,bar)
            self.last_advance=limit.isoformat()
            payload=self.snapshot(clock);self.db.execute('INSERT INTO runtime_state VALUES(?,?,?) ON CONFLICT(scope) DO UPDATE SET revision=excluded.revision,payload=excluded.payload',(self.scope,self.revision,encoded(payload)))
        # Retain two minutes for full event replay; no ticks are persisted.
        cutoff=datetime.fromisoformat(clock)-timedelta(minutes=2)
        older=[e for e in self.buffer if datetime.fromisoformat(e['exchange_at'])<cutoff.replace(second=0,microsecond=0)]
        if older:
            saved=self.state;self.state=copy.deepcopy(self.baseline)
            for e in older:self._apply(e)
            self.baseline=copy.deepcopy(self.state);self.state=saved;ids={e['event_id'] for e in older};self.buffer=[e for e in self.buffer if e['event_id'] not in ids]
    def snapshot(self,clock=None):
        v=self.values();reasons=[]
        if v['missing_symbols']:reasons.append('部分報價待補')
        if self.state['cash'] is None:reasons.append('現金待補，僅列股票市值')
        if not self.state['fees_known']:reasons.append('暫估，未扣完整費稅')
        if not self.market_connected:reasons.append('行情資料暫停')
        if any(q and s not in self.price_times for s,q in self.state['holdings'].items()):reasons.append('部分標的沿用參考價，尚待當日行情')
        return {'schema_version':4,'scope':self.scope,'currency':self.currency,'as_of':clock or self.latest,'market_as_of':self.market_at,'fills_as_of':self.fills_at,'market_connected':self.market_connected,'fills_connected':self.fills_connected,'fills_mode':'callback' if self.fills_connected else 'polling','quality':'partial' if reasons else 'observed','reasons':reasons,'revision':self.revision,**{k:text(v[k]) for k in SERIES},'pnl_observed_high':text(self.pnl_high),'pnl_observed_low':text(self.pnl_low),'price_as_of':dict(self.price_times),'prices':{k:text(v) for k,v in self.state['prices'].items()},'cash_markers':self.cash_markers,'forming':[dict(b,minute=k[1],series=k[2]) for k,b in self.bars.items() if b['forming'] and (self.last_advance is None or k[1]>=self.last_advance)]}
    def publication(self,clock):
        at=datetime.fromisoformat(stamp(clock))
        if self.last_publish and (at-self.last_publish).total_seconds()<1:return None
        self.last_publish=at;self.revision+=1;return self.snapshot(stamp(clock))

def intraday(db,scope,on):
    return [{'minute':r['minute'],'series':r['series'],'session':r['session'],'revision':r['revision'],**json.loads(r['payload'])} for r in db.execute('SELECT * FROM portfolio_intraday WHERE scope=? AND day=? ORDER BY minute,series',(scope,day_check(on)))]
def day_check(value):
    from .model import day
    return day(value)
