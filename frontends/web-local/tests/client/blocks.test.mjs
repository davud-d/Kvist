import test from 'node:test';
import assert from 'node:assert/strict';
import { initialState, reduce, reducesLive } from '../../kvist_web/client/features/blocks.js';

// Fixtures follow the to_dict() output of kernel/protocol/frontend_protocol.py (class line in each comment).
const env = (event, seq, ts) => ({ ...(seq != null && { seq }), ...(ts != null && { ts }), event });
const fold = (envelopes, state = initialState()) => envelopes.reduce(reduce, state);
const seqd = events => events.map((event, i) => env(event, i + 1, 1000 + i));
const kinds = state => state.blocks.map(b => b.kind);

function deepFreeze(value) {
    if (value && typeof value === 'object' && !Object.isFrozen(value)) {
        Object.freeze(value);
        Object.values(value).forEach(deepFreeze);
    }
    return value;
}

// session_events.py:315 (user record)
const user = text => ({ type: 'user', text });
// frontend_protocol.py:209 StreamStartEvent, :218 StreamChunkEvent, :237 StreamCommitEvent
const streamStart = id => ({ type: 'stream_start', stream_id: id });
const streamChunk = (id, text, append) => ({ type: 'stream_chunk', stream_id: id, text, ...(append !== undefined && { append }) });
const streamCommit = (id, text) => ({ type: 'stream_commit', stream_id: id, text });
// frontend_protocol.py:247 ReasoningStartEvent, :259 ReasoningChunkEvent, :277 ReasoningCommitEvent
const reasoningStart = id => ({ type: 'reasoning_start', stream_id: id });
const reasoningChunk = (id, text, append) => ({ type: 'reasoning_chunk', stream_id: id, text, ...(append !== undefined && { append }) });
const reasoningCommit = (id, seconds) => ({ type: 'reasoning_commit', stream_id: id, duration_seconds: seconds });
// frontend_protocol.py:121 StepEvent
// What the core's tool view makes of a few actions (docs/TOOL_VIEW.md); `input` is the call's data.
const NAMES = { read: 'Read file', terminal: 'Terminal', list: 'List folder', git: 'Git status' };
const KIND = { read_file: 'read', run_shell: 'terminal', list_dir: 'list', git_status: 'git' };
const toolOf = (type, args = {}) => {
    const kind = KIND[type], input = { ...args, ...(Array.isArray(args.command) && { command: args.command.join(' ') }) };
    return { kind, name: { en: NAMES[kind], ru: NAMES[kind] }, target: input.path || input.command || '', input };
};
const step = (n, call_id, type, args = {}, batch_id = '') => ({
    type: 'step', step: n, plan_step: 'inspect', thought: '', user_message: '', tool: toolOf(type, args),
    reasoning_seconds: 0, call_id, batch_id,
});
// frontend_protocol.py:338 ActionResultEvent
const result = (n, call_id, type, extra = {}) => ({
    type: 'action_result', step: n, tool: { kind: KIND[type], name: { en: NAMES[KIND[type]], ru: NAMES[KIND[type]] } }, ok: true, summary: 'done', output: '', exit_code: null,
    path: null, first_line: null, call_id, batch_id: '', ...extra,
});
// frontend_protocol.py:378 ActionOutputEvent
const output = (n, call_id, text) => ({ type: 'action_output', step: n, output: text, call_id });
// frontend_protocol.py:489 InputRequestEvent
const input = (request_id, kind = 'confirm', extra = {}) => ({
    type: 'input_request', request_id, kind, title: 'Run?', body: '', options: null, current_value: '', help_text: '', ...extra,
});
// frontend_protocol.py:200 MessageEvent, :174 FinalEvent, :154 PlanEvent
const message = markdown => ({ type: 'message', markdown });
const final = text => ({ type: 'final', message: text, user_messages: [], outcome: 'done' });

// One of each shape, in journal order, used by the cut and freeze tests.
const SCENARIOS = {
    stream: [user('hi'), reasoningStart('a'), reasoningChunk('a', 'think'), reasoningCommit('a', 3.5),
        streamStart('a'), streamCommit('a', 'Hello'), { type: 'turn_end' }],
    tools: [user('go'), step(1, 'c1', 'read_file', { path: 'a.py' }, 'b1'), step(2, 'c2', 'run_shell', { command: ['ls'] }, 'b1'),
        result(1, 'c1', 'read_file', { output: 'x', batch_id: 'b1' }), result(2, 'c2', 'run_shell', { exit_code: 1, ok: false, batch_id: 'b1' }),
        message('mid'), step(3, 'c3', 'git_status'), result(3, 'c3', 'git_status'), final('end')],
    input: [user('go'), input('r1', 'secret', { current_value: 'hunter2' }), input('r1'),
        { type: 'turn_end', stopped_by_user: true }],
    mixed: [user('x'), { type: 'usage', input_tokens: 5, output_tokens: 2, model: 'm', kind: 'step', step: 1, context_tokens: 10, context_limit: 100 },
        { type: 'error', message: 'boom' }, { type: 'sandbox_notice', note: 'weak' }, { type: 'journal_notice', omitted_turns: 2 },
        { type: 'route', role: 'coder', source: 'llm' }, { type: 'plan', markdown: 'p' }, { type: 'session_title', session: 's', title: 'T' }],
};

