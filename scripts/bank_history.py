#!/usr/bin/env python3
"""Read-only Gmail history archive / reparse; never posts accounting entries."""
import argparse,json,os,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path[:0]=[str(ROOT),str(ROOT/'src')]
from treasury.paths import Paths
from treasury.bank_history import run,summary,write

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('action',choices=['scan','poll','reparse','status']);p.add_argument('--quiet',action='store_true');p.add_argument('--bank');p.add_argument('--data-dir');p.add_argument('--metadata',type=Path);p.add_argument('--year',type=int);a=p.parse_args()
    os.umask(0o077);paths=Paths(a.data_dir).check()
    try:
        metadata=None
        if a.metadata:
            from treasury.paths import check_path
            check_path(a.metadata,False);metadata=json.loads(a.metadata.read_text())['items']
        result=summary(paths,a.year) if a.action=='status' else run(paths,a.action,a.bank,metadata=metadata)
        if result.get('skipped'):return 0
        if a.action!='status':write(paths.state/'bank-history-job.json',dict(status='done',finished_at=result['last_run']['finished_at']))
        result.pop('reconciliation',None)  # Detailed financial candidates belong only in the authenticated API.
        if a.quiet:result={k:result[k] for k in ('messages','originals','rows','last_run','ledger_writes') if k in result}
        print(json.dumps(result,ensure_ascii=False))
    except Exception as exc:
        if a.action=='poll' and getattr(exc,'category','')=='already_running':return 0
        if getattr(exc,'category','')!='already_running':write(paths.state/'bank-history-job.json',dict(status='failed',reason=getattr(exc,'category',type(exc).__name__)))
        print(json.dumps(dict(error='bank_history_failed')));return 1
    return 0
if __name__=='__main__':sys.exit(main())
