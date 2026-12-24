import http from 'node:http'
import { readFileSync } from 'node:fs'
import { timingSafeEqual } from 'node:crypto'

const env = process.env
const page = readFileSync(new URL('./index.html', import.meta.url))
const routes = new Set(['/api/vm', '/api/chat', '/api/vision'])
const videoPath = /^\/gateway\/(health|chat(?:\/health)?|jobs(?:\/[0-9a-f-]{36}(?:\/(?:video|image|pause|stop))?)?)$/

function validVideoToken(value) {
  const expected = Buffer.from(env.VIDEO_GATEWAY_TOKEN || '', 'utf8')
  const received = Buffer.from((value || '').replace(/^Bearer /, ''), 'utf8')
  return expected.length > 0 && expected.length === received.length && timingSafeEqual(expected, received)
}

async function videoGateway(req, res) {
  const matched = videoPath.exec(req.url || '')
  if (!matched || !validVideoToken(req.headers.authorization)) return replyJson(res, 401, {error: 'Unauthorized'})
  const submission = ['jobs', 'chat'].includes(matched[1]) || /\/(pause|stop)$/.test(matched[1])
  const allowed = submission ? req.method === 'POST' : req.method === 'GET'
  if (!allowed) return replyJson(res, 405, {})
  try {
    let origin = new URL(env.VIDEO_GATEWAY_URL)
    if (origin.protocol !== 'http:' || origin.pathname !== '/' || origin.search || origin.hash) throw Error('configuration')
    const headers = {Authorization: 'Bearer ' + env.VIDEO_GATEWAY_TOKEN, 'X-Video-User': req.headers['x-video-user'] || ''}
    if (req.headers['content-type']) headers['Content-Type'] = req.headers['content-type']
    const gpu = env.VIDEO_GPU_GATEWAY_URL ? new URL(env.VIDEO_GPU_GATEWAY_URL) : null
    if (gpu && (gpu.protocol !== 'http:' || gpu.pathname !== '/' || gpu.search || gpu.hash)) throw Error('configuration')
    // Select an engine BEFORE accepting a POST. Never retry an ambiguous submission.
    // Chat remains on the existing Ollama host. Old CPU jobs remain accessible.
    const gpuEnabled = env.VIDEO_GPU_VERIFIED === 'true' || (headers['X-Video-User'].startsWith('ci-gpu-'))
    if (gpu && gpuEnabled && !matched[1].startsWith('chat')) {
      if (matched[1].startsWith('jobs/')) {
        try {
          const state = await fetch(new URL(matched[1].split('/').slice(0,2).join('/'), gpu), {
            headers, redirect:'error', signal:AbortSignal.timeout(3000)
          })
          if (state.ok) origin = gpu
        } catch {}
      } else {
        try {
          const health = await fetch(new URL('health', gpu), {headers, redirect:'error', signal:AbortSignal.timeout(3000)})
          if (health.ok && (await health.json()).status === 'ready') origin = gpu
        } catch {}
      }
    }
    const upstream = await fetch(new URL(matched[1], origin), {
      method: req.method,
      headers,
      body: req.method === 'POST' ? await readBody(req, matched[1] === 'chat' ? 24000 : 8 * 1024 * 1024 + 65536) : undefined,
      redirect: 'error',
      signal: AbortSignal.timeout(90000)
    })
    res.writeHead(upstream.status, {
      'Content-Type': upstream.headers.get('content-type') || 'application/json',
      'Cache-Control': 'no-store',
      ...(upstream.headers.get('content-length') ? {'Content-Length': upstream.headers.get('content-length')} : {})
    })
    if (!upstream.body) return res.end()
    for await (const chunk of upstream.body) res.write(chunk)
    res.end()
  } catch { replyJson(res, 502, {error: 'Video engine unavailable'}) }
}

async function readBody(stream, limit) {
  let size = 0
  const chunks = []
  for await (const chunk of stream) {
    size += chunk.length
    if (size > limit) throw Error('size')
    chunks.push(Buffer.from(chunk))
  }
  return Buffer.concat(chunks)
}