test('stream deltas append, snapshots replace, commit is final', () => {
    let s = fold([env(streamStart('a')), env(streamChunk('a', 'Hel', true)), env(streamChunk('a', 'lo', true))]);
    assert.equal(s.blocks[0].text, 'Hello');
    assert.equal(s.blocks[0].streaming, true);
    s = fold([env(streamChunk('a', 'Hello world', false))], s);
    assert.equal(s.blocks[0].text, 'Hello world');
    s = fold([env(streamChunk('a', 'Snapshot'))], s); // append absent: older cores
    assert.equal(s.blocks[0].text, 'Snapshot');
    s = fold([env(streamCommit('a', 'Final text'))], s);
    assert.deepEqual([s.blocks[0].text, s.blocks[0].streaming], ['Final text', false]);
});

test('stream_start is idempotent by stream_id; chunks for unknown streams are ignored; commit alone makes a block', () => {
    let s = fold([env(streamStart('a')), env(streamStart('a')), env(streamChunk('zz', 'lost', true))]);
    assert.equal(s.blocks.length, 1);
    s = fold([env(streamCommit('b', 'whole'))], s);
    assert.deepEqual(s.blocks.map(b => b.text), ['', 'whole']);
});

test('durable stream_start moves the live row into journal order', () => {
    let s = fold([env(streamStart('a')), env(streamChunk('a', 'x', true))]);
    s = fold([env(user('later'), 1), env(streamStart('a'), 2)], s);
    assert.deepEqual(s.blocks.map(b => b.kind), ['user', 'text']);
    assert.equal(s.blocks[1].text, 'x');
});

test('reasoning: deltas, snapshot, seconds from duration_seconds, start time from ts', () => {
    let s = fold([env(reasoningStart('a'), null, 500.5), env(reasoningChunk('a', 'a', true)), env(reasoningChunk('a', 'b', true))]);
    const r = () => s.blocks[0];
    assert.deepEqual([r().kind, r().text, r().streaming, r().seconds, r().startedAt], ['reasoning', 'ab', true, null, 500.5]);
    s = fold([env(reasoningChunk('a', 'whole', false))], s);
    assert.equal(r().text, 'whole');
    s = fold([env(reasoningChunk('a', 'snap'))], s); // journal form: no append field
    assert.equal(r().text, 'snap');
    s = fold([env(reasoningCommit('a', 3.5))], s);
    assert.deepEqual([r().streaming, r().seconds, r().startedAt], [false, 3.5, 500.5]);
    // the reasoning block and the answer share a stream_id without colliding
    s = fold([env(streamStart('a'))], s);
    assert.deepEqual(kinds(s), ['reasoning', 'text']);
});

test('reasoning journal triple (start, snapshot, commit) builds one finished block', () => {
    const s = fold(seqd([reasoningStart('a'), reasoningChunk('a', 'why'), reasoningCommit('a', 2)]));
    assert.equal(s.blocks.length, 1);
    assert.deepEqual([s.blocks[0].text, s.blocks[0].seconds, s.blocks[0].streaming], ['why', 2, false]);
});

test('tool: step opens, result completes, output snapshots replace, linked by call_id', () => {
    let s = fold([env(step(1, 'c1', 'run_shell', { command: ['ls'] }))]);
    const call = () => s.blocks[0].calls[0];
    assert.deepEqual([s.blocks.length, call().status, call().tool.input], [1, 'running', { command: 'ls' }]);
    s = fold([env(output(1, 'c1', 'a')), env(output(1, 'c1', 'a\nb'))], s);
    assert.equal(call().output, 'a\nb');
    s = fold([env(result(1, 'c1', 'run_shell', { output: 'a\nb\nc', exit_code: 0 }))], s);
    assert.deepEqual([s.blocks.length, call().status, call().output, call().exitCode], [1, 'ok', 'a\nb\nc', 0]);
    s = fold([env(output(1, 'c1', 'late'))], s); // a finished call keeps its final output
    assert.equal(call().output, 'a\nb\nc');
});

test('tool: failure by ok=false or non-zero exit; result alone opens a call; step key without call_id', () => {
    let s = fold([env(result(1, 'c1', 'run_shell', { ok: true, exit_code: 2 }))]);
    assert.equal(s.blocks[0].calls[0].status, 'failed');
    s = fold([env(result(2, 'c2', 'read_file', { ok: false }))], s);
    assert.equal(s.blocks[1].calls[0].status, 'failed');
    s = fold([env(step(3, '', 'list_dir')), env(result(3, '', 'list_dir', { output: 'f' }))], s);
    assert.deepEqual([s.blocks.length, s.blocks[2].calls[0].key, s.blocks[2].calls[0].output], [3, 'step:3', 'f']);
    s = fold([env(output(9, 'ghost', 'x'))], s);
    assert.equal(s.blocks.length, 3);
});

