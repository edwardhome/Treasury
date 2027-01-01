from .base import Bank

class TaipeiFubon(Bank):
    key='fubon';label='台北富邦'
    aliases=('台北富邦', '台北富邦銀行', '富邦銀行');domains=('fubon.com', 'fubonbank.com.tw')
    parser_version='fubon-card-authorization-v2'
    def parse(self,m,context):
        from .notifications import patch
        return patch(self.parse_known(m,context),m)
    def parse_known(self,m,context):
        from .labelled import field,row,apply
        result=super().parse(m,context);text=m['text']
        if '即時消費通知' not in m['subject']:return result
        if not (field(text,'授權金額') or '').startswith('NT$'):return result
        item=row(field(text,'消費日期'),field(text,'授權金額'),field(text,'卡號末四碼'),'card_authorization')
        result['product']='card'
        if item:item['confidence']='pending'
        return apply(result,item)
