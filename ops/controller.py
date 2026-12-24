"""Idempotent, single-worker controller. Runs only on trusted main via Azure OIDC."""
import base64
import datetime
import json
import os
import pathlib
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from budget import reserve

ROOT = pathlib.Path(__file__).resolve().parent.parent
C = json.loads((ROOT / 'ops/config.json').read_text())
SUB, RG, VM = C['subscription'], C['resource_group'], C['vm']
SCOPE = f'/subscriptions/{SUB}/resourceGroups/{RG}'
VMID = SCOPE + '/providers/Microsoft.Compute/virtualMachines/' + VM
RUNTIME = SCOPE + '/providers/Microsoft.ManagedIdentity/userAssignedIdentities/aistudio-gpu-runtime'
VAULT = 'skw-aistudio-gpu-9f19'


def az(*args, timeout=900):
    for attempt in range(5):
        result = subprocess.run(['az', *args, '--only-show-errors', '-o', 'json'], capture_output=True, text=True, timeout=timeout)
        throttled = '429' in result.stderr or 'TooManyRequests' in result.stderr
        if result.returncode and throttled and 'Microsoft.CostManagement/query' in ' '.join(args) and attempt < 4:
            time.sleep(min(60, 15 * 2**attempt))
            continue
        break
    if result.returncode:
        # Error output may include secret-valued requests; never publish it wholesale.
        codes = re.findall(r'\(([A-Za-z0-9._-]{2,80})\)', result.stderr)
        raise RuntimeError('Azure command failed: ' + ' '.join(args[:3]) + f' (exit {result.returncode}; code {codes[0] if codes else "unclassified"})')
    return json.loads(result.stdout) if result.stdout.strip() else None


def rest(method, path, body=None):
    args = ['rest', '--method', method, '--url', 'https://management.azure.com' + path]
    if body is not None:
        folder = ROOT / '.runtime'
        folder.mkdir(exist_ok=True)
        file = folder / 'request.json'
        file.write_text(json.dumps(body))
        args += ['--body', '@' + str(file)]
    return az(*args)


def vm_state():
    values = az('vm', 'list', '-g', RG, '--show-details')
    others = [v for v in values if v['name'] != VM]
    if others:
        raise RuntimeError('Unexpected VM in dedicated GPU group; refusing additional compute')
    return next(iter(values), None)


def price(region):
    query = f"armRegionName eq '{region}' and armSkuName eq '{C['sku']}' and priceType eq 'Consumption'"
    url = 'https://prices.azure.com/api/retail/prices?' + urllib.parse.urlencode({'currencyCode': "'ZAR'", '$filter': query})
    items = []
    while url:
        with urllib.request.urlopen(url, timeout=45) as response:
            page = json.load(response)
        items.extend(page['Items'])
        url = page.get('NextPageLink')
    eligible = [p for p in items if p['currencyCode'] == 'ZAR' and p['unitOfMeasure'] == '1 Hour'
                and 'Windows' not in p['productName'] and 'Spot' not in p['skuName']
                and 'Low Priority' not in p['skuName'] and p.get('isPrimaryMeterRegion', True)]
    if not eligible:
        raise RuntimeError('Cannot verify current Linux T4 ZAR pricing')
    return max(float(p['retailPrice']) for p in eligible)


def set_tags(tags):
    az('tag', 'update', '--resource-id', SCOPE, '--operation', 'Replace', '--tags', *[f'{k}={v}' for k,v in tags.items()])
    if vm_state():
        lease_tags={k:v for k,v in tags.items() if not k.startswith('leaseDay')}
        az('tag', 'update', '--resource-id', VMID, '--operation', 'Merge', '--tags', *[f'{k}={v}' for k,v in lease_tags.items()])


def budget_alert():
    now = datetime.datetime.now(datetime.timezone.utc)
    start = now.strftime('%Y-%m-01T00:00:00Z')
    body = {'properties': {'category':'Cost','amount':5000,'timeGrain':'Monthly',
        'timePeriod': {'startDate':start,'endDate':f'{now.year+10}-01-01T00:00:00Z'},
        'notifications': {}}}
    rest('put', SCOPE + '/providers/Microsoft.Consumption/budgets/aistudio-gpu-monthly?api-version=2023-11-01', body)


