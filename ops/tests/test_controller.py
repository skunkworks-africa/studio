import datetime
import importlib
import json
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
import controller

class ControllerTests(unittest.TestCase):
    def test_zero_quota_never_creates_resources(self):
        with tempfile.TemporaryDirectory() as folder:
            root=pathlib.Path(folder)
            (root/'gpu-readiness.json').write_text(json.dumps({'regions':[{'ready':False}],'errors':[]}))
            def read(*args,**kwargs):
                if args[:2]==('account','show'):return {'id':controller.SUB}
                if args[:2]==('group','show'):return {'tags':{}}
                raise AssertionError(args)
            with patch.object(controller,'ROOT',root),patch.object(controller,'vm_state',return_value=None),patch.object(controller,'az',side_effect=read),patch.object(controller,'provision') as create:
                controller.main()
                create.assert_not_called()
    def test_expired_worker_is_deallocated_not_renewed(self):
        worker={'hardwareProfile':{'vmSize':controller.C['sku']},'location':'westeurope','powerState':'VM running'}
        def read(*args,**kwargs):
            return {'id':controller.SUB} if args[:2]==('account','show') else {'tags':{'leaseUntil':'0'}}
        with patch.object(controller,'vm_state',return_value=worker),patch.object(controller,'az',side_effect=read),patch.object(controller,'actual_cost',return_value=0),patch.object(controller,'deallocate') as stop,patch.object(controller,'reserve') as reserve:
            controller.main()
            stop.assert_called_once()
            reserve.assert_not_called()
    def test_cost_api_failure_deallocates_running_worker(self):
        worker={'hardwareProfile':{'vmSize':controller.C['sku']},'location':'westeurope','powerState':'VM running'}
        def read(*args,**kwargs):return {'id':controller.SUB} if args[:2]==('account','show') else {'tags':{'leaseUntil':'9999999999'}}
        with patch.object(controller,'vm_state',return_value=worker),patch.object(controller,'az',side_effect=read),patch.object(controller,'actual_cost',side_effect=RuntimeError('unavailable')),patch.object(controller,'deallocate') as stop:
            with self.assertRaises(RuntimeError):controller.main()
            stop.assert_called_once()
    def test_wrong_subscription_refuses_everything(self):
        with patch.object(controller,'az',return_value={'id':'wrong'}),patch.object(controller,'vm_state') as vm:
            with self.assertRaises(RuntimeError):controller.main()
            vm.assert_not_called()
