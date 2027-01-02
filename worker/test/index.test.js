// © 2026 KeCl · v1.7
import { test, before, beforeEach } from 'node:test';
import assert from 'node:assert/strict';
import worker, { Counter } from '../src/index.js';

const env = { GITHUB_TOKEN: 'gh-secret', GOOGLE_CLIENT_ID: 'client-1', ALLOWED_EMAIL: 'Owner@example.com', GITHUB_REPO: 'o/r', ALLOWED_ORIGIN: 'https://web.example' };
const b64u = x => Buffer.from(typeof x === 'string' ? x : JSON.stringify(x)).toString('base64url');
const alg = { name: 'RSASSA-PKCS1-v1_5', modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: 'SHA-256' };
let good, evil, jwk, calls;

before(async () => {
  good = await crypto.subtle.generateKey(alg, true, ['sign', 'verify']);
  evil = await crypto.subtle.generateKey(alg, true, ['sign', 'verify']);
  jwk = { ...await crypto.subtle.exportKey('jwk', good.publicKey), kid: 'k1' };
});
beforeEach(() => {
  calls = [];
  globalThis.fetch = async (url, opts = {}) => {
    if (String(url).includes('googleapis')) return Response.json({ keys: [jwk] }, { headers: { 'Cache-Control': 'max-age=3600' } });
    calls.push({ url, ...opts });
    if (String(url).includes('dispatches')) return new Response(null, { status: 204 });
    if (opts.method === 'PUT') return Response.json({ content: { sha: 'new' } });
    return Response.json({ sha: 'old', content: Buffer.from('{"topics":[{"name":"Žluťoučký"}]}').toString('base64') });
  };
});

async function jwt(over = {}, key = good, head = {}) {
  const claims = { iss: 'https://accounts.google.com', aud: 'client-1', email: 'owner@example.com', email_verified: true, exp: Date.now() / 1000 + 600, ...over };
  const s = b64u({ alg: 'RS256', kid: 'k1', ...head }) + '.' + b64u(claims);
  return s + '.' + Buffer.from(await crypto.subtle.sign(alg.name, key.privateKey, Buffer.from(s))).toString('base64url');
}
const call = (token, method = 'GET', path = '/config', body) => worker.fetch(new Request('https://w.example' + path, {
  method, headers: token ? { Authorization: 'Bearer ' + token } : {}, body: body && JSON.stringify(body) }), env);

test('správný účet přečte nastavení včetně diakritiky', async () => {
  const r = await call(await jwt());
  assert.equal(r.status, 200);
  assert.deepEqual(await r.json(), { config: { topics: [{ name: 'Žluťoučký' }] }, sha: 'old' });
  assert.equal(r.headers.get('Access-Control-Allow-Origin'), 'https://web.example');
});

test('neplatná přihlášení se na GitHub nedostanou', async () => {
  const cases = [
    [undefined, 401], ['nesmysl', 401], ['a.b.c', 401],
    [await jwt({}, evil), 401],
    [await jwt({}, good, { alg: 'none' }), 401],
    [await jwt({}, good, { kid: 'jiny' }), 401],
    [await jwt({ aud: 'jina-appka' }), 401],
    [await jwt({ iss: 'https://evil.example' }), 401],
    [await jwt({ exp: Date.now() / 1000 - 3600 }), 401],
    [await jwt({ exp: undefined }), 401],
    [await jwt({ email: 'other@example.com' }), 403],
    [await jwt({ email_verified: false }), 403],
  ];
  for (const [token, status] of cases)
    for (const [m, p] of [['GET', '/config'], ['PUT', '/config'], ['POST', '/run'], ['POST', '/trial'], ['POST', '/podcast'], ['POST', '/delete']])
      assert.equal((await call(token, m, p, m === 'GET' ? undefined : {})).status, status);
  assert.equal(calls.length, 0);
});

test('uložení zapíše jen soubor s nastavením', async () => {
  const config = { topics: [{ id: 'akcie', name: 'Akcie ž', sources: [] }] };
  const r = await call(await jwt(), 'PUT', '/config', { config, sha: 'old' });
  assert.deepEqual(await r.json(), { sha: 'new' });
  assert.equal(calls[0].url, 'https://api.github.com/repos/o/r/contents/docs/data/config.json');
  const sent = JSON.parse(calls[0].body);
  assert.equal(sent.sha, 'old');
  assert.deepEqual(JSON.parse(Buffer.from(sent.content, 'base64').toString()), config);
});

