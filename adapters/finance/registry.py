"""Allowlisted patch interface shared by future CARD adapters."""
from . import manual
from treasury.sync_core import LedgerError
PATCHES={'manual-v1':manual}
SUPPORT={'csv':'manual-v1','json':'manual-v1','eml':None,'pdf':None,'xml':None}

def parse(envelope,document,context):
    name=context.get('patch')
    if name not in PATCHES or not PATCHES[name].detect(envelope,document):raise LedgerError('finance_source_not_enabled')
    return PATCHES[name].parse(document,context)
