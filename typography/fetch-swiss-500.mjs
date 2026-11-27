
import fs from 'node:fs';
import path from 'node:path';
const FONTS = path.resolve('typography/fonts');
const UA = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36';
const items = [
  { slug:'instrument-sans', css:'https://fonts.googleapis.com/css2?family=Instrument+Sans:wght@500&display=swap' },
  { slug:'hanken-grotesk', css:'https://fonts.googleapis.com/css2?family=Hanken+Grotesk:wght@500&display=swap' },
  { slug:'schibsted-grotesk', css:'https://fonts.googleapis.com/css2?family=Schibsted+Grotesk:wght@500&display=swap' },
  { slug:'archivo', css:'https://fonts.googleapis.com/css2?family=Archivo:wght@500&display=swap' },
  { slug:'work-sans', css:'https://fonts.googleapis.com/css2?family=Work+Sans:wght@500&display=swap' },
  { slug:'switzer', css:'https://api.fontshare.com/v2/css?f[]=switzer@500&display=swap' },
];
for (const it of items) {
  try {
    const r = await fetch(it.css, { headers: { 'User-Agent': UA } });
    if (!r.ok) { console.log('CSS FAIL', it.slug, r.status); continue; }
    const css = await r.text();
    let url = null;
    if (it.css.includes('fontshare')) {
      const m = css.match(/url\('([^']+\.woff2)'\)/);
      if (m) url = m[1].startsWith('//') ? 'https:' + m[1] : m[1];
    } else {
      const blocks = css.split('@font-face').slice(1);
      for (const b of blocks) {
        if (b.includes('U+0000-00FF')) {
          const m = b.match(/url\((https:[^)]+\.woff2)\)/);
          if (m) { url = m[1]; break; }
        }
      }
    }
    if (!url) { console.log('NO URL', it.slug); continue; }
    const bin = await fetch(url, { headers: { 'User-Agent': UA } });
    if (!bin.ok) { console.log('BIN FAIL', it.slug, bin.status); continue; }
    const buf = Buffer.from(await bin.arrayBuffer());
    fs.writeFileSync(path.join(FONTS, it.slug + '-500.woff2'), buf);
    console.log('ok', it.slug + '-500', buf.length);
  } catch (e) { console.log('ERR', it.slug, String(e)); }
}
