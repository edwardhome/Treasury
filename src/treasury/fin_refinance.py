"""Evidence-only financing lifecycle and explicit actual postings, in FIN's one ledger."""
from .fin_core import facts, money, signed, ZERO, account
from .model import ident, day, text
from .sync_core import LedgerError

KINDS = {'financing_group', 'loan_approval', 'approval_cancel', 'refinance_intent',
         'refinance_settlement', 'debt_interest_accrual', 'maintenance_observation',
         'collateral_observation', 'claim_candidate', 'claim_advance', 'claim_receipt',
         'net_salary_confirm', 'finance_notice'}


def compile_record(db, r):
    fs = facts(db, r['owner_id'])
    prior = [p for p in fs if p['date'] <= r['date']]
    kind, currency = r['kind'], r['currency']
    lines = []

    def fail(code):
        raise LedgerError('fin_' + code)

    def ref(eid, kinds):
        p = next((p for p in prior if p['event_id'] == eid and p['kind'] in kinds and p['currency'] == currency), None)
        if p is None:
            fail('reference_required')
        return p

    def unique(key):
        ident(r[key])
        if any(p['kind'] == kind and p.get(key) == r[key] for p in fs):
            fail('economic_identity_exists')

    def line(category, value, bank=None):
        if value:
            lines.append(dict(category=category, amount=text(value), account_id=bank, currency=currency))

    def cash(value):
        account(db, r.get('account_id'), r['owner_id'], currency)
        line('deposit', value, r['account_id'])

    def evidence():
        if r.get('verified') is not True or not r.get('source_reference'):
            fail('actual_evidence_required')
        if r['bank_date'] != r['date']:
            fail('actual_event_bank_date_required')

    def contract(did):
        c = next((p for p in prior if p['kind'] == 'debt_contract' and p['debt_id'] == did and p['currency'] == currency), None)
        if not c:
            fail('debt_required')
        return c

    def unused_flow(eid):
        if any(p.get('payment_id') == eid or p.get('receipt_id') == eid or p.get('bank_flow_id') == eid or eid in p.get('bank_flow_ids', []) for p in fs):
            fail('bank_flow_already_allocated')

    if kind == 'finance_notice':
        unique('notice_id')
        if r.get('document_type') not in ('link', 'daily_digest', 'statement', 'payment_notice', 'reminder') or not r.get('source_reference'):
            fail('notice_source_required')
        # Source links are inert strings. Only reviewed canonical events can be linked.
        for eid in r.get('canonical_event_ids', []):
            ref(eid, ('card_charge', 'card_payment', 'bank_in', 'bank_out'))
        if r.get('provisional_amount') is not None:
            money(r['provisional_amount'])
    elif kind == 'net_salary_confirm':
        evidence()
        receipt = ref(r['receipt_id'], ('bank_in', 'salary_receipt'))
        if receipt['bank_date'] != r['bank_date']:
            fail('salary_receipt_date')
        if not receipt.get('bank_id'):
            fail('salary_bank_identity_required')
        unused_flow(receipt['event_id'])
        if money(r['amount']) != money(receipt['amount']):
            fail('salary_receipt_amount')
        line('unidentified_inflow', money(r['amount']))
        line('salary_income', -money(r['amount']))
    elif kind == 'claim_candidate':
        unique('claim_id')
        if not isinstance(r.get('counterparty_alias'),str) or not 0<len(r['counterparty_alias'].strip())<=80:
            fail('counterparty_alias_required')
        for key in ('proposed_amount', 'rate', 'impairment'):
            if r.get(key) is not None:
                v = money(r[key])
                if key != 'proposed_amount' and v > 1:
                    fail('claim_ratio')
        if r.get('maturity'):
            day(r['maturity'])
    elif kind in ('claim_advance', 'claim_receipt'):
        evidence()
        ref(r['candidate_id'], ('claim_candidate',))
        unique('transaction_id')
        cid = r['candidate_id']
        related = [p for p in prior if p.get('candidate_id') == cid]
        remaining = sum((money(p['principal']) * (1 if p['kind'] == 'claim_advance' else -1) for p in related if p['kind'] in ('claim_advance', 'claim_receipt')), ZERO)
        principal, interest, fees = (money(r.get(k, '0')) for k in ('principal', 'interest', 'fees'))
        if kind == 'claim_receipt' and principal > remaining:
            fail('claim_overpayment')
        if kind == 'claim_advance' and interest:
            fail('claim_unreceived_interest')
        net = -principal - fees if kind == 'claim_advance' else principal + interest - fees
        flow_id = r.get('bank_flow_id')
        if flow_id:
            unused_flow(flow_id)
            if any(p.get('bank_flow_id') == flow_id for p in fs):
                fail('bank_flow_already_allocated')
            flow = ref(flow_id, ('bank_in',) if net >= 0 else ('bank_out',))
            if money(flow['amount']) != abs(net) or flow['bank_date'] != r['bank_date']:
                fail('claim_flow_mismatch')
            line('unidentified_inflow' if net >= 0 else 'unallocated_payment', net)
        else:
            cash(net)
        line('receivable:' + cid, principal if kind == 'claim_advance' else -principal)
        line('interest_income', -interest)
        line('expense:fees', fees)
    elif kind == 'financing_group':
        unique('relationship_id')
        if r.get('collateral_id'):
            ident(r['collateral_id'])  # Reference only: never creates holdings or restrictions.
    else:
        gid = ident(r['relationship_id'])
        group = next((p for p in prior if p['kind'] == 'financing_group' and p['relationship_id'] == gid and p['currency'] == currency), None)
        if not group:
            fail('financing_relationship_required')
        if kind == 'loan_approval':
            unique('approval_id')
            ident(r['debt_id']); money(r['approved_principal'])
            if r.get('maturity'):
                day(r['maturity'])
        elif kind == 'approval_cancel':
            approval = ref(r['approval_event_id'], ('loan_approval',))
            if approval['relationship_id'] != gid:
                fail('financing_relationship_mismatch')
            unique('approval_event_id')
        elif kind == 'refinance_intent':
            unique('refinance_id')
            if r.get('purpose_confirmed') is not True or r['debt_id'] == r['new_debt_id']:
                fail('refinance_purpose_required')
            for did in (r['debt_id'], r['new_debt_id']):
                approvals = [p for p in prior if p['kind'] == 'loan_approval' and p['debt_id'] == did and p['relationship_id'] == gid]
                c = next((p for p in prior if p['kind'] == 'debt_contract' and p['debt_id'] == did and p.get('relationship_id') == gid), None)
                if not approvals and not c:
                    fail('refinance_loan_link_required')
            if r.get('next_action_date'):
                day(r['next_action_date'])
        elif kind == 'debt_interest_accrual':
            evidence(); unique('accrual_id')
            c = contract(r['debt_id'])
            if c.get('relationship_id') != gid:
                fail('financing_relationship_mismatch')
            line('expense:interest', money(r['amount']))
            line('interest_payable:' + r['debt_id'], -money(r['amount']))
        elif kind in ('maintenance_observation', 'collateral_observation'):
            if not r.get('source_reference'):
                fail('observation_source_required')
            if kind == 'maintenance_observation':
                money(r['ratio_percent'])
                if not r.get('observed_at'):
                    fail('observation_time_required')
                if day(r['observed_at'][:10]) > r['date']:
                    fail('observation_in_future')
            else:
                if r.get('collateral_id') != group.get('collateral_id'):
                    fail('collateral_reference_mismatch')
                money(r['quantity'])
                for key in ('price', 'threshold_percent'):
                    if r.get(key) is not None:
                        money(r[key])
                if r.get('price') is not None:
                    if not r.get('price_at'):
                        fail('price_time_required')
                    if day(r['price_at'][:10]) > r['date']:
                        fail('price_in_future')
        elif kind == 'refinance_settlement':
            evidence(); unique('settlement_id')
            intent = ref(r['intent_id'], ('refinance_intent',))
            if intent['relationship_id'] != gid:
                fail('financing_relationship_mismatch')
            old, new = intent['debt_id'], intent['new_debt_id']
            for did in (old, new):
                if contract(did).get('relationship_id') != gid:
                    fail('financing_relationship_mismatch')
            if any(p['kind'] == 'refinance_settlement' and p.get('intent_id') == r['intent_id'] for p in fs):
                fail('refinance_already_settled')
            from .fin_debt import current_principal, due_remaining
            principal = money(r['old_principal_paid'])
            balance = current_principal(prior, old, r['bank_date'])
            anchors = [p for p in fs if p['kind'] == 'debt_balance' and p['debt_id'] == old and p.get('verified') and p['date'] >= r['bank_date']]
            # Historical settlement covered by a later verified snapshot is audit history.
            if not anchors and (balance is None or principal > balance):
                fail('principal_unconfirmed_or_exceeded')
            draw, interest, fees, accrued = (money(r[k]) for k in ('new_principal', 'interest', 'fees', 'accrued_interest'))
            if draw <= 0 or principal <= 0 or accrued > interest:
                fail('settlement_components')
            payable = sum((money(p['amount']) for p in prior if p['kind'] == 'debt_interest_accrual' and p['debt_id'] == old), ZERO)
            payable -= sum((money(p['accrued_interest']) for p in prior if p['kind'] == 'refinance_settlement' and ref(p['intent_id'], ('refinance_intent',))['debt_id'] == old), ZERO)
            if accrued != min(payable, interest):
                fail('accrued_interest_must_clear_first')
            allocations = r.get('allocations', [])
            allocated = {k: ZERO for k in ('principal', 'interest', 'fees')}
            seen = set()
            for a in allocations:
                due = next((p for p in prior if p['kind'] == 'debt_due' and p['debt_id'] == old and p['due_id'] == a['due_id']), None)
                if not due or a['due_id'] in seen:
                    fail('settlement_due_required')
                seen.add(a['due_id']); rem = due_remaining(prior, due, r['bank_date'])
                for key in allocated:
                    value = money(a[key]); allocated[key] += value
                    if value > rem[key]:
                        fail('allocation_exceeds_due')
            if any(allocated[k] > v for k, v in zip(('principal', 'interest', 'fees'), (principal, interest, fees))):
                fail('settlement_allocation_components')
            net = draw - principal - interest - fees
            if signed(r['net_cash']) != net:
                fail('settlement_cash_mismatch')
            mode = r.get('mode')
            if mode == 'direct':
                if not r.get('cash_evidence'):
                    fail('settlement_cash_evidence_required')
                cash(net)
            elif mode == 'bank_flows':
                ids = r.get('bank_flow_ids', [])
                if not ids or len(set(ids)) != len(ids):
                    fail('settlement_bank_flows_required')
                received = paid = ZERO
                for eid in ids:
                    unused_flow(eid)
                    if any(p.get('bank_flow_id') == eid for p in fs):
                        fail('bank_flow_already_allocated')
                    p = ref(eid, ('bank_in', 'bank_out'))
                    if p['bank_date'] != r['bank_date']:
                        fail('settlement_flow_date')
                    value = money(p['amount'])
                    if p['kind'] == 'bank_in':
                        received += value; line('unidentified_inflow', value)
                    else:
                        paid += value; line('unallocated_payment', -value)
                if received != draw or paid != principal + interest + fees:
                    fail('settlement_flow_components')
            else:
                fail('settlement_mode')
            line('debt:' + old, principal)
            line('debt:' + new, -draw)
            line('interest_payable:' + old, accrued)
            line('expense:interest', interest - accrued)
            line('expense:fees', fees)
    if sum((signed(x['amount']) for x in lines), ZERO):
        fail('unbalanced_journal')
    return lines


