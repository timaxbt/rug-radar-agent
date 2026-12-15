const $ = s => document.querySelector(s);
const esc = s => String(s == null ? '' : s).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const sleep = ms => new Promise(r => setTimeout(r, ms));
const STEP_PACE = Number(new URLSearchParams(location.search).get('pace')) || 650;   // ms between revealed steps (?pace= is used by the demo recorder)
let busy = false;

function chip(sym, mint, extra) {
  return '<button type="button" class="chip" data-q="' + esc(mint) + '">' + esc(sym) + (extra ? '<small>' + esc(extra) + '</small>' : '') + '</button>';
}
function money(x) {
  if (x == null) return 'n/a';
  if (x >= 1e6) return '$' + (x / 1e6).toFixed(2) + 'M';
  if (x >= 1e3) return '$' + (x / 1e3).toFixed(1) + 'K';
  return '$' + x.toFixed(0);
}
async function loadExamples() {
  try {
    const r = await fetch('/api/examples');
    if (!r.ok) throw new Error('x');
    const d = await r.json();
    $('#presets').innerHTML = d.presets.map(p => chip(p.symbol, p.mint, p.name)).join('');
    $('#fresh').innerHTML = d.new.items.slice(0, 6).map(p => chip(p.symbol, p.mint, money(p.reserve))).join('') || '<i class="muted">none right now</i>';
    $('#trend').innerHTML = d.trending.items.slice(0, 6).map(p => chip(p.symbol, p.mint, money(p.reserve))).join('') || '<i class="muted">none right now</i>';
    $('#ex-src').textContent = 'Lists from CoinGecko ' + d.new.endpoint + ' and ' + d.trending.endpoint + ' at ' + d.new.at + ', only SOL/USDC/USDT pairs with plausible reserves. Not recommendations.';
  } catch (e) {
    $('#presets').innerHTML = '<i class="muted">Examples unavailable. Paste a mint instead.</i>';
    $('#fresh').innerHTML = ''; $('#trend').innerHTML = '';
  }
}
document.addEventListener('click', e => {
  const c = e.target.closest('.chip');
  if (c) { $('#q').value = c.dataset.q; $('#f').requestSubmit(); }
});

function stepHtml(s) {
  return '<li class="step ' + (s.ok ? '' : 'fail') + '" id="step-' + s.n + '">' +
    '<div class="sh"><span class="sn">' + s.n + '</span><span class="st">' + esc(s.title) + '</span><span class="tool">' + esc(s.tool) + '</span></div>' +
    '<div class="ep">' + esc(s.endpoint) + ' · ' + esc(s.at) + (s.ms ? ' · ' + s.ms + ' ms' : '') + '</div>' +
    '<ul class="sl">' + s.lines.map(l => '<li>' + esc(l) + '</li>').join('') + '</ul>' +
    (s.meaning ? '<div class="mean">' + esc(s.meaning) + '</div>' : '') + '</li>';
}
const ICON = {bad: '!', warn: '!', ok: '✓'};
const WORD = {bad: 'Red flag', warn: 'Caution', ok: 'Pass', na: 'No data'};
function reason(f, sev) {
  return '<li><span class="ic ' + sev + '">' + ICON[sev] + '</span><span>' + esc(f.text) + '<a class="cite" href="#step-' + f.step + '">step ' + f.step + '</a></span></li>';
}
function verdictHtml(v) {
  const cls = v.verdict === 'Looks OK' ? 'ok' : v.verdict === 'Careful' ? 'warn' : 'bad';
  let h = '<div class="card"><div class="v-head">' + (v.token.image ? '<img src="' + esc(v.token.image) + '" alt="" referrerpolicy="no-referrer">' : '') +
    '<div><div class="nm">' + esc(v.token.name) + ' <span class="muted">' + esc(v.token.symbol) + '</span></div><div class="mn">' + esc(v.token.mint) + '</div></div>' +
    '<div class="pill ' + cls + '">' + esc(v.verdict.toUpperCase()) + '</div></div>';
  h += '<p class="sum">' + esc(v.summary) + '</p><div class="cats">' + v.cats.map(c =>
    '<div class="cat ' + c.status + '"><b>' + esc(c.cat) + '</b><span class="s">' + WORD[c.status] + '</span></div>').join('') + '</div>';
  if (v.why.length) {
    h += '<div class="sec">Why</div><ul class="rs">' + v.why.map(f => reason(f, f.sev)).join('') + '</ul>';
  } else {
    h += '<div class="sec">Why</div><ul class="rs"><li><span class="ic ok">✓</span><span>No red flags or cautions fired.</span></li></ul>';
  }
  if (v.passed.length) h += '<div class="sec">Passed checks</div><ul class="rs pass">' + v.passed.map(f => reason(f, 'ok')).join('') + '</ul>';
  if (v.notes.length) h += '<div class="sec">Notes</div><ul class="rs pass">' + v.notes.map(f => '<li><span class="ic warn">i</span><span>' + esc(f.text) + '<a class="cite" href="#step-' + f.step + '">step ' + f.step + '</a></span></li>').join('') + '</ul>';
  h += '<div class="disc"><b>Not financial advice.</b> A snapshot of public data at ' + esc(v.ran_at) + ' UTC: it screens for obvious red flags and cannot prove a token is safe. Data by CoinGecko API and Solana RPC.</div></div>';
  return h;
}

$('#f').addEventListener('submit', async ev => {
  ev.preventDefault();
  const q = $('#q').value.trim();
  if (!q || busy) return;
  busy = true; $('#go').disabled = true;
  $('#out').classList.remove('hidden');
  $('#trace').innerHTML = '';
  $('#trace-meta').textContent = '';
  $('#v-meta').textContent = '';
  $('#verdict').innerHTML = '<div class="wait"><span class="sweep"></span>Investigating… the verdict appears after the last check.</div>';
  const t0 = performance.now();
  try {
    const r = await fetch('/api/run?q=' + encodeURIComponent(q));
    if (!r.ok) {
      const j = await r.json().catch(() => ({}));
      throw new Error(j.message || ('HTTP ' + r.status));
    }
    const rd = r.body.getReader(), dec = new TextDecoder();
    let buf = '', queue = [], done = false, drain = null;
    const pump = async () => {
      while (queue.length || !done) {
        if (!queue.length) { await sleep(60); continue; }
        const e = queue.shift();
        if (e.type === 'step') {
          $('#trace').insertAdjacentHTML('beforeend', stepHtml(e));
          $('#trace-meta').textContent = e.n + ' step' + (e.n > 1 ? 's' : '');
          await sleep(STEP_PACE);
        } else if (e.type === 'verdict') {
          $('#verdict').innerHTML = verdictHtml(e);
          $('#v-meta').textContent = e.steps + ' steps · ' + ((performance.now() - t0) / 1000).toFixed(1) + ' s';
        } else if (e.type === 'error') {
          $('#verdict').innerHTML = '<div class="err">' + esc(e.message) + '</div>';
        }
      }
    };
    drain = pump();
    for (;;) {
      const {value, done: d} = await rd.read();
      if (d) break;
      buf += dec.decode(value, {stream: true});
      let i;
      while ((i = buf.indexOf('\n')) >= 0) {
        const line = buf.slice(0, i).trim(); buf = buf.slice(i + 1);
        if (line) queue.push(JSON.parse(line));
      }
    }
    done = true; await drain;
  } catch (e) {
    $('#verdict').innerHTML = '<div class="err">' + esc(e.message || 'Something went wrong') + '</div>';
  }
  busy = false; $('#go').disabled = false;
});
loadExamples();
