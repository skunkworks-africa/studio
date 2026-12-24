"""Failure/cancellation cleanup independent of the main controller's exception path."""
import json
import os
from controller import ROOT, az, RG, vm_state, deallocate, rollback, set_tags

worker=vm_state()
if worker:
    tags=az('group','show','-n',RG).get('tags',{})
    try:
        rollback()
    finally:
        deallocate()
        set_tags({**tags,'deploymentFailed':'true'})
    print('GPU deallocated after workflow failure; automatic paid retries are latched off.')
