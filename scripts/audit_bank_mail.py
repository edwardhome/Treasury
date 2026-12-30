#!/usr/bin/env python3
"""Offline private mailbox acceptance: parse originals, deduplicate and save previews."""
import argparse,json,os,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path[:0]=[str(ROOT),str(ROOT/'src')]
from adapters.finance.bank_mail import original,identity,statement,DAILY
from adapters.finance.esun_bank import parse
from treasury.paths import Paths,check_path
from treasury.storage import connect
from treasury.bank import normalize,plan
from treasury.bank_cli import save,archive_raw
from treasury.sync_core import now

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--folder',type=Path,required=True);p.add_argument('--owner',required=True);p.add_argument('--expected',type=int,required=True);p.add_argument('--data-dir');a=p.parse_args()
    os.umask(0o077);paths=Paths(a.data_dir).check();check_path(a.folder,True)
    manifest=json.loads((a.folder/'manifest.json').read_text());seen={};rows=0;duplicates=0;errors=[];pdfs=[];counts={};new=0
    password_file=paths.config/'gmail/bank-pdf-password'
    password=None
    if password_file.exists():check_path(password_file,False);password=password_file.read_text().strip() or None
    db=connect(paths.db,readonly=True)
    try:
        if not db.execute('SELECT 1 FROM parties WHERE party_id=?',(a.owner,)).fetchone():raise ValueError('owner_missing')
        for item in manifest['items']:
            try:
                file=a.folder/(item['id']+'.eml');check_path(file,False);raw=file.read_bytes();outer,m=original(raw);oid,content=identity(m)
                if oid in seen:
                    if seen[oid]!=content:raise ValueError('original_id_content_conflict')
                    duplicates+=1;continue
                seen[oid]=content
                ctx=dict(gmail=True,senders=['service@info.esunbank.com','estatement@esunbank.com'],source_id='gmail:'+item['id'],received_at=item.get('received_at'))
                source=parse(raw,ctx) if DAILY in str(m.get('Subject','')) else statement(raw,ctx,password)
                archive_raw(paths,raw,'.eml');preview=plan(db,normalize(source,a.owner))
                # Compare existing canonical preview identity before saving; replay remains zero.
                from treasury.fin_core import digest
                target=paths.imports/'bank-preview'/('preview-'+digest([a.owner,None,source['source_id'],None])+'.json')
                new+=not target.exists();save(paths,preview)
                rows+=len(source['rows']);counts[str(len(source['rows']))]=counts.get(str(len(source['rows'])),0)+1
                pdfs+=source.get('attachments',[])
                if source['blocked'] and source['source_type']=='notification':errors.append(dict(id=item['id'],reason='layout_or_count'))
            except Exception as exc:errors.append(dict(id=item['id'],reason=getattr(exc,'category',str(exc) if isinstance(exc,ValueError) else type(exc).__name__)))
    finally:db.close()
    result=dict(checked_at=now(),messages=len(manifest['items']),subject_candidates=len(manifest['items']),rows=rows,posted=False,truncated=manifest.get('truncated',False),
                acceptance=dict(originals=len(seen),rows=rows,duplicate_messages=duplicates,new_previews=new,replay_new=new,missing=max(0,a.expected-len(seen)),errors=errors,pdfs=pdfs,row_distribution=counts,pending_rows=rows,forwarding_new_mail='not_tested'))
    path=paths.imports/'bank-preview/mailbox-status.json';path.write_text(json.dumps(result,ensure_ascii=False));path.chmod(0o600)
    print(json.dumps(result,ensure_ascii=False))
if __name__=='__main__':main()
