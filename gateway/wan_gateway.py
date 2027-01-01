"""Authenticated WAN 2.2 and local Ollama gateway. Bind only to loopback behind trusted HTTPS ingress."""
import os, json, hmac, time, uuid, sqlite3, secrets, threading, subprocess, shutil, urllib.request, urllib.parse, urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from email.parser import BytesParser
from email.policy import default
from pathlib import Path

COMFY=os.environ.get("COMFY_URL","http://127.0.0.1:8188").rstrip("/")
OLLAMA=os.environ.get("OLLAMA_URL","http://127.0.0.1:11434").rstrip("/")
OLLAMA_MODEL=os.environ.get("OLLAMA_MODEL","qwen2.5:1.5b")
TOKEN=os.environ.get("VIDEO_GATEWAY_TOKEN","")
if not TOKEN and os.environ.get("VIDEO_GATEWAY_TOKEN_FILE"):
    TOKEN=Path(os.environ["VIDEO_GATEWAY_TOKEN_FILE"]).read_text(encoding="utf-8-sig").strip()
DB=Path(os.environ.get("VIDEO_JOB_DB","video-jobs.sqlite3"))
OUTPUT_DIR=Path(os.environ["COMFY_OUTPUT_DIR"]).resolve() if os.environ.get("COMFY_OUTPUT_DIR") else None
MODELS={"unet":os.environ.get("WAN_UNET","wan2.2_ti2v_5B_fp16.safetensors"),"clip":os.environ.get("WAN_CLIP","umt5_xxl_fp8_e4m3fn_scaled.safetensors"),"vae":os.environ.get("WAN_VAE","wan2.2_vae.safetensors")}
PROFILES={"draft":(9,6,8,{"landscape":(320,192),"portrait":(192,320),"square":(256,256)}),"balanced":(17,10,8,{"landscape":(384,224),"portrait":(224,384),"square":(320,320)}),"detail":(33,16,12,{"landscape":(512,288),"portrait":(288,512),"square":(384,384)})}
DEFAULT_RENDER_PROFILE = "detail"
RENDER_PROFILE_STEPS = {
    "fast": {"cpu": 6, "cuda": 8},
    "balanced": {"cpu": 8, "cuda": 12},
    "detail": {"cpu": 10, "cuda": 16},
}
RESOLUTIONS=(500,1000,2000);DURATIONS=(3,15,30,60);FPS_CHOICES=(4,8,12,16,24)
LOCK=threading.Lock()
CLASSES=["UNETLoader","CLIPLoader","VAELoader","CLIPTextEncode","ModelSamplingSD3","KSampler","Wan22ImageToVideoLatent","VAEDecode","LoadImage","CreateVideo","SaveVideo"]
MAX_IMAGE=8*1024*1024
from contextlib import contextmanager
@contextmanager
def db():
    c=sqlite3.connect(DB,timeout=15)
    c.row_factory=sqlite3.Row
    c.execute("CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, owner TEXT NOT NULL, created REAL NOT NULL)")
    c.execute("CREATE TABLE IF NOT EXISTS controls(id TEXT PRIMARY KEY,status TEXT NOT NULL)")
    try:
        with c:yield c
    finally:c.close()
def comfy(path, data=None, content_type="application/json", timeout=20):
    req=urllib.request.Request(COMFY+path,data=data,headers={"Content-Type":content_type} if data is not None else {})
    return urllib.request.urlopen(req,timeout=timeout)
def cj(path,data=None,timeout=20):
    with comfy(path, json.dumps(data).encode() if data is not None else None, timeout=timeout) as r:
        return json.load(r)