test('a step without tool is the model\'s words only: no row', () => {
    const words = { type: 'step', step: 1, plan_step: 'inspect', thought: '', user_message: 'All done.', call_id: 'c1', batch_id: '' };
    assert.equal(fold([env(words)]).blocks.length, 0);
});

test('a skill call keeps its skill, name and target for the row', () => {
    const tool = { kind: 'skill', name: { en: 'Open page', ru: 'Открытие страницы' }, skill: { en: 'Browser', ru: 'Браузер' }, target: 'https://a.b', input: {} };
    const s = fold([env({ ...step(1, 'c1', 'read_file'), tool })]);
    assert.deepEqual(s.blocks[0].calls[0].tool, tool);
});

test('batch_id groups calls into one block; other batches and unbatched calls stay apart', () => {
    const s = fold([env(step(1, 'c1', 'read_file', {}, 'b1')), env(step(2, 'c2', 'read_file', {}, 'b1')),
        env(step(3, 'c3', 'run_shell', {}, 'b2')), env(step(4, 'c4', 'run_shell')),
        env(result(2, 'c2', 'read_file', { batch_id: 'b1', output: 'two' }))]);
    assert.deepEqual(s.blocks.map(b => b.calls.map(c => c.key)), [['c1', 'c2'], ['c3'], ['c4']]);
    assert.equal(s.blocks[0].calls[1].output, 'two');
    assert.equal(s.blocks[0].batchId, 'b1');
});

test('a new user turn restarts call keys', () => {
    const s = fold([env(step(1, '', 'list_dir')), env(user('again')), env(step(1, '', 'list_dir'))]);
    assert.deepEqual(kinds(s), ['tool', 'user', 'tool']);
});

test('input_request opens a block; client.input_answered folds it; duplicates and secrets', () => {
    let s = fold([env(input('r1', 'secret', { current_value: 'hunter2' })), env(input('r1', 'secret'))]);
    assert.equal(s.blocks.length, 1);
    assert.deepEqual([s.blocks[0].kind, s.blocks[0].inputKind, s.blocks[0].currentValue, s.blocks[0].answered], ['input', 'secret', '', null]);
    s = fold([env({ type: 'client.input_answered', request_id: 'r1', summary: 'Allowed' })], s);
    assert.deepEqual(s.blocks[0].answered, { summary: 'Allowed' });
    s = fold([env({ type: 'client.input_answered', request_id: 'nope', summary: 'x' })], s);
    assert.equal(s.blocks.length, 1);
});

test('turn_end and command_result close inputs that never got an answer', () => {
    let s = fold([env(input('r1')), env({ type: 'turn_end', stopped_by_user: true })]);
    assert.deepEqual(s.blocks[0].answered, { summary: '', closed: true });
    assert.deepEqual(s.meta.turn_end, { stopped_by_user: true });
    s = fold([env(input('r2')), env({ type: 'command_result', name: 'effort', ok: true, message: 'ok', effects: {} })], s);
    assert.equal(s.blocks[1].answered.closed, true);
});

test('client.inputs_closed closes unanswered inputs only and touches nothing else', () => {
    let s = fold([env(input('r1')), env(input('r2')), env({ type: 'client.input_answered', request_id: 'r1', summary: 'Allowed' })]);
    const before = s.meta;
    s = fold([env({ type: 'client.inputs_closed' })], s);
    assert.deepEqual(s.blocks.map(b => b.answered), [{ summary: 'Allowed' }, { summary: '', closed: true }]);
    assert.equal(s.meta, before);
    assert.equal(fold([env({ type: 'client.inputs_closed' })], s), s);
});

test('text events: message, final, plan', () => {
    const s = fold([env(message('m')), env(final('f')), env({ type: 'plan', markdown: 'p' })]);
    assert.deepEqual(s.blocks.map(b => [b.kind, b.source, b.text, !!b.plan]), [
        ['text', 'message', 'm', false], ['text', 'final', 'f', false], ['text', 'plan', 'p', true]]);
});

test('notices: error, sandbox_notice, journal_notice, session_ended, connection.*', () => {
    const s = fold([
        env({ type: 'error', message: 'boom' }), env({ type: 'sandbox_notice', note: 'weak' }),
        env({ type: 'journal_notice', omitted_turns: 3 }),
        env({ type: 'session_ended', session_id: 's', warned_msg_id: 1, closed_msg_id: 2, reason: 'r', closed_notice: 'closed' }),
        env({ type: 'connection.state_changed', state: 'failed', error: 'no route' }),
        env({ type: 'connection.lost', message: 'gone' }),
        env({ type: 'connection.restored', recovered_events: 4 }),
        env({ type: 'connection.log', attempt_id: 'a', text: 'noise' }),
    ]);
    assert.deepEqual(s.blocks.map(b => [b.kind, b.source, b.level, b.text]), [
        ['notice', 'error', 'error', 'boom'], ['notice', 'sandbox_notice', 'info', 'weak'],
        ['notice', 'journal_notice', 'info', ''], ['notice', 'session_ended', 'info', 'closed'],
        ['notice', 'connection.state_changed', 'error', 'no route'], ['notice', 'connection.lost', 'error', 'gone'],
        ['notice', 'connection.restored', 'info', '']]);
    assert.deepEqual(s.blocks[2].data, { omitted_turns: 3 });
    assert.equal(s.meta.closed, 'closed');
});

