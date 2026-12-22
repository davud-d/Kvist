// Pure feed reducer: no DOM, no module state, no clock, no randomness.
// reduce(state, envelope) -> new state; the input state is never mutated.
//
// envelope = {seq?, ts?, durable?, event}.
// History records (session_events.py:173-182) carry seq, the journal cursor, and
// are deduplicated by it. Live envelopes (protocol.py:98-109) carry a broker id,
// which is not a journal seq, so they enter without seq and are never deduplicated.
// Inputs without seq: status, live_start, live_stop, debug, stream_chunk and
// action_output (transient, session_events.py:62-65), live copies of durable events,
// stream.reset, agent.*, connection.* and the synthetic client.input_answered, client.inputs_closed,
// client.session_closed and client.user_* (below, before HANDLERS).

// Live envelopes the client reduces itself: everything transient, plus stream_start and reasoning_* (the
// journal writes a thought only when it ends, so without the live copy there is no "thinking" row while it
// streams) and hello. Every other durable event reaches the feed through the journal, whose seq deduplicates
// it; reducing its live copy as well would show it twice (session.js applyLive).
const LIVE_DURABLE = new Set(['stream_start', 'reasoning_start', 'reasoning_chunk', 'reasoning_commit', 'hello']);
// A job row has to appear when the job starts, not when the journal is next read; both copies are idempotent.
const LIVE_JOBS = new Set(['job_started', 'job_finished']);
export const reducesLive = envelope => envelope?.durable !== true
    || LIVE_DURABLE.has(envelope.event?.type) || LIVE_JOBS.has(envelope.event?.type);
// Known events that never reach the feed or meta.
const DROPPED = new Set(['live_start', 'live_stop', 'debug', 'connection.log']);

export function initialState() {
    return {
        blocks: [],
        meta: {
            usage: { input: 0, output: 0, calls: 0 }, context: null, model: '', hello: null, command: null,
            session: null, session_title: null, route: null, status: null, closed: null, turn_end: null,
            agent: null, unknown: {}, task_state: null, screen: null, neighbors: { count: 0, overlap: 0 },
        },
        lastSeq: -1, nextId: 1,
        index: { streams: {}, calls: {}, batches: {} },
        stale: {},
    };
}

const at = (s, id) => s.blocks.findLastIndex(b => b.id === id);
const meta = (s, patch) => ({ ...s, meta: { ...s.meta, ...patch } });
// Own-key lookup: ids come off the wire and may be named like Object.prototype members.
const look = (s, group, key) => (Object.hasOwn(s.index[group], key) ? s.index[group][key] : undefined);
const reg = (s, group, key, id) => ({ ...s, index: { ...s.index, [group]: { ...s.index[group], [key]: id } } });
const setStale = (s, key, on) => {
    const { [key]: _, ...rest } = s.stale;
    return { ...s, stale: on ? { ...rest, [key]: true } : rest };
};
function add(s, block) {
    const id = `b${s.nextId}`;
    return [{ ...s, nextId: s.nextId + 1, blocks: [...s.blocks, { id, ...block }] }, id];
}
function patch(s, id, fn) {
    const blocks = s.blocks.slice(), i = at(s, id);
    blocks[i] = fn(blocks[i]);
    return { ...s, blocks };
}
// Moves a block to the end: a live row reserved early takes its place in journal order.
function toEnd(s, id) {
    const i = at(s, id);
    return { ...s, blocks: [...s.blocks.slice(0, i), ...s.blocks.slice(i + 1), s.blocks[i]] };
}
const notice = (s, source, level, text = '', data = {}) => add(s, { kind: 'notice', source, level, text, data })[0];
const text = (s, block) => add(s, { kind: 'text', ...block })[0];
const num = (value, fallback = null) => (typeof value === 'number' ? value : fallback);

// A run that ends or a command that answers leaves no input waiting (the journal has no answer record).
function closeInputs(s) {
    if (!s.blocks.some(b => b.kind === 'input' && b.answered === null)) return s;
    return { ...s, blocks: s.blocks.map(b => (b.kind === 'input' && b.answered === null ? { ...b, answered: { summary: '', closed: true } } : b)) };
}

