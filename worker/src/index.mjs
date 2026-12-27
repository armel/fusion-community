import { createHash, createHmac, randomBytes, sign, timingSafeEqual } from 'node:crypto';
import { Buffer } from 'node:buffer';

const MAX_APP = 64 + 3840 + 64 * 4096;
const MAX_REQUEST = Math.ceil(MAX_APP * 4 / 3) + 6000;
const CHUNK = 64 * 1024;
const PENDING = 20 * 60 * 1000;
const RETENTION = 30 * 24 * 60 * 60 * 1000;
const UUID = /^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/;
const LOGIN = /^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$/;
const COOKIE = '__Host-uvstudio-community-login';
const GITHUB = 'https://api.github.com';
const UTF8 = new TextDecoder('utf-8', { fatal: true });

class HttpError extends Error {
  constructor(status, code) {
    super(code);
    this.status = status;
  }
}

function headers(extra = {}) {
  return { 'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer', 'X-Content-Type-Options': 'nosniff', ...extra };
}

function json(body, status = 200, extra) {
  return Response.json(body, { status, headers: headers(extra) });
}

function redirect(url, cookie) {
  return new Response(null, { status: 303, headers: headers({ Location: String(url), 'Set-Cookie': cookie }) });
}

function equal(left, right) {
  const a = Buffer.from(left || ''), b = Buffer.from(right || '');
  return a.length === b.length && timingSafeEqual(a, b);
}

function configuration(env) {
  if (!env.SESSION_SECRET || env.SESSION_SECRET.length < 32 || !env.GITHUB_CLIENT_ID
      || !env.GITHUB_CLIENT_SECRET || !env.GITHUB_APP_ID || !env.GITHUB_PRIVATE_KEY || !env.GITHUB_INSTALLATION_ID
      || !env.PUBLIC_ORIGIN || !env.BOT_TOKEN || env.BOT_TOKEN.length < 32) throw new HttpError(503, 'unconfigured');
}

function makeTicket(env, kind, value, seconds) {
  const body = Buffer.from(JSON.stringify({ kind, value, exp: Math.floor(Date.now() / 1000) + seconds })).toString('base64url');
  const mac = createHmac('sha256', env.SESSION_SECRET).update(body).digest('base64url');
  return body + '.' + mac;
}

function readTicket(env, ticket, kind) {
  const [body, mac, extra] = (ticket || '').split('.');
  if (!body || !mac || extra !== undefined || body.length > 1024
      || !equal(mac, createHmac('sha256', env.SESSION_SECRET).update(body).digest('base64url'))) return null;
  try {
    const data = JSON.parse(Buffer.from(body, 'base64url'));
    return data.kind === kind && data.exp > Date.now() / 1000 ? data.value : null;
  } catch {
    return null;
  }
}

function browserCookie(value, seconds) {
  return COOKIE + '=' + value + '; Path=/; Max-Age=' + seconds + '; Secure; HttpOnly; SameSite=Lax';
}

function readCookie(request) {
  const prefix = COOKIE + '=';
  return (request.headers.get('Cookie') || '').split(/;\s*/).find(item => item.startsWith(prefix))?.slice(prefix.length);
}

function publicCallback(env) {
  return new URL('/oauth/callback', env.PUBLIC_ORIGIN).href;
}

function login(env, url) {
  const draft = url.searchParams.get('draft');
  if (!UUID.test(draft || '')) throw new HttpError(400, 'invalid_draft');
  const state = randomBytes(24).toString('base64url');
  const verifier = randomBytes(32).toString('base64url');
  const popup = url.searchParams.get('popup') === '1';
  const authorize = new URL('https://github.com/login/oauth/authorize');
  authorize.search = new URLSearchParams({
    client_id: env.GITHUB_CLIENT_ID, redirect_uri: publicCallback(env), scope: '', state, code_challenge_method: 'S256',
    code_challenge: createHash('sha256').update(verifier).digest('base64url')
  }).toString();
  return redirect(authorize, browserCookie(makeTicket(env, 'login', { draft, state, verifier, popup }, 600), 600));
}

async function github(url, { token, ...options } = {}) {
  const requestHeaders = { Accept: 'application/vnd.github+json', 'User-Agent': 'uvstudio-community', ...options.headers };
  if (token) requestHeaders.Authorization = 'Bearer ' + token;
  const response = await fetch(url, { ...options, headers: requestHeaders, redirect: 'manual', signal: AbortSignal.timeout(15000) });
  if (response.status >= 300 && response.status < 400) {
    const location = response.headers.get('Location');
    const next = location && new URL(location, url);
    const path = next && /^\/[A-Za-z/_-]{1,60}$/.test(next.pathname) ? next.pathname : 'masked';
    console.warn('GitHub redirect', response.status, next?.hostname || 'missing', path);
    throw new HttpError(502, 'github_redirect');
  }
  if (!response.ok) throw new HttpError(502, 'github_error');
  return response.json();
}

