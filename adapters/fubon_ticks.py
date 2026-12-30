"""Market trades only, reusing the established broker login and realtime client."""
import json,queue,time,signal,threading
from datetime import datetime
from .fubon import TW,_call,_symbol,_number,BrokerError

def quote_event(message,allowed):
    if isinstance(message,str):message=json.loads(message)
    if message.get('event')!='data' or message.get('channel')!='trades':return None
    r=message['data'];symbol=_symbol(r['symbol'])
    if symbol not in allowed:raise BrokerError('unexpected_market_symbol')
    if r.get('isTrial'):return None
    at=datetime.fromtimestamp(int(r['time'])/1000000,TW)
    if not '09:00:00'<=at.strftime('%H:%M:%S')<='13:30:00':return None
    return dict(kind='quote',event_id=symbol+':'+str(r['serial'])+':'+str(r['time']),symbol=symbol,price=_number(r['price'],positive=True),exchange_at=at.isoformat(),received_at=datetime.now(TW).isoformat(),session='regular',trial=False)

class MarketTicks:
    def __init__(self,client):
        self.client=client;self.queue=queue.Queue(maxsize=20000);self.symbols=set();self.connected=False;self.started=False;self.last_message=0;self.overflow=False;self.retries=0;self.next_retry=0;self.started_at=0;self.last_ping=0;self.confirmed=set()
        client.on('message',self.message);client.on('disconnect',lambda *args:self.disconnected())
    def message(self,message):
        self.last_message=time.monotonic()
        try:
            data=json.loads(message) if isinstance(message,str) else message
            if data.get('event') in ('authenticated','subscribed','heartbeat','pong','data'):self.connected=True
            if data.get('event')=='subscribed':
                rows=data.get('data',[]);rows=rows if isinstance(rows,list) else [rows]
                self.confirmed.update(r.get('symbol') for r in rows if isinstance(r,dict) and r.get('channel')=='trades' and r.get('symbol') in self.symbols)
            if data.get('event')=='error':self.connected=False;return
            if self.connected:self.retries=0
            event=quote_event(data,self.symbols)
            if event:self.queue.put_nowait(event)
        except queue.Full:self.overflow=True
        except Exception:self.connected=False
    def disconnected(self):self.connected=False;self.started=False;self.confirmed.clear()
    def subscribe(self,symbols):
        symbols={_symbol(s) for s in symbols}
        if self.started and time.monotonic()-max(self.last_message,self.started_at)>65:
            self.close()
        if not self.started:
            if time.monotonic()<self.next_retry:return
            if self.retries>=5:return
            self.retries+=1;self.next_retry=time.monotonic()+min(30,2**self.retries)
            self.symbols|=symbols
            self.connect();self.started=True;self.started_at=time.monotonic()
            for symbol in sorted(self.symbols):_call(self.client.subscribe,{'channel':'trades','symbol':symbol})
        else:
            for symbol in sorted(symbols-self.symbols):
                self.symbols.add(symbol);_call(self.client.subscribe,{'channel':'trades','symbol':symbol})
        if self.connected:self.retries=0
    def connect(self):
        # The installed SDK spins while authenticating. Bound this call on the
        # publisher main thread so an unavailable socket cannot block REST sync.
        if threading.current_thread() is not threading.main_thread():raise BrokerError('market_main_thread_required')
        previous=signal.getsignal(signal.SIGALRM);started=time.monotonic()
        def timeout(*args):raise TimeoutError('market_connect_timeout')
        signal.signal(signal.SIGALRM,timeout);old=signal.setitimer(signal.ITIMER_REAL,12)
        try:_call(self.client.connect)
        except Exception:
            try:_call(self.client.disconnect)
            except Exception:pass
            raise
        finally:
            signal.setitimer(signal.ITIMER_REAL,0);signal.signal(signal.SIGALRM,previous)
            if old[0]:signal.setitimer(signal.ITIMER_REAL,max(.001,old[0]-(time.monotonic()-started)),old[1])
    def keepalive(self):
        if self.started and time.monotonic()-self.last_ping>=25:
            self.last_ping=time.monotonic()
            try:_call(self.client.ping,'treasury')
            except BrokerError:self.close()
    def drain(self):
        events=[]
        while not self.queue.empty():events.append(self.queue.get_nowait())
        return events
    def healthy(self):return self.connected and time.monotonic()-self.last_message<65 and not self.overflow
    def close(self):
        if self.started:
            try:_call(self.client.disconnect)
            except Exception:pass
        self.started=False;self.connected=False;self.confirmed.clear()
