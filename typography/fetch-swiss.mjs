
import fs from 'node:fs';
import path from 'node:path';
const FONTS = path.resolve('typography/fonts');
const UA = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36';
const items = [
  { slug:'instrument-sans', css:'https://fonts.googleapis.com/css2?family=Instrument+Sans:wght@400&display=swap' },
  { slug:'archivo', css:'https://fonts.googleapis.com/css2?family=Archivo:wght@400&display=swap' },
  { slug:'public-sans', css:'https://fonts.googleapis.com/css2?family=Public+Sans:wght@400&display=swap' },
  { slug:'work-sans', css:'https://fonts.googleapis.com/css2?family=Work+Sans:wght@400&display=swap' },
  { slug:'hanken-grotesk', css:'https://fonts.googleapis.com/css2?family=Hanken+Grotesk:wght@400&display=swap' },
  { slug:'schibsted-grotesk', css:'https://fonts.googleapis.com/css2?family=Schibsted+Grotesk:wght@400&display=swap' },
  { slug:'inter', css:'https://fonts.googleapis.com/css2?family=Inter:wght@400&display=swap' },
  { slug:'geist', css:'https://fonts.googleapis.com/css2?family=Geist:wght@400&display=swap' },
  { slug:'host-grotesk', css:'https://fonts.googleapis.com/css2?family=Host+Grotesk:wght@400&display=swap' },
];
for (const it of items) {
  try {
    const r = await fetch(it.css, { headers: { 'User-Agent': UA } });
    if (!r.ok) { console.log('CSS FAIL', it.slug, r.status); continue; }
    const css = await r.text();
    let url = null;
    const blocks = css.split('@font-face').slice(1);
    for (const b of blocks) {
      if (b.includes('U+0000-00FF')) {
        const m = b.match(/url\((https:[^)]+\.woff2)\)/);
        if (m) { url = m[1]; break; }
      }
    }
    if (!url) { const m = css.match(/url\((https:[^)]+\.woff2)\)/); if (m) url = m[1]; }
    if (!url) { console.log('NO URL', it.slug); continue; }
    const bin = await fetch(url, { headers: { 'User-Agent': UA } });
    if (!bin.ok) { console.log('BIN FAIL', it.slug, bin.status); continue; }
    const buf = Buffer.from(await bin.arrayBuffer());
    fs.writeFileSync(path.join(FONTS, it.slug + '.woff2'), buf);
    console.log('ok', it.slug, buf.length);
  } catch (e) { console.log('ERR', it.slug, String(e)); }
}
