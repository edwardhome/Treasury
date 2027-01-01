from .base import Bank

class SinoPac(Bank):
    key='sinopac';label='永豐銀行'
    aliases=('永豐', 'SinoPac');domains=('sinopac.com',)

    parser_version='notifications-v2'
    def parse(self,m,context):
        from .notifications import patch
        return patch(super().parse(m,context),m)
