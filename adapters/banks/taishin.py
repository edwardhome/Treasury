from .base import Bank

class Taishin(Bank):
    key='taishin';label='台新銀行'
    aliases=('台新', 'Taishin');domains=('taishinbank.com.tw',)
    parser_version='taishin-transfer-v3'
    def parse(self,m,context):
        from .atm import parse
        atm=parse(super().parse(m,context),m)
        if atm is not None:return atm
        from .notifications import patch
        return patch(self.parse_known(m,context),m)
    def parse_known(self,m,context):
        from .labelled import field,row,apply
        result=super().parse(m,context);text=m['text']
        if not any(t in m['subject'] for t in ('約定轉帳結果通知','交易成功結果通知')):return result
        if '交易成功' not in text or any(t in text for t in ('交易失敗','轉帳失敗')):return result
        # This domestic transfer template has a distinct outgoing account. The
        # recipient may also belong to the user, so classification stays unknown.
        item=row(field(text,'轉出時間') or field(text,'交易時間'),field(text,'轉帳金額'),field(text,'轉出帳號'),'bank_transfer_notification')
        return apply(result,item)
