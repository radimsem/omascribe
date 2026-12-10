import test from 'node:test';
import assert from 'node:assert/strict';
import { load } from './load.mjs';

const { groupBands, smoothGroups, waveOffset, layersFor } = load('RibbonMath.js');

test('groupBands averages 12 bands into low/mid/high and breathes when vad is false', () => {
  const bands = [0.2, 0.2, 0.2, 0.2, 0.5, 0.5, 0.5, 0.5, 0.8, 0.8, 0.8, 0.8];
  const live = groupBands(bands, true, true, 1000);
  assert.ok(Math.abs(live[0] - 0.2) < 1e-6);
  assert.ok(Math.abs(live[1] - 0.5) < 1e-6);
  assert.ok(Math.abs(live[2] - 0.8) < 1e-6);

  const idle = groupBands(bands, false, true, 1000);
  assert.deepEqual(Array.from(idle), [0, 0, 0]);

  const breathing = groupBands([0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0], true, false, 1234);
  assert.ok(breathing[0] > 0.02 && breathing[0] < 0.15);
});

test('smoothGroups uses faster attack (25 ms) than decay (120 ms)', () => {
  const up = smoothGroups([0, 0, 0], [1, 1, 1], 16);
  const down = smoothGroups([1, 1, 1], [0, 0, 0], 16);
  assert.ok(up[0] > (1 - down[0]));
});

test('waveOffset pins both endpoints to zero and layersFor returns 3 harmonics', () => {
  assert.ok(Math.abs(waveOffset(0, 0.8, 34, 2.4, -0.0023, 500)) < 1e-9);
  assert.ok(Math.abs(waveOffset(1, 0.8, 34, 2.4, -0.0023, 500)) < 1e-9);
  const layers = layersFor([0.3, 0.5, 0.4]);
  assert.equal(layers.length, 3);
  assert.ok(Math.abs(layers[2].a - 0.64) < 1e-6);
});
