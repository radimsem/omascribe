import test from 'node:test';
import assert from 'node:assert/strict';
import { load } from './load.mjs';

const {
  reconcile,
  layoutLeftAligned,
  wordOpacity,
  createStabilizer,
  stabilize,
  tickStabilizer,
} = load('WordStream.js');

test('reconcile preserves bornAt on unchanged words and marks revisions', () => {
  let words = reconcile([], '', 'check flow chart', 1000);
  assert.equal(words.length, 3);
  assert.equal(words[0].bornAt, 1000);
  assert.equal(words[1].committed, false);

  words = reconcile(words, 'check', 'FlowChart', 1300);
  assert.equal(words.length, 2);
  assert.equal(words[0].bornAt, 1000);
  assert.equal(words[0].committed, true);
  assert.equal(words[0].revisedAt, 0);
  assert.equal(words[1].text, 'FlowChart');
  assert.equal(words[1].bornAt, 1000);
  assert.equal(words[1].revisedAt, 1300);
});

test('wordOpacity ramps smoothly over 480 ms and glimmers softly to 62% on revision', () => {
  const w = { bornAt: 1000, revisedAt: 0 };
  assert.equal(wordOpacity(w, 1000, 480, 340), 0);
  assert.ok(Math.abs(wordOpacity(w, 1240, 480, 340) - 0.5) < 1e-6);
  assert.equal(wordOpacity(w, 1500, 480, 340), 1);

  const revised = { bornAt: 1000, revisedAt: 2000 };
  assert.ok(Math.abs(wordOpacity(revised, 2000, 480, 340) - 0.62) < 1e-6);
  assert.equal(wordOpacity(revised, 2400, 480, 340), 1);
});

test('stabilizer keeps earlier partial words frozen while appending new words and refines after 700 ms pause', () => {
  const st = createStabilizer();

  let res = stabilize(st, '', 'the reproduction', 1000, false);
  assert.equal(res.changed, true);
  assert.equal(res.partial, 'the reproduction');

  // ElevenLabs revises "reproduction" -> "refinement" while adding "works well"
  // Earlier displayed words stay frozen while new tail words append snappily (>= 60 ms)!
  res = stabilize(st, '', 'the refinement works well', 1080, false);
  assert.equal(res.changed, true);
  assert.equal(res.partial, 'the reproduction works well');

  // Refinement still held during active speaking (< 700 ms)
  assert.equal(tickStabilizer(st, 1600), null);

  // After a 700 ms pause, the refinement glimmers in cleanly
  const settled = tickStabilizer(st, 1790);
  assert.deepEqual(JSON.parse(JSON.stringify(settled)), {
    committed: '',
    partial: 'the refinement works well',
  });

  // Committed updates always apply immediately
  res = stabilize(st, 'the refinement works well.', '', 1820, false);
  assert.equal(res.changed, true);
  assert.equal(res.committed, 'the refinement works well.');
  assert.equal(res.partial, '');
});

test('stabilizer absorbs pure in-place jitter until 700 ms pause or force flush', () => {
  const st = createStabilizer();
  stabilize(st, '', 'the reproduction', 1000, false);

  let res = stabilize(st, '', 'the repro', 1100, false);
  assert.equal(res.changed, false);
  assert.equal(res.partial, 'the reproduction');

  res = stabilize(st, '', 'the refinement', 1200, false);
  assert.equal(res.changed, false);
  assert.equal(res.partial, 'the reproduction');

  assert.equal(tickStabilizer(st, 1800), null);
  const settled = tickStabilizer(st, 1910);
  assert.deepEqual(JSON.parse(JSON.stringify(settled)), {
    committed: '',
    partial: 'the refinement',
  });

  // Force flush bypasses holds immediately (e.g. pause or hotkey release)
  res = stabilize(st, 'final text', '', 1930, true);
  assert.equal(res.changed, true);
  assert.equal(res.committed, 'final text');
});

test('layoutLeftAligned keeps existing word x positions rock-steady as new words append', () => {
  const w1 = reconcile([], 'one two', '', 1000);
  const w2 = reconcile(w1, 'one two three', '', 1200);
  const out1 = layoutLeftAligned(w1, 140, (t) => t.length * 10, 24, 6);
  const out2 = layoutLeftAligned(w2, 140, (t) => t.length * 10, 24, 6);

  // "one" and "two" never move horizontally when "three" appends
  assert.equal(out1.items[0].wx, 0);
  assert.equal(out2.items[0].wx, 0);
  assert.equal(out1.items[1].wx, 36);
  assert.equal(out2.items[1].wx, 36);
  // "three"(50) + 6 + 66 = 122 <= 140 -> stays on line 0 at x = 72
  assert.equal(out2.items[2].wx, 72);
  assert.equal(out2.items[2].wy, 0);
});
