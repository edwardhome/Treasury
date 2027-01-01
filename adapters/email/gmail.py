"""Gmail GET-only adapter. OAuth refresh only writes the local private token."""
import base64,json,os,tempfile,re,time
from pathlib import Path
from .base import EmailError,MAX_BYTES
READONLY='https://www.googleapis.com/auth/gmail.readonly'
SUBJECTS=('股票e指存','成交回報','交易明細')

def secure(path,directory=False):
    p=Path(path)
    if p.is_symlink() or not p.exists() or p.stat().st_uid!=os.getuid() or p.stat().st_mode&0o077 or (p.is_dir() != directory):raise EmailError('gmail_private_permissions')
    return p

class Gmail:
    def __init__(self,config_dir,session=None):
        self.root=secure(config_dir,True);self.token=secure(self.root/'token.json')
        if session:self.session=session;self.credentials=None;return
        try:
            from google.oauth2.credentials import Credentials
            from google.auth.transport.requests import Request,AuthorizedSession
            info=json.loads(self.token.read_text())
            if set(info.get('scopes',[]))!={READONLY}:raise EmailError('gmail_readonly_scope_required')
            if info.get('token_uri')!='https://oauth2.googleapis.com/token':raise EmailError('gmail_token_endpoint')
            self.credentials=Credentials.from_authorized_user_info(info)
            if not self.credentials.valid:self.credentials.refresh(Request())
            self.session=AuthorizedSession(self.credentials);self.save_token()
        except EmailError:raise
        except Exception:raise EmailError('gmail_oauth_unavailable') from None
    def save_token(self):
        if not self.credentials:return
        fd,name=tempfile.mkstemp(prefix='.token-',dir=str(self.root))
        try:
            with os.fdopen(fd,'w') as f:f.write(self.credentials.to_json());f.flush();os.fsync(f.fileno())
            os.replace(name,str(self.token))
        finally:
            if os.path.exists(name):os.unlink(name)
    def get(self,path,params=None):
        if not re.fullmatch(r'(profile|history|messages|messages/[A-Za-z0-9_-]+)',path):raise EmailError('gmail_query_path')
        for attempt in range(3):
            try:r=self.session.get('https://gmail.googleapis.com/gmail/v1/users/me/'+path,params=params,timeout=30)
            except Exception:raise EmailError('gmail_transport') from None
            limited=False
            if r.status_code==403:
                try:limited=any(e.get('reason') in ('rateLimitExceeded','userRateLimitExceeded') for e in r.json().get('error',{}).get('errors',[]))
                except Exception:pass
            if limited:raise EmailError('gmail_rate_limited')
            if r.status_code in (429,500,502,503,504) and attempt<2:time.sleep(2**attempt);continue
            if path=='history' and r.status_code==404:raise EmailError('gmail_history_expired')
            if r.status_code!=200:raise EmailError('gmail_query_rejected')
            try:data=r.json()
            except Exception:raise EmailError('gmail_response_invalid') from None
            self.save_token();return data
    def messages(self,approved_forwarders=(),query_window='newer_than:7d'):
        if not re.fullmatch(r'newer_than:\d+d',query_window):raise EmailError('gmail_window_invalid')
        # Metadata filtering precedes raw download. No unread filter or label changes.
        senders=['esun@esunsec.com.tw']+list(approved_forwarders)
        if any(not re.fullmatch(r'[A-Za-z0-9_.+@-]+',s) for s in senders):raise EmailError('gmail_sender_invalid')
        query=query_window+' {'+' '.join('subject:'+s for s in SUBJECTS)+'} {'+' '.join('from:'+s for s in senders)+'}'
        page=None;seen=set()
        for _ in range(20):
            args={'q':query,'maxResults':100}
            if page:args['pageToken']=page
            batch=self.get('messages',args)
            for row in batch.get('messages',[]):
                mid=row['id']
                if mid in seen:continue
                seen.add(mid)
                meta=self.get('messages/'+mid,{'format':'metadata','metadataHeaders':['From','Subject']})
                hs={x['name'].lower():x['value'] for x in meta.get('payload',{}).get('headers',[])}
                from email.utils import parseaddr
                if parseaddr(hs.get('from',''))[1].lower() not in senders or not any(s in hs.get('subject','') for s in SUBJECTS):continue
                yield mid
            page=batch.get('nextPageToken')
            if not page:return
        raise EmailError('gmail_pagination_limit')
    def raw(self,mid,max_bytes=MAX_BYTES):
        data=self.get('messages/'+mid,{'format':'raw'})
        if data.get('sizeEstimate',0)>max_bytes:raise EmailError('email_too_large')
        try:raw=base64.urlsafe_b64decode(data['raw']+'===')
        except Exception:raise EmailError('gmail_response_invalid') from None
        if len(raw)>max_bytes:raise EmailError('email_too_large')
        return raw
