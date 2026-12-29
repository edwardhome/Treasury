"""Reserved adapter: deliberately fails closed until a format is validated."""
from .base import EmailError
def parse(*args,**kwargs):raise EmailError('capital_not_supported')
