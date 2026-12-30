"""Strict offline CTBC employee-trust CSV parser; never posts or accesses a network."""
import csv,io,re,hashlib,json
from collections import defaultdict
from datetime import date
from decimal import Decimal,InvalidOperation
VERSION='ctbc.employee_trust.csv.v1'
SECTIONS={'提存交易明細':'contribution','購股交易明細':'purchase','股數賣出/領回明細':'withdrawal','收入費用明細':'income_expense'}
HEADERS={
 'contribution':[['交易日期','投資標的','公提','自提','提撥年度','領回年度','合計']],
 'purchase':[['交易起日','投資標的','購股金額','購入單價','購入股數','提撥年度'],['交易迄日','提存別','','','','領回年度']],
 'withdrawal':[['交易起日','投資標的','賣出數量','領回數量','交易手續費','成交金額','現金付款日','銀行帳號','提撥年度'],['交易迄日','提存別','賣出單價','','應付費用','領回金額','股數匯撥日','證券帳號','領回年度']],
 'income_expense':[['入扣帳日期','幣別','利息總額','出借收入','其他收入','信託管理費','其他費用','各項稅額','代付保險費']]}
FOOTER='金額除另有註明者外，均以新台幣元為單位'
EXPENSES=('interest','lending','other_income','management_fee','other_fee','tax','insurance')

def encoded(v):return json.dumps(v,sort_keys=True,ensure_ascii=False,separators=(',',':'))
def digest(v):return hashlib.sha256(encoded(v).encode()).hexdigest()
def value(v):
    v=v.strip()
    if not v:return None
    if not re.fullmatch(r'[+-]?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?',v):raise ValueError('invalid_number')
    d=Decimal(v.replace(',',''))
    if not d.is_finite():raise ValueError('invalid_number')
    return format(d,'f')
def num(v):return Decimal(v) if v is not None else None
def dec(v):
    d=Decimal(v);return format(d.normalize(),'f') if d else '0'
def day(v,optional=False):
    if not v.strip() and optional:return None
    if not re.fullmatch(r'\d{4}[/-]\d{1,2}[/-]\d{1,2}',v.strip()):raise ValueError('invalid_date')
    y,m,d=map(int,re.split('[/-]',v.strip()));return date(y,m,d).isoformat()
def currency(v):
    if v in ('TWD','新台幣','新臺幣','台幣','臺幣'):return 'TWD'
    if re.fullmatch('[A-Z]{3}',v):return v
    raise ValueError('currency_unknown')
def blank(r):return not any(r) or all(not c or re.fullmatch(r'[-=─_]+',c) for c in r)
def account_key(raw,source):return digest(['private-account',source,re.sub(r'\s','',raw)]) if raw.strip() else None

def decode(document):
    if isinstance(document,str):return document,'unicode'
    if document.startswith(b'\xef\xbb\xbf'):return document.decode('utf-8-sig',errors='strict'),'utf-8-bom'
    try:return document.decode('utf-8',errors='strict'),'utf-8'
    except UnicodeDecodeError:return document.decode('cp950',errors='strict'),'cp950'

def detect(envelope,document):
    try:s,_=decode(document)
    except (UnicodeDecodeError,ValueError):return False
    return envelope.get('format')=='csv' and '提存交易明細' in s and '購股交易明細' in s

def economic(row):
    r={k:v for k,v in row.items() if k not in ('lines','identity','content_hash','occurrence','field_evidence','warnings')}
    for k,v in list(r.items()):
        if isinstance(v,str) and re.fullmatch(r'[+-]?\d+(?:\.\d+)?',v) and k not in ('contribution_year','redemption_year'):r[k]=dec(v)
    return r

def key(row,source):
    return digest([source,row['section'],row.get('symbol'),row['start'],row['end'],row.get('fund'),row.get('contribution_year'),row.get('redemption_year'),row.get('currency'),row.get('external_id')])

