import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
const require = createRequire(import.meta.url);
const { translateWarnings, resultReason } = require('../web/app.js');

test('missing and ambiguous source warnings keep their meaning in Vietnamese', () => {
  const warnings = translateWarnings(['Missing: end','Conflicting/ambiguous: location', 'Ambiguous or incomplete time: Thời gian: ngày mai', 'Rules fallback: offline', 'Local AI semantic suggestions require human review; times remain deterministic']);
  assert.equal(warnings.length, 3);
  assert.match(warnings[0], /ngày giờ kết thúc/);
  assert.match(warnings[1], /địa điểm/);
  assert.match(warnings[2], /Thời gian: ngày mai/);
});

test('availability explanations distinguish missing data from confirmed no-overlap', () => {
  assert.match(resultReason({status:'clear'}), /đã nhập và xác nhận/);
  assert.match(resultReason({status:'insufficient'}), /đối chiếu giờ hoạt động và thêm các khoảng bận/);
  assert.match(resultReason({status:'conflict',conflicts:[{}]}), /1 khoảng bận/);
});
