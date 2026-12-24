import { test } from 'node:test'
import assert from 'node:assert/strict'
import http from 'node:http'
import { spawn } from 'node:child_process'

test('GPU cutover, CPU history, Ollama isolation and no duplicate POST retry', async t => {
  const calls=[]
  let gpuReady=true, rejectPost=false
  const serve = engine => http.createServer(async (req,res)=>{
    for await(const _ of req){}
    calls.push([engine,req.method,req.url])
    res.setHeader('content-type','application/json')
    if(req.url==='/health') return res.end(JSON.stringify({status:engine==='gpu'&&!gpuReady?'unavailable':'ready',device:engine==='gpu'?'cuda':'cpu'}))
    if(engine==='gpu' && req.url.includes('11111111')) {res.statusCode=404;return res.end('{}')}
    if(engine==='gpu' && req.method==='POST' && rejectPost) {res.destroy();return}
    res.end(JSON.stringify({engine}))
  })
  const cpu=serve('cpu'),gpu=serve('gpu')
  await Promise.all([new Promise(r=>cpu.listen(0,'127.0.0.1',r)),new Promise(r=>gpu.listen(0,'127.0.0.1',r))])
  const process=spawn(globalThis.process.execPath,['server.mjs'],{cwd:new URL('..',import.meta.url),env:{...globalThis.process.env,
    PORT:'0',HOST:'127.0.0.1',VIDEO_GATEWAY_TOKEN:'test-only-token',VIDEO_GATEWAY_URL:`http://127.0.0.1:${cpu.address().port}`,
    VIDEO_GPU_GATEWAY_URL:`http://127.0.0.1:${gpu.address().port}`,VIDEO_GPU_VERIFIED:'true'}})
  t.after(()=>{process.kill();cpu.close();gpu.close()})
  const port=await new Promise((resolve,reject)=>{process.stdout.on('data',b=>{const m=b.toString().match(/listening on (\d+)/);if(m)resolve(m[1])});process.on('error',reject);process.on('exit',c=>reject(Error('proxy exited '+c)))})
  const root=`http://127.0.0.1:${port}/gateway`
  const headers={authorization:'Bearer test-only-token','x-video-user':'test-owner','content-type':'application/json'}
  assert.equal((await fetch(root+'/health')).status,401)
  assert.equal((await (await fetch(root+'/health',{headers})).json()).device,'cuda')
  assert.equal((await (await fetch(root+'/chat',{method:'POST',headers,body:'{}'})).json()).engine,'cpu')
  assert.equal((await (await fetch(root+'/jobs/11111111-1111-1111-1111-111111111111',{headers})).json()).engine,'cpu')
  assert.equal((await (await fetch(root+'/jobs',{method:'POST',headers,body:'{}'})).json()).engine,'gpu')
  assert.equal((await (await fetch(root+'/jobs/22222222-2222-2222-2222-222222222222/pause',{method:'POST',headers})).json()).engine,'gpu')
  assert.equal((await (await fetch(root+'/jobs/11111111-1111-1111-1111-111111111111/stop',{method:'POST',headers})).json()).engine,'cpu')
  assert.equal((await fetch(root+'/jobs/22222222-2222-2222-2222-222222222222/pause',{headers})).status,405)
  rejectPost=true
  const before=calls.filter(c=>c[0]==='cpu'&&c[1]==='POST'&&c[2]==='/jobs').length
  assert.equal((await fetch(root+'/jobs',{method:'POST',headers,body:'{}'})).status,502)
  assert.equal(calls.filter(c=>c[0]==='cpu'&&c[1]==='POST'&&c[2]==='/jobs').length,before)
  gpuReady=false
  assert.equal((await (await fetch(root+'/health',{headers})).json()).device,'cpu')
})
