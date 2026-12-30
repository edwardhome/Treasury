"""Manual trust source batches using the FIN writer/approval contract, no second ledger."""
import json,hashlib,os,calendar
from pathlib import Path
from collections import defaultdict,Counter
from datetime import date,timedelta
from decimal import Decimal
from adapters.finance.ctbc_trust import parse,VERSION,key,economic,digest,dec,EXPENSES
from .fin_core import facts,prepare,money,account,ZERO
from .model import today
from .sync_core import LedgerError,now

def month_after(d,n):
    y,m=divmod(d.year*12+d.month-1+n,12);return date(y,m+1,min(d.day,calendar.monthrange(y,m+1)[1]))
def envelope(path,source,query_start=None,query_end=None,acquired_at=None):
    """P2 downloaders may provide this object only. It carries no session or posting power."""
    if not isinstance(source,str) or not source.strip():raise LedgerError('ctbc_source_required')
    p=Path(path)
    if p.is_symlink() or not p.is_file() or p.stat().st_size>4*1024*1024:raise LedgerError('ctbc_input_invalid')
    if bool(query_start)!=bool(query_end):raise LedgerError('ctbc_query_range_pair')
    if query_start:
        start=date.fromisoformat(query_start);end=date.fromisoformat(query_end)
        if end<start or end>=month_after(start,3):raise LedgerError('ctbc_query_range_exceeds_three_months')
    return dict(path=str(p),source_id=source,query_start=query_start,query_end=query_end,acquired_at=acquired_at)

def load(envelopes,account_id):
    if not 0<len(envelopes)<=50:raise LedgerError('ctbc_file_count')
    result=[]
    for e in envelopes:
        checked=envelope(e['path'],e['source_id'],e.get('query_start'),e.get('query_end'),e.get('acquired_at'))
        raw=Path(checked['path']).read_bytes();scope=digest(['ctbc-trust',account_id])
        parsed=parse(raw,dict(filename=Path(e['path']).name,source_id=scope))
        for r in parsed['candidates']:
            if e.get('query_start') and (r['start']<e['query_start'] or r['end']>e['query_end']):parsed['errors'].append(dict(file=Path(e['path']).name,section=r['section'],line=r['lines'][0],reason='row_outside_query_range'))
        result.append(dict(envelope=checked,parsed=parsed,raw=raw))
    return result

