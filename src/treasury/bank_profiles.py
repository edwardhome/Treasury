"""Private account-use labels; never a balance, ledger event or transfer rule."""
import json
from .paths import check_path
from .sync_core import LedgerError

USES = {'active': '主要使用', 'card_payment': '繳卡費專用',
        'inactive': '少用／未使用', 'unused': '開戶後未使用', 'card_only': '僅信用卡'}


def load(paths, scope='all'):
    path = paths.imports / 'bank-profiles.json'
    if not path.exists():
        return []
    check_path(path, False)
    if path.is_symlink() or path.stat().st_size > 262144:
        raise LedgerError('bank_profiles_invalid')
    data = json.loads(path.read_text())
    if not isinstance(data, dict) or data.get('version') != 1 or not isinstance(data.get('profiles'), list):
        raise LedgerError('bank_profiles_invalid')
    result = []
    allowed = {'owner_id', 'institution', 'usage', 'note', 'account_key', 'settlement_broker'}
    seen = set()
    for row in data['profiles']:
        if (not isinstance(row, dict) or set(row) - allowed
                or not all(isinstance(v, str) and len(v) <= 300 for v in row.values())
                or not row.get('owner_id') or not row.get('institution') or row.get('usage') not in USES):
            raise LedgerError('bank_profiles_invalid')
        identity = (row['owner_id'], row['institution'], row.get('account_key'))
        if identity in seen:
            raise LedgerError('bank_profiles_duplicate')
        seen.add(identity)
        if scope == 'all' or row['owner_id'] == scope:
            result.append(dict(row, usage_label=USES[row['usage']]))
    return result
