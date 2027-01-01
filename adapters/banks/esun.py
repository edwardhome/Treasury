from .base import Bank

class ESUN(Bank):
    key='esun';label='玉山銀行'
    aliases=('玉山銀行', '玉山網路銀行', '玉山綜合');domains=('esunbank.com',)

    parser_version='esun-bank-history-v1'
    def parse(self,m,context):
        result=super().parse(m,context)
        if '玉山網路銀行每日帳務訊息通知' in m['subject']:
            from adapters.finance.esun_bank import parse
            source=parse(context['raw'],{})
            result.update(rows=source['rows'],status='provisional' if source['rows'] and not source['blocked'] else 'missing',reason='forwarded_source_requires_review' if source['rows'] else 'layout_not_supported')
            for r in result['rows']:r['event_type']='bank_notification'
        return result
