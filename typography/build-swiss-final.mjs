
import fs from 'node:fs';
import path from 'node:path';

const OUT = path.resolve('typography');
const fonts = [
  { slug:'instrument-sans', name:'Instrument Sans', cls:'Contemporary grotesque', lic:'OFL', tag:'Finalist', note:'Warm, slightly humanist. A distinctive L and an open e; the best free Swiss-adjacent face for a name.' },
  { slug:'switzer', name:'Switzer', cls:'Swiss grotesque', lic:'ITF', tag:'', note:'The closest free thing to Helvetica: neutral, precise, 18 styles. Safe, but generic without custom spacing.' },
  { slug:'archivo', name:'Archivo', cls:'Grotesque', lic:'OFL', tag:'', note:'Strong, wide, sturdy. A confident L and a compact s; good at display, a little heavy for text.' },
  { slug:'public-sans', name:'Public Sans', cls:'Neutral grotesque', lic:'OFL', tag:'', note:'Calm, legible, unremarkable. It will not offend, and it will not be remembered.' },
  { slug:'work-sans', name:'Work Sans', cls:'Humanist grotesque', lic:'OFL', tag:'', note:'Warmer than Helvetica: open apertures, an easy e and s. Friendly without being cute.' },
  { slug:'hanken-grotesk', name:'Hanken Grotesk', cls:'Humanist grotesque', lic:'OFL', tag:'Warm alternative', note:'Open, readable, soft-spoken. Less Swiss-precise, more editorial; good if Lise should feel approachable.' },
  { slug:'schibsted-grotesk', name:'Schibsted Grotesk', cls:'Editorial grotesque', lic:'OFL', tag:'Character', note:'Confident, slightly condensed, with a Norwegian editorial edge. More character than the average grotesque.' },
  { slug:'inter', name:'Inter', cls:'UI grotesque', lic:'OFL', tag:'', note:'The UI default. Excellent at 12–16 px, but it reads as software, not as a brand.' },
  { slug:'ibm-plex-sans', name:'IBM Plex Sans', cls:'Engineering sans', lic:'OFL', tag:'', note:'Engineering honesty: rational, open, a little corporate. Signals infrastructure.' },
  { slug:'general-sans', name:'General Sans', cls:'Neutral sans', lic:'ITF', tag:'', note:'Modern, calm, geometric. A good product face, not a logo face.' },
  { slug:'geist', name:'Geist', cls:'Developer grotesque', lic:'OFL', tag:'', note:'Sharp, techy, very “developer tool”. It will date faster than the Swiss classics.' },
  { slug:'host-grotesk', name:'Host Grotesk', cls:'Contemporary grotesque', lic:'OFL', tag:'', note:'Slightly condensed, editorial, less known. A quiet wildcard.' },
];

let faces = '';
for (const f of fonts) {
  faces += '@font-face{font-family:"' + f.slug + '";src:url("fonts/' + f.slug + '.woff2") format("woff2");font-weight:400;font-style:normal;font-display:block}';
  const p500 = path.join(OUT, 'fonts', f.slug + '-500.woff2');
  if (fs.existsSync(p500)) {
    faces += '@font-face{font-family:"' + f.slug + '";src:url("fonts/' + f.slug + '-500.woff2") format("woff2");font-weight:500;font-style:normal;font-display:block}';
  }
}

let rows = '';
fonts.forEach((f,i)=>{
  const fam = '\'' + f.slug + '\'';
  const tag = f.tag ? '<span class="tag">' + f.tag + '</span>' : '';
  rows += '<tr>' +
    '<td class="idx">' + String(i+1).padStart(2,'0') + '</td>' +
    '<td class="meta"><div class="fname" style="font-family:' + fam + '">' + f.name + '</div><div class="fcls">' + f.cls + ' / ' + f.lic + '</div></td>' +
    '<td class="big" style="font-family:' + fam + '">Lise</td>' +
    '<td class="small"><span style="font-family:' + fam + ';font-size:24px">Lise</span><span style="font-family:' + fam + ';font-size:32px">Lise</span><span style="font-family:' + fam + ';font-size:48px">Lise</span></td>' +
    '<td class="note">' + tag + f.note + '</td>' +
  '</tr>';
});

