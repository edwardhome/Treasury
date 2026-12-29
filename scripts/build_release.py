#!/usr/bin/env python3
"""Build from an explicit source allowlist; never package a checkout wholesale."""
import argparse,hashlib,json,shutil,subprocess,zipfile,re
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
DIRECTORIES={'src','adapters','migrations','tests','examples','docs','scripts'}
FILES={'treasury','README.md','LICENSE','NOTICE','VERSION','requirements-offline.txt','requirements-sdk.txt','.gitignore'}
SUFFIXES={'.py','.js','.css','.sql','.md','.json','.csv','.service','.timer','.txt'}
DENIED={'.sqlite','.sqlite3','.db','.pfx','.p12','.key','.pem','.eml','.mbox','.log','.zip','.png','.jpg','.pdf','.whl'}

def allowed_files():
    result=[]
    for p in ROOT.rglob('*'):
        if not p.is_file():continue
        rel=p.relative_to(ROOT)
        if any(part in ('.git','__pycache__','.venv') for part in rel.parts):continue
        if rel.parts[0] not in DIRECTORIES and str(rel) not in FILES:continue
        if p.is_symlink():raise ValueError('source symlink rejected: '+str(rel))
        if p.suffix in DENIED or any(s in p.name for s in ('-wal','-shm','-journal')):raise ValueError('private artifact in allowlist: '+str(rel))
        if str(rel) not in FILES and p.suffix not in SUFFIXES:raise ValueError('unreviewed extension: '+str(rel))
        content=p.read_bytes()
        if re.search(rb'(?:/Users/|/home/)[A-Za-z0-9._-]+/',content):raise ValueError('private development path: '+str(rel))
        if (b'-----BEGIN '+b'PRIVATE KEY-----') in content:raise ValueError('private key material: '+str(rel))
        result.append((rel,p))
    return sorted(result)

def build(output):
    output=Path(output).expanduser().resolve()
    if output==ROOT or ROOT in output.parents:raise ValueError('release destination must be outside source')
    if output.exists():raise ValueError('release destination already exists')
    output.mkdir(parents=True,mode=0o755)
    manifest={}
    for rel,p in allowed_files():
        dest=output/rel;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(p,dest)
        dest.chmod(0o755 if str(rel)=='treasury' else 0o644)
        manifest[str(rel)]=hashlib.sha256(dest.read_bytes()).hexdigest()
    (output/'MANIFEST.json').write_text(json.dumps(manifest,indent=2)+'\n')
    archive=output.parent/(output.name+'.zip')
    with zipfile.ZipFile(archive,'x',zipfile.ZIP_DEFLATED) as z:
        for p in sorted(output.rglob('*')):
            if p.is_file():z.write(p,Path(output.name)/p.relative_to(output))
    return {'directory':str(output),'archive':str(archive),'file_count':len(manifest)}
if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('output');args=parser.parse_args();print(json.dumps(build(args.output)))