test('meta: usage sums, context replaces, route, title, status, hello and session stay out of the feed', () => {
    const usage = (i, o, c) => ({ type: 'usage', input_tokens: i, output_tokens: o, model: 'm1', kind: 'step', step: 1, context_tokens: c, context_limit: 100 });
    const s = fold([env(usage(5, 2, 10)), env(usage(3, 1, 12)), env({ type: 'route', role: 'coder', source: 'llm' }),
        env({ type: 'session_title', session: 's1', title: 'T' }),
        env({ type: 'status', user_message: 'u', status: 'x', step: 2, progress: 0, plan_step: 'edit', is_error: false }),
        env({ type: 'hello', protocol_version: 1, models: { fast: 'fm' } }),
        env({ type: 'session', session: 's1', has_checkpoint: false, closed: true, closed_notice: 'read only' }),
        env({ type: 'live_start' }), env({ type: 'debug', message: 'd' })]);
    assert.equal(s.blocks.length, 0);
    assert.deepEqual(s.meta.usage, { input: 8, output: 3, calls: 2 });
    assert.deepEqual(s.meta.context, { context_tokens: 12, context_limit: 100 });
    assert.deepEqual([s.meta.model, s.meta.route, s.meta.session_title, s.meta.closed], ['fm', { role: 'coder', source: 'llm' }, { session: 's1', title: 'T' }, 'read only']);
    assert.equal(s.meta.status.step, 2);
    assert.deepEqual(s.meta.unknown, {});
    const effects = fold([env({ type: 'command_result', name: 'm', ok: true, message: '', effects: { models: { fast: 'f2' } } })], s);
    assert.equal(effects.meta.model, 'f2');
    assert.equal(fold([env({ type: 'session', session: 's1', has_checkpoint: false })], s).meta.closed, null);
});

test('neighbors: the count is metadata, a note is a block', () => {
    const s = fold([env({ type: 'neighbors', count: 2, overlap: 1 }), env({ type: 'neighbor_note', title: 'Auth', run: 'r1', text: 'mine', late: true })]);
    assert.deepEqual(s.meta.neighbors, { count: 2, overlap: 1 });
    assert.equal(s.blocks.length, 1);
    assert.match(s.blocks[0].text, /"Auth" \(came after the task had ended\): mine/);
    assert.deepEqual(s.meta.unknown, {});
});

test('order is preserved when steps and messages interleave', () => {
    const s = fold([env(step(1, 'c1', 'read_file')), env(message('a')), env(step(2, 'c2', 'read_file')),
        env(message('b')), env(result(1, 'c1', 'read_file'))]);
    assert.deepEqual(s.blocks.map(b => b.kind === 'tool' ? b.calls[0].key : b.text), ['c1', 'a', 'c2', 'b']);
});

test('seq: seen and older seq are ignored, seq-less events are never deduplicated', () => {
    let s = fold([env(message('one'), 5), env(message('one'), 5), env(message('old'), 4)]);
    assert.equal(s.blocks.length, 1);
    assert.equal(s.lastSeq, 5);
    s = fold([env({ type: 'error', message: 'x' }), env({ type: 'error', message: 'x' })], s);
    assert.equal(s.blocks.length, 3);
    s = fold([env(message('two'), 6)], s);
    assert.equal(s.blocks.length, 4);
});

test('seq 0 is applied, a repeat of it is a duplicate, and the next seq follows', () => {
    // The journal numbers its first record 0 (a journal_notice before the first turn).
    let s = fold([env({ type: 'journal_notice', omitted_turns: 2 }, 0)]);
    assert.equal(s.blocks.length, 1);
    assert.equal(s.lastSeq, 0);
    s = fold([env({ type: 'journal_notice', omitted_turns: 2 }, 0)], s);
    assert.equal(s.blocks.length, 1);
    s = fold([env(message('first'), 1)], s);
    assert.deepEqual([s.blocks.length, s.lastSeq], [2, 1]);
});

