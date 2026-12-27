'use strict';
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const { createRequire } = require('node:module');
const root = path.resolve(__dirname, '../..');
const projectRequire = createRequire(path.join(root, 'frontend/package.json'));
const { JSDOM, VirtualConsole } = projectRequire('jsdom');
const file = path.join(__dirname, 'supershop-learning-map.html');
const source = fs.readFileSync(file, 'utf8');
const errors = [];
const consoleCapture = new VirtualConsole();
consoleCapture.on('jsdomError', e => errors.push(String(e)));
const dom = new JSDOM(source, {
  url: 'https://learning.invalid/docs/learning-map/supershop-learning-map.html',
  runScripts: 'dangerously',
  pretendToBeVisual: true,
  virtualConsole: consoleCapture,
  beforeParse(window) {
    window.confirm = () => true;
    window.fetch = () => { throw new Error('The map must not issue network requests'); };
    window.HTMLElement.prototype.getBoundingClientRect = function () {
      return { x: 0, y: 0, left: 0, top: 0, right: 1100, bottom: 700, width: 1100, height: 700 };
    };
  },
});
const doc = dom.window.document;
const checks = [];
const check = (name, fn) => { fn(); checks.push(name); };
const click = sel => {
  const element = doc.querySelector(sel);
  assert.ok(element, 'Element exists: ' + sel);
  element.dispatchEvent(new dom.window.MouseEvent('click', { bubbles: true }));
};
check('Loads embedded data and draws overview', () => {
  assert.deepEqual(errors, []);
  assert.equal(doc.querySelector('#node-count').textContent, '64');
  assert.equal(doc.querySelectorAll('.node').length, 9);
  assert.equal(doc.querySelectorAll('#branch-nav button').length, 9);
});
check('Topic focus and source-backed details', () => {
  click('#branch-nav button[data-id="commerce"]');
  click('.node[data-id="buy-now"]');
  assert.match(doc.querySelector('#detail h2').textContent, /Demo 单品购买/);
  assert.match(doc.querySelector('#detail').textContent, /200000/);
  assert.ok(doc.querySelector('#detail a').getAttribute('href').includes('portfolio/buy_now.py#L330'));
});
check('Learning mark and local persistence', () => {
  click('#mark-learned');
  assert.match(doc.querySelector('#progress-text').textContent, /已学会 1 \/ 63/);
  assert.ok(dom.window.localStorage.getItem('supershop-learning-map-20261105-v1').includes('buy-now'));
  click('#mark-learned');
  assert.match(doc.querySelector('#progress-text').textContent, /已学会 0 \/ 63/);
});
check('Search concepts and reveal matching nodes', () => {
  const input = doc.querySelector('#search');
  input.value = 'purchase-outcome';
  input.dispatchEvent(new dom.window.Event('input', { bubbles: true }));
  assert.ok(doc.querySelectorAll('#search-results button').length >= 2);
  click('#search-results button');
  assert.match(doc.querySelector('#detail').textContent, /purchase-outcome/);
});
check('All nodes expand; collapse restores overview', () => {
  click('#overview');
  click('#expand');
  assert.equal(doc.querySelectorAll('.node').length, 64);
  assert.ok(!/NaN|Infinity/.test(doc.querySelector('#viewport').getAttribute('transform')));
  click('#collapse');
  assert.equal(doc.querySelectorAll('.node').length, 9);
});
check('Zoom controls and keyboard activation', () => {
  const before = doc.querySelector('#zoom-label').textContent;
  click('#zoom-in');
  assert.notEqual(doc.querySelector('#zoom-label').textContent, before);
  click('#zoom-out');
  const node = doc.querySelector('.node[data-id="agent"]');
  node.dispatchEvent(new dom.window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
  assert.match(doc.querySelector('#detail h2').textContent, /Agent 执行内核/);
});
check('Reset affects learning marks only', () => {
  click('#mark-learned');
  click('#reset-progress');
  assert.match(doc.querySelector('#progress-text').textContent, /已学会 0 \/ 63/);
});
check('All source and companion links resolve to local files', () => {
  const data = JSON.parse(doc.querySelector('#map-data').textContent);
  function visit(node) {
    for (const ref of node.refs) {
      const sourceFile = path.resolve(root, ref.path);
      assert.ok(fs.statSync(sourceFile).isFile(), ref.path);
      assert.ok(ref.line <= fs.readFileSync(sourceFile, 'utf8').split(/\r?\n/).length, `Source line is no longer valid: ${ref.path}:${ref.line}`);
    }
    node.children.forEach(visit);
  }
  visit(data);
  for (const a of doc.querySelectorAll('.legend a')) {
    assert.ok(fs.statSync(path.resolve(__dirname, a.getAttribute('href'))).isFile());
  }
  const md = fs.readFileSync(path.join(__dirname, 'supershop-study-guide.md'), 'utf8');
  for (const match of md.matchAll(/\]\(<([^>]+)>\)/g)) {
    const link = match[1].split('#')[0];
    assert.ok(fs.statSync(path.resolve(__dirname, link)).isFile(), link);
  }
});
check('No external scripts, styles, images or fetch-based runtime', () => {
  assert.equal(doc.querySelectorAll('script[src],link[rel="stylesheet"],img[src^="http"]').length, 0);
  const script = doc.querySelectorAll('script')[1].textContent;
  assert.ok(!/\bfetch\s*\(|XMLHttpRequest|WebSocket|EventSource/.test(script));
  assert.deepEqual(errors, []);
});
// Exercise the file:// path, where localStorage may be unavailable.
const fileDom = new JSDOM(source, {
  url: 'file:///D:/supershop/docs/learning-map/supershop-learning-map.html',
  runScripts: 'dangerously',
  virtualConsole: consoleCapture,
});
check('Works as local file with blocked browser storage', () => {
  assert.equal(fileDom.window.document.querySelectorAll('.node').length, 9);
  assert.deepEqual(errors, []);
});
const reportFile = path.join(__dirname, 'validation.json');
const report = JSON.parse(fs.readFileSync(reportFile, 'utf8'));
report.dom_validation = { engine: 'jsdom', checks, passed: checks.length, errors };
fs.writeFileSync(reportFile, JSON.stringify(report, null, 2), 'utf8');
console.log(JSON.stringify({ passed: checks.length, checks, errors }, null, 2));
fileDom.window.close();
dom.window.close();
