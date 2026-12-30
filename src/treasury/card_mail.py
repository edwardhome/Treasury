"""Card evidence deduplication and optional cutover-controlled finance posting."""
import hashlib,json,os
from pathlib import Path
from email.utils import parseaddr
from .paths import check_path
from .storage import connect
from .sync_core import FileLock,LedgerError,now
from .fin_core import prepare,approve,facts
from .model import day,number
from adapters.email.cards import parse,KEYWORDS

def merge(state,mid,record):
    if mid in state['messages']:return 'duplicate_message'
    key=record['transaction_key'];old=state['records'].get(key);state['messages'][mid]=key
    originals=state.setdefault('originals',{});original=originals.get(record['original_id'])
    if original and original['content_hash']!=record['content_hash']:
        record['conflict']=True;record['reasons'].append('同一原信識別內容衝突')
        prior=state['records'].get(original['key'])
        if prior:prior['conflict']=True;prior['reasons'].append('同一原信識別內容衝突')
    else:originals[record['original_id']]={'content_hash':record['content_hash'],'key':key}
    if old:
        conflict=any(old.get(k)!=record.get(k) for k in ('amount','currency','card_last4','reference'))
        if old['kind']==record['kind'] and old.get('date')!=record.get('date'):conflict=True
        if conflict:old['conflict']=True;old['reasons']=list(set(old['reasons']+['同一交易識別內容衝突']));return 'conflict'
        if old['kind']=='authorization' and record['kind']=='charge':state['records'][key]=record;return 'settled_revision'
        return 'duplicate_transaction'
    state['records'][key]=record;return 'new'

def posting(db,record,cfg):
    # Bills and payment notices are evidence: a bill is not a second expense,
    # and a payment must come from the existing bank ledger, never from this mail.
    if record['kind']!='charge':return 'evidence_only'
    if record.get('conflict') or record['reasons'] or not record['trusted']:return 'review'
    mapping=cfg.get('card_map',{}).get(record['sender']+':'+record['card_last4'])
    if not mapping or not mapping.get('verified') or not mapping.get('cutover'):return 'mapping_required'
    on=day(record['date']);cutover=day(mapping['cutover'])
    if on<=cutover:return 'opening_covered'
    number(record['amount']);reference='card:'+record['transaction_key']
    if any(r.get('source_reference')==reference for r in facts(db,mapping['owner_id'])):return 'already_posted'
    if not cfg.get('auto_post',False):return 'ready_for_review'
    event=dict(kind='card_charge',event_id=reference,owner_id=mapping['owner_id'],date=on,bank_date=on,currency=record['currency'],card_id=mapping['card_id'],amount=record['amount'],category='purchase',source_reference=reference)
    batch=prepare(db,[event]);approve(db,batch['batch_id'],batch['content_hash']);return 'posted'

def root(paths):
    p=paths.output(paths.imports/'card-email');p.mkdir(mode=0o700,exist_ok=True);return p

def read_state(paths):
    p=paths.imports/'card-email/state.json'
    if not p.exists():return {'messages':{},'records':{}}
    check_path(p,False);return json.loads(p.read_text())

def write(path,data):
    tmp=path.with_suffix('.tmp');tmp.write_text(json.dumps(data,ensure_ascii=False));tmp.chmod(0o600);os.replace(tmp,path)

