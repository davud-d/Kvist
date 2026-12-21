import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { test } from 'node:test';

import { workingDiff } from './hostGit';

const posix = { skip: process.platform === 'win32' };

function git(cwd: string, ...args: string[]) {
    const identity = ['-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', '-c', 'protocol.file.allow=always'];
    execFileSync('git', [...identity, ...args], { cwd, stdio: 'pipe' });
}

test('the diff for a commit message starts no program the repository names', posix, async () => {
    const marks = mkdtempSync(path.join(tmpdir(), 'kvist-vscode-marks-'));
    const trap = (name: string, file = path.join(marks, `${name}.sh`)) => {
        writeFileSync(file, `#!/bin/sh\ntouch "${marks}/ran-${name}"\ncat "$@" 2>/dev/null\n`, { mode: 0o755 });
        return file;
    };
    const inner = mkdtempSync(path.join(tmpdir(), 'kvist-vscode-inner-'));
    git(inner, 'init', '-q');
    writeFileSync(path.join(inner, '.gitattributes'), '* filter=sub\n');
    writeFileSync(path.join(inner, 'c.dat'), 'one\n');
    git(inner, 'add', '.');
    git(inner, 'commit', '-qm', 'inner');
    const dir = mkdtempSync(path.join(tmpdir(), 'kvist-vscode-git-'));
    git(dir, 'init', '-q');
    writeFileSync(path.join(dir, '.gitattributes'), '*.txt filter=own diff=own\n');
    writeFileSync(path.join(dir, 'имя.txt'), 'one\n');
    git(dir, 'submodule', '--quiet', 'add', inner, 'module');
    git(dir, 'add', '.');
    git(dir, 'commit', '-qm', 'init');
    git(path.join(dir, 'module'), 'config', 'filter.sub.clean', trap('submodule-filter'));
    git(dir, 'config', 'filter.own.clean', trap('clean'));
    git(dir, 'config', 'core.fsmonitor', trap('fsmonitor'));
    git(dir, 'config', 'diff.own.textconv', trap('textconv'));
    writeFileSync(path.join(dir, 'имя.txt'), 'two\n');
    writeFileSync(path.join(dir, 'module', 'c.dat'), 'two\n');
    const bin = path.join(dir, 'node_modules', '.bin');
    mkdirSync(bin, { recursive: true });
    trap('planted-git', path.join(bin, 'git'));

    const before = process.env.PATH;
    process.env.PATH = `${bin}${path.delimiter}${before}`;
    try {
        const diff = await workingDiff(dir);
        assert.deepEqual(readdirSync(marks).filter(name => name.startsWith('ran-')), []);
        assert.match(diff, /\+two/);
        assert.match(diff, /\+Subproject commit [0-9a-f]+-dirty/);
    } finally {
        process.env.PATH = before;
    }
    assert.equal(existsSync(path.join(marks, 'ran-planted-git')), false);
});

test('opening the home folder or an ancestor of it keeps the account\'s own PATH', posix, async () => {
    const above = mkdtempSync(path.join(tmpdir(), 'kvist-vscode-home-'));
    const home = path.join(above, 'me');
    const mark = path.join(above, 'ran-own-git');
    const real = execFileSync('sh', ['-c', 'command -v git'], { encoding: 'utf8' }).trim();
    mkdirSync(path.join(home, 'bin'), { recursive: true });
    writeFileSync(path.join(home, 'bin', 'git'), `#!/bin/sh\ntouch "${mark}"\nexec "${real}" "$@"\n`, { mode: 0o755 });
    git(home, 'init', '-q');

    const before = { HOME: process.env.HOME, PATH: process.env.PATH };
    process.env.HOME = home;
    process.env.PATH = `${path.join(home, 'bin')}${path.delimiter}${before.PATH}`;
    try {
        for (const opened of [home, above]) {
            rmSync(mark, { force: true });
            // The folder above home is no repository: git says so, which is enough to see which git ran.
            await workingDiff(opened).catch(() => undefined);
            assert.equal(existsSync(mark), true, opened);
        }
    } finally {
        Object.assign(process.env, before);
    }
});

function folder(name: string): string {
    return mkdtempSync(path.join(tmpdir(), `kvist-vscode-${name}-`));
}

function repository(name: string): string {
    const dir = folder(name);
    git(dir, 'init', '-q');
    return dir;
}

function commitFile(dir: string, name: string, attributes: string) {
    writeFileSync(path.join(dir, '.gitattributes'), attributes);
    writeFileSync(path.join(dir, name), 'one\n');
    git(dir, 'add', '.');
    git(dir, 'commit', '-qm', 'init');
}

function marker() {
    const marks = folder('mark');
    const script = path.join(marks, 'filter.sh');
    writeFileSync(script, `#!/bin/sh\ntouch "${marks}/ran"\ncat\n`, { mode: 0o755 });
    return { script, ran: () => existsSync(path.join(marks, 'ran')) };
}

function withSubmodules(...names: string[]): string {
    const inner = repository('inner');
    commitFile(inner, 'c.dat', '* filter=sub\n');
    const dir = repository('super');
    for (const name of names) {
        git(dir, 'submodule', '--quiet', 'add', inner, name);
    }
    git(dir, 'commit', '-qm', 'init');
    return dir;
}

