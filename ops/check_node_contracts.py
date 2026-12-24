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
assert 'mp4' in required['format'][0] and 'h264' in required['codec'][0]
print('Pinned ComfyUI runtime starts and supports all four gateway graph contracts. No model output is claimed by this check.')
