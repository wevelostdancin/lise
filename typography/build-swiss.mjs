
import fs from 'node:fs';
import path from 'node:path';

const OUT = path.resolve('typography');
const fonts = [
  { slug:'instrument-sans', name:'Instrument Sans', cls:'Contemporary grotesque', lic:'OFL 1.1', note:'A warm, slightly humanist grotesque. Distinctive L and e; the best free Swiss-adjacent face for a name.' },
  { slug:'switzer', name:'Switzer', cls:'Swiss grotesque', lic:'ITF Free', note:'The closest free thing to Helvetica: neutral, precise, 18 styles. Safe, but generic without custom spacing.' },
  { slug:'archivo', name:'Archivo', cls:'Grotesque', lic:'OFL 1.1', note:'Strong, wide, sturdy. A confident L and a compact s; good at display, a little heavy for text.' },
  { slug:'public-sans', name:'Public Sans', cls:'Neutral grotesque', lic:'OFL 1.1', note:'Calm, legible, unremarkable. The US government’s default; it will not offend, and it will not be remembered.' },
  { slug:'work-sans', name:'Work Sans', cls:'Humanist grotesque', lic:'OFL 1.1', note:'Warmer than Helvetica: open apertures, an easy e and s. Friendly without being cute.' },
  { slug:'hanken-grotesk', name:'Hanken Grotesk', cls:'Humanist grotesque', lic:'OFL 1.1', note:'Open, readable, soft-spoken. Less Swiss-precise, more editorial; good if Lise should feel approachable.' },
  { slug:'schibsted-grotesk', name:'Schibsted Grotesk', cls:'Editorial grotesque', lic:'OFL 1.1', note:'Confident, slightly condensed, with a Norwegian editorial edge. More character than the average grotesque.' },
  { slug:'inter', name:'Inter', cls:'UI grotesque', lic:'OFL 1.1', note:'The UI default. Excellent at 12–16 px, but it reads as software, not as a brand.' },
  { slug:'ibm-plex-sans', name:'IBM Plex Sans', cls:'Engineering sans', lic:'OFL 1.1', note:'Engineering honesty: rational, open, a little corporate. Signals infrastructure.' },
  { slug:'general-sans', name:'General Sans', cls:'Neutral sans', lic:'ITF Free', note:'Modern, calm, geometric. A good product face, not a logo face.' },
  { slug:'geist', name:'Geist', cls:'Developer grotesque', lic:'OFL 1.1', note:'Sharp, techy, very “developer tool”. It will date faster than the Swiss classics.' },
  { slug:'host-grotesk', name:'Host Grotesk', cls:'Contemporary grotesque', lic:'OFL 1.1', note:'Slightly condensed, editorial, less known. A quiet wildcard.' },
  { slug:'helvetica-neue', name:'Helvetica Neue', cls:'System grotesque', lic:'System', note:'The reference point: perfect proportions, zero surprise. A logo in Helvetica needs a custom cut to be ownable.' },
];

let faces = '';
for (const f of fonts) {
  if (f.slug === 'helvetica-neue') continue;
  faces += '@font-face{font-family:"' + f.slug + '";src:url("fonts/' + f.slug + '.woff2") format("woff2");font-weight:400;font-style:normal;font-display:block}';
}

let rows = '';
fonts.forEach((f,i)=>{
  const fam = f.slug === 'helvetica-neue' ? '"Helvetica Neue", Helvetica, Arial, sans-serif' : '\'' + f.slug + '\'';
  rows += '<tr>' +
    '<td class="idx">' + String(i+1).padStart(2,'0') + '</td>' +
    '<td class="meta"><div class="fname" style="font-family:' + fam + '">' + f.name + '</div><div class="fcls">' + f.cls + ' / ' + f.lic + '</div></td>' +
    '<td class="big" style="font-family:' + fam + '">Lise</td>' +
    '<td class="small"><span style="font-family:' + fam + ';font-size:24px">Lise</span><span style="font-family:' + fam + ';font-size:32px">Lise</span><span style="font-family:' + fam + ';font-size:48px">Lise</span></td>' +
    '<td class="note">' + f.note + '</td>' +
  '</tr>';
});

