
import fs from 'node:fs';
import path from 'node:path';

const OUT = path.resolve('typography');
const FONTS = path.join(OUT, 'fonts');
fs.mkdirSync(FONTS, { recursive: true });

const UA = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36';

const items = [
  { slug:'newsreader', family:'Newsreader', source:'google', css:'https://fonts.googleapis.com/css2?family=Newsreader:opsz,wght@6..72,400&display=swap' },
  { slug:'source-serif-4', family:'Source Serif 4', source:'google', css:'https://fonts.googleapis.com/css2?family=Source+Serif+4:opsz,wght@8..60,400&display=swap' },
  { slug:'spectral', family:'Spectral', source:'google', css:'https://fonts.googleapis.com/css2?family=Spectral:wght@400&display=swap' },
  { slug:'literata', family:'Literata', source:'google', css:'https://fonts.googleapis.com/css2?family=Literata:opsz,wght@7..72,400&display=swap' },
  { slug:'instrument-serif', family:'Instrument Serif', source:'google', css:'https://fonts.googleapis.com/css2?family=Instrument+Serif&display=swap' },
  { slug:'ibm-plex-serif', family:'IBM Plex Serif', source:'google', css:'https://fonts.googleapis.com/css2?family=IBM+Plex+Serif:wght@400&display=swap' },
  { slug:'ibm-plex-sans', family:'IBM Plex Sans', source:'google', css:'https://fonts.googleapis.com/css2?family=IBM+Plex+Sans:wght@400&display=swap' },
  { slug:'bespoke-serif', family:'Bespoke Serif', source:'fontshare', css:'https://api.fontshare.com/v2/css?f[]=bespoke-serif@400&display=swap' },
  { slug:'sentient', family:'Sentient', source:'fontshare', css:'https://api.fontshare.com/v2/css?f[]=sentient@400&display=swap' },
  { slug:'zodiak', family:'Zodiak', source:'fontshare', css:'https://api.fontshare.com/v2/css?f[]=zodiak@400&display=swap' },
  { slug:'gambetta', family:'Gambetta', source:'fontshare', css:'https://api.fontshare.com/v2/css?f[]=gambetta@400&display=swap' },
  { slug:'erode', family:'Erode', source:'fontshare', css:'https://api.fontshare.com/v2/css?f[]=erode@400&display=swap' },
  { slug:'general-sans', family:'General Sans', source:'fontshare', css:'https://api.fontshare.com/v2/css?f[]=general-sans@400&display=swap' },
  { slug:'switzer', family:'Switzer', source:'fontshare', css:'https://api.fontshare.com/v2/css?f[]=switzer@400&display=swap' },
];

async function fetchText(url) {
  const r = await fetch(url, { headers: { 'User-Agent': UA } });
  if (!r.ok) throw new Error(url + ' -> ' + r.status);
  return await r.text();
}

for (const it of items) {
  try {
    const css = await fetchText(it.css);
    let url = null;
    if (it.source === 'google') {
      const blocks = css.split('@font-face').slice(1);
      for (const b of blocks) {
        if (b.includes('U+0000-00FF')) {
          const m = b.match(/url\((https:[^)]+\.woff2)\)/);
          if (m) { url = m[1]; break; }
        }
      }
      if (!url) {
        const m = css.match(/url\((https:[^)]+\.woff2)\)/);
        if (m) url = m[1];
      }
    } else {
      const m = css.match(/url\('([^']+\.woff2)'\)/);
      if (m) url = m[1].startsWith('//') ? 'https:' + m[1] : m[1];
    }
    if (!url) throw new Error('no woff2 url');
    const bin = await fetch(url, { headers: { 'User-Agent': UA } });
    if (!bin.ok) throw new Error(url + ' -> ' + bin.status);
    const buf = Buffer.from(await bin.arrayBuffer());
    fs.writeFileSync(path.join(FONTS, it.slug + '.woff2'), buf);
    console.log(it.slug, buf.length, 'bytes', url.slice(0, 80));
  } catch (e) {
    console.log('FAIL', it.slug, String(e));
  }
}