def actual_cost():
    result = rest('post', SCOPE + '/providers/Microsoft.CostManagement/query?api-version=2023-11-01',
                  {'type':'ActualCost','timeframe':'MonthToDate','dataset':{'granularity':'None',
                   'aggregation':{'totalCost':{'name':'Cost','function':'Sum'}}}})
    props = result['properties']
    if props.get('nextLink'):
        raise RuntimeError('Incomplete billing response')
    cols = [x['name'] for x in props['columns']]
    rows = props.get('rows', [])
    if not rows:
        return 0
    amount_col = next(i for i,n in enumerate(cols) if n in ('Cost','PreTaxCost'))
    currency_col = cols.index('Currency')
    if any(r[currency_col] != 'ZAR' for r in rows):
        raise RuntimeError('Billing currency is not ZAR')
    return sum(float(r[amount_col]) for r in rows)


def cloud_init():
    guard = base64.b64encode((ROOT / 'ops/lease_guard.py').read_bytes()).decode()
    return '\n'.join(['#cloud-config', 'write_files:',
        '- path: /opt/aistudio/lease_guard.py', '  permissions: "0700"', '  encoding: b64', '  content: '+guard,
        '- path: /etc/systemd/system/aistudio-lease.service', '  content: |',
        '    [Service]', '    Type=oneshot', '    ExecStart=/usr/bin/python3 /opt/aistudio/lease_guard.py',
        '- path: /etc/systemd/system/aistudio-lease.timer', '  content: |',
        '    [Unit]', '    Description=Enforce Azure GPU runtime lease',
        '    [Timer]', '    OnBootSec=90', '    OnUnitActiveSec=60', '    [Install]', '    WantedBy=timers.target',
        'runcmd:', '  - mkdir -p /var/lib/aistudio', '  - systemctl daemon-reload',
        '  - systemctl enable --now aistudio-lease.timer', ''])


def provision(region, tags):
    source = f"/subscriptions/{SUB}/resourceGroups/{C['source_vnet_rg']}/providers/Microsoft.Network/virtualNetworks/{C['source_vnet']}"
    az('network', 'vnet', 'create', '-g', RG, '-n', 'aistudio-gpu-vnet', '-l', region,
       '--address-prefixes', C['vnet_cidr'], '--subnet-name', 'worker', '--subnet-prefixes', C['vnet_cidr'])
    target = SCOPE + '/providers/Microsoft.Network/virtualNetworks/aistudio-gpu-vnet'
    for group, vnet, name, remote in [(RG,'aistudio-gpu-vnet','to-studio',source),
        (C['source_vnet_rg'],C['source_vnet'],'to-aistudio-gpu',target)]:
        az('network','vnet','peering','create','-g',group,'--vnet-name',vnet,'-n',name,
           '--remote-vnet',remote,'--allow-vnet-access')
    az('network','nsg','create','-g',RG,'-n','aistudio-gpu-nsg','-l',region)
    az('network','nsg','rule','create','-g',RG,'--nsg-name','aistudio-gpu-nsg','-n','StudioGateway',
       '--priority','100','--source-address-prefixes',C['source_cidr'],'--destination-port-ranges','8091',
       '--protocol','Tcp','--access','Allow')
    az('network','nsg','rule','create','-g',RG,'--nsg-name','aistudio-gpu-nsg','-n','DenyOtherInbound',
       '--priority','200','--source-address-prefixes','*','--destination-port-ranges','*','--access','Deny')
    # Standard public IP is outbound-only: NSG denies ALL unsolicited internet ingress.
    az('network','public-ip','create','-g',RG,'-n','aistudio-gpu-outbound','-l',region,'--sku','Standard','--allocation-method','Static')
    az('network','nic','create','-g',RG,'-n','aistudio-gpu-nic','-l',region,'--vnet-name','aistudio-gpu-vnet',
       '--subnet','worker','--network-security-group','aistudio-gpu-nsg','--private-ip-address',C['private_ip'],
       '--public-ip-address','aistudio-gpu-outbound')
    temp = ROOT / '.runtime'
    temp.mkdir(exist_ok=True)
    init = temp / 'cloud-init.yml'
    init.write_text(cloud_init())
    key = temp / 'ephemeral'
    subprocess.run(['ssh-keygen','-q','-t','ed25519','-N','','-f',str(key)], check=True)
    az('vm','create','-g',RG,'-n',VM,'-l',region,'--size',C['sku'],
       '--image','Canonical:ubuntu-24_04-lts:server:latest','--admin-username','studioops',
       '--ssh-key-values',str(key)+'.pub','--nics','aistudio-gpu-nic',
       '--os-disk-size-gb','256','--storage-sku','StandardSSD_LRS','--assign-identity',RUNTIME,
       '--security-type','Standard','--custom-data',str(init),
       '--tags',*[f'{k}={v}' for k,v in tags.items() if not k.startswith('leaseDay')],timeout=1800)
    key.unlink(missing_ok=True)  # No inbound SSH; management uses Azure Run Command.