test('vadné nastavení ani téma neprojde', async () => {
  const t = await jwt();
  for (const config of [null, {}, { topics: [{ id: '../x', name: 'a', sources: [] }] }, { topics: [{ id: 'a', name: 'a' }] }])
    assert.equal((await call(t, 'PUT', '/config', { config, sha: 'old' })).status, 400);
  assert.equal((await call(t, 'POST', '/run', { topic: '$(x)' })).status, 400);
  assert.equal((await call(t, 'DELETE', '/config')).status, 404);
  assert.equal(calls.length, 0);
});

test('spuštění zpracování', async () => {
  assert.equal((await call(await jwt(), 'POST', '/run', { topic: 'akcie' })).status, 200);
  assert.deepEqual(JSON.parse(calls[0].body), { ref: 'main', inputs: { topic: 'akcie', digest: 'true' } });
});

test('zkušební článek a mazání', async () => {
  const t = await jwt();
  const inputs = async (path, body) => { calls.length = 0; assert.equal((await call(t, 'POST', path, body)).status, 200); return JSON.parse(calls[0].body).inputs; };
  assert.deepEqual(await inputs('/trial', { topic: 'akcie' }), { topic: 'akcie', trial: 'true', podcast: 'false' });
  assert.deepEqual(await inputs('/trial', { topic: 'akcie', podcast: true }), { topic: 'akcie', trial: 'true', podcast: 'true' });
  assert.deepEqual(await inputs('/delete', { topic: 'akcie', id: '2026-12-27', what: 'podcast' }), { topic: 'akcie', delete_id: '2026-12-27', delete_what: 'podcast' });
  assert.deepEqual(await inputs('/podcast', { topic: 'akcie', id: '2026-12-27' }), { topic: 'akcie', podcast: 'true', article_id: '2026-12-27' });
  calls.length = 0;
  assert.equal((await call(t, 'POST', '/podcast', { topic: 'akcie', id: '../x' })).status, 400);
  for (const body of [{ topic: 'akcie' }, { topic: 'akcie', id: '../x', what: 'article' }, { topic: 'akcie', id: 'a', what: 'all' }])
    assert.equal((await call(t, 'POST', '/delete', body)).status, 400);
  assert.equal(calls.length, 0);
});

test('chybějící hodnota a chyba GitHubu mají srozumitelnou hlášku', async () => {
  const r = await worker.fetch(new Request('https://w.example/config'), { ...env, GITHUB_TOKEN: '' });
  assert.match((await r.json()).error, /GITHUB_TOKEN/);
  const f = globalThis.fetch;
  globalThis.fetch = (u, o) => String(u).includes('api.github.com') ? Promise.resolve(new Response('gh-secret', { status: 409 })) : f(u, o);
  const c = await call(await jwt(), 'PUT', '/config', { config: { topics: [] }, sha: 'x' });
  assert.equal(c.status, 409);
  assert.doesNotMatch(await c.text(), /gh-secret/);
});

test('počítadlo přičítá jen vlastnímu webu a nepotřebuje přihlášení', async () => {
  const db = new Map();
  const counter = new Counter({ storage: { get: async k => db.get(k), put: async (k, v) => void db.set(k, v) } });
  const e = { ALLOWED_ORIGIN: env.ALLOWED_ORIGIN, COUNTER: { idFromName: n => n, get: () => ({ fetch: (u, o) => counter.fetch(new Request(u, o)) }) } };
  const visit = (method, path, origin = env.ALLOWED_ORIGIN) => worker.fetch(new Request('https://w.example' + path, { method, headers: { Origin: origin } }), e);
  assert.deepEqual(await (await visit('GET', '/count')).json(), { count: 0 });
  assert.deepEqual(await (await visit('POST', '/hit')).json(), { count: 1 });
  assert.equal((await visit('POST', '/hit', 'https://evil.example')).status, 403);
  assert.equal((await visit('GET', '/hit')).status, 404);
  assert.deepEqual(await (await visit('GET', '/count')).json(), { count: 1 });
  assert.equal(calls.length, 0);
});
