"""Read-only bank balance dates and mail coverage, without raw mail identities."""
from datetime import datetime, timezone, timedelta
from adapters.banks import PLUGINS
from .bank_history import load

ALIASES = {'台北富邦':'fubon','台北富邦銀行':'fubon','富邦銀行':'fubon',
           '台新':'taishin','台新銀行':'taishin','玉山':'esun','玉山銀行':'esun',
           '郵局':'post','中華郵政':'post','LINE Bank':'line'}
LABELS = {p.key:p.label for p in PLUGINS}
ALIASES.update({p.label:p.key for p in PLUGINS})


def received_at(value):
    try:
        return datetime.fromtimestamp(int(value)/1000,timezone(timedelta(hours=8))).isoformat(timespec='seconds')
    except (ValueError,TypeError,OverflowError,OSError):
        return None


def project(paths, scope, observations):
    banks={}
    def bank(key,label):
        return banks.setdefault(key,dict(bank=key,label=label,balances=[],mail_available=False,
            last_mail_received_at=None,last_statement_period=None,deposit_statements=None,
            card_statements=None,notifications=None,reason='此歸屬範圍不提供全信箱狀態'))
    for r in observations:
        if r['product']!='bank':continue
        key=ALIASES.get(r['institution'],r['institution'])
        b=bank(key,LABELS.get(key,r['institution']))
        b['balances'].append(dict(label=r['label'],amount=r['amount'],currency=r['currency'],
            as_of=r['date'],time=r.get('time'),
            confirmed_at=r.get('confirmed_at'),
            source='人工確認後推算' if r.get('review_basis') else '本人確認快照' if r.get('user_confirmed') else '已核對快照' if r.get('verified') else '手動餘額快照'))
    # Mail aggregates are global. Never embed them in another owner's export.
    if scope!='all':return dict(banks=list(banks.values()),last_successful_sync=None,sync_status='scope_limited')
    index=load(paths)
    sources=[s for s in index['sources'].values() if s.get('active',True)]
    for s in sources:
        # Card mail alone does not establish a deposit account. Existing bank
        # observations still retain their institution's separate card counts.
        if s.get('product')=='bank' and s['bank'] in LABELS:bank(s['bank'],LABELS[s['bank']])
    for key,b in banks.items():
        ss=[s for s in sources if s['bank']==key]
        statements=[s for s in ss if s.get('kind')=='statement']
        deposits=[s for s in statements if s.get('product')=='bank']
        cards=[s for s in statements if s.get('product')=='card']
        notices=[s for s in ss if s.get('kind')=='notification']
        times=[received_at(index['messages'].get(mid,{}).get('received_at')) for s in ss for mid in s.get('gmail_ids',[])]
        pdfs=[p for s in statements for p in s.get('pdfs',[])]
        reason=('對帳單餘額已解析，尚待正式帳戶核對' if any(s.get('balances') for s in deposits)
                else '存款對帳單已收到，餘額欄位尚待解析' if deposits
                else '目前只有信用卡帳單，未辨識到存款對帳單' if cards
                else '已有交易通知，未辨識到存款對帳單' if notices
                else '尚無可辨識的銀行郵件')
        if any(p.get('status') in ('password_required','password_rejected') for p in pdfs):
            reason+='；部分附件密碼待處理'
        elif any(p.get('status')!='readable' for p in pdfs):reason+='；部分 PDF 尚未讀取成功'
        if any(s.get('link_only') for s in statements):reason+='；含連結式帳單'
        b.update(mail_available=True,last_mail_received_at=max((t for t in times if t),default=None),
                 last_statement_period=max((s['period'] for s in deposits if s.get('period')),default=None),
                 deposit_statements=len(deposits),card_statements=len(cards),notifications=len(notices),reason=reason)
    runs=[r for r in index.get('runs',[]) if r.get('action') in ('poll','scan')]
    return dict(banks=list(banks.values()),last_successful_sync=next((r.get('finished_at') for r in reversed(runs) if r.get('status')=='ok'),None),
                sync_status=runs[-1].get('status') if runs else 'not_synced')
