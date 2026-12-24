"""Guest-side expiry guard. Runs every minute independently of GitHub."""
import json
import pathlib
import subprocess
import time
import urllib.request


def fetch(url, headers):
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=10) as r:
        return json.load(r)


def main():
    statefile = pathlib.Path('/var/lib/aistudio/lease.json')
    saved = json.loads(statefile.read_text()) if statefile.exists() else {}
    try:
        meta = fetch('http://169.254.169.254/metadata/instance/compute?api-version=2021-02-01', {'Metadata': 'true'})
        tags = {x['name']: x['value'] for x in meta['tagsList']}
        expiry = int(tags['leaseUntil'])
        vm_id = meta['resourceId']
        saved = {'expiry': expiry, 'vm_id': vm_id}
        statefile.write_text(json.dumps(saved))
    except Exception:
        if not saved:
            saved = {'expiry': 0}
    if time.time() < saved['expiry']:
        return
    subprocess.run(['systemctl', 'stop', 'aistudio-gateway', 'comfyui'], check=False)
    # Deallocate through ARM: an OS shutdown alone does NOT stop Azure compute billing.
    try:
        token = fetch('http://169.254.169.254/metadata/identity/oauth2/token?api-version=2018-02-01&resource=https%3A%2F%2Fmanagement.azure.com%2F', {'Metadata': 'true'})['access_token']
        request = urllib.request.Request('https://management.azure.com' + saved['vm_id'] + '/deallocate?api-version=2024-07-01',
                                         data=b'', method='POST', headers={'Authorization': 'Bearer ' + token})
        with urllib.request.urlopen(request, timeout=30) as response:
            if response.status not in (200, 202):
                raise RuntimeError('Deallocation rejected')
    except Exception:
        # Keep timer alive to retry ARM rather than powering off and remaining billable.
        raise SystemExit('LEASE EXPIRED: deallocation retry required')


if __name__ == '__main__':
    main()