def run_command(script, timeout=1800):
    body = {'location':vm_state()['location'], 'properties': {'source':{'script':script},
            'timeoutInSeconds':timeout, 'asyncExecution':False}}
    endpoint = VMID + '/runCommands/aistudio-release?api-version=2024-07-01'
    rest('put', endpoint, body)
    deadline = time.monotonic() + timeout + 120
    while time.monotonic() < deadline:
        value = rest('get', endpoint + '&$expand=instanceView')['properties']
        view = value.get('instanceView', {})
        state = view.get('executionState')
        if state == 'Succeeded' and view.get('exitCode') == 0:
            return
        if state in ('Failed','Canceled','TimedOut') or value.get('provisioningState') == 'Failed':
            raise RuntimeError('GPU setup command failed; inspect private Azure Run Command logs')
        time.sleep(15)
    raise TimeoutError('GPU setup command timeout')


def install():
    az('vm','extension','set','-g',RG,'--vm-name',VM,'--publisher','Microsoft.HpcCompute',
       '--name','NvidiaGpuDriverLinux','--version','1.8',timeout=1800)
    # Public repository content is pinned to this exact workflow commit. No credentials in the script.
    commit = os.environ['GITHUB_SHA']
    if len(commit) != 40 or any(c not in '0123456789abcdef' for c in commit):
        raise ValueError('Invalid release commit')
    script = f'''set -eu
mkdir -p /opt/aistudio/release /var/lib/aistudio
curl --fail --location --retry 3 https://github.com/skunkworks-africa/studio/archive/{commit}.tar.gz | tar xz --strip-components=1 -C /opt/aistudio/release
python3 - <<'PY'
import urllib.request,json,pathlib
u='http://169.254.169.254/metadata/identity/oauth2/token?api-version=2018-02-01&resource=https%3A%2F%2Fvault.azure.net'
with urllib.request.urlopen(urllib.request.Request(u,headers={{'Metadata':'true'}}),timeout=15) as r:t=json.load(r)['access_token']
with urllib.request.urlopen(urllib.request.Request('https://{VAULT}.vault.azure.net/secrets/video-gateway-token?api-version=7.4',headers={{'Authorization':'Bearer '+t}}),timeout=30) as r:v=json.load(r)['value']
p=pathlib.Path('/var/lib/aistudio/gateway.token');p.write_text(v);p.chmod(0o600)
PY
bash /opt/aistudio/release/ops/bootstrap.sh
'''
    run_command(script, 7200)


def attach_proxy():
    tag = 'studio:gpu-' + os.environ['GITHUB_SHA'][:12]
    az('acr','build','--registry',C['registry'],'--image',tag,str(ROOT/'proxy'),timeout=1800)
    app = az('containerapp','show','-g',C['proxy_rg'],'-n',C['proxy'])
    previous = app['properties']['template']['containers'][0]['image']
    (ROOT / '.runtime/previous-image.txt').write_text(previous)
    az('containerapp','update','-g',C['proxy_rg'],'-n',C['proxy'],
       '--image',C['registry']+'.azurecr.io/'+tag,
       '--set-env-vars','VIDEO_GPU_GATEWAY_URL=http://'+C['private_ip']+':8091','VIDEO_GPU_VERIFIED=false',timeout=900)
    # Public production proxy is protected by the existing shared gateway token.
    for _ in range(40):
        try:
            req = urllib.request.Request(C['proxy_origin']+'/health',headers={
                'Authorization':'Bearer '+os.environ['VIDEO_GATEWAY_TOKEN'],'X-Video-User':'ci-gpu-health'})
            with urllib.request.urlopen(req,timeout=20) as response:
                health=json.load(response)
            if health.get('device') == 'cuda' and health.get('status') == 'ready':
                return
        except Exception:
            pass
        time.sleep(15)
    raise RuntimeError('GPU not reachable through production proxy')


