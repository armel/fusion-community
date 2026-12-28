import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { DatabaseSync } from 'node:sqlite';
import test from 'node:test';
import worker, { AppStorage, Submission } from './src/index.mjs';

const DAY = 24 * 60 * 60 * 1000;

class Storage {
  data = new Map();
  due = null;
  get(key) { return this.data.get(key); }
  put(key, value) { this.data.set(key, value); }
  getAlarm() { return this.due; }
  setAlarm(time) { this.due = time; }
  deleteAlarm() { this.due = null; }
  deleteAll() { this.data.clear(); }
}

class SQLiteStorage extends Storage {
  constructor() {
    super();
    this.db = new DatabaseSync(':memory:');
    const storage = this;
    this.sql = {
      exec(statement, ...values) {
        const bindings = values.map(value => value instanceof ArrayBuffer ? new Uint8Array(value) : value);
        // Workerd executes statements eagerly, including when no cursor is consumed.
        const rows = storage.db.prepare(statement).all(...bindings);
        return { toArray: () => rows };
      },
      get databaseSize() {
        return storage.databaseSizeOverride ?? (
          storage.db.prepare('PRAGMA page_count').get().page_count * storage.db.prepare('PRAGMA page_size').get().page_size
        );
      }
    };
  }

  transactionSync(run) {
    this.db.exec('BEGIN');
    try {
      const result = run();
      this.db.exec('COMMIT');
      return result;
    } catch (error) {
      this.db.exec('ROLLBACK');
      throw error;
    }
  }

  deleteAll() { this.db.exec('DROP TABLE IF EXISTS apps'); }
}

function makeApp(assets) {
  const app = Buffer.alloc(64 + 2 + assets);
  app.write('FAP1');
  app.writeUInt16LE(2, 4);
  app.writeUInt32LE(2, 8);
  app.writeUInt16LE(assets, 60);
  return app;
}

function setup() {
  const storages = new Map();
  const storage = new SQLiteStorage();
  const pool = new AppStorage({ storage });
  const env = {
    BOT_TOKEN: 'test-bot-access-token-never-use-in-prod',
    SUBMISSION_LIMIT: { limit: async ({ key }) => ({ success: key !== '203.0.113.9' }) },
    APP_STORAGE: { idFromName: id => id, get: id => {
      assert.equal(id, 'community');
      return { fetch: (url, init) => pool.fetch(new Request(url, init)) };
    } },
    SUBMISSIONS: { idFromName: id => id, get: id => {
      if (!storages.has(id)) storages.set(id, new Storage());
      const object = new Submission({ storage: storages.get(id) });
      return { fetch: (url, init) => object.fetch(new Request(url, init)) };
    } }
  };
  const request = (path, init) => worker.fetch(new Request('https://worker.example' + path, init), env);
  const bot = method => ({ method, headers: { Authorization: 'Bearer ' + env.BOT_TOKEN } });
  return { env, storages, storage, pool, request, bot };
}

test('hands the bot the exact file any page uploaded, by its SHA-256', async () => {
  const { storage, request, bot } = setup();
  const app = makeApp(48 * 1024);
  const sha = createHash('sha256').update(app).digest('hex');
  const sent = await request('/apps', { method: 'POST', body: app });
  assert.equal(sent.status, 201);
  assert.equal(sent.headers.get('Access-Control-Allow-Origin'), '*');
  assert.deepEqual(await sent.json(), { id: sha });
  assert.ok(Math.abs(storage.due - Date.now() - 2 * DAY) < 60000);

  assert.equal((await request('/apps/' + sha)).status, 403);
  assert.equal((await request('/apps/' + sha, { headers: { Authorization: 'Bearer x' } })).status, 403);
  assert.equal((await request('/apps/' + '0'.repeat(64), bot('GET'))).status, 404);
  assert.deepEqual(Buffer.from(await (await request('/apps/' + sha, bot('GET'))).arrayBuffer()), app);
  assert.ok(Math.abs(storage.due - Date.now() - 30 * DAY) < 60000);
  // Sent again, it is the same file, kept as long.
  assert.deepEqual(await (await request('/apps', { method: 'POST', body: app })).json(), { id: sha });
  assert.ok(Math.abs(storage.due - Date.now() - 30 * DAY) < 60000);
  assert.equal(storage.db.prepare('SELECT COUNT(*) AS count FROM apps').get().count, 1);

  assert.equal((await request('/apps/' + sha, bot('DELETE'))).status, 200);
  assert.equal((await request('/apps/' + sha, bot('GET'))).status, 404);
  assert.equal(storage.due, null);
});

