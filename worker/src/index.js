// © 2026 KeCl · v1.7
// Ověří Google přihlášení a teprve pak sáhne tokenem na GitHub.
// Umí jen: přečíst a uložit nastavení, spustit řádný nebo zkušební článek, vytvořit podcast k článku, smazat článek nebo podcast.
// Bez přihlášení jen počítá návštěvy webu: ukládá jediné číslo, žádné údaje o návštěvnících.

const CONFIG_PATH = 'docs/data/config.json';
const WORKFLOW = 'kefa_summary.yml';
const BRANCH = 'main';
const CERTS_URL = 'https://www.googleapis.com/oauth2/v3/certs';
const DELETE_ACTIONS = ['article_return', 'article', 'podcast'];
const MAX_BODY = 200_000;
const SKEW = 60; // tolerance hodin v sekundách

export class Counter {
  constructor(state) { this.db = state.storage; }

  async fetch(request) {
    let count = (await this.db.get('count')) || 0;
    if (request.method === 'POST') await this.db.put('count', ++count);
    return Response.json({ count });
  }
}

class HttpError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}

const fromB64 = s => Uint8Array.from(atob(s), c => c.charCodeAt(0));
const fromB64url = s => fromB64(s.replace(/-/g, '+').replace(/_/g, '/'));
const jsonPart = s => JSON.parse(new TextDecoder().decode(fromB64url(s)));
function toB64(text) {
  let bin = '';
  for (const b of new TextEncoder().encode(text)) bin += String.fromCharCode(b);
  return btoa(bin);
}

let certs = { keys: [], expires: 0, fetched: 0 };

async function googleKey(kid) {
  const now = Date.now();
  let jwk = certs.keys.find(k => k.kid === kid);
  // Neznámý klíč obnoví seznam nejvýš jednou za minutu.
  if (now >= certs.expires || (!jwk && now - certs.fetched > 60_000)) {
    const r = await fetch(CERTS_URL);
    if (!r.ok) throw new HttpError(502, 'Google klíče se nepodařilo načíst.');
    const maxAge = Number((r.headers.get('Cache-Control') || '').match(/max-age=(\d+)/)?.[1] || 300);
    certs = { keys: (await r.json()).keys, expires: now + maxAge * 1000, fetched: now };
    jwk = certs.keys.find(k => k.kid === kid);
  }
  if (!jwk) throw new HttpError(401, 'Neplatné přihlášení.');
  return crypto.subtle.importKey('jwk', { kty: jwk.kty, n: jwk.n, e: jwk.e }, { name: 'RSASSA-PKCS1-v1_5', hash: 'SHA-256' }, false, ['verify']);
}

async function requireUser(request, env) {
  const token = (request.headers.get('Authorization') || '').match(/^Bearer (\S+)$/)?.[1];
  if (!token) throw new HttpError(401, 'Chybí přihlášení.');

  let head, claims, signature;
  const parts = token.split('.');
  try {
    if (parts.length !== 3) throw new Error();
    head = jsonPart(parts[0]); claims = jsonPart(parts[1]); signature = fromB64url(parts[2]);
  } catch { throw new HttpError(401, 'Neplatné přihlášení.'); }
  if (head?.alg !== 'RS256' || !claims) throw new HttpError(401, 'Neplatné přihlášení.');

  const key = await googleKey(head.kid);
  const signed = new TextEncoder().encode(parts[0] + '.' + parts[1]);
  if (!await crypto.subtle.verify('RSASSA-PKCS1-v1_5', key, signature, signed)) throw new HttpError(401, 'Neplatné přihlášení.');

  const now = Date.now() / 1000;
  if (!['https://accounts.google.com', 'accounts.google.com'].includes(claims.iss) || claims.aud !== env.GOOGLE_CLIENT_ID.trim())
    throw new HttpError(401, 'Neplatné přihlášení.');
  if (typeof claims.exp !== 'number' || claims.exp + SKEW < now) throw new HttpError(401, 'Přihlášení vypršelo.');
  if (claims.email_verified !== true || String(claims.email).toLowerCase() !== env.ALLOWED_EMAIL.trim().toLowerCase())
    throw new HttpError(403, 'Tento Google účet nemá k nastavení přístup.');
}

async function github(env, path, opts = {}) {
  const r = await fetch(`https://api.github.com/repos/${env.GITHUB_REPO}/${path}`, {
    ...opts,
    headers: {
      'Authorization': 'Bearer ' + env.GITHUB_TOKEN.trim(),
      'Accept': 'application/vnd.github+json',
      'User-Agent': 'summary-worker',
    },
  });
  if (r.status === 409) throw new HttpError(409, 'Nastavení se mezitím změnilo. Zkus uložit znovu.');
  if (r.status === 401) throw new HttpError(502, 'GitHub token ve službě je neplatný nebo vypršel.');
  if (!r.ok) throw new HttpError(502, `GitHub odpověděl chybou ${r.status}.`);
  return r.status === 204 ? null : r.json();
}