function replyJson(res, status, value) {
  res.writeHead(status, {'Content-Type': 'application/json', 'Cache-Control': 'no-store'})
  res.end(JSON.stringify(value))
}
async function json(url, options = {}, limit = 1024 * 1024) {
  const res = await fetch(url, { ...options, redirect: 'error', signal: AbortSignal.timeout(90000) })
  if (!res.ok) throw Error('upstream')
  return readJson(res.body, limit)
}
async function readJson(stream, limit) {
  let size = 0
  const chunks = []
  for await (const chunk of stream) {
    size += chunk.length
    if (size > limit) throw Error('size')
    chunks.push(Buffer.from(chunk))
  }
  return JSON.parse(Buffer.concat(chunks).toString())
}
async function vmStatus() {
  const endpoint = new URL(env.IDENTITY_ENDPOINT)
  endpoint.searchParams.set('resource', 'https://management.azure.com/')
  endpoint.searchParams.set('api-version', '2019-08-01')
  const token = await json(endpoint, {headers: {'X-IDENTITY-HEADER': env.IDENTITY_HEADER}})
  const view = await json('https://management.azure.com' + env.VM_ID + '/instanceView?api-version=2024-07-01',
    {headers: {Authorization: 'Bearer ' + token.access_token}})
  return {statuses: view.statuses.map(({code, displayStatus}) => ({code, displayStatus}))}
}
http.createServer(async (req, res) => {
  const reply = (status, value) => replyJson(res, status, value)
  if (req.url === '/health' && req.method === 'GET') return reply(200, {status:'ok'})
  if ((req.url || '').startsWith('/gateway/')) return videoGateway(req, res)
  // Container Apps authentication verifies the session and injects the principal header.
  let principal
  try { principal = JSON.parse(Buffer.from(req.headers['x-ms-client-principal'], 'base64')) } catch {}
  const roles = principal?.claims?.filter(c => c.typ === principal.role_typ || c.typ === 'roles') || []
  if (!roles.some(c => c.val === 'Studio.Operator')) return reply(403, {error:'Studio.Operator required'})
  if (req.url === '/' && req.method === 'GET') {
    res.writeHead(200, {'Content-Type':'text/html; charset=utf-8', 'Cache-Control':'no-store'})
    return res.end(page)
  }
  if (!routes.has(req.url)) return reply(404, {})
  try {
    if (req.url === '/api/vm' && req.method === 'GET') return reply(200, await vmStatus())
    if (req.url === '/api/vm' || req.method !== 'POST') return reply(405, {})
    if (req.headers['content-type'] !== 'application/json' || req.headers.origin !== env.STUDIO_ORIGIN) return reply(403, {})
    let body
    try { body = await readJson(req, 6 * 1024 * 1024) } catch { return reply(400, {error:'Invalid or oversized JSON'}) }
    if (!body || typeof body.prompt !== 'string' || !body.prompt.trim() || body.prompt.length > 8192) return reply(400, {error:'Invalid prompt'})
    const vision = req.url === '/api/vision'
    if (vision && (typeof body.image !== 'string' || !body.image.length || /[^A-Za-z0-9+/=]/.test(body.image))) return reply(400, {error:'Invalid image'})
    const result = await json(new URL('/api/generate', vision ? env.VISION_ORIGIN : env.LLM_ORIGIN), {
      method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({model:vision ? env.VISION_MODEL : env.LLM_MODEL, prompt:body.prompt,
        images:vision ? [body.image] : undefined, stream:false, options:{num_predict:512}})
    })
    if (typeof result.response !== 'string') throw Error('upstream')
    reply(200, {response:result.response})
  } catch { reply(502, {error:'Integration unavailable'}) }
}).listen(Number(env.PORT || 8080), env.HOST || '0.0.0.0', function () { console.log('Studio listening on', this.address().port) })