test('a chunk after the commit of its stream is ignored, for the answer and for reasoning', () => {
    let s = fold([env(streamStart('a')), env(streamChunk('a', 'Hel', true)), env(streamCommit('a', 'Hello'))]);
    const committed = s;
    s = fold([env(streamChunk('a', 'late', true)), env(streamChunk('a', 'Snapshot', false))], s);
    assert.deepEqual(s, committed);
    assert.deepEqual([s.blocks[0].text, s.blocks[0].streaming], ['Hello', false]);

    s = fold([env(reasoningStart('r')), env(reasoningChunk('r', 'think', true)), env(reasoningCommit('r', 2))]);
    const sealed = s;
    s = fold([env(reasoningChunk('r', ' more', true)), env(reasoningChunk('r', 'rewritten', false))], s);
    assert.deepEqual(s, sealed);
});

test('reducesLive keeps transient live events, stream_start, reasoning_* and hello, and drops other durable ones', () => {
    const live = (event, durable) => ({ event, durable });
    assert.equal(reducesLive(live(streamChunk('a', 'x', true), false)), true);
    assert.equal(reducesLive(live({ type: 'action_output', step: 1, output: 'x', call_id: 'c' }, false)), true);
    assert.equal(reducesLive(live(streamStart('a'), true)), true);
    assert.equal(reducesLive(live({ type: 'hello' }, true)), true);
    // The journal writes a thought only when it ends, so its live copy is the only "thinking" there is.
    for (const event of [reasoningStart('a'), reasoningChunk('a', 'x', true), reasoningCommit('a', 1)]) {
        assert.equal(reducesLive(live(event, true)), true, event.type);
    }
    for (const event of [message('m'), streamCommit('a', 'x'), step(1, 'c', 'read_file'), result(1, 'c', 'read_file'), final('end')]) {
        assert.equal(reducesLive(live(event, true)), false, event.type);
    }
    assert.equal(reducesLive(live(message('m'))), true, 'an envelope without durable is not a durable one');
    assert.equal(reducesLive(undefined), true);
});

test('a thought streams live, then the journal triple finds it, places it in order and changes nothing else', () => {
    // live: no seq, the broker ts; journal: seq, the record ts
    let s = fold([env(reasoningStart('a'), null, 500.5), env(reasoningChunk('a', 'th', true)), env(reasoningChunk('a', 'ink', true))]);
    assert.deepEqual([s.blocks[0].text, s.blocks[0].streaming, s.blocks[0].startedAt], ['think', true, 500.5]);
    s = fold([env(reasoningCommit('a', 3), null, 504)], s);
    assert.deepEqual([s.blocks[0].streaming, s.blocks[0].seconds], [false, 3]);
    // journal replay: an earlier record first, then the triple written at commit time
    s = fold([env(user('go'), 1, 499), env(reasoningStart('a'), 2, 504), env(reasoningChunk('a', 'think'), 3, 504), env(reasoningCommit('a', 3), 4, 504)], s);
    assert.deepEqual(kinds(s), ['user', 'reasoning']);
    assert.deepEqual([s.blocks[1].text, s.blocks[1].streaming, s.blocks[1].seconds, s.blocks[1].startedAt], ['think', false, 3, 500.5]);
});

test('a journal snapshot that overtakes the live deltas leaves the final text, not a doubled one', () => {
    let s = fold([env(reasoningStart('a'), null, 10), env(reasoningChunk('a', 'ab', true))]);
    s = fold(seqd([reasoningStart('a'), reasoningChunk('a', 'abc'), reasoningCommit('a', 1)]), s);
    s = fold([env(reasoningChunk('a', 'c', true))], s); // a live delta that arrives late
    assert.equal(s.blocks.length, 1);
    assert.deepEqual([s.blocks[0].text, s.blocks[0].streaming], ['abc', false]);
});

test('tool: a call keeps the ts of its step and of its result; a ts that is not a time is no time', () => {
    let s = fold([env(step(1, 'c1', 'run_shell', {}, 'b1'), 1, 100), env(step(2, 'c2', 'read_file', {}, 'b1'), 2, 0)]);
    const calls = () => s.blocks[0].calls;
    assert.deepEqual(calls().map(c => [c.startedAt, c.endedAt]), [[100, null], [null, null]]);
    s = fold([env(result(1, 'c1', 'run_shell'), 3, 112.5), env(result(2, 'c2', 'read_file'), 4)], s);
    assert.deepEqual(calls().map(c => [c.startedAt, c.endedAt]), [[100, 112.5], [null, null]]);
    // a result alone opens a call that has no start
    s = fold([env(result(3, 'c3', 'git_status'), 5, 120)], s);
    assert.deepEqual([s.blocks.at(-1).calls[0].startedAt, s.blocks.at(-1).calls[0].endedAt], [null, 120]);
    // a second event of the same step does not move the start
    s = fold([env(step(1, 'c1', 'run_shell', { command: ['ls'] }), 6, 130)], s);
    assert.equal(calls()[0].startedAt, 100);
});