async function callback(request, env, url) {
  const loginState = readTicket(env, readCookie(request), 'login');
  if (!loginState || !equal(url.searchParams.get('state'), loginState.state)) throw new HttpError(403, 'invalid_login');
  const studio = new URL(env.STUDIO_URL);
  const fragment = new URLSearchParams({ community_draft: loginState.draft });
  if (loginState.popup) fragment.set('community_popup', '1');
  const code = url.searchParams.get('code');
  let phase = 'exchange';
  try {
    if (!code) throw new HttpError(403, 'login_cancelled');
    const oauth = await github('https://github.com/login/oauth/access_token', {
      method: 'POST', headers: { Accept: 'application/json', 'Content-Type': 'application/x-www-form-urlencoded' },
      body: new URLSearchParams({ client_id: env.GITHUB_CLIENT_ID, client_secret: env.GITHUB_CLIENT_SECRET,
        redirect_uri: publicCallback(env), code, code_verifier: loginState.verifier }).toString()
    });
    if (!oauth.access_token) {
      console.warn('GitHub OAuth refused the exchange', typeof oauth.error === 'string' ? oauth.error : 'missing_access_token');
      throw new HttpError(403, 'login_failed');
    }
    phase = 'profile';
    const user = await github(GITHUB + '/user', { token: oauth.access_token });
    if (!LOGIN.test(user.login || '')) throw new HttpError(403, 'github_identity_missing');
    fragment.set('community_session', makeTicket(env, 'submit', { login: user.login }, 3600));
  } catch (error) {
    const reason = error instanceof HttpError ? error.message : 'login_failed';
    if (reason !== 'login_cancelled') {
      const errorType = ['HttpError', 'TypeError', 'SyntaxError', 'AbortError', 'TimeoutError'].includes(error?.name)
        ? error.name : 'Error';
      const keywords = ['redirect', 'timeout', 'abort', 'json', 'body', 'signal', 'url', 'header', 'method', 'fetch', 'network'];
      const detail = keywords.filter(word => String(error?.message).toLowerCase().includes(word)).join(',');
      console.warn('GitHub sign-in failed', reason, phase, errorType, detail);
    }
    fragment.set('community_error', reason);
  }
  studio.hash = fragment.toString();
  return redirect(studio, browserCookie('', 0));
}

async function installationToken(env) {
  const part = value => Buffer.from(JSON.stringify(value)).toString('base64url');
  const now = Math.floor(Date.now() / 1000);
  const claims = part({ alg: 'RS256', typ: 'JWT' }) + '.' +
    part({ iat: now - 60, exp: now + 480, iss: env.GITHUB_APP_ID });
  const jwt = claims + '.' + sign('RSA-SHA256', Buffer.from(claims), env.GITHUB_PRIVATE_KEY).toString('base64url');
  const installation = encodeURIComponent(env.GITHUB_INSTALLATION_ID);
  const access = await github(GITHUB + '/app/installations/' + installation + '/access_tokens', {
    method: 'POST', token: jwt, headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ repositories: [env.GITHUB_REPOSITORY.split('/')[1]], permissions: { issues: 'write' } })
  });
  if (!access.token) throw new HttpError(502, 'github_error');
  return access.token;
}

async function readJson(request) {
  if (request.headers.get('Content-Type')?.split(';')[0] !== 'application/json' || !request.body) {
    throw new HttpError(415, 'invalid_payload');
  }
  if (Number(request.headers.get('Content-Length')) > MAX_REQUEST) throw new HttpError(413, 'file_too_large');
  const chunks = [];
  let length = 0;
  for await (const chunk of request.body) {
    length += chunk.byteLength;
    if (length > MAX_REQUEST) throw new HttpError(413, 'file_too_large');
    chunks.push(chunk);
  }
  try {
    return JSON.parse(UTF8.decode(Buffer.concat(chunks, length)));
  } catch {
    throw new HttpError(400, 'invalid_payload');
  }
}

function appName(bytes, offset) {
  const field = bytes.subarray(offset, offset + 16);
  const end = field.indexOf(0);
  return field.subarray(0, end < 0 ? field.length : end).toString('latin1');
}

