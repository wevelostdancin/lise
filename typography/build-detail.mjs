
import fs from 'node:fs';
import path from 'node:path';
const OUT = path.resolve('typography');
const html = '<!doctype html><html><head><meta charset="utf-8"><style>' +
  '@font-face{font-family:"is";src:url("fonts/instrument-sans-500.woff2") format("woff2");font-weight:500}' +
  '@font-face{font-family:"is";src:url("fonts/instrument-sans.woff2") format("woff2");font-weight:400}' +
  '@font-face{font-family:"sw";src:url("fonts/switzer.woff2") format("woff2");font-weight:400}' +
  '@font-face{font-family:"sw";src:url("fonts/switzer-500.woff2") format("woff2");font-weight:500}' +
  'body{margin:0;background:#F4F1E8;color:#1B1A17;font-family:"sw"}' +
  '.page{width:1500px;margin:0 auto;padding:60px}' +
  '.row{display:grid;grid-template-columns:1fr 1fr;gap:60px;border-bottom:1px solid #CFC8B8;padding:28px 0}' +
  '.label{font-size:10px;letter-spacing:.14em;text-transform:uppercase;color:#6E6A60;margin-bottom:10px}' +
  '.big{font-size:250px;line-height:.8;letter-spacing:-.02em;white-space:nowrap}' +
  '.big500{font-family:"is";font-weight:500}' +
  '.big400{font-family:"is";font-weight:400}' +
  '.bigsw{font-family:"sw";font-weight:400}' +
  '.lock{display:flex;align-items:baseline;gap:26px}' +
  '.lock .w{font-family:"is";font-weight:500;font-size:120px;line-height:.9;letter-spacing:-.02em}' +
  '.lock .d{font-family:"sw";font-size:20px;letter-spacing:.06em;text-transform:uppercase;color:#3A3731}' +
  '.dark{background:#1B1A17;color:#F4F1E8;padding:40px;margin-top:20px}' +
  '.dark .w{font-family:"is";font-weight:500;font-size:120px;line-height:.9;letter-spacing:-.02em}' +
  '.dark .d{font-family:"sw";font-size:20px;letter-spacing:.06em;text-transform:uppercase;color:#D8D2C3}' +
  '.note{font-family:"sw";font-size:15px;line-height:1.5;color:#3A3731;max-width:40ch;margin-top:12px}' +
  '</style></head><body><div class="page">' +
  '<div class="row"><div><div class="label">Instrument Sans 500 / tracking −2%</div><div class="big big500">Lise</div></div><div><div class="label">Instrument Sans 400 / tracking −2%</div><div class="big big400">Lise</div></div></div>' +
  '<div class="row"><div><div class="label">Switzer 400 / tracking −2%</div><div class="big bigsw">Lise</div></div><div><div class="label">Instrument Sans 500 / lowercase</div><div class="big big500">lise</div></div></div>' +
  '<div class="row"><div><div class="label">Lockup / wordmark + descriptor</div><div class="lock"><span class="w">Lise</span><span class="d">research memory</span></div><div class="note">Descriptor set in Switzer 400, tracked +6%, small caps. The wordmark is Instrument Sans 500, tracked −2%.</div></div><div><div class="label">Reversed</div><div class="dark"><div class="w">Lise</div><div class="d">research memory</div></div></div></div>' +
  '</div></body></html>';
fs.writeFileSync(path.join(OUT, 'wordmark-detail.html'), html);
console.log('ok');