def relationships(rows, on):
    """Two alternative bases per group; estimates are never added to verified debt."""
    from .fin_debt import current_principal
    result = []
    rows = [r for r in rows if r['date'] <= on]
    for group in (r for r in rows if r['kind'] == 'financing_group'):
        gid = group['relationship_id']
        related = [r for r in rows if r.get('relationship_id') == gid]
        contracts = [r for r in related if r['kind'] == 'debt_contract']
        loan_ids={c['debt_id'] for c in contracts}
        related=[r for r in rows if r.get('relationship_id')==gid or r.get('debt_id') in loan_ids]
        values = [(c, current_principal(rows, c['debt_id'], on)) for c in contracts]
        known = sum((v for _, v in values if v is not None), ZERO)
        cancelled = {r['approval_event_id'] for r in related if r['kind'] == 'approval_cancel'}
        approvals = [r for r in related if r['kind'] == 'loan_approval' and r['event_id'] not in cancelled]
        intents = [r for r in related if r['kind'] == 'refinance_intent']
        estimate = None
        if intents:
            target = intents[-1]['new_debt_id']
            candidates = [r for r in approvals if r['debt_id'] == target]
            settled = any(r['kind'] == 'refinance_settlement' and r['intent_id'] == intents[-1]['event_id'] for r in related)
            current_balance=any(r['kind']=='debt_balance' and r.get('debt_id')==target and r.get('verified') and candidates and r['date']>=candidates[-1]['date'] for r in related)
            if candidates and not settled and not current_balance:
                estimate = candidates[-1]['approved_principal']
        obs = [r for r in related if r['kind'] == 'maintenance_observation']
        collateral = [r for r in related if r['kind'] == 'collateral_observation']
        basis = collateral[-1] if collateral else None
        principal = money(estimate) if estimate is not None else known if any(v is not None for _, v in values) else None
        computed = None
        if basis and basis.get('price') is not None and principal:
            computed = text(money(basis['quantity']) * money(basis['price']) / principal * 100)
        dates = [r['date'] for r in rows if r['kind'] == 'debt_balance' and r.get('verified') and any(c['debt_id'] == r['debt_id'] for c in contracts)]
        dates += [r['bank_date'] for r in related if r['kind']=='refinance_settlement']
        timeline = [dict(date=r['date'],kind=r['kind'],debt_id=r.get('debt_id'),new_debt_id=r.get('new_debt_id')) for r in related]
        for c in contracts+approvals:
            if c.get('maturity'):
                timeline.append(dict(date=c['maturity'],kind='contract_maturity',debt_id=c['debt_id']))
        for i in intents:
            if i.get('next_action_date'):
                timeline.append(dict(date=i['next_action_date'],kind='next_action'))
        result.append(dict(relationship_id=gid,label=group.get('label','融資關係'),currency=group['currency'],verified_principal=text(known) if any(v is not None for _, v in values) else None,verified_as_of=max(dates) if dates else None,estimated_principal=estimate,unknown_loans=sum(v is None for _,v in values),collateral_id=group.get('collateral_id'),observed_ratio=obs[-1]['ratio_percent'] if obs else None,observed_at=obs[-1]['observed_at'] if obs else None,computed_ratio=computed,quantity=basis['quantity'] if basis else None,price=basis.get('price') if basis else None,price_at=basis.get('price_at') if basis else None,principal_basis=text(principal),basis_status='核准金額情境，非已核餘額' if estimate is not None else '已核本金',threshold=basis.get('threshold_percent') if basis else None,timeline=sorted(timeline,key=lambda r:r['date']),scenarios=[dict(mode='repay',label='到期全還',principal_required=text(principal),interest=None,fees=None),dict(mode='rollover',label='續借假設',principal_required=None,interest=None,fees=None)],note='兩種本金口徑不可相加；續借、費息及新到期日須有實際證據。'))
    return result