async function readBody(request) {
  const text = await request.text();
  if (text.length > MAX_BODY) throw new HttpError(413, 'Příliš velký požadavek.');
  try {
    const body = JSON.parse(text);
    if (body && typeof body === 'object') return body;
  } catch { /* níže */ }
  throw new HttpError(400, 'Neplatný požadavek.');
}

const validId = id => typeof id === 'string' && /^[a-z0-9-]{1,80}$/.test(id);
function validConfig(c) {
  return !!c && typeof c === 'object' && Array.isArray(c.topics)
    && c.topics.every(t => t && validId(t.id) && typeof t.name === 'string'
      && Array.isArray(t.sources) && t.sources.every(s => s && typeof s === 'object'));
}

async function visits(request, env, route) {
  // Přičítá jen web sumarizátoru. Brání náhodnému, ne úmyslnému navyšování.
  if (route === 'POST /hit' && request.headers.get('Origin') !== env.ALLOWED_ORIGIN) throw new HttpError(403, 'Nepovolený zdroj.');
  const stub = env.COUNTER.get(env.COUNTER.idFromName('summary'));
  return (await stub.fetch('https://counter/', { method: request.method })).json();
}

async function handle(request, env) {
  const route = `${request.method} ${new URL(request.url).pathname}`;
  if (route === 'POST /hit' || route === 'GET /count') return visits(request, env, route);
  if (!['GET /config', 'PUT /config', 'POST /run', 'POST /trial', 'POST /podcast', 'POST /delete'].includes(route)) throw new HttpError(404, 'Neznámá adresa.');
  for (const name of ['GITHUB_TOKEN', 'GOOGLE_CLIENT_ID', 'ALLOWED_EMAIL'])
    if (!env[name]?.trim()) throw new HttpError(500, `Ve službě chybí hodnota ${name}.`);
  await requireUser(request, env);

  if (route === 'GET /config') {
    const f = await github(env, `contents/${CONFIG_PATH}?ref=${BRANCH}`);
    return { config: JSON.parse(new TextDecoder().decode(fromB64(f.content.replace(/\n/g, '')))), sha: f.sha };
  }
  const body = await readBody(request);
  if (route === 'PUT /config') {
    if (!validConfig(body.config) || typeof body.sha !== 'string') throw new HttpError(400, 'Neplatné nastavení.');
    const r = await github(env, `contents/${CONFIG_PATH}`, {
      method: 'PUT',
      body: JSON.stringify({ message: 'Nastavení: úprava z appky', branch: BRANCH, sha: body.sha, content: toB64(JSON.stringify(body.config, null, 2) + '\n') }),
    });
    return { sha: r.content.sha };
  }
  if (!validId(body.topic)) throw new HttpError(400, 'Neplatné téma.');
  const inputs = { topic: body.topic };
  if (route === 'POST /run') inputs.digest = 'true';
  if (route === 'POST /trial') Object.assign(inputs, { trial: 'true', podcast: String(body.podcast === true) });
  if (route === 'POST /podcast') {
    if (!validId(body.id)) throw new HttpError(400, 'Neplatný článek.');
    Object.assign(inputs, { podcast: 'true', article_id: body.id });
  }
  if (route === 'POST /delete') {
    if (!validId(body.id) || !DELETE_ACTIONS.includes(body.what)) throw new HttpError(400, 'Neplatné mazání.');
    Object.assign(inputs, { delete_id: body.id, delete_what: body.what });
  }
  await github(env, `actions/workflows/${WORKFLOW}/dispatches`, {
    method: 'POST', body: JSON.stringify({ ref: BRANCH, inputs }),
  });
  return { ok: true };
}

export default {
  async fetch(request, env) {
    const headers = {
      'Access-Control-Allow-Origin': env.ALLOWED_ORIGIN,
      'Vary': 'Origin',
      'Cache-Control': 'no-store',
    };
    if (request.method === 'OPTIONS') {
      return new Response(null, { status: 204, headers: { ...headers,
        'Access-Control-Allow-Methods': 'GET, PUT, POST',
        'Access-Control-Allow-Headers': 'Authorization, Content-Type',
        'Access-Control-Max-Age': '86400' } });
    }
    try {
      return Response.json(await handle(request, env), { headers });
    } catch (e) {
      if (!(e instanceof HttpError)) console.error(e);
      const known = e instanceof HttpError;
      return Response.json({ error: known ? e.message : 'Neočekávaná chyba služby.' }, { status: known ? e.status : 500, headers });
    }
  },
};
