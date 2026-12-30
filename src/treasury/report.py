"""Scoped, static, offline multi-asset report. No live APIs or writes from HTML."""
import csv,html,json,os,shutil,uuid
from pathlib import Path
from decimal import Decimal
from .portfolio import build_report

LABELS={'average_cost':'成本均價','reference_price':'參考股價','name':'資產','asset_class':'類別','account':'帳戶','quantity':'數量','cost':'原幣成本','reference_value':'原幣參考值','unrealized_change':'未實現變動','realized_pnl':'已實現損益','currency':'幣別','converted_value':'本幣換算','status':'狀態','lot_id':'批次','acquired_on':'原始取得日','locked_quantity':'鎖定量','lock_until':'鎖定期限','lock_condition':'鎖定條件','valuation_method':'估值方法','valuation_date':'估值日期','fx_date':'匯率日期','fx_direction':'匯率方向','pending_quantity':'待交割單位','liquidatable_value':'可變現估值','available_cash':'可用現金','date':'入帳／事件日','kind':'類型','amount':'原幣金額','fee':'費用','tax':'稅','source':'來源','month':'月份','actual_income':'實收收益','estimated_income':'預估收益','principal_return':'本金回收','external_deposit':'外部入金','external_withdrawal':'外部出金','effective_date':'生效日','recorded_at':'記錄時間','price':'單價','method':'方法','verification':'核實狀態','adopted':'已採用','comparable':'權利可比較','share_class':'股份類別','broker':'券商','sync_status':'同步狀態','updated_at':'更新時間','reason':'待核原因','symbol':'代號','side':'方向','shares':'股數','day':'交易日','snapshot_status':'快照狀態','instrument':'資產'}
CLASSES={'listed_stock':'上市股票','fund':'基金','unlisted_equity':'未上市股權','cash':'現金','deposit':'存款','private_debt':'私人債權','real_estate':'不動產','other':'其他'}
NUMBERS={'average_cost','reference_price','quantity','cost','reference_value','unrealized_change','realized_pnl','converted_value','locked_quantity','pending_quantity','liquidatable_value','available_cash','amount','fee','tax','actual_income','estimated_income','principal_return','external_deposit','external_withdrawal','price','shares'}
VALUES={'user_supplied':'使用者提供（待行情核對）','opening':'期初登錄','acquire':'取得','sell':'出售','planned':'認購意向','payment':'付款待交割','dividend':'股息','interest':'利息','principal_return':'本金回收','transfer_in':'內部移入','transfer_out':'內部移出','adjustment':'股數調整','cash_deposit':'外部入金','cash_withdrawal':'外部出金','cash_payment':'關聯付款','cash_income':'關聯收款','estimated_income':'預估收益','reversal':'沖銷','offline':'手動／離線','fubon':'富邦','esun':'玉山','market':'市場行情','nav':'基金淨值','reference':'參考估值','manual':'手動','cost':'成本','verified':'已核實','unverified':'未核實','scenario':'情境報價'}
def esc(value):return html.escape('待補' if value is None else str(value),quote=True)
def display(value,field=''):
    if value is None:return '<span class="missing">待補</span>'
    if field in ('kind','broker','method','verification','valuation_method'):return esc(VALUES.get(value,value))
    if field in ('adopted','comparable'):return '是' if value else '否'
    if field=='asset_class':return esc(CLASSES.get(value,value))
    if field=='average_cost':return format(Decimal(str(value)),',.2f')
    if field in NUMBERS:
        d=Decimal(str(value));sign='+' if d>0 and field in ('unrealized_change','realized_pnl') else ''
        return sign+format(d,',f')
    return esc(value)
def table(records,fields,assets=False):
    out=['<div class="table-wrap"><table><thead><tr>']
    out+=['<th scope="col">'+esc(LABELS.get(f,f))+'</th>' for f in fields];out+=['</tr></thead><tbody>']
    for r in records:
        attributes=(' data-class="'+esc(r['asset_class'])+'" data-account="'+esc(r['account_id'])+'"') if assets else ''
        out+=['<tr'+attributes+'>']
        for field in fields:
            value=r.get(field);cls='number' if field in NUMBERS else ''
            if field in ('unrealized_change','realized_pnl') and value is not None:cls+=' positive' if Decimal(value)>0 else ' negative' if Decimal(value)<0 else ''
            out+=['<td class="'+cls+'" data-label="'+esc(LABELS.get(field,field))+'">'+display(value,field)+'</td>']
        out+=['</tr>']
    if not records:out+=['<tr class="empty-row"><td colspan="'+str(len(fields))+'">此歸屬範圍尚無資料；不代表完整歷史為零。</td></tr>']
    return ''.join(out+['</tbody></table></div>'])
