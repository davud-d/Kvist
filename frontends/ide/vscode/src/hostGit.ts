import { execFile } from 'child_process';
import { accessSync, constants, existsSync, realpathSync, statSync } from 'fs';
import { devNull, homedir } from 'os';
import * as path from 'path';

// The opened folder may come from anywhere, and its repository config can name programs for git to run.
const LOOK_ONLY = [
    '-c', 'core.fsmonitor=false',
    '-c', `core.hooksPath=${devNull}`,
    '-c', 'log.showSignature=false',
    '-c', 'diff.submodule=short',
    '--no-pager',
];
const MAX_OUTPUT = 20 * 1024 * 1024;
const MAX_INDEX = 256 * 1024 * 1024;

function isInside(folder: string, target: string): boolean {
    const relative = path.relative(folder, target);
    return relative !== '..' && !relative.startsWith(`..${path.sep}`) && !path.isAbsolute(relative);
}

function realPath(target: string): string {
    try {
        return realpathSync(target);
    } catch {
        return path.resolve(target);
    }
}

function isProgram(file: string): boolean {
    try {
        accessSync(file, constants.X_OK);
    } catch {
        return false;
    }
    return statSync(file).isFile();
}

// git from a PATH without the opened folder's own directories (an activated project venv stands first there).
function hostGit(folder: string) {
    const root = realPath(folder);
    // A folder that holds the home folder holds the account's own programs, not a project's: PATH stays whole then.
    const wholeAccount = isInside(root, realPath(homedir()));
    const outside = (target: string) => wholeAccount || (!isInside(path.resolve(folder), target) && !isInside(root, realPath(target)));
    const key = Object.keys(process.env).find(name => process.platform === 'win32' && name.toUpperCase() === 'PATH') ?? 'PATH';
    // Windows allows an entry written in quotes.
    const unquoted = (entry: string) => (process.platform === 'win32' ? entry.replace(/^"(.*)"$/, '$1') : entry);
    const entries = (process.env[key] ?? '').split(path.delimiter).map(unquoted).filter(entry => path.isAbsolute(entry) && outside(entry));
    const name = process.platform === 'win32' ? 'git.exe' : 'git';
    const command = entries.map(entry => path.join(entry, name)).find(file => isProgram(file) && outside(file));
    if (!command) {
        throw new Error('spawn git ENOENT');
    }
    // A look fetches nothing: no transport is allowed, also for a git that predates GIT_NO_LAZY_FETCH.
    const env = { ...process.env, [key]: entries.join(path.delimiter), GIT_OPTIONAL_LOCKS: '0', GIT_NO_LAZY_FETCH: '1', GIT_ALLOW_PROTOCOL: '' };
    return { command, env };
}

// `opened` is the folder the person opened; `cwd` may be a submodule inside it.
function runGit(opened: string, cwd: string, args: string[], maxBuffer = MAX_OUTPUT): Promise<string> {
    return new Promise((resolve, reject) => {
        const { command, env } = hostGit(opened);
        execFile(command, ['-C', cwd, ...LOOK_ONLY, ...args], { encoding: 'utf8', env, maxBuffer, windowsHide: true }, (error, stdout, stderr) => {
            // 1 is how `config --get-regexp` says there is no such key.
            if (error && error.code !== 1) {
                reject(Object.assign(new Error(stderr.trim() || error.message), { code: error.code }));
                return;
            }
            resolve(stdout);
        });
    });
}

type Run = (args: string[], maxBuffer?: number) => Promise<string>;

async function filterKeys(run: Run, scope: '--local' | '--worktree'): Promise<string[]> {
    try {
        const raw = await run(['config', scope, '--includes', '-z', '--name-only', '--get-regexp', '^filter\\.']);
        return raw.split('\0').filter(Boolean);
    } catch (error) {
        // --worktree fails where git would not read a per-worktree config either.
        if (scope === '--worktree') {
            return [];
        }
        throw error;
    }
}

// A diff runs clean and process filters, in submodules too. Those the repositories' own configs define are
// blanked; the person's global ones (Git LFS) keep working.
async function filtersOff(root: string): Promise<string[]> {
    const keys = new Set<string>();
    const seen = new Set<string>();
    // Config and index are read from the git dir that diff uses in `folder`: core.worktree may put the top
    // elsewhere, even into another repository. `asSubmodule` is how git itself enters a submodule.
    const visit = async (folder: string, asSubmodule: string[] = []): Promise<void> => {
        const run: Run = (args, maxBuffer) => runGit(root, folder, [...asSubmodule, ...args], maxBuffer);
        let places: string;
        try {
            places = await run(['rev-parse', '--absolute-git-dir', '--show-toplevel']);
        } catch (error) {
            // git cannot work in such a submodule (its git folder is gone, say), so it runs none of its filters either.
            if (asSubmodule.length && (error as { code?: unknown }).code === 128) {
                return;
            }
            throw error;
        }
        // Submodules may share a git dir and still have tops of their own, with other submodules in them.
        if (seen.has(places)) {
            return;
        }
        seen.add(places);
        const [, top, ...rest] = places.split('\n');
        if (rest.join('')) {
            throw new Error('A folder name holds a line break / В имени папки есть перенос строки');
        }
        for (const scope of ['--local', '--worktree'] as const) {
            for (const key of await filterKeys(run, scope)) {
                keys.add(key);
            }
        }
        const index = await run(['ls-files', '-s', '-z', '--full-name', '--', ':/'], MAX_INDEX);
        for (const entry of index.split('\0')) {
            if (!entry.startsWith('160000 ')) {
                continue;
            }
            const module = path.join(top, entry.slice(entry.indexOf('\t') + 1));
            // An unpopulated submodule has no .git; git does not look into it.
            if (existsSync(path.join(module, '.git'))) {
                await visit(module, ['--git-dir=.git']);
            }
        }
    };
    await visit(root);

    const names = new Set<string>();
    for (const key of keys) {
        const match = /^filter\.(.*)\.(?:clean|smudge|process|required)$/s.exec(key);
        if (match) {
            names.add(match[1]);
        }
    }
    return [...names].flatMap(name => {
        // `-c` splits at the first "=", so such a filter cannot be switched off.
        if (name.includes('=')) {
            throw new Error(`The repository config defines a filter with "=" in its name / Конфиг репозитория задаёт filter с «=» в имени: ${name}`);
        }
        return ['clean=', 'smudge=', 'process=', 'required=false'].flatMap(setting => ['-c', `filter.${name}.${setting}`]);
    });
}

// The working tree against HEAD; "" when there is nothing to compare with.
export async function workingDiff(root: string): Promise<string> {
    const safe = await filtersOff(root);
    try {
        return await runGit(root, root, [...safe, 'diff', '--no-ext-diff', '--no-textconv', '--binary', 'HEAD', '--']);
    } catch (error) {
        console.error('Failed to get diff:', error);
        return '';
    }
}