def deallocate():
    if vm_state():
        az('vm','deallocate','-g',RG,'-n',VM,timeout=900)


def rollback():
    previous = ROOT / '.runtime/previous-image.txt'
    if previous.exists():
        az('containerapp','update','-g',C['proxy_rg'],'-n',C['proxy'],'--image',previous.read_text(),
           '--remove-env-vars','VIDEO_GPU_GATEWAY_URL','VIDEO_GPU_VERIFIED',timeout=900)


def verify_existing_service(chat=False):
    headers={'Authorization':'Bearer '+os.environ['VIDEO_GATEWAY_TOKEN'],'X-Video-User':'ci-gpu-preflight'}
    if chat:
        headers['Content-Type']='application/json'
        data=json.dumps({'messages':[{'role':'user','content':'Reply with one short sentence confirming you can help with video prompts.'}]}).encode()
        path='/chat'
    else:
        data=None
        path='/health'
    request=urllib.request.Request(C['proxy_origin']+path,data=data,headers=headers)
    with urllib.request.urlopen(request,timeout=90) as response:
        value=json.load(response)
    if chat:
        if not value.get('content') or value.get('provider') != 'Local Ollama':
            raise RuntimeError('Production Skunky did not return a local Ollama response')
    elif value.get('status') != 'ready':
        raise RuntimeError('Existing production gateway is not ready')
    return value


def verify_runtime_ci():
    command=['gh','run','list','--workflow','runtime-compatibility.yml','--branch','main','--limit','20',
             '--json','headSha,conclusion,status']
    runs=json.loads(subprocess.check_output(command,text=True))
    runtime_files={'ops/bootstrap.sh','ops/models.lock.json','ops/check_node_contracts.py','.github/workflows/runtime-compatibility.yml'}
    for run in runs:
        if run['conclusion']!='success':continue
        if run['headSha']==os.environ['GITHUB_SHA']:return
        compare=json.loads(subprocess.check_output(['gh','api','repos/'+os.environ['GH_REPO']+'/compare/'+run['headSha']+'...'+os.environ['GITHUB_SHA']],text=True))
        if compare.get('status') not in ('ahead','identical'):continue
        files=compare.get('files',[])
        if len(files)>=300:continue
        if not any(f['filename'].startswith('gateway/') or f['filename'] in runtime_files for f in files):return
    raise RuntimeError('Pinned ComfyUI runtime must pass its GitHub compatibility check before GPU allocation')


