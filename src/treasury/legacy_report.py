"""Offline, self-contained, versioned report publication."""
import csv
import html
import json
import os
import shutil
import uuid
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from pathlib import Path

from adapters.legacy_csv import transfer_groups

TW = timezone(timedelta(hours=8))

def _rows(db, sql, args=()):
    return [dict(r) for r in db.execute(sql,args)]

def portfolio_view(db):
    """Conservative book projection; unknown cost allocation remains unknown."""
    from .sync_core import expected_positions, latest_positions, latest_snapshot
    accounts = _rows(db, 'SELECT account_id,broker,alias FROM accounts ORDER BY account_id')
    events = _rows(db,'SELECT * FROM ledger_events ORDER BY day,id')
    groups = transfer_groups(events)
    result = []
    for account in accounts:
        account_id = account['account_id']
        expected = expected_positions(db,account_id)
        trusted = latest_positions(db,account_id)
        snapshot = latest_snapshot(db,account_id)
        ae = [e for e in events if e['account_id'] == account_id]
        fills = _rows(db,'SELECT * FROM fills WHERE account_id=? ORDER BY day,id',(account_id,))
        symbols = set(expected) | set(trusted) | {e['symbol'] for e in ae} | {f['symbol'] for f in fills}
        for symbol in sorted(symbols):
            se = [e for e in ae if e['symbol'] == symbol]
            opening = [e for e in se if e['kind'] == 'opening']
            baseline = max(opening,key=lambda e:(e['day'],e['id'])) if opening else None
            cost = Decimal(baseline['total_cost']) if baseline and baseline['total_cost'] is not None else None
            cutoff = baseline['day'] if baseline else ''
            for event in se:
                if event['day'] <= cutoff or event['kind'] == 'opening':
                    continue
                if event['kind'] in ('transfer_in','transfer_out') and groups[event['transfer_id']]['status'] == 'paired':
                    if cost is not None:
                        cost += Decimal(event['total_cost']) * (1 if event['kind']=='transfer_in' else -1)
                elif event['kind'] in ('adjustment','split'):
                    # A share adjustment is not a purchase. Exact carried total cost only.
                    if event['total_cost'] is not None and cost is not None:
                        cost += Decimal(event['total_cost'])
            for fill in fills:
                if fill['symbol'] != symbol or fill['day'] <= cutoff:
                    continue
                if fill['side'] == 'S':
                    cost = None  # Cost-lot matching is deliberately not claimed.
                elif cost is not None:
                    if fill['fee'] is None or fill['tax'] is None:
                        cost = None
                    else:
                        cost += Decimal(fill['price'])*fill['shares']+Decimal(fill['fee'])+Decimal(fill['tax'])
            shares = expected.get(symbol) if baseline else (trusted.get(symbol,0) if snapshot else None)
            if cost is not None and cost < 0:
                cost = None
            result.append(dict(account_id=account_id,broker=account['broker'],alias=account['alias'],symbol=symbol,
                               shares=shares,total_cost=format(cost,'f') if cost is not None else None,
                               basis='manual_opening' if baseline else ('verified_snapshot' if snapshot else 'missing_baseline'),
                               cutoff=cutoff or (snapshot['broker_day'] if snapshot else None),source='帳本推算，需與券商快照核對'))
    return result

