/* GenieUI — renders the card DSL (04 §8) and the mist (02 §6). Talks to the native side via webkit message handlers. */
(function () {
  'use strict';
  const root = document.getElementById('root');
  const post = (m) => { try { window.webkit.messageHandlers.genie.postMessage(m); } catch (e) { /* not in WKWebView */ } };
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const el = (tag, cls, html) => { const e = document.createElement(tag); if (cls) e.className = cls; if (html != null) e.innerHTML = html; return e; };

  /* ---------------------------------------------------------------- sigils (5×5 pixel icons) */
  const SIGILS = {
    spark: ['..X..', '.XXX.', 'XXXXX', '.XXX.', '..X..'],
    chart: ['X....', 'X..X.', 'X..X.', 'XX.XX', 'XXXXX'],
    doc: ['XXXX.', 'X..XX', 'X...X', 'X...X', 'XXXXX'],
    code: ['.X.X.', 'X...X', 'X...X', 'X...X', '.X.X.'],
    link: ['..XXX', '...XX', '..X.X', '.X...', 'X....'],
    file: ['XXX..', 'X.XX.', 'X..XX', 'X...X', 'XXXXX'],
    check: ['.....', '....X', 'X..X.', '.XX..', '..X..'],
    alert: ['..X..', '..X..', '..X..', '.....', '..X..'],
    clock: ['.XXX.', 'X.X.X', 'X.XXX', 'X...X', '.XXX.'],
    search: ['XXX..', 'X.X..', 'XXX..', '...X.', '....X'],
    mail: ['XXXXX', 'XX.XX', 'X.X.X', 'X...X', 'XXXXX'],
    user: ['.XXX.', '.XXX.', '..X..', 'XXXXX', 'X...X'],
    window: ['XXXXX', 'XXXXX', 'X...X', 'X...X', 'XXXXX'],
    task: ['XXXXX', '.....', 'XXX..', '.....', 'XXXX.'],
    stack: ['.XXXX', '.X..X', 'XXXXX', 'X..X.', 'XXXX.'],
    pin: ['.XXX.', 'XXXXX', '.XXX.', '..X..', '..X..'],
  };
  function sigil(name) {
    const rows = SIGILS[name] || SIGILS.spark;
    let r = '';
    rows.forEach((row, y) => [...row].forEach((c, x) => { if (c === 'X') r += `<rect x="${x * 3}" y="${y * 3}" width="2.4" height="2.4" rx=".3"/>`; }));
    return `<svg class="sigil" viewBox="0 0 15 15" fill="currentColor">${r}</svg>`;
  }

  /* ---------------------------------------------------------------- markdown
     What AIs send (Claude Code's genie_show markdown, text blocks): headings, lists (nested, - [ ] tasks), tables,
     fenced code, quotes, rules; inline code, bold, italic, strike, links. Line breaks inside a paragraph are kept. */
  /* One value as text: objects and arrays as JSON (never "[object Object]"). */
  const str = (v) => (v == null ? '' : typeof v === 'object' ? JSON.stringify(v) : String(v));
  function md(s) {   // inline
    let h = esc(str(s));
    const codes = [];
    h = h.replace(/`([^`]+)`/g, (_, c) => { codes.push(c); return `\u0001${codes.length - 1}\u0001`; });
    h = h.replace(/\*\*([^*]+?)\*\*/g, '<b>$1</b>').replace(/__([^_\s][^_]*?)__/g, '<b>$1</b>');
    h = h.replace(/(^|[^*\w])\*([^*\s][^*]*?)\*(?![*\w])/g, '$1<i>$2</i>');
    h = h.replace(/~~([^~]+)~~/g, '<s>$1</s>');
    h = h.replace(/\[([^\]]+)\]\(((?:https?:|file:|\/)[^)\s]+)\)/g, '<a href="$2" data-open="$2">$1</a>');
    h = h.replace(/(^|[\s(（：:])(https?:\/\/[^\s<)）]+[^\s<)）.,;:!?。，；！？])/g, '$1<a href="$2" data-open="$2">$2</a>');
    return h.replace(/\u0001(\d+)\u0001/g, (_, i) => `<code>${codes[+i]}</code>`);
  }
  const LIST_RX = /^(\s*)([-*+•]|\d{1,3}[.)])\s+(.*)$/;
  function mdCells(l) {
    let t = l.trim().replace(/\\\|/g, '\u0002');
    if (t.startsWith('|')) t = t.slice(1);
    if (t.endsWith('|')) t = t.slice(0, -1);
    return t.split('|').map((c) => c.trim().replace(/\u0002/g, '|'));
  }
  const isNumCell = (v) => v === '' || v == null || /^([—–-]|n\/?a)$/i.test(String(v).trim()) ||
    /^[-+]?[¥$€£]?\s*[\d,]+(\.\d+)?(\s*\/\s*[\d,]+(\.\d+)?)?\s*(%|％|万|亿|[kKmMgGT]B?|ms|s|x|×)?$/.test(String(v).trim());
  function tableHtml(cols, rows, aligns) {
    const num = cols.map((_, ci) => rows.length > 0 && rows.some((r) => r[ci] !== '' && r[ci] != null) && rows.every((r) => isNumCell(r[ci])));
    const cls = (ci) => (aligns && aligns[ci] ? ` style="text-align:${aligns[ci]}"` : num[ci] ? ' class="num"' : '');
    return `<table class="tbl">${cols.length ? `<tr>${cols.map((c, i) => `<th${cls(i)}>${md(c)}</th>`).join('')}</tr>` : ''}` +
      rows.map((r) => `<tr>${(cols.length ? cols.map((_, i) => r[i]) : r).map((c, i) => `<td${cls(i)}>${md(c)}</td>`).join('')}</tr>`).join('') + '</table>';
  }
  function mdList(items) {
    const base = Math.min(...items.map((x) => x.ind));
    let k = 0;
    const level = (ind) => {
      const ord = items[k].ord;
      let h = ord ? `<ol${items[k].n > 1 ? ` start="${items[k].n}"` : ''}>` : '<ul>';
      while (k < items.length && items[k].ind >= ind) {
        if (items[k].ind > ind) {   // deeper: a list inside the item before
          const sub = level(items[k].ind);
          h = h.endsWith('</li>') ? h.slice(0, -5) + sub + '</li>' : h + `<li class="bare">${sub}</li>`;
          continue;
        }
        let t = items[k].text, box = '';
        const task = t.match(/^\[([ xX])\]\s+(.*)$/);
        if (task) { box = `<span class="tick${task[1] === ' ' ? '' : ' on'}"></span>`; t = task[2]; }
        h += `<li${task ? ' class="task"' : ''}>${box}${t.split('\n').map(md).join('<br>')}</li>`;
        k++;
      }
      return h + (ord ? '</ol>' : '</ul>');
    };
    let out = '';
    while (k < items.length) out += level(base);
    return out;
  }
  function mdBlocks(src) {
    const lines = str(src).replace(/\r\n?/g, '\n').split('\n');
    let out = '', para = [], i = 0, m;
    const flush = () => { if (para.length) { out += `<p>${para.map(md).join('<br>')}</p>`; para = []; } };
    const sep = (l) => l != null && l.includes('|') && l.includes('-') && /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/.test(l);
    while (i < lines.length) {
      const l = lines[i];
      if (/^\s*(```|~~~)/.test(l)) {   // fenced code
        flush();
        const fence = l.trim().slice(0, 3), body = [];
        i++;
        while (i < lines.length && !lines[i].trim().startsWith(fence)) body.push(lines[i++]);
        i++;
        out += `<pre class="code">${esc(body.join('\n'))}</pre>`;
        continue;
      }
      if (!l.trim()) { flush(); i++; continue; }
      if ((m = l.match(/^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/))) { flush(); out += `<div class="mh mh${Math.min(m[1].length, 4)}">${md(m[2])}</div>`; i++; continue; }
      if (/^\s{0,3}([-*_])(\s*\1){2,}\s*$/.test(l)) { flush(); out += '<hr>'; i++; continue; }
      if (l.includes('|') && sep(lines[i + 1])) {
        flush();
        const head = mdCells(l);
        const aligns = mdCells(lines[i + 1]).map((c) => (/^:.*:$/.test(c) ? 'center' : /:$/.test(c) ? 'right' : ''));
        const rows = [];
        i += 2;
        while (i < lines.length && lines[i].trim() && lines[i].includes('|')) rows.push(mdCells(lines[i++]));
        out += `<div class="tblwrap">${tableHtml(head, rows, aligns.some(Boolean) ? aligns : null)}</div>`;
        continue;
      }
      if (/^\s{0,3}>/.test(l)) {
        flush();
        const q = [];
        while (i < lines.length && (m = lines[i].match(/^\s{0,3}>\s?(.*)$/))) { q.push(m[1]); i++; }
        out += `<blockquote>${mdBlocks(q.join('\n'))}</blockquote>`;
        continue;
      }
      if (LIST_RX.test(l)) {
        flush();
        const items = [];
        while (i < lines.length) {
          const x = lines[i];
          if ((m = x.match(LIST_RX))) {
            items.push({ ind: m[1].replace(/\t/g, '    ').length, ord: /\d/.test(m[2]), n: parseInt(m[2], 10) || 1, text: m[3] });
            i++;
          } else if (x.trim() && /^\s{2,}/.test(x) && items.length) {   // the item goes on, indented
            items[items.length - 1].text += '\n' + x.trim(); i++;
          } else if (!x.trim() && LIST_RX.test(lines[i + 1] || '')) i++;   // a blank line between items
          else break;
        }
        out += mdList(items);
        continue;
      }
      para.push(l.trim());
      i++;
    }
    flush();
    return out;
  }

  /* ---------------------------------------------------------------- charts (SVG) */
  const num = (v) => (typeof v === 'number' ? v : parseFloat(String(v ?? '').replace(/[,%％¥$€£\s]/g, '')) || 0);
  /* Chart data as AIs send it: [{x, y}], [[x, y]], [numbers], or {label: value}. */
  function chartData(b) {
    const xk = b.x || 'x', yk = b.y || 'y';
    let d = b.data;
    if (d && typeof d === 'object' && !Array.isArray(d)) d = Object.entries(d).map(([k, v]) => ({ [xk]: k, [yk]: v }));
    if (!Array.isArray(d)) return [];
    return d.slice(-60).map((p, i) => (Array.isArray(p) ? { [xk]: p[0], [yk]: p[1] }
      : p && typeof p === 'object' ? p : { [xk]: i + 1, [yk]: p }));
  }
  const fmtNum = (v) => (Math.abs(v) >= 1e6 ? (v / 1e6).toFixed(1) + 'M' : Math.abs(v) >= 1e4 ? (v / 1e3).toFixed(0) + 'k'
    : Number.isInteger(v) ? String(v) : v.toFixed(Math.abs(v) < 1 ? 2 : 1));
  function chart(b, width) {
    const data = chartData(b);
    const xk = b.x || 'x', yk = b.y || 'y';
    const W = Math.max(120, width), H = +b.height || 150, pad = { l: 6, r: 6, t: 16, b: 20 };
    if (!data.length) return `<div class="empty">${b.empty ? esc(b.empty) : '还没有数据'}</div>`;
    const ys = data.map((d) => num(d[yk]));
    const max = Math.max(1e-9, ...ys), min = Math.min(0, ...ys);
    const iw = W - pad.l - pad.r, ih = H - pad.t - pad.b;
    const sy = (v) => pad.t + ih - ((v - min) / (max - min || 1)) * ih;
    const gid = 'g' + Math.random().toString(36).slice(2, 7);
    let s = `<svg viewBox="0 0 ${W} ${H}" height="${H}"><defs><linearGradient id="${gid}" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="var(--ion)"/><stop offset="1" stop-color="var(--tide)" stop-opacity=".55"/></linearGradient></defs>`;
    const mark = b.mark || 'bar';
    if (mark === 'pie' || mark === 'donut') {
      const tot = ys.reduce((a, c) => a + Math.max(c, 0), 0) || 1;
      const cx = W / 2, cy = H / 2, R = Math.min(W, H) / 2 - 8, r = R * 0.62;
      const cols = ['var(--ion)', 'var(--tide)', 'var(--orchid)', 'var(--ember)', 'var(--warn)', 'var(--fg3)'];
      let a0 = -Math.PI / 2;
      data.forEach((d, i) => {
        const a1 = a0 + (Math.max(ys[i], 0) / tot) * Math.PI * 2;
        const L = a1 - a0 > Math.PI ? 1 : 0;
        const p = (a, rr) => `${cx + Math.cos(a) * rr},${cy + Math.sin(a) * rr}`;
        s += `<path d="M${p(a0, R)} A${R},${R} 0 ${L} 1 ${p(a1, R)} L${p(a1, r)} A${r},${r} 0 ${L} 0 ${p(a0, r)}Z" fill="${cols[i % cols.length]}" opacity=".9"/>`;
        a0 = a1;
      });
      s += '</svg>';
      const legend = data.map((d, i) => `<span style="color:${['var(--ion)', 'var(--tide)', 'var(--orchid)', 'var(--ember)', 'var(--warn)', 'var(--fg3)'][i % 6]}">■</span> ${esc(str(d[xk]))} ${esc(str(d[yk]))}`).join('　');
      return s + `<div class="meta" style="margin-top:6px">${legend}</div>`;
    }
    const n = Math.max(data.length, 1);
    if (mark === 'bar') {
      const bw = Math.min(42, (iw / n) * 0.62);
      data.forEach((d, i) => {
        const cx = pad.l + (i + 0.5) * (iw / n);
        const y = sy(ys[i]), y0 = sy(Math.max(min, 0));
        s += `<rect x="${cx - bw / 2}" y="${Math.min(y, y0)}" width="${bw}" height="${Math.max(2, Math.abs(y0 - y))}" rx="4" fill="url(#${gid})"/>`;
        if (n <= 12) s += `<text class="v" x="${cx}" y="${Math.min(y, y0) - 5}" text-anchor="middle">${esc(str(d[yk]))}</text>`;
        if (n <= 14) s += `<text x="${cx}" y="${H - 5}" text-anchor="middle">${esc(str(d[xk]))}</text>`;
      });
    } else {
      const px = (i) => pad.l + (n === 1 ? iw / 2 : (i / (n - 1)) * iw);
      const pts = data.map((d, i) => `${px(i)},${sy(ys[i])}`).join(' ');
      // a faint line at the top value, labelled, so the curve has a scale
      s += `<line x1="${pad.l}" x2="${W - pad.r}" y1="${pad.t}" y2="${pad.t}" stroke="var(--line)" stroke-dasharray="2 3"/>` +
        `<text x="${pad.l}" y="${pad.t - 5}">${esc(fmtNum(max))}</text>`;
      if (mark === 'area' || mark === 'line') {
        s += `<polygon points="${px(0)},${sy(Math.max(min, 0))} ${pts} ${px(n - 1)},${sy(Math.max(min, 0))}" fill="url(#${gid})" opacity="${mark === 'area' ? .5 : .18}"/>`;
      }
      s += `<polyline points="${pts}" fill="none" stroke="var(--ion)" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>`;
      data.forEach((d, i) => { if (n <= 16) s += `<rect x="${px(i) - 2}" y="${sy(ys[i]) - 2}" width="4" height="4" fill="var(--tide)"/>`; });
      // the latest value at the end of the line
      s += `<text class="v" x="${px(n - 1)}" y="${Math.max(pad.t + 10, sy(ys[n - 1]) - 7)}" text-anchor="end">${esc(str(data[n - 1][yk]))}</text>`;
      const step = Math.ceil(n / 6);
      // x labels: the first starts at the left edge, the last ends at the right one (never cut off)
      data.forEach((d, i) => {
        if (i % step !== 0 && i !== n - 1) return;
        if (i !== n - 1 && n - 1 - i < step * 0.6) return;   // too close to the last one
        const a = n > 1 && i === 0 ? 'start' : n > 1 && i === n - 1 ? 'end' : 'middle';
        s += `<text x="${px(i)}" y="${H - 5}" text-anchor="${a}">${esc(str(d[xk]))}</text>`;
      });
    }
    return s + '</svg>';
  }

  function spark(values) {
    const v = values.slice(-30).map(num), W = 70, H = 22;
    const mx = Math.max(...v), mn = Math.min(...v);
    const pts = v.map((y, i) => `${(i / Math.max(v.length - 1, 1)) * W},${H - ((y - mn) / (mx - mn || 1)) * H}`).join(' ');
    return `<svg width="${W}" height="${H}"><polyline points="${pts}" fill="none" stroke="var(--tide)" stroke-width="1.6"/></svg>`;
  }

  /* ---------------------------------------------------------------- blocks */
  let card = null, spec = null, cardWidth = 352;
  /* Health (docs/02 §7.11): what happened inside the card since it was last rendered — script errors in canvas blocks,
     blocks that failed to draw, local requests and live sources — so the AI that made the card can be told. */
  let health = null;
  function resetHealth() { health = { at: Date.now(), errors: [], fetch: { ok: 0, fail: 0, last: null }, sources: {} }; }
  resetHealth();
  let healthTimer = 0, renderID = null;
  function healthChanged() {
    clearTimeout(healthTimer);
    healthTimer = setTimeout(() => {
      health.pendingCanvas = card?.querySelectorAll('iframe.canvas:not([data-loaded])').length || 0;
      post({ type: 'health', health, renderID });
    }, 250);
  }
  function noteError(where, msg, extra) {
    const e = Object.assign({ at: Date.now(), where: String(where || ''), msg: String(msg || '').slice(0, 400) }, extra || {});
    const last = health.errors[health.errors.length - 1];
    if (last && last.msg === e.msg && last.where === e.where) { last.n = (last.n || 1) + 1; last.at = e.at; }
    else { health.errors.push(e); if (health.errors.length > 20) health.errors.shift(); }
    healthChanged();
  }
  /* Live data (docs/02 §7.12): the latest value of each of the card's sources; blocks with {{name.path}} show it. */
  const liveData = {};
  let services = {};   // card services: name → http://127.0.0.1:port (docs/02 §7.13)
  /* Redraw only the blocks that show live data (a canvas is never reloaded for it: it gets Genie.on('data')). */
  function redrawBound() {
    if (!card) return;
    const blocks = card.querySelector('.blocks');
    if (!blocks) return;
    const kids = [...blocks.children];
    const list = (spec && spec.blocks || []).filter((b) => !(b && b.type === 'actions' && spec.chips !== false && !b.inline));
    kids.forEach((k, i) => {
      if (k.dataset.bound !== '1' || !list[i]) return;
      const fresh = wrap(list[i], spec.kind);
      blocks.replaceChild(fresh, k);
    });
    const t = card.querySelector('.head .title');
    if (t && spec && hasTemplate(spec.title)) {
      t.textContent = resolve(spec.title);
      post({ type: 'cardTitle', renderID, title: t.textContent });
    }
    sizeSoon();
  }
  /* The little live mark in the header: a pulse when data arrives, amber when a source is failing. */
  function liveMeta() {
    if (!card || !spec || !spec.sources) return;
    const head = card.querySelector('.head');
    if (!head) return;
    let dot = head.querySelector('.live');
    if (!dot) { dot = el('i', 'live'); const m = head.querySelector('.meta'); head.insertBefore(dot, m ? m.nextSibling : null); }
    const failing = Object.values(health.sources).some((x) => !x.ok);
    dot.className = 'live' + (failing ? ' bad' : ' on');
    dot.title = failing ? Object.entries(health.sources).filter(([, x]) => !x.ok).map(([k, x]) => `${k}：${x.error}`).join('\n') : '实时更新中';
    if (!failing) { dot.classList.remove('beat'); void dot.offsetWidth; dot.classList.add('beat'); }
  }
  const openFolds = new Set();   // fold ids the user opened; survive re-renders of the same card
  const shutFolds = new Set();   // …and the ones they closed (a fold that arrives open stays closed once they close it)

  function act(action, btn) {
    if (!action) return;
    if (action.copy != null) {
      const t = typeof action.copy === 'string' ? action.copy : (spec && spec.title) || '';
      navigator.clipboard && navigator.clipboard.writeText(t).catch(() => {});
    }
    if (card) {
      const vals = {};
      card.querySelectorAll('[data-name]').forEach((f) => { vals[f.dataset.name] = f.dataset.value ?? f.value; });
      if (Object.keys(vals).length) action = Object.assign({ values: vals }, action);
    }
    if (btn) { btn.disabled = true; setTimeout(() => { btn.disabled = false; }, 1200); }
    // Hand the card as it looks right now to the app/brain: it needs it to update the right card.
    const msg = { type: 'action', action };
    if (spec) msg.spec = spec;
    // inside a collection: the action belongs to the card the entry is (its owner gets it, with that card's spec)
    if (actMember && spec && Array.isArray(spec.blocks)) {
      const f = spec.blocks.find((x) => x && x.type === 'fold' && x.id === actMember);
      if (f && f.member) { msg.member = actMember; msg.memberSpec = { title: f.title, blocks: f.blocks }; }
    }
    post(msg);
  }
  /* A plugin card whose plugin was switched off (docs/11 §6.3): its tool buttons go grey, the header says why. */
  function pluginOff() {
    if (!card) return;
    card.querySelectorAll('button[data-tool]').forEach((b) => { b.disabled = true; b.title = '插件已停用'; b.onclick = null; });
    const m = card.querySelector('.meta'); if (m) m.textContent = '插件已停用';
  }
  let actMember = null;   // the collection entry the current click / key belongs to (set in the capture phase)

  // Embedded HTML (canvas) talks to Genie through window.Genie.send({...}) and window.fetch (loopback only; the app
  // makes the request, so no CORS and no CSP connect-src are involved).
  const reqs = new Map();          // our own request id -> {id: the iframe's id, src, token}
  let reqSeq = 0;
  const portsByToken = new Map();  // per-iframe token -> its MessagePort (a direct channel for results)
  const fromCanvas = (src) => !!card && [...card.querySelectorAll('iframe.canvas')].some((f) => f.contentWindow === src);
  /* Keyboard (feedback 2026-12-05): a field, a checklist or a canvas getting focus asks the app for the keyboard, so
     typing, arrows, Tab and ⌘C/⌘V reach the card. The card shows a soft ring while it has it; Esc hands it back. */
  const wantsKeys = (t) => t && (t.matches('input, textarea, select, [contenteditable], iframe.canvas') || t.closest('.checklist, .choices'));
  document.addEventListener('focusin', (e) => { if (card && wantsKeys(e.target)) post({ type: 'focus' }); });
  window.addEventListener('blur', () => {   // focus moved into a canvas iframe
    setTimeout(() => { const a = document.activeElement; if (card && a && a.matches && a.matches('iframe.canvas')) post({ type: 'focus' }); }, 0);
  });
  /* Right-click on a card: WebKit opens its context menu and the app swaps the items for the card's own (Copy / Ask
     Genie / Save / Pin …, GenieWebView.willOpenMenu). This only tells the app what was under the pointer; editable
     text keeps the system's Cut / Copy / Paste. Never preventDefault here: that would cancel the menu itself. */
  document.addEventListener('contextmenu', (e) => {
    if (!card) return;
    const t = e.target;
    const editable = !!(t && t.closest && t.closest('input, textarea, [contenteditable]'));
    const l = !editable && t && t.closest && t.closest('[data-open], [data-target], a[href]');
    const f = t && t.closest && t.closest('.fold[data-id]');
    post({ type: 'menuctx', editable, selection: String(window.getSelection() || '').trim().slice(0, 20000),
           link: l ? (l.dataset.open || l.dataset.target || l.getAttribute('href')) : null,
           fold: f ? { id: f.dataset.id, title: f.dataset.title || '', detach: f.dataset.detach === '1' } : null });
  });
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape' || !card) return;
    const a = document.activeElement;
    if (a && a.blur && a !== document.body) a.blur();
    post({ type: 'unfocus' });
  });
  window.addEventListener('focus', () => { if (card) card.classList.add('focused'); });

  window.addEventListener('message', (e) => {
    const d = e.data;
    if (!d || !fromCanvas(e.source)) return;
    if (d.__geniePort !== undefined) { if (e.ports && e.ports[0]) portsByToken.set(String(d.__geniePort), e.ports[0]); return; }
    if (d.__genie !== undefined) { act(d.__genie); return; }
    if (d.__genieHeight !== undefined) { fitCanvas(e.source, d.__genieHeight || {}); return; }
    if (d.__genieLog !== undefined) {
      const l = d.__genieLog || {};
      if (l.level === 'error') noteError('canvas', l.msg); else { health.warnings = (health.warnings || 0) + 1; healthChanged(); }
      return;
    }
    if (d.__genieStore !== undefined) {   // the card's store: kept in its spec, so it is saved and restored with it
      const x = d.__genieStore || {};
      if (!spec) return;
      spec.store = spec.store || {};
      if (x.remove) delete spec.store[x.k]; else spec.store[String(x.k)] = x.v;
      specChanged();
      return;
    }
    if (d.__genieFetch !== undefined) {
      // Give the request our own id: it survives the JS/Swift round trip unchanged, and the iframe's id stays ours
      // to hand back. (Native returns this id; we map it to the iframe's pending promise.)
      const pid = ++reqSeq;
      reqs.set(pid, { id: d.__genieFetch, src: e.source, token: String(d.token || ''), url: String(d.url || ''), method: String(d.method || 'GET') });
      post({ type: 'fetch', id: pid, url: d.url, method: d.method, headers: d.headers || {}, body: d.body });
    }
  });
  /* A canvas told us how tall its page is: the frame follows (never below the height it was given, at most 1200).
     A page whose height follows the frame's own (100vh plus padding) would keep growing: after a few equal steps the
     frame stops following it. */
  function fitCanvas(src, m) {
    const f = card && [...card.querySelectorAll('iframe.canvas')].find((x) => x.contentWindow === src);
    if (!f || f.classList.contains('fill') || f.dataset.fit === 'fixed') return;
    const cur = parseFloat(f.style.height) || f.getBoundingClientRect().height;
    const content = +m.content || 0, docH = +m.doc || 0;
    let want = content >= 8 ? content : 0;   // nothing measurable (empty, or all absolutely placed): keep the height
    if (docH > cur + 1) want = Math.max(want, docH);   // it overflows (absolutely placed things count here)
    if (!want) return;
    want = Math.round(clamp(Math.max(want, +f.dataset.min || 0), 24, 1200));
    if (Math.abs(want - cur) < 2) return;
    const step = want - cur;
    if (step > 0 && Math.abs(step - (+f.dataset.step || 0)) < 2) {
      f.dataset.streak = String((+f.dataset.streak || 0) + 1);
      if (+f.dataset.streak >= 3) { f.dataset.fit = 'fixed'; return; }
    } else f.dataset.streak = '0';
    f.dataset.step = String(step);
    f.style.height = want + 'px';
    if (f.dataset.key) canvasHeights.set(f.dataset.key, want);
    sizeSoon();
  }
  const canvasHeights = new Map();   // a canvas's fitted height, so a redraw of the card doesn't jump
  const canvasKey = (b) => { const h = String(b.html || ''); return `${h.length}:${h.slice(0, 80)}:${h.slice(-80)}`; };
  function fetchResult(pid, status, headers, body, error) {
    const r = reqs.get(pid);
    if (!r) return;
    reqs.delete(pid);
    const bad = !!error || !(status >= 200 && status < 400);
    health.fetch[bad ? 'fail' : 'ok']++;
    health.fetch.last = { url: r.url || '', status: status || 0, error: error || '', at: Date.now() };
    if (bad) noteError('fetch', `${r.method || 'GET'} ${r.url || ''} → ${error || 'HTTP ' + status}`);
    else healthChanged();
    const msg = { __genieFetchResult: r.id, status: status, headers: headers || {}, body: body, error: error };
    const port = portsByToken.get(r.token);
    if (port) { try { port.postMessage(msg); return; } catch (e) { /* fall through to the window */ } }
    r.src.postMessage(msg, '*');
  }

  /* The shapes AIs actually send, made into what the blocks draw. */
  const listOf = (v) => (Array.isArray(v) ? v : v && typeof v === 'object' ? Object.entries(v).map(([k, x]) => ({ k, v: x })) : v == null || v === '' ? [] : [v]);
  function kvItems(v) {
    return listOf(v).map((i) => (Array.isArray(i) ? { k: i[0], v: i[1] }
      : i && typeof i === 'object' ? { k: i.k ?? i.key ?? i.label ?? i.name ?? '', v: i.v ?? i.value ?? i.text ?? '' } : { k: '', v: i }));
  }
  function listItems(v) {
    return listOf(v).map((i) => (i && typeof i === 'object' && !Array.isArray(i)
      ? ('k' in i && 'v' in i && Object.keys(i).length === 2 ? `**${str(i.k)}**：${str(i.v)}` : i.text ?? i.label ?? i.title ?? str(i)) : str(i)));
  }
  /* Table rows as arrays, or as objects (columns = their keys, or the given columns' keys); a bare value is one cell. */
  function tableData(b) {
    let rows = Array.isArray(b.rows) ? b.rows : b.rows && typeof b.rows === 'object' ? Object.values(b.rows) : [];
    const given = Array.isArray(b.columns) ? b.columns : [];
    let cols = given.map((c) => (c && typeof c === 'object' ? str(c.label ?? c.title ?? c.name ?? c.key) : str(c)));
    const objs = rows.filter((r) => r && typeof r === 'object' && !Array.isArray(r));
    if (objs.length) {
      const own = [...new Set(objs.flatMap((r) => Object.keys(r)))];
      const keys = given.map((c) => (c && typeof c === 'object' ? c.key ?? c.field ?? c.name ?? c.label : c));
      const byKey = keys.length && keys.some((k) => own.includes(k));
      const use = byKey ? keys : own;
      if (!cols.length) cols = own;
      rows = rows.map((r) => (Array.isArray(r) ? r : r && typeof r === 'object' ? use.map((k) => r[k]) : [r]));
    } else rows = rows.map((r) => (Array.isArray(r) ? r : [r]));
    return { cols, rows: rows.map((r) => r.map((c) => (c && typeof c === 'object' && !Array.isArray(c) && (c.text ?? c.value ?? c.label) != null ? c.text ?? c.value ?? c.label : c))) };
  }
  const STEP = { done: 'done', ok: 'done', success: 'done', completed: 'done', complete: 'done', finished: 'done', passed: 'done',
    active: 'active', running: 'active', doing: 'active', current: 'active', in_progress: 'active', working: 'active',
    failed: 'failed', fail: 'failed', error: 'failed', danger: 'failed', todo: 'todo', pending: 'todo', waiting: 'todo', queued: 'todo' };
  const stepState = (s) => STEP[String(s || 'todo').toLowerCase()] || 'todo';
  /* A progress value as a percentage: 0–1, 0–100, "37%", or value / max. */
  function pct(v, max) {
    if (v == null || v === '') return 0;
    const n = num(v);
    const p = max ? (n / num(max)) * 100 : /%|％/.test(String(v)) || n > 1 ? n : n * 100;
    return Math.max(0, Math.min(100, Number.isFinite(p) ? p : 0));
  }

  function block(b, kind) {
    if (typeof b === 'string') b = { type: 'text', md: b };
    if (!b || typeof b !== 'object') b = { type: 'text', md: str(b) };
    const t = b.type;
    let e;
    switch (t) {
      case 'heading': e = el('h3', 'heading', md(b.text ?? b.title)); break;
      case 'text': e = el('div', 'text', mdBlocks(b.md ?? b.text ?? b.markdown)); break;
      case 'metric': {
        e = el('div', 'metric');
        const delta = b.delta ? `<span class="delta ${b.trend === 'down' || String(b.delta).startsWith('-') ? 'down' : ''}">${esc(b.delta)}</span>` : '';
        e.innerHTML = `<div>${b.label ? `<div class="lab">${esc(b.label)}</div>` : ''}<span class="val">${esc(str(b.value ?? '—'))}</span><span class="unit">${esc(str(b.unit))}</span></div>${delta}${Array.isArray(b.spark) && b.spark.length > 1 ? spark(b.spark) : ''}`;
        break;
      }
      case 'kv': e = el('div', 'kv', kvItems(b.items).map((i) => `<div class="kvk">${md(i.k)}</div><div class="kvv">${md(i.v)}</div>`).join('')); break;
      case 'list': {
        e = el(b.ordered ? 'ol' : 'ul', 'list');
        const items = listItems(b.items), cut = b.collapsible_after || 7;
        items.forEach((it, i) => { const li = el('li', null, md(it)); if (i >= cut) li.style.display = 'none'; e.appendChild(li); });
        if (items.length > cut) {
          const m = el('div', 'more', `还有 ${items.length - cut} 项`);
          m.onclick = () => { e.querySelectorAll('li').forEach((li) => { li.style.display = ''; }); m.remove(); };
          const w = el('div'); w.appendChild(e); w.appendChild(m); e = w;
        }
        break;
      }
      case 'table': {
        const { cols, rows } = tableData(b);
        const shown = rows.slice(0, b.max_rows || 50);
        e = el('div', 'tblwrap', shown.length || cols.length ? tableHtml(cols, shown) : `<div class="empty">${esc(b.empty || '还没有数据')}</div>`);
        if (rows.length > shown.length) e.appendChild(el('div', 'meta', `还有 ${rows.length - shown.length} 行`));
        break;
      }
      case 'chart': e = el('div', 'chart', chart(b, cardWidth - 36)); break;
      case 'image': e = el('img', 'img'); e.src = b.src; if (b.alt) e.alt = b.alt; break;
      case 'gallery': e = el('div', 'gallery', (b.items || []).map((s) => `<img src="${esc(s.src || s)}">`).join('')); break;
      case 'file': e = el('div', 'link', `<div class="lt">${esc(b.name || (b.path || '').split('/').pop())}</div><div class="lu">${esc(b.path || '')}</div>`); e.dataset.target = b.path || ''; e.onclick = () => act({ open: b.path }); break;
      case 'link': {
        let host = ''; try { host = new URL(b.url).host; } catch (x) { host = b.url || ''; }
        e = el('div', 'link', `<div class="lt">${esc(b.title || host)}</div><div class="lu">${esc(host)}</div>${b.summary ? `<div class="ls">${esc(b.summary)}</div>` : ''}`);
        e.dataset.target = b.url || '';
        e.onclick = () => act({ open: b.url });
        break;
      }
      case 'code': e = el('div', 'code', esc(b.text)); break;
      case 'diff': {
        e = el('div', 'code diff');
        const lines = b.text ? String(b.text).split('\n') : [...String(b.before || '').split('\n').map((l) => '- ' + l), ...String(b.after || '').split('\n').map((l) => '+ ' + l)];
        e.innerHTML = lines.map((l) => `<span class="${l.startsWith('+') ? 'add' : l.startsWith('-') ? 'del' : ''}">${esc(l)}</span>`).join('\n');
        break;
      }
      case 'steps': e = el('ul', 'steps', listOf(b.items).map((s) => {
        const it = s && typeof s === 'object' ? s : { label: s };
        return `<li class="${stepState(it.state ?? it.status)}"><span class="dot"></span><span>${md(it.label ?? it.text ?? it.title ?? '')}</span></li>`;
      }).join('')); break;
      case 'fold': {
        // A disclosure: the header stays, the body folds away. The × clears this entry (the app tells core and re-renders).
        // Open, it shows everything: the whole title, and the whole body — up to max_height (default 300), past that
        // the body scrolls inside the fold, with a slim scrollbar and a fade on the side that has more.
        const isOpen = b.id ? openFolds.has(b.id) || (b.open && !shutFolds.has(b.id)) : !!b.open;
        const det = el('div', 'fold' + (isOpen ? ' open' : '') + (b.member ? ' member' : ''));
        if (b.id) { det.dataset.id = b.id; det.dataset.title = b.title || ''; det.dataset.detach = b.detach ? '1' : '0'; }
        const head = el('div', 'fold-hd', `<span class="chev">▸</span><span class="ft">${esc(b.title || '')}</span><span class="fm">${esc(b.meta || '')}</span>` +
          (b.detach ? `<button class="fp" title="单独显示成一张卡片">${pxSvg(GLYPH.out)}</button>` : '') +
          `<button class="fx" title="${b.member ? '关掉这张卡片' : '清掉这条'}">✕</button>`);
        const body = el('div', 'fold-bd');
        const sc = el('div', 'fold-sc');
        if (b.max_height) sc.style.maxHeight = (typeof b.max_height === 'number' ? b.max_height + 'px' : b.max_height);
        (b.blocks || []).forEach((x) => sc.appendChild(wrap(x)));
        const fade = () => {
          const over = sc.scrollHeight - sc.clientHeight > 2;
          sc.classList.toggle('more-up', over && sc.scrollTop > 2);
          sc.classList.toggle('more-down', over && sc.scrollTop < sc.scrollHeight - sc.clientHeight - 2);
        };
        sc.addEventListener('scroll', fade, { passive: true });
        body.appendChild(sc);
        det.append(head, body);
        if (isOpen) requestAnimationFrame(fade);
        head.onclick = (ev) => {
          if (ev.target.closest('button')) return;
          det.classList.toggle('open');
          if (det.classList.contains('open')) setTimeout(fade, 300);
          if (!b.id) return;
          if (det.classList.contains('open')) { openFolds.add(b.id); shutFolds.delete(b.id); } else { openFolds.delete(b.id); shutFolds.add(b.id); }
        };
        head.querySelector('.fx').onclick = (ev) => {
          ev.stopPropagation();
          if (b.member) { removeFold(b.id); post({ type: 'memberClosed', id: b.id }); }   // a card in a collection: closed
          else act({ notice: b.id });                                                       // an entry of the notices card
        };
        if (b.detach) head.querySelector('.fp').onclick = (ev) => { ev.stopPropagation(); detachFold(b.id); };
        if (b.member) ['click', 'change', 'keydown', 'input'].forEach((k) => body.addEventListener(k, () => {
          actMember = b.id; setTimeout(() => { actMember = null; }, 0);
        }, true));
        e = det;
        break;
      }
      case 'checklist': {
        e = el('div', 'checklist');
        (b.items || []).forEach((it, i) => {
          const item = typeof it === 'string' ? { text: it } : it;
          const row = el('div', 'ck' + (item.done ? ' on' : ''), `<span class="box">${item.done ? '✓' : ''}</span><span class="tx">${esc(item.text)}</span>`);
          row.onclick = () => {
            const on = !row.classList.contains('on');
            row.classList.toggle('on', on);
            row.querySelector('.box').textContent = on ? '✓' : '';
            act({ check: i, done: on, text: item.text });   // the brain hears about it and can rewrite the card
          };
          e.appendChild(row);
        });
        break;
      }
      case 'quote': e = el('div', 'quote', md(b.text)); break;
      case 'callout': e = el('div', `callout ${esc(b.tone || '')}`, md(b.text)); break;
      case 'confirm': e = el('div', 'confirm', `<div class="sum">${esc(b.summary)}</div>${b.details ? `<div class="det">${esc(b.details)}</div>` : ''}`); if (b.danger) card && card.classList.add('tone-danger'); break;
      case 'progress': {
        const p = pct(b.value, b.max);
        const bar = `<div class="progress"><i style="width:${p}%"></i></div>`;
        const lab = b.label ?? b.text ?? b.title;
        e = lab != null && lab !== '' || b.show_value
          ? el('div', 'prog', `<div class="prog-hd"><span>${md(lab ?? '')}</span><span class="pv">${esc(b.value_text ?? `${Math.round(p)}%`)}</span></div>${bar}`)
          : el('div', 'progress', `<i style="width:${p}%"></i>`);
        break;
      }
      case 'divider': e = el('div', 'divider'); break;
      case 'input': {
        e = el('div', 'field');
        if (b.label) e.appendChild(el('label', null, esc(b.label)));
        if (b.field === 'choice') {
          const box = el('div', 'choices');
          (b.options || []).forEach((o, i) => {
            const c = el('button', 'choice', `<span class="no">${i + 1}</span>${esc(o.label || o)}`);
            c.onclick = () => { box.querySelectorAll('.choice').forEach((x) => x.classList.remove('on')); c.classList.add('on'); box.dataset.value = o.value ?? o.label ?? o; if (b.submit !== false) act({ choice: box.dataset.value, index: i + 1, name: b.name }); };
            box.appendChild(c);
          });
          box.dataset.name = b.name || 'choice';
          e.appendChild(box);
        } else {
          const i = el(b.field === 'textarea' ? 'textarea' : 'input');
          if (b.field !== 'textarea') i.type = b.field === 'date' ? 'date' : 'text';
          i.value = b.value || ''; i.placeholder = b.placeholder || ''; i.dataset.name = b.name || 'text';
          i.onkeydown = (ev) => {   // Enter submits the card's primary action (a todo list: type, then ⏎)
            if (ev.key !== 'Enter' || ev.shiftKey || b.field === 'textarea') return;
            ev.preventDefault();
            const btn = card && card.querySelector('.actions .btn.primary');
            if (btn) btn.click();
          };
          e.appendChild(i);
        }
        break;
      }
      case 'actions': {
        e = el('div', 'actions');
        (b.items || []).slice(0, 4).forEach((a, i) => {
          const danger = a.danger || (a.confirm === true && card && card.classList.contains('tone-danger'));
          const btn = el('button', `btn ${i === 0 ? 'primary' : ''} ${danger ? 'danger' : ''}`, esc(a.label));
          btn.onclick = () => act(a, btn);
          if (a.tool) btn.dataset.tool = a.tool;
          e.appendChild(btn);
        });
        break;
      }
      case 'stack': e = el('div', 'blocks'); (b.blocks || []).forEach((x) => e.appendChild(wrap(x))); break;
      case 'columns': e = el('div', 'columns'); e.style.gridTemplateColumns = `repeat(${(b.blocks || []).length || 1}, 1fr)`; (b.blocks || []).forEach((x) => e.appendChild(wrap(x))); break;
      case 'canvas': {
        e = el('iframe', 'canvas');
        e.addEventListener('load', () => {
          if (!e.isConnected) return;
          e.dataset.loaded = '1'; healthChanged();
        }, { once: true });
        e.setAttribute('sandbox', 'allow-scripts');
        if (b.fill || kind === 'fullscreen') { e.classList.add('fill'); e.style.height = kind === 'fullscreen' ? '100vh' : '100%'; }
        else {
          // Its height follows what it holds (fitCanvas): `height` is where it starts and the least it is; taller
          // content makes it grow (up to 1200). No height: it fits the content. `fit: false` keeps it fixed.
          const given = +b.height > 0 ? Math.min(+b.height, 1200) : 0;
          const key = canvasKey(b);
          e.style.height = (Math.max(canvasHeights.get(key) || 0, given) || 240) + 'px';   // a redraw starts where it was
          e.dataset.min = String(given);
          e.dataset.key = key;
          if (b.fit === false || b.grow === false) e.dataset.fit = 'fixed';
        }
        if (b.width) e.style.width = cssLen(b.width);
        const css = getComputedStyle(document.documentElement);
        const vars = ['--ion', '--tide', '--orchid', '--ember', '--fg', '--fg2', '--fg3', '--line', '--fill2'].map((v) => `${v}:${css.getPropertyValue(v)}`).join(';');
        // Inside: full HTML/CSS/JS. window.Genie.send({...}) hands an event to the brain (see the message listener).
        const storeInit = JSON.stringify((spec && spec.store) || {}).replace(/</g, '\\u003c');
        const dataInit = JSON.stringify(Object.fromEntries(Object.entries(liveData).map(([k, v]) => [k, v.value]))).replace(/</g, '\\u003c');
        const svcInit = JSON.stringify(services).replace(/</g, '\\u003c');
        const bridge = `<script>(function(){
  window.Genie = window.Genie || {};
  window.Genie.send = function(a){ parent.postMessage({__genie:a}, '*'); };
  // errors reach the AI that made the card (genie_card_status), not only the screen
  function log(level, args){ try { parent.postMessage({__genieLog:{level:level, msg:Array.prototype.map.call(args, function(x){
    try { return typeof x === 'string' ? x : (x && x.stack) || JSON.stringify(x); } catch (e) { return String(x); } }).join(' ').slice(0, 400)}}, '*'); } catch (e) {} }
  var LINE0 = __LINE0__;   // lines before the card's own html: errors give the line in the AI's code
  window.addEventListener('error', function(e){ log('error', [e.message + (e.lineno > LINE0 ? ' (line ' + (e.lineno - LINE0) + ' of the html)' : '')]); });
  window.addEventListener('unhandledrejection', function(e){ var r = e.reason; log('error', ['Unhandled promise rejection: ' + (r && r.message || r)]); });
  var ce = console.error, cw = console.warn;
  console.error = function(){ log('error', arguments); return ce.apply(console, arguments); };
  console.warn = function(){ log('warn', arguments); return cw.apply(console, arguments); };
  // Genie.store: this card's own little store; it is saved with the card (and survives a restart)
  var st = ${storeInit};
  window.Genie.store = {
    get: function(k, d){ return Object.prototype.hasOwnProperty.call(st, k) ? st[k] : d; },
    set: function(k, v){ st[k] = v; parent.postMessage({__genieStore:{k:k, v:v}}, '*'); return v; },
    remove: function(k){ delete st[k]; parent.postMessage({__genieStore:{k:k, remove:true}}, '*'); },
    all: function(){ return JSON.parse(JSON.stringify(st)); }
  };
  // Genie.data / Genie.on('data'): the card's live sources (docs/02 §7.12), kept fresh by the app
  var data = ${dataInit}, subs = [];
  window.Genie.data = data;
  window.Genie.on = function(ev, fn){ if (ev === 'data' && typeof fn === 'function') { subs.push(fn); Object.keys(data).forEach(function(k){ try { fn(k, data[k]); } catch (e) { log('error', [e]); } }); } };
  // Genie.services: name → base URL of the card services on this Mac (docs/02 §7.13); fetch('svc://name/path') also works
  window.Genie.services = ${svcInit};
  window.Genie.api = function(name){ var s = window.Genie.services[name]; return s ? s : null; };
  window.addEventListener('message', function(e){
    var d = e.data; if (!d) return;
    if (d.__genieData) { data[d.__genieData.name] = d.__genieData.value; subs.forEach(function(fn){ try { fn(d.__genieData.name, d.__genieData.value, d.__genieData); } catch (er) { log('error', [er]); } }); }
    if (d.__genieServices) { window.Genie.services = d.__genieServices; }
  });
  var seq = 0, pending = {}, token = 'cx' + Math.random().toString(36).slice(2) + Date.now().toString(36);
  function isLocal(u){
    try { var x = new URL(u, 'http://127.0.0.1'), h = x.hostname; if (x.protocol === 'svc:') return true;
      return h === '127.0.0.1' || h === 'localhost' || h === '::1' || h === '[::1]'; }
    catch (e) { return false; }
  }
  function call(msg){
    return new Promise(function(res, rej){
      var id = ++seq;
      var timer = setTimeout(function(){
        var p = pending[id]; if (!p) return; delete pending[id];
        p.rej(new Error('本机请求超时（12 秒）'));
      }, 12000);
      pending[id] = { res: function(v){ clearTimeout(timer); res(v); }, rej: function(e){ clearTimeout(timer); rej(e); } };
      msg.__genieFetch = id; parent.postMessage(msg, '*');
    });
  }
  function fetchResult(d){
    if (!d || d.__genieFetchResult === undefined) return;
    var p = pending[d.__genieFetchResult]; if (!p) return; delete pending[d.__genieFetchResult];
    if (d.error) { p.rej(new Error(d.error)); return; }
    var body = d.body == null ? '' : String(d.body);
    p.res({ ok: d.status >= 200 && d.status < 300, status: d.status, headers: d.headers || {},
      text: function(){ return Promise.resolve(body); },
      json: function(){ return Promise.resolve(JSON.parse(body || 'null')); } });
  }
  window.addEventListener('message', function(e){ fetchResult(e.data); });
  try {
    var channel = new MessageChannel();
    channel.port1.onmessage = function(e){ fetchResult(e.data); };
    parent.postMessage({ __geniePort: token }, '*', [channel.port2]);
  } catch (e) { /* WKWebView without transferred ports: the window listener above still works */ }
  // fetch() is routed to the app for loopback URLs (no CORS, works through the sandbox); anything else is refused.
  window.fetch = function(input, opts){
    opts = opts || {};
    var url = typeof input === 'string' ? input : (input && input.url);
    if (!url) return Promise.reject(new TypeError('fetch: missing URL'));
    if (!isLocal(url)) { log('error', ['fetch refused: ' + url + ' — cards can only reach this Mac (127.0.0.1 / localhost / svc://name)']);
      return Promise.reject(new Error('卡片只能访问本机服务（127.0.0.1 / localhost / svc://服务名）')); }
    var headers = {};
    try { new Headers(opts.headers || (input && input.headers) || {}).forEach(function(v, k){ headers[k] = v; }); } catch (e) {}
    var body = opts.body;
    if (body != null && typeof body !== 'string') { try { body = JSON.stringify(body); } catch (e) { body = String(body); } }
    return call({ url: String(url), method: String(opts.method || (input && input.method) || 'GET').toUpperCase(),
                  headers: headers, body: body == null ? null : String(body), token: token });
  };
  window.Genie.fetch = window.fetch;
  // how tall the page is: the card fits the frame to it (a list that grows doesn't get cut off)
  var tq = 0;
  function tall(){ tq = 0; try { var b = document.body, d = document.documentElement; if (!b) return;
    var cs = getComputedStyle(b), mg = (parseFloat(cs.marginTop) || 0) + (parseFloat(cs.marginBottom) || 0);
    parent.postMessage({ __genieHeight: { content: Math.ceil(Math.max(b.scrollHeight, b.offsetHeight) + mg), doc: d.scrollHeight, view: window.innerHeight } }, '*');
  } catch (e) {} }
  function tallSoon(){ if (!tq) tq = setTimeout(tall, 40); }
  document.addEventListener('DOMContentLoaded', function(){
    try { new ResizeObserver(tallSoon).observe(document.body); } catch (e) {}
    try { new MutationObserver(tallSoon).observe(document.body, { subtree: true, childList: true, characterData: true }); } catch (e) {}
    tallSoon();
  });
  window.addEventListener('load', tallSoon);
})();<\/script>`;
        const imgSrc = ['data:', 'https:', 'http://127.0.0.1:*', 'http://localhost:*', ...Object.values(services)].join(' ');
        const head = `<!doctype html><meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src ${imgSrc}; media-src ${imgSrc}"><style>:root{${vars}}html,body{margin:0;background:transparent;color:var(--fg);font:13px -apple-system,"PingFang SC",sans-serif}</style>${bridge}`;
        const html = svcURL(String(b.html || ''));
        // the html starts on the line after the head (one newline added): that line is its line 1
        e.srcdoc = head.replace('__LINE0__', String((head.match(/\n/g) || []).length + 1)) + '\n' + html;
        break;
      }
      case 'pending': e = el('div', 'pending', '<i></i><i style="animation-delay:.2s"></i><i style="animation-delay:.4s"></i>'); break;
      default:
        if (b.md != null || b.text != null) e = el('div', 'text', mdBlocks(b.md ?? b.text));
        else e = el('div', 'text', esc(JSON.stringify(b)));
        noteError(`block ${t}`, `不认识的块类型「${t}」，当成文字显示了。能用的：heading text metric kv list table chart progress steps callout quote code diff image link file input checklist actions stack columns canvas`);
    }
    return e;
  }
  function wrap(b, kind) {
    const w = el('div', 'blk');
    let r = b;
    try {
      r = resolve(b);
      w.dataset.blockType = r?.type || 'text';
      w.appendChild(block(r, kind));
    } catch (err) {
      noteError(`block ${b && b.type}`, err && err.message ? err.message : err);
      w.appendChild(el('div', 'callout warn', `这一块画不出来：${esc(err && err.message ? err.message : err)}`));
    }
    if (hasTemplate(b)) w.dataset.bound = '1';   // redrawn when its data changes
    return w;
  }
  /* {{name.path}} in any string of a block: replaced with that source's value. A string that is only one template
     becomes the value itself (an array for table rows / chart data, a number…). Missing → '' (or '—' in text). */
  /* names and keys may be any language ({{进度.完成}}), just no spaces, dots, brackets or braces */
  const TPL = /\{\{\s*([^\s.[\]{}|]+)((?:\.[^\s.[\]{}|]+|\[\d+\])*)\s*\}\}/g;
  const ONE = /^\s*\{\{\s*([^\s.[\]{}|]+)((?:\.[^\s.[\]{}|]+|\[\d+\])*)\s*\}\}\s*$/;
  function lookup(name, path) {
    let v = liveData[name] ? liveData[name].value : undefined;
    for (const k of (path || '').match(/[^.[\]]+/g) || []) { if (v == null) return undefined; v = v[k]; }
    return v;
  }
  function hasTemplate(x) {
    if (typeof x === 'string') return x.includes('{{');
    if (Array.isArray(x)) return x.some(hasTemplate);
    if (x && typeof x === 'object') return Object.keys(x).some((k) => k !== 'html' && hasTemplate(x[k]));
    return false;
  }
  const svcURL = (x) => x.replace(/svc:\/\/([a-z0-9][a-z0-9-]*)/gi, (m, n) => services[n.toLowerCase()] || m);
  function resolve(x, key) {
    if (typeof x === 'string') {
      if (key === 'html') return x;
      if (x.includes('svc://')) x = svcURL(x);   // an image or link on a card service
      if (!x.includes('{{')) return x;
      const one = x.match(ONE);
      if (one) { const v = lookup(one[1], one[2]); return v === undefined ? '' : v; }
      return x.replace(TPL, (_, n, pth) => { const v = lookup(n, pth); return v == null ? '—' : typeof v === 'object' ? JSON.stringify(v) : String(v); });
    }
    if (Array.isArray(x)) return x.map((y) => resolve(y));
    if (x && typeof x === 'object') { const o = {}; for (const k of Object.keys(x)) o[k] = k === 'html' ? x[k] : resolve(x[k], k); return o; }
    return x;
  }

  const KIND_WIDTH = { glimpse: 252, panel: 352, canvas: 612, stage: 832 };
  const cssLen = (v) => (typeof v === 'number' ? v + 'px' : v);
  const isFree = (kind) => kind === 'widget' || kind === 'fullscreen';

  /* Open styling (feedback 2026-12-03): background / border / radius / padding / size / colors per card. */
  function applyStyle(cardEl, kind, st) {
    const s = cardEl.style;
    s.cssText = '';
    const bg = st.background ?? (isFree(kind) ? 'none' : 'glass');
    const bare = bg === 'none' || bg === 'transparent';
    cardEl.classList.toggle('bare', bare);
    cardEl.classList.toggle('custom-bg', !bare && bg !== 'glass');
    if (!bare && bg !== 'glass') s.background = bg === 'tint' ? 'color-mix(in srgb, var(--accent) 16%, transparent)' : bg;
    const border = st.border ?? (isFree(kind) || bare ? 'none' : 'accent');
    cardEl.classList.toggle('no-accent', border !== 'accent');
    if (border === 'glow') s.boxShadow = '0 0 0 1px color-mix(in srgb, var(--accent) 40%, transparent), 0 0 32px color-mix(in srgb, var(--accent) 30%, transparent)';
    else if (border === 'line') s.boxShadow = 'inset 0 0 0 1px var(--line)';
    else if (!['accent', 'none'].includes(border)) s.border = border;
    if (st.radius != null) s.borderRadius = cssLen(st.radius);
    if (st.padding != null) s.padding = cssLen(st.padding);
    if (kind === 'fullscreen') { s.width = '100vw'; s.height = '100vh'; s.borderRadius = '0'; if (st.padding == null) s.padding = '0'; }
    else {
      if (st.width != null) s.width = cssLen(st.width); else if (kind === 'widget') s.width = 'max-content';
      if (st.height != null) s.height = cssLen(st.height);
      if (st.min_width != null) s.minWidth = cssLen(st.min_width);
      if (st.max_width != null) s.maxWidth = cssLen(st.max_width);
    }
    if (st.text) s.color = st.text;
    if (st.accent) s.setProperty('--accent', st.accent);
    if (st.opacity != null) s.opacity = st.opacity;
    if (st.font) s.font = st.font;
    if (st.css && typeof st.css === 'string') s.cssText += ';' + st.css;
  }

  /* Size and scrolling (feedback 2026-12-05): a card never outgrows the screen. The app tells the page how much room
     the display has (GenieUI.room); a card is at most style.max_height (default 82% of that) tall, and whatever doesn't
     fit scrolls inside it while the title stays put. style.scroll: auto (default) | always | none. Width likewise:
     style.width / min_width / max_width, never wider than the screen. */
  let room = { w: 0, h: 0 };
  function fitCard() {
    if (!card || (spec && spec.kind === 'fullscreen')) return;
    const st = (spec && spec.style) || {};
    const blocks = card.querySelector('.blocks');
    if (!blocks) return;
    const feather = parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--feather')) || 14;
    const roomH = (room.h || window.screen.availHeight || 900) - feather * 2;
    const roomW = (room.w || window.screen.availWidth || 1400) - feather * 2;
    const mode = st.scroll || 'auto';
    let maxH = st.max_height != null ? lenPx(st.max_height, roomH) : Math.round(roomH * 0.82);
    if (st.height != null) maxH = lenPx(st.height, roomH);
    maxH = Math.min(maxH, roomH);
    card.style.maxWidth = (st.max_width != null ? cssLen(st.max_width) : '') || `${roomW}px`;
    if (parseFloat(card.style.maxWidth) > roomW) card.style.maxWidth = `${roomW}px`;
    card.classList.toggle('fit', mode !== 'none');
    card.style.maxHeight = mode === 'none' ? '' : `${maxH}px`;
    blocks.classList.toggle('scrolls', mode === 'always');
    applyUserSize();
    requestAnimationFrame(edgeFade);
  }
  function lenPx(v, of) {
    if (typeof v === 'number') return v;
    const t = String(v).trim();
    if (t.endsWith('%')) return of * parseFloat(t) / 100;
    if (t.endsWith('vh')) return of * parseFloat(t) / 100;
    return parseFloat(t) || of;
  }
  /* A soft fade on the side that has more (top when scrolled down, bottom while there is more below). */
  function edgeFade() {
    const b = card && card.querySelector('.blocks');
    if (!b) return;
    const over = b.scrollHeight - b.clientHeight > 2;
    b.classList.toggle('over', over);
    b.classList.toggle('more-up', over && b.scrollTop > 2);
    b.classList.toggle('more-down', over && b.scrollTop < b.scrollHeight - b.clientHeight - 2);
  }

  /* Width that suits the content (feedback 2026-12-05): a card without style.width sizes itself from what it holds,
     between its kind's width and 900 pt — a short note stays narrow, a wide table or long code gets room. `size`
     (spec.size: auto · compact · comfortable · wide) nudges it; style.width always wins. */
  const SIZE_SPAN = { compact: [252, 360], auto: [300, 900], comfortable: [380, 900], wide: [560, 960] };
  function autoWidth(sp) {
    const kind = sp.kind || 'panel';
    if (isFree(kind) || kind === 'fullscreen') return 0;
    const [lo0, hi] = SIZE_SPAN[sp.size] || SIZE_SPAN.auto;
    const lo = sp.size ? lo0 : Math.round((KIND_WIDTH[kind] || 352) * (kind === 'panel' ? 0.85 : 1));   // glimpse stays small
    let want = lo;
    const walk = (blocks) => listOf(blocks).forEach((b) => {
      if (!b || typeof b !== 'object') return;
      try {   // a block in an odd shape must never stop the card from drawing
        switch (b.type) {
          case 'table': {
            const { cols, rows } = tableData(b);
            const top = rows.slice(0, 30), n = Math.max(cols.length, ...top.map((r) => r.length));
            const widths = Array.from({ length: n }, (_, i) => Math.min(260, Math.max(textW(cols[i], 11.5), ...top.map((r) => textW(str(r[i]), 12.5))) + 16));
            want = Math.max(want, widths.reduce((a, x) => a + x, 0) + 40);
            break;
          }
          case 'code': case 'diff': {
            const lines = str(b.text || b.before || '').split('\n').concat(str(b.after || '').split('\n'));
            want = Math.max(want, Math.max(...lines.map((l) => l.length)) * 7.4 + 64);
            break;
          }
          case 'columns': want = Math.max(want, listOf(b.blocks).length * 220 + 40); walk(b.blocks); break;
          case 'stack': walk(b.blocks); break;
          case 'gallery': want = Math.max(want, Math.min(3, listOf(b.items).length) * 180 + 40); break;
          case 'chart': want = Math.max(want, Math.min(720, chartData(b).length * 46 + 120)); break;
          case 'kv': want = Math.max(want, Math.max(0, ...kvItems(b.items).map((i) => textW(str(i.k), 13) + textW(str(i.v), 13))) + 72); break;
          case 'text': case 'quote': case 'callout': {
            const t = str(b.md ?? b.text ?? '');
            if (t.length > 600) want = Math.max(want, 520);          // long prose reads better a little wider
            const longest = Math.max(0, ...t.split('\n').filter((l) => /^\s*\|/.test(l)).map((l) => textW(l, 12.5)));
            if (longest) want = Math.max(want, longest + 56);        // a markdown table
            break;
          }
          case 'canvas': if (+b.width) want = Math.max(want, +b.width + 40); break;
          default: break;
        }
      } catch (e) { /* drawn at the kind's width */ }
    });
    walk(resolve(sp.blocks || []));   // with live values in place of {{templates}}
    if (sp.title) want = Math.max(want, Math.min(textW(sp.title, 15) + 110, 560));
    const roomW = (room.w || window.screen.availWidth || 1400) - 60;
    return Math.round(Math.min(want, hi, roomW));
  }
  let measureCtx = null;
  function textW(v, px) {
    measureCtx = measureCtx || document.createElement('canvas').getContext('2d');
    measureCtx.font = `${px}px -apple-system, "PingFang SC", sans-serif`;
    return measureCtx.measureText(String(v ?? '')).width;
  }

  /* ---------------------------------------------------------------- the card's own buttons and size */
  const GLYPH = {   // 7×7, the same pixel language as the orb's fan
    pin: ['.XXXXX.', '..XXX..', '..XXX..', '.XXXXX.', 'XXXXXXX', '...X...', '...X...'],
    save: ['XXXXXXX', 'X.....X', 'X.....X', 'X.....X', 'X..X..X', 'X.X.X.X', 'XX...XX'],
    saved: ['XXXXXXX', 'XXXXXXX', 'XXXXXXX', 'XXXXXXX', 'XXXXXXX', 'XXX.XXX', 'XX...XX'],
    out: ['...XXXX', '.....XX', '....X.X', '...X..X', '..X....', '.X.....', 'X......'],
  };
  /* ---------------------------------------------------------------- collections (docs/02 §7.9)
     A collection is a card whose entries are other cards, folded (the notices card is the one Genie keeps itself).
     An entry pops out into its own card (the ↗ button, or right-click › 单独显示); the app moves cards in. */
  const foldAt = (id) => (spec && Array.isArray(spec.blocks) ? spec.blocks.findIndex((x) => x && x.type === 'fold' && x.id === id) : -1);
  function countMeta() {
    if (spec && spec.collection) spec.meta = `${spec.blocks.filter((x) => x && x.type === 'fold').length} 张`;
  }
  function removeFold(id) {
    const i = foldAt(id); if (i < 0) return;
    spec.blocks.splice(i, 1); countMeta();
    renderCard(spec); sendSize();
  }
  function detachFold(id) {
    const i = foldAt(id); if (i < 0) return;
    const b = spec.blocks[i];
    const member = { id: b.id, title: b.title || '', meta: b.meta || '', blocks: JSON.parse(JSON.stringify(b.blocks || [])) };
    if (spec.collection) removeFold(id);   // the notices card is redrawn by Genie itself
    post({ type: 'detach', member });
  }
  /* The spec-level version of a patch (for a card that lives inside a collection: its entry is redrawn). */
  function applyOps(holder, ops) {
    holder.blocks = holder.blocks || [];
    (Array.isArray(ops) ? ops : [ops]).forEach((op) => {
      if (!op) return;
      const n = holder.blocks.length, i = op.at < 0 ? n + op.at : op.at;
      switch (op.op) {
        case 'append': holder.blocks.push(op.block); break;
        case 'insert': holder.blocks.splice(Math.max(0, Math.min(n, i)), 0, op.block); break;
        case 'replace': if (i in holder.blocks) holder.blocks[i] = op.block; break;
        case 'set': if (i in holder.blocks) Object.assign(holder.blocks[i], op.props || {}); break;
        case 'remove': if (i in holder.blocks) holder.blocks.splice(i, 1); break;
        case 'title': holder.title = op.value || ''; break;
        case 'meta': case 'status': holder.meta = typeof op.value === 'string' ? op.value : ''; break;
        default: break;
      }
    });
  }
  function pxSvg(rows, cls = '') {
    let r = '';
    rows.forEach((row, y) => [...row].forEach((c, x) => { if (c === 'X') r += `<rect x="${x}" y="${y}" width="1" height="1"/>`; }));
    return `<svg class="px ${cls}" viewBox="0 0 7 7" shape-rendering="crispEdges" fill="currentColor">${r}</svg>`;
  }
  /* pinned / saved: the app is the source of truth (GenieUI.state); a click shows the change at once. */
  const uiState = { pinned: false, saved: false };
  function paintState(flash) {
    if (!card) return;
    const pin = card.querySelector('.tb.pin'), save = card.querySelector('.tb.save');
    if (pin) { pin.classList.toggle('on', !!uiState.pinned); pin.title = uiState.pinned ? '已固定 · 点一下让它照常收进边缘' : '固定在屏幕上（不收进边缘）'; }
    if (save) {
      save.classList.toggle('on', !!uiState.saved);
      save.title = uiState.saved ? '已保存 · 再点一下用现在的内容更新（设置 › 卡片）' : '保存这张卡片（设置 › 卡片）';
      if (flash) { save.classList.remove('just'); void save.offsetWidth; save.classList.add('just'); }
    }
  }
  /* What the card holds right now — the spec with every patch applied — for the app to keep. */
  function requestSave() {
    if (!card) return;
    const s = JSON.parse(JSON.stringify(spec || {}));
    const r = card.getBoundingClientRect();
    post({ type: 'save', spec: s, text: GenieUI.cardText(), w: Math.round(r.width), h: Math.round(r.height), sized: !!userSize });
    const b = card.querySelector('.tb.save'); if (b) b.classList.add('busy');
  }
  /* Size by hand: drag the right edge, the bottom edge or the corner. Words reflow as you drag; charts, tables and
     columns lay themselves out again when you let go; whatever doesn't fit scrolls inside. Double-click the corner
     to go back to the card's own size. The size stays when the content changes. */
  let userSize = null;   // {w?, h?} in CSS px (the card, without the feather)
  function sizeLimits() {
    const feather = parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--feather')) || 14;
    return { minW: 220, minH: 110, maxW: (room.w || window.screen.availWidth || 1400) - feather * 2 - 8,
             maxH: (room.h || window.screen.availHeight || 900) - feather * 2 - 8 };
  }
  function applyUserSize() {
    if (!card || !userSize) return;
    if (userSize.w) { card.style.width = `${userSize.w}px`; card.style.maxWidth = 'none'; cardWidth = userSize.w; }
    if (userSize.h) { card.style.height = `${userSize.h}px`; card.style.maxHeight = 'none'; card.classList.add('fit'); }
    card.classList.add('sized');
  }
  function bindResize() {
    card.querySelectorAll('.rz').forEach((g) => {
      const wide = !g.classList.contains('rz-s'), tall = !g.classList.contains('rz-e');
      g.onmousedown = (ev) => {
        ev.preventDefault(); ev.stopPropagation();
        const r = card.getBoundingClientRect(), sx = ev.screenX, sy = ev.screenY;
        card.classList.add('resizing');
        const mv = (e) => {
          const lim = sizeLimits();
          userSize = {
            w: wide ? Math.round(clamp(r.width + e.screenX - sx, lim.minW, lim.maxW)) : (userSize && userSize.w) || Math.round(r.width),
            h: tall ? Math.round(clamp(r.height + e.screenY - sy, lim.minH, lim.maxH)) : (userSize && userSize.h) || null,
          };
          applyUserSize(); sendSize(true); edgeFade();
        };
        const up = () => {
          window.removeEventListener('mousemove', mv); window.removeEventListener('mouseup', up);
          card.classList.remove('resizing');
          if (userSize) { renderCard(spec); sendSize(); post({ type: 'usersize', w: userSize.w || 0, h: userSize.h || 0 }); }
        };
        window.addEventListener('mousemove', mv); window.addEventListener('mouseup', up);
      };
      if (g.classList.contains('rz-se')) {
        g.ondblclick = (ev) => {
          ev.preventDefault(); ev.stopPropagation();
          userSize = null; card.style.height = ''; card.classList.remove('sized');
          renderCard(spec); sendSize(); post({ type: 'usersize', w: 0, h: 0 });
        };
      }
    });
  }

  let chipItems = [];
  function routeActions(items, replace) {
    chipItems = replace ? items.slice(0, 4) : chipItems.concat(items).slice(0, 4);
    post({ type: 'actions', items: chipItems });   // native shows them as chips under the subtitle
  }

  function renderCard(s) {
    spec = s && typeof s === 'object' ? s : {};
    // blocks as AIs send them: one block instead of a list, nulls in it, or only markdown at the top
    spec.blocks = Array.isArray(spec.blocks) ? spec.blocks.filter((b) => b != null)
      : spec.blocks && typeof spec.blocks === 'object' ? [spec.blocks] : [];
    if (!spec.blocks.length && (spec.markdown ?? spec.md ?? spec.text) != null) spec.blocks = [{ type: 'text', md: spec.markdown ?? spec.md ?? spec.text }];
    const kind = spec.kind || 'panel';
    const st = spec.style || {};
    document.body.dataset.cardKind = kind;
    if (kind === 'fullscreen') document.documentElement.style.setProperty('--feather', '0px');
    cardWidth = parseInt(st.width, 10) || (st.width ? 0 : autoWidth(spec)) || KIND_WIDTH[kind] || (kind === 'fullscreen' ? window.innerWidth : 352);
    const fresh = !card;
    if (fresh) { card = el('div'); root.innerHTML = ''; root.appendChild(card); }
    card.className = `card ${kind} tone-${spec.tone || 'neutral'}`;
    applyStyle(card, kind, st);
    if (st.width == null && !isFree(kind) && kind !== 'fullscreen') card.style.width = `${cardWidth}px`;
    const chrome = spec.chrome ?? (!isFree(kind) || !!spec.title);
    const tools = chrome && spec.tools !== false;
    const resizable = chrome && kind !== 'fullscreen';
    if (userSize && userSize.w) cardWidth = userSize.w;
    card.innerHTML = (chrome ? `<div class="head">${sigil(spec.sigil)}<div class="title">${esc(resolve(spec.title || ''))}</div><div class="meta">${esc(resolve(spec.meta || ''))}</div>` +
      (tools ? `<button class="tb pin" title="固定在屏幕上（不收进边缘）">${pxSvg(GLYPH.pin)}</button><button class="tb save" title="保存这张卡片（设置 › 卡片）">${pxSvg(GLYPH.save)}${pxSvg(GLYPH.saved, 'on')}</button>` : '') +
      `<button class="x" title="关闭">✕</button></div>` : '') + '<div class="blocks"></div>' +
      (resizable ? '<i class="rz rz-e" title="拖动改宽度"></i><i class="rz rz-s" title="拖动改高度"></i><i class="rz rz-se" title="拖动改大小 · 双击恢复自动"></i>' : '');
    const blocks = card.querySelector('.blocks');
    const actions = [];
    spec.blocks.forEach((b) => {
      if (b.type === 'actions' && spec.chips !== false) { actions.push(...listOf(b.items)); if (!b.inline) return; }
      const w = wrap(b, kind); if (fresh) w.classList.add('enter'); blocks.appendChild(w);
    });
    routeActions(actions, true);
    if (Array.isArray(spec.source) && spec.source.length && chrome) {
      card.appendChild(el('div', 'source', spec.source.map((x) => `<span>${esc(x.label || x)}</span>`).join('')));
    }
    if (chrome) {
      card.querySelector('.x').onclick = (ev) => { ev.stopPropagation(); post({ type: 'close' }); };
      bindDrag(card.querySelector('.head'));
    }
    if (tools) {
      card.querySelector('.tb.pin').onclick = (ev) => { ev.stopPropagation(); uiState.pinned = !uiState.pinned; paintState(); post({ type: 'pin', on: uiState.pinned }); };
      card.querySelector('.tb.save').onclick = (ev) => { ev.stopPropagation(); requestSave(); };
    }
    if (resizable) bindResize();
    paintState();
    liveMeta();
    if (spec.pluginOff) pluginOff();
    specChanged();
    card.onmouseenter = () => post({ type: 'hover' });
    card.querySelectorAll('[data-open]').forEach((a) => { a.onclick = (ev) => { ev.preventDefault(); act({ open: a.dataset.open }); }; });
    blocks.addEventListener('scroll', edgeFade, { passive: true });
    fitCard();
  }

  /* Every change to what the card holds (a render, a patch, a resize, an entry in or out) reaches the app a moment
     later, so it can bring the card back as it was after a restart (docs/02 §7.10). */
  let specTimer = 0;
  function specChanged() {
    clearTimeout(specTimer);
    specTimer = setTimeout(() => {
      if (!spec) return;
      const m = { type: 'spec', spec: JSON.parse(JSON.stringify(spec)) };
      if (userSize) m.userSize = { w: userSize.w || 0, h: userSize.h || 0 };
      post(m);
    }, 350);
  }

  function reveal() {
    if (!card) return;
    card.querySelectorAll('.blk.enter').forEach((b, i) => setTimeout(() => b.classList.remove('enter'), 80 + i * 70));
  }

  function patch(ops) {
    if (!card) renderCard({});
    const blocks = card.querySelector('.blocks');
    const at = (i) => blocks.children[i < 0 ? blocks.children.length + i : i];
    (Array.isArray(ops) ? ops : [ops]).forEach((op) => {
      switch (op.op) {
        case 'append': case 'insert': {
          if (op.block && op.block.type === 'actions' && spec.chips !== false) { routeActions(op.block.items || [], false); break; }
          const w = wrap(op.block, spec.kind); w.classList.add('enter');
          spec.blocks = spec.blocks || [];
          if (op.op === 'insert' && at(op.at)) {
            const i = op.at < 0 ? blocks.children.length + op.at : op.at;
            blocks.insertBefore(w, at(op.at)); spec.blocks.splice(i, 0, op.block);
          } else { blocks.appendChild(w); spec.blocks.push(op.block); }
          void w.offsetWidth; setTimeout(() => w.classList.remove('enter'), 30);
          break;
        }
        case 'replace': {
          const old = at(op.at); const i = op.at < 0 ? blocks.children.length + op.at : op.at;
          if (old) { const w = wrap(op.block, spec.kind); w.classList.add('flash'); blocks.replaceChild(w, old); if (spec.blocks && i in spec.blocks) spec.blocks[i] = op.block; }
          break;
        }
        case 'set': {
          const old = at(op.at); const i = op.at < 0 ? blocks.children.length + op.at : op.at;
          if (old && spec.blocks && spec.blocks[i]) { Object.assign(spec.blocks[i], op.props || {}); const w = wrap(spec.blocks[i], spec.kind); w.classList.add('flash'); blocks.replaceChild(w, old); }
          break;
        }
        case 'remove': {
          const old = at(op.at); const i = op.at < 0 ? blocks.children.length + op.at : op.at;
          if (old) { old.dataset.removing = '1'; old.classList.add('enter'); setTimeout(() => old.remove(), 300); if (spec.blocks && i in spec.blocks) spec.blocks.splice(i, 1); }
          break;
        }
        case 'title': { const t = card.querySelector('.title'); if (t) t.textContent = op.value || ''; spec.title = op.value || ''; break; }
        case 'meta': { const t = card.querySelector('.meta'); if (t) t.textContent = op.value || ''; spec.meta = op.value || ''; break; }
        case 'status': card.querySelector('.meta').textContent = { streaming: '…', live: '实时', done: '', cancelled: '已取消', paused: '已暂停', failed: '失败' }[op.value] ?? op.value; break;
        case 'plugin_off': spec.pluginOff = true; pluginOff(); break;   // docs/11 §6.3: its plugin was switched off
      }
    });
  }

  /* drag the card by its header; a fast throw dismisses it */
  function bindDrag(h) {
    if (!h) return;
    h.onmousedown = (ev) => {
      if (ev.target.closest('button')) return;
      let lx = ev.screenX, ly = ev.screenY, hist = [], moved = false;
      const mv = (e) => {
        const dx = e.screenX - lx, dy = e.screenY - ly; lx = e.screenX; ly = e.screenY;
        hist.push({ t: performance.now(), dx, dy }); hist = hist.filter((x) => performance.now() - x.t < 90);
        if (dx || dy) { moved = true; post({ type: 'drag', dx, dy }); }
      };
      const up = () => {
        window.removeEventListener('mousemove', mv); window.removeEventListener('mouseup', up);
        const dt = hist.length > 1 ? hist[hist.length - 1].t - hist[0].t : 0;
        const vx = hist.reduce((a, c) => a + c.dx, 0) / Math.max(dt, 1), vy = hist.reduce((a, c) => a + c.dy, 0) / Math.max(dt, 1);
        // let go at a screen edge (or thrown toward one): the app tucks the card into that edge — it never vanishes
        if (moved) post({ type: 'dragEnd', vx, vy });
      };
      window.addEventListener('mousemove', mv); window.addEventListener('mouseup', up);
    };
  }

  /* ---------------------------------------------------------------- mist */
  const mist = {};
  let mwrap = null, mbox = null, chipsEl = null, chipsId = null, glowEl = null;
  let glyphs = [], shown = 0, pace = null, evapTimer = null, lineTimer = null, fadeTimer = null;
  let caption = null, generation = 0;
  /* What is typed in the input box right now / when it was last closed. Kept here and mirrored to the app
     (Preferences), so reopening the box shows it again — and so does a new launch. */
  let draft = '';
  const typing = () => !!mwrap && mwrap.classList.contains('inputting');
  /* New subtitles go above the input box, never in place of it. */
  function beforeInput(node) {
    const anchor = mbox.querySelector('.refs, .inp, .hint');
    if (anchor) mbox.insertBefore(node, anchor); else mbox.appendChild(node);
  }

  /* Mist = flowing light (no box) + text + chips. Chips survive text updates and evaporation. */
  function ensureMist() {
    if (mwrap) return mbox;
    mwrap = el('div', 'mist');
    const tone = document.body.dataset.tone;
    // dark by default (the user's preference); 'light' forces mist-white, 'auto' follows the system
    const dark = tone === 'auto' ? matchMedia('(prefers-color-scheme: dark)').matches : tone !== 'light';
    mwrap.classList.add(dark ? 'tone-dark' : 'tone-light');
    glowEl = el('div', 'glow');
    mwrap.appendChild(glowEl);
    mbox = el('div', 'content');
    chipsEl = el('div', 'chips');
    mwrap.appendChild(mbox); mwrap.appendChild(chipsEl);
    root.innerHTML = ''; root.appendChild(mwrap);
    return mbox;
  }
  function wake() { ensureMist(); mwrap.classList.remove('evap'); glowSoon(); }
  // Status, speech and controls have independent lifetimes. A new status must never
  // reset the reading timer or make the previous line visible again.
  function endCaption() {
    generation++;
    clearTimeout(evapTimer); clearTimeout(fadeTimer); clearInterval(pace); clearInterval(lineTimer);
    caption?.remove(); caption = streamLine = null; glyphs = []; shown = 0;
    mwrap?.classList.remove('speaking');
  }
  function settleMist() {
    sizeSoon(); glowSoon();
    if (!mwrap || typing() || chipsId || caption || mbox.textContent.trim()) return;
    mwrap.classList.add('evap');
    setTimeout(maybeGone, 350);
  }
  mist.beginOperation = () => {
    if (!mbox || typing() || chipsId) return;
    endCaption(); forget();
    mbox.replaceChildren(); glowEl.replaceChildren();
    settleMist();
  };
  mist.settle = () => { settleMist(); if (!typing() && !chipsId && !caption && !mbox.textContent.trim()) { mwrap.classList.add('evap'); setTimeout(maybeGone, 350); } };

  /* ---- a ribbon of light per visible line, hugging the words and growing smoothly with them ---- */
  let glowTimer = null;
  const PAD_X = 22, PAD_Y = 12;  // body hugs the words; the thick haze (box-shadow) does the spreading
  function glowSoon() { if (!glowTimer) glowTimer = setTimeout(() => { glowTimer = null; layoutGlow(); }, 40); }
  function lineBoxes() {
    const base = mwrap.getBoundingClientRect();
    const lines = [];
    const add = (r) => {
      if (r.width < 1 || r.height < 1) return;
      const top = r.top - base.top, cy = top + r.height / 2;
      const hit = lines.find((l) => Math.abs(l.cy - cy) < r.height * 0.5);
      if (hit) { hit.x0 = Math.min(hit.x0, r.left - base.left); hit.x1 = Math.max(hit.x1, r.right - base.left); hit.top = Math.min(hit.top, top); hit.bottom = Math.max(hit.bottom, top + r.height); }
      else lines.push({ cy, x0: r.left - base.left, x1: r.right - base.left, top, bottom: top + r.height });
    };
    glyphs.filter((g) => g.isConnected && g.classList.contains('on') && !g.classList.contains('gone') && !caption?.classList.contains('fading'))
      .forEach((g) => [...g.getClientRects()].forEach(add));
    mbox.querySelectorAll('.asked, .prompt, .status, .inp, .refs, .hint').forEach((n) => {
      if (n.classList.contains('leaving')) return;   // folding away: the ribbon already glides on to what replaces it
      if (n.textContent.trim() || n.classList.contains('inp')) [...n.getClientRects()].forEach(add);
    });
    return lines.sort((a, b) => a.top - b.top);
  }
  function layoutGlow() {
    if (!glowEl) return;
    let lines = lineBoxes();
    if (mwrap.classList.contains('inputting') && lines.length) {   // typing: one pane around everything
      lines = [lines.reduce((a, l) => ({ cy: 0, x0: Math.min(a.x0, l.x0), x1: Math.max(a.x1, l.x1), top: Math.min(a.top, l.top), bottom: Math.max(a.bottom, l.bottom) }))];
      const inner = mbox.getBoundingClientRect(), base = mwrap.getBoundingClientRect();
      lines[0].x0 = Math.min(lines[0].x0, inner.left - base.left); lines[0].x1 = Math.max(lines[0].x1, inner.right - base.left);
    }
    // Merge lines into one sheet: each band reaches halfway into the gap to its neighbours.
    lines.forEach((l, i) => {
      const prev = lines[i - 1], next = lines[i + 1];
      // bands overlap their neighbours so a longer line keeps its full padding where the next one is shorter
      l.y0 = prev ? Math.min((prev.bottom + l.top) / 2, l.top - PAD_Y) : l.top - PAD_Y;
      l.y1 = next ? Math.max((l.bottom + next.top) / 2, l.bottom + PAD_Y) : l.bottom + PAD_Y;
    });
    const bands = [...glowEl.children];
    lines.forEach((l, i) => {
      let b = bands[i];
      const left = l.x0 - PAD_X, width = l.x1 - l.x0 + PAD_X * 2;
      if (!b) {   // a new line: start as a sliver at its first word and stretch out
        b = el('div', 'band', '<i class="sheen"></i><i class="hl"></i>');
        b.style.left = left + 'px'; b.style.width = '0px'; b.style.opacity = '0';   // fades in as it stretches
        b.style.top = l.y0 + 'px'; b.style.height = (l.y1 - l.y0) + 'px';
        b.style.animationDelay = `${-i * 1.3}s, ${-i * 0.9}s`;
        b.firstChild.style.animationDelay = `${-i * 0.45}s`;   // the sheen runs down the lines like one stroke
        glowEl.appendChild(b);
        void b.offsetWidth;
      }
      b.style.opacity = '1';
      b.style.left = left + 'px'; b.style.width = width + 'px';
      b.style.top = l.y0 + 'px'; b.style.height = (l.y1 - l.y0) + 'px';
      // corner radius follows the sheet: rounder at its outer edges, nearly flat where lines meet
      const rTop = i === 0 ? 18 : 12, rBot = i === lines.length - 1 ? 18 : 12;
      b.style.borderRadius = `${rTop}px ${rTop}px ${rBot}px ${rBot}px`;
      b.style.animationName = lines.length === 1 ? 'ribbonFlow, ribbonMorph' : 'ribbonFlow';
    });
    bands.slice(lines.length).forEach((b) => { b.style.opacity = '0'; b.style.width = '0px'; setTimeout(() => { if (b.style.opacity === '0') b.remove(); }, 650); });
    // warm highlight glides inside the ribbon under the word being spoken
    const cur = glyphs.filter((g) => g.classList.contains('now')).pop();
    glowEl.querySelectorAll('.hl').forEach((h) => h.classList.remove('on'));
    if (cur) {
      const base = mwrap.getBoundingClientRect(), r = cur.getBoundingClientRect();
      const li = lines.findIndex((l) => Math.abs(l.cy - (r.top - base.top + r.height / 2)) < r.height * 0.6);
      const band = glowEl.children[li];
      if (band) {
        const h = band.querySelector('.hl');
        h.style.left = (r.left - base.left + r.width / 2 - parseFloat(band.style.left)) + 'px';
        h.classList.add('on');
      }
    }
  }

  mist.say = ({ text, paced }) => {
    ensureMist();
    endCaption();
    wake();
    handOff();
    const line = caption = el('div', 'line');
    if (String(text).includes('\n')) line.classList.add('multiline');
    glyphs = [];
    const chars = Array.from(String(text || ''));
    const kw = new Set();
    String(text).replace(/[0-9０-９][0-9０-９.,:%％万亿千百]*/g, (m, off) => { const start = Array.from(String(text).slice(0, off)).length; for (let i = 0; i < Array.from(m).length; i++) kw.add(start + i); return m; });
    chars.forEach((c, i) => { const s = el('span', 'g' + (kw.has(i) ? ' kw' : '')); s.textContent = c; line.appendChild(s); glyphs.push(s); });
    beforeInput(line);
    beforeInput(el('div', 'status'));
    shown = 0;
    if (paced) { pace = setInterval(() => { mist.reveal(shown + 1); if (shown >= glyphs.length) { clearInterval(pace); mist.finish(); } }, 66); }
    lineTimer = setInterval(trimLines, 400);
    sendSize();
  };
  /* Streaming speech from the duplex model: text arrives per unit and is revealed while its audio plays. */
  let streamLine = null;
  mist.streamStart = () => {
    ensureMist();
    endCaption();
    wake();
    handOff();
    streamLine = caption = el('div', 'line');
    beforeInput(streamLine);
    beforeInput(el('div', 'status'));
    glyphs = []; shown = 0;
    lineTimer = setInterval(trimLines, 400);
    sendSize();
  };
  mist.stream = ({ text, delay, dur }) => {
    if (!streamLine || !streamLine.isConnected) mist.streamStart();
    wake();
    mwrap.classList.add('speaking');
    const chars = Array.from(String(text || ''));
    const start = glyphs.length, ticket = generation;
    const isKw = (c) => /[0-9０-９.%％]/.test(c);
    chars.forEach((c) => { const s = el('span', 'g' + (isKw(c) ? ' kw' : '')); s.textContent = c; streamLine.appendChild(s); glyphs.push(s); });
    chars.forEach((_, j) => setTimeout(() => {
      if (ticket !== generation) return;
      const g = glyphs[start + j]; if (!g) return;
      g.classList.add('on');
      if (outgoing.length) release();
      glyphs.forEach((x, i) => x.classList.toggle('now', i >= start + j - 1 && i <= start + j));
      shown = Math.max(shown, start + j + 1);
      glowSoon();
    }, Math.max(0, (delay || 0) + (dur || 600) * (j + 0.5) / chars.length)));
    sendSize();
  };
  mist.reveal = (n) => {
    n = Math.min(n, glyphs.length);
    for (let i = shown; i < n; i++) glyphs[i].classList.add('on');
    glyphs.forEach((g, i) => g.classList.toggle('now', i >= n - 2 && i < n));
    shown = Math.max(shown, n);
    if (n > 0 && outgoing.length) release();
    glowSoon();
  };
  const asked = () => mbox && mbox.querySelector('.asked:not(.leaving)');

  /* Hand-off: the moment Genie starts answering, what you sent (and its "正在想…") stays put until the answer's first
     words actually show, then lifts away and folds up while the answer slides into its place under the same ribbon. */
  let outgoing = [], releaseTimer = null;
  function handOff() {
    [...mbox.children].forEach((n) => {
      if (n.classList.contains('leaving') || outgoing.includes(n)) return;
      if (n.matches('.asked, .refs') || (n.matches('.status') && n.textContent.trim())) { n.classList.add('out'); outgoing.push(n); }
      else if (!(typing() && n.matches('.inp, .hint'))) n.remove();
    });
    clearTimeout(releaseTimer);
    if (outgoing.length) releaseTimer = setTimeout(release, 2500);   // the answer is slow to show: don't hold on forever
  }
  function release() {
    clearTimeout(releaseTimer);
    const ns = outgoing; outgoing = [];
    ns.forEach(retire);
  }
  function forget() { clearTimeout(releaseTimer); outgoing = []; }
  /* Fold a line away: dissolve upward while its height collapses, so whatever is below glides up into its place. */
  function retire(n) {
    if (!n || !n.isConnected || n.classList.contains('leaving')) return;
    n.style.height = n.offsetHeight + 'px';
    void n.offsetHeight;
    n.classList.add('leaving');
    [120, 260, 420].forEach((t) => setTimeout(glowSoon, t));
    setTimeout(() => { n.remove(); sizeSoon(); glowSoon(); }, 500);
  }
  function trimLines() {   // keep at most 3 visible lines; older ones evaporate
    const vis = glyphs.filter((g) => g.isConnected && !g.classList.contains('gone') && g.classList.contains('on'));
    const tops = [...new Set(vis.map((g) => g.offsetTop))].sort((a, b) => a - b);
    if (tops.length > 3) {
      const cut = tops[tops.length - 3];
      vis.filter((g) => g.offsetTop < cut).forEach((g) => { g.classList.add('gone'); setTimeout(() => { g.remove(); sizeSoon(); glowSoon(); }, 900); });
    }
  }
  // After an evaporation: tell the app the mist is empty so it can hide the panel — unless the input or chips still live.
  function maybeGone() {
    if (!mwrap || !mwrap.classList.contains('evap')) return;   // woken again by new text meanwhile
    if (mbox.querySelector('.inp') || (chipsEl && chipsEl.children.length)) return;
    post({ type: 'gone' });
  }
  mist.finish = () => {
    if (!caption || caption.classList.contains('fading')) return;
    const ticket = ++generation;
    clearInterval(pace);
    if (mwrap) mwrap.classList.remove('speaking');
    mist.reveal(glyphs.length);
    glyphs.forEach((g) => g.classList.remove('now'));
    clearTimeout(evapTimer);
    evapTimer = setTimeout(() => {
      if (ticket !== generation) return;
      glyphs.forEach((g, i) => { g.style.transitionDelay = `${Math.min(i * 12, 500)}ms`; });
      caption.classList.add('fading');
      glowSoon();
      fadeTimer = setTimeout(() => {
        if (ticket !== generation) return;
        endCaption(); settleMist();
      }, 1450);
    }, 2400 + Math.min(glyphs.length * 40, 3200));
  };
  mist.status = (text) => {
    ensureMist();
    let s = mbox.querySelector('.status:not(.out):not(.leaving)');
    if (!text) { s?.remove(); settleMist(); return; }
    if (caption?.classList.contains('fading')) endCaption();
    if (!s) { s = el('div', 'status'); beforeInput(s); }
    if (!s.firstChild) s.innerHTML = '<span class="px"><i></i><i></i><i></i></span><span class="status-text"></span>';
    s.lastChild.textContent = text;
    wake();
    sizeSoon(); glowSoon();
  };
  const refIcon = '<svg viewBox="0 0 11 11" fill="currentColor"><rect x="0" y="0" width="4" height="1.6"/><rect x="0" y="0" width="1.6" height="4"/><rect x="7" y="0" width="4" height="1.6"/><rect x="9.4" y="0" width="1.6" height="4"/><rect x="0" y="9.4" width="4" height="1.6"/><rect x="0" y="7" width="1.6" height="4"/><rect x="7" y="9.4" width="4" height="1.6"/><rect x="9.4" y="7" width="1.6" height="4"/></svg>';
  mist.input = ({ referents, placeholder, draft: stored }) => {
    ensureMist();
    endCaption();
    wake();
    forget();
    const replying = chipsId?.startsWith('lpq_');
    const question = replying && mbox.querySelector('.prompt');
    mbox.replaceChildren(...(question ? [question] : []));
    mwrap.classList.add('inputting');
    if (typeof stored === 'string' && !draft) draft = stored;   // this page's live copy is fresher than the app's
    if (referents && referents.length) {
      mbox.appendChild(el('div', 'refs', referents.map((r, i) => `<span class="ref">${refIcon}${referents.length > 1 ? `<b>${i + 1}</b> ` : ''}${esc(r.label)}</span>`).join('')));
    }
    const inp = el('div', 'inp');
    inp.contentEditable = 'plaintext-only';
    inp.dataset.ph = placeholder || '要我做什么？';
    inp.onkeydown = (e) => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        const t = inp.innerText.trim();
        if (!t) { post({ type: 'cancel' }); return; }
        draft = '';
        post({ type: 'draft', empty: true, text: '' });
        post({ type: 'submit', text: t });
        sendOff(inp, t);
        if (replying) retire(inp);
        else mist.status('正在想…');
      } else if (e.key === 'Escape') { e.preventDefault(); post({ type: 'cancel' }); }
    };
    let wasEmpty = true;
    inp.oninput = () => {
      sizeSoon(); glowSoon();
      draft = inp.innerText;
      const empty = !draft.trim();   // IME composition counts as typing
      wasEmpty = empty;
      post({ type: 'draft', empty, text: draft.slice(0, 8000) });
    };
    // restore what was typed last time (the caret goes to the end)
    if (draft) {
      inp.textContent = draft;
      wasEmpty = !draft.trim();
      post({ type: 'draft', empty: wasEmpty, text: draft.slice(0, 8000) });
      requestAnimationFrame(() => {
        inp.focus();
        const r = document.createRange();
        r.selectNodeContents(inp); r.collapse(false);
        const sel = window.getSelection(); sel.removeAllRanges(); sel.addRange(r);
      });
    }
    mbox.appendChild(inp);
    mbox.appendChild(el('div', 'hint', '<kbd>↩</kbd> 发送　<kbd>esc</kbd> 取消　按住 <kbd>⌥</kbd> 指认，<kbd>⇧</kbd> 多选'));
    sizeSoon(); glowSoon();
  };
  mist.focus = () => { const i = mbox && mbox.querySelector('.inp'); if (i) { i.focus(); } };
  /* Sent: the box doesn't vanish — the words you typed settle in place into a quiet line, the hints fold away. */
  function sendOff(inp, t) {
    mwrap.classList.remove('inputting');
    inp.contentEditable = 'false';
    inp.blur();
    inp.textContent = t;
    inp.className = 'asked sent';
    mbox.querySelectorAll('.hint, .refs').forEach(retire);
    sizeSoon(); glowSoon();
  }
  mist.endInput = () => {
    const i = mbox && mbox.querySelector('.inp');
    if (i) { i.blur(); mbox.querySelectorAll('.inp, .hint, .refs').forEach((n) => n.remove()); }
    if (mwrap) { mwrap.classList.remove('inputting'); glowSoon(); }
    post({ type: 'draft', empty: !draft.trim(), text: draft.slice(0, 8000) });   // closing keeps it for next time
  };
  mist.clear = () => {
    endCaption(); forget();
    if (mbox) [...mbox.children].forEach((n) => { if (!(typing() && n.matches('.inp, .hint, .refs'))) n.remove(); });
    settleMist();
  };
  mist.setTone = (tone) => {
    document.body.dataset.tone = tone;
    if (!mwrap) return;
    const dark = tone === 'auto' ? matchMedia('(prefers-color-scheme: dark)').matches : tone !== 'light';
    mwrap.classList.toggle('tone-dark', dark); mwrap.classList.toggle('tone-light', !dark);
    glowSoon();
  };

  /* Choice chips: decisions always appear here, under the subtitle near Genie's origin. */
  mist.choices = ({ id, items, prompt }) => {
    ensureMist(); wake();
    // A LivePilot question replaces the operation caption, never a user's draft.
    const question = String(id).startsWith('lpq_');
    if (question) {
      endCaption();
      mbox.querySelectorAll(':scope > .prompt, :scope > .status:not(.out)').forEach((n) => n.remove());
    }
    chipsId = id;
    chipsEl.innerHTML = '';
    // chips are an answer too: what you sent (and its "正在想…") folds away
    const sent = asked();
    if (outgoing.length) release();
    else if (sent) { retire(sent); const s = mbox.querySelector('.status:not(.leaving)'); if (s && s.textContent.trim()) retire(s); }
    const quiet = [...mbox.children].every((n) => n.classList.contains('leaving') || !n.textContent.trim());
    if (prompt && question) {
      const line = el('div', 'line prompt');
      line.textContent = prompt;
      beforeInput(line);
    } else if (prompt && quiet) {
      mbox.querySelectorAll(':scope > :not(.leaving)').forEach((n) => n.remove());
      mbox.insertAdjacentHTML('beforeend', `<div class="line prompt">${esc(prompt)}</div>`);
    }
    const numbered = (items || []).length > 2 || (items || []).some((it) => it.choice !== undefined);
    (items || []).forEach((it, i) => {
      const c = el('button', `chip${i === 0 ? ' primary' : ''}${it.danger ? ' danger' : ''}`, (numbered ? `<b>${i + 1}</b>` : '') + esc(it.label));
      c.style.animationDelay = `${i * 70}ms`;
      c.onclick = () => {
        if (it.copy != null) { try { navigator.clipboard.writeText(typeof it.copy === 'string' ? it.copy : ''); } catch (x) { /* ignore */ } }
        chipsEl.querySelectorAll('.chip').forEach((x) => { x.disabled = true; });
        c.classList.add('picked');
        post({ type: 'choice', id: chipsId, action: it });
      };
      chipsEl.appendChild(c);
    });
    mwrap.classList.toggle('has-chips', chipsEl.children.length > 0);
    post({ type: 'interactive', on: chipsEl.children.length > 0 });
    sendSize(); glowSoon();
  };
  mist.clearChoices = ({ id } = {}) => {
    if (!chipsEl || (id && id !== chipsId)) return;
    chipsEl.innerHTML = ''; chipsId = null;
    mwrap.classList.remove('has-chips');
    post({ type: 'interactive', on: false });
    sendSize();
    mbox.querySelector('.prompt')?.remove();
    settleMist();
  };

  /* ---------------------------------------------------------------- size reporting */
  let lastW = 0, lastH = 0, sizeQueued = false;
  function sendSize(live) {
    sizeQueued = false;
    const w = Math.ceil(root.offsetWidth), h = Math.ceil(root.offsetHeight);
    if (w !== lastW || h !== lastH) { lastW = w; lastH = h; post(live === true ? { type: 'size', w, h, live: true } : { type: 'size', w, h }); }
  }
  function sizeSoon() { if (!sizeQueued) { sizeQueued = true; setTimeout(sendSize, 0); } }
  new ResizeObserver(sizeSoon).observe(root);

  window.GenieUI = {
    init(kind, feather, tone) {
      document.documentElement.style.setProperty('--feather', (feather ?? 14) + 'px');
      document.body.dataset.kind = kind;
      if (tone) document.body.dataset.tone = tone;   // 'dark' | 'light'; default follows the system
      if (kind === 'mist') ensureMist();
      sizeSoon();
    },
    /* Colour theme (docs/02 §3.1): the four roles as CSS variables; everything below reads var(--ion) etc. */
    setTheme(t) {
      const r = document.documentElement.style;
      for (const k of ['ion', 'tide', 'orchid', 'ember']) if (t && t[k]) r.setProperty('--' + k, t[k]);
    },
    renderVersion(payload) {
      renderID = payload.renderID;
      window.GenieUI.render(payload.spec);
    },
    render(s) {
      // a new version of the card from its owner keeps what the card stored for itself
      if (spec && spec.store && s && s.store == null) s.store = spec.store;
      // its sources keep running across a redraw (the app restarts them only when they change): keep what is known
      const keep = health.sources, names = Object.keys((s && s.sources) || {});
      resetHealth();
      names.forEach((n) => { if (keep[n]) health.sources[n] = keep[n]; });
      renderCard(s); sendSize();
      healthChanged();
    },
    /* The app: a live source's new value (or its error). Bound blocks are redrawn; canvases are told. */
    data(d) {
      if (!d || !d.name) return;
      const name = String(d.name);
      if (d.error) {
        health.sources[name] = { ok: false, error: String(d.error), at: Date.now(), n: ((health.sources[name] || {}).n || 0) };
        noteError(`source ${name}`, d.error);
      } else {
        liveData[name] = { value: d.value, at: Date.now() };
        health.sources[name] = { ok: true, at: Date.now(), n: ((health.sources[name] || {}).n || 0) + 1 };
        // it works now: what it failed with before (the service was still starting) is no longer a problem
        health.errors = health.errors.filter((x) => x.where !== `source ${name}`);
        healthChanged();
      }
      liveMeta();
      if (d.error) return;
      redrawBound();
      if (card) card.querySelectorAll('iframe.canvas').forEach((f) => { try { f.contentWindow.postMessage({ __genieData: { name, value: d.value, at: Date.now() } }, '*'); } catch (e) { /* not loaded yet */ } });
    },
    /* The app: the card services and where they listen (svc:// and Genie.services). */
    services(m) {
      const before = JSON.stringify(services);
      services = m && typeof m === 'object' ? m : {};
      if (!card || JSON.stringify(services) === before) return;
      // a card that points at svc:// (images, canvas code) is drawn again with the real addresses
      if (spec && JSON.stringify(spec).includes('svc://')) { renderCard(spec); sendSize(); return; }
      card.querySelectorAll('iframe.canvas').forEach((f) => { try { f.contentWindow.postMessage({ __genieServices: services }, '*'); } catch (e) { /* not loaded yet */ } });
    },
    health() { return health; },
    /* The app: is this card pinned, is it saved (justSaved: it was saved just now — a little flash). */
    state(st) {
      if (!st) return;
      const b = card && card.querySelector('.tb.save'); if (b) b.classList.remove('busy');
      if ('pinned' in st) uiState.pinned = !!st.pinned;
      if ('saved' in st) uiState.saved = !!st.saved;
      paintState(!!st.justSaved);
    },
    requestSave,
    /* What the card holds right now (every patch applied): the app moves it into a collection with this. */
    currentSpec() { return spec ? JSON.parse(JSON.stringify(spec)) : null; },
    // Read the rendered blocks, never the backing spec, action payloads, fields or iframe source.
    // Offset counts Unicode characters plus one separator per block, including empty blocks.
    readCard(member, offset, preview) {
      if (!card || !renderID) return null;
      const fold = member && [...card.querySelectorAll('.fold.member')].find(x => x.dataset.id === member);
      const body = member ? fold?.querySelector('.fold-sc') : card.querySelector('.blocks');
      if (!body || body.querySelector('[data-removing]')) return null;
      // iframe load can precede the card's entrance animation by several hundred ms.
      if (preview && [...body.querySelectorAll('.blk')].some(w => w.classList.contains('enter') || Number(getComputedStyle(w).opacity) < .98)) return null;
      const title = member ? fold.dataset.title : card.querySelector('.head .title')?.textContent ?? spec.title;
      const out = { renderID, title: Array.from(String(title || '')).slice(0, 160).join(''), kind: member ? 'member' : spec.kind || 'panel',
        blocks: [], errors: health.errors.length, pendingCanvas: body.querySelectorAll('iframe.canvas:not([data-loaded])').length,
        canPreview: !member && !body.querySelector('.field, .fold.member') && !!body.querySelector('iframe.canvas, img, .chart') };
      let skip = offset, left = 3200;
      for (const [index, w] of [...body.children].entries()) {
        const type = w.dataset.blockType || 'text';
        const child = w.querySelector(':scope > .fold.member');
        const content = child ? child.dataset.title : type === 'canvas' || type === 'input' ? '' : type === 'checklist'
          ? [...w.querySelectorAll('.ck')].map(row => (row.classList.contains('on') ? '[x] ' : '[ ] ') + row.querySelector('.tx').textContent).join('\n')
          : w.innerText.trim();
        const chars = Array.from(content);
        if (skip >= chars.length + 1) { skip -= chars.length + 1; continue; }
        if (left <= 0 || out.blocks.length === 32) { out.next_offset = offset + 3200 - left; break; }
        const text = chars.slice(skip, skip + left).join('');
        const block = { index, type, text };
        if (child) block.card_id = child.dataset.id;
        out.blocks.push(block);
        if (chars.length - skip > left) { out.next_offset = offset + 3200; break; }
        left -= chars.length - skip + 1;
        skip = 0;
      }
      return out;
    },
    detachFold,
    /* The app keeps a collection's entries in step: add (newest first, unfolded) · update (the owner showed a new
       version) · patch (the owner patched it) · remove (the owner closed it). */
    collect(op) {
      if (!spec || !op) return;
      spec.blocks = spec.blocks || [];
      if (op.add) {
        const m = op.add, i = foldAt(m.id);
        const f = { type: 'fold', id: m.id, title: m.title || '卡片', meta: m.meta || '', blocks: m.blocks || [], open: true,
                    member: true, detach: true, max_height: m.max_height || 300 };
        spec.blocks.forEach((x) => { if (x && x.type === 'fold' && x.id !== m.id) x.open = false; });
        if (i >= 0) spec.blocks[i] = f; else spec.blocks.unshift(f);
        shutFolds.delete(m.id);
      }
      if (op.update) { const i = foldAt(op.update.id); if (i >= 0) { const f = spec.blocks[i]; if (op.update.title != null) f.title = op.update.title; if (op.update.blocks) f.blocks = op.update.blocks; } }
      if (op.patch) { const i = foldAt(op.patch.id); if (i >= 0) applyOps(spec.blocks[i], op.patch.ops); }
      if (op.remove) { const i = foldAt(op.remove); if (i >= 0) spec.blocks.splice(i, 1); }
      countMeta();
      renderCard(spec); sendSize();
    },
    /* A saved card coming back keeps the size it was saved at. */
    setSize(sz) {
      const w = +(sz && sz.w) || 0, h = +(sz && sz.h) || 0;
      userSize = w || h ? { w: w || null, h: h || null } : null;
      if (card) { renderCard(spec); sendSize(); }
    },
    patch(ops) { patch(ops); fitCard(); sendSize(); specChanged(); },
    /* The app: the display's visible area the card lives on (points), so a card never grows past it. */
    room(r) { room = { w: +(r && r.w) || 0, h: +(r && r.h) || 0 }; fitCard(); sendSize(); },
    reveal,
    mist,
    /* The app's right-click menu: the card as plain text (copy / save to the info library) and what was clicked. */
    cardText() {
      if (!card) return '';
      const title = (spec && spec.title) || '';
      const body = card.querySelector('.blocks');
      const text = body ? body.innerText.replace(/\n{3,}/g, '\n\n').trim() : '';
      return title && !text.startsWith(title) ? `${title}\n\n${text}` : text;
    },
    selectionText() { return String(window.getSelection() || '').trim(); },
    /* The app: this card lost the keyboard (the user clicked elsewhere or pressed Esc). */
    blurred() { if (card) card.classList.remove('focused'); },
    focused() { if (card) card.classList.add('focused'); },
    fetchResult(result, status, headers, body, error) {
      if (result && typeof result === 'object') {
        fetchResult(result.id, result.status, result.headers, result.body, result.error);
      } else {
        fetchResult(result, status, headers, body, error);
      }
    },
  };
})();
