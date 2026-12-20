const extensions: Record<string, string> = {
  py: 'python', pyi: 'python', js: 'javascript', mjs: 'javascript', cjs: 'javascript',
  jsx: 'javascript-react', ts: 'typescript', tsx: 'typescript-react',
  kt: 'kotlin', kts: 'kotlin', java: 'java', rs: 'rust', go: 'go',
  c: 'c', h: 'c-header', cpp: 'cpp', cc: 'cpp', hpp: 'cpp-header', cs: 'csharp',
  html: 'html', css: 'css', scss: 'sass', sass: 'sass', json: 'json', jsonc: 'json',
  md: 'markdown', mdx: 'markdown-mdx', yaml: 'yaml', yml: 'yaml', toml: 'toml',
  sh: 'bash', bash: 'bash', zsh: 'bash', fish: 'bash', ps1: 'powershell',
  sql: 'database', xml: 'xml', svg: 'svg', png: 'image', jpg: 'image', webp: 'image',
  vue: 'vue', svelte: 'svelte', rb: 'ruby', php: 'php', swift: 'swift', dart: 'dart',
}
const filenames: Record<string, string> = {
  'package.json': 'package-json', 'package-lock.json': 'npm-lock',
  'tsconfig.json': 'typescript-config', 'dockerfile': 'docker',
  'docker-compose.yml': 'docker-compose', 'compose.yaml': 'docker-compose',
  'cargo.toml': 'cargo', 'cargo.lock': 'cargo-lock', 'go.mod': 'go-mod',
  '.gitignore': 'git', 'license': 'license', 'makefile': 'makefile',
}

export function fileIconName(path: string): string {
  const name = path.replaceAll('\\', '/').split('/').at(-1)?.toLowerCase() ?? ''
  if (filenames[name]) return filenames[name]
  if (/^readme(?:\.|$)/.test(name)) return 'readme'
  if (/\.d\.ts$/.test(name)) return 'typescript-def'
  if (/\.test\.tsx?$/.test(name)) return 'typescript-test'
  return extensions[name.split('.').at(-1) ?? ''] ?? '_file'
}

// The icon of a call by its kind (the core's public contract); anything with a path takes the file's own.
export function kindIconName(kind: string, path: string): string {
  if (kind === 'list') return '_folder_open'
  if (kind === 'terminal') return 'bash'
  if (kind === 'git') return 'git'
  if (kind === 'search') return 'search'
  return fileIconName(path)
}
