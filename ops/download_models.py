import hashlib
import json
import pathlib
import urllib.request

root = pathlib.Path('/opt/aistudio/ComfyUI/models')
for item in json.loads(pathlib.Path('/opt/aistudio/release/ops/models.lock.json').read_text()):
    target = root / item['dest']
    target.parent.mkdir(parents=True, exist_ok=True)
    def digest(path):
        h = hashlib.sha256()
        with path.open('rb') as stream:
            for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b''):
                h.update(chunk)
        return h.hexdigest()
    if target.exists() and target.stat().st_size == item['size'] and digest(target) == item['sha256']:
        continue
    pending = target.with_suffix('.download')
    with urllib.request.urlopen(item['url'], timeout=120) as source, pending.open('wb') as output:
        for chunk in iter(lambda: source.read(8 * 1024 * 1024), b''):
            output.write(chunk)
    if pending.stat().st_size != item['size'] or digest(pending) != item['sha256']:
        raise RuntimeError('Model checksum mismatch')
    pending.replace(target)
