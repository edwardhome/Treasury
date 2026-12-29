"""Bounded MIME parsing; no links, scripts, external images or attachments executed."""
import email, re, hashlib
from email import policy
from email.utils import parseaddr
from html.parser import HTMLParser

MAX_BYTES = 5 * 1024 * 1024
class EmailError(Exception):
    def __init__(self, category): self.category=category; super().__init__(category)

class HTMLText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True);self.text=[];self.rows=[];self.stack=[];self.cell=None;self.skip=0
    def handle_starttag(self,tag,attrs):
        if tag in ('script','style'):self.skip+=1
        if tag=='tr':self.stack.append([])
        if tag in ('td','th'):self.cell=[]
        if tag in ('br','p','tr','div'):self.text.append('\n')
    def handle_endtag(self,tag):
        if tag in ('script','style'):self.skip=max(0,self.skip-1)
        if tag in ('td','th') and self.cell is not None:
            if self.stack:self.stack[-1].append(' '.join(' '.join(self.cell).split()))
            self.cell=None
        if tag=='tr' and self.stack:
            row=self.stack.pop()
            if row:self.rows.append(row)
    def handle_data(self,data):
        if self.skip:return
        self.text.append(data)
        if self.cell is not None:self.cell.append(data)

def address(msg):return parseaddr(str(msg.get('From','')))[1].lower()
def authenticated(msg, sender):
    # Only a directly retrieved Gmail message may use Google's first result.
    auth=msg.get_all('Authentication-Results',[])
    if not auth:return False
    first=str(auth[0]);domain=sender.rsplit('@',1)[-1]
    return bool(re.match(r'\s*mx\.google\.com;',first) and re.search(r'dmarc=pass\b',first) and re.search(r'header\.from='+re.escape(domain)+r'(?:[;\s]|$)',first))

def unpack(raw, approved_forwarders=(), gmail=False):
    if len(raw)>MAX_BYTES:raise EmailError('email_too_large')
    outer=email.message_from_bytes(raw,policy=policy.default)
    parts=list(outer.walk())
    if len(parts)>100:raise EmailError('mime_parts_limit')
    original=outer
    for part in parts:
        if part.get_content_type()=='message/rfc822':
            for child in part.get_payload():
                if address(child)=='esun@esunsec.com.tw':original=child
    outer_sender=address(outer);direct=original is outer and outer_sender=='esun@esunsec.com.tw'
    outer_ok=gmail and authenticated(outer,outer_sender)
    trusted=bool(direct and outer_ok)
    reason=None if trusted else 'forwarded_original_requires_review'
    if not direct and outer_sender not in set(approved_forwarders):reason='forwarder_not_approved'
    texts=[];tables=[]
    # Prefer HTML once, avoiding duplicate multipart/alternative rows.
    leaves=[p for p in original.walk() if p.get_content_type()=='text/html']
    if not leaves:leaves=[p for p in original.walk() if p.get_content_type()=='text/plain']
    for part in leaves:
        try:content=part.get_content()
        except (UnicodeError,LookupError):raise EmailError('email_encoding') from None
        if part.get_content_type()=='text/html':
            h=HTMLText();h.feed(content);texts.append(' '.join(h.text));tables.extend(h.rows)
        else:texts.append(content)
    text=' '.join(' '.join(texts).split())
    original_ok=address(original)=='esun@esunsec.com.tw'
    # Inline forwards have no independently preserved message headers.
    if not original_ok and 'esun@esunsec.com.tw' not in text.lower():raise EmailError('unrelated_email')
    return dict(text=text,tables=tables,subject=str(original.get('Subject','')),trusted=trusted,
                verification=reason,outer_authenticated=outer_ok,original_sender_matched=original_ok,
                raw_sha256=hashlib.sha256(raw).hexdigest())
