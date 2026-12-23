import http from 'node:http'
import { readFileSync } from 'node:fs'

const env = process.env
const page = readFileSync(new URL('./index.html', import.meta.url))
const routes = new Set(['/api/vm', '/api/chat', '/api/vision'])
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
  const reply = (status, value) => {
    res.writeHead(status, {'Content-Type': 'application/json', 'Cache-Control': 'no-store'})
    res.end(JSON.stringify(value))
  }
  if (req.url === '/health' && req.method === 'GET') return reply(200, {status:'ok'})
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