def parse(document,context):
    filename=context.get('filename','input.csv');source=context.get('source_id','unspecified')
    errors=[];warnings=[];candidates=[];sections=[];fields={};active=None;pending=None;totals=[];currency_default=None;encoding=None
    def issue(code,line,section=None):errors.append(dict(file=filename,section=section or active,line=line,reason=code))
    try:s,encoding=decode(document)
    except UnicodeDecodeError:return dict(candidates=[],errors=[dict(file=filename,section=None,line=1,reason='invalid_encoding')],warnings=[],encoding=None,version=VERSION,sections=[],sha256=hashlib.sha256(document).hexdigest())
    if '\x00' in s:issue('nul_character',1)
    records=[]
    try:
        reader=csv.reader(io.StringIO(s,newline=''),strict=True);previous=0
        for r in reader:
            records.append((previous+1,[c.strip() for c in r]));previous=reader.line_num
    except csv.Error:issue('invalid_csv_quoting',previous+1)
    if any(r and r[0]==FOOTER for _,r in records):currency_default='TWD'
    else:currency_default=context.get('default_currency')
    i=0;header_expected=0;total_seen=False;await_total_cont=False
    def require(row,n):
        if len(row)<n:raise ValueError('missing_columns')
    def number(row,index,required=True,nonnegative=False):
        if index>=len(row):raise ValueError('missing_columns')
        v=value(row[index])
        if required and v is None:raise ValueError('required_number_missing')
        if nonnegative and v is not None and num(v)<0:raise ValueError('negative_quantity_or_amount')
        return v
    while i<len(records):
        line,r=records[i];i+=1
        if blank(r):continue
        if r[0]==FOOTER:
            if pending:issue('orphan_first_row',pending[0]);pending=None
            if active and not total_seen:issue('section_total_missing',line)
            active=None;continue
        if r[0] in SECTIONS:
            if pending:issue('orphan_first_row',pending[0]);pending=None
            if active and not total_seen:issue('section_total_missing',line)
            active=SECTIONS[r[0]]
            if active in sections:issue('duplicate_section',line)
            if sections and list(HEADERS).index(active)<=list(HEADERS).index(sections[-1]):issue('section_order_invalid',line)
            sections.append(active);fields[active]=[];header_expected=len(HEADERS[active]);total_seen=False;await_total_cont=False
            continue
        if not active:issue('unknown_section_or_text',line);continue
        try:
            if header_expected:
                expected=HEADERS[active][len(HEADERS[active])-header_expected]
                require(r,len(expected))
                if r[:len(expected)]!=expected:raise ValueError('header_mismatch')
                extras=[c for c in r[len(expected):] if c]
                if any(c not in ('幣別','交易識別碼') for c in extras):raise ValueError('unknown_header_column')
                fields[active].append(r);header_expected-=1;continue
            if r[0] in ('合計','小計'):
                if pending:issue('orphan_first_row',pending[0]);pending=None
                total_seen=True;totals.append((active,line,r));await_total_cont=active=='withdrawal';continue
            if total_seen:
                if await_total_cont and not any(r[:3]):
                    present=[n for n,c in enumerate(r) if c]
                    if present not in ([3,4],[4,5]):raise ValueError('subtotal_continuation_layout')
                    totals.append(('withdrawal_cont',line,[r[present[0]],r[present[1]]]))
                    await_total_cont=False;continue
                raise ValueError('unexpected_row_after_total')
            data_head=fields[active][1 if pending else 0]
            if any(r[len(data_head):]):raise ValueError('unexpected_data_column')
            if active in ('purchase','withdrawal') and pending is None:
                require(r,len(HEADERS[active][0]));day(r[0]);pending=(line,r);continue
            if active in ('purchase','withdrawal'):
                first_line,first=pending;pending=None;require(r,len(HEADERS[active][1]));start=day(first[0]);end=day(r[0])
                if end<start:raise ValueError('date_range_reversed')
                if r[1] not in ('公提','自提'):raise ValueError('fund_type_or_second_row_invalid')
                for idx,title in enumerate(HEADERS[active][1]):
                    if title=='' and r[idx]:raise ValueError('unexpected_second_row_column')
                row=dict(section=active,start=start,end=end,symbol=first[1],fund='company' if r[1]=='公提' else 'self',contribution_year=first[5 if active=='purchase' else 8] or None,redemption_year=r[5 if active=='purchase' else 8] or None,lines=[first_line,line])
                head=fields[active][0]
                row['currency']=currency(first[head.index('幣別')]) if '幣別' in head else currency_default
                if '交易識別碼' in head:row['external_id']=first[head.index('交易識別碼')] or None
                if active=='purchase':
                    row.update(amount=number(first,2,nonnegative=True),price=number(first,3,nonnegative=True),quantity=number(first,4,nonnegative=True))
                    if num(row['quantity'])<=0:raise ValueError('purchase_quantity_not_positive')
                    row['price_check_difference']=dec(num(row['amount'])-num(row['price'])*num(row['quantity']))
                else:
                    row.update(sold=number(first,2,nonnegative=True),withdrawn=number(first,3,nonnegative=True),fee=number(first,4,nonnegative=True),sale_amount=number(first,5,nonnegative=True),cash_date=day(first[6],True),bank_key=account_key(first[7],source),price=number(r,2,False,True),payable_fee=number(r,4,nonnegative=True),redemption_amount=number(r,5),transfer_date=day(r[6],True),securities_key=account_key(r[7],source))
                    if num(row['sold'])==0 and num(row['sale_amount'])!=0:raise ValueError('sale_amount_without_sale')
                    if num(row['withdrawn'])>0 and not row['transfer_date']:raise ValueError('transfer_date_missing')
                    row['effective_fee']=dec(num(row['fee'])+num(row['payable_fee']))
                    negative=-num(row['redemption_amount']) if num(row['redemption_amount'])<0 else Decimal(0)
                    if negative and negative!=num(row['effective_fee']):row.setdefault('warnings',[]).append('fee_representation_unresolved')
                    if num(row['sold'])>0 and num(row['withdrawn'])>0 and num(row['effective_fee']):row.setdefault('warnings',[]).append('mixed_sale_transfer_fee_allocation_required')
                    if num(row['effective_fee']):row.setdefault('warnings',[]).append('fee_funding_source_required')
            elif active=='contribution':
                require(r,7);row=dict(section=active,start=day(r[0]),end=day(r[0]),symbol=r[1],company=number(r,2,nonnegative=True),self=number(r,3,nonnegative=True),contribution_year=r[4] or None,redemption_year=r[5] or None,total=number(r,6,nonnegative=True),fund=None,lines=[line]);head=fields[active][0]
                if num(row['company'])+num(row['self'])!=num(row['total']):raise ValueError('contribution_total_mismatch')
                row['currency']=currency(r[head.index('幣別')]) if '幣別' in head else currency_default
                if '交易識別碼' in head:row['external_id']=r[head.index('交易識別碼')] or None
            else:
                require(r,9);row=dict(section=active,start=day(r[0]),end=day(r[0]),symbol=None,fund=None,currency=currency(r[1]),lines=[line])
                row.update({k:number(r,j+2) for j,k in enumerate(EXPENSES)})
                row['all_zero']=all(num(row[k])==0 for k in EXPENSES)
            if not row['currency']:raise ValueError('default_currency_missing')
            if active!='income_expense' and not row['symbol']:raise ValueError('symbol_missing')
            if any(num(row[k])!=num(row[k]).to_integral_value() for k in ('quantity','sold','withdrawn') if row.get(k) is not None):raise ValueError('noninteger_stock_quantity')
            row['identity']=key(row,source);row['content_hash']=digest(economic(row));candidates.append(row)
        except (ValueError,InvalidOperation,IndexError) as exc:
            issue(str(exc) if str(exc) in {'unexpected_data_column','missing_columns','required_number_missing','negative_quantity_or_amount','header_mismatch','unknown_header_column','subtotal_continuation_layout','unexpected_row_after_total','date_range_reversed','fund_type_or_second_row_invalid','unexpected_second_row_column','purchase_quantity_not_positive','sale_amount_without_sale','transfer_date_missing','contribution_total_mismatch','default_currency_missing','symbol_missing','noninteger_stock_quantity','invalid_number','invalid_date','currency_unknown'} else 'invalid_row',line)
    if pending:issue('orphan_first_row',pending[0])
    if active and (header_expected or not total_seen):issue('section_header_or_total_missing',records[-1][0] if records else 1)
    if not {'contribution','purchase'}.issubset(sections):issue('required_section_missing',1)
    for section,line,r in totals:
        try:
            selected=[x for x in candidates if x['section']==('withdrawal' if section=='withdrawal_cont' else section)]
            if section=='withdrawal_cont':pairs=[('payable_fee',0),('redemption_amount',1)]
            elif section=='contribution':pairs=[('company',2),('self',3),('total',6)]
            elif section=='purchase':pairs=[('amount',2),('quantity',4)]
            elif section=='withdrawal':pairs=[('sold',2),('withdrawn',3),('fee',4),('sale_amount',5)]
            else:
                selected=[x for x in selected if x['currency']==currency(r[1])];pairs=[(k,j+2) for j,k in enumerate(EXPENSES)]
            if section not in ('income_expense','withdrawal_cont') and len(r)>1 and r[1]:selected=[x for x in selected if x['symbol']==r[1]]
            for k,idx in pairs:
                if num(number(r,idx))!=sum((num(x[k]) for x in selected),Decimal(0)):raise ValueError('subtotal_mismatch')
        except (ValueError,InvalidOperation,IndexError):issue('subtotal_mismatch',line,section)
    if 'withdrawal' in sections and not any(t[0]=='withdrawal_cont' for t in totals):issue('subtotal_continuation_missing',records[-1][0])
    seen=defaultdict(int)
    for row in candidates:
        seen[row['identity']]+=1;row['occurrence']=seen[row['identity']]
        row['field_evidence']={k:dict(lines=row['lines']) for k in row if k not in ('field_evidence','lines')}
    return dict(candidates=candidates,errors=errors,warnings=warnings,encoding=encoding,version=VERSION,sha256=hashlib.sha256(document if isinstance(document,bytes) else document.encode()).hexdigest(),sections=sections)
