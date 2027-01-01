from .base import Bank

class HSBC(Bank):
    key='hsbc';label='匯豐銀行'
    aliases=('匯豐', '滙豐', 'HSBC');domains=('hsbc.com.tw', 'hsbc.com')

    parser_version='notifications-v2'
    def parse(self,m,context):
        from .notifications import patch
        return patch(super().parse(m,context),m)
