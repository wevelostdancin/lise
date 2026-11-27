
import fs from 'node:fs';
import path from 'node:path';

const OUT = path.resolve('typography');
const fonts = [
  { slug:'literata', name:'Literata', cls:'Reading serif', lic:'OFL 1.1', tag:'Finalist', why:'The safest free wordmark: large x-height, warm bookishness, a sturdy L and a round i-dot. It reads as a person, not a startup — and it still holds at 24 px.', watch:'Can feel journal-like; the s and e are quiet.' },
  { slug:'newsreader', name:'Newsreader', cls:'Literary serif', lic:'OFL 1.1', tag:'Finalist', why:'The closest free relative of Tiempos: editorial, optical, with a confident L and a warm e. Beautiful at display sizes and honest at text sizes.', watch:'At 24 px the contrast thins; use the display cut or a slightly heavier weight.' },
  { slug:'bespoke-serif', name:'Bespoke Serif', cls:'Contemporary serif', lic:'ITF Free', tag:'Finalist', why:'The most characterful of the free serifs: a flared L, a distinctive e, a word that feels drawn rather than typed. It gives Lise a face.', watch:'The ITF licence restricts modification; check before outlining. Test the hairlines at 24 px.' },
  { slug:'source-serif-4', name:'Source Serif 4', cls:'Humanist serif', lic:'OFL 1.1', tag:'', why:'Sober, sturdy, Adobe-built. A good institutional voice if Lise should feel like a lab, not a magazine.', watch:'Less memorable; the L is plain and the word is quiet.' },
  { slug:'spectral', name:'Spectral', cls:'Screen serif', lic:'OFL 1.1', tag:'', why:'Technical elegance: a slightly narrower word, good at small sizes, and a natural pair with a grotesk for the product UI.', watch:'A little cold; the e is restrained.' },
  { slug:'zodiak', name:'Zodiak', cls:'Display serif', lic:'ITF Free', tag:'', why:'Sharp, confident, high-contrast. A wordmark with a point of view, best if Lise wants to feel editorial rather than institutional.', watch:'At 24 px the thin strokes vanish; display-only.' },
  { slug:'gambetta', name:'Gambetta', cls:'Calligraphic serif', lic:'ITF Free', tag:'', why:'Literary and warm; the L has a pen-like flow and the word feels hand-set.', watch:'Can read as a book cover, not a research tool; too soft for a science brand.' },
  { slug:'erode', name:'Erode', cls:'Contemporary serif', lic:'ITF Free', tag:'', why:'Soft, compact, friendly. A quieter alternative to Bespoke if the flared L is too much.', watch:'Less distinctive; may feel like a blog.' },
  { slug:'general-sans', name:'General Sans', cls:'Neutral sans', lic:'ITF Free', tag:'Product route', why:'If Lise should read as software: calm, modern, invisible. It gets out of the way of the word.', watch:'No character of its own; needs custom lettering to become a logo.' },
  { slug:'ibm-plex-sans', name:'IBM Plex Sans', cls:'Engineering sans', lic:'OFL 1.1', tag:'Product route', why:'Open-source, technical, honest. Pairs with IBM Plex Serif and signals infrastructure rather than lifestyle.', watch:'Corporate IBM smell; not warm.' },
];

let faces = '';
for (const f of fonts) {
  faces += '@font-face{font-family:"' + f.slug + '";src:url("fonts/' + f.slug + '.woff2") format("woff2");font-weight:400;font-style:normal;font-display:block}';
}

