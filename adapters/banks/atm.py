"""Labelled cardless-ATM evidence; never treat setup as a withdrawal.

Template is synthetic-tested only until a real setup/success pair is verified.
"""
import re
from datetime import datetime,timezone,timedelta
from .notifications import value,money_value


def timestamp(raw):
    m=re.search(r'(20\d{2})[/-](\d{1,2})[/-](\d{1,2})\s+(\d{1,2}):(\d{2})(?::(\d{2}))?',raw or '')
    if not m:return None
    try:return datetime(*[int(x or 0) for x in m.groups()],tzinfo=timezone(timedelta(hours=8))).isoformat()
    except ValueError:return None


def parse(result,message):
    subject,text=message['subject'],message['text']
    if '無卡提款' not in subject:return None
    kind='atm_failed' if re.search('失敗|過期|取消',subject) else 'atm_setup' if re.search('設定|預約',subject) else 'atm_success' if '成功' in subject else 'atm_unknown'
    acct=value(text,'提款帳號','扣款帳號','帳號')
    mask='****'+re.sub(r'\D','',acct)[-4:] if acct and re.search(r'\d{4}',acct) else None
    amount,currency=money_value(value(text,'提款金額','交易金額'))
    evidence=dict(kind=kind,masked_account=mask,reference=value(text,'交易序號','預約編號'),amount=amount,
                  currency=currency or 'TWD',at=timestamp(value(text,'交易時間','提款時間')),
                  valid_from=timestamp(value(text,'生效時間','設定時間')),
                  valid_until=timestamp(value(text,'有效期限','到期時間')))
    result.update(rows=[],atm_evidence=[evidence],status='missing',reason='atm_pair_requires_verification',product='bank')
    return result
