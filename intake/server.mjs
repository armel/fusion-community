import { createHash, randomBytes } from 'node:crypto';
import { createServer } from 'node:http';
import { pathToFileURL } from 'node:url';

const SUBMISSION_REPO = 'armel/fusion-community';
const AUDIENCE = 'uvstudio-community-intake';
const MAX_APP = 64 + 3840 + 64 * 4096;
const MAX_ZIP = MAX_APP + 512;
const MAX_POST = Math.ceil(MAX_ZIP * 4 / 3) + 16384;
const MAX_URL = 7800;
const MAX_PENDING = 24;
const MAX_RECEIVING = 8;
const TTL = 5 * 60 * 1000;
const ID = /^[A-Za-z0-9_-]{24}$/;
const LOGIN = /^[A-Za-z\d](?:[A-Za-z\d-]{0,38})$/;

class Rejected extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

function origin(value) {
  const url = new URL(value);
  const secure = url.protocol === 'https:';
  const loopback = url.protocol === 'http:' && url.hostname === '127.0.0.1';
  if ((!secure && !loopback) || url.href !== url.origin + '/') {
    throw new Error('Use an HTTPS origin or an HTTP origin on 127.0.0.1.');
  }
  return url.origin;
}

export function configFrom(env = process.env) {
  const names = ['INTAKE_PUBLIC_URL', 'INTAKE_STUDIO_ORIGIN', 'INTAKE_RELEASE_REPO', 'INTAKE_RELEASE_TAG',
    'INTAKE_GITHUB_CLIENT_ID', 'INTAKE_GITHUB_CLIENT_SECRET', 'INTAKE_GITHUB_RELEASE_TOKEN'];
  for (const name of names) {
    if (!env[name]) throw new Error('Missing ' + name);
  }
  if (!/^[\w.-]+\/[\w.-]+$/.test(env.INTAKE_RELEASE_REPO)
      || !/^[\w.-]+$/.test(env.INTAKE_RELEASE_TAG)) throw new Error('Invalid intake release repository or tag.');
  const publicOrigin = origin(env.INTAKE_PUBLIC_URL);
  const allowedLogins = new Set((env.INTAKE_ALLOWED_LOGINS || '').split(',').map(login => login.trim().toLowerCase()).filter(Boolean));
  if ([...allowedLogins].some(login => !LOGIN.test(login))) throw new Error('Invalid intake login.');
  return {
    studioOrigin: origin(env.INTAKE_STUDIO_ORIGIN),
    callback: publicOrigin + '/oauth/callback',
    secure: publicOrigin.startsWith('https:'),
    releaseRepo: env.INTAKE_RELEASE_REPO,
    releaseTag: env.INTAKE_RELEASE_TAG,
    clientId: env.INTAKE_GITHUB_CLIENT_ID,
    clientSecret: env.INTAKE_GITHUB_CLIENT_SECRET,
    releaseToken: env.INTAKE_GITHUB_RELEASE_TOKEN,
    allowedLogins
  };
}

function send(response, status, message, headers = {}) {
  response.writeHead(status, {
    'Cache-Control': 'no-store',
    'Content-Type': 'text/plain; charset=utf-8',
    'Referrer-Policy': 'no-referrer',
    'X-Content-Type-Options': 'nosniff',
    ...headers
  });
  response.end(message);
}

function redirect(response, location, cookie) {
  send(response, 303, '', { Location: String(location), 'Set-Cookie': cookie });
}

function cookie(config, state, value, maxAge) {
  return 'uvstudio_' + state + '=' + value + '; Path=/oauth/callback; HttpOnly; SameSite=Lax; Max-Age=' + maxAge
    + (config.secure ? '; Secure' : '');
}

async function readForm(request) {
  if (request.headers['content-type']?.split(';')[0] !== 'application/x-www-form-urlencoded') {
    throw new Rejected(415, 'Expected a form upload from UV Studio.');
  }
  if (Number(request.headers['content-length']) > MAX_POST) {
    request.resume();
    throw new Rejected(413, 'The upload exceeds the app size limit.');
  }
  const chunks = [];
  let length = 0;
  for await (const chunk of request.iterator({ destroyOnReturn: false })) {
    length += chunk.length;
    if (length > MAX_POST) {
      request.resume();
      throw new Rejected(413, 'The upload exceeds the app size limit.');
    }
    chunks.push(chunk);
  }
  return new URLSearchParams(Buffer.concat(chunks).toString('utf8'));
}

