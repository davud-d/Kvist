const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const [version, assets, output] = process.argv.slice(2);
const name = '@davud-d/kvist';
const optionalDependencies = {};
const platforms = {
  linux: ['x64', 'arm64'],
  darwin: ['x64', 'arm64'],
  win32: ['x64'],
  android: ['arm64'],
};
const systems = { linux: 'linux', darwin: 'macos', win32: 'windows', android: 'termux' };

function pack(metadata, asset) {
  const cwd = fs.mkdtempSync('npm-');
  const manifest = {
    version, license: 'MIT', description: 'Kvist terminal coding agent',
    repository: 'github:davud-d/Kvist', bin: { kvist: 'cli.cjs' }, ...metadata,
  };
  fs.writeFileSync(path.join(cwd, 'package.json'), JSON.stringify(manifest, null, 2));
  fs.copyFileSync(path.join(__dirname, 'cli.cjs'), path.join(cwd, 'cli.cjs'));
  fs.chmodSync(path.join(cwd, 'cli.cjs'), 0o755);
  fs.copyFileSync('LICENSE', path.join(cwd, 'LICENSE'));
  if (asset) {
    const binary = path.join(cwd, asset.endsWith('.exe') ? 'kvist.exe' : 'kvist');
    fs.copyFileSync(path.join(assets, asset), binary);
    fs.chmodSync(binary, 0o755);
  }
  execFileSync('npm', ['pack', '--ignore-scripts', '--pack-destination', output], { cwd, stdio: 'inherit' });
}

for (const [os, cpus] of Object.entries(platforms)) {
  for (const cpu of cpus) {
    const pkg = name + '-' + os + '-' + cpu;
    optionalDependencies[pkg] = version;
    const asset = 'kvist-' + systems[os] + '-' + cpu + (os === 'win32' ? '.exe' : '');
    pack({ name: pkg, os: [os], cpu: [cpu], ...(os === 'linux' && { libc: ['glibc'] }) }, asset);
  }
}
pack({ name, optionalDependencies });