def report_data(db):
    accounts = _rows(db,'SELECT account_id,broker,alias FROM accounts ORDER BY account_id')
    positions = portfolio_view(db)
    events = _rows(db,'SELECT account_id,event_id,day,symbol,kind,shares,total_cost,amount,transfer_id,source,source_hash,source_row,cutoff FROM ledger_events ORDER BY day DESC,id DESC')
    fills = _rows(db,'SELECT account_id,day,symbol,side,order_no,filled_no,shares,price,fee,tax,net,settlement_day,source FROM fills ORDER BY day DESC,id DESC')
    snapshots = _rows(db,'SELECT snapshot_id,account_id,broker_day,fetched_at,status,reason FROM position_snapshots ORDER BY snapshot_id DESC')
    snapshot_rows = _rows(db,'SELECT r.snapshot_id,s.account_id,s.broker_day,s.fetched_at,s.status,r.symbol,r.kind,r.shares FROM position_rows r JOIN position_snapshots s USING(snapshot_id) ORDER BY r.snapshot_id DESC,r.symbol')
    runs = _rows(db,'SELECT run_id,account_id,start_day,end_day,status,started_at,finished_at,row_count,error_class FROM sync_runs ORDER BY started_at DESC')
    windows = _rows(db,'SELECT account_id,start_day,end_day,status,row_count,error_class,fetched_at FROM windows ORDER BY window_id DESC')
    from .sync_core import reconcile
    reconciliation = []
    visible = ('account_id','symbol','basis','expected_shares','actual_shares','difference','reason','status','created_at')
    for account in accounts:
        reconciliation.extend({k:r.get(k) for k in visible} for r in reconcile(db, account['account_id']))
    from .sync_core import coverage_gaps
    gaps = []
    for account in accounts:
        for gap in coverage_gaps(db, account['account_id']):
            gaps.append(dict(account_id=account['account_id'], **gap))
    transfers = []
    for key,value in transfer_groups(events).items():
        transfers.append(dict(transfer_id=key,**{k:v for k,v in value.items() if k!='rows'}))
    consolidated = []
    for symbol in sorted({r['symbol'] for r in positions}):
        pieces = [r for r in positions if r['symbol'] == symbol]
        known = all(r['shares'] is not None for r in pieces)
        known_cost = all(r['total_cost'] is not None for r in pieces)
        consolidated.append({'symbol':symbol,'shares':sum(r['shares'] for r in pieces) if known else None,
                             'total_cost':format(sum((Decimal(r['total_cost']) for r in pieces),Decimal(0)),'f') if known_cost else None,
                             'source_count':len(pieces)})
    last_updates = []
    for account in accounts:
        snap = next((s for s in snapshots if s['account_id']==account['account_id']),None)
        run = next((r for r in runs if r['account_id']==account['account_id']),None)
        first_fill = min((r['day'] for r in fills if r['account_id']==account['account_id']),default=None)
        last_updates.append(dict(account_id=account['account_id'],alias=account['alias'],broker=account['broker'],
                                 fetched_at=snap['fetched_at'] if snap else None,
                                 snapshot_day=snap['broker_day'] if snap else None,
                                 snapshot_status=snap['status'] if snap else '尚無券商快照',
                                 sync_status=run['status'] if run else '尚未同步',
                                 earliest_confirmed_fill=first_fill))
    unresolved = sum(1 for r in reconciliation if r['status'] not in ('matched','resolved','ok'))
    unresolved += sum(1 for r in transfers if r['status'] != 'paired')
    return {'generated_at':datetime.now(TW).isoformat(timespec='seconds'),'accounts':last_updates,
            'positions':positions,'consolidated':consolidated,'fills':fills,'events':events,
            'snapshots':snapshots,'snapshot_rows':snapshot_rows,'runs':runs,'windows':windows,
            'gaps':gaps,'reconciliation':reconciliation,'transfers':transfers,'unresolved':unresolved,
            'pnl_status':'待補：成本配對、完整費稅及券商對帳未確認，不提供確定損益合計。',
            'external_cashflow':'未提供入出金資料；賣股、內部移倉與股息均不推定為外部入出金。'}

def csv_cell(value):
    if value is None:
        return ''
    if isinstance(value,str):
        # A leading apostrophe is explicit text for spreadsheet imports; preserves 0050.
        if value[:1] in ('=','+','-','@','\t','\r','\n') or value.lstrip()[:1] in ('=','+','-','@') or (len(value)>1 and value.startswith('0') and value.isdigit()):
            return "'"+value
    return value

def _display(value):
    return html.escape('待補' if value is None else str(value),quote=True)