function readApp(value) {
  if (typeof value !== 'string' || !/^[A-Za-z0-9_-]+$/.test(value)) throw new HttpError(400, 'invalid_app');
  const bytes = Buffer.from(value, 'base64url');
  if (bytes.length > MAX_APP) throw new HttpError(413, 'file_too_large');
  if (bytes.length < 66 || bytes.readUInt32LE(0) !== 0x31504146 || ![1, 2].includes(bytes.readUInt16LE(4))
      || bytes.readUInt32LE(8) + bytes.readUInt16LE(60) + 64 !== bytes.length) throw new HttpError(400, 'invalid_app');
  const name = appName(bytes, 20);
  const version = appName(bytes, 36);
  if (!/^[\x20-\x7E]{1,16}$/.test(name) || !/[a-z0-9]/i.test(name)
      || !/^v?\d+(?:\.\d+)*(?:[-_]?[a-z]+\d*)?$/i.test(version)) throw new HttpError(400, 'invalid_app');
  return { bytes, name, version };
}

function line(value, min, max) {
  if (typeof value !== 'string') throw new HttpError(400, 'invalid_fields');
  const valueOnOneLine = value.replace(/\s+/g, ' ').trim();
  if (valueOnOneLine.length < min || valueOnOneLine.length > max) throw new HttpError(400, 'invalid_fields');
  return valueOnOneLine;
}

function issueBody(data, app, owner) {
  const fields = data.fields;
  if (!fields || !['Radio', 'Tools', 'Games', 'Demos'].includes(fields.category)
      || data.consent !== true || typeof data.screen !== 'string'
      || !/^uvstudio-screen:1:[A-Za-z0-9_-]{1,1500}$/.test(data.screen)) throw new HttpError(400, 'invalid_fields');
  const author = line(fields.author, 1, 24);
  const description = line(fields.description, 10, 140);
  const firmware = line(fields.firmware, 0, 40);
  const source = line(fields.source, 0, 208);
  if (source && !/^https:\/\/[^\s<>|"'\\]{4,200}$/.test(source)) throw new HttpError(400, 'invalid_fields');
  const section = (name, value) => '### ' + name + '\n\n' + value;
  const sections = [
    'Submitted from UV Studio by @' + owner + '.',
    section('App name', app.name),
    section('Author', author),
    section('Category', fields.category),
    section('Description', description),
    section('Firmware tested', firmware || '_No response_'),
    section('Source code', source || '_No response_'),
    section('Screenshot', '```text\n' + data.screen + '\n```'),
    section('App binary', '```text\nuvstudio-worker:1:' + data.id + '\n```'),
    section('Checks', [
      '- [x] I tested this app on my radio.',
      '- [x] I may distribute this app and agree to its redistribution through UV Studio.',
      '- [x] I understand that the app can be removed from the catalog at any time.'
    ].join('\n'))
  ];
  return sections.join('\n\n') + '\n';
}

async function submit(request, env, cors) {
  const session = readTicket(env, request.headers.get('Authorization')?.replace(/^Bearer /, ''), 'submit');
  if (!session) throw new HttpError(401, 'login_required');
  const rate = await env.SUBMISSION_LIMIT.limit({ key: session.login.toLowerCase() });
  if (!rate.success) throw new HttpError(429, 'rate_limited');
  const data = await readJson(request);
  if (!UUID.test(data?.id || '')) throw new HttpError(400, 'invalid_draft');
  const app = readApp(data.binary);
  const sha = createHash('sha256').update(app.bytes).digest('hex');
  const body = issueBody(data, app, session.login);
  const title = '[App] ' + app.name + ' ' + app.version;
  const stub = env.SUBMISSIONS.get(env.SUBMISSIONS.idFromName(data.id));
  const stored = await stub.fetch('https://draft.internal/blob', {
    method: 'PUT', headers: { 'X-Owner': session.login, 'X-SHA256': sha, 'X-Form-SHA256': createHash('sha256').update(title + '\n' + body).digest('hex') },
    body: app.bytes
  });
  if (!stored.ok) throw new HttpError(409, 'draft_conflict');
  const draft = await stored.json();
  if (draft.issue) return json({ issue: issueUrl(env, draft.issue) }, 200, cors);
  if (!draft.created) throw new HttpError(409, 'submission_pending');

  let token;
  try {
    token = await installationToken(env);
  } catch (error) {
    await stub.fetch('https://draft.internal/blob', { method: 'DELETE' });
    throw error;
  }
  // An ambiguous GitHub failure leaves the draft reserved to prevent a duplicate issue on retry.
  const issue = await github(GITHUB + '/repos/' + env.GITHUB_REPOSITORY + '/issues', {
    method: 'POST', token, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ title, body })
  });
  if (!Number.isSafeInteger(issue.number) || issue.number < 1) throw new HttpError(502, 'github_error');
  const bound = await stub.fetch('https://draft.internal/issue/' + issue.number, { method: 'PUT' });
  if (!bound.ok) throw new HttpError(502, 'storage_error');
  return json({ issue: issueUrl(env, issue.number) }, 201, cors);
}

