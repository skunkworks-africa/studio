import test from 'node:test'
import assert from 'node:assert/strict'
import http from 'node:http'
import {spawn} from 'node:child_process'
import {once} from 'node:events'

test('Studio enforces operator access and routes private model requests', async t => {
  const seen = []
  const backend = http.createServer(async (req,res) => {
    const chunks = []
    for await (const chunk of req) chunks.push(chunk)
    seen.push([req.url, Buffer.concat(chunks).toString()])
    res.end(JSON.stringify(req.url.startsWith('/token') ? {access_token:'test'} : {response:'model reply'}))
  }).listen(0,'127.0.0.1')
  await once(backend,'listening')
  t.after(()=>backend.close())
  const backendOrigin = 'http://127.0.0.1:'+backend.address().port
  const app = spawn(process.execPath,['server.mjs'],{env:{...process.env,PORT:'0',HOST:'127.0.0.1',STUDIO_ORIGIN:'https://studio.example',LLM_ORIGIN:backendOrigin,VISION_ORIGIN:backendOrigin,LLM_MODEL:'text',VISION_MODEL:'vision',IDENTITY_ENDPOINT:backendOrigin+'/token'},stdio:['ignore','pipe','inherit']})
  t.after(()=>app.kill())
  const [line] = await once(app.stdout,'data')
  const base = 'http://127.0.0.1:'+Number(line.toString().trim().split(' ').pop())
  const headers = {'x-ms-client-principal':Buffer.from(JSON.stringify({role_typ:'roles',claims:[{typ:'roles',val:'Studio.Operator'}]})).toString('base64'),'content-type':'application/json',origin:'https://studio.example'}
  assert.equal((await fetch(base+'/health')).status,200)
  assert.equal((await fetch(base+'/api/vm')).status,403)
  for(const [path,model] of [['chat','text'],['vision','vision']]){
    const res=await fetch(base+'/api/'+path,{method:'POST',headers,body:JSON.stringify({prompt:'hello',image:'YQ=='})})
    assert.equal((await res.json()).response,'model reply')
    assert.equal(JSON.parse(seen.at(-1)[1]).model,model)
  }
  assert.equal((await fetch(base+'/api/chat',{method:'POST',headers:{...headers,origin:'https://other.example'},body:'{}'})).status,403)
})

