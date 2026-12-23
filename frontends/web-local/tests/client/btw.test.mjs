import test from 'node:test';
import assert from 'node:assert/strict';
import { ask, close, createSides, createSlot, isSideEvent, localized, receive } from '../../kvist_web/client/features/btw.js';
import { matchCommands, parseCommand, sideQuestion } from '../../kvist_web/client/features/commands.js';

// `/btw` (UI_API.md section 7): a panel beside the conversation, asked at any moment.

const btw = (btw_id, state, text = '') => ({ type: 'btw', btw_id, question: 'q', state, text });
const result = (ok, message, btw_id) => ({ type: 'command_result', name: 'btw', ok, message, effects: btw_id ? { btw_id } : {} });

test('a "/btw" line is told from other lines, on the Russian layout too', () => {
    assert.equal(sideQuestion('/btw how is it going'), 'how is it going');
    assert.equal(sideQuestion('  /иец как дела\nи тесты? '), 'как дела\nи тесты?');
    assert.equal(sideQuestion('/btw'), '');
    for (const line of ['/btwx', 'see /btw', '/model', '/tmp/btw is broken'])
        assert.equal(sideQuestion(line), null, line);
    assert.deepEqual(matchCommands('bt').map(c => c.name), ['btw']);
    assert.equal(parseCommand('/btw').command.name, 'btw');
});

test('the answer grows by its pieces and done replaces it', () => {
    const slot = createSlot();
    ask(slot, 'q');
    assert.equal(slot.panel.status, 'waiting');
    receive(slot, btw('1', 'started'));
    receive(slot, btw('1', 'delta', 'He'));
    receive(slot, btw('1', 'delta', 'llo'));
    assert.deepEqual([slot.panel.text, slot.panel.status], ['Hello', 'streaming']);
    receive(slot, btw('1', 'done', 'Hello.'));
    assert.deepEqual(receive(slot, result(true, 'Hello.', '1')), {});
    assert.deepEqual([slot.panel.text, slot.panel.status], ['Hello.', 'done']);
    assert.equal(close(slot), '', 'a finished answer needs no stop');
});

test('closing stops an unfinished answer, before its start too', () => {
    const slot = createSlot();
    ask(slot, 'q');
    receive(slot, btw('1', 'started'));
    assert.equal(close(slot), '1');
    assert.equal(slot.panel, null);
    ask(slot, 'q2');
    assert.equal(close(slot), '');
    assert.deepEqual(receive(slot, btw('2', 'started')), { stop: '2' });
});

test('a second question replaces the first, whose late lines are ignored', () => {
    const slot = createSlot();
    ask(slot, 'first');
    receive(slot, btw('1', 'started'));
    assert.equal(ask(slot, 'second'), '1');
    receive(slot, btw('1', 'delta', 'old'));
    receive(slot, btw('2', 'started'));
    receive(slot, btw('1', 'stopped'));
    receive(slot, result(false, '', '1'));
    assert.deepEqual([slot.panel.question, slot.panel.text, slot.panel.status], ['second', '', 'waiting']);
    // Replaced before the first had started: the first answer to start is the one nobody wants.
    const quick = createSlot();
    ask(quick, 'first');
    ask(quick, 'second');
    assert.deepEqual(receive(quick, btw('a', 'started')), { stop: 'a' });
    assert.deepEqual(receive(quick, btw('b', 'started')), {});
    assert.equal(quick.panel.id, 'b');
});

test('a failure before any btw event is a notice and leaves no panel', () => {
    const slot = createSlot();
    ask(slot, 'q');
    assert.deepEqual(receive(slot, result(false, 'needs the program / нужна программа')), { notice: 'needs the program / нужна программа' });
    assert.equal(slot.panel, null);
});

test('an answer cut off after its start fails the panel; the end of the process does too', () => {
    const slot = createSlot();
    ask(slot, 'q');
    receive(slot, btw('1', 'started'));
    receive(slot, result(false, 'broke'));
    assert.deepEqual([slot.panel.status, slot.panel.reason], ['failed', 'broke']);
    ask(slot, 'q');
    receive(slot, btw('2', 'started'));
    receive(slot, { type: 'agent.process_exited', code: 1 });
    assert.equal(slot.panel.status, 'failed');
});

test('a question asked in another window opens nothing and is not stopped', () => {
    const slot = createSlot();
    assert.deepEqual(receive(slot, btw('9', 'started')), {});
    assert.deepEqual(receive(slot, result(false, 'nope', '9')), {});
    assert.equal(slot.panel, null);
});

test('an answer stays with the session that asked, whichever is open', async () => {
    const sent = [];
    const sides = createSides((selection, name, args) => { sent.push([selection.session, name, ...args]); return Promise.resolve(); });
    const one = { serverId: 'local', workspace: '/w', session: 'one' }, two = { ...one, session: 'two' };
    const envelope = event => ({ server_id: 'local', workspace: '/w', session: 'one', event });
    await sides.ask(one, 'how');
    sides.receive(envelope(btw('1', 'started')));
    sides.receive(envelope({ type: 'turn_end' }));
    sides.receive(envelope(btw('1', 'delta', 'fine')));
    assert.equal(sides.panel(two), null);
    assert.equal(sides.panel(one).text, 'fine');
    await sides.close(one);
    assert.deepEqual(sent, [['one', 'btw', 'how'], ['one', 'btw_stop', '1']]);
});

test('a question the server refused leaves no panel', async () => {
    const sides = createSides(() => Promise.reject(new Error('no core')));
    const one = { serverId: 'local', workspace: '/w', session: 'one' };
    await assert.rejects(sides.ask(one, 'how'), /no core/);
    assert.equal(sides.panel(one), null);
});

test('only btw events and the btw result are the panel\'s', () => {
    assert.ok(isSideEvent(btw('1', 'started')));
    assert.ok(isSideEvent(result(true, 'x', '1')));
    assert.ok(!isSideEvent({ type: 'command_result', name: 'effort' }));
});

test('a message in two languages is cut to one; a slash of its own cuts nothing', () => {
    assert.equal(localized('No answer. / Нет ответа.', false), 'No answer.');
    assert.equal(localized('No answer. / Нет ответа.', true), 'Нет ответа.');
    assert.equal(localized('HTTP 400: a / b', true), 'HTTP 400: a / b');
});
