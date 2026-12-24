import json
import os
import pathlib
import subprocess

p = pathlib.Path('deployment-result.json')
result = json.loads(p.read_text()) if p.exists() else {'status':'failed_before_controller'}
body = pathlib.Path('gpu-status.md').read_text() if pathlib.Path('gpu-status.md').exists() else '# AiStudio GPU status\n'
body += '\n## Cloud deployment controller\n\n```json\n' + json.dumps(result,indent=2) + '\n```\n'
body += '\n[Run logs and output artifacts](https://github.com/' + os.environ['GH_REPO'] + '/actions/runs/' + os.environ['GITHUB_RUN_ID'] + ')\n'
body += '\nRuntime: maximum 180 reserved GPU hours/month; six-hour leases. After initial verification, starts occur 08:00–14:00 UTC with at most one lease per day.\n'
body += '\nTests exercise the production Azure gateway used by AiStudio. Browser sign-in and D1/R2 persistence are not covered by these cloud tests.\n'
pathlib.Path('gpu-status.md').write_text(body)
subprocess.run(['gh','issue','edit','2','--body-file','gpu-status.md'],check=True)
with open(os.environ['GITHUB_STEP_SUMMARY'],'a') as out:
    out.write(body)
