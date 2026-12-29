"""Additional query-only SDK boundary. Callbacks enqueue; one main thread writes."""
import json,queue,hashlib
from datetime import datetime,date,timedelta
from decimal import Decimal
from .fubon import FubonBroker,BrokerError,_call,_data,_get,_enum,_day,_symbol,_identifier,_number,_read_private,TW

class FubonStream(FubonBroker):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs);self.pending=queue.Queue(maxsize=10000);self.market=None;self.subscribed=set();self.market_status='not_started';self.callback_status='not_verified';self.overflow=False
    def _enqueue(self,kind,value):
        try:self.pending.put_nowait((kind,value))
        except queue.Full:self.overflow=True
    def __enter__(self):
        factory=self._factory
        def make():
            if factory:sdk=factory()
            else:
                from fubon_neo.sdk import FubonSDK
                sdk=FubonSDK()
            # Register before login. Raw objects stay only in this bounded memory queue.
            _call(sdk.set_on_filled,lambda code,data:self._enqueue('fill',(code,data)))
            return sdk
        self._factory=make
        return super().__enter__()
    def normalize_fill(self,row):
        self._owned(row)
        if _get(row,'account',None) is None or _get(row,'branch_no',None) is None:raise BrokerError('fill_account_identity_missing')
        if _enum(_get(row,'order_type'))!='Stock':raise BrokerError('position_kind_unsupported')
        on=_day(_get(row,'date'));side={'Buy':'B','Sell':'S'}.get(_enum(_get(row,'buy_sell')))
        if side is None:raise BrokerError('response_side')
        when=_get(row,'filled_time',None);event_time=None
        if when:
            try:event_time=datetime.fromisoformat(on+'T'+str(when)).replace(tzinfo=TW).isoformat()
            except ValueError:raise BrokerError('fill_time_invalid') from None
        return {'day':on,'symbol':_symbol(_get(row,'stock_no')),'side':side,'order_no':_identifier(_get(row,'order_no')),'filled_no':_identifier(_get(row,'filled_no')),'shares':_number(_get(row,'filled_qty'),positive=True,integer=True),'price':_number(_get(row,'filled_price'),positive=True),'fee':None,'tax':None,'net':None,'source':'fubon_sdk','event_time':event_time,'received_at':datetime.now(TW).isoformat()}
    def history(self,start,end):
        self._ready()
        if not start<=end<=datetime.now(TW).date() or (end-start).days>=30:raise BrokerError('history_window_invalid')
        result=[self.normalize_fill(r) for r in _data(_call(self._sdk.stock.filled_history,self._account,start.strftime('%Y%m%d'),end.strftime('%Y%m%d')))]
        if any(not start.isoformat()<=r['day']<=end.isoformat() for r in result):raise BrokerError('history_out_of_range')
        return result
    def start_market(self,symbols):
        self._ready()
        if _read_private(self._credential_dir/'MARKET_QUERY_CONFIRMED',optional=True)!='market-data-only':raise BrokerError('market_permission_unverified')
        _call(self._sdk.init_realtime)
        self.market=self._sdk.marketdata.websocket_client.stock
        self.market.on('message',lambda message:self._enqueue('market',message))
        self.market.on('disconnect',lambda *args:self._enqueue('connection',False))
        _call(self.market.connect);self.market_status='connecting';self.subscribe(symbols)
    def subscribe(self,symbols):
        if self.market is None:return
        for symbol in sorted(set(symbols)-self.subscribed):
            symbol=_symbol(symbol);_call(self.market.subscribe,{'channel':'trades','symbol':symbol});self.subscribed.add(symbol)
    def daily(self,symbol,start,end):
        self._ready()
        if self.market is None:raise BrokerError('market_not_started')
        if not start<=end<=datetime.now(TW).date() or (end-start).days>=365:raise BrokerError('market_window_invalid')
        try:
            result=_call(lambda:self._sdk.marketdata.rest_client.stock.historical.candles(**{'symbol':_symbol(symbol),'from':start.isoformat(),'to':end.isoformat(),'timeframe':'D','adjusted':'false','fields':'open,high,low,close,change','sort':'asc'}))
        except Exception:raise BrokerError('market_query_failure') from None
        if not isinstance(result,dict) or result.get('symbol')!=symbol or result.get('timeframe')!='D' or result.get('adjusted') is True:raise BrokerError('market_response_schema')
        output=[]
        for r in result.get('data',[]):
            on=_day(r['date'])
            if not start.isoformat()<=on<=end.isoformat():raise BrokerError('market_day_mismatch')
            output.append({'record_id':'fubon-daily-'+symbol+'-'+on+'-'+hashlib.sha256(json.dumps(r,sort_keys=True).encode()).hexdigest()[:16],'kind':'market_daily','effective_at':on+'T13:30:00+08:00','day':on,'symbol':symbol,'exchange':result.get('exchange','TW'),'adjusted':False,'source':'Fubon historical.candles',**{k:str(r[k]) for k in ('open','high','low','close','change')}})
        return output
    def drain(self):
        output=[]
        while not self.pending.empty():
            kind,value=self.pending.get_nowait()
            try:
                if kind=='fill':
                    code,row=value
                    if code not in (None,0,'0'):raise BrokerError('fill_callback_failure')
                    output.append(('fill',self.normalize_fill(row)));self.callback_status='observed'
                elif kind=='connection':self.market_status='disconnected';output.append(('connection',False))
                else:
                    message=json.loads(value) if isinstance(value,str) else value
                    if message.get('event') in ('authenticated','heartbeat','pong'):self.market_status='connected';output.append(('heartbeat',None));continue
                    if message.get('event')=='error':raise BrokerError('market_stream_error')
                    if message.get('event')!='data' or message.get('channel')!='trades':continue
                    r=message['data'];symbol=_symbol(r['symbol'])
                    if symbol not in self.subscribed:raise BrokerError('unexpected_market_symbol')
                    micros=int(r['time']);at=datetime.fromtimestamp(micros//1000000,TW).replace(microsecond=micros%1000000).isoformat()
                    output.append(('quote',{'kind':'quote','event_id':symbol+':'+str(r['serial'])+':'+str(micros),'symbol':symbol,'price':_number(r['price'],positive=True),'exchange_at':at,'received_at':datetime.now(TW).isoformat(),'session':'regular' if '09:00:00'<=at[11:19]<='13:30:00' else 'other','trial':bool(r.get('isTrial',False))}))
            except BrokerError:raise
            except Exception:raise BrokerError('stream_response_schema') from None
        return output
    def close(self):
        if self.market is not None:
            try:_call(self.market.disconnect)
            except Exception:pass
            self.market=None
        return super().close()
