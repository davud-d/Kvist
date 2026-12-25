import { api } from "/assets/utils/api.js";
import { state, serverOf, sessionOf, update, keyOf, busy, stateLabel, execution } from "/assets/state/store.js";
import { $, el, markdown, toast } from "/assets/utils/ui.js";
import { renderInspector, scheduleInspector } from "/assets/features/views.js";
import { configuredModel, modelName } from '/assets/features/configuration.js';
import { initialState, reduce, reducesLive, LATE_LINE_READS_MS } from '/assets/features/blocks.js';
import { createFeed } from '/assets/features/feed.js';
import { appear, canAnimate } from '/assets/utils/motion.js';
import { renderPending } from '/assets/features/pending.js';
import { answerSummary } from '/assets/features/format.js';
export { renderInspector } from "/assets/features/views.js";
const conversation = document.querySelector("#conversation"), empty = document.querySelector("#empty-state");
const composer = document.querySelector("#composer"), pending = document.querySelector("#pending-input");
// The input's parts are kept as references: a closed session takes them out of the DOM (see showClosed).
const prompt = document.querySelector("#prompt"), sendButton = document.querySelector("#send-button");
const modelLabel = document.querySelector("#model-label");
const slot = document.querySelector("#composer-slot"), hint = document.querySelector(".composer-hint");
const title = document.querySelector("#session-title"), path = document.querySelector("#session-path"), server = document.querySelector("#session-server");
const neighborsLabel = document.querySelector("#neighbors-label");
const agentState = document.querySelector("#agent-state"), stop = document.querySelector("#stop-agent"), pauseButton = document.querySelector("#pause-agent");
const screenPreview = document.querySelector("#screen-preview"), screenImage = document.querySelector("#screen-preview-image");
const screenTitle = document.querySelector("#screen-preview-title"), screenState = document.querySelector("#screen-preview-state"), screenOpen = document.querySelector("#screen-preview-open");
// The open session's feed: the reducer state is the single source of what the conversation shows. Retry on a
// "Not sent" message is handled by app.js, which owns the sending.
const feedOptions = {
    onRetry: block => document.dispatchEvent(new CustomEvent('kvist:retry-send', { detail: { localId: block.localId, text: block.text } })),
    onUndo: block => undoRemembered(block),
};
export const currentMentions = () => feedState.meta.mentions;
let feedState = initialState(), feed = createFeed(conversation, feedOptions);
let selectionGeneration = 0;
let activeRecovery = null;
function sameSelection(left, right) {
    return Boolean(left && right && left.serverId === right.serverId && left.workspace === right.workspace && left.session === right.session);
}
export function selectionSnapshot() {
    return state.selected ? { selection: { ...state.selected }, generation: selectionGeneration } : null;
}
export function isCurrentSelection(snapshot) {
    return Boolean(snapshot && snapshot.generation === selectionGeneration && sameSelection(snapshot.selection, state.selected));
}
function currentSelectionMatches(selection, generation) {
    return generation === selectionGeneration && sameSelection(selection, state.selected);
}
// A closed session has no input: the banner takes the place of the field and its hint, at the same size
// (the slot keeps the height the input had), and the status line below stays. The unsent draft stays in
// state.drafts under this session's key; it is never carried into the next session.
const banner = el('div', 'closed-banner'), newButton = el('button', 'closed-new', 'New session');
banner.setAttribute('role', 'status');
newButton.type = 'button';
newButton.onclick = () => document.dispatchEvent(new Event('kvist:new-session'));
// A held Enter would repeat the click; one press is one new session.
newButton.addEventListener('keydown', event => { if (event.key === 'Enter' && event.repeat)
    event.preventDefault(); });
