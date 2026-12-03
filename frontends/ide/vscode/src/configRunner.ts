// `--config-op` / `--config-info`: the bundled native program answers in milliseconds instead of
// the frozen core unpacking itself; the core serves what the program hands back.
import { execFile } from 'child_process';
import type { CoreCommand } from '../../../tui/ink/core';

// The program's exit code for a request only the core serves, and what a program too old to
// serve config operations answers.
const SERVED_BY_CORE = 3;
const OUTDATED_PROGRAM = 'unrecognized arguments: --config-';

type Reply = { ok: boolean; error?: string };

export async function runConfig<T extends Reply>(command: CoreCommand, cwd: string, args: string[], stdin: string, timeout: number): Promise<T> {
    if (command.session) {
        const reply = await run<T>(command.session, cwd, args, stdin, timeout, true);
        if (reply && !reply.error?.startsWith(OUTDATED_PROGRAM)) {
            return reply;
        }
    }
    return (await run<T>(command, cwd, args, stdin, timeout, false)) as T;
}

// null only with `handBack`: this program is not the one to answer.
function run<T extends Reply>(command: CoreCommand, cwd: string, args: string[], stdin: string, timeout: number, handBack: boolean): Promise<T | null> {
    return new Promise((resolve) => {
        const child = execFile(
            command.command,
            [...command.prefixArgs, ...args],
            { cwd, timeout, maxBuffer: 64 * 1024 * 1024, windowsHide: true },
            (error, stdout) => {
                const code: unknown = error?.code;
                // A string code is a failure to start (ENOENT, EACCES, another architecture).
                if (handBack && (code === SERVED_BY_CORE || typeof code === 'string')) {
                    resolve(null);
                    return;
                }
                try {
                    resolve(JSON.parse(stdout.trim().split('\n').at(-1) ?? '') as T);
                } catch {
                    resolve({ ok: false, error: error?.message ?? 'Kvist returned an unreadable reply.' } as T);
                }
            }
        );
        // A program that hands a request back exits without reading it.
        child.stdin?.on('error', () => undefined);
        child.stdin?.end(stdin);
    });
}
