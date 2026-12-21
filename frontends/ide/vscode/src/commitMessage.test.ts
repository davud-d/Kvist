import assert from 'node:assert/strict';
import { test } from 'node:test';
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
