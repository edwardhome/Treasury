"""Resource-limited local PDF inspection; passwords only arrive via private stdin."""
import json,subprocess,sys
from .paths import check_path
WORKER=r'''
import json,sys
try:
 import resource
 resource.setrlimit(resource.RLIMIT_CPU,(8,8));resource.setrlimit(resource.RLIMIT_AS,(384*1024*1024,384*1024*1024))
except (ImportError,ValueError):pass
try:
 from pypdf import PdfReader
except ImportError:
 print(json.dumps(dict(status='pdf_reader_unavailable',encrypted=None)));sys.exit()
try:
 args=json.load(sys.stdin);r=PdfReader(args['path']);encrypted=r.is_encrypted
 if encrypted and not args.get('password'):out=dict(status='password_required',encrypted=True)
 elif encrypted and not r.decrypt(args['password']):out=dict(status='password_rejected',encrypted=True)
 elif len(r.pages)>100:out=dict(status='pdf_page_limit',encrypted=encrypted)
 else:
  size=0
  for page in r.pages:
   text=page.extract_text() or '';size+=len(text.encode())
   if size>4*1024*1024:raise ValueError()
  out=dict(status='readable',encrypted=encrypted,pages=len(r.pages),text_bytes=size,fields='layout_not_supported')
except Exception:out=dict(status='pdf_invalid_or_resource_limit',encrypted=None)
print(json.dumps(out))
'''
def inspect(paths,file,bank):
    password=None
    for p in (paths.config/'gmail'/('pdf-'+bank+'.password'),paths.config/'gmail/bank-pdf-password'):
        if p.exists():
            check_path(p,False)
            if p.is_symlink() or p.stat().st_size>1024:return dict(status='password_config_invalid',encrypted=None)
            password=p.read_text().strip()
            if password:break
    try:
        result=subprocess.run([sys.executable,'-c',WORKER],input=json.dumps(dict(path=str(file),password=password)),text=True,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=12)
        return json.loads(result.stdout) if result.returncode==0 else dict(status='pdf_resource_limit',encrypted=None)
    except (ValueError,subprocess.TimeoutExpired):return dict(status='pdf_resource_limit',encrypted=None)