function finalist(f) {
  const fam = '\'' + f.slug + '\'';
  return '<div class="fin">' +
    '<div class="fintop"><span class="finname" style="font-family:' + fam + '">' + f.name + '</span><span class="fintag">' + f.tag + '</span></div>' +
    '<div class="weights"><div><span class="wlabel">400</span><span class="w400" style="font-family:' + fam + '">Lise</span></div><div><span class="wlabel">500</span><span class="w500" style="font-family:' + fam + '">Lise</span></div></div>' +
    '<div class="tracklabel">Tracking</div>' +
    '<div class="track" style="font-family:' + fam + '">' +
      '<span style="letter-spacing:0">Lise</span>' +
      '<span style="letter-spacing:-.015em">Lise</span>' +
      '<span style="letter-spacing:-.025em">Lise</span>' +
      '<span style="letter-spacing:-.035em">Lise</span>' +
    '</div>' +
    '<div class="trackticks"><span>0</span><span>−1.5%</span><span>−2.5%</span><span>−3.5%</span></div>' +
    '<div class="caselabel">Case</div>' +
    '<div class="cases"><span class="casebig" style="font-family:' + fam + '">Lise</span><span class="caselower" style="font-family:' + fam + '">lise</span></div>' +
    '<div class="smalllabel">24 px</div>' +
    '<div class="smallrow" style="font-family:' + fam + '">Lise&nbsp;&nbsp; lise&nbsp;&nbsp; Lise</div>' +
  '</div>';
}

const finalists = [fonts[0], fonts[5], fonts[6]];