def summaries(rows,opening=None,fee_source=None):
    currencies=sorted({r['currency'] for r in rows})
    if len(currencies)>1:
        parts={c:summaries([r for r in rows if r['currency']==c],opening,fee_source) for c in currencies}
        return dict(months=sorted([m for v in parts.values() for m in v['months']],key=lambda m:(m['period'],m['currency'])),totals=None,funds=None,by_currency=parts,balances=[b for v in parts.values() for b in v['balances']],note='不同幣別分開列示，不合併加總')
    monthly={};totals=defaultdict(lambda:Decimal(0));funds={f:dict(contributions=ZERO,purchases=ZERO,quantity=ZERO,withdrawn=ZERO,sold=ZERO) for f in ('company','self')}
    cash=defaultdict(lambda:Decimal(0));quantity=defaultdict(lambda:Decimal(0));unallocated_fees=defaultdict(lambda:Decimal(0));income=defaultdict(lambda:Decimal(0));movements=defaultdict(list)
    for r in sorted(rows,key=lambda r:(r['end'],r['section'])):
        period=r['end'][:7];currency=r['currency'];m=monthly.setdefault((period,currency),dict(period=period,currency=currency,company=ZERO,self=ZERO,purchases=ZERO,quantity=ZERO,withdrawn=ZERO,sold=ZERO,fees=ZERO,cash_delta_before_unassigned_fees=ZERO))
        section=r['section'];fund=r.get('fund');delta=ZERO;qd=ZERO;unknown_fee=ZERO
        if section=='contribution':
            for f in ('company','self'):m[f]+=money(r[f]);funds[f]['contributions']+=money(r[f])
            delta=money(r['total']);totals['contributions']+=delta
        elif section=='purchase':
            amount=money(r['amount']);q=money(r['quantity']);m['purchases']+=amount;m['quantity']+=q;totals['purchases']+=amount;totals['quantity']+=q
            funds[fund]['purchases']+=amount;funds[fund]['quantity']+=q;quantity[currency]+=q;qd=q;delta=-amount
        elif section=='withdrawal':
            q=money(r['withdrawn']);sold=money(r['sold']);fee=money(r['effective_fee']);m['withdrawn']+=q;m['sold']+=sold;m['fees']+=fee;totals['withdrawn']+=q;totals['sold']+=sold;totals['fees']+=fee
            funds[fund]['withdrawn']+=q;funds[fund]['sold']+=sold;quantity[currency]-=q+sold;qd=-q-sold
            # Sale proceeds may be paid externally. Neither their destination nor fees is guessed.
            if fee_source=='trust_cash':delta-=fee
            elif fee_source!='external':unallocated_fees[currency]+=fee;unknown_fee=fee
        else:
            net=sum((Decimal(r[k]) for k in EXPENSES[:3]),ZERO)-sum((Decimal(r[k]) for k in EXPENSES[3:]),ZERO);income[currency]+=net;delta+=net
        cash[currency]+=delta;m['cash_delta_before_unassigned_fees']+=delta;movements[currency].append((r['start'],r['end'],delta,qd,unknown_fee))
    currencies=sorted(set(cash)|set(quantity));balances=[]
    for c in currencies:
        a=(opening or {}).get(c,{})
        verified=a.get('verified') is True and a.get('date') is not None
        start_cash=money(a['cash']) if verified and a.get('cash') is not None else None
        start_qty=money(a['quantity']) if verified and a.get('quantity') is not None and a.get('history_complete') is True else None
        anchor=a.get('date');crossing=bool(anchor and any(start<=anchor<end for start,end,_,_,_ in movements[c]))
        if anchor:date.fromisoformat(anchor)
        selected=[m for m in movements[c] if anchor and m[0]>anchor]
        running=start_cash;negative=False
        for _,_,delta,_,_ in selected:
            if running is not None:running+=delta;negative=negative or running<0
        unknown=sum((m[4] for m in selected),ZERO)
        cash_end=running if start_cash is not None and not crossing and not unknown else None
        qty_end=start_qty+sum((m[3] for m in selected),ZERO) if start_qty is not None and not crossing and len({r['symbol'] for r in rows if r['section']!='income_expense'})==1 else None
        balances.append(dict(currency=c,cash_change=dec(cash[c]),unassigned_fees=dec(unallocated_fees[c]),calculated_cash=dec(cash_end) if cash_end is not None else None,net_quantity_change=dec(quantity[c]),calculated_quantity=dec(qty_end) if qty_end is not None else None,opening_verified=verified and not crossing,opening_crosses_interval=crossing,negative_cash=negative,balance_verified=False))
    def output(d):return {k:dec(v) if isinstance(v,Decimal) else v for k,v in d.items()}
    return dict(months=[output(monthly[k]) for k in sorted(monthly)],totals=output(totals),funds={k:output(v) for k,v in funds.items()},balances=balances,note='月份按區間迄月歸檔；差額與淨增股數不是已核期末餘額')

def existing_rows(db,owner,aid):
    if db is None:return []
    return [r for r in facts(db,owner) if r['kind']=='ctbc_observation' and r['account_id']==aid]