// A turn that ends leaves its tool blocks final, which is what lets the feed fold a finished group.
function endTurn(s) {
    if (!s.blocks.some(b => b.kind === 'tool' && !b.turnEnded)) return s;
    return { ...s, blocks: s.blocks.map(b => (b.kind === 'tool' && !b.turnEnded ? { ...b, turnEnded: true } : b)) };
}

// stream_* (text) and reasoning_* share chunk logic; only the key prefix differs.
// frontend_protocol.py:209-215
function streamStart(s, e, env) {
    if (typeof e.stream_id !== 'string') return s;
    const key = `s:${e.stream_id}`, id = look(s, 'streams', key);
    if (!id) {
        const [next, nid] = add(s, { kind: 'text', source: 'stream', streamId: e.stream_id, text: '', streaming: true });
        return reg(next, 'streams', key, nid);
    }
    if (env.seq == null) return s;
    // The live row was reserved early; its durable start places it in journal order (session.js:183).
    return toEnd(s, id);
}
// frontend_protocol.py:218-233 and 259-274; append absent = cumulative snapshot (older cores, journal)
const chunk = prefix => (s, e) => {
    const key = `${prefix}:${e.stream_id}`, id = look(s, 'streams', key);
    if (!id) return s;
    // A committed block is final: a chunk that arrives after its commit (live events overtaken by the journal) is late.
    if (!s.blocks[at(s, id)].streaming) return s;
    const delta = e.append === true;
    if (delta && s.stale[key]) return s;
    return setStale(patch(s, id, b => ({ ...b, text: delta ? b.text + (e.text || '') : e.text || '' })), key, false);
};
// frontend_protocol.py:237-244; a commit without a start still produces the answer (session.js:235)
function streamCommit(s, e) {
    const key = `s:${e.stream_id}`, id = look(s, 'streams', key);
    if (!id) {
        const [next, nid] = add(s, { kind: 'text', source: 'stream', streamId: e.stream_id, text: e.text || '', streaming: false });
        return reg(next, 'streams', key, nid);
    }
    return setStale(patch(s, id, b => ({ ...b, text: e.text || '', streaming: false })), key, false);
}
// frontend_protocol.py:247-256; startedAt is the envelope ts, the renderer ticks while streaming
function reasoningStart(s, e, env) {
    const key = `r:${e.stream_id}`;
    if (typeof e.stream_id !== 'string') return s;
    const known = look(s, 'streams', key);
    if (known) return env.seq == null ? s : toEnd(s, known);
    const [next, id] = add(s, { kind: 'reasoning', streamId: e.stream_id, text: '', streaming: true, startedAt: num(env.ts), seconds: null });
    return reg(next, 'streams', key, id);
}
// frontend_protocol.py:277-288
function reasoningCommit(s, e, env) {
    const key = `r:${e.stream_id}`;
    if (!look(s, 'streams', key)) s = reasoningStart(s, e, env);
    const id = look(s, 'streams', key);
    return id ? setStale(patch(s, id, b => ({ ...b, streaming: false, seconds: num(e.duration_seconds, 0) })), key, false) : s;
}
// http_api.py:287-299, remote.py:174-183: live events were lost, so delta text of open streams
// cannot be trusted. Blocks stay; deltas are refused until a snapshot or commit arrives.
function streamReset(s) {
    const stale = {};
    for (const [key, id] of Object.entries(s.index.streams)) if (s.blocks[at(s, id)]?.streaming) stale[key] = true;
    return { ...s, stale };
}

