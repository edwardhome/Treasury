#!/usr/bin/env python3
"""Query archival fills in 30-day windows. Never invoke ledger ingestion or trading."""
import argparse,json,os,shutil,sys,tempfile,time,sqlite3
from pathlib import Path
from datetime import date
ROOT=Path(__file__).resolve().parents[1];sys.path[:0]=[str(ROOT),str(ROOT/'src')]
from adapters.fubon import FubonBroker,BrokerError
from treasury.paths import Paths
from treasury.storage import connect
from treasury.sync_core import FileLock,LedgerError,now
from treasury.trade_history import connect_history,bind_account,windows,save_window,summary

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--credentials-dir',type=Path,required=True);parser.add_argument('--account',required=True)
    parser.add_argument('--allow-live',action='store_true',required=True)
    parser.add_argument('--start',default='1962-02-09',help='Conservative TWSE market-opening floor; empty responses do not prove account completeness')
    parser.add_argument('--end',default=date.today().isoformat());parser.add_argument('--refresh',action='store_true')
    args=parser.parse_args();start=date.fromisoformat(args.start);end=date.fromisoformat(args.end)
    if not date(1962,2,9)<=start<=end<=date.today():raise LedgerError('history_dates_invalid')
    os.umask(0o077);p=Paths().check(True)
    with FileLock(p.state/'history-backfill.lock'):
        ledger=connect(p.db,readonly=True)
        account=ledger.execute("SELECT identity_hash FROM accounts WHERE account_id=? AND broker='fubon'",(args.account,)).fetchone();ledger.close()
        if not account:raise LedgerError('confirmed_account_required')
        history=connect_history(p.data,True)
        scratch=Path(tempfile.mkdtemp(prefix='history-query-',dir=str(p.runtime)));previous=Path.cwd()
        try:
            os.chdir(scratch)
            with FubonBroker(args.credentials_dir,allow_live=True) as broker:
                if account['identity_hash']!=broker.identity_hash:raise LedgerError('account_identity_mismatch')
                bind_account(history,args.account,broker.identity_hash)
                with history:history.execute('INSERT OR REPLACE INTO history_runs VALUES(?,?,?,?,?)',(args.account,start.isoformat(),end.isoformat(),'running',now()))
                for index,(a,b) in enumerate(windows(start,end)):
                    old=history.execute('SELECT status FROM history_windows WHERE account_id=? AND start_day=? AND end_day=?',(args.account,a.isoformat(),b.isoformat())).fetchone()
                    if old and old[0]=='ok' and not args.refresh:continue
                    for attempt in range(3):
                        try:
                            time.sleep(.5)
                            rows=broker.history_evidence(a,b)
                            save_window(history,args.account,a.isoformat(),b.isoformat(),rows)
                            break
                        except BrokerError as exc:
                            if attempt<2:time.sleep(2**attempt);continue
                            with history:
                                history.execute('INSERT OR REPLACE INTO history_windows VALUES(?,?,?,?,?,?,?)',(args.account,a.isoformat(),b.isoformat(),'error',0,exc.category,now()))
                                history.execute("UPDATE history_runs SET status='interrupted',updated_at=? WHERE account_id=?",(now(),args.account))
                            print(json.dumps(dict(status='interrupted',at=a.isoformat(),error=exc.category,**summary(history))),flush=True)
                            return 1
                    if index%25==0:print(json.dumps(dict(status='running',queried_to=a.isoformat(),**summary(history))),flush=True)
                with history:history.execute("UPDATE history_runs SET status='complete',updated_at=? WHERE account_id=?",(now(),args.account))
                print(json.dumps(dict(status='complete',**summary(history))),flush=True)
        finally:
            history.close();os.chdir(previous);shutil.rmtree(scratch)
    return 0
if __name__=='__main__':
    try:raise SystemExit(main())
    except (BrokerError,LedgerError) as e:print(json.dumps({'status':'error','error':e.category}));raise SystemExit(1)