LABELS = {'account_id':'帳戶別名代碼','alias':'帳戶別名','broker':'券商','symbol':'代號','shares':'股數',
          'total_cost':'總成本','source_count':'來源戶數','day':'交易日','side':'買賣','order_no':'委託識別',
          'filled_no':'成交識別','price':'單價','fee':'手續費','tax':'交易稅','net':'淨收付','settlement_day':'交割日',
          'source':'來源','fetched_at':'擷取時間','snapshot_day':'券商資料日','snapshot_status':'快照狀態',
          'sync_status':'同步狀態','earliest_confirmed_fill':'最早已確認成交','start_day':'起日','end_day':'迄日',
          'status':'狀態','reason':'原因','expected_shares':'帳本預期股數','actual_shares':'券商股數','difference':'差額',
          'transfer_id':'移倉識別','shares_in':'轉入股數','shares_out':'轉出股數','cost_in':'轉入成本','cost_out':'轉出成本',
          'basis':'比較基準','cutoff':'期初截點','broker_day':'券商資料日'}

NUMBER_FIELDS = {'shares','total_cost','source_count','price','fee','tax','net',
                 'shares_in','shares_out','cost_in','cost_out','expected_shares',
                 'actual_shares','difference'}


def _table(rows, fields, table_id=None):
    identity = ' id="'+html.escape(table_id,quote=True)+'"' if table_id else ''
    out = ['<div class="table-wrap"><table'+identity+'><thead><tr>']
    out += ['<th scope="col"'+(' class="number"' if f in NUMBER_FIELDS else '')+'>'+LABELS.get(f,_display(f))+'</th>' for f in fields]
    out += ['</tr></thead><tbody>']
    for row in rows:
        attrs = ''
        if table_id == 'fills':
            attrs = ''.join(' data-'+key+'="'+_display(row.get(key))+'"' for key in ('day','symbol','side'))
        out += ['<tr'+attrs+'>']
        for field in fields:
            value = row.get(field)
            classes = []
            if field in NUMBER_FIELDS:
                classes.append('number')
                if value is not None:
                    value = format(Decimal(str(value)), ',f')
            if field == 'symbol':
                classes.append('symbol')
            if field == 'side':
                value = {'B':'買入','S':'賣出'}.get(value,value)
            cell = _display(value)
            if value is None:
                cell = '<span class="missing">待補</span>'
            elif field in ('status','sync_status','snapshot_status','side'):
                cell = '<span class="badge">'+cell+'</span>'
            out += ['<td class="'+' '.join(classes)+'" data-label="'+_display(LABELS.get(field,field))+'">'+cell+'</td>']
        out += ['</tr>']
    if not rows:
        out += ['<tr class="empty-row"><td colspan="'+str(len(fields))+'"><span class="empty-mark" aria-hidden="true">—</span>尚無資料；不代表零庫存或沒有成交。</td></tr>']
    return ''.join(out+['</tbody></table></div>'])


