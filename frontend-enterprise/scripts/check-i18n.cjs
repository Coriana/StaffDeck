// Include NUL-containing test fixtures, which ordinary text searches can miss.
const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');

const engineOnly = process.argv.includes('--engine');
const root = path.resolve(__dirname, '../..', engineOnly ? 'harness-engine' : '.');
const han = /\p{Script=Han}/u;
const localeFile = /(?:^|[./_-])zh(?:[-_](?:cn|tw|hk|hans|hant))?(?:[./]|$)|\.i18n\.ya?ml$|_banner_cn\./i;
const localeDefault = /(?:\b(?:locale|language|lang|defaultLocale)\b["']?\s*[:=]\s*|(?:setLocale|setLanguage)\(\s*)["']zh(?:[-_]\w+)?["']/i;
const decoder = new TextDecoder('utf-8', { fatal: true });

function sources() {
  try {
    const files = execFileSync('git', ['ls-files', '-z', '--cached', '--others', '--exclude-standard', '--', '.'],
      { cwd: root, encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'], maxBuffer: 16 * 1024 * 1024 });
    if (files) return files.split('\0').filter(Boolean);
  } catch {
    // Source releases do not include the Git index.
  }
  const skip = new Set(['.git', '.venv', '.runtime_venv', 'node_modules', 'dist', '__pycache__', 'coverage', '.cache']);
  function walk(dir) {
    return fs.readdirSync(path.join(root, dir), { withFileTypes: true }).flatMap(entry => {
      const name = dir ? `${dir}/${entry.name}` : entry.name;
      if (entry.isDirectory()) {
        const engineOutput = entry.name === 'lib' && (engineOnly || name.startsWith('harness-engine/'));
        return skip.has(entry.name) || engineOutput ? [] : walk(name);
      }
      return entry.isFile() && (entry.name === '.env.example' || !entry.name.startsWith('.env')) ? [name] : [];
    });
  }
  return walk('');
}

function decoded(text) {
  // Character ranges also match user-provided international input.
  return text.replace(/\\u[\da-fA-F]{4}-\\u[\da-fA-F]{4}|\\U[\da-fA-F]{8}-\\U[\da-fA-F]{8}/g, '')
    .replace(/\\U([\da-fA-F]{8})|\\u([\da-fA-F]{4})|\\u\{([\da-fA-F]{1,6})\}|&#[xX]([\da-fA-F]+);|&#(\d+);/g,
      (match, long, short, braced, hex, decimal) => {
        const code = decimal ? Number(decimal) : parseInt(short || braced || long || hex, 16);
        return code <= 0x10ffff ? String.fromCodePoint(code) : match;
      })
    .replace(/(?:%[\da-f]{2}){3,}|(?:\\x[\da-f]{2}){3,}/gi,
      value => Buffer.from(value.replace(/%|\\x/gi, ''), 'hex').toString());
}

let checked = 0;
const errors = [];
for (const name of sources()) {
  const file = path.join(root, name);
  if (!fs.existsSync(file) || !fs.lstatSync(file).isFile()) continue;
  if (han.test(name) || localeFile.test(name)) errors.push(`${name}: alternate-language filename`);
  let text;
  const bytes = fs.readFileSync(file);
  try {
    text = decoder.decode(bytes);
  } catch {
    continue; // Images and other binary assets.
  }
  checked++;
  if (!han.test(text) && !localeDefault.test(text) && !han.test(decoded(text))) continue;
  text.split(/\r?\n/).forEach((line, index) => {
    if (han.test(line) || han.test(decoded(line)) || localeDefault.test(line)) {
      errors.push(`${name}:${index + 1}: expected English source`);
    }
  });
}
if (!checked) throw new Error(`No source files found in ${root}`);
if (errors.length) {
  console.error(errors.join('\n'));
  process.exitCode = 1;
} else {
  console.log(`English source check passed (${checked} UTF-8 files).`);
}
