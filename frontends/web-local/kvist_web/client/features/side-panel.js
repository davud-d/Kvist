// The panel of `/btw`, docked above the input of the desktop client and of the phone page: a rule, the
// question, the answer as it arrives, Copy and Close. The stylesheet of each page draws it.
import { el, markdown } from '/assets/utils/ui.js';
import { createSides, isSideEvent, localized } from './btw.js';

const FOLLOW_PX = 40;

// The phone reaches the computer over plain http, where the browser offers no navigator.clipboard.
async function copyText(text) {
    if (navigator.clipboard) return navigator.clipboard.writeText(text);
    const field = el('textarea');
    field.value = text;
    document.body.append(field);
    field.select();
    const copied = document.execCommand('copy');
    field.remove();
    if (!copied) throw new Error('copy refused');
}

// selection(): the open session or null; send(selection, name, args) posts a command; words: the page's own
// labels {copy, close, copied, copyFailed, thinking, stopped, buttonClass}; toast(message) shows a notice.
export function createSidePanel(root, { selection, send, words, russian, toast }) {
    const sides = createSides(send);
    const question = el('span', 'btw-question'), body = el('div', 'btw-body');
    const button = label => {
        const node = el('button', words.buttonClass, label);
        node.type = 'button';
        return node;
    };
    const copy = button(words.copy), close = button(words.close);
    const head = el('div', 'btw-head');
    const line = el('p', 'btw-line');
    line.append(el('span', 'btw-command', '/btw '), question);
    head.append(line, copy, close);
    root.replaceChildren(head, body);

    let drawn = null, queued = false;
    const report = error => toast(error.message);

    function draw() {
        queued = false;
        const panel = sides.panel(selection());
        root.hidden = !panel;
        if (!panel) {
            drawn = null;
            return;
        }
        const follow = panel !== drawn || body.scrollHeight - body.scrollTop - body.clientHeight < FOLLOW_PX;
        const fresh = panel !== drawn;
        drawn = panel;
        question.textContent = panel.question;
        question.title = panel.question;
        copy.disabled = !panel.text;
        const text = el('div', 'message-body bubble');
        markdown(text, panel.text);
        body.replaceChildren(...(panel.text ? [text] : []));
        if (!panel.text && (panel.status === 'waiting' || panel.status === 'streaming')) body.append(el('p', 'btw-note btw-thinking', words.thinking));
        if (panel.status === 'failed') body.append(el('p', 'btw-note', localized(panel.reason, russian)));
        if (panel.status === 'stopped') body.append(el('p', 'btw-note', words.stopped));
        if (fresh) body.scrollTop = 0;
        else if (follow) body.scrollTop = body.scrollHeight;
    }

    // Deltas come many times a second; the panel is drawn once a frame.
    function paint() {
        if (queued) return;
        queued = true;
        requestAnimationFrame(draw);
    }

    function dismiss() {
        const current = selection();
        if (!current || !sides.panel(current)) return false;
        sides.close(current).catch(report);
        draw();
        return true;
    }

    copy.onclick = () => {
        const panel = sides.panel(selection());
        if (panel) copyText(panel.text).then(() => toast(words.copied), () => toast(words.copyFailed));
    };
    close.onclick = dismiss;

    return {
        paint,
        close: dismiss,
        ask(text) {
            const current = selection();
            if (!current) return false;
            sides.ask(current, text).catch(error => { report(error); paint(); });
            draw();
            return true;
        },
        // True when the envelope was the panel's alone and the page must not handle it.
        receive(envelope) {
            const outcome = sides.receive(envelope);
            if (outcome.notice) toast(localized(outcome.notice, russian));
            outcome.stopping?.catch(report);
            const own = isSideEvent(envelope.event);
            if (own || envelope.event.type === 'agent.process_exited') paint();
            return own;
        },
    };
}