def validate_record(db,r):
    kind=r['kind'];owner=r['owner_id'];aid=r['account_id'];account(db,aid,owner,r['currency'])
    if kind=='ctbc_observation':
        row=r['data']
        if row['content_hash']!=digest(economic(row)) or row['occurrence']<1 or r['date']!=row['end'] or row['currency']!=r['currency']:raise LedgerError('ctbc_observation_integrity')
    elif kind=='ctbc_source':
        if r.get('mode') not in ('history','after_cutover'):raise LedgerError('ctbc_mode_required')
    elif kind=='ctbc_transfer_match':
        incoming=db.execute('SELECT * FROM asset_events WHERE event_id=?',(r['incoming_event_id'],)).fetchone()
        if not incoming or incoming['account_id']!=r['destination_account'] or incoming['effective_date']!=r['transfer_date'] or incoming['kind'] not in ('acquire','opening','transfer_in') or incoming['owner_id'] not in (None,owner):raise LedgerError('ctbc_incoming_evidence_mismatch')
        account(db,r['destination_account'],owner,r['currency'])
        instrument=db.execute('SELECT symbol FROM instruments WHERE instrument_id=?',(incoming['instrument_id'],)).fetchone()
        if not instrument or instrument[0]!=r['broker_symbol']:raise LedgerError('ctbc_incoming_symbol_mismatch')
        selected=[next((x for x in facts(db,owner) if x['event_id']==eid and x['kind']=='ctbc_observation' and x['account_id']==aid),None) for eid in r['observation_ids']]
        if any(x is None for x in selected):raise LedgerError('ctbc_transfer_observation_missing')
        if len(set(r['observation_ids']))!=len(selected) or len({x['data']['symbol'] for x in selected})!=1 or not selected[0]['data']['securities_key'] or len({x['data']['securities_key'] for x in selected})!=1 or any(x['data']['section']!='withdrawal' or x['data']['transfer_date']!=r['transfer_date'] or money(x['data']['sold'])!=0 for x in selected):raise LedgerError('ctbc_transfer_group_mismatch')
        q=sum((money(x['data']['withdrawn']) for x in selected),ZERO)
        if q!=money(incoming['quantity']) or q!=money(r['quantity']):raise LedgerError('ctbc_incoming_quantity_mismatch')
        for old in facts(db,owner):
            if old['kind']=='ctbc_transfer_match' and (old['incoming_event_id']==r['incoming_event_id'] or set(old['observation_ids'])&set(r['observation_ids'])):raise LedgerError('ctbc_incoming_already_linked')
    return []

