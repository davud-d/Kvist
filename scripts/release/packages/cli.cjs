#!/usr/bin/env node
const { spawnSync } = require('node:child_process');
const { name, version } = require('./package.json');
const target = process.platform + '-' + process.arch;
const file = process.platform === 'win32' ? 'kvist.exe' : 'kvist';
const local = name.endsWith('-' + target);
const modulePath = local ? './' + file : name + '-' + target + '/' + file;
let binary;
try {
  binary = require.resolve(modulePath);
} catch (error) {
  if (error.code !== 'MODULE_NOT_FOUND') throw error;
  console.error(`Missing Kvist ${version} for ${target}. Reinstall with --include=optional on a supported platform.\nНет сборки Kvist ${version} для ${target}. Переустанови с --include=optional на поддерживаемой платформе.`);
  process.exit(1);
}
const result = spawnSync(binary, process.argv.slice(2), { stdio: 'inherit' });
if (result.error) throw result.error;
if (result.signal) process.kill(process.pid, result.signal);
else process.exitCode = result.status;
