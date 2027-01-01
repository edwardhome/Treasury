from .base import Bank

class LINEBank(Bank):
    key='line';label='LINE Bank'
    aliases=('LINE Bank', 'LINE銀行', '連線商業銀行');domains=('linebank.com.tw',)
    parser_version='line-wallet-notification-v2'
    def parse(self,m,context):
        from .notifications import patch
        return patch(self.parse_known(m,context),m)
    def parse_known(self,m,context):
        from .labelled import field,row,apply
        result=super().parse(m,context);text=m['text']
        if '帳戶儲值交易成功' not in m['subject']:return result
        # A wallet top-up is a transfer candidate, never a consumption expense.
        account=field(text,'扣款帳號')
        if not account:
            import re
            match=re.search(r'LINE\s*Bank[^\r\n:：]*[:：]\s*(\d{5})\b',text,re.I)
            account=match[1] if match else None
        item=row(field(text,'交易時間'),field(text,'交易金額'),account,'wallet_transfer_notification')
        return apply(result,item)
