"""Reserve maximum runtime before allocating compute, including failed starts."""
import datetime
import math


def reserve(config, tags, hourly_zar, now):
    if not math.isfinite(hourly_zar) or hourly_zar <= 0:
        raise ValueError('Missing usable current ZAR price')
    month = now.strftime('%Y-%m')
    used = float(tags.get('reservedHours', '0')) if tags.get('budgetMonth') == month else 0
    if not math.isfinite(used) or used < 0:
        raise ValueError('Invalid runtime ledger')
    # Never renew a running lease or refund reserved hours after a failed launch.
    hours = config['lease_hours']
    spent = float(tags.get('reservedComputeZar', str(used * hourly_zar * config['tax_and_price_margin']))) if tags.get('budgetMonth') == month else 0
    if not math.isfinite(spent) or spent < 0:
        raise ValueError('Invalid monetary ledger')
    reserved_cost = spent + hours * hourly_zar * config['tax_and_price_margin']
    projected = config['fixed_reserve_zar'] + reserved_cost
    if used + hours > config['max_reserved_hours'] or projected > config['budget_zar']:
        raise ValueError('Monthly runtime allowance exhausted')
    # A lease must not spill into the next UTC accounting month.
    expiry = now + datetime.timedelta(hours=hours)
    if expiry.strftime('%Y-%m') != month:
        expiry = expiry.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return {**tags, 'budgetMonth': month, 'reservedHours': str(used + hours),
            'reservedComputeZar': str(reserved_cost),
            'leaseUntil': str(int(expiry.timestamp())), 'hourlyZar': str(hourly_zar),
            'managedBy': 'aistudio-github', 'budgetZar': str(config['budget_zar'])}
