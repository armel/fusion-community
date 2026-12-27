import { createHash, timingSafeEqual } from 'node:crypto';
import { Buffer } from 'node:buffer';

// Carries the .app of a Community submission from UV Studio to the GitHub bot:
// a file of up to 260 KiB fits neither a link nor an issue. UV Studio uploads
// it here and writes its SHA-256 in the issue the author opens; the bot reads
// the file back by that SHA-256, so what it checks is what the issue names.
// Nobody signs in here: the author is the GitHub account that opens the issue.
const MAX_APP = 64 + 3840 + 64 * 4096;
const DAY = 24 * 60 * 60 * 1000;
const UNREAD = 2 * DAY;       // the issue was never opened
const RETENTION = 30 * DAY;   // since the bot last read the file

class HttpError extends Error {
  constructor(status, code) {
    super(code);
    this.status = status;
  }
}

// Any page may upload, a local copy of UV Studio included: nothing here
// depends on who sends the file, and only the bot reads it back.
const HEADERS = { 'Access-Control-Allow-Origin': '*', 'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff' };

function json(body, status = 200) {
  return Response.json(body, { status, headers: HEADERS });
}

async function readBody(request) {
  if (Number(request.headers.get('Content-Length')) > MAX_APP) throw new HttpError(413, 'file_too_large');
  const chunks = [];
  let length = 0;
  for await (const chunk of request.body || []) {
    length += chunk.byteLength;
    if (length > MAX_APP) throw new HttpError(413, 'file_too_large');
    chunks.push(chunk);
  }
  return Buffer.concat(chunks, length);
}

// The header and the sizes it announces: the bot does the full check.
function isApp(bytes) {
  return bytes.length >= 66 && bytes.readUInt32LE(0) === 0x31504146 && [1, 2].includes(bytes.readUInt16LE(4)) &&
    64 + bytes.readUInt32LE(8) + bytes.readUInt16LE(60) === bytes.length;
}

function stored(env, id, init) {
  return env.SUBMISSIONS.get(env.SUBMISSIONS.idFromName(id)).fetch('https://app.internal/', init);
}

async function upload(request, env) {
  const { success } = await env.SUBMISSION_LIMIT.limit({ key: request.headers.get('CF-Connecting-IP') || '' });
  if (!success) throw new HttpError(429, 'rate_limited');
  const bytes = await readBody(request);
  if (!isApp(bytes)) throw new HttpError(400, 'invalid_app');
  const id = createHash('sha256').update(bytes).digest('hex');
  if (!(await stored(env, id, { method: 'PUT', body: bytes })).ok) throw new HttpError(502, 'storage_error');
  return json({ id }, 201);
}

function isBot(request, env) {
  const given = Buffer.from(request.headers.get('Authorization') || ''), wanted = Buffer.from('Bearer ' + env.BOT_TOKEN);
  return env.BOT_TOKEN?.length >= 32 && given.length === wanted.length && timingSafeEqual(given, wanted);
}

export default {
  async fetch(request, env) {
    const { pathname } = new URL(request.url);
    try {
      if (pathname === '/apps' && request.method === 'POST') return await upload(request, env);
      const id = /^\/apps\/([0-9a-f]{64})$/.exec(pathname)?.[1];
      if (id && ['GET', 'DELETE'].includes(request.method)) {
        if (!isBot(request, env)) throw new HttpError(403, 'forbidden');
        return await stored(env, id, { method: request.method });
      }
      return json({ error: 'not_found' }, 404);
    } catch (error) {
      return error instanceof HttpError ? json({ error: error.message }, error.status) : json({ error: 'service_error' }, 502);
    }
  }
};

// One uploaded file, erased by its alarm.
export class Submission {
  constructor(ctx) {
    this.storage = ctx.storage;
  }

  async fetch(request) {
    if (request.method === 'PUT') {
      await this.storage.put('app', new Uint8Array(await request.arrayBuffer()));
      // The same file sent again keeps the longer of the two delays.
      await this.storage.setAlarm(Math.max(await this.storage.getAlarm() || 0, Date.now() + UNREAD));
      return json({});
    }
    const app = await this.storage.get('app');
    if (!app) return json({ error: 'not_found' }, 404);
    if (request.method === 'DELETE') {
      await this.alarm();
      return json({});
    }
    await this.storage.setAlarm(Date.now() + RETENTION);
    return new Response(app, { headers: { ...HEADERS, 'Content-Type': 'application/octet-stream' } });
  }

  async alarm() {
    await this.storage.deleteAll();
    await this.storage.deleteAlarm();
  }
}
