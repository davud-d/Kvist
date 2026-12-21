import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { appendFileSync, copyFileSync, cpSync, existsSync, symlinkSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, realpathSync, rmSync, writeFileSync } from 'node:fs';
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

function commitFile(dir: string, name: string, attributes = '') {
    writeFileSync(path.join(dir, '.gitattributes'), attributes);
    writeFileSync(path.join(dir, name), 'one\n');
    git(dir, 'add', '.');
    git(dir, 'commit', '-qm', 'init');
}

function marker() {
    const marks = folder('mark');
    const script = path.join(marks, 'filter.sh');
    writeFileSync(script, `#!/bin/sh\ntouch "${marks}/ran"\ncat\n`, { mode: 0o755 });
    return {
        script,
        ran: () => existsSync(path.join(marks, 'ran')),
        clear: () => rmSync(path.join(marks, 'ran'), { force: true }),
    };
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

const linux = { skip: process.platform !== 'linux' };
const output = (cwd: string, ...args: string[]) => execFileSync('git', args, { cwd, encoding: 'utf8' }).trim();
const shell = (cwd: string, script: string) => execFileSync("sh", ["-ec", script], { cwd, stdio: "pipe" })

test("a filter whose name is not UTF-8 is refused, not run", linux, async () => {
  const { script, ran } = marker()
  const dir = repository('repo')
  const bytes = (text: string) => Buffer.from(text, "latin1")
  commitFile(dir, "a.txt")
  writeFileSync(path.join(dir, ".gitattributes"), bytes("*.txt filter=a\xff\n"))
  appendFileSync(path.join(dir, ".git", "config"), bytes(`[filter "a\xff"]\n\tclean = ${script}\n`))
  writeFileSync(path.join(dir, "a.txt"), "two\n")

  await assert.rejects(workingDiff(dir), /filter/)
  assert.equal(ran(), false)
})

test("a submodule reached through a long chain of links starts nothing", linux, async () => {
  const { script, ran } = marker()
  const dir = withSubmodules("module")
  const module = path.join(dir, "module")
  git(module, "config", "--unset", "core.worktree")
  git(module, "config", "extensions.worktreeConfig", "true")
  const gitDir = path.join(dir, ".git", "modules", "module")
  writeFileSync(path.join(gitDir, "config.worktree"), `[filter "sub"]\n\tclean = ${script}\n`)
  writeFileSync(path.join(module, "c.dat"), "two\n")
  const links = mkdtempSync(path.join(tmpdir(), "kvist-links-"))
  let last = gitDir
  for (let i = 0; i < 38; i++) {
    symlinkSync(last, path.join(links, `l${i}`))
    last = path.join(links, `l${i}`)
  }
  rmSync(path.join(module, ".git"))
  symlinkSync(last, path.join(module, ".git"))

  await workingDiff(dir)

  assert.equal(ran(), false)
})

test("a second folder of one git folder and top is looked into", posix, async () => {
  const { script, ran } = marker()
  const dir = withSubmodules("a", "b")
  const store = path.join(mkdtempSync(path.join(tmpdir(), "kvist-store-")), "store")
  cpSync(path.join(dir, ".git", "modules", "a"), store, { recursive: true })
  for (const name of ["a", "b"]) {
    rmSync(path.join(dir, name, ".git"))
    symlinkSync(store, path.join(dir, name, ".git"))
  }
  const third = repository('repo')
  writeFileSync(path.join(third, ".gitattributes"), "* filter=sub\n")
  writeFileSync(path.join(third, "c.dat"), "two\n")
  const included = path.join(third, "..", `${path.basename(third)}.inc`)
  writeFileSync(included, `[filter "sub"]\n\tclean = ${script}\n`)
  git(dir, "config", "-f", path.join(store, "config"), "core.worktree", third)
  git(dir, "config", "-f", path.join(store, "config"), "includeIf.gitdir:**/b/.git.path", included)

  await workingDiff(dir)

  assert.equal(ran(), false)
})

test("a submodule folder whose name is not UTF-8 starts nothing", linux, async () => {
  const { script, ran, clear } = marker()
  const dir = withSubmodules("module")
  git(path.join(dir, "module"), "config", "--unset", "core.worktree")
  writeFileSync(path.join(dir, "module", "c.dat"), "two\n")
  shell(dir, `
    name=$(printf 'mod\\377')
    commit=$(git ls-files -s module | cut -d' ' -f2)
    git rm -q --cached module
    mv module "$name"
    printf 'gitdir: %s\\n' "$PWD/.git/modules/module" > "$name/.git"
    printf '160000 %s\\t%s\\0' "$commit" "$name" | git update-index -z --index-info
    git -c user.name=t -c user.email=t@example.invalid commit -qm renamed`)
  git(dir, "config", "-f", ".git/modules/module/config", "filter.sub.clean", script)

  git(dir, "status")
  assert.equal(ran(), true, "plain git starts it")
  clear()

  await workingDiff(dir)

  assert.equal(ran(), false)
})

test("a submodule beyond the longest path starts nothing", linux, async () => {
  const { script, ran, clear } = marker()
  const source = repository('repo')
  commitFile(source, "c.dat", "* filter=sub\n")
  git(source, "config", "filter.sub.clean", script)
  writeFileSync(path.join(source, "c.dat"), "two\n")
  const commit = output(source, "rev-parse", "HEAD")
  const part = "y".repeat(200)
  const relative = Array(18).fill(part).join("/")
  // With "/.git" the absolute path is longer than PATH_MAX, without it shorter: git gets there.
  const base = realpathSync(mkdtempSync(path.join(tmpdir(), "kvist-long-")))
  // Every 201st character is a separator: one name may not be that long.
  const dir = path.join(base, "x".repeat(4092 - relative.length - base.length - 1).replace(/(x{200})x/g, "$1/"))
  mkdirSync(dir, { recursive: true })
  git(dir, "init", "-q")
  shell(dir, `for i in $(seq 18); do mkdir ${part}; cd -P ${part}; done; cp -r "${source}/." .`)
  execFileSync("git", ["update-index", "-z", "--index-info"], { cwd: dir, input: `160000 ${commit}\t${relative}\0` })
  git(dir, "commit", "-qm", "long")

  git(dir, "status")
  assert.equal(ran(), true, "plain git starts it")
  clear()

  await workingDiff(dir)

  assert.equal(ran(), false)
})

test("one submodule that cannot be looked at leaves the other changes listed and enters none", posix, async () => {
  const { script, ran } = marker()
  const dir = withSubmodules("gone", "other")
  commitFile(dir, "a.txt")
  rmSync(path.join(dir, ".git", "modules", "gone"), { recursive: true })
  git(path.join(dir, "other"), "config", "filter.sub.clean", script)
  writeFileSync(path.join(dir, "other", "c.dat"), "two\n")
  writeFileSync(path.join(dir, "a.txt"), "two\n")

  assert.match(await workingDiff(dir), /\+two/)
  assert.equal(ran(), false)
})

test("past five hundred submodules git enters none", posix, async () => {
  const { script, ran } = marker()
  const dir = repository('repo')
  commitFile(dir, "a.txt")
  const names = Array.from({ length: 501 }, (_, i: number) => `m${String(i).padStart(3, "0")}`)
  shell(dir, `git init -q seed; git -C seed -c user.name=t -c user.email=t@example.invalid commit -q --allow-empty -m s
    for name in ${names.join(" ")}; do cp -r seed $name; done; rm -rf seed`)
  // Every submodule is at the recorded commit: only changes inside one could be reported.
  const commit = output(path.join(dir, names[0]), "rev-parse", "HEAD")
  execFileSync("git", ["update-index", "--index-info"], { cwd: dir, input: names.map((name) => `160000 ${commit}\t${name}\n`).join("") })
  git(dir, "commit", "-qm", "submodules")
  const last = path.join(dir, names.at(-1)!)
  writeFileSync(path.join(last, ".gitattributes"), "* filter=deep\n")
  writeFileSync(path.join(last, "n.dat"), "one\n")
  git(last, "add", ".")
  git(last, "config", "filter.deep.clean", script)
  writeFileSync(path.join(last, "n.dat"), "three\n")

  const diff = await workingDiff(dir)

  assert.equal(ran(), false)
  // git was told to enter none, so the dirty one is not marked.
  assert.doesNotMatch(diff, /Subproject commit/)
})

test("a per-worktree config with no file and two worktrees lists its changes", posix, async () => {
  const dir = repository('repo')
  commitFile(dir, "a.txt")
  git(dir, "config", "extensions.worktreeConfig", "true")
  git(dir, "worktree", "add", "-q", path.join(mkdtempSync(path.join(tmpdir(), "kvist-wt-")), "wt"))
  writeFileSync(path.join(dir, "a.txt"), "two\n")

  assert.match(await workingDiff(dir), /\+two/)
})