test('rolls back a file that would put shared storage above 1 GB', async () => {
  const { storage, request, bot } = setup();
  const app = makeApp(200);
  const next = makeApp(300);
  const first = await (await request('/apps', { method: 'POST', body: app })).json();
  const nextId = createHash('sha256').update(next).digest('hex');
  storage.databaseSizeOverride = 1_000_000_001;
  const rejected = await request('/apps', { method: 'POST', body: next });
  assert.equal(rejected.status, 507);
  assert.deepEqual(await rejected.json(), { error: 'storage_full' });
  assert.equal(storage.db.prepare('SELECT COUNT(*) AS count FROM apps').get().count, 1);
  assert.deepEqual(Buffer.from(await (await request('/apps/' + first.id, bot('GET'))).arrayBuffer()), app);
  assert.equal((await request('/apps/' + nextId, bot('GET'))).status, 404);
  await request('/apps/' + first.id, bot('DELETE'));
  storage.databaseSizeOverride = undefined;
  assert.equal((await request('/apps', { method: 'POST', body: next })).status, 201);
});

test('expires the unread file while keeping the file the bot checked', async t => {
  const { pool, storage, request, bot } = setup();
  let now = Date.now();
  t.mock.method(Date, 'now', () => now);
  const unread = await (await request('/apps', { method: 'POST', body: makeApp(80) })).json();
  const read = await (await request('/apps', { method: 'POST', body: makeApp(90) })).json();
  await request('/apps/' + read.id, bot('GET'));
  assert.equal(storage.due, now + 2 * DAY);
  now += 2 * DAY;
  await pool.alarm();
  assert.equal(storage.due, now + 28 * DAY);
  assert.equal((await request('/apps/' + unread.id, bot('GET'))).status, 404);
  assert.equal((await request('/apps/' + read.id, bot('GET'))).status, 200);
  now += 30 * DAY;
  await pool.alarm();
  assert.equal(storage.due, null);
  assert.equal((await request('/apps/' + read.id, bot('GET'))).status, 404);
});

test('still hands the bot an upload stored before the quota was introduced', async () => {
  const { storages, request, bot } = setup();
  const app = makeApp(100);
  const id = createHash('sha256').update(app).digest('hex');
  const legacy = new Storage();
  legacy.put('app', new Uint8Array(app));
  storages.set(id, legacy);
  assert.deepEqual(Buffer.from(await (await request('/apps/' + id, bot('GET'))).arrayBuffer()), app);
  assert.equal((await request('/apps/' + id, bot('DELETE'))).status, 200);
  assert.equal((await request('/apps/' + id, bot('GET'))).status, 404);
});

test('refuses what is not an app, is too large or comes too often', async () => {
  const { env, storages, request, bot } = setup();
  const error = async (init, status, code) => {
    const response = await request('/apps', { method: 'POST', ...init });
    assert.equal(response.status, status);
    assert.deepEqual(await response.json(), { error: code });
  };
  await error({ body: 'hello' }, 400, 'invalid_app');
  await error({}, 400, 'invalid_app');
  await error({ body: makeApp(100).subarray(0, 120) }, 400, 'invalid_app');
  await error({ body: Buffer.alloc(64 + 3840 + 64 * 4096 + 1) }, 413, 'file_too_large');
  await error({ body: makeApp(100), headers: { 'CF-Connecting-IP': '203.0.113.9' } }, 429, 'rate_limited');
  assert.equal(storages.size, 0);
  // Without its secret, the Worker hands nothing out.
  const blank = bot('GET');
  env.BOT_TOKEN = undefined;
  assert.equal((await request('/apps/' + '0'.repeat(64), blank)).status, 403);
});