function inspectArchive(zip, filename) {
  // The browser writes one stored entry with no extra fields or data descriptor.
  const entry = Buffer.from(filename.replace(/\.zip$/, '.app'));
  const start = 30 + entry.length;
  const minSize = start + 64 + 46 + entry.length + 22;
  if (zip.length < minSize || zip.length > MAX_ZIP || zip.readUInt32LE(0) !== 0x04034b50) return false;
  const size = zip.readUInt32LE(18);
  const directory = start + size;
  const end = directory + 46 + entry.length;
  if (zip.readUInt16LE(6) !== 0 || zip.readUInt16LE(8) !== 0
      || zip.readUInt16LE(26) !== entry.length || zip.readUInt16LE(28) !== 0
      || zip.readUInt32LE(22) !== size || size < 64 || size > MAX_APP || end + 22 !== zip.length
      || !zip.subarray(30, start).equals(entry)) return false;
  if (zip.readUInt32LE(start) !== 0x31504146
      || ![1, 2].includes(zip.readUInt16LE(start + 4))
      || 64 + zip.readUInt32LE(start + 8) + zip.readUInt16LE(start + 60) !== size) return false;
  return zip.readUInt32LE(directory) === 0x02014b50
    && zip.readUInt16LE(directory + 8) === 0 && zip.readUInt16LE(directory + 10) === 0
    && zip.readUInt32LE(directory + 20) === size && zip.readUInt32LE(directory + 24) === size
    && zip.readUInt32LE(directory + 16) === zip.readUInt32LE(14)
    && zip.readUInt16LE(directory + 28) === entry.length
    && zip.readUInt16LE(directory + 30) === 0 && zip.readUInt16LE(directory + 32) === 0
    && zip.readUInt16LE(directory + 34) === 0 && zip.readUInt32LE(directory + 42) === 0
    && zip.subarray(directory + 46, end).equals(entry)
    && zip.readUInt32LE(end) === 0x06054b50 && zip.readUInt32LE(end + 4) === 0
    && zip.readUInt16LE(end + 8) === 1 && zip.readUInt16LE(end + 10) === 1
    && zip.readUInt32LE(end + 12) === 46 + entry.length
    && zip.readUInt32LE(end + 16) === directory && zip.readUInt16LE(end + 20) === 0;
}

function readDraft(fields) {
  const title = fields.get('title') || '';
  const body = (fields.get('body') || '').replace(/\r\n/g, '\n');
  const filename = fields.get('filename') || '';
  const encoded = fields.get('zip') || '';
  const marker = '### App binary\n\nDrop **' + filename + '** here, then click **Create**.\n';
  if (!/^\[App\] [\x20-\x7E]{1,90}$/.test(title) || body.length > 5000
      || !/^[A-Za-z0-9][A-Za-z0-9._-]{0,62}\.zip$/.test(filename)
      || body.split(marker).length !== 2 || !/^[A-Za-z0-9_-]+$/.test(encoded)) {
    throw new Rejected(400, 'The submission form is incomplete.');
  }
  const zip = Buffer.from(encoded, 'base64url');
  if (!inspectArchive(zip, filename)) throw new Rejected(400, 'The ZIP is not a UV Studio app archive.');
  return { title, body, marker, filename, zip };
}

async function github(fetcher, url, { token, ...options } = {}) {
  const headers = { Accept: 'application/json', 'User-Agent': AUDIENCE, ...options.headers };
  if (token) headers.Authorization = 'Bearer ' + token;
  const result = await fetcher(url, { ...options, headers, signal: AbortSignal.timeout(15000), redirect: 'error' });
  if (!result.ok) throw new Rejected(502, 'GitHub could not complete the upload. You can use the manual ZIP links in UV Studio.');
  return result.json();
}

async function loginWithGitHub(fetcher, config, code, verifier) {
  const result = await github(fetcher, 'https://github.com/login/oauth/access_token', {
    method: 'POST',
    body: new URLSearchParams({
      client_id: config.clientId, client_secret: config.clientSecret, redirect_uri: config.callback,
      code, code_verifier: verifier
    })
  });
  if (!result.access_token) throw new Rejected(403, 'GitHub sign-in did not complete. Try again from UV Studio.');
  const user = await github(fetcher, 'https://api.github.com/user', { token: result.access_token });
  if (!LOGIN.test(user.login || '')) throw new Rejected(403, 'GitHub did not return a valid account.');
  return user.login.toLowerCase();
}