test('turn_end and the exit of the agent process mark the tool blocks of the turn final', () => {
    let s = fold([env(user('go')), env(step(1, 'c1', 'read_file')), env(result(1, 'c1', 'read_file')), env(message('mid'))]);
    assert.equal(s.blocks.find(b => b.kind === 'tool').turnEnded, undefined);
    const before = s.blocks;
    s = fold([env({ type: 'turn_end' })], s);
    assert.deepEqual(s.blocks.map(b => b.turnEnded), [undefined, true, undefined]);
    assert.equal(s.blocks[0], before[0], 'blocks that are not tools keep their identity');
    const ended = s.blocks[1];
    s = fold([env({ type: 'turn_end' })], s);
    assert.equal(s.blocks[1], ended, 'a block that is final is not replaced again');
    // the next turn opens a block that is not final, and a process exit closes it
    s = fold([env(user('again')), env(step(1, 'c9', 'run_shell'))], s);
    assert.equal(s.blocks.at(-1).turnEnded, undefined);
    s = fold([env({ type: 'agent.process_exited', code: 1 })], s);
    assert.equal(s.blocks.at(-1).turnEnded, true);
});

for (const [name, events] of Object.entries(SCENARIOS)) {
    test(`overlap: any cut point replayed with a 3-event overlap equals one pass (${name})`, () => {
        const all = seqd(events), whole = fold(all);
        for (let k = 0; k <= all.length; k++) {
            const resumed = fold(all.slice(Math.max(0, k - 3)), fold(all.slice(0, k)));
            assert.deepEqual(resumed, whole, `cut at ${k}`);
        }
    });
}

test('stream.reset keeps blocks, refuses stale deltas until a snapshot or commit', () => {
    let s = fold([env(user('q')), env(streamStart('a')), env(streamChunk('a', 'ab', true)), env(reasoningStart('r'))]);
    const before = s.blocks;
    s = fold([env({ type: 'stream.reset', epoch: 'e2', reason: 'history_gap' })], s);
    assert.deepEqual(s.blocks, before);
    s = fold([env(streamChunk('a', 'zz', true)), env(reasoningChunk('r', 'zz', true))], s);
    assert.deepEqual(s.blocks.map(b => b.text), ['q', 'ab', '']);
    s = fold([env(streamStart('a')), env(streamChunk('a', 'snapshot', false)), env(streamChunk('a', '+', true))], s);
    assert.deepEqual([s.blocks.length, s.blocks[1].text], [3, 'snapshot+']);
    s = fold([env(reasoningCommit('r', 1)), env(streamCommit('a', 'done'))], s);
    assert.deepEqual([s.blocks[1].text, s.blocks[1].streaming, s.blocks[2].seconds], ['done', false, 1]);
});

test('unknown event types are counted, never thrown, and leave the feed alone', () => {
    let s = fold([env(message('m'))]);
    s = fold([env({ type: 'novel_event' }), env({ type: 'novel_event' }), env({ type: 'constructor' }), env({ type: '__proto__' })], s);
    assert.deepEqual(s.meta.unknown, { novel_event: 2, constructor: 1, ['__proto__']: 1 });
    assert.equal(s.blocks.length, 1);
    assert.equal(reduce(s, null), s);
    assert.equal(reduce(s, { event: { type: 5 } }), s);
});

test('ids named like Object.prototype members are ordinary keys', () => {
    const s = fold([env(step(1, 'constructor', 'read_file', {}, '__proto__')), env(step(2, 'toString', 'read_file', {}, '__proto__')),
        env(result(1, 'constructor', 'read_file', { output: 'ok', batch_id: '__proto__' }))]);
    assert.deepEqual(s.blocks.map(b => b.calls.map(c => [c.key, c.output])), [[['constructor', 'ok'], ['toString', '']]]);
});

test('a deeply frozen state is never mutated, at any step of any scenario', () => {
    for (const events of Object.values(SCENARIOS)) {
        let s = deepFreeze(initialState());
        for (const e of [...seqd(events), env(streamStart('z')), env(streamChunk('z', 'q', true)), env({ type: 'stream.reset' }), env(output(9, 'ghost', 'x'))]) {
            s = deepFreeze(reduce(s, deepFreeze(structuredClone(e))));
        }
        assert.ok(s.blocks.length > 0);
    }
});

// Local copy of a sent message (blocks.js, before HANDLERS)
const sent = (local_id, text) => env({ type: 'client.user_sent', local_id, text });

test('a sent message is a user block at once, and the journal record of it merges into that block in place', () => {
    let s = fold([sent('l1', 'fix the build')]);
    assert.deepEqual(s.blocks.map(b => [b.kind, b.text, b.local]), [['user', 'fix the build', 'sending']]);
    const id = s.blocks[0].id;
    s = fold([env({ type: 'stream_start', stream_id: 'x' }), env(user('fix the build'), 1, 1000)], s);
    assert.deepEqual(s.blocks.map(b => [b.id, b.kind, b.text, 'local' in b || 'localId' in b]), [[id, 'user', 'fix the build', false], ['b2', 'text', '', false]]);
});

