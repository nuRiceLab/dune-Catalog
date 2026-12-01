const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');
const ts = require('typescript');

const source = fs.readFileSync(path.join(__dirname, '../src/lib/rucio.ts'), 'utf8');
const compiled = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText;

function loginFixture({ blocked = false, closed = false, statuses = ['complete'],
  startError, pollError } = {}) {
  const events = [];
  const waits = [];
  let now = 0;
  let pollCount = 0;
  let closeCount = 0;
  const popup = {
    closed,
    location: { href: 'about:blank' },
    close() { closeCount++; },
  };
  const apiClient = {
    async post(url, body) {
      if (url.endsWith('/start')) {
        events.push('start');
        if (startError) throw startError;
        return { data: { login_id: 'test-login', auth_url: 'https://fnal.example.invalid/login', poll_interval: 5 } };
      }
      assert.equal(url, '/rucio/login/poll');
      assert.equal(body.login_id, 'test-login');
      if (pollError) throw pollError;
      const status = statuses[Math.min(pollCount++, statuses.length - 1)];
      return { data: { status, poll_interval: 10 } };
    },
  };
  const exports = {};
  vm.runInNewContext(compiled, {
    exports,
    require(name) { return name === '@/lib/apiClient' ? { apiClient } : require(name); },
    window: { open() { events.push('open'); return blocked ? null : popup; } },
    Date: { now: () => now },
    setTimeout(callback, delay) { waits.push(delay); now += delay; callback(); },
  });
  return { connect: exports.connectToFnal, popup, events, waits,
    pollCount: () => pollCount, closeCount: () => closeCount };
}

test('opens the login popup before making an asynchronous API request', async () => {
  const fixture = loginFixture();
  const connecting = fixture.connect();
  assert.deepEqual(fixture.events, ['open', 'start']);
  await connecting;
  assert.equal(fixture.popup.location.href, 'https://fnal.example.invalid/login');
  assert.equal(fixture.closeCount(), 1);
});

test('a blocked popup does not start a backend login', async () => {
  const fixture = loginFixture({ blocked: true });
  await assert.rejects(fixture.connect(), /Popup blocked/);
  assert.deepEqual(fixture.events, ['open']);
});

test('continues polling after popup closure until the backend confirms completion', async () => {
  const fixture = loginFixture({ closed: true, statuses: ['pending', 'complete'] });
  await fixture.connect();
  assert.equal(fixture.pollCount(), 2);
  assert.deepEqual(fixture.waits, [5000, 10000]);
});

test('an abandoned login times out and closes its popup', async () => {
  const fixture = loginFixture({ closed: true, statuses: ['pending'] });
  await assert.rejects(fixture.connect(), /Timed out waiting for FNAL login/);
  assert.ok(fixture.pollCount() > 0);
  assert.equal(fixture.closeCount(), 1);
});

for (const stage of ['start', 'poll']) {
  test(`closes the popup when the ${stage} request fails`, async () => {
    const error = new Error(`${stage} failed`);
    const fixture = loginFixture({ [`${stage}Error`]: error });
    await assert.rejects(fixture.connect(), error);
    assert.equal(fixture.closeCount(), 1);
  });
}
