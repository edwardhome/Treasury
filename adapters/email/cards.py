"""Conservative labelled card mail parser; unknown bank layouts stay evidence only."""
import email,hashlib,re
from email import policy
from datetime import date
from .base import HTMLText,authenticated,address,MAX_BYTES,EmailError
from adapters.finance.bank_mail import parts
VERSION='labelled-card-v1'
AMOUNT=r'(?:0|[1-9]\d*|[1-9]\d{0,2}(?:,\d{3})+)(?:\.\d{1,4})?'
KEYWORDS=('信用卡','刷卡','電子帳單','繳款通知','消費通知')

def parse(raw,senders=(),forwarders=(),gmail=False,verified_templates=()):
    if len(raw)>MAX_BYTES:raise EmailError('email_too_large')
    outer=email.message_from_bytes(raw,policy=policy.default);all_parts=list(parts(outer));candidates=[p for p in all_parts if address(p) in senders and any(k in str(p.get('Subject','')) for k in KEYWORDS)]
    original=candidates[0] if len(candidates)==1 else outer
    leaves=[p for p in parts(original) if p.get_content_type()=='text/plain']
    if not leaves:leaves=[p for p in parts(original) if p.get_content_type()=='text/html']
    texts=[]
    for p in leaves:
        content=p.get_content()
        if p.get_content_type()=='text/html':
            h=HTMLText();h.feed(content);content=''.join(h.text)
        texts.append(content)
    body='\n'.join(texts);subject=str(original.get('Subject',''));sender=address(original)
    def field(label):
        m=re.search(r'(?:^|[\n;；])\s*(?:'+label+r')\s*[:：]\s*([^\n;；]+)',body);return m.group(1).strip() if m else None
    kind='statement' if '帳單' in subject else 'payment' if '繳款' in subject else 'charge' if '入帳' in subject else 'authorization'
    card=field('卡號末四碼');currency=field('幣別');ref=field('交易序號|授權碼');on=field('入帳日期|交易日期');amount=field('本期應繳總額' if kind=='statement' else '繳款金額' if kind=='payment' else '交易金額|消費金額');period=field('帳單期間')
    reasons=[]
    if len(candidates)!=1:reasons.append('原始銀行寄件者尚未確認')
    trusted=bool(gmail and original is outer and sender in senders and authenticated(outer,sender) and VERSION in verified_templates)
    if not trusted:reasons.append('寄件來源或銀行格式待驗證')
    if not card or not re.fullmatch(r'\d{4}',card):reasons.append('卡號末四碼待補')
    if not currency or not re.fullmatch(r'[A-Z]{3}',currency):reasons.append('幣別待補')
    if not amount or not re.fullmatch(AMOUNT,amount):reasons.append('金額待補')
    try:date.fromisoformat(on or '')
    except ValueError:reasons.append('日期待補或無效')
    if kind in ('charge','authorization','payment') and not ref:reasons.append('穩定交易識別待補')
    if kind=='statement' and not period:reasons.append('帳單期間待補')
    if any(p.get_filename() for p in parts(original)):reasons.append('附件格式需另核對，未從附件推算交易')
    content=hashlib.sha256((subject+'\n'+body).encode()).hexdigest();original_id=hashlib.sha256(str(original.get('Message-ID',content)).encode()).hexdigest()
    key=hashlib.sha256(repr([sender,card,currency,'transaction' if kind in ('charge','authorization') else kind,ref or period or original_id]).encode()).hexdigest()
    return dict(parser=VERSION,original_id=original_id,content_hash=content,transaction_key=key,sender=sender,card_last4=card,currency=currency,kind=kind,reference=ref,date=on,amount=amount.replace(',','') if amount and re.fullmatch(AMOUNT,amount) else None,merchant=field('商店|特店名稱'),period=period,due_date=field('繳款截止日'),trusted=trusted,reasons=reasons)
