"""Private report viewer plus authenticated, isolated email review drafts."""
import hashlib
import ipaddress
import json
import re,time,sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit,parse_qs
from .paths import Paths, check_path
from .report import render
from .sync_core import LedgerError

FILES={'index.html':'text/html; charset=utf-8','report.json':'application/json; charset=utf-8',
       'assets.csv':'text/csv; charset=utf-8','ledger.csv':'text/csv; charset=utf-8','cashflow.csv':'text/csv; charset=utf-8'}

def bind_address(value):
    try:address=ipaddress.IPv4Address(value)
    except ipaddress.AddressValueError:raise LedgerError('explicit_private_ipv4_required') from None
    if address==ipaddress.IPv4Address('0.0.0.0'):return str(address)
    networks=('127.0.0.0/8','10.0.0.0/8','172.16.0.0/12','192.168.0.0/16','100.64.0.0/10')
    if not any(address in ipaddress.ip_network(n) for n in networks):raise LedgerError('private_bind_address_required')
    return str(address)

class ReportViewer:
    def __init__(self,paths,owner=None,scope=None):
        if (owner is None)==(scope is None) or scope not in (None,'all','unassigned'):raise LedgerError('explicit_ownership_scope_required')
        paths.check(False)
        self.paths=paths
        self.scope_id=owner or scope
        self.root=paths.reports/('scope-'+hashlib.sha256(self.scope_id.encode()).hexdigest()[:16])
        self.label=owner if owner else ('全部帳戶持有量' if scope=='all' else '未分配／待確認歸屬')
    def empty_page(self):
        totals={key:None for key in ('priced_assets','liquidatable_value','available_cash','cumulative_pnl','annual_income','principal_return')}
        totals.update(excluded_asset_count=0,excluded_income_count=0)
        data=dict(scope=self.label,as_of='尚無報表',base_currency='TWD',totals=totals,
                  assets=[],ledger=[],cashflow=[],warnings=[],management=[],report_ready=False,
                  note='目前尚未發布這個歸屬範圍的報表。建立帳本並完成資料登錄後，由本機產生報表即可在此檢視；這個頁面不會建立或修改帳本。')
        return render(data).encode('utf-8')
    def read_model(self,target):
        parsed=urlsplit(target);query=parse_qs(parsed.query)
        if parsed.path=='/v1/account-balances':
            if query:return 400,'application/json',b'{"error":"unexpected_query"}'
            from .account_reconciliation import model,read
            from .review_editor import ReviewError
            from .reconciliation_sources import load
            try:
                m=model(read(self.paths),load(self.paths),scope=self.scope_id)
                data=dict(summary=m['summary'],freshness=m['freshness'])
                return 200,'application/json',json.dumps(data,ensure_ascii=False).encode()
            except (OSError,ValueError,LedgerError,sqlite3.Error,ReviewError):
                return 503,'application/json',b'{"error":"reconciliation_unavailable"}'
        if parsed.path=='/v1/banks':
            if query:return 400,'application/json',b'{"error":"unexpected_query"}'
            from .storage import connect
            from .bank import coverage
            from .bank_cli import previews,mailbox_status
            from .model import today
            db=connect(self.paths.db,readonly=True)
            try:
                data=coverage(db,self.scope_id,today(),previews(self.paths))
                from .settlements import report as settlement_report
                data['settlements']=settlement_report(db,self.scope_id,today())
                from .bank_review import apply_settlements
                from .account_reconciliation import read
                apply_settlements(read(self.paths),data['settlements'])
                from .balance_observations import load_preview
                data['balance_preview']=load_preview(self.paths,self.scope_id)
                from .balance_observations import settlement_scenarios
                settlement_scenarios(data['balance_preview'],data['settlements'])
            finally:db.close()
            if self.scope_id=='all':data['mailbox_status']=mailbox_status(self.paths)
            return 200,'application/json',json.dumps(data,ensure_ascii=False).encode()
        if parsed.path=='/v1/history':
            if query:return 400,'application/json',b'{"error":"unexpected_query"}'
            return self.history_model()
        if parsed.path in ('/v1/broker','/v1/portfolio'):
            if self.scope_id!='all':return 404,'application/json',b'{"error":"not_available_for_scope"}'
            key='broker' if parsed.path=='/v1/broker' else 'portfolio'
            name=key+'.json'
        elif parsed.path=='/v1/live':name='live.json';key='live'
        elif parsed.path=='/v1/performance/monthly':name='monthly.json';key='performance'
        elif parsed.path=='/v1/intraday':
            on=query.get('date',[''])[0]
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}',on):return 400,'application/json',b'{"error":"date_required"}'
            from datetime import date
            try:date.fromisoformat(on)
            except ValueError:return 400,'application/json',b'{"error":"invalid_date"}'
            name='intraday-'+on+'.json';key='intraday'
        else:return 404,'application/json',b'{"error":"not_found"}'
        if set(query)-({'date'} if key=='intraday' else set()):return 400,'application/json',b'{"error":"unexpected_query"}'
        root=self.paths.reports/('live-'+hashlib.sha256(self.scope_id.encode()).hexdigest()[:16]);file=root/name
        try:
            if root.is_symlink() or file.is_symlink() or file.resolve().parent!=root:raise LedgerError('read_model_symlink')
            if file.exists():
                for p in (root,file):check_path(p)
                data=json.loads(file.read_text())
            else:
                if key in ('broker','portfolio'):return 404,'application/json',b'{"error":"not_published"}'
                status,_,body=self.response('/report.json')
                if status!=200:return status,'application/json',b'{"error":"not_published"}'
                report=json.loads(body);analytics=report.get('analytics',{})
                data=analytics.get(key,{})
                if key=='intraday':data={'scope':self.scope_id,'as_of':on,'points':data.get(on,[]),'revision':0,'quality':'offline'}
            if data.get('scope')!=self.scope_id:raise LedgerError('read_model_scope')
            if key=='portfolio':
                from .balance_observations import apply_overview
                apply_overview(self.paths,data['report'])
                from .asset_categories import apply as apply_categories
                apply_categories(self.paths,data['report'])
                from .liabilities import apply as apply_liabilities
                apply_liabilities(data['report'])
                from .automation_status import apply as apply_status
                apply_status(self.paths,data['report'])
            return 200,'application/json; charset=utf-8',json.dumps(data,ensure_ascii=False).encode()
        except (OSError,ValueError,KeyError,LedgerError):return 503,'application/json',b'{"error":"read_model_unavailable"}'
    def history_model(self):
        if self.scope_id!='all':return 404,'application/json',b'{"error":"not_available_for_scope"}'
        from .storage import connect
        from .trade_history import report_history,mark_broker
        from .model import today
        import sqlite3
        try:
            check_path(self.paths.db,False)
            db=connect(self.paths.db,readonly=True)
            try:data=report_history(db,dict(scope_id='all',as_of=today()))
            finally:db.close()
            root=self.paths.reports/('live-'+hashlib.sha256(self.scope_id.encode()).hexdigest()[:16])
            file=root/'broker.json'
            if file.exists():
                check_path(root,True);check_path(file,False)
                if root.is_symlink() or file.is_symlink():raise LedgerError('read_model_symlink')
                mark_broker(data,json.loads(file.read_text()))
            data['scope']='all'
            return 200,'application/json; charset=utf-8',json.dumps(data,ensure_ascii=False).encode()
        except (OSError,ValueError,KeyError,sqlite3.Error,LedgerError):return 503,'application/json',b'{"error":"history_unavailable"}'

    def response(self,target,method='GET'):
        if method not in ('GET','HEAD'):return 405,'text/plain; charset=utf-8',b'Read only\n'
        path=urlsplit(target).path
        if path.startswith('/v1/'):return self.read_model(target)
        if path=='/healthz':return 200,'application/json; charset=utf-8',b'{"status":"ok","read_only":false,"broker_read_only":true}\n'
        name='index.html' if path=='/' else path[1:] if path.startswith('/') else ''
        if name not in FILES:return 404,'text/plain; charset=utf-8',b'Not found\n'
        current=self.root/'current'
        try:
            # Only the current pointer may be a symlink, within this exact scope.
            if self.root.resolve()!=self.root:raise LedgerError('report_scope_symlink_rejected')
            if not current.exists():
                if current.is_symlink():raise LedgerError('report_pointer_broken')
                if name=='index.html':return 200,FILES[name],self.empty_page()
                return 404,'text/plain; charset=utf-8',b'Report not published\n'
            snapshot=current.resolve(strict=True)
            if snapshot.parent!=self.root or not snapshot.name.startswith('v-'):raise LedgerError('report_pointer_escapes_scope')
            file=snapshot/name
            if file.is_symlink() or file.resolve().parent!=snapshot:raise LedgerError('report_file_symlink_rejected')
            for p in (self.root,snapshot,file):check_path(p)
            if not file.is_file():return 404,'text/plain; charset=utf-8',b'Not found\n'
            # Reject a mismatched report even if someone moved it into this scope.
            metadata=snapshot/'report.json'
            if metadata.is_symlink():raise LedgerError('report_metadata_symlink_rejected')
            check_path(metadata)
            if json.loads(metadata.read_text())['scope_id']!=self.scope_id:raise LedgerError('report_scope_mismatch')
            return 200,FILES[name],file.read_bytes()
        except (OSError,ValueError,KeyError,LedgerError):
            return 503,'text/plain; charset=utf-8','報表暫時無法讀取，請於本機檢查發布狀態。\n'.encode('utf-8')

