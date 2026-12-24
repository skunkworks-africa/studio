import datetime
import json
import pathlib
import sys
import unittest

sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from budget import reserve
C=json.loads((pathlib.Path(__file__).resolve().parents[1]/'config.json').read_text())


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.now=datetime.datetime(2026,12,24,8,tzinfo=datetime.timezone.utc)
    def test_initial_and_repeated_reservation_charge_full_lease(self):
        first=reserve(C,{},12,self.now)
        second=reserve(C,first,12,self.now)
        self.assertEqual(float(second['reservedHours']),12)
    def test_exhausted_runtime_refuses_even_cheap_compute(self):
        with self.assertRaises(ValueError):
            reserve(C,{'budgetMonth':'2026-12','reservedHours':'180'},0.1,self.now)
    def test_price_increase_refuses_before_spend(self):
        with self.assertRaises(ValueError):
            reserve(C,{'budgetMonth':'2026-12','reservedHours':'150'},25,self.now)
    def test_invalid_prices_and_ledger_refused(self):
        for value in [0,-1,float('nan'),float('inf')]:
            with self.assertRaises(ValueError):reserve(C,{},value,self.now)
        with self.assertRaises(ValueError):reserve(C,{'budgetMonth':'2026-12','reservedHours':'-1'},12,self.now)
    def test_new_month_resets_old_runtime(self):
        self.assertEqual(float(reserve(C,{'budgetMonth':'2026-11','reservedHours':'180'},12,self.now)['reservedHours']),6)
    def test_calendar_reset_does_not_reset_rolling_limit(self):
        tags={'budgetMonth':'2026-11','reservedHours':'180','leaseDay20261130':'[180,2808]'}
        with self.assertRaises(ValueError):reserve(C,tags,12,self.now)
    def test_price_drop_does_not_refund_reserved_money(self):
        tags={'budgetMonth':'2026-12','reservedHours':'6','reservedComputeZar':'3200'}
        with self.assertRaises(ValueError):reserve(C,tags,0.1,self.now)
    def test_lease_cannot_cross_month_boundary(self):
        now=datetime.datetime(2026,12,31,22,tzinfo=datetime.timezone.utc)
        result=reserve(C,{},12,now)
        expiry=datetime.datetime.fromtimestamp(int(result['leaseUntil']),datetime.timezone.utc)
        self.assertEqual(expiry,datetime.datetime(2027,1,1,tzinfo=datetime.timezone.utc))
