import assert from 'node:assert/strict';
import { test } from 'node:test';

import { optionsNote, requestOptionsText } from '../../static/js/craft-options.js';

test('the note says what is on, and nothing when nothing is', () => {
  assert.equal(optionsNote(true, { ignore_missing: false, lite: false }), '');
  assert.match(optionsNote(true, { ignore_missing: true, lite: false }), /^Starts even if.*network\.$/);
  assert.match(optionsNote(true, { ignore_missing: false, lite: true }), /^Plans much faster/);
  assert.match(optionsNote(true, { ignore_missing: true, lite: true }), /^Starts even if.*Plans much faster/);
});

test('without support it says what is needed, a script that never said included', () => {
  const off = { ignore_missing: false, lite: false };
  assert.match(optionsNote(false, off), /GTNH 2\.9\.3/);
  assert.doesNotMatch(optionsNote(false, off), /craft_monitor/);
  assert.match(optionsNote(null, off), /craft_monitor\.lua/);
});

test('a request card names the options asked for', () => {
  assert.equal(requestOptionsText({}), '');
  assert.equal(requestOptionsText({ ignore_missing: true, lite: false }), 'ignoring missing');
  assert.equal(requestOptionsText({ ignore_missing: true, lite: true }), 'ignoring missing · lite');
});