def host_matches(value,configured,destination):
    # Wildcard listeners accept the actual local interface address, not arbitrary Host values.
    if configured.startswith('0.0.0.0:'):
        port=configured.rsplit(':',1)[1]
        return value==destination+':'+port or (destination.startswith('127.') and value=='localhost:'+port)
    return value==configured

def handler_for(viewer,host):
    class Handler(BaseHTTPRequestHandler):
        server_version='Treasury'
        sys_version=''
        def setup(self):
            self.request.settimeout(10)
            super().setup()
        def log_message(self,*args):pass  # No paths, query strings or financial data in logs.
        def stream(self):
            self.send_response(200);self.send_header('Content-Type','text/event-stream; charset=utf-8');self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.send_header('Connection','close');self.end_headers()
            previous=None
            try:
                for _ in range(60):
                    status,_,body=viewer.read_model('/v1/live')
                    if status==200 and body!=previous:
                        data=json.loads(body);self.wfile.write(('id: '+str(data.get('revision',0))+'\ndata: ').encode()+body+b'\n\n');previous=body
                    else:self.wfile.write(b': heartbeat\n\n')
                    self.wfile.flush();time.sleep(1)
            except (OSError,ValueError):pass
            self.close_connection=True
        def reviews(self):
            from .review_editor import response
            kind='application/json; charset=utf-8'
            def error(status,code):return status,kind,json.dumps({'error':code}).encode()
            if self.command not in ('GET','PUT','POST'):return error(405,'method_not_allowed')
            origin=self.headers.get_all('Origin',[])
            expected='http://'+self.headers.get('Host','')
            if self.headers.get('Sec-Fetch-Site')=='cross-site' or (origin and origin!=[expected]):return error(403,'origin_rejected')
            if len(self.headers.get_all('Authorization',[]))!=1:return error(401,'editor_key_required')
            raw=b''
            if self.command in ('PUT','POST'):
                if origin!=[expected]:return error(403,'origin_required')
                lengths=self.headers.get_all('Content-Length',[])
                if self.headers.get('Transfer-Encoding') or len(lengths)!=1 or not lengths[0].isdigit():return error(400,'invalid_length')
                length=int(lengths[0])
                if length>16384:return error(413,'request_too_large')
                if self.headers.get('Content-Type','').split(';')[0]!='application/json':return error(415,'json_required')
                raw=self.rfile.read(length)
                if len(raw)!=length:return error(400,'invalid_length')
            if self.path=='/v1/bank-review':
                from .bank_review import response as bank_review_response
                status,data=bank_review_response(viewer.paths,viewer.scope_id,self.command,self.headers.get('Authorization'),raw)
            elif self.path=='/v1/account-reconciliation':
                from .account_reconciliation import response as reconcile_response
                status,data=reconcile_response(viewer.paths,viewer.scope_id,self.command,self.headers.get('Authorization'),raw)
            elif self.path=='/v1/bank-history':
                from .bank_history_api import response as history_response
                status,data=history_response(viewer.paths,viewer.scope_id,self.command,self.headers.get('Authorization'),raw)
            else:
                status,data=response(viewer.paths,viewer.scope_id,self.command,self.headers.get('Authorization'),raw,maintenance=self.path=='/v1/maintenance')
            self.close_connection=True
            return status,kind,json.dumps(data,ensure_ascii=False).encode()
        def handle_view(self):
            valid_host=len(self.headers.get_all('Host',[]))==1 and host_matches(self.headers.get('Host'),host,self.connection.getsockname()[0])
            if self.command=='GET' and self.path=='/v1/stream' and valid_host:
                self.stream();return
            if not valid_host:
                status,kind,body=400,'text/plain; charset=utf-8',b'Invalid host\n'
            elif self.path in ('/v1/email/reviews','/v1/maintenance','/v1/bank-history','/v1/account-reconciliation','/v1/bank-review'):
                status,kind,body=self.reviews()
            else:status,kind,body=viewer.response(self.path,self.command)
            self.send_response(status)
            self.send_header('Content-Type',kind)
            self.send_header('Content-Length',str(len(body)))
            self.send_header('Cache-Control','no-store')
            self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('Referrer-Policy','no-referrer')
            self.send_header('Content-Security-Policy',"default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            if status==405:self.send_header('Allow','GET, HEAD')
            self.end_headers()
            if self.command!='HEAD':self.wfile.write(body)
        do_GET=handle_view
        do_HEAD=handle_view
        do_POST=handle_view
        do_PUT=handle_view
        do_PATCH=handle_view
        do_DELETE=handle_view
        do_OPTIONS=handle_view
    return Handler

def serve(paths,bind='127.0.0.1',port=50003,owner=None,scope=None):
    address=bind_address(bind)
    if not 1024<=port<=65535:raise LedgerError('port_must_be_1024_to_65535')
    viewer=ReportViewer(paths,owner,scope)
    with ThreadingHTTPServer((address,port),handler_for(viewer,address+':'+str(port))) as server:
        print(json.dumps({'broker_read_only':True,'bind':address,'port':port}),flush=True)
        try:server.serve_forever()
        except KeyboardInterrupt:pass