def safe_size(resolution,aspect):
    edge={256:256,500:512,1000:1024,2000:2048}[resolution]
    return {"square":(edge,edge),"landscape":(edge,(edge*9//16)//32*32),"portrait":((edge*9//16)//32*32,edge)}[aspect]
def safe_frames(duration,fps):
    requested=max(1,round(duration*fps));return max(5,((requested-1+3)//4)*4+1)
def settings_for(device,resolution,duration,fps,aspect,render_profile=DEFAULT_RENDER_PROFILE):
    if resolution not in RESOLUTIONS or duration not in DURATIONS or fps not in FPS_CHOICES or aspect not in {"landscape","portrait","square"}:raise ValueError("Unsupported render settings")
    if device=="cpu" and (resolution!=500 or duration!=3 or fps not in (4,12)):raise ValueError("This option requires the GPU video engine")
    if os.environ.get("STUDIO_T4_LIMITED")=="true" and (resolution!=500 or duration!=3 or fps not in (4,12)):raise ValueError("This preset has not been validated on the 16 GB T4 worker")
    if render_profile not in RENDER_PROFILE_STEPS:raise ValueError("Unsupported video render profile")
    width,height=safe_size(resolution,aspect);frames=safe_frames(duration,fps)
    steps=RENDER_PROFILE_STEPS[render_profile][device]
    return width,height,frames,steps
def workflow(prompt,negative,image,preset="draft",aspect="square",seed=0,resolution=None,duration=None,fps=None,device="cpu",render_profile=DEFAULT_RENDER_PROFILE):
    if resolution is None:
        frames,steps,fps,sizes=PROFILES[preset];width,height=sizes[aspect]
    else:width,height,frames,steps=settings_for(device,resolution,duration,fps,aspect,render_profile)
    def n(kind,**inputs):return {"class_type":kind,"inputs":inputs}
    return {"37":n("UNETLoader",unet_name=MODELS["unet"],weight_dtype="default"),
    "38":n("CLIPLoader",clip_name=MODELS["clip"],type="wan",device="default" if device!="cpu" and os.environ.get("STUDIO_T4_LIMITED")!="true" else "cpu"),
    "39":n("VAELoader",vae_name=MODELS["vae"]),
    "56":n("LoadImage",image=image),"6":n("CLIPTextEncode",text=prompt,clip=["38",0]),
    "7":n("CLIPTextEncode",text=negative,clip=["38",0]),"48":n("ModelSamplingSD3",model=["37",0],shift=8),
    "55":n("Wan22ImageToVideoLatent",vae=["39",0],start_image=["56",0],width=width,height=height,length=frames,batch_size=1),
    "3":n("KSampler",model=["48",0],positive=["6",0],negative=["7",0],latent_image=["55",0],seed=seed,steps=steps,cfg=5.0,sampler_name="uni_pc",scheduler="simple",denoise=1.0),
    "8":n("VAEDecode",samples=["3",0],vae=["39",0]),"57":n("CreateVideo",images=["8",0],fps=fps),
    "58":n("SaveVideo",video=["57",0],filename_prefix="video/skunkworks",format="mp4",codec="h264")}
CHECKPOINT="v1-5-pruned-emaonly.safetensors"
def image_workflow(prompt,negative,image,aspect,seed,resolution=500):
    w,h=safe_size(resolution,aspect)
    def n(kind,**inputs):return {"class_type":kind,"inputs":inputs}
    graph={
      "1":n("CheckpointLoaderSimple",ckpt_name=CHECKPOINT),
      "2":n("CLIPTextEncode",text=prompt,clip=["1",1]),
      "3":n("CLIPTextEncode",text=negative,clip=["1",1]),
      "4":n("EmptyLatentImage",width=w,height=h,batch_size=1),
      "5":n("KSampler",model=["1",0],positive=["2",0],negative=["3",0],latent_image=["4",0],seed=seed,steps=16,cfg=7.0,sampler_name="euler",scheduler="normal",denoise=0.6 if image else 1.0),
      "6":n("VAEDecode",samples=["5",0],vae=["1",2]),
      "7":n("SaveImage",images=["6",0],filename_prefix="studio/images")}
    if image:
        graph["8"]=n("LoadImage",image=image)
        graph["9"]=n("ImageScale",image=["8",0],upscale_method="lanczos",width=w,height=h,crop="center")
        graph["4"]=n("VAEEncode",pixels=["9",0],vae=["1",2])
    return graph
def capabilities(device):
    gpu=device!="cpu" and os.environ.get("STUDIO_T4_LIMITED")!="true"
    return {"resolutions":[{"value":v,"available":gpu or v==500,"requires":None if gpu or v==500 else "gpu"} for v in RESOLUTIONS],
      "durations":[{"value":v,"available":gpu or v==3,"requires":None if gpu or v==3 else "gpu"} for v in DURATIONS],
      "fps":[{"value":v,"available":gpu or v in (4,12),"requires":None if gpu or v in (4,12) else "gpu"} for v in FPS_CHOICES],"aspects":["landscape","portrait","square"],
      "render_profiles":[{"value":name,"steps":steps[device],"default":name==DEFAULT_RENDER_PROFILE} for name,steps in RENDER_PROFILE_STEPS.items()]}
def health():
    if os.environ.get("STUDIO_T4_LIMITED")=="true":
        try:
            lease=json.loads(Path('/var/lib/aistudio/lease.json').read_text())
            if time.time()+1200>=int(lease['expiry']):return {"status":"draining","message":"GPU runtime lease is ending; new jobs are paused."}
        except (OSError,ValueError,KeyError):return {"status":"unavailable","message":"GPU runtime lease has not been verified."}
    stats=cj("/system_stats"); devices=stats.get("devices",[])
    if not devices:return {"status":"unavailable","message":"ComfyUI is not reporting a compute device."}
    types=[str(x.get("type","")).lower() for x in devices];device="cuda" if any(x in {"cuda","gpu"} or "cuda" in x for x in types) else "cpu"
    info=cj("/object_info",timeout=30)
    missing=[n for n in CLASSES if n not in info]
    if missing:return {"status":"unavailable","message":"Required local nodes missing: "+", ".join(missing)}
    for kind,node,field in [("unet","UNETLoader","unet_name"),("clip","CLIPLoader","clip_name"),("vae","VAELoader","vae_name")]:
        options=info[node]["input"]["required"][field][0]
        if MODELS[kind] not in options:return {"status":"unavailable","message":"WAN "+kind+" checkpoint missing."}
    q=cj("/queue");count=len(q.get("queue_running",[]))+len(q.get("queue_pending",[]))
    modes=["Image to video"]
    if "start_image" in info["Wan22ImageToVideoLatent"].get("input",{}).get("optional",{}):modes.append("Text to video")
    if all(x in info for x in ("CheckpointLoaderSimple","EmptyLatentImage","ImageScale","VAEEncode","SaveImage")) and CHECKPOINT in info["CheckpointLoaderSimple"]["input"]["required"]["ckpt_name"][0]:
        modes.extend(["Text to image","Image to image"])
    return {"status":"ready","message":"Local model and required nodes detected.","engine":"WAN 2.2 TI2V 5B","device":device,"modes":modes,"queue":count,"capabilities":capabilities(device)}
def ollama(path,data=None,timeout=45):
    req=urllib.request.Request(OLLAMA+path,data=json.dumps(data).encode() if data is not None else None,headers={"Content-Type":"application/json"} if data is not None else {})
    with urllib.request.urlopen(req,timeout=timeout) as r:return json.load(r)
def chat_health():
    tags=ollama("/api/tags",timeout=8).get("models",[]);names={m.get("name") for m in tags}
    return {"status":"ready" if OLLAMA_MODEL in names else "unavailable","provider":"Local Ollama","model":OLLAMA_MODEL,"message":"Local Ollama model is available." if OLLAMA_MODEL in names else "Configured Ollama model is not installed."}
def upload(content,mime):
    ext=".png" if mime=="image/png" else ".jpg"; name=uuid.uuid4().hex+ext; boundary=uuid.uuid4().hex
    payload=(f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"{name}\"\r\nContent-Type: {mime}\r\n\r\n").encode()+content+f"\r\n--{boundary}--\r\n".encode()
    with comfy("/upload/image",payload,f"multipart/form-data; boundary={boundary}") as r: return json.load(r)["name"]
def validate_mp4(file):
    query="/view?"+urllib.parse.urlencode({"filename":file["filename"],"subfolder":file.get("subfolder",""),"type":"output"})
    with comfy(query,timeout=60) as r:
        head=r.read(64)
    if len(head)<12 or head[4:8]!=b"ftyp":return False,"Output is not a valid MP4 file."
    if OUTPUT_DIR:
        candidate=(OUTPUT_DIR/file.get("subfolder","")/file["filename"]).resolve()
        if OUTPUT_DIR not in candidate.parents or not candidate.is_file() or candidate.stat().st_size<1024:return False,"Output file is incomplete."
        probe=shutil.which("ffprobe")
        if probe:
            p=subprocess.run([probe,"-v","error","-select_streams","v:0","-show_entries","stream=codec_name,pix_fmt,width,height,duration","-of","json",str(candidate)],capture_output=True,text=True,timeout=20)
            try:s=json.loads(p.stdout)["streams"][0]
            except (KeyError,IndexError,json.JSONDecodeError):return False,"Output metadata could not be validated."
            if s.get("codec_name")!="h264" or s.get("pix_fmt") not in {"yuv420p","yuvj420p"} or int(s.get("width",0))<1 or int(s.get("height",0))<1:return False,"Output is not browser-compatible H.264 video."
    return True,None
def job_state(id,row):
    q=cj("/queue");queue_running=q.get("queue_running",[]);queue_pending=q.get("queue_pending",[])
    h=cj("/history/"+id).get(id)
    base={"id":id,"elapsed_seconds":max(0,round(time.time()-row["created"]))}
    with db() as c:control=c.execute("SELECT status FROM controls WHERE id=?",(id,)).fetchone()
    if control and not (h and h.get("status",{}).get("completed") and h.get("status",{}).get("status_str")=="success"):
        active=any(len(x)>1 and x[1]==id for x in queue_running+queue_pending)
        return {**base,"status":("pausing" if control[0]=="paused" else "stopping") if active else control[0]},None
    if h:
        status=h.get("status",{})
        if status.get("status_str")=="error":return {**base,"status":"failed","message":"ComfyUI reported an execution error. Inspect VM logs."},None
        for item in h.get("outputs",{}).get("7",{}).get("images",[]):
            name=item.get("filename","")
            if item.get("type")=="output" and item.get("subfolder")=="studio" and name.startswith("images_") and name.endswith(".png") and Path(name).name==name:
                return {**base,"status":"completed","image_url":"/api/video/jobs/"+id+"/image"},item
        for output in h.get("outputs",{}).values():
            for group in ("videos","gifs","images"):
                for f in output.get(group,[]):
                    if f.get("type")=="output" and f.get("filename","").lower().endswith(".mp4") and f.get("subfolder","")=="video":
                        ok,message=validate_mp4(f)
                        if not ok:return {**base,"status":"failed","message":message},None
                        return {**base,"status":"completed","video_url":"/api/video/jobs/"+id+"/video"},f
        if status.get("completed"):return {**base,"status":"failed","message":"Render completed without an MP4 output."},None
    if any(len(x)>1 and x[1]==id for x in queue_running):return {**base,"status":"running"},None
    if any(len(x)>1 and x[1]==id for x in queue_pending):return {**base,"status":"queued"},None
    return {**base,"status":"unknown","message":"Job not found in the current engine queue or history."},None
def control_job(id,owner,action):
    if action not in ("pause","stop"):return 404,{}
    with LOCK,db() as c:
        row=c.execute("SELECT * FROM jobs WHERE id=? AND owner=?",(id,owner)).fetchone()
        if not row:return 404,{}
        state,_=job_state(id,row)
        kind=state["status"]
        if kind=="queued":
            with comfy("/queue",json.dumps({"delete":[id]}).encode()):pass
            kind=job_state(id,row)[0]["status"]
        if kind=="running":
            with comfy("/interrupt",json.dumps({"prompt_id":id}).encode()):pass
        elif not (kind=="unknown" and state["status"]=="queued") and not (kind=="paused" and action=="stop"):
            return 409,{}
        c.execute("INSERT OR REPLACE INTO controls VALUES(?,?)",(id,"paused" if action=="pause" else "stopped"))
    return 200,job_state(id,row)[0]

def valid_image(content,mime):
    return 0<len(content)<=MAX_IMAGE and ((mime=="image/png" and content.startswith(b"\x89PNG\r\n\x1a\n")) or (mime=="image/jpeg" and content.startswith(b"\xff\xd8\xff")))
class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def reply(self,code,obj):
        raw=json.dumps(obj).encode();self.send_response(code);self.send_header("Content-Type","application/json");self.send_header("Content-Length",str(len(raw)));self.send_header("Cache-Control","no-store");self.end_headers();self.wfile.write(raw)
    def authorize(self):
        owner=self.headers.get("X-Video-User","")
        if not TOKEN or not owner or len(owner)>256 or not hmac.compare_digest(self.headers.get("Authorization",""),"Bearer "+TOKEN):
            self.reply(401,{"message":"Unauthorized."});return None
        return owner
    def do_GET(self):
        owner=self.authorize()
        if not owner:return
        try:
            if self.path=="/health":return self.reply(200,health())
            if self.path=="/chat/health":return self.reply(200,chat_health())
            parts=self.path.split("/")
            if len(parts) not in (3,4) or parts[1]!="jobs":return self.reply(404,{"message":"Not found."})
            id=str(uuid.UUID(parts[2]))
            with db() as c:row=c.execute("SELECT * FROM jobs WHERE id=? AND owner=?",(id,owner)).fetchone()
            if not row:return self.reply(404,{"message":"Job not found."})
            state,f=job_state(id,row)
            if len(parts)==3:return self.reply(200,state)
            png="image_url" in state
            if parts[3]!=("image" if png else "video") or not f:return self.reply(404,{"message":"Output unavailable."})
            with comfy("/view?"+urllib.parse.urlencode({"filename":f["filename"],"subfolder":f.get("subfolder",""),"type":"output"}),timeout=60) as r:
                self.send_response(200);self.send_header("Content-Type","image/png" if png else "video/mp4");self.send_header("Cache-Control","private, no-store");self.send_header("Content-Disposition",'inline; filename="studio.png"' if png else 'inline; filename="wan-video.mp4"')
                if r.headers.get("Content-Length"):self.send_header("Content-Length",r.headers["Content-Length"])
                self.end_headers()
                while chunk:=r.read(65536):self.wfile.write(chunk)
        except (urllib.error.URLError,TimeoutError,OSError,KeyError,ValueError):self.reply(503,{"status":"unreachable","message":"ComfyUI unavailable or incompatible. Check gateway and VM logs."})
    def do_POST(self):
        owner=self.authorize()
        if not owner:return
        if self.path.startswith("/jobs/"):
            try:
                _,_,raw,action=self.path.split("/")
                code,result=control_job(str(uuid.UUID(raw)),owner,action)
                return self.reply(code,result)
            except ValueError:return self.reply(400,{})
            except (OSError,sqlite3.Error):return self.reply(503,{})
        if self.path=="/chat":
            try:
                size=int(self.headers.get("Content-Length","0"))
                if not 0<size<=24000 or not self.headers.get("Content-Type","").startswith("application/json"):return self.reply(400,{"message":"Invalid conversation."})
                data=json.loads(self.rfile.read(size));messages=data.get("messages")
                if not isinstance(messages,list) or not 0<len(messages)<=12 or any(not isinstance(m,dict) or m.get("role") not in {"user","assistant"} or not isinstance(m.get("content"),str) or len(m["content"])>3000 for m in messages):return self.reply(400,{"message":"Invalid conversation."})
                system={"role":"system","content":"You are Skunky, the private Skunkworks Video Studio creative assistant. Help with storyboards, safe motion prompts, camera direction and video workflows. Never claim a video was generated unless the supplied job state says so."}
                result=ollama("/api/chat",{"model":OLLAMA_MODEL,"messages":[system]+messages,"stream":False,"options":{"num_predict":750}},timeout=55)
                content=result.get("message",{}).get("content","").strip()
                if not content:return self.reply(502,{"message":"No model response received."})
                return self.reply(200,{"content":content[:12000],"provider":"Local Ollama","model":OLLAMA_MODEL})
            except (urllib.error.URLError,TimeoutError,OSError,KeyError,json.JSONDecodeError):return self.reply(503,{"message":"Local Ollama is unavailable. Use Studio Guide."})
        if self.path!="/jobs":return self.reply(404,{"message":"Not found."})
        try:
            size=int(self.headers.get("Content-Length","0"))
            if not 0<size<=MAX_IMAGE+65536:return self.reply(413,{"message":"Upload too large."})
            if not self.headers.get("Content-Type","").startswith("multipart/form-data;"):return self.reply(415,{"message":"Multipart form required."})
            raw=self.rfile.read(size)
            envelope=("Content-Type: "+self.headers["Content-Type"]+"\r\nMIME-Version: 1.0\r\n\r\n").encode()+raw
            msg=BytesParser(policy=default).parsebytes(envelope);fields={};image=None;mime=None
            for part in msg.iter_parts():
                name=part.get_param("name",header="content-disposition");data=part.get_payload(decode=True)
                if name=="image":image=data;mime=part.get_content_type()
                elif name in {"mode","prompt","negative","preset","aspect","seed","resolution","duration","fps","render_profile"}:fields[name]=data.decode("utf-8")
            prompt=fields.get("prompt","").strip();negative=fields.get("negative","");preset=fields.get("preset");aspect=fields.get("aspect")
            modern=all(fields.get(k) for k in ("resolution","duration","fps"))
            mode=fields.get("mode","Image to video")
            render_profile=fields.get("render_profile",DEFAULT_RENDER_PROFILE)
            if "render_profile" in fields and (not modern or not mode.endswith("video") or render_profile not in RENDER_PROFILE_STEPS):
                return self.reply(400,{"message":"Choose a supported render profile with resolution, duration and FPS for video."})
            needs_image=mode.startswith("Image")
            if needs_image!=bool(image) or (image and not valid_image(image,mime)) or not 0<len(prompt)<=1500 or len(negative)>1000 or aspect not in {"landscape","portrait","square"} or (not modern and preset not in PROFILES):return self.reply(400,{"message":"Invalid input."})
            seed=int(fields["seed"]) if fields.get("seed") else secrets.randbelow(2**32)
            if not 0<=seed<2**32:return self.reply(400,{"message":"Invalid seed."})
            with LOCK:
                h=health()
                if h.get("status")!="ready":return self.reply(503,h)
                if h["queue"]!=0:return self.reply(409,{"message":"CPU engine is busy. Wait for the active render."})
                resolution=int(fields["resolution"]) if modern else None;duration=int(fields["duration"]) if modern else None;fps=int(fields["fps"]) if modern else None
                if mode not in h["modes"]:return self.reply(400,{"message":"Unsupported workflow."})
                if modern:settings_for(h["device"],resolution,duration,fps,aspect,render_profile)
                uploaded=upload(image,mime) if image else None
                submission={"status":"queued","elapsed_seconds":0}
                if mode.endswith("image"):
                    graph=image_workflow(prompt,negative,uploaded,aspect,seed,resolution or 500)
                else:
                    graph=workflow(prompt,negative,uploaded,preset,aspect,seed,resolution,duration,fps,h["device"],render_profile)
                    if not uploaded:
                        del graph["56"]
                        del graph["55"]["inputs"]["start_image"]
                    if modern:
                        latent=graph["55"]["inputs"]
                        sampler=graph["3"]["inputs"]
                        submission["render"]={"profile":render_profile,"device":h["device"],"seed":seed,
                            "width":latent["width"],"height":latent["height"],"frames":latent["length"],
                            "fps":fps,"steps":sampler["steps"]}
                p=cj("/prompt",{"prompt":graph,"client_id":uuid.uuid4().hex})
                id=str(uuid.UUID(p["prompt_id"]))
                with db() as c:c.execute("INSERT INTO jobs VALUES(?,?,?)",(id,owner,time.time()))
                self.reply(202,{"id":id,**submission})
        except urllib.error.HTTPError:self.reply(502,{"message":"ComfyUI rejected the workflow. Verify node names and model compatibility."})
        except (urllib.error.URLError,TimeoutError,OSError,KeyError):self.reply(503,{"message":"Model engine unavailable."})
        except (ValueError,UnicodeError):self.reply(400,{"message":"Invalid render request."})
if __name__=="__main__":
    if len(TOKEN)<32:raise SystemExit("Set VIDEO_GATEWAY_TOKEN to a randomly generated secret of at least 32 characters.")
    u=urllib.parse.urlsplit(COMFY)
    if u.scheme!="http" or u.hostname not in {"127.0.0.1","localhost","::1"}:raise SystemExit("ComfyUI must remain on loopback.")
    with db():pass
    bind=os.environ.get("VIDEO_GATEWAY_BIND","127.0.0.1")
    import ipaddress
    if not ipaddress.ip_address(bind).is_private:raise SystemExit("Gateway must bind a private address.")
    ThreadingHTTPServer((bind,8091),Handler).serve_forever()
