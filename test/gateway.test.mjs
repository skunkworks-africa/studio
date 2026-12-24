import test from 'node:test'
import assert from 'node:assert/strict'
import http from 'node:http'
import {spawn} from 'node:child_process'
import {once} from 'node:events'

test('gateway forwards authenticated chat and image output and rejects wrong methods', async t => {
  const seen=[]
  const backend=http.createServer(async(req,res)=>{
    let body='';for await(const chunk of req)body+=chunk
    seen.push({path:req.url,owner:req.headers['x-video-user'],body})
    res.setHeader('Content-Type',req.url.endsWith('/image')?'image/png':'application/json')
    res.end(req.url.endsWith('/image')?'image-bytes':JSON.stringify({content:'local reply',status:'ready'}))
  }).listen(0,'127.0.0.1');await once(backend,'listening');t.after(()=>backend.close())
  const app=spawn(process.execPath,['server.mjs'],{env:{...process.env,PORT:'0',HOST:'127.0.0.1',VIDEO_GATEWAY_TOKEN:'test-token',VIDEO_GATEWAY_URL:'http://127.0.0.1:'+backend.address().port},stdio:['ignore','pipe','inherit']});t.after(()=>app.kill())
  const [line]=await once(app.stdout,'data');const base='http://127.0.0.1:'+line.toString().trim().split(' ').pop()
  const headers={Authorization:'Bearer test-token','X-Video-User':'owner','Content-Type':'application/json'}
  assert.equal((await fetch(base+'/gateway/chat/health')).status,401)
  assert.equal((await fetch(base+'/gateway/chat/health',{headers})).status,200)
  assert.equal((await fetch(base+'/gateway/chat',{method:'POST',headers,body:'{"messages":[]}'})).status,200)
  assert.equal(seen.at(-1).path,'/chat');assert.equal(seen.at(-1).owner,'owner')
  const image=await fetch(base+'/gateway/jobs/11111111-1111-4111-8111-111111111111/image',{headers})
  assert.equal(image.headers.get('content-type'),'image/png');assert.equal(await image.text(),'image-bytes')
  assert.equal((await fetch(base+'/gateway/chat',{headers})).status,405)
  assert.equal((await fetch(base+'/gateway/chat/health',{method:'POST',headers,body:'{}'})).status,405)
})