function issueUrl(env, number) {
  return 'https://github.com/' + env.GITHUB_REPOSITORY + '/issues/' + number;
}

function internal(request, env, id, issue) {
  if (!equal(request.headers.get('Authorization'), 'Bearer ' + env.BOT_TOKEN)) throw new HttpError(403, 'forbidden');
  const stub = env.SUBMISSIONS.get(env.SUBMISSIONS.idFromName(id));
  return stub.fetch('https://draft.internal/issue/' + issue, { method: request.method });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const origin = request.headers.get('Origin');
    const trusted = origin === new URL(env.STUDIO_URL).origin;
    const cors = trusted ? { 'Access-Control-Allow-Origin': origin, Vary: 'Origin' } : {};
    try {
      if (request.method === 'GET' && url.pathname === '/health') {
        configuration(env);
        return json({ ready: true });
      }
      if (url.pathname === '/submissions' && !trusted) throw new HttpError(403, 'forbidden');
      if (url.pathname === '/submissions' && request.method === 'OPTIONS') {
        return new Response(null, { status: 204, headers: headers({ ...cors,
          'Access-Control-Allow-Methods': 'POST, OPTIONS', 'Access-Control-Allow-Headers': 'Authorization, Content-Type' }) });
      }
      configuration(env);
      if (url.pathname === '/login' && request.method === 'GET') return login(env, url);
      if (url.pathname === '/oauth/callback' && request.method === 'GET') return await callback(request, env, url);
      if (url.pathname === '/submissions' && request.method === 'POST') return await submit(request, env, cors);
      const route = /^\/internal\/submissions\/([^/]+)\/([1-9]\d*)$/.exec(url.pathname);
      if (route && UUID.test(route[1]) && ['GET', 'DELETE'].includes(request.method)) {
        return await internal(request, env, route[1], route[2]);
      }
      return json({ error: 'not_found' }, 404, cors);
    } catch (error) {
      return error instanceof HttpError ? json({ error: error.message }, error.status, cors)
        : json({ error: 'service_error' }, 502, cors);
    }
  }
};

// Use the SQLite storage backend with bounded chunks so values fit the KV API.
export class Submission {
  constructor(ctx) {
    this.ctx = ctx;
  }

  async fetch(request) {
    const { method } = request;
    const path = new URL(request.url).pathname;
    const storage = this.ctx.storage;
    if (path === '/blob' && method === 'PUT') {
      const bytes = new Uint8Array(await request.arrayBuffer());
      const fresh = { owner: request.headers.get('X-Owner'), sha: request.headers.get('X-SHA256'),
        form: request.headers.get('X-Form-SHA256'), count: Math.ceil(bytes.length / CHUNK), issue: 0 };
      return storage.transaction(async tx => {
        const prior = await tx.get('meta');
        if (prior) return prior.owner === fresh.owner && prior.sha === fresh.sha && prior.form === fresh.form
          ? json({ created: false, issue: prior.issue }) : json({}, 409);
        const values = { meta: fresh };
        for (let i = 0; i < fresh.count; i++) values['file' + i] = bytes.slice(i * CHUNK, (i + 1) * CHUNK);
        await tx.put(values);
        await tx.setAlarm(Date.now() + PENDING);
        return json({ created: true });
      });
    }
    const meta = await storage.get('meta');
    if (!meta) return json({}, 404);
    if (path === '/blob' && method === 'DELETE' && !meta.issue) {
      await this.alarm();
      return json({});
    }
    const number = Number(/^\/issue\/([1-9]\d*)$/.exec(path)?.[1]);
    if (!Number.isSafeInteger(number) || number < 1) return json({}, 404);
    if (method === 'PUT' && !meta.issue) {
      await storage.put('meta', { ...meta, issue: number });
      await storage.setAlarm(Date.now() + RETENTION);
      return json({});
    }
    if (!meta.issue) return json({}, 425);
    if (meta.issue !== number) return json({}, 404);
    if (method === 'DELETE') {
      await this.alarm();
      return json({});
    }
    if (method !== 'GET') return json({}, 405);
    const keys = Array.from({ length: meta.count }, (_, i) => 'file' + i);
    const chunks = await storage.get(keys);
    return new Response(Buffer.concat(keys.map(key => chunks.get(key))), {
      headers: headers({ 'Content-Type': 'application/octet-stream', 'X-Community-Owner': meta.owner, 'X-Community-SHA256': meta.sha })
    });
  }

  async alarm() {
    await this.ctx.storage.deleteAll();
    await this.ctx.storage.deleteAlarm();
  }
}