function card(f, i) {
  const tag = f.tag ? '<span class="tag">' + f.tag + '</span>' : '';
  return '<article class="card">' +
    '<div class="specimen">' +
      '<div class="topline"><span class="num">' + String(i+1).padStart(2,'0') + '</span>' + tag + '<span class="lic">' + f.lic + '</span></div>' +
      '<div class="display" style="font-family:\'' + f.slug + '\'">Lise</div>' +
      '<div class="lower" style="font-family:\'' + f.slug + '\'">lise</div>' +
      '<div class="sizes"><span class="s24" style="font-family:\'' + f.slug + '\'">Lise</span><span class="s32" style="font-family:\'' + f.slug + '\'">Lise</span><span class="s48" style="font-family:\'' + f.slug + '\'">Lise</span></div>' +
      '<div class="sizelabel">24 / 32 / 48 px</div>' +
    '</div>' +
    '<div class="info">' +
      '<h2 style="font-family:\'' + f.slug + '\'">' + f.name + '</h2>' +
      '<div class="cls">' + f.cls + '</div>' +
      '<p class="why" style="font-family:\'' + f.slug + '\'">' + f.why + '</p>' +
      '<p class="watch"><b>Watch out.</b> ' + f.watch + '</p>' +
    '</div>' +
  '</article>';
}

let cards = '';
fonts.forEach((f,i)=>{ cards += card(f,i); });

const premium = [
  ['Copernicus','Labor & Wait','Humanist serif','The serif Anthropic used before its custom face: warm, literary, slightly Florentine. The closest premium match to this brief.'],
  ['Tiempos Headline','Klim Type Foundry','Editorial serif','The editorial benchmark: Plantin and Times DNA with a modern finish. Confident at display, beautiful at text; the safe premium choice.'],
  ['Reckless','Displaay','Renaissance serif','Flared strokes, three widths, three contrasts. A wordmark with real character; risk of reading fashion rather than science.'],
  ['GT Sectra Display','Grilli Type','Calligraphic serif','Broad-nib calligraphy plus scalpel sharpness. A distinctive L and a tense curve; strong, but it can overpower four letters.'],
  ['Canela','Commercial Type','Display serif','Soft, monumental, serif/sans hybrid. Beautiful for a luxury-science hybrid; less sturdy at small sizes.'],
  ['Söhne','Klim Type Foundry','Grotesque sans','The premium neutral: Akzidenz and Helvetica memory, precise and calm. Use it for the UI, not for the wordmark.'],
  ['Styrene','Commercial Type','Geometric sans','Unusual proportions and a synthetic geometry; the Anthropic-adjacent sans route if Lise should feel like a tool.'],
  ['Ogg','Sharp Type','Display serif','Calligraphic display with quirks and high contrast. A fashion and editorial voice; probably too much for a research brand.'],
];

let premRows = '';
for (const [n,fnd,cls,note] of premium) {
  premRows += '<tr><td class="pn">' + n + '</td><td>' + fnd + '</td><td>' + cls + '</td><td>' + note + '</td></tr>';
}

