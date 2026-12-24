#!/bin/bash
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y python3-venv python3-pip git ffmpeg curl ca-certificates iproute2
if [ ! -f /swapfile-aistudio ]; then
  fallocate -l 16G /swapfile-aistudio
  chmod 600 /swapfile-aistudio
  mkswap /swapfile-aistudio
  echo '/swapfile-aistudio none swap sw 0 0' >>/etc/fstab
fi
swapon /swapfile-aistudio 2>/dev/null || true
id studio >/dev/null 2>&1 || useradd --system --create-home --home-dir /opt/aistudio studio
mkdir -p /var/lib/aistudio/output /var/lib/aistudio/input
if [ ! -d /opt/aistudio/ComfyUI/.git ]; then
  git clone https://github.com/Comfy-Org/ComfyUI.git /opt/aistudio/ComfyUI
fi
git -C /opt/aistudio/ComfyUI fetch origin 25c0ed2844592eb4cf4a49513dd3822c0d4991e5
git -C /opt/aistudio/ComfyUI checkout --detach 25c0ed2844592eb4cf4a49513dd3822c0d4991e5
python3 -m venv /opt/aistudio/venv
/opt/aistudio/venv/bin/pip install --upgrade pip
/opt/aistudio/venv/bin/pip install torch==2.11.0 torchvision==0.26.0 torchaudio==2.11.0 --index-url https://download.pytorch.org/whl/cu128
/opt/aistudio/venv/bin/pip install -r /opt/aistudio/ComfyUI/requirements.txt
python3 /opt/aistudio/release/ops/download_models.py
chown -R studio:studio /opt/aistudio /var/lib/aistudio
chmod 600 /var/lib/aistudio/gateway.token
cat >/etc/systemd/system/comfyui.service <<'UNIT'
[Unit]
After=network-online.target
[Service]
User=studio
WorkingDirectory=/opt/aistudio/ComfyUI
ExecStart=/opt/aistudio/venv/bin/python main.py --listen 127.0.0.1 --port 8188 --disable-auto-launch --disable-all-custom-nodes --lowvram --fp16-unet --cpu-vae --fp32-vae --output-directory /var/lib/aistudio/output --input-directory /var/lib/aistudio/input
Restart=on-failure
RestartSec=15
[Install]
WantedBy=multi-user.target
UNIT
cat >/etc/systemd/system/aistudio-gateway.service <<'UNIT'
[Unit]
After=comfyui.service
[Service]
User=studio
WorkingDirectory=/var/lib/aistudio
Environment=VIDEO_GATEWAY_TOKEN_FILE=/var/lib/aistudio/gateway.token
Environment=VIDEO_GATEWAY_BIND=0.0.0.0
Environment=COMFY_OUTPUT_DIR=/var/lib/aistudio/output
Environment=STUDIO_T4_LIMITED=true
ExecStart=/opt/aistudio/venv/bin/python /opt/aistudio/release/gateway/wan_gateway.py
Restart=on-failure
RestartSec=10
[Install]
WantedBy=multi-user.target
UNIT
nvidia-smi
/opt/aistudio/venv/bin/python -c 'import torch; assert torch.cuda.is_available(); print(torch.cuda.get_device_name())'
systemctl daemon-reload
systemctl enable --now comfyui aistudio-gateway
# Bound cross-region/public egress to 1 Mbit/s after model installation. This also
# limits monthly transfer exposure; the OS disk is fixed at 256 GiB.
cat >/opt/aistudio/egress.py <<'PY'
import json, subprocess
route=json.loads(subprocess.check_output(['ip','-json','route','show','default']))[0]
subprocess.run(['/usr/sbin/tc','qdisc','replace','dev',route['dev'],'root','tbf','rate','1mbit','burst','64kb','latency','400ms'],check=True)
PY
cat >/etc/systemd/system/aistudio-egress.service <<'UNIT'
[Unit]
After=network-online.target
[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /opt/aistudio/egress.py
RemainAfterExit=yes
[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now aistudio-egress
touch /var/lib/aistudio/bootstrap.complete
