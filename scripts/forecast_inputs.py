#!/usr/bin/env python3
"""Local planning inputs for future twelve-month forecasts. No accounting writes."""
import argparse,json,os,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path[:0]=[str(ROOT),str(ROOT/'src')]
from treasury.paths import Paths,check_path
from treasury.forecast_inputs import store,inputs
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--file',type=Path);p.add_argument('--owner',required=True);p.add_argument('--scenario',default='base');p.add_argument('--data-dir');a=p.parse_args();os.umask(0o077);paths=Paths(a.data_dir).check()
    if a.file:
        check_path(a.file,False);r=json.loads(a.file.read_text())
        if r['owner_id']!=a.owner or r['scenario_id']!=a.scenario:raise ValueError('forecast_scope_mismatch')
        result=store(paths,r)
    else:result=inputs(paths,a.owner,a.scenario)
    print(json.dumps(result,ensure_ascii=False))
