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
// Each submodule costs a few git processes; past this, git is told not to enter any.
const MAX_SUBMODULES = 500;
// So that a git that waits for something (an included pipe, say) does not hold the request for ever.
const GIT_TIMEOUT_MS = 60_000;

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
        execFile(command, ['-C', cwd, ...LOOK_ONLY, ...args], { encoding: 'utf8', env, maxBuffer, timeout: GIT_TIMEOUT_MS, windowsHide: true }, (error, stdout, stderr) => {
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
    const raw = await run(['config', scope, '--includes', '-z', '--name-only', '--get-regexp', '^filter\\.']);
    return raw.split('\0').filter(Boolean);
}

// git reads config.worktree only with this extension on; without it `config --worktree` may even refuse to run.
async function hasWorktreeConfig(run: Run): Promise<boolean> {
    return (await run(['config', '--local', '--bool', 'extensions.worktreeConfig'])).trim() === 'true';
}

// Bytes that are not UTF-8 are lost on the way here and back: what they name cannot be looked at or switched off.
const isMangled = (text: string) => text.includes('\uFFFD');

// Unpopulated means there is no .git. Any other failure (a path too long for us, say) may hide one git reaches.
function isPopulated(module: string): boolean {
    try {
        statSync(path.join(module, '.git'));
        return true;
    } catch (error) {
        const { code } = error as NodeJS.ErrnoException;
        if (code === 'ENOENT' || code === 'ENOTDIR') {
            return false;
        }
        throw error;
    }
}

// Status and diff run clean and process filters, in submodules too. Those the repositories' own configs define are
// blanked (`filters`); the person's global ones (Git LFS) keep working. When a submodule cannot be looked at, for
// whatever reason, git is told to enter none (`submodules`).
async function filtersOff(root: string): Promise<{ filters: string[]; submodules: string[] }> {
    const names = new Set<string>();
    // Adds the filter names that apply in `folder` and returns its submodules. Config and index are read from the git
    // dir that status and diff use there: core.worktree may put the top elsewhere, even into another repository.
    // `asSubmodule` is how git itself enters a submodule.
    const look = async (folder: string, asSubmodule: string[] = []) => {
        const run: Run = (args, maxBuffer) => runGit(root, folder, [...asSubmodule, ...args], maxBuffer);
        const [top, ...rest] = (await run(['rev-parse', '--show-toplevel'])).split('\n');
        const scopes = (await hasWorktreeConfig(run)) ? (['--local', '--worktree'] as const) : (['--local'] as const);
        for (const scope of scopes) {
            for (const key of await filterKeys(run, scope)) {
                const name = /^filter\.(.*)\.(?:clean|smudge|process|required)$/s.exec(key)?.[1];
                if (name === undefined) {
                    continue;
                }
                // `-c` splits at the first "=", so such a filter cannot be switched off.
                if (name.includes('=') || isMangled(name)) {
                    throw new Error(`The repository config defines a filter whose name cannot be switched off / Конфиг репозитория задаёт filter, имя которого нельзя отключить: ${name}`);
                }
                names.add(name);
            }
        }
        const index = await run(['ls-files', '-s', '-z', '--full-name', '--', ':/'], MAX_INDEX);
        // A line break in the top's own name leaves more than the last, empty, line.
        const unsure = isMangled(top) || rest.join('') !== '';
        return index
            .split('\0')
            .filter((entry) => entry.startsWith('160000 '))
            .map((entry) => ({ top, unsure, name: entry.slice(entry.indexOf('\t') + 1) }));
    };

    const queue = await look(root);
    let submodules: string[] = [];
    try {
        // By folder, not by git dir: includeIf "gitdir:" may give two folders of one git dir different filters.
        const seen = new Set<string>();
        for (let index = 0; index < queue.length; index += 1) {
            const { top, unsure, name } = queue[index];
            if (unsure || isMangled(name)) {
                throw new Error('unreadable submodule path');
            }
            const module = path.join(top, name);
            if (seen.has(module) || !isPopulated(module)) {
                continue;
            }
            if (seen.size === MAX_SUBMODULES) {
                throw new Error('too many submodules');
            }
            seen.add(module);
            queue.push(...(await look(module, ['--git-dir=.git'])));
        }
    } catch {
        // Not an error of the person's: the diff is still made, only without the changes inside submodules.
        submodules = ['--ignore-submodules=dirty'];
    }
    const filters = [...names].flatMap((name) =>
        ['clean=', 'smudge=', 'process=', 'required=false'].flatMap((setting) => ['-c', `filter.${name}.${setting}`]),
    );
    return { filters, submodules };
}

// Whatever diff.noprefix or diff.mnemonicPrefix say, the names are read as a/ and b/.
const PREFIXES = ['--src-prefix=a/', '--dst-prefix=b/'];

// The working tree against HEAD; "" when there is nothing to compare with.
export async function workingDiff(root: string): Promise<string> {
    const { filters, submodules } = await filtersOff(root);
    try {
        return await runGit(root, root, [...filters, 'diff', '--no-ext-diff', '--no-textconv', ...PREFIXES, ...submodules, '--binary', 'HEAD', '--']);
    } catch (error) {
        console.error('Failed to get diff:', error);
        return '';
    }
}