// Tool calls. frontend_protocol.py:121-136 (step), :338-359 (action_result), :378-389 (action_output)
const callKey = e => e.call_id || `step:${e.step}`;
const newCall = e => ({
    key: callKey(e), callId: e.call_id || '', step: e.step, tool: null, job: false,
    userMessage: e.user_message || '', status: 'running', ok: null,
    output: '', summary: '', exitCode: null, path: null, firstLine: null, startedAt: null, endedAt: null,
});
// The envelope ts when it is a time: the journal writes 0.0 for a record whose ts it could not parse.
const stamp = env => (Number.isFinite(env.ts) && env.ts > 0 ? env.ts : null);
// A known call is updated in place; a new one joins the block of its batch_id or opens its own.
function upsertCall(s, e, change) {
    const key = callKey(e), known = look(s, 'calls', key);
    if (known) return patch(s, known, b => ({ ...b, calls: b.calls.map(c => (c.key === key ? change(c) : c)) }));
    const batch = e.batch_id || '', call = change(newCall(e));
    let next, id = batch && look(s, 'batches', batch);
    if (id) next = patch(s, id, b => ({ ...b, calls: [...b.calls, call] }));
    else {
        [next, id] = add(s, { kind: 'tool', batchId: batch, calls: [call] });
        if (batch) next = reg(next, 'batches', batch, id);
    }
    return reg(next, 'calls', key, id);
}
// A step without `tool` is the model's words only (docs/TOOL_VIEW.md): no card.
const step = (s, e, env) => !e.tool ? s : upsertCall(s, e, c => ({
    ...c, tool: e.tool, userMessage: e.user_message || c.userMessage,
    startedAt: c.startedAt ?? stamp(env),
}));
const actionResult = (s, e, env) => {
    const code = num(e.exit_code), failed = e.ok === false || (code !== null && code !== 0);
    return upsertCall(s, e, c => ({
        ...c, tool: c.tool || e.tool || null, status: failed ? 'failed' : 'ok', ok: e.ok ?? null,
        output: e.output || '', summary: e.summary || '', exitCode: code, path: e.path ?? null, firstLine: num(e.first_line),
        endedAt: stamp(env),
    }));
};
// A rolling snapshot, not a delta; a finished call keeps its final output.
const actionOutput = (s, e) => !look(s, 'calls', callKey(e)) ? s
    : upsertCall(s, e, c => (c.status === 'running' ? { ...c, output: e.output || '' } : c));

// Background jobs, frontend_protocol.py:396-473. A job is a tool block with one call whose key is the job id,
// so the feed draws it like any command. The live and the journal copy of job_started/job_finished both
// arrive (LIVE_DURABLE) and the second changes nothing; job_output is live-only, a snapshot of the tail.
const jobCall = e => ({ call_id: `job:${e.job_id}` });
// A job has no `tool` of its own; it is a terminal call, drawn like the command that started it.
// A job is named by the core on the call that started it (docs/TOOL_VIEW.md); a frontend names nothing itself.
// When that call is not in the feed (a history page that starts later), the job shows its command alone.
function jobTool(s, e) {
    const id = typeof e.call_id === 'string' && look(s, 'calls', e.call_id);
    const started = id && s.blocks[at(s, id)].calls.find(c => c.key === e.call_id);
    if (started && started.tool) return started.tool;
    const command = (e.command || []).join(' ');
    return { kind: 'terminal', name: { en: '', ru: '' }, target: command, ...(e.purpose && { purpose: e.purpose }),
             input: { command, background: true } };
}
const jobStarted = (s, e, env) => typeof e.job_id !== 'string' ? s : upsertCall(s, jobCall(e), c => (c.status !== 'running' ? c : {
    ...c, tool: jobTool(s, e), job: true,
    startedAt: c.startedAt ?? stamp(env),
}));
const jobOutput = (s, e) => !look(s, 'calls', `job:${e.job_id}`) ? s
    : upsertCall(s, jobCall(e), c => (c.status === 'running' ? { ...c, output: e.output || '' } : c));
const JOB_SUMMARY = { timed_out: 'Timed out', stopped: 'Stopped' };
const jobFinished = (s, e, env) => {
    if (typeof e.job_id !== 'string') return s;
    const code = num(e.exit_code), failed = e.status === 'timed_out' || (e.status === 'exited' && code !== 0);
    return upsertCall(s, jobCall(e), c => (c.status !== 'running' ? c : {
        ...c, job: true, status: failed ? 'failed' : 'ok', ok: !failed, output: e.output || '',
        summary: JOB_SUMMARY[e.status] || '', exitCode: code, endedAt: stamp(env),
    }));
};

