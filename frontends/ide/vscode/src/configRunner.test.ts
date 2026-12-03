import assert from 'node:assert/strict';
import { test } from 'node:test';

import { runConfig } from './configRunner';

const says = (reply: object, code = 0) => ({ command: process.execPath, prefixArgs: ['-e', `console.log(${JSON.stringify(JSON.stringify(reply))});process.exitCode=${code}`, '--'] });
const exits = (code: number) => ({ command: process.execPath, prefixArgs: ['-e', `process.exitCode=${code}`, '--'] });
const core = says({ ok: true, from: 'core' });
const ask = (session?: { command: string; prefixArgs: string[] }) =>
    runConfig<{ ok: boolean; from?: string; error?: string }>({ ...core, ...(session ? { session } : {}) }, process.cwd(), ['--config-op', 'x'], '{}', 20_000);

test('a config request goes to the program first and to the core for what it cannot answer', async () => {
    assert.equal((await ask(says({ ok: true, from: 'program' }))).from, 'program');
    assert.equal((await ask(says({ ok: false, error: 'Bad key.' }, 1))).error, 'Bad key.');
    assert.equal((await ask(exits(3))).from, 'core');
    assert.equal((await ask(says({ ok: false, error: 'unrecognized arguments: --config-op' }, 1))).from, 'core');
    assert.equal((await ask({ command: '/no/such/kvist-session', prefixArgs: [] })).from, 'core');
    assert.equal((await ask()).from, 'core');
});