banner.append(el('span', 'closed-text', 'This conversation has ended'), newButton);
let closedShown = false;
function focusBanner() {
    if (closedShown && !document.querySelector('.overlay:not([hidden])'))
        newButton.focus();
}
function showClosed(closed, animate = false) {
    if (closed === closedShown)
        return;
    closedShown = closed;
    if (!closed) {
        slot.style.minHeight = '';
        slot.replaceChildren(composer, hint);
        return;
    }
    const height = slot.getBoundingClientRect().height, field = composer.getBoundingClientRect().height;
    if (height > 0)
        slot.style.minHeight = `${height}px`;
    banner.style.minHeight = field > 0 ? `${field}px` : '';
    slot.replaceChildren(banner);
    if (animate)
        appear(banner);
    focusBanner();
}
// feedReady is false from the moment a session starts opening until its first draw: what is painted before
// that is the restored session, not something that arrived live, and nothing in it appears.
let followTail = true, paintFrame = 0, feedReady = false;
function paintFeed(live = true) {
    feed.render(feedState, { live: live && feedReady });
    showClosed(feedState.meta.closed !== null, live && feedReady);
    showScreen(feedState.meta.screen);
    showTaskState(feedState.meta.task_state);
    showNeighbors(feedState.meta.neighbors);
    if (conversation.children.length)
        empty.hidden = true;
}
// The feed container of a session that has just been drawn and scrolled to its end fades in (and so does the
// empty state when there is no feed); a quick switch cancels the animations still running. The container does
// not rise: with the 6px rise the longest frame of a switch to 300 tool rows was 66.6 ms in three runs of eight,
// over the 50 ms line, so only the opacity stays.
let feedAnimations = [];
function revealContent() {
    for (const animation of feedAnimations)
        animation?.cancel();
    feedAnimations = [appear(conversation), empty.hidden ? null : appear(empty)];
}
// Following the end of the feed. Within FOLLOW_PX of the bottom it stays at its end as content arrives: a new
// row scrolls there smoothly, the growth of a streaming row instantly (a smooth scroll per chunk would lag
// behind the text). Higher up the feed does not move and the "Jump to latest" button shows. `autoScroll` marks a
// smooth scroll this client started, which must not be mistaken for the person scrolling away.
const FOLLOW_PX = 80;
let autoScroll = false, drawnRows = 0;
const gapToEnd = () => conversation.scrollHeight - conversation.scrollTop - conversation.clientHeight;
function scrollToEnd(smooth) {
    autoScroll = smooth && canAnimate() && gapToEnd() > 1;
    if (autoScroll)
        conversation.scrollTo({ top: conversation.scrollHeight, behavior: 'smooth' });
    else
        conversation.scrollTop = conversation.scrollHeight;
}
function queuePaint() {
    if (paintFrame)
        return;
    paintFrame = requestAnimationFrame(() => {
        paintFrame = 0;
        paintFeed();
        const rows = conversation.children.length, added = rows !== drawnRows;
        drawnRows = rows;
        if (followTail)
            scrollToEnd(added);
        showJump(!followTail);
    });
}
// "Jump to latest" fades in and rises 4px (it is centred by its own translateX).
function showJump(visible) {
    const button = $('#jump-latest');
    if (button.hidden === !visible)
        return;
    button.hidden = !visible;
    if (visible)
        appear(button, { rise: 4, translate: 'translateX(-50%)' });
}
// A message the person sends is in the feed at once, as "sending", and the journal's record of it merges into
// that block later (blocks.js). While the session is still opening there is no feed to put it in: null, and the
// message shows up when the journal has it.
let echoCount = 0;
export function echoSent(text) {
    if (!feedReady)
        return null;
    const localId = `local-${++echoCount}`;
    feedState = reduce(feedState, { event: { type: 'client.user_sent', local_id: localId, text } });
    followTail = true;
    paintFeed();
    drawnRows = conversation.children.length;
    scrollToEnd(true);
    return localId;
}
// change: 'failed' (refused: "Not sent" with Retry), 'retry' (sending again) or 'unsent' (never started).
export function changeEcho(localId, change) {
    feedState = reduce(feedState, { event: { type: `client.user_${change}`, local_id: localId } });
    queuePaint();
}
function undoRemembered(block) {
    const snapshot = selectionSnapshot();
    if (!snapshot)
        return;
    feedState = reduce(feedState, { event: { type: 'client.undo_asked', line_id: block.lineId } });
    queuePaint();
    api.control(snapshot.selection, 'undo_remembered', { line_id: block.lineId }).catch(error => {
        toast(error.message);
        if (!isCurrentSelection(snapshot))
            return;
        feedState = reduce(feedState, { event: { type: 'client.undo_failed' } });
        queuePaint();
    });
}
// Header line under the title: the workspace path, and the server's name beside it unless it is the local one.
export function showPlace(serverId, workspace) {
    const entry = serverId === 'local' ? null : serverOf(serverId);
    path.textContent = workspace;
    $('#empty-title').textContent = `What should Kvist do in ${workspace.split(/[\\/]/).filter(Boolean).pop() || workspace}?`;
    server.hidden = !entry;
    server.textContent = entry ? entry.server.name : '';
}
export function renderMetadata() {
    modelLabel.textContent = modelName(state.model || configuredModel());
    document.dispatchEvent(new CustomEvent('kvist:configuration'));
    const c = state.context;
    $('#context-button').hidden = !c?.context_limit;
    $('#context-button').textContent = c?.context_limit ? `Context ${Math.round(c.context_tokens / c.context_limit * 100)}%` : '';
    $('#context-button').title = c ? `${c.context_tokens.toLocaleString()} / ${c.context_limit?.toLocaleString() || 'unknown'} tokens` : 'Context has not been reported yet';
}
function rememberEvent(event) {
    // A compliant producer never includes a secret's existing value, but keep
    // browser state safe if an older/third-party producer gets that wrong.
    const value = event.type === "input_request" && event.kind === "secret" ? { ...event, current_value: "" } : event;
    // The reducer takes these live and again from the journal; no view reads them.
    if (['stream_chunk', 'job_output', 'context', 'status', 'reasoning_chunk', 'stream_start', 'reasoning_start', 'reasoning_commit'].includes(event.type))
        return;
    if (event.type === 'action_output') {
        const previous = state.events.findLastIndex(e => e.type === 'action_output' && e.call_id === event.call_id && e.step === event.step);
        if (previous >= 0) {
            state.events[previous] = value;
            return;
        }
    }
    state.events.push(value);
    if (state.events.length > 3000)
        state.events.splice(0, state.events.length - 3000);
}
function reconcileAgentState(event) {
    const kind = event.type;
    if (kind === "agent.state_changed" && typeof event.state === "string") {
        setAgentState(event.state);
    }
    else if (["status", "step", "live_start", "stream_start", "stream_chunk"].includes(kind)) {
        setAgentState("running");
    }
    else if (kind === "input_request") {
        setAgentState("waiting_for_user");
    }
    else if (kind === "input_closed") {
        hidePending();
        setAgentState("running");
    }
    else if (kind === 'command_result') {
        hidePending();
        setAgentState('idle');
    }
    else if (kind === "turn_end") {
        hidePending();
        setAgentState(event.stopped_by_user ? "stopped" : "finished");
    }
    else if (kind === "error") {
        hidePending();
        setAgentState("failed");
    }
    else if (kind === "agent.process_exited") {
        hidePending();
        setAgentState(Number(event.code) === 0 ? "finished" : "failed");
    }
}
// envelope: {seq?, ts?} of the journal record the event came from; a live event has neither seq nor
// a journal copy yet, so the reducer never deduplicates it.
export function applyEvent(event, { initial = false, durableReplay = false, seq, ts } = {}) {
    if (!event || typeof event.type !== "string")
        return;
    const kind = event.type;
    rememberEvent(event);
    feedState = reduce(feedState, { ...(seq != null && { seq }), ...(ts != null && { ts }), event });
    if (kind === 'hello') {
        state.hello = event;
        state.model = event.models?.fast || state.model;
        renderMetadata();
    }
    else if (kind === 'command_result') {
        if (event.ok && event.effects) {
            state.hello = { ...state.hello, ...event.effects };
            state.model = event.effects.models?.fast || state.model;
            renderMetadata();
        }
        if (!initial && !durableReplay) {
            toast(event.message || (event.ok ? 'Configuration updated' : 'Configuration change failed'), !event.ok);
            document.dispatchEvent(new CustomEvent('kvist:command-result', { detail: event }));
        }
    }
    else if (kind === 'usage') {
        state.usage.input += Number(event.input_tokens) || 0;
        state.usage.output += Number(event.output_tokens) || 0;
        state.usage.calls++;
        state.context = event;
        if (event.model)
            state.model = event.model;
        if (event.model_name)
            state.modelNames[event.model] = event.model_name;
        renderMetadata();
    }
    else if (kind === 'context') {
        state.context = event;
        renderMetadata();
    }
    else if (kind === "input_request" && !initial)
        showPending(event);
    else if (kind === 'turn_end')
        hidePending();
    if (!initial)
        reconcileAgentState(event);
    // Streamed text and replayed records are painted once per frame; everything else shows at once.
    if (!initial && kind !== 'stream_chunk' && !durableReplay)
        paintFeed();
    if (!initial)
        queuePaint();
    scheduleInspector();
}
export async function openSession(serverId, workspace, session) {
    if (state.selected)
        state.drafts.set(keyOf(state.selected), prompt.value);
    const generation = ++selectionGeneration;
    feedReady = false;
    for (const animation of feedAnimations)
        animation?.cancel();
    update(s => { s.selected = { serverId, workspace, session }; s.events = []; s.eventSeq = 0; s.diffReport = ""; s.usage = { input: 0, output: 0, calls: 0 }; s.context = null; s.model = ""; s.hello = null; });
    feedState = initialState();
    feed.destroy();
    feed = createFeed(conversation, feedOptions);
    followTail = true;
    conversation.replaceChildren();
    empty.hidden = true;
    prompt.value = state.drafts.get(keyOf(state.selected)) || '';
    prompt.dispatchEvent(new Event('input'));
    state.hello = state.modelInfo.get(keyOf(state.selected)) || null;
    state.model = state.hello?.models?.fast || '';
    renderMetadata();
    conversation.hidden = false;
    composer.hidden = false;
    hidePending();
    const item = sessionOf();
    // Navigation already knows a closed session; the history page confirms it, so the banner is there before the feed is.
    if (item?.closed === true)
        feedState = reduce(feedState, { event: { type: 'client.session_closed' } });
    showClosed(feedState.meta.closed !== null);
    title.textContent = item?.title || session;
    showPlace(serverId, workspace);
    setAgentState(item?.execution);
    const selection = { serverId, workspace, session };
    $('#history-status').hidden = false;
    $('#history-status').textContent = 'Loading conversation…';
    try {
        await replayDurable(selection, generation, { initial: true });
    }
    catch (error) {
        if (!currentSelectionMatches(selection, generation))
            return false;
        $('#history-status').textContent = 'Could not load conversation. ';
        const retry = el('button', 'quiet-button', 'Retry');
        retry.onclick = () => openSession(serverId, workspace, session).catch(error => toast(error.message, true));
        $('#history-status').append(retry);
        throw error;
    }
    if (!currentSelectionMatches(selection, generation))
        return false;
    $('#history-status').hidden = true;
    paintFeed(false);
    empty.hidden = conversation.children.length > 0;
    const latest = sessionOf();
    setAgentState(latest?.execution || 'idle');
    hidePending();
    if (latest?.pending_input && latest.execution === 'waiting_for_user')
        showPending(latest.pending_input);
    scrollToEnd(false);
    drawnRows = conversation.children.length;
    feedReady = true;
    // The first session opens while #app is hidden; revealFeed() shows it once the app is.
    if (!$('#app').hidden)
        revealContent();
    renderInspector();
    scheduleRead();
    return true;
}
// The first session opens while the app is still hidden, where nothing has a size: the feed is placed at its
// end and the banner takes the focus once the app is shown.
export function revealFeed() {
    conversation.scrollTop = conversation.scrollHeight;
    focusBanner();
    revealContent();
}
export async function recoverSelected() {
    const snapshot = selectionSnapshot();
    if (!snapshot)
        return;
    const { selection, generation } = snapshot;
    const key = `${keyOf(selection)}:${generation}`;
    if (activeRecovery?.key === key) {
        // A live durable envelope can arrive after the in-flight history snapshot
        // was taken. Drain once more before settling so its journal cursor cannot
        // be stranded behind the event that woke us.
        activeRecovery.dirty = true;
        return activeRecovery.promise;
    }
    const recovery = { key, dirty: false, promise: null };
    const promise = (async () => {
        let recovered = 0;
        do {
            recovery.dirty = false;
            recovered += await replayDurable(selection, generation);
        } while (recovery.dirty && currentSelectionMatches(selection, generation));
        if (recovered && currentSelectionMatches(selection, generation))
            scheduleRead();
        return recovered;
    })().finally(() => {
        if (activeRecovery?.promise === promise)
            activeRecovery = null;
    });
    recovery.promise = promise;
    activeRecovery = recovery;
    return promise;
}
async function replayDurable(selection, generation, options = {}) {
    let cursor = state.eventSeq, count = 0;
    while (true) {
        const history = await api.history(selection, cursor, 1000);
        if (!currentSelectionMatches(selection, generation))
            return count;
        for (const record of history.events || []) {
            if (record.seq <= state.eventSeq)
                continue;
            state.eventSeq = record.seq;
            cursor = record.seq;
            count += 1;
            applyEvent(record.event, { ...options, durableReplay: true, seq: record.seq, ts: record.ts });
        }
        // The history page says so even when the journal lost the session_ended record to its size cap.
        if (history.closed === true && feedState.meta.closed === null) {
            feedState = reduce(feedState, { event: { type: 'client.session_closed' } });
            queuePaint();
        }
        if (!history.has_more || !(history.events || []).length)
            return count;
    }
}
export function applyLive(envelope) {
    if (envelope?.event?.type === 'hello')
        state.modelInfo.set(keyOf({ serverId: envelope.server_id, workspace: envelope.workspace, session: envelope.session }), envelope.event);
    if (!state.selected || !envelope || !envelope.event)
        return;
    const selected = state.selected;
    if (envelope.server_id !== selected.serverId || envelope.workspace !== selected.workspace || envelope.session !== selected.session)
        return;
    const event = envelope.event;
    const durable = envelope.durable === true;
    // stream_start reserves one row so transient cumulative chunks can be painted immediately.
    // Its later durable replay moves that row into journal order (reducer, by stream_id).
    if (reducesLive(envelope))
        applyEvent(event, { ts: envelope.ts });
    else
        reconcileAgentState(event);
    if (durable)
        recoverSelected().catch(() => { });
    if (event.type === 'turn_end') {
        for (const delay of LATE_LINE_READS_MS)
            setTimeout(() => recoverSelected().catch(() => { }), delay);
    }
}
// The broker epoch changed or a remote connection dropped live events: open streams cannot be
// continued from deltas until a snapshot or the commit arrives (reducer, stream.reset).
export function resetLive() {
    feedState = reduce(feedState, { event: { type: 'stream.reset' } });
}
// A navigation refresh newer than everything the feed has seen shows no pending request:
// inputs the journal never closed (no answer record) are over.
export function closeStaleInputs(lastEventId) {
    if (lastEventId < feedState.lastSeq)
        return;
    feedState = reduce(feedState, { event: { type: 'client.inputs_closed' } });
    queuePaint();
}
// The status line names only the state that needs the person: the sidebar indicators carry the rest.
export function setAgentState(value) {
    const stateValue = execution(value), waiting = stateValue === 'waiting_for_user';
    state.execution = stateValue;
    agentState.hidden = !waiting;
    agentState.textContent = waiting ? stateLabel(stateValue) : '';
    agentState.dataset.state = stateValue;
    const wasBusy = !stop.hidden;
    stop.hidden = !busy(stateValue);
    pauseButton.hidden = !busy(stateValue);
    sendButton.hidden = busy(stateValue);
    // The control that takes the place fades in; the one that leaves is gone at once.
    if (feedReady && busy(stateValue) !== wasBusy)
        appear(busy(stateValue) ? stop : sendButton, { duration: '--dur-fast' });
    prompt.placeholder = busy(stateValue) ? 'Draft your next message…' : 'Message Kvist, or type / for commands';
}
// The agent's own screen, from Kvist's loopback viewer on the machine that runs the agent. A remote
// agent's viewer is on the remote machine, so its link opens only there.
function showScreen(screen) {
    if (!screen) {
        if (!screenPreview.hidden) {
            screenPreview.hidden = true;
            screenImage.removeAttribute('src');
        }
        return;
    }
    const remote = state.selected?.serverId && state.selected.serverId !== 'local';
    screenTitle.textContent = screen.title;
    screenState.textContent = remote ? 'on the remote machine' : screen.state;
    screenState.dataset.state = screen.state;
    screenOpen.href = remote ? '#' : screen.url;
    screenOpen.hidden = remote;
    if (!remote && screenImage.getAttribute('src') !== screen.stream_url)
        screenImage.src = screen.stream_url;
    screenPreview.hidden = false;
}
// "pause_requested" is shown until the core reports "paused": the agent may still be finishing a step.
function showNeighbors({ count, overlap }) {
    neighborsLabel.hidden = count === 0;
    neighborsLabel.textContent = count === 0 ? '' : `${count} nearby${overlap ? `, ${overlap} in the same files` : ''}`;
}
function showTaskState(value) {
    pauseButton.disabled = value === 'pause_requested' || value === 'paused';
    pauseButton.textContent = value === 'pause_requested' ? 'Pausing…' : 'Pause';
}
export function requestPause() {
    const snapshot = selectionSnapshot();
    if (!snapshot || pauseButton.hidden || pauseButton.disabled)
        return;
    pauseButton.disabled = true;
    api.control(snapshot.selection, 'pause').catch(error => { pauseButton.disabled = false; toast(error.message); });
}
pauseButton.onclick = requestPause;
// Removing the controls with the panel also removes what the person typed into them, a secret included.
function hidePending() {
    pending.hidden = true;
    pending.replaceChildren();
}
function showPending(event) {
    const first = renderPending(pending, event, response => respond(event, response));
    const shown = !pending.hidden;
    pending.hidden = false;
    if (feedReady && !shown)
        appear(pending, { rise: 8 });
    queueMicrotask(() => {
        // A person who is typing a message keeps the focus; the panel waits for Tab.
        if (document.querySelector('.overlay:not([hidden])') || (document.activeElement === prompt && prompt.value))
            return;
        // Deny is always in view; scrolling to it would hide what the question is about.
        first.focus({ preventScroll: event.kind === 'confirm' });
    });
}
async function respond(event, response) {
    const snapshot = selectionSnapshot();
    if (!snapshot)
        return;
    const controls = () => pending.querySelectorAll('button, input');
    for (const control of controls())
        control.disabled = true;
    try {
        await api.respond(snapshot.selection, { request_id: event.request_id, ...response });
    }
    catch (error) {
        toast(error.message, true);
        if (isCurrentSelection(snapshot))
            for (const control of controls())
                control.disabled = false;
        return;
    }
    if (!isCurrentSelection(snapshot))
        return;
    feedState = reduce(feedState, { event: { type: 'client.input_answered', request_id: event.request_id, summary: answerSummary(event, response) } });
    queuePaint();
    hidePending();
    setAgentState("running");
}
let readTimer;
export function scheduleRead() {
    clearTimeout(readTimer);
    const snapshot = selectionSnapshot();
    if (!snapshot || state.eventSeq < 1 || !canRead())
        return;
    const cursor = state.eventSeq;
    readTimer = setTimeout(async () => {
        if (!isCurrentSelection(snapshot) || !canRead())
            return;
        try {
            await api.markRead(snapshot.selection, cursor);
            if (isCurrentSelection(snapshot))
                document.dispatchEvent(new CustomEvent('kvist:navigation-refresh'));
        }
        catch (_) { /* Navigation keeps the authoritative unread cursor. */ }
    }, 1400);
}
function canRead() { return !document.hidden && $('#history-status').hidden && !document.querySelector('.overlay:not([hidden])') && conversation.scrollHeight - conversation.scrollTop - conversation.clientHeight < 60; }
conversation.addEventListener('scroll', () => {
    if (autoScroll)
        autoScroll = gapToEnd() > 1;
    else
        followTail = gapToEnd() <= FOLLOW_PX;
    showJump(!followTail);
    scheduleRead();
}, { passive: true });
// A skipped message (content-visibility: auto) is 80px in the estimate, so the end a smooth scroll was aimed at
// can be nearer than the real one; if the feed is still being followed, it finishes the way instantly. Only a
// scroll this client started is finished: the end of the person's own scroll never moves the feed.
conversation.addEventListener('scrollend', () => {
    const ours = autoScroll;
    autoScroll = false;
    if (ours && followTail && gapToEnd() > 1)
        scrollToEnd(false);
});
// The person taking the scroll over (wheel, touch, keys) ends the smooth scroll this client started.
for (const type of ['wheel', 'touchstart', 'keydown'])
    conversation.addEventListener(type, () => { autoScroll = false; }, { passive: true });
$('#jump-latest').onclick = () => { followTail = true; scrollToEnd(true); showJump(false); scheduleRead(); };
document.addEventListener('visibilitychange', scheduleRead);
document.addEventListener('kvist:overlay', scheduleRead);
export async function loadDiff() {
    const snapshot = selectionSnapshot();
    if (!snapshot)
        return;
    state.diffLoading = true;
    state.diffError = '';
    renderInspector();
    let result;
    try {
        result = await api.changes(snapshot.selection);
    }
    catch (error) {
        if (isCurrentSelection(snapshot)) {
            state.diffError = error.message;
            state.diffLoading = false;
            renderInspector();
        }
        return;
    }
    if (!isCurrentSelection(snapshot))
        return;
    state.diffLoading = false;
    state.diffReport = result.report || "No diff is available yet.";
    if (state.inspectorTab === "diff")
        renderInspector();
}
