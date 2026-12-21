import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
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