// frontend_protocol.py:489-516. secret values never enter state (session.js:132).
function inputRequest(s, e) {
    if (s.blocks.some(b => b.kind === 'input' && b.requestId === e.request_id)) return s;
    return add(s, {
        kind: 'input', requestId: e.request_id, inputKind: e.kind, title: e.title || '', body: e.body || '',
        options: e.options ?? null, currentValue: e.kind === 'secret' ? '' : e.current_value || '',
        helpText: e.help_text || '', subject: e.subject ?? null, rememberPattern: e.remember_pattern ?? null, answered: null,
    })[0];
}
// Synthetic, created by the client after the person answers (no seq):
// {type: 'client.input_answered', request_id: string, summary: string}
function inputAnswered(s, e) {
    const i = s.blocks.findLastIndex(b => b.kind === 'input' && b.requestId === e.request_id);
    return i < 0 ? s : patch(s, s.blocks[i].id, b => ({ ...b, answered: { summary: String(e.summary ?? '') } }));
}

// A line Kvist put on the person's page, or took off it (frontend_protocol.py RememberedEvent). Taking it back
// rewrites the very row that told of it. `undo`: the word beside it is 'offered', was pressed ('asked') or is
// 'closed'. Two synthetic events move it: {type: 'client.undo_asked', line_id} and {type: 'client.undo_failed'}.
const setUndo = (s, match, undo) => (!s.blocks.some(b => b.kind === 'remembered' && match(b)) ? s
    : { ...s, blocks: s.blocks.map(b => (b.kind === 'remembered' && match(b) ? { ...b, undo } : b)) });
// A refusal of the core names no line, so every unanswered word can be pressed again.
const offerUndoAgain = s => setUndo(s, b => b.undo === 'asked', 'offered');
function remembered(s, e) {
    if (!e.message) return s;
    const undone = e.state === 'undone';
    const i = undone ? s.blocks.findLastIndex(b => b.kind === 'remembered' && b.lineId === e.line_id) : -1;
    if (i >= 0) return patch(s, s.blocks[i].id, b => ({ ...b, text: e.message, undo: 'closed' }));
    if (e.replaces) s = setUndo(s, b => b.lineId === e.replaces, 'closed');
    return add(s, { kind: 'remembered', lineId: e.line_id || '', text: e.message, undo: !undone && e.line_id ? 'offered' : 'closed' })[0];
}
// The core holds a line it remembered after a turn until its next one, while the journal has it at once: a page
// reads the journal again this long after turn_end.
export const LATE_LINE_READS_MS = [3000, 15000];

// Synthetic, created by the client when the person sends (no seq), so the message is in the feed before the
// journal has it. The block is {kind: 'user', text, local: 'sending' | 'failed', localId}:
//   {type: 'client.user_sent', local_id, text}   adds it as 'sending'
//   {type: 'client.user_failed', local_id}       the send was refused: 'failed' ("Not sent", Retry)
//   {type: 'client.user_retry', local_id}        back to 'sending'
//   {type: 'client.user_unsent', local_id}       the send never started (the provider is not set up): removed
// The journal's user record with the same text turns the first such block into the real one in place, with the
// block id (the feed's row key) unchanged; a 'sending' block goes before a 'failed' one. A block the journal
// never merged is gone after a reload, like all client state.
const userSent = (s, e) => add(s, { kind: 'user', text: e.text || '', local: 'sending', localId: e.local_id })[0];
const localBlock = (s, id) => s.blocks.findIndex(b => b.kind === 'user' && b.local && b.localId === id);
const setLocal = local => (s, e) => {
    const i = localBlock(s, e.local_id);
    return i < 0 ? s : patch(s, s.blocks[i].id, b => ({ ...b, local }));
};
const userUnsent = (s, e) => {
    const i = localBlock(s, e.local_id);
    return i < 0 ? s : { ...s, blocks: s.blocks.filter((_, at) => at !== i) };
};
function journalUser(state, e) {
    const s = { ...state, index: { ...state.index, calls: {}, batches: {} } }, body = e.text || '';
    const waiting = local => s.blocks.findIndex(b => b.kind === 'user' && b.local === local && b.text === body);
    const i = waiting('sending') >= 0 ? waiting('sending') : waiting('failed');
    if (i < 0) return text(s, { kind: 'user', text: body, ...(e.resumed && { resumed: true }) });
    return patch(s, s.blocks[i].id, ({ local, localId, ...block }) => ({ ...block, ...(e.resumed && { resumed: true }) }));
}

