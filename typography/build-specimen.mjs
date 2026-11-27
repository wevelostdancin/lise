
import fs from 'node:fs';
import path from 'node:path';

const OUT = path.resolve('typography');
const fonts = [
  { slug:'newsreader', name:'Newsreader', cls:'Literary serif', lic:'OFL 1.1', note:'Editorial, optical sizes, warm; close to Tiempos.' },
  { slug:'source-serif-4', name:'Source Serif 4', cls:'Humanist serif', lic:'OFL 1.1', note:'Sober, sturdy, screen-first; Adobe pedigree.' },
  { slug:'spectral', name:'Spectral', cls:'Screen serif', lic:'OFL 1.1', note:'Elegant, slightly technical; good at text sizes.' },
  { slug:'literata', name:'Literata', cls:'Reading serif', lic:'OFL 1.1', note:'Warm, generous, built for long reading.' },
  { slug:'instrument-serif', name:'Instrument Serif', cls:'Display serif', lic:'OFL 1.1', note:'High contrast, fashionable; widely used in AI branding.' },
  { slug:'ibm-plex-serif', name:'IBM Plex Serif', cls:'Engineering serif', lic:'OFL 1.1', note:'Rational, open, a little corporate.' },
  { slug:'ibm-plex-sans', name:'IBM Plex Sans', cls:'Engineering sans', lic:'OFL 1.1', note:'Neutral, technical, excellent UI companion.' },
  { slug:'bespoke-serif', name:'Bespoke Serif', cls:'Contemporary serif', lic:'ITF Free', note:'Warm, slightly quirky; good display cut.' },
  { slug:'sentient', name:'Sentient', cls:'Elegant serif', lic:'ITF Free', note:'Light, high-contrast, refined; delicate at small sizes.' },
  { slug:'zodiak', name:'Zodiak', cls:'Display serif', lic:'ITF Free', note:'Sharp, confident, high-contrast; strong personality.' },
  { slug:'gambetta', name:'Gambetta', cls:'Humanist serif', lic:'ITF Free', note:'Calligraphic, literary, friendly.' },
  { slug:'erode', name:'Erode', cls:'Contemporary serif', lic:'ITF Free', note:'Soft, compact, readable; less dramatic.' },
  { slug:'general-sans', name:'General Sans', cls:'Neutral sans', lic:'ITF Free', note:'Modern, calm, product-first.' },
  { slug:'switzer', name:'Switzer', cls:'Swiss sans', lic:'ITF Free', note:'Precise, neutral, Helvetica-adjacent.' },
];

let faces = '';
for (const f of fonts) {
  faces += '@font-face{font-family:"' + f.slug + '";src:url("fonts/' + f.slug + '.woff2") format("woff2");font-weight:400;font-style:normal;font-display:block}';
}

let cards = '';
for (const f of fonts) {
  cards += '<article class="card">' +
    '<div class="meta"><span class="num">' + String(fonts.indexOf(f)+1).padStart(2,'0') + '</span><span>' + f.cls + '</span><span>' + f.lic + '</span></div>' +
    '<div class="display" style="font-family:\'' + f.slug + '\'">Lise</div>' +
    '<div class="lower" style="font-family:\'' + f.slug + '\'">lise</div>' +
    '<div class="body" style="font-family:\'' + f.slug + '\'">Nothing enters the corpus without the evidence it came from.</div>' +
    '<div class="name">' + f.name + '</div>' +
    '<div class="note">' + f.note + '</div>' +
    '</article>';
}

const html = '<!doctype html><html><head><meta charset="utf-8"><style>' +
  faces +
  'body{margin:0;background:#F4F1E8;color:#1B1A17;font-family:"Helvetica Neue",Helvetica,Arial,sans-serif}' +
  '.wrap{max-width:1500px;margin:0 auto;padding:56px 48px 80px}' +
  'header{display:flex;justify-content:space-between;align-items:baseline;border-bottom:2px solid #1B1A17;padding-bottom:18px;margin-bottom:10px}' +
  'h1{font-family:"newsreader";font-weight:400;font-size:64px;line-height:.95;margin:0;letter-spacing:-.03em}' +
  '.kicker{font-size:12px;letter-spacing:.14em;text-transform:uppercase;color:#6E6A60}' +
  '.lede{display:grid;grid-template-columns:1.3fr 1fr;gap:40px;margin:28px 0 48px;font-size:16px;line-height:1.55;color:#3A3731}' +
  '.lede p{margin:0}' +
  '.grid{display:grid;grid-template-columns:repeat(2,1fr);gap:0;border-top:1px solid #CFC8B8}' +
  '.card{padding:30px 32px 34px 0;border-bottom:1px solid #CFC8B8;position:relative}' +
  '.card:nth-child(even){padding-left:32px;border-left:1px solid #CFC8B8}' +
  '.meta{display:flex;gap:18px;font-size:11px;letter-spacing:.1em;text-transform:uppercase;color:#6E6A60;margin-bottom:18px}' +
  '.num{color:#C0603F;font-weight:600}' +
  '.display{font-size:132px;line-height:.9;letter-spacing:-.04em;margin:0 0 10px}' +
  '.lower{font-size:52px;line-height:1;letter-spacing:-.02em;color:#3A3731;margin-bottom:18px}' +
  '.body{font-size:17px;line-height:1.5;max-width:34ch;color:#3A3731;min-height:52px;margin-bottom:18px}' +
  '.name{font-size:15px;font-weight:600;letter-spacing:.01em}' +
  '.note{font-size:12px;line-height:1.45;color:#6E6A60;max-width:42ch;margin-top:3px}' +
  'footer{margin-top:34px;font-size:12px;color:#6E6A60;display:flex;justify-content:space-between}' +
  '</style></head><body><div class="wrap">' +
  '<header><div><div class="kicker">Lise / brand typeface shortlist / 2026</div><h1>Four letters,<br>ten voices.</h1></div><div class="kicker">Specimen 01</div></header>' +
  '<div class="lede"><p>The logo is only the name. So the typeface has to do all the work: carry the warmth of a woman’s name, the rigour of a research instrument, and enough character to be remembered after one look.</p><p>Fourteen free and open-licence faces, set in the same conditions. Judged on the L, the i-dot, the s, the e, and how the word holds at 24 px.</p></div>' +
  '<div class="grid">' + cards + '</div>' +
  '<footer><span>Lise — provenance-checked research memory</span><span>Set at 132 / 52 / 17 px</span></footer>' +
  '</div></body></html>';

fs.writeFileSync(path.join(OUT, 'specimen.html'), html);
console.log('ok');
