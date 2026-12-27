import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { once } from 'node:events';
import test from 'node:test';
import { configFrom, createIntake } from './server.mjs';

const config = configFrom({
  INTAKE_PUBLIC_URL: 'http://127.0.0.1:8787',
  INTAKE_STUDIO_ORIGIN: 'http://127.0.0.1:8000',
  INTAKE_RELEASE_REPO: 'armel/intake',
  INTAKE_RELEASE_TAG: 'incoming',
  INTAKE_GITHUB_CLIENT_ID: 'test-client',
  INTAKE_GITHUB_CLIENT_SECRET: 'test-client-secret',
  INTAKE_GITHUB_RELEASE_TOKEN: 'test-release-token',
  INTAKE_ALLOWED_LOGINS: 'F4XYZ'
});

function fixture() {
  const filename = 'skywatch-1.0.zip';
  const entry = Buffer.from('skywatch-1.0.app');
  const app = Buffer.alloc(64 + 2 + 48 * 1024);
  app.write('FAP1');
  app.writeUInt16LE(2, 4);
  app.writeUInt32LE(2, 8);
  app.writeUInt16LE(48 * 1024, 60);
  const directory = 30 + entry.length + app.length;
  const end = directory + 46 + entry.length;
  const zip = Buffer.alloc(end + 22);
  zip.writeUInt32LE(0x04034b50, 0);
  zip.writeUInt32LE(app.length, 18);
  zip.writeUInt32LE(app.length, 22);
  zip.writeUInt16LE(entry.length, 26);
  entry.copy(zip, 30);
  app.copy(zip, 30 + entry.length);
  zip.writeUInt32LE(0x02014b50, directory);
  zip.writeUInt32LE(app.length, directory + 20);
  zip.writeUInt32LE(app.length, directory + 24);
  zip.writeUInt16LE(entry.length, directory + 28);
  entry.copy(zip, directory + 46);
  zip.writeUInt32LE(0x06054b50, end);
  zip.writeUInt16LE(1, end + 8);
  zip.writeUInt16LE(1, end + 10);
  zip.writeUInt32LE(46 + entry.length, end + 12);
  zip.writeUInt32LE(directory, end + 16);
  const body = '### App name\n\nSky Watch\n\n### App binary\n\nDrop **' + filename + '** here, then click **Create**.\n';
  const fields = new URLSearchParams({ title: '[App] Sky Watch 1.0', body, filename, zip: zip.toString('base64url') });
  return { fields, zip };
}

async function localServer(t, fetcher) {
  const server = createIntake(config, fetcher);
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  t.after(() => new Promise(resolve => server.close(resolve)));
  return 'http://127.0.0.1:' + server.address().port;
}

function post(base, fields, origin = config.studioOrigin) {
  return fetch(base + '/submit', { method: 'POST', headers: { Origin: origin }, body: fields, redirect: 'manual' });
}

test('uploads the app after GitHub sign-in and opens the issue with the release URL', async t => {
  const { fields, zip } = fixture();
  const calls = [];
  let challenge = '';
  let download = '';
  const base = await localServer(t, async (href, request) => {
    const url = new URL(href);
    calls.push(url.hostname + url.pathname);
    if (url.pathname === '/login/oauth/access_token') {
      assert.equal(request.body.get('code'), 'test-code');
      assert.equal(request.body.get('redirect_uri'), config.callback);
      assert.equal(createHash('sha256').update(request.body.get('code_verifier')).digest('base64url'), challenge);
      return Response.json({ access_token: 'test-user-token' });
    }
    if (url.pathname === '/user') {
      assert.equal(request.headers.Authorization, 'Bearer test-user-token');
      return Response.json({ login: 'F4XYZ' });
    }
    assert.equal(request.headers.Authorization, 'Bearer test-release-token');
    if (url.pathname.endsWith('/tags/incoming')) return Response.json({ id: 12, draft: false });
    assert.equal(url.hostname, 'uploads.github.com');
    assert.equal(url.pathname, '/repos/armel/intake/releases/12/assets');
    assert.equal(request.headers['Content-Type'], 'application/zip');
    assert.deepEqual(request.body, zip);
    const name = url.searchParams.get('name');
    assert.match(name, /^uvstudio-f4xyz--[A-Za-z0-9_-]{24}--skywatch-1\.0\.zip$/);
    download = 'https://github.com/armel/intake/releases/download/incoming/' + name;
    return Response.json({ browser_download_url: download, size: zip.length });
  });
  const start = await post(base, fields);
  assert.equal(start.status, 303);
  const auth = new URL(start.headers.get('Location'));
  assert.equal(auth.origin, 'https://github.com');
  assert.equal(auth.pathname, '/login/oauth/authorize');
  assert.equal(auth.searchParams.get('code_challenge_method'), 'S256');
  challenge = auth.searchParams.get('code_challenge');
  assert.deepEqual(calls, []);
  const state = auth.searchParams.get('state');
  const callback = base + '/oauth/callback?' + new URLSearchParams({ state, code: 'test-code' });
  const outsideBrowser = await fetch(callback, { redirect: 'manual' });
  assert.equal(outsideBrowser.status, 403);
  const cookie = start.headers.get('Set-Cookie').split(';')[0];
  const result = await fetch(callback, { headers: { Cookie: cookie }, redirect: 'manual' });
  assert.equal(result.status, 303);
  const issue = new URL(result.headers.get('Location'));
  assert.equal(issue.origin + issue.pathname, 'https://github.com/armel/fusion-community/issues/new');
  assert.equal(issue.searchParams.get('title'), fields.get('title'));
  assert.match(issue.searchParams.get('body'), /### App binary\n\n\[skywatch-1\.0\.zip\]\(https:\/\/github\.com/);
  assert.ok(issue.searchParams.get('body').includes(download));
  assert.equal(result.headers.get('Set-Cookie').includes('Max-Age=0'), true);
  const replay = await fetch(callback, { headers: { Cookie: cookie }, redirect: 'manual' });
  assert.equal(replay.status, 403);
  assert.equal(calls.length, 4);
});

test('rejects a foreign origin, a disguised archive and an oversized request', async t => {
  const base = await localServer(t, () => { throw new Error('unexpected GitHub request'); });
  const { fields, zip } = fixture();
  assert.equal((await post(base, fields, 'https://unrelated.example')).status, 403);
  zip.writeUInt16LE(8, 8);
  fields.set('zip', zip.toString('base64url'));
  assert.equal((await post(base, fields)).status, 400);
  fields.set('zip', 'A'.repeat(400000));
  assert.equal((await post(base, fields)).status, 413);
});
