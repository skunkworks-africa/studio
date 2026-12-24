"""Exercise the authenticated production proxy, never a mocked model endpoint."""
import hashlib
import math
import collections
import json
import os
import pathlib
import subprocess
import time
import urllib.error
import urllib.request
import uuid

CONFIG = json.loads((pathlib.Path(__file__).resolve().parent/'config.json').read_text())
ORIGIN = os.environ.get('STUDIO_TEST_ORIGIN', CONFIG['proxy_origin']).rstrip('/')
TOKEN = os.environ['VIDEO_GATEWAY_TOKEN'].strip()
OWNER = 'ci-gpu-' + os.environ.get('GITHUB_RUN_ID', str(uuid.uuid4()))
OUT = pathlib.Path('test-results')
OUT.mkdir(exist_ok=True)
HEADERS = {'Authorization': 'Bearer ' + TOKEN, 'X-Video-User': OWNER}


def request(path, data=None, content_type=None):
    headers = dict(HEADERS)
    if content_type:
        headers['Content-Type'] = content_type
    req = urllib.request.Request(ORIGIN + path, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=90) as response:
        return response.read(), response.headers.get('Content-Type', '')


def api(path, data=None):
    return json.loads(request(path, json.dumps(data).encode() if data is not None else None,
                              'application/json' if data is not None else None)[0])


def submit(mode, image=None):
    boundary = uuid.uuid4().hex
    fields = {'mode': mode, 'prompt': 'A blue ceramic teapot on a wooden table, gentle steam rising, steady camera, daylight.',
              'negative': 'text, watermark, blurry, distorted', 'aspect': 'square',
              'resolution': '500', 'duration': '3', 'fps': '12', 'seed': '271828'}
    body = bytearray()
    for key, value in fields.items():
        body.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode())
    if image:
        body.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="image"; filename="reference.png"\r\nContent-Type: image/png\r\n\r\n'.encode())
        body.extend(image)
        body.extend(b'\r\n')
    body.extend(f'--{boundary}--\r\n'.encode())
    result = json.loads(request('/jobs', bytes(body), 'multipart/form-data; boundary=' + boundary)[0])
    return result['id']


def validate(path, video):
    probe = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-select_streams', 'v:0',
        '-show_entries', 'stream=codec_name,pix_fmt,width,height,nb_frames,duration', '-of', 'json', str(path)]))['streams'][0]
    assert probe['width'] == 512 and probe['height'] == 512, probe
    if video:
        assert probe['codec_name'] == 'h264' and probe['pix_fmt'] in ('yuv420p', 'yuvj420p'), probe
        assert 3 <= float(probe['duration']) <= 3.5 and int(probe['nb_frames']) >= 37, probe
    else:
        assert probe['codec_name'] == 'png', probe
    # Full decode detects truncated files. Distinct frames catch repeated still-image exports.
    decoded = subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(path), '-f', 'framemd5', '-'])
    frames = [line.split(b',')[-1].strip() for line in decoded.splitlines() if line and not line.startswith(b'#')]
    if video:
        assert len(set(frames)) >= 5, 'Output has no meaningful frame changes'
        samples = subprocess.check_output(['ffmpeg','-v','error','-i',str(path),'-vf','fps=1,scale=64:64','-f','rawvideo','-pix_fmt','gray','-'])
        for offset in range(0,len(samples),4096):
            frame=samples[offset:offset+4096]
            if len(frame)!=4096:continue
            hist=collections.Counter(frame)
            entropy=-sum((n/4096)*math.log2(n/4096) for n in hist.values())
            assert entropy>2.5 and max(frame)-min(frame)>40, 'Video contains flat/blank decoded frames'
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', str(path), '-frames:v', '1', str(path.with_suffix('.preview.png'))], check=True)
    return probe


def main():
    result = {'origin': ORIGIN, 'scope': 'AiStudio production Azure gateway; browser/D1/R2 UI path is not exercised', 'modes': []}
    try:
        health = api('/health')
        assert health['status'] == 'ready' and health['device'] == 'cuda', health
        assert set(health['modes']) == {'Text to image','Image to image','Text to video','Image to video'}, health
        image = None
        for mode in ('Text to image', 'Image to image', 'Text to video', 'Image to video'):
            started = time.monotonic()
            job = submit(mode, image if mode.startswith('Image') else None)
            while time.monotonic() - started < 3600:
                state = api('/jobs/' + job)
                if state['status'] == 'completed':
                    break
                if state['status'] in ('failed', 'unknown'):
                    raise RuntimeError(f'{mode} failed: {state["status"]}')
                time.sleep(15)
            else:
                raise TimeoutError(mode)
            video = mode.endswith('video')
            data, content_type = request('/jobs/' + job + ('/video' if video else '/image'))
            assert content_type.startswith('video/mp4' if video else 'image/png')
            path = OUT / (mode.lower().replace(' ', '-') + ('.mp4' if video else '.png'))
            path.write_bytes(data)
            probe = validate(path, video)
            if mode == 'Text to image':
                image = data
            if mode == 'Image to image':
                assert data != image, 'Image-to-image returned unchanged input'
            result['modes'].append({'mode': mode, 'job': job, 'seconds': round(time.monotonic()-started),
                                    'sha256': hashlib.sha256(data).hexdigest(), 'probe': probe, 'passed': True})
            print(mode + ': output verified', flush=True)
        chat = api('/chat', {'messages': [{'role':'user','content':'Suggest one short camera movement for a blue teapot video.'}]})
        assert chat.get('provider') == 'Local Ollama' and chat.get('content','').strip(), chat
        result['skunky'] = {'passed':True, 'model':chat.get('model'), 'response':chat['content']}
        result['passed'] = True
    finally:
        (OUT / 'live-results.json').write_text(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
