import { createHash, timingSafeEqual } from 'node:crypto';
import { Buffer } from 'node:buffer';

// Carries the .app of a Community submission from UV Studio to the GitHub bot:
// a file of up to 260 KiB fits neither a link nor an issue. UV Studio uploads
// it here and writes its SHA-256 in the issue the author opens; the bot reads
// the file back by that SHA-256, so what it checks is what the issue names.
// Nobody signs in here: the author is the GitHub account that opens the issue.
const MAX_APP = 64 + 3840 + 64 * 4096;
const MAX_STORAGE = 1_000_000_000;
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

function legacyStorage(env, id, init) {
  return env.SUBMISSIONS.get(env.SUBMISSIONS.idFromName(id)).fetch('https://app.internal/', init);
}

function stored(env, id, init) {
  return env.APP_STORAGE.get(env.APP_STORAGE.idFromName('community')).fetch('https://app.internal/' + id, init);
}

async function upload(request, env) {
  const { success } = await env.SUBMISSION_LIMIT.limit({ key: request.headers.get('CF-Connecting-IP') || '' });
  if (!success) throw new HttpError(429, 'rate_limited');
  const bytes = await readBody(request);
  if (!isApp(bytes)) throw new HttpError(400, 'invalid_app');
  const id = createHash('sha256').update(bytes).digest('hex');
  const result = await stored(env, id, { method: 'PUT', body: bytes });
  if (result.status === 507) throw new HttpError(507, 'storage_full');
  if (!result.ok) throw new HttpError(502, 'storage_error');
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
        const init = { method: request.method };
        const current = await stored(env, id, init);
        if (request.method === 'GET' && current.status !== 404) return current;
        if (!current.ok && current.status !== 404) return current;
        // Keep pending uploads made before this namespace was added readable and removable.
        const previous = await legacyStorage(env, id, init);
        return current.ok && previous.status === 404 ? current : previous;
      }
      return json({ error: 'not_found' }, 404);
    } catch (error) {
      return error instanceof HttpError ? json({ error: error.message }, error.status) : json({ error: 'service_error' }, 502);
    }
  }
};

// Every new upload goes through the same SQLite database. The size check
// and the write are in one synchronous transaction, even for concurrent uploads.
export class AppStorage {
  constructor(ctx) {
    this.storage = ctx.storage;
    this.sql = this.storage.sql;
    this.initialized = false;
  }

  initialize() {
    if (this.initialized) return;
    this.sql.exec(
      'CREATE TABLE IF NOT EXISTS apps (id TEXT PRIMARY KEY, app BLOB NOT NULL, expires INTEGER NOT NULL) WITHOUT ROWID'
    );
    this.sql.exec('CREATE INDEX IF NOT EXISTS apps_expiry ON apps (expires)');
    this.initialized = true;
  }

  async scheduleExpiry() {
    const next = this.sql.exec('SELECT expires FROM apps ORDER BY expires LIMIT 1').toArray()[0];
    if (next) {
      await this.storage.setAlarm(next.expires);
    } else {
      this.initialized = false;
      await Promise.all([this.storage.deleteAlarm(), this.storage.deleteAll()]);
    }
  }

  async fetch(request) {
    const id = new URL(request.url).pathname.slice(1);
    if (request.method === 'PUT') {
      const app = await request.arrayBuffer();
      this.initialize();
      try {
        this.storage.transactionSync(() => {
          this.sql.exec(
            'INSERT INTO apps (id, app, expires) VALUES (?, ?, ?) ON CONFLICT(id) DO UPDATE SET expires = MAX(apps.expires, excluded.expires)',
            id, app, Date.now() + UNREAD
          );
          if (this.sql.databaseSize > MAX_STORAGE) throw new HttpError(507, 'storage_full');
        });
      } catch (error) {
        if (error instanceof HttpError) return json({ error: error.message }, error.status);
        throw error;
      }
      await this.scheduleExpiry();
      return json({});
    }

    this.initialize();
    if (request.method === 'DELETE') {
      const removed = this.sql.exec('DELETE FROM apps WHERE id = ? RETURNING id', id).toArray();
      await this.scheduleExpiry();
      return removed.length ? json({}) : json({ error: 'not_found' }, 404);
    }

    const now = Date.now();
    const row = this.sql.exec(
      'UPDATE apps SET expires = ? WHERE id = ? AND expires > ? RETURNING app',
      now + RETENTION, id, now
    ).toArray()[0];
    await this.scheduleExpiry();
    if (!row) return json({ error: 'not_found' }, 404);
    return new Response(row.app, { headers: { ...HEADERS, 'Content-Type': 'application/octet-stream' } });
  }

  async alarm() {
    this.initialize();
    this.sql.exec('DELETE FROM apps WHERE expires <= ?', Date.now());
    await this.scheduleExpiry();
  }
}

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
