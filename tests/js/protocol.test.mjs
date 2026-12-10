import test from 'node:test';
import assert from 'node:assert/strict';
import { load } from './load.mjs';

const { hello, encode, decode } = load('Protocol.js');
const { delay } = load('Backoff.js');

test('Protocol round-trips NDJSON messages and ignores malformed input', () => {
  const wire = encode(hello());
  assert.ok(wire.endsWith('\n'));
  assert.deepEqual(JSON.parse(JSON.stringify(decode(wire))), { t: 'hello', v: 1 });
  assert.equal(decode(''), null);
  assert.equal(decode('{bad'), null);
});

test('Backoff ramps linearly and caps at 3000 ms', () => {
  assert.equal(delay(1), 250);
  assert.equal(delay(4), 1000);
  assert.equal(delay(20), 3000);
});