const html = '<!doctype html><html><head><meta charset="utf-8"><style>' +
  faces +
  'body{margin:0;background:#F4F1E8;color:#1B1A17;font-family:"Helvetica Neue",Helvetica,Arial,sans-serif;-webkit-font-smoothing:antialiased}' +
  '.wrap{max-width:1540px;margin:0 auto;padding:60px 48px 90px}' +
  '.head{display:grid;grid-template-columns:1.3fr .7fr;gap:48px;align-items:end;border-bottom:2px solid #1B1A17;padding-bottom:26px}' +
  '.kicker{font-size:11px;letter-spacing:.16em;text-transform:uppercase;color:#6E6A60;margin-bottom:14px}' +
  'h1{font-family:"instrument-sans";font-weight:500;font-size:86px;line-height:.9;letter-spacing:-.055em;margin:0}' +
  '.headnote{font-size:15px;line-height:1.55;color:#3A3731;max-width:44ch;margin:0 0 4px}' +
  '.intro{display:grid;grid-template-columns:1.1fr .9fr;gap:56px;margin:32px 0 10px}' +
  '.intro p{font-size:16px;line-height:1.6;color:#3A3731;margin:0;max-width:62ch}' +
  '.intro .small{font-size:13px;line-height:1.55;color:#6E6A60;border-left:2px solid #C0603F;padding-left:18px}' +
  'table{width:100%;border-collapse:collapse;margin-top:26px}' +
  'th{text-align:left;font-size:10px;letter-spacing:.13em;text-transform:uppercase;color:#6E6A60;font-weight:500;padding:8px 14px 10px 0;border-bottom:1px solid #1B1A17}' +
  'td{vertical-align:middle;padding:18px 18px 18px 0;border-bottom:1px solid #CFC8B8}' +
  'td.idx{width:36px;font-size:11px;color:#C0603F;font-weight:600;vertical-align:top;padding-top:24px}' +
  'td.meta{width:210px;vertical-align:top;padding-top:20px}' +
  '.fname{font-size:18px;line-height:1.15;letter-spacing:-.01em}' +
  '.fcls{font-size:10px;letter-spacing:.08em;text-transform:uppercase;color:#6E6A60;margin-top:4px}' +
  'td.big{width:330px;font-size:96px;line-height:.8;letter-spacing:-.045em;white-space:nowrap}' +
  'td.small{width:210px;white-space:nowrap}' +
  'td.small span{display:inline-block;margin-right:12px;vertical-align:baseline;letter-spacing:-.02em}' +
  'td.note{font-size:13px;line-height:1.5;color:#3A3731;max-width:44ch}' +
  '.sectionhead{display:flex;justify-content:space-between;align-items:baseline;margin:54px 0 6px}' +
  '.sectionhead h2{font-family:"instrument-sans";font-weight:500;font-size:30px;letter-spacing:-.025em;margin:0}' +
  '.sectionhead span{font-size:11px;letter-spacing:.14em;text-transform:uppercase;color:#6E6A60}' +
  '.prem{width:100%;border-collapse:collapse;margin-top:14px}' +
  '.prem td{vertical-align:top;padding:14px 16px 14px 0;font-size:13px;line-height:1.45;color:#3A3731}' +
  '.prem td.pn{font-family:"instrument-sans";font-size:18px;color:#1B1A17;white-space:nowrap}' +
  '.rec{display:grid;grid-template-columns:1fr 1fr;gap:56px;margin-top:20px}' +
  '.rec h3{font-family:"instrument-sans";font-weight:500;font-size:24px;margin:0 0 8px;letter-spacing:-.02em}' +
  '.rec p{font-size:15px;line-height:1.55;color:#3A3731;margin:0 0 14px}' +
  '.rec b{font-weight:600;color:#1B1A17}' +
  '.callout{background:#1B1A17;color:#F4F1E8;padding:34px 38px;margin-top:28px}' +
  '.callout h3{font-family:"instrument-sans";font-weight:500;font-size:26px;margin:0 0 10px;letter-spacing:-.02em}' +
  '.callout p{font-size:14px;line-height:1.55;color:#D8D2C3;margin:0;max-width:82ch}' +
  '.callout b{color:#F4F1E8}' +
  '.foot{display:flex;justify-content:space-between;font-size:11px;color:#6E6A60;margin-top:46px;border-top:1px solid #CFC8B8;padding-top:16px}' +
  '@media(max-width:1000px){.head,.intro,.rec{grid-template-columns:1fr}td.big{font-size:64px}td.small{display:none}.wrap{padding:32px 22px}h1{font-size:54px}}' +
  '</style></head><body><div class="wrap">' +
  '<div class="head"><div><div class="kicker">Lise / brand typeface / Swiss sans shortlist / 27.11.2026</div><h1>Lise,<br>in Swiss.</h1></div><div><p class="headnote">Swiss sans is the right instinct: it makes Lise read as a tool, not a book. The risk is that Helvetica is the most used typeface in the world. A name-only logo in a Swiss sans has to earn its distinctiveness through drawing, not through the font.</p></div></div>' +
  '<div class="intro"><p>Thirteen grotesques, set in identical conditions: “Lise” at 96 px, then 24, 32 and 48 px. The small sizes are the real test. A Swiss wordmark lives on the L–i pair, the i-dot, and the aperture of the e; everything else is spacing.</p><p class="small">The free faces are first. The premium references are below; they are the ones a foundry would recommend, but they cost money and must be licensed for a logo.</p></div>' +
  '<table><thead><tr><th></th><th>Typeface</th><th>Lise</th><th>24 / 32 / 48</th><th>Character</th></tr></thead><tbody>' + rows + '</tbody></table>' +
  '<div class="sectionhead"><h2>Premium references</h2><span>Commercial licences / not embedded</span></div>' +
  '<table class="prem"><thead><tr><th>Typeface</th><th>Foundry</th><th>Why it is on the list</th></tr></thead><tbody>' +
  '<tr><td class="pn">Suisse Int’l</td><td>Swiss Typefaces</td><td>The benchmark contemporary Swiss sans: precise, slightly warm, with a square i-dot and a confident S. The most “Swiss” choice that still has a voice.</td></tr>' +
  '<tr><td class="pn">Söhne</td><td>Klim Type Foundry</td><td>Akzidenz and Helvetica memory, modern finish. Warmer and more human than Suisse; the best premium choice for a name.</td></tr>' +
  '<tr><td class="pn">Neue Haas Grotesk</td><td>Monotype</td><td>The classic Helvetica, re-spaced and re-cut. Perfect proportions; zero surprise. Needs a custom cut to become ownable.</td></tr>' +
  '<tr><td class="pn">Untitled Sans</td><td>Klim Type Foundry</td><td>Neutral, calm, a little warmer than Helvetica. A quiet system face; less distinctive as a wordmark.</td></tr>' +
  '<tr><td class="pn">ABC Diatype</td><td>Dinamo</td><td>Swiss grotesque with a technical edge: compact, precise, a little cold. Good if Lise should feel like an instrument.</td></tr>' +
  '<tr><td class="pn">Founders Grotesk</td><td>Klim Type Foundry</td><td>Editorial grotesque with more character than Helvetica: a strong L and a slightly quirky s. Good for a literary-science hybrid.</td></tr>' +
  '<tr><td class="pn">Aeonik</td><td>CoType Foundry</td><td>Geometric neo-grotesque; polished, techy, very “AI company”. Attractive, but the category is crowded.</td></tr>' +
  '<tr><td class="pn">Neue Montreal</td><td>Pangram Pangram</td><td>Contemporary grotesque with a fashion-editorial edge. More style than substance for a research tool.</td></tr>' +
  '</tbody></table>' +
  '<div class="sectionhead"><h2>Recommendation</h2><span>Where to start</span></div>' +
  '<div class="rec"><div><h3>Best free: Instrument Sans</h3><p>It has the Swiss structure without the Helvetica flatness: a warm e, a distinctive L, and enough character to survive a name-only logo. It is also variable and OFL, so you can customize it and outline it without licence anxiety.</p><p><b>Switzer</b> is the safer, more neutral alternative if you want the wordmark to disappear into a system. <b>Archivo</b> is the stronger, wider option if you want the name to feel like a title.</p></div><div><h3>Best premium: Söhne or Suisse Int’l</h3><p><b>Söhne</b> is the warmer choice: it keeps the Swiss discipline but gives the word a human pulse. <b>Suisse Int’l</b> is the more precise, more “Swiss” choice; its square i-dot and tight apertures make a crisp wordmark.</p><p>If the budget is one font, buy <b>Söhne</b>. If the brand should feel like a laboratory instrument, buy <b>Suisse Int’l</b>.</p></div></div>' +
  '<div class="callout"><h3>A Swiss wordmark is made in the spacing.</h3><p>Set <b>Lise</b> in one weight — usually Medium, not Regular — and track it between −1.5% and −2.5%. Tighten the L–i pair until the L’s foot almost touches the i, then open it by a hair. Choose a square i-dot if you want precision, a round one if you want warmth. Open the e aperture a little; a closed e makes the word feel like a label. Deliver the final mark as <b>SVG outlines</b>. Keep the brand in title case — <b>Lise</b> — and the package/CLI in lowercase — <b>lise</b>.</p></div>' +
  '<div class="foot"><span>Lise — provenance-checked research memory</span><span>Swiss sans shortlist / 13 free faces + 8 premium references</span></div>' +
  '</div></body></html>';

fs.writeFileSync(path.join(OUT, 'swiss.html'), html);
console.log('ok');
