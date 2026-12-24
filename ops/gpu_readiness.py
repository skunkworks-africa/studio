"""Cloud-side quota checks; provisioning is independently guarded by controller.py."""
import datetime
import json
import os
import subprocess
import urllib.parse
from pathlib import Path

SUB = '9f19b7fc-4a54-4c11-8cea-239dcf3392a4'
SKU = 'Standard_NC4as_T4_v3'
FAMILY = 'Standard NCASv3_T4 Family'
TICKET = '06bfd9d3-e12e3d1d-0a9d0532-5a22-439c-91fe-a706f1d8a999'
ISSUE_TITLE = 'AiStudio GPU readiness and deployment tracking'


def cli(*args):
    result = subprocess.run(args, capture_output=True, text=True, timeout=150)
    if result.returncode:
        # Never copy raw authentication errors or CLI debug output into public issues.
        raise RuntimeError(f'{args[0]} request failed (exit {result.returncode})')
    return json.loads(result.stdout) if result.stdout.strip() else None


def region_state(region):
    usage = cli('az', 'vm', 'list-usage', '--location', region,
                '--subscription', SUB, '-o', 'json')
    family = next((u for u in usage if u['name']['value'] == FAMILY), None)
    total = next((u for u in usage if u['name']['value'] == 'cores'), None)
    if family is None or total is None:
        raise RuntimeError('Required quota counters missing')
    family_free = int(family['limit']) - int(family['currentValue'])
    regional_free = int(total['limit']) - int(total['currentValue'])
    state = {'region': region, 'family_available_vcpus': family_free,
             'regional_available_vcpus': regional_free, 'ready': False}
    # SKU catalog can be slow; consult it only once quota is actually granted.
    if family_free >= 4 and regional_free >= 4:
        skus = cli('az', 'vm', 'list-skus', '--location', region, '--size', SKU,
                   '--resource-type', 'virtualMachines', '--all',
                   '--subscription', SUB, '-o', 'json')
        sku = next((s for s in skus if s.get('name') == SKU), None)
        state['sku_eligible'] = bool(sku and not sku.get('restrictions'))
        state['ready'] = state['sku_eligible']
    return state


def main():
    if os.environ['AZURE_SUBSCRIPTION_ID'] != SUB:
        raise RuntimeError('Unexpected subscription; refusing to continue')
    report = {'checked_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
              'sku': SKU, 'budget_zar_monthly': 5000, 'regions': [], 'errors': []}
    for region in ('westeurope', 'eastus'):
        try:
            report['regions'].append(region_state(region))
        except Exception as error:
            report['errors'].append(f'{region}: {type(error).__name__}')
    try:
        ticket = cli('az', 'rest', '--method', 'get', '--url',
                     f'https://management.azure.com/subscriptions/{SUB}/providers/'
                     f'Microsoft.Support/supportTickets/{TICKET}?api-version=2024-04-01')
        report['support_status'] = ticket['properties']['status']
    except Exception as error:
        report['errors'].append(f'support status: {type(error).__name__}')
    report['ready'] = any(r['ready'] for r in report['regions']) and not report['errors']
    report['deployment_status'] = 'controller runs after this check; inspect deployment results'
    Path('gpu-readiness.json').write_text(json.dumps(report, indent=2))
    lines = ['## AiStudio GPU readiness', '',
             f"Last checked: {report['checked_at']}",
             f"Support case: {report.get('support_status', 'unverified')}", '',
             '| Region | Available T4 vCPUs | Available regional vCPUs | Ready |',
             '|---|---:|---:|---|']
    for row in report['regions']:
        lines.append(f"| {row['region']} | {row['family_available_vcpus']} | "
                     f"{row['regional_available_vcpus']} | {row['ready']} |")
    lines += ['', 'Budget ceiling: R5,000/month for incremental GPU infrastructure.',
              'The controller can provision one private T4 worker after quota, eligibility and budget checks.',
              'Quota readiness is not a successful deployment or verified model output.']
    if report['ready']:
        lines += ['', '**QUOTA READY: automated deployment follows.**',
                  'Verify current pricing, enforce runtime/deallocation limits, provision a separate Linux worker,',
                  'then verify actual text-to-image, image-to-image, text-to-video and image-to-video outputs through AiStudio.']
    if report['errors']:
        lines += ['', '**CHECK FAILED: do not infer approval.**', *report['errors']]
    body = '\n'.join(lines) + '\n'
    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as summary:
        summary.write(body)
    Path('gpu-status.md').write_text(body)
    issues = cli('gh', 'issue', 'list', '--state', 'open', '--search',
                 ISSUE_TITLE + ' in:title', '--json', 'number,title,body')
    issue = next((i for i in issues if i['title'] == ISSUE_TITLE), None)
    if issue:
        subprocess.run(['gh', 'issue', 'edit', str(issue['number']), '--body-file', 'gpu-status.md'], check=True)
        if report['ready'] and '**QUOTA READY:' not in issue['body']:
            subprocess.run(['gh', 'issue', 'comment', str(issue['number']), '--body',
                            'T4 quota and SKU eligibility are now available. Budget-enforced deployment and live verification remain pending.'], check=True)
    else:
        subprocess.run(['gh', 'issue', 'create', '--title', ISSUE_TITLE,
                        '--body-file', 'gpu-status.md'], check=True)
    if report['errors']:
        raise SystemExit('One or more Azure checks failed; see the readiness report.')


if __name__ == '__main__':
    main()
