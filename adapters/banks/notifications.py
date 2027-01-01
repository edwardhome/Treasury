"""Conservative notification patches; no amount-only matching or balance inference."""
import re
from .base import on,amount
from .labelled import field

CURRENCIES={'新臺幣':'TWD','新台幣':'TWD','台幣':'TWD','臺幣':'TWD','NT$':'TWD','NTD':'TWD','美元':'USD','美金':'USD','人民幣':'CNY','日圓':'JPY','日幣':'JPY','歐元':'EUR','港幣':'HKD'}
def value(text,*labels):
    for label in labels:
        match=re.search(r'(?:^|\n)\s*'+re.escape(label)+r'\s*[:：]\s*([^\r\n]+)',text)
        if match:return match[1].strip()
        m=re.search(r'(?:^|\n)\s*'+re.escape(label)+r'\s*(?:\n\s*|[ \t]+)([^\r\n]+)',text)
        if m:return m[1].strip()
    return None

def money_value(v,default=None):
    v=v or '';currency=next((c for c in ('TWD','USD','JPY','EUR','HKD','CNY') if re.search(r'\b'+c+r'\b',v)),None)
    currency=currency or next((c for t,c in CURRENCIES.items() if t in v),default)
    m=re.search(r'(?<![\d.])([\d,]+(?:\.\d+)?)(?:\s*元)?',v)
    return (amount(m[1]),currency) if m and currency else (None,None)

def make(date_value,money,account,event,direction,default=None):
    date_value=re.sub(r'\s+','',date_value or '');d=on(date_value);n,c=money_value(money,default)
    if not d or n is None:return None
    masked='****'+re.sub(r'\D','',account)[-4:] if account and re.search(r'\d',account) else None
    return dict(date=d,amount=n,currency=c,direction=direction,masked_account=masked,event_type=event,reference=None,summary=event,balance=None,fee=None,interest=None,confidence='pending' if event=='card_authorization' else 'provisional')

def patch(result,m):
    """Only explicit event labels; boilerplate refund warnings are not refunds."""
    if result['rows'] or result['kind']=='statement':return result
    subject=m['subject'];t=m['text'];event=None;direction='out';item=None
    outcome=value(t,'交易結果','轉帳結果')
    if outcome and re.search(r'失敗|拒絕',outcome):return result
    if re.search(r'交易失敗|扣款失敗|交易拒絕|declined',subject,re.I):return result
    if result['bank']=='taishin' and '外幣轉帳/換匯交易成功通知' in subject:
        outgoing=make(value(t,'交易時間'),value(t,'轉出金額'),value(t,'轉出帳號'),'bank_fx_notification','out')
        incoming=make(value(t,'交易時間'),value(t,'轉入金額'),value(t,'轉入帳號'),'bank_fx_notification','in')
        if outgoing and incoming:
            for r in (outgoing,incoming):r.update(reference=value(t,'交易序號'),transfer_reference=value(t,'交易序號'),classification='currency_exchange')
            result.update(rows=[outgoing,incoming],status='provisional',reason='forwarded_source_requires_review',product='bank')
        return result
    if result['bank']=='taishin' and '台新Pay' in subject and '交易成功' in subject:
        tool=value(t,'支付工具') or ''
        kind='card_authorization' if '信用卡' in tool else 'bank_payment_notification' if '帳戶' in tool else None
        item=make(value(t,'交易時間'),value(t,'交易金額'),None,kind,'out') if kind else None
        if item:
            item['reference']=value(t,'訂單編號');result.update(rows=[item],status='provisional',reason='forwarded_source_requires_review',product='card' if kind.startswith('card_') else 'bank')
        return result
    if re.search(r'取消授權|授權取消',subject):event='card_authorization_cancel';direction='none'
    elif re.search(r'刷退|退款',subject):event='card_refund';direction='in'
    elif re.search(r'信用卡.*繳款.*(?:入帳|成功)',subject):event='card_payment';direction='in'
    elif re.search(r'刷卡|大筆消費|網路消費|即時消費',subject):event='card_authorization'
    elif re.search(r'轉帳|轉入|轉出|扣款|提款|提領|儲值|入帳',subject):
        event='bank_transfer_notification';direction='in' if re.search(r'轉入|入帳',subject) else 'out'
    if not event:return result
    account=value(t,'轉出帳號' if direction=='out' else '轉入帳號','扣款帳號','存款帳號','帳號','卡號末四碼','消費卡號末四碼','卡號末4碼','卡號')
    d=value(t,'交易日期','交易時間','消費日期','入帳日期','繳款日期','轉出時間')
    mv=value(t,'交易金額','轉帳金額','轉出金額','轉帳金額(含手續費)','授權金額','消費金額','繳款金額','入帳金額','扣款金額')
    # Real HTML tables have separate label/value lines; explicit TWD wording is required.
    item=make(d,mv,account,event,direction,'TWD' if '臺幣轉帳' in subject else None)
    if not item and result['bank']=='hsbc' and event=='card_authorization':
        match=re.search(r'末四碼\s*(\d{4})[，,]?\s*於\s*(\d{4}/\d{2}/\d{2})[^\r\n<>]*<([^<>]+)>\s*([\d,]+(?:\.\d+)?)\s*元',t)
        if match:item=make(match[2],match[3]+' '+match[4],match[1],event,direction)
    if not item and result['bank']=='sinopac' and event=='card_authorization':
        match=re.search(r'末四碼\s*(\d{4})\s*於\s*(\d{4}-\d{2}-\d{2})\s+\d{2}:\d{2}\s*消費\s*([^，,\r\n]+)',t)
        if match:item=make(match[2],match[3],match[1],event,direction)
    if not item and event=='card_payment' and result['bank'] in ('hsbc','sinopac'):
        date_match=re.search(r'\d{4}/\d{2}/\d{2}',t)
        if result['bank']=='hsbc':match=re.search(r'<([^<>]+)>\s*([\d,]+(?:\.\d+)?)\s*元',t)
        else:match=re.search(r'(台幣)\s*(?:繳款\s*)?([\d,]+(?:\.\d+)?)',t[date_match.end():].splitlines()[0] if date_match else '')
        if date_match and match:item=make(date_match[0],match[1]+' '+match[2],None,event,'in')
    if result['bank']=='line' and '帳戶提領交易成功' in subject:
        # Wallet withdrawal goes INTO the bank; do not treat it as ATM cash withdrawal.
        match=re.search(r'LINE\s*Bank[^\r\n:：]*[:：]\s*(\d{5})\b',t,re.I)
        item=make(value(t,'交易時間'),value(t,'交易金額'),match[1] if match else None,'wallet_transfer_notification','in','TWD')
    if item:
        item['reference']=value(t,'交易序號','交易編號','授權碼')
        item['related_reference']=value(t,'原交易編號','原授權碼')
        item['transfer_reference']=value(t,'轉帳識別碼')
        item['classification']='card_payment' if event=='card_payment' else 'unclassified'
        result.update(rows=[item],status='provisional',reason='forwarded_source_requires_review',product='card' if event.startswith('card_') else 'bank')
    return result