def claims(rows):
    result=[]
    for c in (r for r in rows if r['kind']=='claim_candidate'):
        events=[r for r in rows if r.get('candidate_id')==c['event_id']]
        advances=sum((money(r['principal']) for r in events if r['kind']=='claim_advance'),ZERO)
        received=sum((money(r['principal']) for r in events if r['kind']=='claim_receipt'),ZERO)
        interest=sum((money(r.get('interest','0')) for r in events if r['kind']=='claim_receipt'),ZERO)
        fees=sum((money(r.get('fees','0')) for r in events),ZERO)
        known=any(r['kind']=='claim_advance' for r in events)
        remaining=advances-received if known else None
        result.append(dict(alias=c['counterparty_alias'],claim_id=c['claim_id'],currency=c['currency'],candidate_amount=c.get('proposed_amount'),advanced=text(advances) if known else None,principal=text(remaining),interest_received=text(interest) if known else None,fees=text(fees) if known else None,conservative_value=text(remaining*(1-money(c['impairment']))) if remaining is not None and c.get('impairment') is not None else None,funding_relationship=c.get('funding_relationship'),maturity=c.get('maturity'),status='已證實借出' if known else '待核，不列入資產',note='本金回收非收益；用途關聯不抵銷借款負債。'))
    return result


def validate_state(db):
    """Corrections may not leave an already closed loan with principal/tail charges."""
    from .fin_debt import current_principal, outstanding_dues
    all_rows=facts(db)
    for close in (r for r in all_rows if r['kind']=='debt_close'):
        rows=[r for r in all_rows if r['owner_id']==close['owner_id']]
        did=close['debt_id'];on=max(r['date'] for r in rows)
        intents={r['event_id']:r for r in rows if r['kind']=='refinance_intent'}
        payable=sum((money(r['amount']) for r in rows if r['kind']=='debt_interest_accrual' and r['debt_id']==did),ZERO)
        payable-=sum((money(r['accrued_interest']) for r in rows if r['kind']=='refinance_settlement' and intents[r['intent_id']]['debt_id']==did),ZERO)
        if current_principal(rows,did,close['date'])!=0 or current_principal(rows,did,on)!=0 or outstanding_dues(rows,did,on)!=0 or payable!=0:
            raise LedgerError('fin_closed_debt_has_outstanding_balance')