def plan(db,loaded,owner,aid,mode='history',cutover=None,mapping=None):
    mapping=mapping or {}
    if mapping.get('fee_source') not in (None,'trust_cash','external') or mapping.get('cadence','monthly') not in ('monthly','quarterly'):raise LedgerError('ctbc_mapping_invalid')
    errors=[];pending=[];files=[];groups=defaultdict(list);by_file=[];rows_by_identity={}
    if mode not in ('history','after_cutover') or (mode=='after_cutover' and not cutover):raise LedgerError('ctbc_explicit_cutover_required')
    if cutover:date.fromisoformat(cutover)
    for item in loaded:
        p=item['parsed'];e=item['envelope'];name=Path(e['path']).name;errors+=p['errors'];local=defaultdict(list)
        for row in p['candidates']:local[row['identity']].append(row)
        for identity,rows in local.items():
            fingerprints={r['content_hash'] for r in rows}
            if len(fingerprints)!=1:errors.append(dict(file=name,section=rows[0]['section'],line=rows[0]['lines'][0],reason='same_key_changed_content'))
            groups[identity].append((name,rows,item))
        dates=[r['start'] for r in p['candidates']]+[r['end'] for r in p['candidates']]
        files.append(dict(file=name,sha256=p.get('sha256'),encoding=p['encoding'],source_id=e['source_id'],acquired_at=e.get('acquired_at'),query_start=e.get('query_start'),query_end=e.get('query_end'),first_transaction=min(dates) if dates else None,last_transaction=max(dates) if dates else None,rows=len(p['candidates']),counts=dict(Counter(r['section'] for r in p['candidates'])),totals=summaries(p['candidates'])['totals']))
    if len({r['currency'] for g in groups.values() for _,rs,_ in g for r in rs})>1:errors.append(dict(file=None,section=None,line=None,reason='multiple_currencies_require_separate_accounts'))
    old=existing_rows(db,owner,aid);existing=defaultdict(list)
    for r in old:existing[r['data']['identity']].append(r)
    records=[];new=0;duplicates=0
    for identity,instances in sorted(groups.items()):
        counts={len(rows) for _,rows,_ in instances};hashes={r['content_hash'] for _,rows,_ in instances for r in rows};sample=instances[0][1][0]
        if len(counts)!=1:errors.append(dict(file=instances[0][0],section=sample['section'],line=sample['lines'][0],reason='overlap_occurrence_count_conflict'))
        if len(hashes)!=1:errors.append(dict(file=instances[0][0],section=sample['section'],line=sample['lines'][0],reason='overlap_content_conflict'))
        if existing[identity] and (len(existing[identity])!=len(instances[0][1]) or {x['data']['content_hash'] for x in existing[identity]}!=hashes):errors.append(dict(file=instances[0][0],section=sample['section'],line=sample['lines'][0],reason='existing_count_or_content_conflict'))
        for index,row in enumerate(instances[0][1],1):
            data={k:v for k,v in row.items() if k not in ('lines','field_evidence')};data['occurrence']=index
            eid='ctbc:'+digest([owner,aid,identity,index]);evidence=[]
            for _,rs,item in instances:
                if len(rs)<index:continue
                ev=dict(source=VERSION,sha256=item['parsed']['sha256'],document_id='fin:'+item['parsed']['sha256'],reference=item['parsed']['sha256']+':'+','.join(map(str,rs[index-1]['lines'])),lines=rs[index-1]['lines'])
                evidence.append(ev)
            record=dict(kind='ctbc_observation',event_id=eid,owner_id=owner,account_id=aid,date=data['end'],currency=data['currency'],data=data,evidence=evidence)
            records.append(record);rows_by_identity[eid]=data
            if any(x['event_id']==eid for x in old):duplicates+=1
            else:new+=1
    # Explicit requested intervals can prove an omitted row; filenames cannot.
    for item in loaded:
        e=item['envelope'];p=item['parsed']
        if not e.get('query_start'):continue
        ids={r['identity'] for r in p['candidates']}
        for oldrow in old:
            r=oldrow['data']
            if e['query_start']<=r['start']<=r['end']<=e['query_end'] and r['section'] in p['sections'] and r['identity'] not in ids:errors.append(dict(file=Path(e['path']).name,section=r['section'],line=1,reason='covered_existing_row_missing'))
    records.sort(key=lambda r:(r['date'],{'contribution':0,'purchase':1,'withdrawal':2,'income_expense':3}[r['data']['section']],r['event_id']))
    all_rows={r['event_id']:r['data'] for r in old};all_rows.update(rows_by_identity)
    summary=summaries(list(all_rows.values()),mapping.get('opening'),mapping.get('fee_source'))
    for balance in summary['balances']:
        if balance['calculated_cash'] is None:pending.append(dict(reason='cash_balance_requires_opening_and_fee_source',currency=balance['currency']))
        if balance['opening_crosses_interval']:pending.append(dict(reason='opening_crosses_transaction_interval',currency=balance['currency']))
        if balance['negative_cash']:pending.append(dict(reason='negative_cash_requires_review',currency=balance['currency']))
        if balance['calculated_quantity'] is None:pending.append(dict(reason='quantity_is_net_change_not_verified_holding',currency=balance['currency']))
    actions=[]
    if mode=='after_cutover':
        if any(r['data']['end']>cutover and not (r['data']['section']=='income_expense' and r['data']['all_zero']) and not any(a.get('source_observation')==r['event_id'] for a in facts(db,owner)) for r in old):pending.append(dict(reason='existing_history_requires_explicit_reconciliation'))
        for record in records:
            row=record['data']
            if row['end']<=cutover:continue
            if row['start']<=cutover<row['end']:pending.append(dict(reason='date_range_crosses_opening_cutover',event_id=record['event_id']));continue
            base=dict(owner_id=owner,account_id=aid,currency=row['currency'],date=row['end'],evidence=record['evidence'],source_observation=record['event_id'])
            section=row['section']
            if section=='contribution':
                if money(row['self']):
                    links=mapping.get('payroll_links',{}).get(row['start'][:7],[])
                    if not links or sum((money(x['amount']) for x in links),ZERO)!=money(row['self']):pending.append(dict(reason='payroll_link_required',event_id=record['event_id']))
                    else:
                        for n,x in enumerate(links):actions.append(dict(base,kind='trust_contribution',event_id=record['event_id']+':self:'+str(n),payroll_id=x['payroll_id'],amount=x['amount']))
                if money(row['company']):
                    rights=mapping.get('company_rights','unknown')
                    if rights=='unknown':pending.append(dict(reason='company_rights_required',event_id=record['event_id']))
                    else:actions.append(dict(base,kind='trust_entitlement',event_id=record['event_id']+':company',entitlement_id=record['event_id'],rights=rights,amount=row['company']))
            elif section=='purchase':
                instrument=mapping.get('symbols',{}).get(row['symbol']);rights='vested' if row['fund']=='self' else mapping.get('company_rights','unknown')
                if not instrument or rights=='unknown':pending.append(dict(reason='instrument_or_rights_required',event_id=record['event_id']));continue
                if not mapping.get('overlap_checked'):pending.append(dict(reason='opening_overlap_review_required',event_id=record['event_id']));continue
                actions.append(dict(base,kind='trust_buy',event_id=record['event_id']+':buy',lot_id=record['event_id']+':lot',instrument_id=instrument['instrument_id'],symbol=instrument['symbol'],rights=rights,stock_mode='create' if rights=='vested' else 'evidence',quantity=row['quantity'],amount=row['amount'],fees='0',fees_included_in_amount=True,trade_evidence=record['event_id'],overlap_checked=True,acquired_on=row['start'] if row['start']==row['end'] else None,acquisition_start=row['start'],acquisition_end=row['end'],date_basis='source_interval_end',fund=row['fund']))
            elif section=='withdrawal':pending.append(dict(reason='withdrawal_requires_existing_lot_and_cash_source_review',event_id=record['event_id']))
            elif not row['all_zero']:pending.append(dict(reason='income_expense_requires_account_allocation',event_id=record['event_id']))
    matches=[];transfer_groups=defaultdict(list)
    for eid,r in all_rows.items():
        if r['section']=='withdrawal' and money(r['withdrawn'])>0:transfer_groups[(r['symbol'],r['transfer_date'],r['securities_key'],r['currency'])].append((eid,r))
    for group,items in transfer_groups.items():
        symbol,on,dest,currency_=group;quantity=sum((money(r['withdrawn']) for _,r in items),ZERO);link=mapping.get('transfer_links',{}).get(dest,{})
        match=dict(symbol=symbol,date=on,quantity=dec(quantity),legs=len(items),destination_key=dest,status='在途／待核對',cost=None,observation_ids=[eid for eid,_ in items])
        if link and db is not None and all(money(r['sold'])==0 for _,r in items):
            candidate=dict(kind='ctbc_transfer_match',event_id='ctbc-match:'+digest([aid,sorted(match['observation_ids']),link['incoming_event_id']]),owner_id=owner,account_id=aid,date=on,currency=currency_,transfer_date=on,quantity=dec(quantity),observation_ids=sorted(match['observation_ids']),incoming_event_id=link['incoming_event_id'],destination_account=link['account_id'],broker_symbol=link['symbol'])
            clone=None
            try:
                # Validation of observation references happens inside the atomic approval preview.
                incoming=db.execute('SELECT * FROM asset_events WHERE event_id=?',(candidate['incoming_event_id'],)).fetchone()
                if incoming and incoming['effective_date']==on and incoming['account_id']==link['account_id'] and money(incoming['quantity'])==quantity:
                    matches.append(candidate);match['status']='已找到入庫證據，待批次核准'
                else:pending.append(dict(reason='incoming_transfer_not_matched',date=on))
            except (ValueError,TypeError):pending.append(dict(reason='incoming_transfer_invalid',date=on))
        match['fee']=dec(sum((money(r['effective_fee']) for _,r in items),ZERO));match['fee_source']=mapping.get('fee_source');match['sale_count']=sum(money(r['sold'])>0 for _,r in items)
        if 'transfers' not in summary:summary['transfers']=[]
        summary['transfers'].append(match)
    for r in records:
        for reason in r['data'].get('warnings',[]):
            if reason=='fee_funding_source_required' and mapping.get('fee_source'):continue
            pending.append(dict(reason=reason,event_id=r['event_id']))
    needs_post_review=mode=='after_cutover' and any(p['reason'] not in ('cash_balance_requires_opening_and_fee_source','quantity_is_net_change_not_verified_holding') for p in pending)
    if mode=='after_cutover' and any(not b['opening_verified'] or (mapping.get('opening') or {}).get(b['currency'],{}).get('date')!=cutover for b in summary['balances']):needs_post_review=True;pending.append(dict(reason='verified_opening_required_for_posting'))
    receipt_date=max((r['date'] for r in records),default=today());receipt_files=sorted([{k:v for k,v in f.items() if k not in ('file',)} for f in files],key=lambda f:f['sha256'])
    receipt=dict(kind='ctbc_source',event_id='ctbc-source:'+digest([aid,receipt_files,mode,cutover,mapping]),owner_id=owner,account_id=aid,date=receipt_date,currency=records[0]['currency'] if records else 'TWD',files=receipt_files,mode=mode,cutover=cutover,cadence=mapping.get('cadence','monthly'),company_rights=mapping.get('company_rights','unknown'),coverage_confirmed=mapping.get('coverage_confirmed') is True,opening=mapping.get('opening'),fee_source=mapping.get('fee_source'),source_id=loaded[0]['envelope']['source_id'])
    return dict(files=files,new=new,duplicates=duplicates,unique_rows=len(records),rows=[dict(event_id=r['event_id'],**r['data']) for r in records],errors=errors,pending=pending,summary=summary,affected_from=min((r['date'] for r in records),default=None),mode=mode,can_prepare=not errors and not needs_post_review,records=records+actions+matches+[receipt],position_actions=len([r for r in actions if r['kind']=='trust_buy' and r.get('stock_mode')=='create']))

def stage(db,paths,loaded,owner,aid,mode='history',cutover=None,mapping=None):
    result=plan(db,loaded,owner,aid,mode,cutover,mapping)
    if not result['can_prepare']:return {k:v for k,v in result.items() if k!='records'}
    for item in loaded:
        checksum=item['parsed']['sha256'];relative='finance/'+checksum+'.csv';dest=paths.document(relative);dest.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        if dest.exists():
            if dest.is_symlink() or dest.read_bytes()!=item['raw']:raise LedgerError('ctbc_archive_conflict')
        else:
            fd=os.open(str(dest),os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            with os.fdopen(fd,'wb') as file:file.write(item['raw'])
        with db:db.execute('INSERT OR IGNORE INTO documents VALUES(?,?,?,?,?)',('fin:'+checksum,relative,checksum,None,now()))
    approved_preview=prepare(db,result['records'])
    return dict({k:v for k,v in result.items() if k!='records'},approval=approved_preview)
