// `/btw <question>` (UI_API.md section 7): what the person asked on the side, one panel per session. Pure:
// the panel itself is side-panel.js. Nothing here is part of the conversation.

const UNFINISHED = new Set(['waiting', 'streaming']);
const GONE = 'The agent process ended. / Процесс агента завершился.';

// Events that belong to the panel and to nothing else: no feed row, no busy state, no closed request.
export const isSideEvent = event => event.type === 'btw' || (event.type === 'command_result' && event.name === 'btw');
const keyOf = selection => [selection.serverId, selection.workspace, selection.session].join('\u0000');

// One half of the core's "English / Русский"; a slash of the text's own divides no languages.
export function localized(message, russian) {
    const parts = String(message ?? '').split(' / ');
    const half = parts.length / 2;
    const en = parts.slice(0, half).join(' / '), ru = parts.slice(half).join(' / ');
    if (!Number.isInteger(half) || /[а-яё]/i.test(en) || !/[а-яё]/i.test(ru)) return String(message ?? '');
    return russian ? ru : en;
}

export const createSlot = () => ({ panel: null, unstarted: 0, seen: new Set() });

// The id of an answer that is still being written and no longer wanted, else ''.
const unwanted = panel => (panel?.id && UNFINISHED.has(panel.status) ? panel.id : '');

export function ask(slot, question) {
    const stop = unwanted(slot.panel);
    slot.panel = { id: '', question, text: '', reason: '', status: 'waiting' };
    slot.unstarted++;
    return stop;
}

export function close(slot) {
    const stop = unwanted(slot.panel);
    slot.panel = null;
    return stop;
}

// The question never reached the program.
export function refused(slot) {
    if (slot.unstarted) slot.unstarted--;
    slot.panel = null;
}

function move(panel, state, text) {
    if (state === 'delta') {
        panel.text += text;
        panel.status = 'streaming';
        return;
    }
    if (state === 'done') panel.text = text;
    if (state === 'failed') panel.reason = text;
    panel.status = state;
}

// Folds a `btw` event, its `command_result` or the process's end into the slot.
// Returns {stop: id} for an answer to stop, {notice: message} for a refusal to show.
export function receive(slot, event) {
    const panel = slot.panel;
    if (event.type === 'agent.process_exited') {
        if (panel && UNFINISHED.has(panel.status)) move(panel, 'failed', GONE);
        slot.unstarted = 0;
        return {};
    }
    if (event.type === 'btw' && event.state === 'started') {
        // Asked by another window on the same session.
        if (!slot.unstarted) return {};
        slot.unstarted--;
        slot.seen.add(event.btw_id);
        // Answers start in the order asked: with questions still to start, this one was replaced.
        if (slot.unstarted || !panel) return { stop: event.btw_id };
        panel.id = event.btw_id;
        return {};
    }
    if (event.type === 'btw') {
        if (panel?.id === event.btw_id) move(panel, event.state, event.text);
        return {};
    }
    const id = event.effects?.btw_id || '';
    if (id && panel?.id === id) {
        // The lines before the result can be lost with a reconnect.
        if (UNFINISHED.has(panel.status)) move(panel, event.ok ? 'done' : event.message ? 'failed' : 'stopped', event.message);
        return {};
    }
    if (slot.seen.has(id)) return {};
    if (slot.unstarted) {
        // It ended without ever starting: a usage line, a missing program, an older server.
        slot.unstarted--;
        if (!slot.unstarted && panel && !panel.id) slot.panel = null;
        return event.ok ? {} : { notice: event.message };
    }
    // The program broke off after it had started: that result carries no id.
    if (!id && !event.ok && panel && UNFINISHED.has(panel.status)) move(panel, 'failed', event.message);
    return {};
}

// The slots of every session the page has asked in. send(selection, name, args) posts a command.
export function createSides(send) {
    const slots = new Map();
    const slotOf = selection => {
        const key = keyOf(selection);
        if (!slots.has(key)) slots.set(key, createSlot());
        return slots.get(key);
    };
    const stop = (selection, id) => send(selection, 'btw_stop', [id]);
    return {
        panel: selection => (selection ? slots.get(keyOf(selection))?.panel ?? null : null),
        ask(selection, question) {
            const slot = slotOf(selection);
            const old = ask(slot, question);
            const sent = old ? stop(selection, old).then(() => send(selection, 'btw', [question])) : send(selection, 'btw', [question]);
            return sent.catch(error => {
                refused(slot);
                throw error;
            });
        },
        close(selection) {
            const id = close(slotOf(selection));
            return id ? stop(selection, id) : Promise.resolve();
        },
        // Every live envelope, whichever session is open: an answer stays with the session that asked.
        receive(envelope) {
            const selection = { serverId: envelope.server_id, workspace: envelope.workspace, session: envelope.session };
            const slot = slots.get(keyOf(selection));
            if (!slot || !(isSideEvent(envelope.event) || envelope.event.type === 'agent.process_exited')) return {};
            const outcome = receive(slot, envelope.event);
            if (!outcome.stop) return outcome;
            return { stopping: stop(selection, outcome.stop) };
        },
    };
}
