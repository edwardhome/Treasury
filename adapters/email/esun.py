"""ESUN notifications produce observations, never instructions to place orders."""
import re,hashlib,json
from decimal import Decimal
from datetime import date
from .base import unpack,EmailError
VERSION='esun-1'

def numeric(value):
    value=re.sub(r'[,\s元股]','',value).replace('NT$','')
    if not re.fullmatch(r'-?\d+(?:\.\d+)?',value):raise EmailError('email_number')
    return format(Decimal(value),'f')
def symbol(value):
    m=re.search(r'\((\d{4,6})\)',value) or re.match(r'\s*(\d{4,6})',value)
    if not m:raise EmailError('email_symbol')
    return m.group(1)
def day(value):
    m=re.search(r'(\d{3,4})[/.-](\d{1,2})[/.-](\d{1,2})',value)
    if not m:raise EmailError('email_date')
    y,m,d=map(int,m.groups());return date(y+1911 if y<1911 else y,m,d).isoformat()
def key(row):return hashlib.sha256(json.dumps(row,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
def field(text,label):
    m=re.search(label+r'\s*[：:]\s*(.+?)(?=\s+[\u4e00-\u9fff]{2,8}\s*[：:]|$)',text)
    if not m:raise EmailError('email_field_missing')
    return m.group(1)

def parse(raw,approved_forwarders=(),gmail=False):
    env=unpack(raw,approved_forwarders,gmail);text=env['text'];subject=env['subject'];rows=[];inventory=[]
    if '交易明細' in subject or ('淨收付' in text and '庫存明細' in text):
        m=re.search(r'(\d{3,4}/\d{1,2}/\d{1,2})\s*的?\s*交易明細',text)
        if not m:raise EmailError('statement_date_missing')
        on=day(m.group(1));kind='statement'
        for cells in env['tables']:
            if len(cells)>=14 and cells[0] in ('現股買進','現股賣出'):
                rows.append(dict(kind=kind,date=on,symbol=symbol(cells[1]),side='BUY' if '買' in cells[0] else 'SELL',quantity=numeric(cells[2]),price=numeric(cells[3]),amount=numeric(cells[4]),fee=numeric(cells[5]),tax=numeric(cells[6]),net_cashflow=numeric(cells[-1]),strategy='UNKNOWN',order_id=None,fill_id=None))
            elif len(cells)==10 and re.match(r'^\d{4,6}\D',cells[0]):
                inventory.append(dict(symbol=symbol(cells[0]),quantity=numeric(cells[3]),date=on))
        if not rows:
            # Plain-text exported table: one record per line or whitespace-separated cells.
            for m in re.finditer(r'(現股買進|現股賣出)\s+(\d{4,6}\S*)\s+((?:-?[\d,.]+\s+){11}-?[\d,.]+)',text):
                c=[m.group(1),m.group(2)]+m.group(3).split()
                rows.append(dict(kind=kind,date=on,symbol=symbol(c[1]),side='BUY' if '買' in c[0] else 'SELL',quantity=numeric(c[2]),price=numeric(c[3]),amount=numeric(c[4]),fee=numeric(c[5]),tax=numeric(c[6]),net_cashflow=numeric(c[-1]),strategy='UNKNOWN',order_id=None,fill_id=None))
    elif 'e指存' in subject or '約定 編號' in text:
        kind='dca';m=re.search(r'(\d{3,4}/\d{1,2}/\d{1,2})\s*委託狀況',text)
        if not m:raise EmailError('dca_date_missing')
        on=day(m.group(1))
        data=env['tables']
        if not data:
            data=[m.groups() for m in re.finditer(r'(\w+)\s+(日日存|月月存|定期定額)\s+(\S+)\s+(.+?\(\d{4,6}\))\s+([\d,]+)\s+(\d{3,4}/\d{1,2}/\d{1,2})\s+(未成交|成交)\s+([\d.]+|-)\s+([\d,]+|\-)',text)]
        for c in data:
            if len(c)==9 and c[6] in ('成交','未成交','委託失敗','扣款失敗'):
                rows.append(dict(kind=kind,date=on,symbol=symbol(c[3]),side='BUY',strategy='DCA',plan_id=c[0],order_id=None,fill_id=None,executed=c[6]=='成交',quantity=numeric(c[8]) if c[6]=='成交' else '0',price=numeric(c[7]) if c[6]=='成交' else None,amount=None,fee=None,tax=None,net_cashflow=None))
    elif '成交回報' in subject or '委託書序號' in text:
        kind='fill';on=day(field(text,'成交日期'))
        order=field(text,'委託書序號').split()[0];qty=re.search(r'[\d,]+',field(text,'成交股數')).group()
        price=re.search(r'[\d,.]+',field(text,'成交價格')).group()
        when=re.search(r'回報時間\s*[：:]\s*([\d:]+)',text)
        rows.append(dict(kind=kind,date=on,symbol=symbol(field(text,'股票名稱')),side='BUY' if '買進' in field(text,'委託類別') else 'SELL' if '賣出' in field(text,'委託類別') else 'UNKNOWN',strategy='UNKNOWN',quantity=numeric(qty),price=numeric(price),amount=None,fee=None,tax=None,net_cashflow=None,order_id=order,fill_id=when.group(1) if when else None))
    else:raise EmailError('unrelated_email')
    if not rows:raise EmailError('unsupported_email_layout')
    for index,row in enumerate(rows):
        if row['kind'] in ('statement','dca'):row['row_index']=index
        row.update(broker='ESUN',currency='TWD',trusted=env['trusted'],verification=env['verification'])
        row['observation_id']=key({k:v for k,v in row.items() if k not in ('trusted','verification')})
    return dict(parser_version=VERSION,kind=kind,observations=rows,inventory=inventory,sha256=env['raw_sha256'],trusted=env['trusted'],verification=env['verification'],outer_authenticated=env['outer_authenticated'])