def poll(paths,client=None):
    from adapters.email.gmail import Gmail
    file=paths.config/'card-email.json';check_path(file,False);cfg=json.loads(file.read_text());client=client or Gmail(paths.config/'gmail')
    with FileLock(paths.state/'card-email.lock'):
        state=read_state(paths);senders=cfg.get('senders',[]);forwarders=cfg.get('forwarders',[]);counts={};page=None;fetched=[];candidates=0
        for _ in range(5):
            query={'q':'newer_than:30d {'+' '.join('subject:'+k for k in KEYWORDS)+'}','maxResults':100}
            if page:query['pageToken']=page
            batch=client.get('messages',query)
            for item in batch.get('messages',[]):
                mid=item['id']
                if mid in state['messages']:continue
                meta=client.get('messages/'+mid,{'format':'metadata','metadataHeaders':['From','Subject']});headers={h['name'].lower():h['value'] for h in meta.get('payload',{}).get('headers',[])}
                if not any(k in headers.get('subject','') for k in KEYWORDS):continue
                candidates+=1
                if parseaddr(headers.get('from',''))[1].lower() not in senders+forwarders:
                    counts['sender_configuration_required']=counts.get('sender_configuration_required',0)+1;continue
                raw=client.raw(mid)
                try:record=parse(raw,senders,forwarders,True,cfg.get('verified_templates',[]))
                except Exception:counts['parse_error']=counts.get('parse_error',0)+1;continue
                fetched.append((mid,raw,record))
            page=batch.get('nextPageToken')
            if not page:break
        with FileLock(paths.lock):
            db=connect(paths.db)
            try:
                for mid,raw,record in fetched:
                    checksum=hashlib.sha256(raw).hexdigest();dest=root(paths)/(checksum+'.eml')
                    if not dest.exists():dest.write_bytes(raw);dest.chmod(0o600)
                    record['raw_sha256']=checksum;result=merge(state,mid,record);counts[result]=counts.get(result,0)+1
                for record in state['records'].values():
                    record['posting_status']=posting(db,record,cfg)
                    record['reconciliation']=reconcile(db,record,cfg)
                write(root(paths)/'state.json',state)
            finally:db.close()
        status=dict(status='ok',checked_at=now(),candidates=candidates,messages=len(state['messages']),records=len(state['records']),counts=counts,truncated=bool(page),auto_post=bool(cfg.get('auto_post')),pending=sum(r.get('posting_status') in ('review','mapping_required','ready_for_review') for r in state['records'].values()),note='目前尚無信用卡樣本；來源與格式需先驗證' if not state['records'] else '帳單及繳款通知只供核對，不重複產生費用或存款異動')
        write(paths.state/'card-email-status.json',status);return status

def summary(paths):
    file=paths.state/'card-email-status.json'
    if not file.exists():return None
    check_path(file,False);status=json.loads(file.read_text());state=read_state(paths)
    status['items']=[{k:r.get(k) for k in ('kind','card_last4','date','amount','currency','period','posting_status','reasons','reconciliation')} for r in list(state['records'].values())[-100:]]
    return status


def reconcile(db,record,cfg):
    mapping=cfg.get('card_map',{}).get(str(record.get('sender'))+':'+str(record.get('card_last4')))
    if not mapping or not mapping.get('verified'):return {'status':'卡片對應待確認'}
    if not record.get('date') or not record.get('amount'):return {'status':'日期或金額待確認'}
    try:on=day(record['date']);amount=number(record['amount'])
    except LedgerError:return {'status':'日期或金額待確認'}
    owner=mapping['owner_id'];card=mapping['card_id'];currency=record['currency']
    if record['kind']=='statement':
        entries=db.execute("SELECT j.amount FROM fin_entries j JOIN fin_events e USING(event_id) WHERE e.owner_id=? AND j.currency=? AND e.bank_date<=? AND (j.category=? OR j.category LIKE ?)",(owner,currency,on,'card:'+card,'card:'+card+':%')).fetchall()
        if not entries:return {'status':'帳本交易覆蓋待補','statement_amount':str(amount),'ledger_balance':None}
        balance=-sum((number(r[0],signed=True) for r in entries),number('0'));difference=amount-balance
        return {'status':'金額一致' if not difference and mapping.get('statement_coverage_confirmed') else '期間覆蓋或差額待核','statement_amount':str(amount),'ledger_balance':str(balance),'difference':str(difference)}
    if record['kind']=='payment':
        matches=[r for r in facts(db,owner,on=on) if r.get('card_id')==card and r.get('currency')==currency and r.get('amount')==record['amount'] and r.get('bank_date')==on and (r['kind']=='card_payment' or r['kind']=='bank_cash' and r.get('classification')=='card_payment')]
        return {'status':'找到銀行繳款候選，待核對' if matches else '等待銀行實際扣款','candidate_count':len(matches),'cash_posted_by_email':False}
    return {'status':'僅授權通知，不列卡債' if record['kind']=='authorization' else '依入帳通知及穩定交易識別去重'}
