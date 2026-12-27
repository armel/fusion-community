import assert from 'node:assert/strict';
import { createHash, generateKeyPairSync } from 'node:crypto';
import test from 'node:test';
import worker, { Submission } from './src/index.mjs';

class Storage {
  data = new Map();
  get(key) {
    return Array.isArray(key)
      ? new Map(key.filter(k => this.data.has(k)).map(k => [k, this.data.get(k)]))
      : this.data.get(key);
  }
  put(key, value) {
    if (typeof key === 'string') this.data.set(key, value);
    else for (const [k, item] of Object.entries(key)) this.data.set(k, item);
  }
  transaction(run) { return run(this); }
  setAlarm(time) { this.alarm = time; }
  deleteAlarm() { this.alarm = null; }
  deleteAll() { this.data.clear(); }
}

test('external author signs in, sends a large app once, and the bot can read and purge it', async t => {
  const id = '12345678-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
  const storage = new Storage();
  const object = new Submission({ storage });
  const env = {
    STUDIO_URL: 'https://armel.github.io/uvstudio/index.html',
    PUBLIC_ORIGIN: 'https://uvstudio-community.example.workers.dev',
    GITHUB_REPOSITORY: 'armel/fusion-community',
    GITHUB_CLIENT_ID: 'test-client-id', GITHUB_CLIENT_SECRET: 'test-oauth-secret', GITHUB_APP_ID: '19',
    GITHUB_PRIVATE_KEY: generateKeyPairSync('rsa', { modulusLength: 2048 }).privateKey.export({ type: 'pkcs1', format: 'pem' }),
    GITHUB_INSTALLATION_ID: '10',
    SESSION_SECRET: 'test-session-signing-key-never-use-in-prod',
    BOT_TOKEN: 'test-bot-access-token-never-use-in-prod',
    SUBMISSION_LIMIT: { limit: async ({ key }) => ({ success: key === 'external-author' }) },
    SUBMISSIONS: { idFromName: value => value, get: name => {
      assert.equal(name, id);
      return { fetch: (url, init) => object.fetch(new Request(url, init)) };
    } }
  };
  const app = Buffer.alloc(64 + 2 + 48 * 1024);
  app.write('FAP1');
  app.writeUInt16LE(2, 4);
  app.writeUInt32LE(2, 8);
  app.write('Sky Watch', 20);
  app.write('1.0', 36);
  app.writeUInt16LE(48 * 1024, 60);
  let publishedIssues = 0;
  let challenge = '';
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    const target = new URL(url);
    switch (target.pathname) {
      case '/login/oauth/access_token':
        assert.equal(options.headers['Content-Type'], 'application/x-www-form-urlencoded');
        assert.equal(new URLSearchParams(options.body).get('code'), 'author-code');
        assert.equal(createHash('sha256').update(new URLSearchParams(options.body).get('code_verifier')).digest('base64url'), challenge);
        return Response.json({ access_token: 'author-token' });
      case '/user':
        assert.equal(options.headers.Authorization, 'Bearer author-token');
        return Response.json({ login: 'External-Author' });
      case '/app/installations/10/access_tokens':
        assert.match(options.headers.Authorization, /^Bearer [A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$/);
        assert.equal(JSON.parse(Buffer.from(options.headers.Authorization.split('.')[1], 'base64url')).iss, env.GITHUB_APP_ID);
        assert.deepEqual(JSON.parse(options.body), { repositories: ['fusion-community'], permissions: { issues: 'write' } });
        return Response.json({ token: 'installation-token' });
      case '/repos/armel/fusion-community/issues': {
        assert.equal(options.headers.Authorization, 'Bearer installation-token');
        const issue = JSON.parse(options.body);
        assert.equal(issue.title, '[App] Sky Watch 1.0');
        assert.ok(issue.body.includes('uvstudio-worker:1:' + id));
        assert.ok(issue.body.includes('@External-Author'));
        assert.equal(issue.body.includes(app.toString('base64url')), false);
        publishedIssues++;
        return Response.json({ number: 42 });
      }
      default: assert.fail('Unexpected GitHub endpoint: ' + target.pathname);
    }
  });
  const request = (path, init) => worker.fetch(new Request(env.PUBLIC_ORIGIN + path, init), env);
  const login = await request('/login?popup=1&draft=' + id);
  const auth = new URL(login.headers.get('Location'));
  challenge = auth.searchParams.get('code_challenge');
  const callback = '/oauth/callback?' + new URLSearchParams({ state: auth.searchParams.get('state'), code: 'author-code' });
  assert.equal((await request(callback)).status, 403);
  const signedIn = await request(callback, { headers: { Cookie: login.headers.get('Set-Cookie').split(';')[0] } });
  const studio = new URL(signedIn.headers.get('Location'));
  const fragment = new URLSearchParams(studio.hash.slice(1));
  assert.equal(fragment.get('community_draft'), id);
  assert.equal(fragment.get('community_popup'), '1');
  const session = fragment.get('community_session');
  assert.ok(session);
  const payload = JSON.stringify({ id, binary: app.toString('base64url'), screen: 'uvstudio-screen:1:AAAA',
    fields: { author: 'External Author', category: 'Tools', description: 'Watch satellite passes.', firmware: '', source: '' },
    consent: true });
  const options = { method: 'POST', headers: { Origin: studio.origin, Authorization: 'Bearer ' + session,
    'Content-Type': 'application/json' }, body: payload };
  assert.equal((await request('/submissions', { ...options, headers: { ...options.headers, Origin: 'https://other.example' } })).status, 403);
  const submission = await request('/submissions', options);
  assert.equal(submission.status, 201);
  assert.equal(submission.headers.get('Access-Control-Allow-Origin'), studio.origin);
  assert.deepEqual(await submission.json(), { issue: 'https://github.com/armel/fusion-community/issues/42' });
  assert.equal((await request('/submissions', options)).status, 200);
  assert.equal(publishedIssues, 1);
  assert.equal((await request('/internal/submissions/' + id + '/42')).status, 403);
  const bot = { headers: { Authorization: 'Bearer ' + env.BOT_TOKEN } };
  assert.equal((await request('/internal/submissions/' + id + '/43', bot)).status, 404);
  const approved = await request('/internal/submissions/' + id + '/42', bot);
  assert.equal(approved.headers.get('X-Community-Owner'), 'External-Author');
  assert.equal(approved.headers.get('X-Community-SHA256'), createHash('sha256').update(app).digest('hex'));
  assert.deepEqual(Buffer.from(await approved.arrayBuffer()), app);
  assert.ok(storage.alarm > Date.now());
  assert.equal((await request('/internal/submissions/' + id + '/42', { ...bot, method: 'DELETE' })).status, 200);
  assert.equal((await request('/internal/submissions/' + id + '/42', bot)).status, 404);
  assert.equal(storage.alarm, null);
});
