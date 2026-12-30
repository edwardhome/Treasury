"""Bounded original-email selection and PDF inspection. No remote content fetches."""
import email,hashlib
from email import policy
from email.utils import parseaddr
from io import BytesIO
from adapters.email.base import EmailError,MAX_BYTES
DAILY='玉山網路銀行每日帳務訊息通知'
STATEMENT='綜合對帳單'


def parts(message,depth=0,counter=None):
    counter=[0] if counter is None else counter
    if depth>10:raise EmailError('mime_depth_limit')
    counter[0]+=1
    if counter[0]>100:raise EmailError('mime_parts_limit')
    yield message
    payload=message.get_payload()
    if isinstance(payload,list):
        for child in payload:
            yield from parts(child,depth+1,counter)


def original(raw):
    if len(raw)>MAX_BYTES:raise EmailError('email_too_large')
    outer=email.message_from_bytes(raw,policy=policy.default)
    candidates=[]
    for p in parts(outer):
        subject=str(p.get('Subject',''));sender=parseaddr(str(p.get('From','')))[1].lower()
        if (DAILY in subject and sender=='service@info.esunbank.com') or (STATEMENT in subject and sender=='estatement@esunbank.com'):
            candidates.append(p)
    if not candidates:raise EmailError('bank_original_headers_unverified')
    if len(candidates)>1:raise EmailError('bank_multiple_originals')
    return outer,candidates[0]


def identity(message):
    mid=str(message.get('Message-ID','')).strip()
    # MIME alternatives are not duplicate transactions; body digest also detects ID conflicts.
    bodies=[]
    for p in parts(message):
        if not p.is_multipart():bodies.append((p.get_content_type(),hashlib.sha256(p.get_payload(decode=True) or b'').hexdigest()))
    content=hashlib.sha256(repr(bodies).encode()).hexdigest()
    return hashlib.sha256(mid.encode()).hexdigest() if mid else content,content


def pdf_status(raw,password=None):
    result=dict(bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest(),header='valid' if raw.startswith(b'%PDF-') else 'invalid',decrypt='not_checked',fields='not_parsed')
    if result['header']!='valid':return result
    try:
        from pypdf import PdfReader
    except ImportError:
        result['decrypt']='password_required' if b'/Encrypt' in raw and not password else 'pdf_reader_unavailable'
        return result
    try:
        reader=PdfReader(BytesIO(raw))
        if reader.is_encrypted:
            if not password:result['decrypt']='password_required';return result
            if not reader.decrypt(password):result['decrypt']='password_rejected';return result
        result['decrypt']='ok';result['pages']=len(reader.pages)
        # Decryption is separate from validated bank field extraction.
        result['fields']='bank_layout_unverified'
    except Exception:result['decrypt']='invalid_pdf'
    return result


def statement(raw,context,password=None):
    outer,m=original(raw)
    if STATEMENT not in str(m.get('Subject','')):raise EmailError('bank_statement_subject')
    oid,content=identity(m);attachments=[]
    for p in parts(m):
        name=p.get_filename() or '';data=p.get_payload(decode=True)
        if data and (name.lower().endswith('.pdf') or data.startswith(b'%PDF-')):
            attachments.append(dict(pdf_status(data,password),mime=p.get_content_type()))
    return dict(parser_version='esun-bank-statement-v1',source_id='esun-original:'+oid,original_id=oid,content_hash=content,
                sha256=hashlib.sha256(raw).hexdigest(),source_type='statement',institution='玉山銀行',product='存款',
                received_at=context.get('received_at'),period=None,rows=[],trusted=False,blocked=True,
                warnings=['PDF 解密及欄位驗證分開；未解析不代表無流水'],opening=None,closing=None,complete=False,attachments=attachments)