const HANDLERS = {
    // session_events.py:315-317 (begin_turn); a new turn restarts step numbering (session.js:209)
    user: journalUser,
    'client.user_sent': userSent,
    'client.user_failed': setLocal('failed'),
    'client.user_retry': setLocal('sending'),
    'client.user_unsent': userUnsent,
    // frontend_protocol.py:200-206
    message: (s, e) => text(s, { source: 'message', text: e.markdown || '' }),
    // frontend_protocol.py:154-162
    plan: (s, e) => text(s, { source: 'plan', plan: true, text: e.markdown || '' }),
    // frontend_protocol.py:174-197
    final: (s, e) => text(s, { source: 'final', text: e.message || '', outcome: e.outcome || 'done', ...(e.closed && { closed: true }) }),
    stream_start: streamStart,
    stream_chunk: chunk('s'),
    stream_commit: streamCommit,
    reasoning_start: reasoningStart,
    reasoning_chunk: chunk('r'),
    reasoning_commit: reasoningCommit,
    step,
    action_result: actionResult,
    action_output: actionOutput,
    job_started: jobStarted,
    job_output: jobOutput,
    job_finished: jobFinished,
    // frontend_protocol.py:461-473: what the model was told about jobs
    job_notice: (s, e) => notice(s, 'job_notice', 'info', e.text || ''),
    input_request: inputRequest,
    'client.input_answered': inputAnswered,
    // Synthetic: the client saw that the session has no pending input (a fresh /navigation); no fields.
    'client.inputs_closed': closeInputs,
    // Synthetic: navigation or a history page says the session is closed, whatever its journal still holds (no fields).
    'client.session_closed': s => (s.meta.closed === null ? meta(s, { closed: '' }) : s),
    remembered,
    'client.undo_asked': (s, e) => setUndo(s, b => b.lineId === e.line_id && b.undo === 'offered', 'asked'),
    'client.undo_failed': offerUndoAgain,
    // frontend_protocol.py:479-485
    error: (s, e) => notice(offerUndoAgain(s), 'error', 'error', e.message || ''),
    // frontend_protocol.py:165-171
    sandbox_notice: (s, e) => notice(s, 'sandbox_notice', 'info', e.note || ''),
    // session_events.py:250 and 355: counts of dropped turns or events
    journal_notice: (s, e) => notice(s, 'journal_notice', 'info', '', {
        ...(num(e.omitted_turns) !== null && { omitted_turns: e.omitted_turns }),
        ...(num(e.omitted_events) !== null && { omitted_events: e.omitted_events }),
    }),
    // frontend_protocol.py:421-444
    session_ended: (s, e) => meta(notice(s, 'session_ended', 'info', e.closed_notice || '', { reason: e.reason || '' }), { closed: e.closed_notice ?? '' }),
    // frontend_protocol.py TaskStateEvent: "pause_requested" until the core reaches a safe point
    task_state: (s, e) => meta(s, { task_state: e.state || null }),
    // frontend_protocol.py NeighborsEvent: live only, 0 when the turn ends
    neighbors: (s, e) => meta(s, { neighbors: { count: Number(e.count) || 0, overlap: Number(e.overlap) || 0 } }),
    // frontend_protocol.py NeighborNoteEvent: untrusted text of another session's model
    neighbor_note: (s, e) => notice(s, 'neighbor_note', 'info', `Note from the neighboring session "${e.title || ''}"${e.late ? ' (came after the task had ended)' : ''}: ${e.text || ''}`),
    // frontend_protocol.py ScreenEvent: loopback viewer links of the agent's own screen; empty once closed
    screen: (s, e) => meta(s, { screen: e.state === 'closed' || !e.stream_url ? null : { title: e.title || 'Agent screen', state: e.state || '', url: e.url || '', stream_url: e.stream_url } }),
    // frontend_protocol.py SkillEvent
    skill: (s, e) => notice(s, 'skill', 'info', `Skill ${e.name || e.skill} ${e.version || ''} ${e.state || ''}`.replace(/\s+/g, ' ').trim()),
    // frontend_protocol.py HelperEvent; update_applied is bookkeeping, not news
    helper: (s, e) => e.event === 'update_applied' ? s : notice(s, 'helper', e.event === 'failed' ? 'error' : 'info',
        `Helper ${e.agent_id} ${e.event}${e.stopped_by === 'person' ? ' by you' : ''}${e.summary ? `: ${e.summary}` : ''}`, { agent_id: e.agent_id, session: e.session || '', state: e.state || '' }),
    // frontend_protocol.py ArtifactEvent (the journal copy has no preview)
    artifact: (s, e) => notice(s, 'artifact', 'info', `${e.caption || e.name}: ${e.path}`, { path: e.path || '', preview: e.preview || '' }),
    // controller.py:353-357, :372-376 (fields of the connection result)
    'connection.state_changed': (s, e) => notice(s, 'connection.state_changed', ['failed', 'offline'].includes(e.state) ? 'error' : 'info', e.error || e.message || '', { state: e.state || '' }),
    // remote.py:224-229
    'connection.lost': (s, e) => notice(s, 'connection.lost', 'error', e.message || ''),
    // remote.py:204-209
    'connection.restored': (s, e) => notice(s, 'connection.restored', 'info', '', { recovered_events: num(e.recovered_events, 0) }),
    'stream.reset': streamReset,
    // frontend_protocol.py:19-63; session.js:185-189
    manifest: (s, e) => e.mentions ? meta(s, { mentions: e.mentions }) : s,
    hello: (s, e) => meta(s, { hello: e, model: e.models?.fast || s.meta.model }),
    // event_stdio.py:204-218; session.js:190-197
    command_result: (s, e) => closeInputs(meta(e.name === 'memory' && e.ok !== true ? offerUndoAgain(s) : s, {
        command: { name: e.name || '', ok: e.ok === true, message: e.message || '' },
        ...(e.ok && e.effects && { hello: { ...s.meta.hello, ...e.effects }, model: e.effects.models?.fast || s.meta.model }),
    })),
    // frontend_protocol.py:300-334; input/output are summed, context is replaced (session.js:198-207)
    usage: (s, e) => meta(s, {
        usage: { input: s.meta.usage.input + (Number(e.input_tokens) || 0), output: s.meta.usage.output + (Number(e.output_tokens) || 0), calls: s.meta.usage.calls + 1 },
        context: { context_tokens: e.context_tokens, context_limit: e.context_limit || 0 },
        ...(e.model && { model: e.model }),
    }),
    context: (s, e) => meta(s, { context: { context_tokens: e.context_tokens, context_limit: e.context_limit || 0 } }),
    // frontend_protocol.py:98-117
    status: (s, e) => meta(s, { status: { user_message: e.user_message || '', status: e.status || '', step: e.step, plan_step: e.plan_step || '', is_error: e.is_error === true } }),
    // frontend_protocol.py:395-418; a session event without closed clears the closed state
    session: (s, e) => meta(s, { session: { session: e.session, has_checkpoint: e.has_checkpoint === true }, closed: e.closed ? e.closed_notice ?? '' : null }),
    // frontend_protocol.py:464-476: names its own session, which may not be the open one
    session_title: (s, e) => meta(s, { session_title: { session: e.session, title: e.title || '' } }),
    // frontend_protocol.py:447-461
    route: (s, e) => meta(s, { route: { role: e.role, source: e.source } }),
    // event_stdio.py:406, 528; session_events.py:356-359
    turn_end: (s, e) => endTurn(closeInputs(meta(s, { turn_end: { stopped_by_user: e.stopped_by_user === true } }))),
    // processes.py:348 (raw value; the sidebar state is derived elsewhere)
    'agent.state_changed': (s, e) => meta(s, { agent: { state: e.state ?? null, code: null } }),
    // processes.py:322
    'agent.process_exited': (s, e) => endTurn(closeInputs(meta(s, { agent: { state: null, code: num(e.code) } }))),
};

export function reduce(state, envelope) {
    const event = envelope?.event;
    if (!event || typeof event.type !== 'string') return state;
    const seq = Number.isInteger(envelope.seq) ? envelope.seq : null;
    if (seq !== null) {
        if (seq <= state.lastSeq) return state;
        state = { ...state, lastSeq: seq };
    }
    if (Object.hasOwn(HANDLERS, event.type)) return HANDLERS[event.type](state, event, envelope);
    if (DROPPED.has(event.type)) return state;
    const unknown = state.meta.unknown;
    return meta(state, { unknown: { ...unknown, [event.type]: (Object.hasOwn(unknown, event.type) ? unknown[event.type] : 0) + 1 } });
}