def _html(data):
    out = ['''<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="dark light">
<link rel="icon" href="data:,">
<title>Treasury 個人台股帳本</title><style>
:root{color-scheme:dark;--bg:#10181e;--panel:#172229;--subtle:#1d2b33;--line:#33434d;--fg:#edf3f5;--muted:#aabbc6;--accent:#a2ddcb;--accent-bg:#203e37;--warn:#f4d39c;--warn-bg:#342d24;--control:#7e929f;--focus:#a2ddcb;--space:24px;--radius:12px;--mono:ui-monospace,SFMono-Regular,Consolas,monospace}
@media(prefers-color-scheme:light){:root{color-scheme:light;--bg:#f3f5f5;--panel:#fff;--subtle:#f5f8f7;--line:#d8e0df;--fg:#192c31;--muted:#53676d;--accent:#14654f;--accent-bg:#e5f2ec;--warn:#805411;--warn-bg:#fff6e8;--control:#718782;--focus:#14654f}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang TC","Microsoft JhengHei",sans-serif;-webkit-text-size-adjust:100%}a{color:var(--accent);text-underline-offset:4px}a,input,select{touch-action:manipulation}a:focus-visible,input:focus-visible,select:focus-visible{outline:3px solid var(--focus);outline-offset:4px}a:hover{color:var(--fg)}[hidden]{display:none!important}.shell{width:min(1280px,100%);margin:auto;padding:0 max(24px,env(safe-area-inset-right)) 40px max(24px,env(safe-area-inset-left))}.topbar{display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap;min-height:88px;border-bottom:1px solid var(--line)}.brand{display:flex;align-items:center;gap:12px;font-size:20px;letter-spacing:.04em;font-weight:650}.brand-mark{display:grid;place-items:center;width:34px;height:34px;background:var(--accent);color:var(--bg);border-radius:8px;font:700 22px Georgia,serif}.edition{font-size:12px;font-weight:500;color:var(--muted);letter-spacing:.08em}.topbar nav{display:flex;gap:8px;flex-wrap:wrap}.topbar nav a{padding:10px 14px;text-decoration:none;border-radius:6px;font-size:14px}.topbar nav a:hover{background:var(--subtle)}.intro{display:flex;align-items:end;justify-content:space-between;gap:24px;padding:34px 0 26px}.eyebrow{color:var(--accent);font-size:12px;letter-spacing:.14em;font-weight:650;margin:0 0 6px}h1{font-size:clamp(26px,4vw,36px);line-height:1.25;letter-spacing:-.03em;margin:0;font-weight:650;text-wrap:balance}h2{font-size:19px;line-height:1.4;margin:0;font-weight:650;letter-spacing:-.01em}p{color:var(--muted);margin:8px 0;font-size:14px}.timestamp{text-align:right;font-size:12px;color:var(--muted);overflow-wrap:anywhere}.timestamp time{display:block;color:var(--fg);font-family:var(--mono);font-size:13px;margin-top:4px}.notice{border:1px solid var(--line);border-left:3px solid var(--warn);background:var(--panel);border-radius:var(--radius);padding:20px 24px;margin-bottom:24px}.notice-head{display:flex;justify-content:space-between;align-items:center;gap:20px}.notice-title{color:var(--warn);font-size:15px;font-weight:650}.metrics{display:flex;gap:28px;flex-shrink:0}.metric{display:flex;align-items:baseline;gap:8px}.metric b{font-family:var(--mono);font-size:24px;font-weight:550;color:var(--fg)}.metric span{font-size:12px;color:var(--muted)}.notice-foot{margin-top:14px;padding-top:12px;border-top:1px solid var(--line);display:grid;grid-template-columns:1fr 1fr;gap:12px}.notice-foot p{margin:0;font-size:12px;line-height:1.7}.section{background:var(--panel);border:1px solid var(--line);border-radius:var(--radius);margin:0 0 24px;min-width:0;scroll-margin-top:24px;overflow:hidden}.section-head{padding:22px 24px 18px;display:flex;align-items:baseline;justify-content:space-between;gap:16px}.section-meta{font-size:12px;color:var(--muted);text-align:right}.section-intro{padding:0 24px 16px;margin:0;max-width:95ch}.table-wrap{max-width:100%;overflow:auto}table{width:100%;border-collapse:collapse;font-size:14px}th,td{padding:14px 24px;text-align:left;border-bottom:1px solid var(--line);font-variant-numeric:tabular-nums;vertical-align:top;overflow-wrap:anywhere}th{background:var(--subtle);font-size:12px;font-weight:600;color:var(--muted);white-space:nowrap}td{min-width:90px;max-width:30ch}tbody tr:last-child td{border-bottom:0}tbody tr:hover{background:var(--subtle)}.number{text-align:right;font-family:var(--mono);white-space:nowrap}.symbol{font-family:var(--mono);font-weight:650;color:var(--fg);letter-spacing:.04em}.missing{color:var(--muted);font:12px/1.6 -apple-system,BlinkMacSystemFont,sans-serif}.badge{display:inline-block;border:1px solid var(--line);border-radius:5px;padding:2px 8px;font-size:12px;line-height:1.7;color:var(--muted);max-width:100%;overflow-wrap:anywhere}.empty-row td{padding:24px;color:var(--muted);font-size:13px;white-space:normal}.empty-mark{margin-right:12px;color:var(--accent)}#consolidated .number{font-size:17px}#consolidated th.number{font-size:12px}.filters{display:grid;grid-template-columns:1fr 1fr 1.2fr .8fr;gap:16px;padding:0 24px 22px}.filters label{font-size:12px;color:var(--muted);min-width:0}input,select{display:block;width:100%;min-width:0;height:46px;margin-top:6px;padding:10px 12px;font:inherit;font-size:16px;border:1px solid var(--control);border-radius:7px;background:var(--panel);color:var(--fg)}input::placeholder{color:var(--muted);opacity:1}select{cursor:pointer}.exports{display:flex;gap:10px;flex-wrap:wrap;padding:0 24px 20px}.exports a{display:inline-flex;align-items:center;min-height:44px;border:1px solid var(--control);border-radius:7px;padding:9px 15px;text-decoration:none;font-size:13px;font-weight:550}.exports a:first-child{background:var(--accent-bg);border-color:var(--accent);color:var(--accent)}.exports a:hover{background:var(--subtle)}.section-note{padding:0 24px 20px;font-size:12px;margin:0}.footer{display:flex;justify-content:space-between;gap:16px;flex-wrap:wrap;color:var(--muted);font-size:12px;padding:4px 0 16px}.skip{position:absolute;top:8px;left:16px;transform:translateY(-200%);background:var(--panel);padding:12px;z-index:2}.skip:focus{transform:none}.sr-only{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap;border:0}
@media(max-width:900px){th,td{padding:12px 16px}.notice-head{align-items:start;flex-direction:column;gap:12px}.metrics{gap:24px}.section-head{padding:20px}.section-intro{padding:0 20px 16px}}
@media(max-width:600px){.shell{padding-left:max(16px,env(safe-area-inset-left));padding-right:max(16px,env(safe-area-inset-right))}.topbar{padding:18px 0;gap:12px}.topbar nav{width:100%;justify-content:space-between;gap:0}.topbar nav a{padding:10px 8px;font-size:13px}.intro{display:block;padding:26px 0 20px}.timestamp{text-align:left;margin-top:14px}.timestamp time{display:inline;margin-left:8px;font-size:12px}.notice{padding:18px;margin-bottom:20px}.notice-foot{grid-template-columns:1fr;gap:8px}.metrics{gap:20px;flex-wrap:wrap}.metric{gap:6px}.metric b{font-size:22px}.section{margin-bottom:20px}.section-head{padding:20px 18px 16px;align-items:start;flex-direction:column;gap:4px}.section-intro{padding:0 18px 16px}.section-meta{text-align:left}.table-wrap{overflow:visible}table,tbody{display:block;width:100%}thead{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0,0,0,0)}tbody tr{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:16px 12px;padding:18px;border-top:1px solid var(--line)}td{display:block;border:0;padding:0;min-width:0;max-width:none;white-space:normal;text-align:left;overflow-wrap:anywhere}td::before{content:attr(data-label);display:block;font:500 11px/1.5 -apple-system,BlinkMacSystemFont,"PingFang TC",sans-serif;color:var(--muted);letter-spacing:0;margin-bottom:5px}.symbol{font-size:18px}.number{font-size:15px}.empty-row{display:block}.empty-row td{padding:2px 0}.empty-row td::before{display:none}.filters{padding:0 18px 18px;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:14px 12px}.exports{padding:0 18px 18px;display:grid;grid-template-columns:1fr 1fr}.exports a{justify-content:center}.section-note{padding:0 18px 18px}.footer{padding:4px 2px 16px}}
@media(prefers-reduced-motion:reduce){*{scroll-behavior:auto!important;animation:none!important;transition:none!important}}
@media print{body{background:white;color:black}.topbar nav,.filters,.exports,.skip{display:none}.shell{width:100%;padding:0}.section{break-inside:avoid;border-color:#aaa}.table-wrap{overflow:visible}th,td{color:black;border-color:#ccc}.notice{border-color:#aaa}}
</style></head><body><a class="skip" href="#main">跳至帳本內容</a><div class="shell"><header><div class="topbar"><div class="brand"><span class="brand-mark" aria-hidden="true">T</span>Treasury <span class="edition">v0.2</span></div><nav aria-label="報表章節"><a href="#consolidated">庫存總覽</a><a href="#trades">成交紀錄</a><a href="#reconciliation">核對明細</a><a href="#exports">匯出資料</a></nav></div><div class="intro"><div><p class="eyebrow">個人資產紀錄 · 唯讀帳本</p><h1>個人台股帳本</h1></div>''']
    out += ['<div class="timestamp">報表產生時間 · Asia/Taipei<time datetime="'+_display(data['generated_at'])+'">'+_display(data['generated_at'])+'</time></div></div></header><main id="main">']
    out += ['<aside class="notice" aria-labelledby="integrity-title"><div class="notice-head"><div><strong class="notice-title" id="integrity-title">資料完整性與核對</strong><p>空回應不等於完成補帳；首次快照不代表歷史完整。</p></div><div class="metrics"><div class="metric"><b>'+str(data['unresolved'])+'</b><span>未核對紀錄</span></div><div class="metric"><b>'+str(len(data['gaps']))+'</b><span>未確認覆蓋區間</span></div></div></div><div class="notice-foot"><p>'+_display(data['pnl_status'])+'</p><p>'+_display(data['external_cashflow'])+'</p></div></aside>']
    sections = [
        ('各戶資料時間','accounts',['alias','broker','fetched_at','snapshot_day','snapshot_status','sync_status','earliest_confirmed_fill'],'來源與更新時間'),
        ('合併帳本股數','consolidated',['symbol','shares','total_cost','source_count'],'股數：股 · 金額：新台幣'),
        ('分券商帳本明細','positions',['alias','broker','symbol','shares','total_cost','basis','cutoff'],'保留每個帳戶的資料來源'),
        ('歷史資料缺口','gaps',['account_id','start_day','end_day','status','reason'],'未確認的日期區間'),
        ('移倉核對','transfers',['transfer_id','symbol','status','shares_out','shares_in','cost_out','cost_in'],'兩端資料逐筆核對'),
        ('對帳差異','reconciliation',['account_id','symbol','basis','expected_shares','actual_shares','difference','reason','status'],'帳本與券商快照'),
    ]
    for title,key,fields,meta in sections:
        out += ['<section class="section" id="'+key+'" aria-labelledby="heading-'+key+'"><div class="section-head"><h2 id="heading-'+key+'">'+title+'</h2><span class="section-meta">'+meta+'</span></div>']
        if key == 'positions':
            out += ['<p class="section-intro">帳本依期初截點與已確認事件推算；券商快照另列保存。缺少期初時無法推定歷史成本。</p>']
        if key == 'transfers':
            out += ['<p class="section-intro">單邊或部分配對標為在途，整組尚未平衡前保留原帳本歸屬；不新增買進或重複計算持有。</p>']
        out += [_table(data[key],fields),'</section>']
    out += ['''<section class="section" id="trades" aria-labelledby="heading-trades"><div class="section-head"><h2 id="heading-trades">成交紀錄</h2><span class="section-meta">依日期、代號與方向篩選</span></div><div class="filters"><label for="start">起日<input id="start" type="date"></label><label for="end">迄日<input id="end" type="date"></label><label for="symbol">股票代號<input id="symbol" inputmode="text" placeholder="例如 0050"></label><label for="side">方向<select id="side"><option value="">全部</option><option value="B">買入</option><option value="S">賣出</option></select></label></div>''',
            _table(data['fills'],['account_id','day','symbol','side','shares','price','fee','tax','net','source'],'fills'),'</section>']
    out += ['<section class="section" aria-labelledby="heading-snapshots"><div class="section-head"><h2 id="heading-snapshots">券商快照紀錄</h2><span class="section-meta">保留驗證狀態與擷取時間</span></div>',_table(data['snapshot_rows'],['account_id','broker_day','fetched_at','status','symbol','shares']),'</section>']
    out += ['<section class="section" id="exports" aria-labelledby="heading-exports"><div class="section-head"><h2 id="heading-exports">離線匯出</h2><span class="section-meta">下載完整資料，不受畫面篩選影響</span></div><div class="exports"><a href="report.json" download>完整 JSON</a>']
    for key in ('positions','fills','events','gaps','reconciliation','transfers'):
        out += ['<a href="'+key+'.csv" download>'+{'positions':'庫存','fills':'成交','events':'事件','gaps':'缺口','reconciliation':'對帳','transfers':'移倉'}[key]+' CSV</a>']
    out += ['</div><p class="section-note">CSV 的前導零代號與公式樣式文字加單引號保護；原始字串保留在 JSON。報表無外部資源與遙測。</p></section></main><footer class="footer"><span>Treasury · 個人台股帳本</span><span>離線可讀 · 金額與股數依來源紀錄</span></footer></div>']
    out += ['''<script>
function filterRows(){const a=document.getElementById('start').value,z=document.getElementById('end').value,s=document.getElementById('symbol').value.trim(),b=document.getElementById('side').value;document.querySelectorAll('#fills tbody tr[data-day]').forEach(r=>{r.hidden=!!((a&&r.dataset.day<a)||(z&&r.dataset.day>z)||(s&&!r.dataset.symbol.includes(s))||(b&&r.dataset.side!==b));});}
['start','end','symbol','side'].forEach(id=>document.getElementById(id).addEventListener('input',filterRows));
</script></body></html>''']
    return ''.join(out)