def section(title,body,identity):return '<section class="section" id="'+identity+'"><div class="section-head"><h2>'+title+'</h2></div>'+body+'</section>'
def render_legacy(data):
    css=Path(__file__).with_name('report.css').read_text();t=data['totals']
    out=['<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="dark light"><link rel="icon" href="data:,"><title>Treasury 多資產帳本</title><style>'+css+'</style></head><body><a class="skip" href="#main">跳至內容</a><div class="shell"><header><div class="topbar"><div class="brand"><span class="brand-mark" aria-hidden="true">T</span>Treasury <span class="edition">v0.3</span></div><nav aria-label="章節"><a href="#assets">資產</a><a href="#ledger">流水帳</a><a href="#cashflow">現金流</a><a href="#management">管理</a></nav></div><div class="intro"><div><p class="eyebrow">個人自架 · 離線唯讀</p><h1>多資產帳本</h1><p class="scope">歸屬範圍：'+esc(data['scope'])+'</p></div><div class="timestamp">資料截至 <time>'+esc(data['as_of'])+'</time> · 換算幣別 '+esc(data['base_currency'])+'</div></div></header><main id="main">']
    out+=['<aside class="notice"><strong class="notice-title">資料完整性</strong><p><a href="#reviews">待核 '+str(len(data['warnings']))+' 筆</a> · 資產未計價 '+str(t['excluded_asset_count'])+' 筆 · 收益缺匯率 '+str(t['excluded_income_count'])+' 筆</p><p>'+esc(data['note'])+'</p></aside><div class="summary-grid">']
    for title,key in [('已計價總資產','priced_assets'),('可變現估值','liquidatable_value'),('可用現金','available_cash'),('累積損益','cumulative_pnl'),('年度實收收益','annual_income'),('年度本金回收','principal_return')]:
        v=t[key];value='待補' if v is None else format(Decimal(v),',f');style=''
        if key=='cumulative_pnl' and v is not None and Decimal(v)!=0:style=' class="positive"' if Decimal(v)>0 else ' class="negative"';value=('+' if Decimal(v)>0 else '')+value
        out+=['<div class="summary"><h2>'+title+'</h2><strong'+style+'>'+value+'</strong><p>'+esc(data['base_currency'])+'</p></div>']
    out+=['</div>']
    choices=''.join('<option value="'+esc(c)+'">'+esc(CLASSES[c])+'</option>' for c in sorted({r['asset_class'] for r in data['assets']}))
    accounts={r['account_id']:r['account'] for r in data['assets']};account_options=''.join('<option value="'+esc(k)+'">'+esc(v)+'</option>' for k,v in sorted(accounts.items()))
    filters='<div class="filter-bar"><label for="asset-class">資產類別<select id="asset-class"><option value="">全部類別</option>'+choices+'</select></label><label for="account">帳戶<select id="account"><option value="">全部帳戶</option>'+account_options+'</select></label></div>'
    details=[]
    for r in data['assets']:
        fields=['lot_id','acquired_on','pending_quantity','locked_quantity','lock_until','lock_condition','valuation_method','valuation_date','fx_direction','fx_date','liquidatable_value']
        details+=['<details data-class="'+esc(r['asset_class'])+'" data-account="'+esc(r['account_id'])+'"><summary>'+esc(r['name'])+' · '+esc(r['account'])+' · 批次與估值來源</summary>'+table([r],fields)+'<h3>估值時間軸</h3>'+table(r['valuations'],['effective_date','recorded_at','price','currency','method','verification','comparable','adopted','share_class','source'])+'</details>']
    out+=[section('資產明細',filters+table(data['assets'],['name','asset_class','account','quantity','currency','average_cost','reference_price','cost','reference_value','unrealized_change','realized_pnl','converted_value','status'],True)+''.join(details),'assets')]
    out+=[section('流水帳',table(data['ledger'],['date','kind','account','name','quantity','amount','currency','fee','tax','source']),'ledger')]
    out+=[section('每月現金流',table(data['cashflow'],['month','currency','actual_income','estimated_income','principal_return','external_deposit','external_withdrawal']),'cashflow')]
    out+=[section('待核清單',table(data['warnings'],['instrument','reason']),'reviews')]
    out+=[section('資料來源與同步',table(data['management'],['account','broker','sync_status','updated_at']),'management')]
    if data.get('stock_activity'):
        out+=[section('台股成交查詢紀錄','<p class="section-intro">尚未指定批次與歸屬的成交保留待核，不重複加入持倉。</p>'+table(data['stock_activity'],['account','day','symbol','side','shares','price']),'stock-activity')]
    if data.get('stock_reconciliation'):
        out+=[section('券商庫存核對','<p class="section-intro">快照僅供核對，持倉由事件重建；不重複加總。</p>'+table(data['stock_reconciliation'],['account','day','symbol','shares','snapshot_status']),'stock-reconciliation')]
    if data.get('report_ready',True):out+=[section('匯出目前歸屬範圍','<div class="exports"><a href="report.json" download>完整 JSON</a><a href="assets.csv" download>資產 CSV</a><a href="ledger.csv" download>流水帳 CSV</a><a href="cashflow.csv" download>現金流 CSV</a></div>','exports')]
    out+=['</main><footer class="footer"><span>無負債資料時不稱淨資產</span><span>沒有外部資源、憑證或交易功能</span></footer></div><script>function filterAssets(){const c=document.getElementById("asset-class").value,a=document.getElementById("account").value;document.querySelectorAll("#assets [data-class]").forEach(r=>r.hidden=!!((c&&r.dataset.class!==c)||(a&&r.dataset.account!==a)));}["asset-class","account"].forEach(id=>document.getElementById(id).addEventListener("change",filterAssets));</script></body></html>']
    page=''.join(out)
    if not data.get('report_ready',True):
        page=page.replace('<strong class="notice-title">資料完整性</strong>','<strong class="notice-title">尚未發布報表</strong>')
        page=page.replace('<p><a href="#reviews">待核 0 筆</a> · 資產未計價 0 筆 · 收益缺匯率 0 筆</p>','<p>金額與待核狀態尚未計算。</p>')
        page=page.replace('待補</strong>','尚無資料</strong>')
    return page

