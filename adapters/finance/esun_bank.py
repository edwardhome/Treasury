"""Bounded email-only daily bank notice parser. Never follows links or PDFs."""
import email,hashlib,re
from email import policy
from email.utils import parseaddr
from datetime import date
from adapters.email.base import MAX_BYTES,HTMLText,authenticated,EmailError
VERSION='esun-bank-v2'
SUBJECT='玉山網路銀行每日帳務訊息通知'

def detect(envelope,document):return envelope.get('format')=='eml' and SUBJECT in envelope.get('subject','')
def parse(document,context):
    if len(document)>MAX_BYTES:raise EmailError('email_too_large')
    from .bank_mail import parts as bounded_parts, identity
    outer=email.message_from_bytes(document,policy=policy.default);parts=list(bounded_parts(outer))
    if len(parts)>100:raise EmailError('mime_parts_limit')
    senders=set(context.get('senders',[]));forwarders=set(context.get('forwarders',[]))
    sender=lambda m:parseaddr(str(m.get('From','')))[1].lower()
    original=outer
    for part in parts:
        if part.get_content_type()=='message/rfc822':
            for child in part.get_payload():
                if SUBJECT in str(child.get('Subject','')):original=child
    direct=original is outer and sender(outer) in senders
    aligned=authenticated(outer,sender(outer))
    # Gmail reports the bank's organizational DMARC domain for this subdomain.
    if sender(outer)=='service@info.esunbank.com':aligned=aligned or authenticated(outer,'service@esunbank.com')
    trusted=bool(context.get('gmail') and direct and aligned)
    # Forwarded headers alone cannot independently authenticate the original.
    warnings=[] if trusted else ['寄件來源或轉寄原文待人工核實']
    if original is not outer and sender(outer) not in forwarders:warnings.append('外層轉寄者未核實')
    leaves=[p for p in original.walk() if p.get_content_type()=='text/html' and p.get_content_disposition()!='attachment']
    if not leaves:leaves=[p for p in original.walk() if p.get_content_type()=='text/plain' and p.get_content_disposition()!='attachment']
    tables=[];texts=[]
    for p in leaves:
        try:value=p.get_content()
        except Exception:raise EmailError('email_encoding') from None
        if p.get_content_type()=='text/html':
            h=HTMLText();h.feed(value);tables+=h.rows;texts.append(' '.join(h.text))
        else:
            texts.append(value)
            tables += [re.split(r'\t|\s*\|\s*',x.strip()) for x in value.splitlines() if '\t' in x or '|' in x]
            if not any('類別' in ' '.join(r) and '通知' in ' '.join(r) for r in tables):
                tables.append(['類別','通知訊息'])
                tables += [['帳務',line] for line in value.splitlines() if re.search(r'轉入|轉出',line) and re.search(r'\d{3,4}[年/.-]\d',line)]
    full='\n'.join(texts)
    if SUBJECT not in str(original.get('Subject','')) and SUBJECT not in full:raise EmailError('bank_subject_not_matched')
    rows=[];headers=None;unparsed=0
    for cells in tables:
        combined=' '.join(cells)
        if any('類別' in c for c in cells) and any('通知' in c for c in cells):headers=cells;continue
        if not headers:continue
        # Only table data rows with a directional transaction are candidates.
        if not re.search('轉入|轉出',combined):continue
        extracted=extract(combined)
        if extracted is None:unparsed+=1;continue
        extracted.update(row_no=len(rows)+1,category=cells[0],raw_summary=combined)
        if len(cells)==len(headers) and '帳號' in headers and '備註' in headers:
            extracted['masked_account']=cells[headers.index('帳號')]
            extracted['summary']=cells[headers.index('備註')] or cells[headers.index('通知訊息')]
        rows.append(extracted)
    declared=re.search(r'(?:共|計|合計|有)\s*(\d+)\s*筆',full)
    mismatch=bool(unparsed or (declared and int(declared.group(1))!=len(rows)))
    if mismatch:warnings.append('宣告筆數或交易列不符：整封待核')
    if not rows:warnings.append('未辨識交易版型，不推測流水')
    return dict(parser_version=VERSION,source_id='esun-original:'+identity(original)[0],original_id=identity(original)[0],content_hash=identity(original)[1],envelope_id=context.get('source_id'),sha256=hashlib.sha256(document).hexdigest(),source_type='notification',institution='玉山銀行',product='存款',received_at=context.get('received_at'),period=None,rows=rows,trusted=trusted,blocked=mismatch or not rows,warnings=warnings,opening=None,closing=None,complete=False)

def extract(value):
    direction=re.search(r'轉(入|出)',value)
    dates=re.search(r'(?<!\d)(\d{3,4})[年/.-](\d{1,2})[月/.-](\d{1,2})日?',value)
    if not direction or not dates:return None
    if re.search(r'\b(?:USD|JPY|EUR|CNY|HKD)\b|美元|日圓|歐元|人民幣|港幣',value,re.I):return None
    y,m,d=map(int,dates.groups());y=y+1911 if y<1911 else y
    try:on=date(y,m,d).isoformat()
    except ValueError:return None
    # Currency-qualified amounts only: never interpret an account number as money.
    amount=re.search(r'(?:新[臺台]幣|[臺台]幣|TWD|NTD|NT\$)\s*([\d,]+(?:\.\d+)?)',value,re.I)
    if not amount:amount=re.search(r'(?:金額[:：]?\s*)([\d,]+(?:\.\d+)?)\s*元',value)
    if not amount or not re.fullmatch(r'(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?',amount.group(1)):return None
    mask=re.search(r'[\d*XxＯ○●-]*[*XxＯ○●]+[\d*XxＯ○●-]*',value)
    summary='不限用途' if '不限用途' in value else re.sub(r'\s+',' ',value).strip()
    return dict(date=on,direction='in' if direction.group(1)=='入' else 'out',currency='TWD',amount=amount.group(1).replace(',',''),summary=summary,masked_account=mask.group(0) if mask else None,counterparty=None,balance=None,interest=None,fee=None)