test('two identical messages in a row are merged in order, one journal record each', () => {
    let s = fold([sent('l1', 'again'), sent('l2', 'again')]);
    const [first, second] = s.blocks.map(b => b.id);
    s = fold([env(user('again'), 1, 1000)], s);
    assert.deepEqual(s.blocks.map(b => [b.id, b.local]), [[first, undefined], [second, 'sending']]);
    s = fold([env(user('again'), 2, 1001)], s);
    assert.deepEqual(s.blocks.map(b => [b.id, b.local]), [[first, undefined], [second, undefined]]);
    s = fold([env(user('again'), 3, 1002)], s);
    assert.equal(s.blocks.length, 3, 'a record with no local block waiting is a block of its own');
});

test('a "sending" block takes the journal record before a "failed" one with the same text', () => {
    let s = fold([sent('l1', 'same'), env({ type: 'client.user_failed', local_id: 'l1' }), sent('l2', 'same')]);
    s = fold([env(user('same'), 1, 1000)], s);
    assert.deepEqual(s.blocks.map(b => b.local), ['failed', undefined]);
});

test('a refused send is "failed" with its text kept, Retry makes it "sending" again, and a success leaves one block', () => {
    let s = fold([sent('l1', 'hello'), env({ type: 'client.user_failed', local_id: 'l1' })]);
    assert.deepEqual(s.blocks.map(b => [b.text, b.local]), [['hello', 'failed']]);
    s = fold([env({ type: 'client.user_retry', local_id: 'l1' })], s);
    assert.equal(s.blocks[0].local, 'sending');
    s = fold([env(user('hello'), 1, 1000)], s);
    assert.deepEqual(s.blocks.map(b => [b.kind, b.text, b.local]), [['user', 'hello', undefined]]);
    assert.equal(fold([env({ type: 'client.user_failed', local_id: 'nope' })], s), s, 'an unknown local id changes nothing');
});

test('a send that never started is removed', () => {
    const s = fold([sent('l1', 'one'), sent('l2', 'two'), env({ type: 'client.user_unsent', local_id: 'l1' })]);
    assert.deepEqual(s.blocks.map(b => b.text), ['two']);
});

test('a local block nobody merged is not in the state a reload builds from the journal', () => {
    const reloaded = fold(seqd([user('before'), { type: 'turn_end' }]));
    assert.deepEqual(reloaded.blocks.map(b => [b.kind, b.text, b.local]), [['user', 'before', undefined]]);
});

test('a block with a local copy equals the same message from the journal alone, apart from the id', () => {
    const events = seqd([user('hello'), { type: 'final', message: 'hi' }, { type: 'turn_end' }]);
    const merged = fold(events, fold([sent('l1', 'hello')])), plain = fold(events);
    const bare = state => state.blocks.map(({ id, ...rest }) => rest);
    assert.deepEqual(bare(merged), bare(plain));
});

// frontend_protocol.py:396 JobStartedEvent, :421 JobOutputEvent, :437 JobFinishedEvent, :461 JobNoticeEvent
const jobStarted = (job_id, extra = {}) => ({ type: 'job_started', job_id, command: ['npm', 'run', 'dev'], purpose: 'dev server', call_id: 'c1', ...extra });
const jobOutput = (job_id, text) => ({ type: 'job_output', job_id, output: text });
const jobFinished = (job_id, status, exit_code, text = '') => ({ type: 'job_finished', job_id, status, exit_code, output: text });

test('a background job is one running tool row whose output is replaced by each snapshot', () => {
    let s = fold([env(jobStarted('j1'), null, 1000), env(jobOutput('j1', 'a')), env(jobOutput('j1', 'a\nb'))]);
    assert.deepEqual(kinds(s), ['tool']);
    const call = s.blocks[0].calls[0];
    assert.deepEqual([call.job, call.tool.kind, call.status, call.output, call.tool.target, call.tool.purpose], [true, 'terminal', 'running', 'a\nb', 'npm run dev', 'dev server']);
    s = fold([env(jobFinished('j1', 'exited', 0, 'a\nb\ndone'), null, 1005)], s);
    const ended = s.blocks[0].calls[0];
    assert.deepEqual([ended.status, ended.output, ended.exitCode, ended.endedAt], ['ok', 'a\nb\ndone', 0, 1005]);
});

test('job end statuses: a non-zero exit and a timeout fail, a stop does not', () => {
    const end = (status, code) => fold([env(jobStarted('j')), env(jobFinished('j', status, code))]).blocks[0].calls[0];
    assert.equal(end('exited', 2).status, 'failed');
    assert.equal(end('timed_out', null).status, 'failed');
    assert.equal(end('stopped', null).status, 'ok');
    assert.equal(end('stopped', null).summary, 'Stopped');
});

test('the journal copy of a job event after the live one changes nothing, and output after the end is ignored', () => {
    let s = fold([env(jobStarted('j1')), env(jobFinished('j1', 'exited', 0, 'x'))]);
    const again = fold([env(jobStarted('j1'), 1, 1000), env(jobFinished('j1', 'exited', 0, 'x'), 2, 1001), env(jobOutput('j1', 'late'))], s);
    assert.equal(again.blocks.length, 1);
    assert.deepEqual([again.blocks[0].calls[0].status, again.blocks[0].calls[0].output], ['ok', 'x']);
});

