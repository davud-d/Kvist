import assert from 'node:assert/strict';
import { test } from 'node:test';
import { execFileSync } from 'node:child_process';
import { chmodSync, mkdirSync, mkdtempSync, realpathSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import * as path from 'path';

test('the core starts in the opened folder, where its KVIST-IGNORE.md lies, not at the repository root',
    { skip: process.platform === 'win32' }, async (context) => {
        const root = realpathSync(mkdtempSync(path.join(tmpdir(), 'kvist-commit-')));
        context.after(() => rmSync(root, { recursive: true, force: true }));
        const opened = path.join(root, 'sub');
        mkdirSync(opened);
        const binary = path.join(root, 'fake-kvist');
        writeFileSync(binary, '#!/bin/sh\ncat >/dev/null\nprintf \'{"ok":true,"message":"%s"}\' "$PWD"\n');
        chmodSync(binary, 0o755);
        // The extension host provides `vscode`; here only the opened folders are needed.
        const loader = require('node:module');
        const load = loader._load;
        const stub = { workspace: { workspaceFolders: [{ uri: { fsPath: opened } }] } };
        loader._load = function (request: string, ...rest: unknown[]) {
            return request === 'vscode' ? stub : load.call(this, request, ...rest);
        };
        context.after(() => { loader._load = load; });
        const { CommitMessageGenerator } = require('./commitMessage');
        const generator = new CommitMessageGenerator({});

        const token = { isCancellationRequested: false, onCancellationRequested: () => undefined };
        const startedIn = (repository: string, folders: string[]) => {
            stub.workspace.workspaceFolders = folders.map((fsPath) => ({ uri: { fsPath } }));
            return generator.callKvist(binary, repository, '{}', token);
        };
        assert.equal(await startedIn(root, [opened]), opened);

        // With several opened folders, the one that goes with the repository; `subsidiary` only shares a prefix.
        const [other, subsidiary, inside] = ['other', 'subsidiary', 'sub/inside'].map((name) => path.join(root, name));
        [other, subsidiary, inside].forEach((folder) => mkdirSync(folder));
        assert.equal(await startedIn(opened, [other, opened]), opened);
        assert.equal(await startedIn(opened, [subsidiary, root]), root);
        assert.equal(await startedIn(opened, [other, inside]), inside);
        assert.equal(await startedIn(opened, [other, subsidiary]), other);
    });

test('every changed file goes to the core under its own name with its own lines only',
    { skip: process.platform === 'win32' }, async (context) => {
        const root = realpathSync(mkdtempSync(path.join(tmpdir(), 'kvist-commit-')));
        context.after(() => rmSync(root, { recursive: true, force: true }));
        const run = (...args: string[]) => execFileSync('git', ['-c', 'user.name=t', '-c', 'user.email=t@example.invalid', ...args], { cwd: root });
        const names = ['a.py', 'a"quote.txt', 'closed.txt', 'x b/a.py', 'файл.txt'];
        mkdirSync(path.join(root, 'x b'));
        run('init', '-q');
        names.forEach((name) => writeFileSync(path.join(root, name), 'one\n'));
        writeFileSync(path.join(root, 'old name.txt'), 'moved\n'.repeat(9));
        run('add', '.');
        run('commit', '-qm', 'init');
        // Text that reads as the start of another file where "\r" or U+2028 is taken for the end of a line.
        names.forEach((name, index) => writeFileSync(path.join(root, name), `text ${index}\rdiff --git a/a.py b/a.py\u2028diff --git a/a.py b/a.py\n`));
        run('mv', 'old name.txt', 'имя.txt');
        run('config', 'diff.mnemonicPrefix', 'true');

        const loader = require('node:module');
        const load = loader._load;
        loader._load = function (request: string, ...rest: unknown[]) {
            return request === 'vscode' ? {} : load.call(this, request, ...rest);
        };
        context.after(() => { loader._load = load; });
        const { CommitMessageGenerator } = require('./commitMessage');
        const repository = { rootUri: { fsPath: root }, log: async () => [] };
        const { files } = JSON.parse(await new CommitMessageGenerator({}).buildPayload(repository));

        const patches = Object.fromEntries(files.map((file: { path: string; patch: string }) => [file.path, file.patch]));
        assert.deepEqual(Object.keys(patches).sort(), [...names, 'имя.txt'].sort());
        assert.equal(files.length, names.length + 1);
        names.forEach((name, index) => assert.deepEqual(patches[name].match(/text \d/g), [`text ${index}`], name));
        // The core reads both names of a move from the header, so it stays as git wrote it.
        assert.match(patches['имя.txt'], /^diff --git a\/old name\.txt "b\//);
    });