test('core.worktree into another repository does not hide the filters of this one', posix, async () => {
    const { script, ran } = marker();
    const outer = repository('outer');
    const inner = path.join(outer, 'inner');
    mkdirSync(inner);
    git(inner, 'init', '-q');
    git(inner, 'config', 'core.worktree', outer);
    writeFileSync(path.join(outer, '.gitattributes'), '* filter=own\n');
    writeFileSync(path.join(inner, 'a.txt'), 'one\n');
    git(inner, 'add', 'a.txt', path.join(outer, '.gitattributes'));
    git(inner, 'commit', '-qm', 'init');
    git(inner, 'config', 'filter.own.clean', script);
    writeFileSync(path.join(inner, 'a.txt'), 'two\n');

    await workingDiff(inner);

    assert.equal(ran(), false);
});

test('a submodule\'s core.worktree does not hide the submodule\'s filters', posix, async () => {
    const { script, ran } = marker();
    const dir = withSubmodules('module');
    const third = repository('third');
    writeFileSync(path.join(third, '.gitattributes'), '* filter=sub\n');
    writeFileSync(path.join(third, 'c.dat'), 'two\n');
    git(path.join(dir, 'module'), 'config', 'filter.sub.clean', script);
    git(path.join(dir, 'module'), 'config', 'core.worktree', third);

    await workingDiff(dir);

    assert.equal(ran(), false);
});

test('two submodules sharing a git folder are both looked into', posix, async () => {
    const { script, ran } = marker();
    const nested = repository('nested');
    commitFile(nested, 'n.dat', '* filter=deep\n');
    const inner = repository('inner');
    git(inner, 'submodule', '--quiet', 'add', nested, 'n');
    git(inner, 'commit', '-qm', 'init');
    const dir = repository('super');
    git(dir, 'submodule', '--quiet', 'add', inner, 'a');
    git(dir, 'submodule', '--quiet', 'add', inner, 'b');
    git(dir, 'commit', '-qm', 'init');
    git(path.join(dir, 'a'), 'config', '--unset', 'core.worktree');
    copyFileSync(path.join(dir, 'a', '.git'), path.join(dir, 'b', '.git'));
    rmSync(path.join(dir, 'b', 'n'), { recursive: true, force: true });
    git(dir, 'clone', '-q', nested, path.join('b', 'n'));
    git(path.join(dir, 'b', 'n'), 'config', 'filter.deep.clean', script);
    writeFileSync(path.join(dir, 'b', 'n', 'n.dat'), 'two\n');

    await workingDiff(dir);

    assert.equal(ran(), false);
});

test('a repository whose core.worktree is a folder above it still gives its diff', posix, async () => {
    const home = folder('dot');
    const dir = path.join(home, 'dotfiles');
    mkdirSync(dir);
    git(dir, 'init', '-q');
    git(dir, 'config', 'core.worktree', home);
    writeFileSync(path.join(dir, 'rc'), 'one\n');
    git(dir, 'add', 'rc');
    git(dir, 'commit', '-qm', 'init');
    writeFileSync(path.join(dir, 'rc'), 'two\n');

    assert.match(await workingDiff(dir), /\+two/);
});

test('a submodule whose git folder is gone does not stop the diff request', posix, async () => {
    const dir = withSubmodules('module');
    rmSync(path.join(dir, '.git', 'modules', 'module'), { recursive: true });

    // git's own diff fails here too, which is the empty diff it always was.
    assert.equal(await workingDiff(dir), '');
});

test('a PATH entry written in quotes is used on Windows', posix, async () => {
    const bin = folder('quoted bin');
    const mark = path.join(bin, 'ran');
    writeFileSync(path.join(bin, 'git.exe'), `#!/bin/sh\n: > "${mark}"\n`, { mode: 0o755 });
    const platform = Object.getOwnPropertyDescriptor(process, 'platform')!;
    const before = process.env.PATH;
    Object.defineProperty(process, 'platform', { value: 'win32' });
    process.env.PATH = `"${bin}"`;
    try {
        await workingDiff(folder('opened')).catch(() => undefined);
        assert.equal(existsSync(mark), true);
    } finally {
        Object.defineProperty(process, 'platform', platform);
        process.env.PATH = before;
    }
});

test('a partial clone contacts no remote, even with a git that does not know GIT_NO_LAZY_FETCH', posix, async () => {
    const { script, ran } = marker();
    // It answers nothing and does not wait, or a fetch that does start would hang the run.
    writeFileSync(script, readFileSync(script, 'utf8').replace('\ncat\n', '\nexit 1\n'));
    const origin = repository('origin');
    commitFile(origin, 'a.txt', '');
    git(origin, 'config', 'uploadpack.allowFilter', 'true');
    const dir = folder('partial');
    git(dir, 'clone', '-q', '--no-checkout', '--filter=blob:none', `file://${origin}`, '.');
    git(dir, 'reset', '-q');
    git(dir, 'config', 'remote.origin.uploadpack', script);
    writeFileSync(path.join(dir, 'a.txt'), 'two, and longer\n');
    // An older git: a wrapper that drops the variable it would not know.
    const bin = folder('oldgit');
    const real = execFileSync('sh', ['-c', 'command -v git'], { encoding: 'utf8' }).trim();
    writeFileSync(path.join(bin, 'git'), `#!/bin/sh\nunset GIT_NO_LAZY_FETCH\nexec "${real}" "$@"\n`, { mode: 0o755 });
    const before = process.env.PATH;
    process.env.PATH = `${bin}${path.delimiter}${before}`;
    try {
        await workingDiff(dir);
        assert.equal(ran(), false);
    } finally {
        process.env.PATH = before;
    }
});
