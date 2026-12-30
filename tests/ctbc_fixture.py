"""Entirely invented trust statement, never derived from a personal ledger."""
import csv,io
from decimal import Decimal
from adapters.finance.ctbc_trust import HEADERS,FOOTER

def statement(period='2030-01',withdrawal=False,zero=True,repeats=1,price='40.1234',amount='1003',contribution='1100'):
    rows=[]
    def section(title,kind):
        rows.append([title,'']);rows.extend([h+[''] for h in HEADERS[kind]])
    section('提存交易明細','contribution')
    rows.append([period+'-03','SYNTH-TRUST',contribution,contribution,'','',str(Decimal(contribution.replace(',',''))*2),''])
    rows.append(['合計','SYNTH-TRUST',contribution,contribution,'','',str(Decimal(contribution.replace(',',''))*2),''])
    rows.append([]);section('購股交易明細','purchase')
    for _ in range(repeats):
        for fund in ('公提','自提'):
            rows.append([period+'-05','SYNTH-TRUST',amount,price,'25','',''])
            rows.append([period+'-08',fund,'','','','','']);rows.append(['','',''])
    rows.append(['合計','SYNTH-TRUST',str(Decimal(amount.replace(',',''))*2*repeats),'',str(50*repeats),'',''])
    rows.append(['','','','','',''])
    if withdrawal:
        section('股數賣出/領回明細','withdrawal')
        for fund in ('公提','自提'):
            rows.append([period+'-09','SYNTH-TRUST','0','7','2','0',period+'-10','SYNTH-BANK','',''])
            rows.append([period+'-09',fund,'73.1234','','0','-2',period+'-10','SYNTH-DEST','',''])
        rows.append(['合計','SYNTH-TRUST','0','14','4','0','','','',''])
        rows.append(['','','','0','-4','','','',''])
    if zero:
        section('收入費用明細','income_expense')
        rows.append([period+'-28','TWD']+['0']*7+[''])
        rows.append(['合計','TWD']+['0']*7+[''])
    rows.append([FOOTER])
    stream=io.StringIO(newline='');csv.writer(stream).writerows(rows)
    return stream.getvalue()
