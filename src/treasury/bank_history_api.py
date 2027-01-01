"""Authenticated archive controls; review marks evidence only, never posts money."""
import json,os,subprocess,sys
from pathlib import Path
from .review_editor import authorize,ReviewError
from .sync_core import FileLock,LedgerError,now
from .bank_history import load,summary,root,write
from adapters.banks import PLUGINS

def response(paths,scope,method,authorization,raw=b''):
    try:
        authorize(paths,authorization)
        if scope!='all':raise ReviewError('scope_not_allowed',403)
        index=load(paths)
        if method=='GET':
            data=summary(paths);data['sources']=[dict(source_id=k,bank=s['bank'],kind=s['kind'],status=s['status'],reason=s['reason'],content_hash=s['content_hash'],period=s.get('period'),original_date=s.get('original_date'),rows=[{f:r.get(f) for f in ('candidate_id','date','direction','currency','amount','event_type','classification','match_status','duplicate_of','masked_account','balance')} for r in s['rows']],pdfs=s['pdfs'],link_only=s['link_only'],review=index['reviews'].get(k)) for k,s in index['sources'].items() if s.get('active',True)]
            from .storage import connect
            from .fin_core import facts
            db=connect(paths.db,readonly=True)
            try:data['accounts']=[{k:r.get(k) for k in ('owner_id','account_id','alias','institution','currency')} for r in facts(db) if r['kind']=='account' and r.get('account_type','bank')=='bank']
            finally:db.close()
            return 200,data
        if method!='POST':raise ReviewError('method_not_allowed',405)
        body=json.loads(raw);action=body.get('action')
        if action=='preview':
            from .storage import connect
            from .bank import normalize,plan
            from .bank_cli import select_mask
            s=index['sources'].get(body.get('source_id'))
            if not s or s['content_hash']!=body.get('content_hash'):raise ReviewError('review_conflict',409)
            if s['product']!='bank':raise ReviewError('history_bank_preview_only')
            source=dict(s,source_type=s['kind'],institution=s['bank'],product='存款',sha256=s['raw_sha256'],blocked=s['status'] in ('missing','conflict'),warnings=[],opening=None,closing=None,complete=False)
            source=select_mask(source,body.get('masked_account'))
            db=connect(paths.db,readonly=True)
            try:
                result=plan(db,normalize(source,body['owner_id'],body['account_id']),True)
                result={k:result[k] for k in ('pending','issues','decisions')};result.update(ledger_writes=0,preview=True)
            finally:db.close()
            return 200,result
        if action=='review':
            with FileLock(paths.state/'bank-history.lock'):
                index=load(paths);s=index['sources'].get(body.get('source_id'))
                if not s or s['content_hash']!=body.get('content_hash'):raise ReviewError('review_conflict',409)
                if body.get('decision') not in ('reviewed','excluded') or not isinstance(body.get('note'),str) or not 1<=len(body['note'].strip())<=1000:raise ReviewError('note_required')
                p=dict(decision=body['decision'],note=body['note'],at=now(),content_hash=s['content_hash'],previous=index['reviews'].get(s['source_id']))
                index['reviews'][s['source_id']]=p;write(root(paths)/'index.json',index)
            return 200,dict(saved=True,ledger_writes=0)
        if action not in ('scan','reparse'):raise ReviewError('history_action_invalid')
        bank=body.get('bank') or None
        if bank and bank not in {p.key for p in PLUGINS}:raise ReviewError('history_bank_invalid')
        with FileLock(paths.state/'bank-history-launch.lock'):
            job=paths.state/'bank-history-job.json'
            if job.exists():
                previous=json.loads(job.read_text())
                if previous.get('status')=='running':
                    try:os.kill(previous['pid'],0);raise ReviewError('history_job_running',409)
                    except (ProcessLookupError,KeyError):pass
            interpreter=Path.home()/'.local/lib/treasury/gmail-venv/bin/python'
            if not interpreter.is_file():interpreter=Path(sys.executable)
            script=Path(__file__).resolve().parents[2]/'scripts/bank_history.py'
            args=[str(interpreter),str(script),action,'--data-dir',str(paths.data)]
            if bank:args+=['--bank',bank]
            process=subprocess.Popen(args,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True,env=dict(os.environ,PYTHONWARNINGS='ignore'))
            write(job,dict(status='running',pid=process.pid,started_at=now(),action=action,bank=bank))
        return 202,dict(queued=True,ledger_writes=0)
    except ReviewError as exc:return exc.status,dict(error=exc.code)
    except (ValueError,TypeError,KeyError,LedgerError,OSError):return 400,dict(error='history_request_failed')