def render(data):
    from .ui import render as render_app
    return render_app(data)

def csv_cell(value):
    if value is None:return ''
    if isinstance(value,(list,dict)):value=json.dumps(value,ensure_ascii=False)
    if isinstance(value,str) and (value.lstrip()[:1] in ('=','+','-','@') or value[:1] in ('\t','\r','\n') or (value.startswith('0') and len(value)>1 and value.isdigit())):return "'"+value
    return value

def publish(db,paths,as_of=None,base_currency='TWD',owner=None,scope=None):
    db.execute('BEGIN')
    try:
        from .workflows import enrich
        data=enrich(db,build_report(db,as_of,base_currency,owner,scope))
    finally:db.rollback()
    # Each scope has a separate root; never replace another owner's report.
    import hashlib
    from .bank import coverage
    from .bank_cli import previews
    data.setdefault('analytics',{})['bank_coverage']=coverage(db,data['scope_id'],data['as_of'],previews(paths))
    from .balance_observations import apply_overview
    apply_overview(paths,data)
    from .asset_categories import apply as apply_categories
    apply_categories(paths,data)
    from .liabilities import apply as apply_liabilities
    apply_liabilities(data)
    from .automation_status import apply as apply_status
    apply_status(paths,data)
    report_root=paths.output(paths.reports/('scope-'+hashlib.sha256(data['scope_id'].encode()).hexdigest()[:16]))
    report_root.mkdir(mode=0o700,parents=True,exist_ok=True)
    version=report_root/('v-'+uuid.uuid4().hex);version.mkdir(mode=0o700)
    pointer=report_root/('.current-'+uuid.uuid4().hex)
    try:
        (version/'report.json').write_text(json.dumps(data,ensure_ascii=False,indent=2))
        (version/'index.html').write_text(render(data))
        for key in ('assets','ledger','cashflow'):
            records=data[key];fields=list(records[0]) if records else []
            with (version/(key+'.csv')).open('w',encoding='utf-8-sig',newline='') as f:
                writer=csv.writer(f);writer.writerow(fields)
                for row in records:writer.writerow(csv_cell(row.get(k)) for k in fields)
        for p in version.iterdir():p.chmod(0o600)
        pointer.symlink_to(version.name,target_is_directory=True);os.replace(pointer,report_root/'current')
        return report_root/'current/index.html'
    except BaseException:
        if pointer.is_symlink():pointer.unlink()
        shutil.rmtree(version);raise
