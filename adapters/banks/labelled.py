"""Strict helpers shared by independently versioned bank notification plugins."""
import re
from .base import on,amount

def field(text,label):
    m=re.search(re.escape(label)+r'\s*[:：]\s*([^\r\n]+)',text)
    return m[1].strip() if m else None

def row(date_value,money_value,account,event_type,direction='out',currency='TWD'):
    date_value=re.sub(r'\s+','',date_value or '')
    d=on(date_value);value=re.search(r'(?:NT\$|TWD|NTD|\$)?\s*([\d,]+(?:\.\d+)?)',money_value or '')
    if not d or not value or not account:return None
    n=amount(value[1])
    if n is None:return None
    # Never expose full account numbers through the candidate API.
    masked='****'+re.sub(r'\D','',account)[-4:]
    return dict(date=d,amount=n,currency=currency,direction=direction,masked_account=masked,event_type=event_type,reference=None,summary=event_type,balance=None,fee=None,interest=None)

def apply(result,item):
    if item:result.update(rows=[item],status='provisional',reason='forwarded_source_requires_review')
    return result
