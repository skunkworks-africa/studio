"""Reserve maximum runtime before allocating compute, including failed starts."""
import datetime
import math
import json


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
    # Also enforce a rolling 31-day allowance so a calendar-month reset cannot
    # double the spend inside the subscription's 20th-to-19th billing period.
    rolling = {}
    cutoff=(now.date()-datetime.timedelta(days=30)).strftime('%Y%m%d')
    for key,value in tags.items():
        if key.startswith('leaseDay'):
            if len(key)!=16 or not key[8:].isdigit():raise ValueError('Invalid rolling ledger key')
            if key[8:]>=cutoff:
                entry=json.loads(value)
                if len(entry)!=2 or any(not math.isfinite(float(n)) or float(n)<0 for n in entry):raise ValueError('Invalid rolling ledger value')
                rolling[key]=[float(n) for n in entry]
    today='leaseDay'+now.strftime('%Y%m%d')
    current=rolling.get(today,[0,0])
    rolling[today]=[current[0]+hours,current[1]+hours*hourly_zar*config['tax_and_price_margin']]
    if sum(x[0] for x in rolling.values())>config['max_reserved_hours'] or config['fixed_reserve_zar']+sum(x[1] for x in rolling.values())>config['budget_zar']:
        raise ValueError('Rolling 31-day GPU allowance exhausted')
    clean={k:v for k,v in tags.items() if not k.startswith('leaseDay')}
    clean.update({k:json.dumps(v,separators=(',',':')) for k,v in rolling.items()})
    # A lease must not spill into the next UTC accounting month.
    expiry = now + datetime.timedelta(hours=hours)
    if expiry.strftime('%Y-%m') != month:
        expiry = expiry.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return {**clean, 'budgetMonth': month, 'reservedHours': str(used + hours),
            'reservedComputeZar': str(reserved_cost),
            'leaseUntil': str(int(expiry.timestamp())), 'hourlyZar': str(hourly_zar),
            'managedBy': 'aistudio-github', 'budgetZar': str(config['budget_zar'])}
