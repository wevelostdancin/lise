// Parity gate for the flat ru/en UI dictionaries. No runtime dependencies.
// Keys are declared as indented string-literal properties; any other shape is
// a hard error so a silent missing translation cannot slip through the gate.
import { readFileSync } from 'node:fs';

function read(file) {
  const source = readFileSync(new URL('../src/i18n/' + file, import.meta.url), 'utf8');
  const entries = new Map();
  const line = /^\s{2}(?:'([^']+)'|([A-Za-z0-9_.]+)):\s*'((?:[^'\\]|\\.)*)',?\s*$/;
  for (const [index, raw] of source.split('\n').entries()) {
    const trimmed = raw.trim();
    if (!trimmed || trimmed.startsWith('//') || trimmed.startsWith('export ') || trimmed.startsWith('import ') || trimmed.startsWith('}')) continue;
    const match = line.exec(raw);
    if (!match) {
      console.error(file + ':' + (index + 1) + ': unsupported dictionary entry: ' + trimmed);
      process.exitCode = 1;
      continue;
    }
    const [, quotedKey, plainKey, quoted] = match;
    const key = quotedKey ?? plainKey;
    const value = quoted.replace(/\\'/g, "'").replace(/\\\\/g, '\\').trim();
    if (entries.has(key)) {
      console.error(file + ': duplicate key ' + key);
      process.exitCode = 1;
    }
    if (!value) {
      console.error(file + ': empty value for ' + key);
      process.exitCode = 1;
    }
    entries.set(key, value);
  }
  return entries;
}

const ru = read('ru.ts');
const en = read('en.ts');
const missing = [...ru.keys()].filter(key => !en.has(key));
const extra = [...en.keys()].filter(key => !ru.has(key));
for (const key of missing) console.error('en: missing key ' + key);
for (const key of extra) console.error('en: extra key ' + key);
if (missing.length || extra.length || process.exitCode) {
  console.error('i18n: dictionaries differ (ru=' + ru.size + ', en=' + en.size + ')');
  process.exit(process.exitCode || 1);
}
console.log('i18n: ru/en key sets match (' + ru.size + ' keys, no empty values)');