def main():
    os.environ['VIDEO_GATEWAY_TOKEN'] = os.environ.get('VIDEO_GATEWAY_TOKEN','').strip()
    if az('account','show')['id'] != SUB:
        raise RuntimeError('Wrong Azure subscription')
    if '--preflight' in sys.argv:
        if len(os.environ['VIDEO_GATEWAY_TOKEN']) < 32:
            raise RuntimeError('Gateway credential missing')
        verify_runtime_ci()
        budget_alert()
        spend = actual_cost()
        az('containerapp','show','-g',C['proxy_rg'],'-n',C['proxy'])
        az('acr','show','-n',C['registry'])
        az('identity','show','-g',RG,'-n','aistudio-gpu-runtime')
        pricing = {region: price(region) for region in C['regions']}
        chat=verify_existing_service(chat=True)
        print(json.dumps({'preflight':'passed','current_hourly_zar':pricing,'recorded_spend_zar':spend,'skunky_model':chat.get('model')}))
        return
    current = vm_state()
    now = datetime.datetime.now(datetime.timezone.utc)
    ledger = az('group','show','-n',RG).get('tags', {})
    if current:
        if current['hardwareProfile']['vmSize'] != C['sku'] or current['location'] not in C['regions']:
            raise RuntimeError('Unexpected existing GPU worker')
        if current.get('powerState') == 'VM running':
            try:
                if actual_cost() >= 4000:
                    deallocate()
                    raise RuntimeError('Actual spend safety threshold reached')
            except Exception:
                deallocate()
                raise
            if now.timestamp() >= int(ledger.get('leaseUntil', '0')):
                deallocate()
                print('Expired GPU lease deallocated.')
            else:
                print('GPU lease active; no extra runtime reserved.')
            return
        if ledger.get('deploymentFailed') == 'true':
            raise RuntimeError('Deployment failed previously; no repeated paid retries')
        if not C['start_hour_utc'] <= now.hour < C['end_hour_utc']:
            print('Outside GPU availability window; worker remains deallocated.')
            return
        # One full lease per UTC day: repeated hourly checks cannot restart it indefinitely.
        if ledger.get('lastStartDay') == now.strftime('%Y-%m-%d'):
            print('Daily GPU lease already consumed.')
            return
        region = current['location']
    else:
        readiness = json.loads((ROOT/'gpu-readiness.json').read_text())
        if readiness.get('errors'):
            raise RuntimeError('Readiness checks failed')
        region = next((r['region'] for r in readiness['regions'] if r.get('ready')), None)
        if not region:
            print('Waiting for T4 quota and SKU eligibility. No compute created.')
            return
        if ledger.get('deploymentFailed') == 'true':
            raise RuntimeError('Previous deployment failed; refusing repeated allocation')
        # A name suggesting GPU is not enough: inspect the actual SKU globally.
        for other in az('vm','list'):
            size=other.get('hardwareProfile',{}).get('vmSize','').lower()
            if size.startswith(('standard_nc','standard_nd','standard_nv')):
                raise RuntimeError('An existing GPU-family VM was found; refusing duplicate allocation')
        verify_runtime_ci()
    # Do not spend GPU runtime while the existing application connection is broken.
    verify_existing_service()
    budget_alert()
    spend = actual_cost()
    hourly = price(region)
    if spend >= 4000 or spend + C['fixed_reserve_zar'] + hourly * C['lease_hours'] * C['tax_and_price_margin'] > C['budget_zar']:
        raise RuntimeError('Actual GPU-group spend reached R4,000 safety threshold')
    tags = reserve(C, ledger, hourly, now)
    tags.update(lastStartDay=now.strftime('%Y-%m-%d'), region=region)
    # Reserve before any creation/start so interrupted workflows cannot double-spend hours.
    set_tags(tags)
    try:
        if not current:
            provision(region,tags)
            install()
            attach_proxy()
            subprocess.run(['python3',str(ROOT/'ops/live_tests.py')],check=True,timeout=15000)
            az('containerapp','update','-g',C['proxy_rg'],'-n',C['proxy'],
               '--set-env-vars','VIDEO_GPU_VERIFIED=true',timeout=900)
            tags.update(deploymentVerified='true', verifiedCommit=os.environ['GITHUB_SHA'])
            set_tags(tags)
            print('All four GPU gateway outputs and local Ollama verified.')
        else:
            if tags.get('deploymentVerified') != 'true':
                raise RuntimeError('Worker has not completed initial verification')
            az('vm','start','-g',RG,'-n',VM,timeout=900)
            print('Verified GPU worker started within reserved runtime allowance.')
    except BaseException:
        try:
            rollback()
        finally:
            deallocate()
            set_tags({**tags, 'deploymentFailed':'true'})
        raise


if __name__ == '__main__':
    result = {'started_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
              'run': os.environ.get('GITHUB_RUN_ID'), 'budget_zar': C['budget_zar']}
    try:
        main()
        worker = vm_state()
        tags = az('group','show','-n',RG).get('tags', {})
        result.update(status='waiting_for_quota' if not worker else 'verified' if tags.get('deploymentVerified') == 'true' else 'not_verified',
                      worker_power=worker.get('powerState') if worker else None,
                      reserved_hours=tags.get('reservedHours','0'), lease_until=tags.get('leaseUntil'))
    except Exception as error:
        result.update(status='failed_closed', error=str(error))
        raise
    finally:
        (ROOT/'deployment-result.json').write_text(json.dumps(result, indent=2))
