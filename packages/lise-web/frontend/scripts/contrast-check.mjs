// WCAG AA contrast gate for the two lise themes.
// Reads tokens.css as the single source of truth; no runtime dependencies.
import { readFileSync } from 'node:fs';

const css = readFileSync(new URL('../src/styles/tokens.css', import.meta.url), 'utf8');
const themes = {};
for (const match of css.matchAll(/html\[data-theme="([^"]+)"\]\s*\{([^}]*)\}/g)) {
  const vars = {};
  for (const line of match[2].split(';')) {
    const [key, value] = line.split(':').map(s => s?.trim());
    if (key?.startsWith('--') && value) vars[key.slice(2)] = value;
  }
  themes[match[1]] = vars;
}

function luminance(hex) {
  const parts = hex.replace('#', '').match(/../g).map(h => parseInt(h, 16) / 255);
  const [r, g, b] = parts.map(v => v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}
function contrast(a, b) {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

const required = [
  ['ink', 'bg', 4.5], ['ink', 'surface', 4.5], ['ink', 'surface-2', 4.5],
  ['muted', 'bg', 4.5], ['muted', 'surface', 4.5], ['muted', 'surface-2', 4.5],
  ['faint', 'bg', 4.5], ['faint', 'surface', 4.5],
  ['accent-ink', 'bg', 4.5], ['accent-ink', 'surface', 4.5], ['accent-ink', 'surface-2', 4.5],
  ['accent-ink', 'accent-soft', 4.5],
  ['support', 'surface', 4.5], ['refute', 'surface', 4.5], ['neutral', 'surface', 4.5],
  ['faint', 'surface-2', 4.5], ['support', 'surface-2', 4.5], ['refute', 'surface-2', 4.5],
  ['neutral', 'surface-2', 4.5],
  ['support', 'bg', 4.5], ['refute', 'bg', 4.5], ['neutral', 'bg', 4.5],
  ['on-accent', 'accent', 4.5], ['ink', 'highlight', 4.5],
];

let failures = 0;
const smallFonts = [...css.matchAll(/font-size:\s*(\d+(?:\.\d+)?)px/g)]
  .map(match => Number(match[1]))
  .filter(size => size < 12);
console.log(smallFonts.length === 0
  ? 'min font size: 12px (all declarations)'
  : `min font size: ${Math.min(...smallFonts)}px — ${smallFonts.length} declarations below 12px`);
if (smallFonts.length) failures += smallFonts.length;
for (const [theme, vars] of Object.entries(themes)) {
  console.log(theme + ':');
  for (const [fg, bg, min] of required) {
    const value = contrast(vars[fg], vars[bg]);
    const ok = value >= min;
    if (!ok) failures++;
    console.log(`  ${ok ? 'PASS' : 'FAIL'} fg=${fg} bg=${bg} ${value.toFixed(2)}:1 (min ${min}:1)`);
  }
}
console.log(failures === 0 ? 'contrast: all pairs >= 4.5:1' : `contrast: ${failures} failing pairs`);
process.exit(failures === 0 ? 0 : 1);
