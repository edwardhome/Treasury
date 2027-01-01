"""Bounded, offline mail decoding. Never loads links or executes mail content."""
import email,hashlib,re
from email import policy
from email.utils import parseaddr,parsedate_to_datetime
from email.header import decode_header,make_header
from adapters.email.base import HTMLText,EmailError
class Links(HTMLText):
    def __init__(self):super().__init__();self.links=[];self.anchor=None
    def handle_starttag(self,tag,attrs):
        super().handle_starttag(tag,attrs)
        if tag=='a':self.anchor=[dict(attrs).get('href',''),[]]
    def handle_data(self,data):
        super().handle_data(data)
        if self.anchor is not None:self.anchor[1].append(data)
    def handle_endtag(self,tag):
        super().handle_endtag(tag)
        if tag=='a' and self.anchor is not None:
            if self.anchor[0].startswith(('https://','http://')):self.links.append(''.join(self.anchor[1]))
            self.anchor=None

MAX_RAW=25*1024*1024
MAX_ATTACHMENT=10*1024*1024
MAX_DECODED=40*1024*1024

def sha(raw):return hashlib.sha256(raw).hexdigest()
def decode(part):
    raw=part.get_payload(decode=True) or b''
    for charset in [part.get_content_charset(),'utf-8','cp950','big5']:
        if not charset:continue
        try:return raw.decode(charset)
        except (LookupError,UnicodeError):pass
    raise EmailError('unsupported_text_encoding')

def date_header(value):
    try:return parsedate_to_datetime(value).isoformat()
    except (ValueError,TypeError,OverflowError):return None

def headers(message):
    result={}
    for key,value in message.raw_items():
        try:value=str(make_header(decode_header(value)))
        except (ValueError,UnicodeError,LookupError):value=str(value)
        result.setdefault(key.lower(),value)
    return result

def source_bytes(message):
    # Only the legacy daily adapter needs a serialized inner message. Avoid
    # re-folding malformed-but-readable address headers in unrelated banks.
    if '玉山網路銀行每日帳務訊息通知' not in str(message.get('Subject','')):return None
    try:return message.as_bytes(policy=policy.compat32)
    except (ValueError,UnicodeError):return None

def unpack(raw):
    if len(raw)>MAX_RAW:raise EmailError('email_too_large')
    # Reject oversized MIME trees before the standard parser builds objects.
    if len(re.findall(br'(?im)^content-type\s*:',raw))>150:raise EmailError('mime_parts_limit')
    root=email.message_from_bytes(raw,policy=policy.default);budget=[0,0];messages=[];attachments=[]
    def visit(m,depth=0,entry=None):
        budget[0]+=1
        if depth>10:raise EmailError('mime_depth_limit')
        if budget[0]>150:raise EmailError('mime_parts_limit')
        hs=headers(m)
        if hs.get('from') or hs.get('subject'):
            entry=dict(sender=parseaddr(hs.get('from',''))[1].lower(),subject=hs.get('subject',''),message_id=hs.get('message-id','').strip(),sent_at=date_header(hs.get('date','')),texts=[],tables=[],links=[],attachments=[],raw=source_bytes(m))
            messages.append(entry)
        if m.is_multipart():
            for child in m.get_payload():visit(child,depth+1,entry)
            return
        data=m.get_payload(decode=True) or b'';budget[1]+=len(data)
        if budget[1]>MAX_DECODED:raise EmailError('mime_decoded_limit')
        name=m.get_filename() or '';kind=m.get_content_type()
        if name.lower().endswith('.eml') or kind=='message/rfc822':
            if len(data)>MAX_ATTACHMENT:raise EmailError('attachment_too_large')
            visit(email.message_from_bytes(data,policy=policy.default),depth+1,entry);return
        if entry is None:return
        if kind in ('text/plain','text/html') and m.get_content_disposition()!='attachment':
            value=decode(m)
            if kind=='text/html':
                h=Links();h.feed(value);entry['texts'].append((kind,' '.join(h.text)));entry['tables']+=h.rows;entry['links']+=h.links
            else:entry['texts'].append((kind,value))
        elif data:
            a=dict(sha256=sha(data),bytes=len(data),mime=kind,pdf=data.startswith(b'%PDF-'),data=data,
                   status='attachment_too_large' if len(data)>MAX_ATTACHMENT else 'saved',archive=data.startswith((b'PK\x03\x04',b'\x1f\x8b')))
            attachments.append(a);entry['attachments'].append(a)
    visit(root)
    for m in messages:
        texts=m.pop('texts');preferred=[t for k,t in texts if k=='text/html']
        # Re-read plain only when no HTML, without duplicating alternatives.
        if not preferred:
            # The list was consumed above; retained separately by visit below.
            preferred=[t for k,t in texts if k=='text/plain']
        m['text']='\n'.join(preferred)
    # Inline manual forwards have weaker provenance; retain that distinction.
    forwarded=[]
    for m in messages:
        text=m['text']
        sender=re.search(r'(?:^|\n)\s*(?:From|寄件者|寄件人|发件人)[:：]\s*(.+)',text,re.I)
        subject=re.search(r'(?:^|\n)\s*(?:Subject|主旨|主题)[:：]\s*(.+)',text,re.I)
        sent=re.search(r'(?:^|\n)\s*(?:Date|日期|寄件日期|寄送時間)[:：]\s*(.+)',text,re.I)
        if sender and subject:
            forwarded.append(dict(m,sender=parseaddr(sender[1])[1].lower(),subject=subject[1].strip(),message_id='',sent_at=date_header(sent[1]) if sent else None,inline_forward=True))
    return messages+forwarded,attachments
