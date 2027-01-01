"""One portfolio: ledger quantities from every custodian, shared market quotes."""
from copy import deepcopy
from decimal import Decimal
from .model import number, text, ZERO
from .portfolio import build_report
from .workflows import enrich
from .analytics import snapshot


def market_symbols(report):
    return {a['symbol'] for a in report['assets']
            if a['asset_class'] == 'listed_stock' and a['currency'] == 'TWD'
            and a['symbol'] and number(a['quantity']) > 0}


def build_unified(db, market, on):
    report = build_report(db, on, scope='all')
    quotes = market.get('quotes', {})
    # Use the latest observed session across held symbols, including after midnight.
    price_day = max((q['price_day'] for symbol, q in quotes.items()
                     if symbol in market_symbols(report) and q['price_day'] <= on), default=None)
    old_asset_warnings = {(a['lot_id'], w) for a in report['assets'] for w in a['warnings']}
    extra_warnings = [w for w in report['warnings'] if (w.get('lot_id'), w['reason']) not in old_asset_warnings]
    old_priced = number(report['totals']['priced_assets'])
    estimate, estimate_base, missing, priced = ZERO, ZERO, [], ZERO
    for asset in report['assets']:
        symbol = asset['symbol']
        qty = number(asset['quantity'])
        quoted = asset['asset_class'] == 'listed_stock' and asset['currency'] == 'TWD' and symbol in quotes and quotes[symbol]['price_day']<=on
        asset['manual_reference_price'] = asset['reference_price']
        if quoted:
            quote = quotes[symbol]
            price = number(quote['price'])
            value = qty * price
            # Pending investments remain distinct; they are not exchange-traded holdings.
            if number(asset['pending_quantity']):
                quoted = False
            else:
                old_price = number(asset['reference_price'], True)
                asset.update(reference_price=text(price), reference_value=text(value),
                             converted_value=text(value), valuation_date=quote['price_day'],
                             valuation_method='富邦行情（跨券商共用）', price_at=quote['price_at'],
                             unrealized_change=text(value-number(asset['cost'])) if asset['cost'] is not None else None)
                liquidatable = db.execute('SELECT liquidatable FROM instruments WHERE instrument_id=?', (asset['instrument_id'],)).fetchone()[0]
                if liquidatable:
                    asset['liquidatable_value'] = text(max(qty-number(asset['locked_quantity']), ZERO) * price)
                elif old_price and asset['liquidatable_value'] is not None:
                    asset['liquidatable_value'] = text(number(asset['liquidatable_value']) * price / old_price)
                asset['warnings'] = [w for w in asset['warnings'] if not w.startswith(('手動參考股價', '價格逾期', '缺估值'))]
                asset['valuations'] = deepcopy(asset['valuations']) + [{
                    'effective_date': quote['price_day'], 'recorded_at': market['as_of'],
                    'price': text(price), 'currency': 'TWD', 'method': 'market',
                    'verification': 'verified', 'comparable': True, 'adopted': True,
                    'share_class': asset['share_class'], 'source': quote['source']}]
                # Session dates are quote context, not requests for manual data.
        if asset['asset_class'] == 'listed_stock' and qty > 0:
            quote = quotes.get(symbol) if quoted else None
            if quote and quote.get('reference_price') is not None and quote['price_day'] == price_day:
                ref = number(quote['reference_price'])
                estimate += qty * (number(quote['price']) - ref)
                estimate_base += qty * ref
            else:
                missing.append(symbol or asset['instrument_id'])
        if asset['converted_value'] is not None:
            priced += number(asset['converted_value'])
    report['totals']['priced_assets'] = text(priced)
    report['totals']['excluded_asset_count'] = sum(a['converted_value'] is None for a in report['assets'])
    report['totals']['liquidatable_value'] = text(sum((number(a['liquidatable_value']) for a in report['assets'] if a['liquidatable_value'] is not None), ZERO))
    if report['totals']['cumulative_pnl'] is not None:
        report['totals']['cumulative_pnl'] = text(number(report['totals']['cumulative_pnl'], signed=True) + priced-old_priced)
    report['warnings'] = extra_warnings + [{'lot_id': a['lot_id'], 'instrument': a['name'], 'reason': reason}
                          for a in report['assets'] for reason in a['warnings']]
    report = enrich(db, report)
    from .trust_market import mark
    mark(report,market)
    from .trade_history import mark_broker
    mark_broker(report['analytics'].get('trade_history'),market)
    groups = report['analytics']['holdings']
    all_groups = groups + [g for rows in report['analytics']['holdings_by_account'].values() for g in rows]
    for group in all_groups:
        quote = quotes.get(group['symbol'])
        if quote and group['asset_class'] == 'listed_stock' and group['currency'] == 'TWD':
            group['change_ratio'] = quote['price_change_ratio']
            group['price_at'] = quote['price_at']
            group['price_change_estimate'] = text(number(group['quantity']) * (number(quote['price']) - number(quote['reference_price']))) if quote.get('reference_price') is not None and quote['price_day'] == price_day else None
    # Reuse completeness checks; current-share price movement is not full daily P&L.
    daily = snapshot(db, on, 'all', reason='read-only quote preview', commit=False)
    actual = number(daily['daily_pnl'], True, True)
    if actual is not None:
        actual += priced-old_priced
    unrealized, cost_missing = ZERO, False
    for asset in report['assets']:
        if asset['unrealized_change'] is None:
            cost_missing = True
        elif asset['currency'] == report['base_currency']:
            unrealized += number(asset['unrealized_change'], signed=True)
        elif asset['converted_value'] is not None and number(asset['reference_value'], True):
            unrealized += number(asset['unrealized_change'], signed=True) * number(asset['converted_value']) / number(asset['reference_value'])
        else:
            cost_missing = True
    report['analytics']['unified'] = {
        'as_of': market['as_of'], 'revision': market['revision'], 'status': market['status'],
        'next_check_seconds': market.get('next_check_seconds', 60),
        'daily_pnl': text(actual), 'daily_return': None,
        'total_value': text(number(daily['total_value']) + priced-old_priced) if daily['total_value'] is not None else None,
        'unrealized_pnl': None if cost_missing else text(unrealized),
        'available_cash': daily['cash'],
        'price_day': price_day,
        'market_notices': [dict(symbol=s, price_day=quotes[s]['price_day'],
                                reason='行情尚未更新至最近交易日')
                           for s in sorted(market_symbols(report) & set(quotes))
                           if quotes[s]['price_day'] < price_day] if price_day else [],
        'price_change_estimate': None if missing or price_day is None else text(estimate),
        'price_change_return': text(estimate/estimate_base) if not missing and estimate_base else None,
        'estimate_note': '以目前上市櫃股數乘最近一個交易日價差估算，未含該日買賣、費稅與收益；不是完整投資損益。',
        'api_priced_symbols': sorted(market_symbols(report) & set(quotes)),
        'missing_symbols': missing, 'daily_pnl_reasons': daily['reasons'],
        'quantity_source': 'event_ledger', 'price_source': 'Fubon market data across custodians',
        'trade_sync': market.get('trade_sync', {'status':'account_mapping_required'}),
    }
    from .settlements import report as settlement_report
    report['analytics']['settlements'] = settlement_report(db,'all',on)
    report['analytics']['settlements']['sync'] = market.get('settlement_sync')
    from .finance import summary
    report['analytics']['finance'] = summary(db, report)
    return {'scope': 'all', 'revision': market['revision'], 'as_of': market['as_of'],
            'status': market['status'], 'report': report}
