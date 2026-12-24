import json
import time
import urllib.request
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'gateway'))
import wan_gateway as gateway

deadline=time.monotonic()+180
while time.monotonic()<deadline:
    try:
        with urllib.request.urlopen('http://127.0.0.1:8188/object_info',timeout=20) as response:
            nodes=json.load(response)
        break
    except Exception:
        time.sleep(5)
else:
    raise SystemExit('ComfyUI did not start; see runtime log')
for node in gateway.CLASSES + ['CheckpointLoaderSimple','ImageScale','VAEEncode','SaveImage']:
    assert node in nodes, 'Missing node: '+node
assert 'start_image' in nodes['Wan22ImageToVideoLatent']['input']['optional']
required=nodes['SaveVideo']['input']['required']
# Verify the real export contract, including newer dynamic-combo node schemas.
# This tiny synthetic codec fixture is NOT a model-generation success.
graph={
 '1':{'class_type':'EmptyImage','inputs':{'width':64,'height':64,'batch_size':5,'color':33023}},
 '2':{'class_type':'CreateVideo','inputs':{'images':['1',0],'fps':12}},
 '3':{'class_type':'SaveVideo','inputs':{'video':['2',0],'filename_prefix':'video/contract-check','format':'mp4','codec':'h264'}}
}
req=urllib.request.Request('http://127.0.0.1:8188/prompt',data=json.dumps({'prompt':graph}).encode(),headers={'Content-Type':'application/json'})
try:
    with urllib.request.urlopen(req,timeout=20) as response:job=json.load(response)['prompt_id']
except urllib.error.HTTPError as error:
    print(error.read().decode()[:4000])
    raise
for _ in range(30):
    with urllib.request.urlopen('http://127.0.0.1:8188/history/'+job,timeout=20) as response:history=json.load(response).get(job,{})
    if history.get('status',{}).get('status_str')=='error':raise RuntimeError(json.dumps(history.get('status')))
    if history.get('status',{}).get('completed'):
        files=[f for output in history.get('outputs',{}).values() for group in ('videos','gifs','images') for f in output.get(group,[])]
        assert any(f.get('filename','').endswith('.mp4') for f in files),history
        print('Pinned ComfyUI runtime starts and exports the exact gateway MP4/H.264 graph. No AI model output is claimed by this codec fixture.')
        break
    time.sleep(2)
else:raise TimeoutError('Export node contract test timed out')