const html = '<!doctype html><html><head><meta charset="utf-8"><style>' +
  faces +
  'body{margin:0;background:#F4F1E8;color:#1B1A17;font-family:"Helvetica Neue",Helvetica,Arial,sans-serif;-webkit-font-smoothing:antialiased}' +
  '.wrap{max-width:1480px;margin:0 auto;padding:64px 56px 96px}' +
  '.head{display:grid;grid-template-columns:1.35fr .65fr;gap:48px;align-items:end;border-bottom:2px solid #1B1A17;padding-bottom:28px}' +
  '.kicker{font-size:11px;letter-spacing:.16em;text-transform:uppercase;color:#6E6A60;margin-bottom:16px}' +
  'h1{font-family:"literata";font-weight:400;font-size:82px;line-height:.92;letter-spacing:-.045em;margin:0}' +
  '.headnote{font-size:15px;line-height:1.55;color:#3A3731;max-width:44ch;margin:0 0 6px}' +
  '.intro{display:grid;grid-template-columns:1.1fr .9fr;gap:56px;margin:36px 0 18px}' +
  '.intro p{font-size:16px;line-height:1.6;color:#3A3731;margin:0;max-width:62ch}' +
  '.intro .small{font-size:13px;line-height:1.55;color:#6E6A60;border-left:2px solid #C0603F;padding-left:18px}' +
  '.rule{height:1px;background:#CFC8B8;margin:32px 0 0}' +
  '.sectionhead{display:flex;justify-content:space-between;align-items:baseline;margin:54px 0 8px}' +
  '.sectionhead h2{font-family:"literata";font-weight:400;font-size:30px;letter-spacing:-.02em;margin:0}' +
  '.sectionhead span{font-size:11px;letter-spacing:.14em;text-transform:uppercase;color:#6E6A60}' +
  '.card{display:grid;grid-template-columns:1.15fr .85fr;gap:56px;padding:38px 0 34px;border-bottom:1px solid #CFC8B8}' +
  '.topline{display:flex;align-items:center;gap:14px;font-size:10px;letter-spacing:.12em;text-transform:uppercase;color:#6E6A60;margin-bottom:14px}' +
  '.num{color:#C0603F;font-weight:600}' +
  '.tag{background:#C0603F;color:#F4F1E8;padding:3px 7px;letter-spacing:.12em;font-size:9px}' +
  '.lic{margin-left:auto}' +
  '.display{font-size:168px;line-height:.82;letter-spacing:-.05em;margin:0 0 4px;white-space:nowrap}' +
  '.lower{font-size:62px;line-height:1;letter-spacing:-.025em;color:#3A3731;margin-bottom:22px}' +
  '.sizes{display:flex;align-items:baseline;gap:26px;color:#1B1A17}' +
  '.s24{font-size:24px}.s32{font-size:32px}.s48{font-size:48px}' +
  '.sizelabel{font-size:10px;letter-spacing:.12em;text-transform:uppercase;color:#6E6A60;margin-top:4px}' +
  '.info{padding-top:6px}' +
  '.info h2{font-weight:400;font-size:34px;line-height:1.05;letter-spacing:-.02em;margin:0 0 4px}' +
  '.cls{font-size:11px;letter-spacing:.12em;text-transform:uppercase;color:#6E6A60;margin-bottom:18px}' +
  '.why{font-size:18px;line-height:1.5;color:#1B1A17;margin:0 0 18px;max-width:40ch}' +
  '.watch{font-size:13px;line-height:1.5;color:#6E6A60;margin:0;max-width:44ch}' +
  '.watch b{color:#1B1A17;font-weight:600}' +
  'table{width:100%;border-collapse:collapse;margin-top:14px}' +
  'th{text-align:left;font-size:10px;letter-spacing:.12em;text-transform:uppercase;color:#6E6A60;font-weight:500;padding:10px 12px 10px 0;border-bottom:1px solid #1B1A17}' +
  'td{vertical-align:top;padding:14px 16px 14px 0;border-bottom:1px solid #CFC8B8;font-size:13px;line-height:1.45;color:#3A3731}' +
  'td.pn{font-family:"literata";font-size:18px;color:#1B1A17;white-space:nowrap}' +
  '.rec{display:grid;grid-template-columns:1fr 1fr;gap:56px;margin-top:22px}' +
  '.rec h3{font-family:"literata";font-weight:400;font-size:24px;margin:0 0 8px;letter-spacing:-.01em}' +
  '.rec p{font-size:15px;line-height:1.55;color:#3A3731;margin:0 0 14px}' +
  '.rec ol{margin:0;padding-left:20px;font-size:15px;line-height:1.55;color:#3A3731}' +
  '.rec li{margin-bottom:12px}' +
  '.rec b{font-weight:600;color:#1B1A17}' +
  '.callout{background:#1B1A17;color:#F4F1E8;padding:34px 38px;margin-top:28px}' +
  '.callout h3{font-family:"literata";font-weight:400;font-size:26px;margin:0 0 10px;letter-spacing:-.01em}' +
  '.callout p{font-size:14px;line-height:1.55;color:#D8D2C3;margin:0;max-width:78ch}' +
  '.callout b{color:#F4F1E8}' +
  '.foot{display:flex;justify-content:space-between;font-size:11px;color:#6E6A60;margin-top:48px;border-top:1px solid #CFC8B8;padding-top:16px}' +
  '@media(max-width:900px){.head,.intro,.card,.rec{grid-template-columns:1fr}.display{font-size:110px}.wrap{padding:32px 22px}h1{font-size:54px}}' +
  '</style></head><body><div class="wrap">' +
  '<div class="head"><div><div class="kicker">Lise / brand typeface / shortlist 01 / 27.11.2026</div><h1>Four letters,<br>ten free voices.</h1></div><div><p class="headnote">The logo is only the name. The typeface has to carry the warmth of a woman’s name, the rigour of a research instrument, and enough character to be remembered after one look.</p></div></div>' +
  '<div class="intro"><p>Ten free and open-licence faces, set in identical conditions: “Lise” at 168 px, “lise” at 62 px, and the same word at 24, 32 and 48 px. The small sizes are the real test: a wordmark that loses its i-dot or its e at 24 px is not a wordmark, it is a poster.</p><p class="small">The shortlist favours faces that are warm without being cute, serious without being corporate, and distinctive without becoming a costume. The premium references are on the next page: they are better, but they cost money and must be licensed.</p></div>' +
  '<div class="sectionhead"><h2>The shortlist</h2><span>10 faces / 8 serif / 2 sans</span></div>' +
  cards +
  '<div class="sectionhead"><h2>Premium references</h2><span>Commercial licences / not embedded</span></div>' +
  '<table><thead><tr><th>Typeface</th><th>Foundry</th><th>Class</th><th>Why it is on the list</th></tr></thead><tbody>' + premRows + '</tbody></table>' +
  '<div class="sectionhead"><h2>Recommendation</h2><span>Where to start</span></div>' +
  '<div class="rec"><div><h3>If the wordmark should feel like a book</h3><p><b>Literata</b> is the best free starting point. It has the warmth of a reading face, a sturdy L, a round i-dot, and enough x-height to survive a favicon. It reads as a person, not a startup. <b>Newsreader</b> is the more editorial alternative, closer to Tiempos; use it at display sizes and give it a slightly heavier cut at 24 px.</p><p>If you want more character, <b>Bespoke Serif</b> is the one to test. Its flared L and distinctive e make “Lise” feel drawn, but the ITF licence restricts modification, so check the terms before you outline it.</p></div><div><h3>If the wordmark should feel like a tool</h3><p><b>General Sans</b> or <b>IBM Plex Sans</b> will make Lise read as software: calm, modern, invisible. Neither is a logo on its own; a sans wordmark needs custom spacing and a detail — a shorter L foot, a square i-dot, a tighter s–e — to become ownable.</p><p>If there is budget, go straight to <b>Tiempos Headline</b> or <b>Copernicus</b>. Tiempos is the safer editorial benchmark; Copernicus is the warmer, more Anthropic-adjacent choice. Buy the display cut, not the text cut.</p></div></div>' +
  '<div class="callout"><h3>The wordmark is not the font.</h3><p>Whichever face you choose, the final logo should be a <b>custom cut</b>: tighten the L–i pair, align the i-dot optically, open or close the e aperture, and set the word in one weight. Deliver it as <b>SVG outlines</b> so it does not depend on a font licence or a browser. Use the typeface for text; use the drawing for the logo. Keep the brand name in title case — <b>Lise</b> — and the package/CLI in lowercase — <b>lise</b>.</p></div>' +
  '<div class="foot"><span>Lise — provenance-checked research memory</span><span>Specimen 01 / 10 free faces + 8 premium references</span></div>' +
  '</div></body></html>';

fs.writeFileSync(path.join(OUT, 'shortlist.html'), html);
console.log('ok');