test('job output for an unknown job is dropped; job events never land in meta.unknown; a notice is a notice', () => {
    const s = fold([env(jobOutput('x', 'a')), env(jobNotice('j1'))]);
    assert.deepEqual(s.blocks.map(b => [b.kind, b.source]), [['notice', 'job_notice']]);
    assert.deepEqual(s.meta.unknown, {});
});

test('job_started and job_finished reduce live copies of durable events, job_output is not durable', () => {
    for (const type of ['job_started', 'job_finished']) assert.equal(reducesLive({ durable: true, event: { type } }), true);
    assert.equal(reducesLive({ durable: false, event: { type: 'job_output' } }), true);
    assert.equal(reducesLive({ durable: true, event: { type: 'job_notice' } }), false);
});

function jobNotice(id) {
    return { type: 'job_notice', text: `${id} finished`, job_ids: [id] };
}

// frontend_protocol.py TaskStateEvent, ScreenEvent, SkillEvent, HelperEvent, ArtifactEvent
test('task state, the agent screen and skill/helper/artifact notices', () => {
    const screen = { type: 'screen', screen_id: 'browser', skill: 'browser', title: 'Browser', state: 'running', url: 'http://127.0.0.1:5000/?t=a', stream_url: 'http://127.0.0.1:5000/stream.mjpeg?t=a', frame_url: 'f' };
    let state = fold([
        env({ type: 'task_state', state: 'pause_requested' }),
        env(screen),
        env({ type: 'skill', skill: 'browser', version: '0.1.0', name: 'Browser', state: 'attached' }),
        env({ type: 'helper', agent_id: 'h1', event: 'update_applied', state: 'running', session: 'helper-x', task: '', summary: '' }),
        env({ type: 'helper', agent_id: 'h1', event: 'stopped', state: 'stopped', session: 'helper-x', task: '', summary: 'partial', stopped_by: 'person' }),
        env({ type: 'artifact', name: 'shot.png', mime: 'image/png', path: '/w/.kvist/artifacts/r/shot.png', caption: 'Screenshot', skill: 'browser' }),
    ]);
    assert.equal(state.meta.task_state, 'pause_requested');
    assert.deepEqual(state.meta.screen, { title: 'Browser', state: 'running', url: screen.url, stream_url: screen.stream_url });
    assert.deepEqual(state.blocks.filter(b => b.kind === 'notice').map(b => b.text), [
        'Skill Browser 0.1.0 attached', 'Helper h1 stopped by you: partial', 'Screenshot: /w/.kvist/artifacts/r/shot.png',
    ]);
    state = reduce(state, env({ ...screen, state: 'closed', url: '', stream_url: '', frame_url: '' }));
    assert.equal(state.meta.screen, null);
});

// frontend_protocol.py RememberedEvent: journalled, so the feed takes it from the journal.
const remembered = (line_id, state, message, replaces) => ({ type: 'remembered', line_id, state, text: 't', quote: 'q', everywhere: false, message, ...(replaces && { replaces }) });
const lines = state => state.blocks.filter(b => b.kind === 'remembered').map(b => [b.text, b.undo]);

test('a remembered line is taken back in the row that told of it, and a replaced one offers no way back', () => {
    const s = fold(seqd([remembered('w_1', 'kept', 'noted: a'), remembered('w_2', 'kept', 'noted: b'), remembered('w_1', 'undone', 'forgot: a'),
        remembered('w_3', 'changed', 'changed: b', 'w_2'), remembered('w_9', 'undone', 'forgot: z')]));
    assert.deepEqual(lines(s), [['forgot: a', 'closed'], ['noted: b', 'closed'], ['changed: b', 'offered'], ['forgot: z', 'closed']]);
    assert.deepEqual(s.meta.unknown, {});
    assert.equal(reducesLive({ durable: true, event: remembered('w_1', 'kept', 'noted: a') }), false);
});

test('an undo is asked once; a failed send, an error or a refused command offers it again', () => {
    const kept = fold(seqd([remembered('w_1', 'kept', 'noted: a')]));
    const asked = fold([env({ type: 'client.undo_asked', line_id: 'w_1' })], deepFreeze(kept));
    assert.deepEqual(lines(asked), [['noted: a', 'asked']]);
    for (const event of [{ type: 'client.undo_failed' }, { type: 'error', message: 'busy' }, { type: 'command_result', name: 'memory', ok: false, message: 'no line' }]) {
        assert.deepEqual(lines(fold([env(event)], asked)), [['noted: a', 'offered']], event.type);
    }
    assert.deepEqual(lines(fold([env({ type: 'command_result', name: 'memory', ok: true, message: 'forgot' })], asked)), [['noted: a', 'asked']]);
});
