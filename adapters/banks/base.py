"""Bank plugins return observations, never accounting entries or inferred balances."""
import re
from datetime import date
from decimal import Decimal,InvalidOperation
from .mime import sha
EXCLUDE=re.compile(r'OTP|一次性|驗證碼|動態密碼|登入通知|登錄通知|安全通知|密碼變更|行銷|優惠活動|促銷',re.I)
FINANCIAL=re.compile(r'刷退|退款|取消授權|授權取消|提款|提領|對帳單|帳單|交易|轉帳|轉入|轉出|扣款|入帳|繳款|消費|匯款|存款|帳務|薪資|利息|statement|transaction|payment',re.I)

def on(value):
    m=re.search(r'(?<!\d)(\d{3,4})[年/.-](\d{1,2})[月/.-](\d{1,2})',value)
    if not m:return None
    y,mo,d=map(int,m.groups());y=y+1911 if y<1911 else y
    try:return date(y,mo,d).isoformat()
    except ValueError:return None

def amount(value):
    try:
        result=Decimal(value.replace(',',''))
        if not result.is_finite() or result<0:return None
        return format(result,'f')
    except InvalidOperation:return None

class Bank:
    key='unknown';label='未辨識';aliases=();domains=();parser_version='inventory-v1'
    def detect(self,m):
        domain=m.get('sender','').split('@')[-1]
        return any(domain==d or domain.endswith('.'+d) for d in self.domains) or any(x.lower() in m.get('subject','').lower() for x in self.aliases)
    def parse(self,m,context):
        subject=m['subject'];text=m['text']
        kind='statement' if re.search(r'對帳單|帳單|statement',subject,re.I) else 'notification'
        product='card' if re.search(r'信用卡|刷卡|credit card',subject,re.I) else 'bank'
        period=None
        match=re.search(r'(20\d{2})[年/.-](\d{1,2})(?:月|\b)',subject)
        if match and 1<=int(match[2])<=12:period='%s-%02d'%(match[1],int(match[2]))
        if not period:
            months=('jan','feb','mar','apr','may','jun','jul','aug','sep','oct','nov','dec')
            match=re.search(r'\b('+'|'.join(months)+r')[a-z]*[ ,/-]+(20\d{2})\b',subject,re.I)
            if match:period='%s-%02d'%(match[2],months.index(match[1].lower())+1)
        return dict(bank=self.key,parser_version=self.parser_version,kind=kind,product=product,period=period,rows=[],balances=[],
                    status='missing',reason='layout_not_supported',original_date=m.get('sent_at'),source_authenticated=False)
    def validate(self,result):
        for r in result['rows']:
            if not on(r['date']) or amount(r['amount']) is None or r['currency'] not in ('TWD','USD','JPY','EUR','HKD','CNY'):raise ValueError('invalid_observation')
        return result
    def normalize(self,result):
        for n,r in enumerate(result['rows'],1):
            r.update(row_no=n,confidence=r.get('confidence','provisional'),classification=r.get('classification','unclassified'))
        return result