const html = '<!doctype html><html><head><meta charset="utf-8"><style>' +
  faces +
  'body{margin:0;background:#F4F1E8;color:#1B1A17;font-family:"Helvetica Neue",Helvetica,Arial,sans-serif;-webkit-font-smoothing:antialiased}' +
  '.wrap{max-width:1540px;margin:0 auto;padding:60px 48px 80px}' +
  '.head{display:grid;grid-template-columns:1.25fr .75fr;gap:48px;align-items:end;border-bottom:2px solid #1B1A17;padding-bottom:26px}' +
  '.kicker{font-size:11px;letter-spacing:.16em;text-transform:uppercase;color:#6E6A60;margin-bottom:14px}' +
  'h1{font-family:"instrument-sans";font-weight:500;font-size:88px;line-height:.9;letter-spacing:-.055em;margin:0}' +
  '.headnote{font-size:15px;line-height:1.55;color:#3A3731;max-width:44ch;margin:0 0 4px}' +
  '.intro{display:grid;grid-template-columns:1.1fr .9fr;gap:56px;margin:32px 0 8px}' +
  '.intro p{font-size:16px;line-height:1.6;color:#3A3731;margin:0;max-width:62ch}' +
  '.intro .small{font-size:13px;line-height:1.55;color:#6E6A60;border-left:2px solid #C0603F;padding-left:18px}' +
  'table{width:100%;border-collapse:collapse;margin-top:24px}' +
  'th{text-align:left;font-size:10px;letter-spacing:.13em;text-transform:uppercase;color:#6E6A60;font-weight:500;padding:8px 14px 10px 0;border-bottom:1px solid #1B1A17}' +
  'td{vertical-align:middle;padding:16px 18px 16px 0;border-bottom:1px solid #CFC8B8}' +
  'td.idx{width:36px;font-size:11px;color:#C0603F;font-weight:600;vertical-align:top;padding-top:24px}' +
  'td.meta{width:220px;vertical-align:top;padding-top:20px}' +
  '.fname{font-size:18px;line-height:1.15;letter-spacing:-.01em}' +
  '.fcls{font-size:9.5px;letter-spacing:.07em;text-transform:uppercase;color:#6E6A60;margin-top:4px;white-space:nowrap}' +
  'td.big{width:330px;font-size:96px;line-height:.8;letter-spacing:-.045em;white-space:nowrap}' +
  'td.small{width:210px;white-space:nowrap}' +
  'td.small span{display:inline-block;margin-right:12px;vertical-align:baseline;letter-spacing:-.02em}' +
  'td.note{font-size:13px;line-height:1.5;color:#3A3731;max-width:44ch}' +
  '.tag{display:inline-block;background:#C0603F;color:#F4F1E8;font-size:8.5px;letter-spacing:.12em;text-transform:uppercase;padding:3px 6px;margin-right:8px;vertical-align:1px}' +
  '.sectionhead{display:flex;justify-content:space-between;align-items:baseline;margin:54px 0 6px}' +
  '.sectionhead h2{font-family:"instrument-sans";font-weight:500;font-size:30px;letter-spacing:-.025em;margin:0}' +
  '.sectionhead span{font-size:11px;letter-spacing:.14em;text-transform:uppercase;color:#6E6A60}' +
  '.finalists{display:grid;grid-template-columns:repeat(3,1fr);gap:0;border-top:1px solid #CFC8B8;margin-top:16px}' +
  '.fin{padding:26px 28px 30px 0;border-bottom:1px solid #CFC8B8}' +
  '.fin:nth-child(2){padding-left:28px;border-left:1px solid #CFC8B8}' +
  '.fin:nth-child(3){padding-left:28px;border-left:1px solid #CFC8B8}' +
  '.fintop{display:flex;align-items:center;gap:10px;margin-bottom:14px}' +
  '.finname{font-size:18px;letter-spacing:-.01em}' +
  '.fintag{font-size:8.5px;letter-spacing:.12em;text-transform:uppercase;color:#C0603F;border:1px solid #C0603F;padding:2px 5px}' +
  '.weights{display:flex;gap:28px;align-items:baseline;margin-bottom:18px}' +
  '.wlabel{display:block;font-size:9px;letter-spacing:.1em;text-transform:uppercase;color:#6E6A60;margin-bottom:2px}' +
  '.w400{font-size:76px;line-height:.8;letter-spacing:-.045em;font-weight:400}' +
  '.w500{font-size:76px;line-height:.8;letter-spacing:-.045em;font-weight:500}' +
  '.tracklabel,.caselabel,.smalllabel{font-size:9px;letter-spacing:.1em;text-transform:uppercase;color:#6E6A60;margin-bottom:4px}' +
  '.track{display:flex;gap:14px;font-size:34px;font-weight:500;line-height:1.1;letter-spacing:-.02em;margin-bottom:2px;white-space:nowrap}' +
  '.trackticks{display:flex;gap:14px;font-size:9px;color:#6E6A60;letter-spacing:.02em;margin-bottom:16px}' +
  '.trackticks span{width:62px}' +
  '.cases{display:flex;align-items:baseline;gap:18px;margin-bottom:16px}' +
  '.casebig{font-size:54px;line-height:.9;letter-spacing:-.03em;font-weight:500}' +
  '.caselower{font-size:42px;line-height:.9;letter-spacing:-.02em;color:#3A3731}' +
  '.smallrow{font-size:24px;letter-spacing:-.02em;white-space:nowrap}' +
  '.prem{width:100%;border-collapse:collapse;margin-top:12px}' +
  '.prem td{vertical-align:top;padding:13px 16px 13px 0;font-size:13px;line-height:1.45;color:#3A3731}' +
  '.prem td.pn{font-family:"instrument-sans";font-size:18px;color:#1B1A17;white-space:nowrap;font-weight:500}' +
  '.rec{display:grid;grid-template-columns:1fr 1fr;gap:56px;margin-top:18px}' +
  '.rec h3{font-family:"instrument-sans";font-weight:500;font-size:24px;margin:0 0 8px;letter-spacing:-.02em}' +
  '.rec p{font-size:15px;line-height:1.55;color:#3A3731;margin:0 0 14px}' +
  '.rec b{font-weight:600;color:#1B1A17}' +
  '.callout{background:#1B1A17;color:#F4F1E8;padding:36px 40px;margin-top:28px}' +
  '.callout h3{font-family:"instrument-sans";font-weight:500;font-size:27px;margin:0 0 10px;letter-spacing:-.02em}' +
  '.callout p{font-size:15px;line-height:1.55;color:#D8D2C3;margin:0;max-width:84ch}' +
  '.callout b{color:#F4F1E8}' +
  '.foot{display:flex;justify-content:space-between;font-size:11px;color:#6E6A60;margin-top:44px;border-top:1px solid #CFC8B8;padding-top:16px}' +
  '@media(max-width:1000px){.head,.intro,.rec{grid-template-columns:1fr}.finalists{grid-template-columns:1fr}.fin:nth-child(2),.fin:nth-child(3){padding-left:0;border-left:0}td.big{font-size:64px}td.small{display:none}.wrap{padding:32px 22px}h1{font-size:54px}}' +
  '</style></head><body><div class="wrap">' +
  '<div class="head"><div><div class="kicker">Lise / brand typeface / Swiss sans / 27.11.2026</div><h1>Lise,<br>in Swiss.</h1></div><div><p class="headnote">Swiss sans is the right instinct: it makes Lise read as a tool, not a book. The risk is that Helvetica is the most used typeface in the world. A name-only logo in a Swiss sans has to earn its distinctiveness through drawing, not through the font.</p></div></div>' +
  '<div class="intro"><p>Twelve grotesques, set in identical conditions: “Lise” at 96 px, then 24, 32 and 48 px. The small sizes are the real test. A Swiss wordmark lives on the L–i pair, the i-dot, and the aperture of the e; everything else is spacing.</p><p class="small">The free faces are first. The premium references are below; they are what a foundry would recommend, but they cost money and must be licensed for a logo.</p></div>' +
  '<table><thead><tr><th></th><th>Typeface</th><th>Lise</th><th>24 / 32 / 48</th><th>Character</th></tr></thead><tbody>' + rows + '</tbody></table>' +
  '<div class="sectionhead"><h2>The three finalists, in detail</h2><span>400 vs 500 / tracking / case / 24 px</span></div>' +
  '<div class="finalists">' + finalists.map(finalist).join('') + '</div>' +
  '<div class="sectionhead"><h2>Premium references</h2><span>Commercial licences / not embedded</span></div>' +
  '<table class="prem"><thead><tr><th>Typeface</th><th>Foundry</th><th>Why it is on the list</th></tr></thead><tbody>' +
  '<tr><td class="pn">Suisse Int’l</td><td>Swiss Typefaces</td><td>The benchmark contemporary Swiss sans: precise, slightly warm, with a square i-dot and a confident S. The most “Swiss” choice that still has a voice.</td></tr>' +
  '<tr><td class="pn">Söhne</td><td>Klim Type Foundry</td><td>Akzidenz and Helvetica memory, modern finish. Warmer and more human than Suisse; the best premium choice for a name.</td></tr>' +
  '<tr><td class="pn">Neue Haas Grotesk</td><td>Monotype</td><td>The classic Helvetica, re-spaced and re-cut. Perfect proportions; zero surprise. Needs a custom cut to become ownable.</td></tr>' +
  '<tr><td class="pn">Untitled Sans</td><td>Klim Type Foundry</td><td>Neutral, calm, a little warmer than Helvetica. A quiet system face; less distinctive as a wordmark.</td></tr>' +
  '<tr><td class="pn">ABC Diatype</td><td>Dinamo</td><td>Swiss grotesque with a technical edge: compact, precise, a little cold. Good if Lise should feel like an instrument.</td></tr>' +
  '<tr><td class="pn">Founders Grotesk</td><td>Klim Type Foundry</td><td>Editorial grotesque with more character than Helvetica: a strong L and a slightly quirky s. Good for a literary-science hybrid.</td></tr>' +
  '<tr><td class="pn">Aeonik</td><td>CoType Foundry</td><td>Geometric neo-grotesque; polished, techy, very “AI company”. Attractive, but the category is crowded.</td></tr>' +
  '<tr><td class="pn">Helvetica Neue</td><td>Monotype / system</td><td>The reference point. Perfect proportions, zero surprise; not a logo without a custom cut, and not licensed for logo use by default.</td></tr>' +
  '</tbody></table>' +
  '<div class="sectionhead"><h2>Recommendation</h2><span>Where to start</span></div>' +
  '<div class="rec"><div><h3>Best free: Instrument Sans</h3><p>It has the Swiss structure without the Helvetica flatness: a warm e, a distinctive L, and enough character to survive a name-only logo. It is variable and OFL, so you can customize it and outline it without licence anxiety.</p><p><b>Hanken Grotesk</b> is the warmer, softer alternative if Instrument Sans feels too designer. <b>Schibsted Grotesk</b> is the one with the most editorial character.</p></div><div><h3>Best premium: Söhne or Suisse Int’l</h3><p><b>Söhne</b> is the warmer choice: it keeps the Swiss discipline but gives the word a human pulse. <b>Suisse Int’l</b> is the more precise, more “Swiss” choice; its square i-dot and tight apertures make a crisp wordmark.</p><p>If the budget is one font, buy <b>Söhne</b>. If the brand should feel like a laboratory instrument, buy <b>Suisse Int’l</b>.</p></div></div>' +
  '<div class="callout"><h3>A Swiss wordmark is made in the spacing.</h3><p>Set <b>Lise</b> in one weight — usually Medium, not Regular — and track it between −1.5% and −2.5%. Tighten the L–i pair until the L’s foot almost touches the i, then open it by a hair. Choose a square i-dot if you want precision, a round one if you want warmth. Open the e aperture a little; a closed e makes the word feel like a label. Deliver the final mark as <b>SVG outlines</b>. Keep the brand in title case — <b>Lise</b> — and the package/CLI in lowercase — <b>lise</b>.</p></div>' +
  '<div class="foot"><span>Lise — provenance-checked research memory</span><span>Swiss sans / 12 free faces + 8 premium references</span></div>' +
  '</div></body></html>';

fs.writeFileSync(path.join(OUT, 'swiss-final.html'), html);
console.log('ok');
