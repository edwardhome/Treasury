"""Dated baseline selection, preserving superseded evidence without fictitious trades."""
import json
from .sync_core import LedgerError

def current(db,on):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='finance_settings'").fetchone():return {}
    selected={}
    for row in db.execute("SELECT payload FROM finance_settings WHERE scope='all' AND effective_date<=? ORDER BY effective_date,created_at,rowid",(on,)):
        value=json.loads(row[0])
        if 'holding_source_policy' in value:selected=value['holding_source_policy']
    return selected

def validate(db,value,on,scope):
    from .model import day,get,ident,ownership
    if scope!='all' or not isinstance(value,dict) or not str(value.get('reason','')).strip():raise LedgerError('source_policy_reason_scope_required')
    retired=value.get('retired_lots',[]);accepted=value.get('accepted_lots',{})
    if not isinstance(retired,list) or len(set(retired))!=len(retired) or not isinstance(accepted,dict) or set(retired)&set(accepted):raise LedgerError('source_policy_lots_invalid')
    for lid in retired:
        get(db,'lots','lot_id',ident(lid))
        if any(v['quantity'] for v in ownership(db,lid,on).values()) or db.execute("SELECT 1 FROM allocations WHERE lot_id=? AND effective_date>?",(lid,on)).fetchone():raise LedgerError('source_policy_allocated_lot')
        if db.execute("SELECT 1 FROM asset_events WHERE lot_id=? AND kind NOT IN ('opening','transfer_in','transfer_out','reversal')",(lid,)).fetchone():raise LedgerError('source_policy_baseline_only')
    for lid,source in accepted.items():
        get(db,'lots','lot_id',ident(lid))
        if not isinstance(source,dict) or not source.get('label') or day(source['observed_on'])>on:raise LedgerError('source_policy_evidence_required')
    if value.get('email_history_before'):day(value['email_history_before'])

def email_history(db,on):
    """Only unbooked, pre-baseline observations are reference-only, never auto-approved."""
    cutoff=current(db,on).get('email_history_before')
    if not cutoff:return set()
    return {r['transaction_id'] for r in db.execute("SELECT transaction_id,payload,event_id FROM email_transactions WHERE status!='superseded'")
            if not r['event_id'] and json.loads(r['payload']).get('date','9999')<cutoff}