def export_report(db, root):
    root = Path(root).resolve()
    root.mkdir(parents=True,exist_ok=True,mode=0o700)
    root.chmod(0o700)
    versions = root/'versions'
    versions.mkdir(exist_ok=True,mode=0o700)
    version = datetime.now(TW).strftime('%Y%m%dT%H%M%S')+'-'+uuid.uuid4().hex[:10]
    staging = versions/('.tmp-'+version)
    final = versions/version
    staging.mkdir(mode=0o700)
    pointer = root/('.current-'+uuid.uuid4().hex)
    try:
        # One SQLite read transaction captures a consistent publication view.
        if db.in_transaction:
            raise ValueError('report_requires_committed_database')
        db.execute('BEGIN')
        try:
            data = report_data(db)
        finally:
            db.rollback()
        files = {'report.json':json.dumps(data,ensure_ascii=False,indent=2)+'\n','index.html':_html(data)}
        for name,content in files.items():
            target = staging/name
            with target.open('w',encoding='utf-8') as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            target.chmod(0o600)
        for key in ('accounts','positions','consolidated','fills','events','snapshots','snapshot_rows','runs','windows','gaps','reconciliation','transfers'):
            records = data[key]
            names = list(records[0]) if records else []
            target = staging/(key+'.csv')
            with target.open('w',encoding='utf-8-sig',newline='') as stream:
                writer = csv.writer(stream)
                writer.writerow(names)
                for row in records:
                    writer.writerow(csv_cell(row.get(k)) for k in names)
                stream.flush()
                os.fsync(stream.fileno())
            target.chmod(0o600)
        # Validate what will become current before publishing it.
        json.loads((staging/'report.json').read_text(encoding='utf-8'))
        if not (staging/'index.html').read_text(encoding='utf-8').endswith('</html>'):
            raise ValueError('incomplete_html')
        staging.rename(final)
        pointer.symlink_to(Path('versions')/version,target_is_directory=True)
        os.replace(str(pointer),str(root/'current'))
        return root/'current'/'index.html'
    except BaseException:
        if pointer.is_symlink():
            pointer.unlink()
        if staging.exists():
            shutil.rmtree(str(staging))
        raise