async function uploadZip(fetcher, config, draft, login, state) {
  const head = 'https://api.github.com/repos/' + config.releaseRepo + '/releases';
  const name = 'uvstudio-' + login + '--' + state + '--' + draft.filename;
  const download = 'https://github.com/' + config.releaseRepo + '/releases/download/' + config.releaseTag + '/' + name;
  const body = draft.body.replace(draft.marker, () => '### App binary\n\n[' + draft.filename + '](' + download + ')\n');
  const issue = 'https://github.com/' + SUBMISSION_REPO + '/issues/new?' + new URLSearchParams({ title: draft.title, body });
  if (issue.length > MAX_URL) throw new Rejected(400, 'The issue is too long. Use the manual ZIP links in UV Studio.');

  const release = await github(fetcher, head + '/tags/' + config.releaseTag, { token: config.releaseToken });
  if (!Number.isSafeInteger(release.id) || release.id <= 0 || release.draft || release.immutable) {
    throw new Rejected(502, 'The intake release cannot accept uploads.');
  }
  const upload = 'https://uploads.github.com/repos/' + config.releaseRepo + '/releases/' + release.id + '/assets?'
    + new URLSearchParams({ name });
  const asset = await github(fetcher, upload, {
    method: 'POST', token: config.releaseToken, headers: { 'Content-Type': 'application/zip' }, body: draft.zip
  });
  if (asset.browser_download_url !== download || asset.size !== draft.zip.length) {
    throw new Rejected(502, 'GitHub did not confirm the expected ZIP.');
  }
  return issue;
}

export function createIntake(config, fetcher = globalThis.fetch) {
  const drafts = new Map();
  let receiving = 0;

  async function submit(request, response) {
    if (request.headers.origin !== config.studioOrigin) throw new Rejected(403, 'Open the submission from UV Studio.');
    for (const [state, draft] of drafts) {
      if (draft.expires <= Date.now()) drafts.delete(state);
    }
    if (receiving >= MAX_RECEIVING || drafts.size + receiving >= MAX_PENDING) {
      throw new Rejected(503, 'The intake is busy. Try again or use the manual ZIP links.');
    }
    receiving++;
    let draft;
    try {
      draft = readDraft(await readForm(request));
    } finally {
      receiving--;
    }
    const state = randomBytes(18).toString('base64url');
    const verifier = randomBytes(32).toString('base64url');
    const browser = randomBytes(24).toString('base64url');
    drafts.set(state, { ...draft, verifier, browser, expires: Date.now() + TTL });
    const authorize = new URL('https://github.com/login/oauth/authorize');
    authorize.search = new URLSearchParams({
      client_id: config.clientId, redirect_uri: config.callback, scope: '', state, code_challenge_method: 'S256',
      code_challenge: createHash('sha256').update(verifier).digest('base64url')
    });
    redirect(response, authorize, cookie(config, state, browser, TTL / 1000));
  }

  async function callback(request, response, params) {
    const state = params.get('state') || '';
    const draft = ID.test(state) && drafts.get(state);
    const cookies = (request.headers.cookie || '').split(/;\s*/);
    if (!draft || draft.expires <= Date.now() || !cookies.includes('uvstudio_' + state + '=' + draft.browser)) {
      throw new Rejected(403, 'The submission session expired. Start again from UV Studio.');
    }
    drafts.delete(state);
    const code = params.get('code');
    if (!code) throw new Rejected(403, 'GitHub sign-in did not complete.');
    const login = await loginWithGitHub(fetcher, config, code, draft.verifier);
    if (config.allowedLogins.size && !config.allowedLogins.has(login)) {
      throw new Rejected(403, 'This GitHub account is outside the upload pilot. Use the manual ZIP links.');
    }
    const issue = await uploadZip(fetcher, config, draft, login, state);
    redirect(response, issue, cookie(config, state, '', 0));
  }

  return createServer({ requestTimeout: 20000, headersTimeout: 10000 }, async (request, response) => {
    try {
      const url = new URL(request.url, config.callback);
      if (request.method === 'POST' && url.pathname === '/submit') return await submit(request, response);
      if (request.method === 'GET' && url.pathname === '/oauth/callback') return await callback(request, response, url.searchParams);
      send(response, 404, 'Open app submissions from UV Studio.');
    } catch (error) {
      if (error instanceof Rejected) send(response, error.status, error.message);
      else send(response, 502, 'The ZIP could not be uploaded. Try again or use the manual ZIP links in UV Studio.');
    }
  });
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const port = Number(process.env.PORT || 8787);
  createIntake(configFrom()).listen(port, process.env.HOST || '127.0.0.1',
    () => console.log('UV Studio ZIP intake listening on port ' + port));
}
