"""Read-only broker snapshot, independent from event-ledger accounting."""
from datetime import datetime
from decimal import Decimal
from .fubon import (FubonBroker, BrokerError, TW, _call, _data, _get, _enum,
                    _number, _symbol, _day, _read_private)


def normalize_quote(raw, symbol, now):
    if not isinstance(raw, dict) or raw.get('symbol') != symbol:
        raise BrokerError('market_response_schema')
    day = _day(raw.get('date'))
    if day > now.date().isoformat():
        raise BrokerError('market_future_date')
    # lastPrice includes trial matching; use only actual trades / closePrice.
    trade = raw.get('lastTrade') or {}
    price, micros = trade.get('price'), trade.get('time')
    if price is None or micros is None:
        price, micros = raw.get('closePrice'), raw.get('closeTime')
    price = _number(price, positive=True)
    micros = _number(micros, positive=True, integer=True)
    at = datetime.fromtimestamp(micros // 1000000, TW).replace(microsecond=micros % 1000000)
    if at.date().isoformat() != day or (at - now).total_seconds() > 60:
        raise BrokerError('market_time_mismatch')
    ref = raw.get('referencePrice')
    ref = _number(ref, positive=True) if ref is not None else None
    return {'symbol': symbol, 'name': str(raw.get('name') or symbol)[:80],
            'price': price, 'price_at': at.isoformat(), 'price_day': day,
            'reference_price': ref,
            'price_change_ratio': format(Decimal(price) / Decimal(ref) - 1, 'f') if ref else None,
            'is_close': raw.get('isClose') is True,
            'source': 'Fubon intraday.quote (actual trade)'}


class FubonQuotes(FubonBroker):
    def start_quotes(self):
        self._ready()
        if _read_private(self._credential_dir / 'MARKET_QUERY_CONFIRMED') != 'market-data-only':
            raise BrokerError('market_permission_unverified')
        _call(self._sdk.init_realtime)

    def snapshot(self, now=None, pause=lambda: None, symbols=()):
        self._ready()
        now = now or datetime.now(TW)
        inventory = _data(_call(self._sdk.accounting.inventories, self._account))
        pause()
        check_rows = _data(_call(self._sdk.accounting.unrealized_gains_and_loses, self._account))
        totals, costs = {}, {}
        for row in check_rows:
            self._owned(row)
            if _enum(_get(row, 'order_type')) != 'Stock':
                raise BrokerError('position_kind_unsupported')
            symbol = _symbol(_get(row, 'stock_no'))
            quantity = _number(_get(row, 'today_qty'), integer=True)
            totals[symbol] = totals.get(symbol, 0) + quantity
            cost = _get(row, 'cost_price', None)
            value = Decimal(_number(cost)) * quantity if cost is not None else None
            costs[symbol] = costs.get(symbol, Decimal(0)) + value if costs.get(symbol, Decimal(0)) is not None and value is not None else None
        holdings, seen, priced, issues, quotes = [], set(), Decimal(0), [], {}
        requested = {_symbol(s) for s in symbols}
        if len(requested) > 100:
            raise BrokerError('market_universe_limit')
        if len(inventory) > 100:
            raise BrokerError('inventory_limit_exceeded')
        for row in inventory:
            self._owned(row)
            if _enum(_get(row, 'order_type')) != 'Stock':
                raise BrokerError('position_kind_unsupported')
            symbol = _symbol(_get(row, 'stock_no'))
            if symbol in seen:
                raise BrokerError('inventory_duplicate_symbol')
            seen.add(symbol)
            day = _day(_get(row, 'date'))
            if day > now.date().isoformat():
                raise BrokerError('inventory_future_date')
            regular = _number(_get(row, 'today_qty'), integer=True)
            odd_row = _get(row, 'odd', None)
            odd = _number(_get(odd_row, 'today_qty'), integer=True) if odd_row is not None else 0
            qty = regular + odd
            verified = totals.get(symbol) == qty
            item = {'symbol': symbol, 'name': symbol, 'regular_quantity': str(regular),
                    'odd_quantity': str(odd), 'quantity': str(qty) if verified else None,
                    'quantity_verified': verified, 'inventory_day': day,
                    'price': None, 'value': None, 'price_at': None,
                    'cost_estimate': format(costs[symbol], 'f') if verified and costs.get(symbol) is not None else None,
                    'cost_source': 'Fubon cost_price × quantity; reference basis, historical fees unverified'}
            if not verified:
                issues.append({'symbol': symbol, 'reason': 'quantity_crosscheck_failed'})
            try:
                pause()
                raw = _call(lambda: self._sdk.marketdata.rest_client.stock.intraday.quote(symbol=symbol))
                item.update(normalize_quote(raw, symbol, now))
                quotes[symbol] = normalize_quote(raw, symbol, now)
                if verified:
                    value = Decimal(item['price']) * qty
                    item['value'] = format(value, 'f')
                    priced += value
            except BrokerError as exc:
                issues.append({'symbol': symbol, 'reason': exc.category})
            holdings.append(item)
        # Market data is shared across custodians; quote every ledger symbol,
        # including instruments absent from this broker's inventory.
        for symbol in sorted(requested - seen):
            try:
                pause()
                raw = _call(lambda: self._sdk.marketdata.rest_client.stock.intraday.quote(symbol=symbol))
                quotes[symbol] = normalize_quote(raw, symbol, now)
            except BrokerError as exc:
                issues.append({'symbol': symbol, 'reason': exc.category})
        if any(qty and symbol not in seen for symbol, qty in totals.items()):
            raise BrokerError('inventory_crosscheck_missing_symbol')
        holdings.sort(key=lambda x: (x['value'] is None, -Decimal(x['value'] or '0'), x['symbol']))
        missing = sum(x['value'] is None for x in holdings)
        return {'schema_version': 1, 'scope': 'all', 'source': 'Fubon read-only queries',
                'currency': 'TWD', 'as_of': now.isoformat(), 'revision': int(now.timestamp() * 1000000),
                'status': 'ok', 'quality': 'partial' if issues else 'observed',
                'holdings': holdings, 'quotes': quotes, 'priced_stock_value': format(priced, 'f'),
                'stock_value': None if missing else format(priced, 'f'),
                'unpriced_count': missing, 'issues': issues,
                'note': '券商帳戶查詢快照，與事件帳本分開；不代表完整總資產或累積損益。'}
