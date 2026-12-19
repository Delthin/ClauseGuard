const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');

const source = fs.readFileSync(path.join(__dirname, '../src/clauseguard/web/app.js'), 'utf8');
const start = source.indexOf('  function gateInfo() {');
const end = source.indexOf('  function reviewChip(', start);
assert.ok(start >= 0 && end > start);
const gate = source.slice(start, end);
function inspectGate(after, running = true) {
  return vm.runInNewContext(gate + ';gateInfo()', {
    report: () => ({independent: {before: {status:'failed',checks_passed:4,checks_total:6}, after}}),
    busy: () => running,
  });
}

test('project controls stay inert until latest-run restoration settles', async () => {
  const html = fs.readFileSync(path.join(__dirname, '../src/clauseguard/web/index.html'), 'utf8');
  assert.match(html, /id="app" inert aria-busy="true"/);
  const begin = source.indexOf('  function boot() {');
  const finish = source.indexOf('\n  boot();', begin);
  let release;
  const latest = new Promise(resolve => { release = resolve; });
  const app = {inert:true, setAttribute(name, value) { this[name] = value; }};
  const status = {};
  vm.runInNewContext(source.slice(begin, finish) + ';boot()', {
    $: id => id === '#app' ? app : id === '#srStatus' ? status : {},
    renderIdentity() {}, renderFlowNav() {}, renderStage() {}, renderAll() {},
    window:{}, state:{run:null}, report:() => null,
    loadConfig:async () => {}, loadLatest:() => latest,
  });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(app.inert, true);
  release();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(app.inert, false);
  assert.equal(app['aria-busy'], 'false');
});

test('a retained finding does not borrow a related file patch as its repair', () => {
  const begin = source.indexOf('  function findingEvidenceModel(f) {');
  const end = source.indexOf('  function findingEvidenceTrail(', begin);
  for (const applied of [false, true]) {
    const result = vm.runInNewContext(source.slice(begin, end) + ';findingEvidenceModel(f)', {
      f:{remediation:{disposition:{status:applied?'addressed':'needs_decision'},applied,patch:'actual file diff',changed_files:['shared.py']}},
    });
    assert.equal(result.find(node => node.tab === 'patch').available, applied);
  }
});

test('pending acceptance never appears as an executed zero score', () => {
  for (const after of [null, {status:'not_run',checks_passed:0,checks_total:0}]) {
    const state = inspectGate(after);
    assert.equal(state.sb, '4/6');
    assert.equal(state.sa, null);
    assert.equal(state.waiting, true);
    assert.equal(state.notRun, true);
    assert.equal(state.pass, false);
  }
  const done = inspectGate({status:'passed',checks_passed:6,checks_total:6,command:{returncode:0}}, false);
  assert.equal(done.sa, '6/6');
  assert.equal(done.pass, true);
  assert.equal(done.waiting, false);
});
