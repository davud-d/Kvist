import test from 'node:test';
import assert from 'node:assert/strict';
import { register } from 'node:module';

// The page's modules name each other as the server serves them: /assets/ is the client folder.
const client = new URL('../../kvist_web/client/', import.meta.url).href;
register(`data:text/javascript,${encodeURIComponent(`export const resolve = (name, context, next) =>
    next(name.startsWith('/assets/') ? ${JSON.stringify(client)} + name.slice(8) : name, context);`)}`);

class Node {
    constructor(tag) { Object.assign(this, { tag, className: '', textContent: '', children: [], attributes: {} }); }
    append(...nodes) { for (const node of nodes) { node.parent = this; this.children.push(node); } }
    replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
    remove() { this.parent.children.splice(this.parent.children.indexOf(this), 1); }
    setAttribute(name, value) { this.attributes[name] = value; }
    addEventListener() {}
    all(cls) { return [...(this.className.split(' ').includes(cls) ? [this] : []), ...this.children.flatMap(child => child.all(cls))]; }
}
Object.defineProperty(globalThis, 'navigator', { value: { language: 'en' }, configurable: true });
globalThis.matchMedia = () => ({ matches: true, addEventListener() {} });
globalThis.document = { createElement: tag => new Node(tag), querySelector: () => null, documentElement: new Node('html'), addEventListener() {} };

const { renderPending } = await import('../../kvist_web/client/features/pending.js');
const { renderRequest } = await import('../../kvist_web/client/mobile/request.js');

const rows = Array.from({ length: 100 }, (_, i) => `row ${i}`);
const subject = { kind: 'overwrite', path: 'x', diff: ['--- a/x', '+++ b/x', '@@ -0,0 +1,100 @@', ...rows.map(row => `+${row}`)].join('\n') };

test('the page shows a long change from its start, and one press shows all of it', () => {
    const panel = new Node('div');
    renderPending(panel, { kind: 'confirm', request_id: 'r', title: 'File overwrite', body: '', subject }, () => {});
    const shown = () => panel.all('add').map(cell => cell.children[1].textContent);
    assert.deepEqual(shown(), rows.slice(0, 30));
    const [more] = panel.all('diff-more');
    assert.deepEqual([more.tag, more.textContent], ['button', 'Show 70 more lines']);
    more.onclick();
    assert.deepEqual(shown(), rows);
    assert.equal(panel.all('diff-more').length, 0);
});

test('so does the phone', () => {
    const sheet = new Node('div');
    renderRequest(sheet, { inputKind: 'confirm', requestId: 'r', title: 'File overwrite', body: '', subject }, () => {});
    const shown = () => sheet.all('add').map(row => row.textContent.slice(2));
    assert.deepEqual(shown(), rows.slice(0, 40));
    const [more] = sheet.all('diff-more');
    assert.deepEqual([more.tag, more.textContent], ['button', 'Show 60 more lines']);
    more.onclick();
    assert.deepEqual(shown(), rows);
    assert.equal(sheet.all('diff-more').length, 0);
});
