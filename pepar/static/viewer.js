(() => {
  const cfg = JSON.parse(document.getElementById('viewer-cfg').textContent);
  const allLabels = JSON.parse(document.getElementById('labels').textContent);
  const PAGE_PT = JSON.parse(document.getElementById('pagesizes').textContent);
  const toggle = document.getElementById('toggle');
  const allNodes = [];

  toggle.addEventListener('click', () => {
    const orig = document.getElementById('pages').classList.toggle('orig');
    toggle.textContent = orig ? '번역 보기' : '원문 보기';
  });

  function mathNode(runs) {
    const span = document.createElement('span');
    span.className = 'm';
    for (const [t, st] of runs || []) {
      let node = document.createTextNode(t);
      if (st.includes('i')) { const e = document.createElement('i'); e.append(node); node = e; }
      if (/[\^_]/.test(st)) { const e = document.createElement(st.includes('^') ? 'sup' : 'sub'); e.append(node); node = e; }
      span.append(node);
    }
    return span;
  }
  const fillRich = (n, text, math) => {
    const inner = document.createElement('span');
    inner.className = 'lb-t';
    inner.replaceChildren(...text.split(/<x(\d+)\/>/).map((part, k) => k % 2 ? mathNode(math?.[+part]) : part));
    n.replaceChildren(inner);
  };

  function setupPage(stage, img, labels, nodes) {
    let ready;
    const page = { stage, img, labels, ready: new Promise(r => { ready = r; }) };

    function fallback() {
      const W = img.naturalWidth, H = img.naturalHeight;
      return labels.map(({ box, lines = 1 }) => {
        const h = (box[3] - box[1]) * H / lines;
        const rect = [box[0] * W - h * 0.2, box[1] * H - h * 0.25, box[2] * W + h * 0.2, box[3] * H + h * 0.55];
        return { rect: [Math.max(0, rect[0]), Math.max(0, rect[1]), Math.min(W, rect[2]), Math.min(H, rect[3])], h };
      });
    }

    function analyze() {
      const W = img.naturalWidth, H = img.naturalHeight;
      const cv = document.createElement('canvas');
      cv.width = W; cv.height = H;
      const ctx = cv.getContext('2d', { willReadFrequently: true });
      ctx.drawImage(img, 0, 0);
      const px = ctx.getImageData(0, 0, W, H).data;
      const at = (x, y) => { const k = (Math.min(H - 1, Math.max(0, y | 0)) * W + Math.min(W - 1, Math.max(0, x | 0))) * 4; return [px[k], px[k + 1], px[k + 2]]; };
      const median = arr => [0, 1, 2].map(c => arr.map(p => p[c]).sort((a, b) => a - b)[arr.length >> 1]);
      const dist = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]);
      const lum = ([r, g, b]) => 0.2126 * r + 0.7152 * g + 0.0722 * b;
      const ringPts = (x1, y1, x2, y2, m) => {
        const ring = [];
        for (let t = 0; t <= 1; t += 0.05) {
          const x = x1 + (x2 - x1) * t, y = y1 + (y2 - y1) * t;
          ring.push(at(x, y1 - m), at(x, y2 + m), at(x1 - m, y), at(x2 + m, y));
        }
        return ring;
      };
      const ringBg = (...a) => median(ringPts(...a));
      const grow = (from, step, limit, gap, test, stop) => {
        let last = from;
        for (let v = from + step; Math.abs(v - from) <= limit && Math.abs(v - last) <= gap && !stop(v); v += step) if (test(v)) last = v;
        return last;
      };
      const boxes = labels.map(({ box }) => [box[0] * W, box[1] * H, box[2] * W, box[3] * H]);
      return labels.map(({ box, lines = 1 }, i) => {
        let [x1, y1, x2, y2] = [box[0] * W, box[1] * H, box[2] * W, box[3] * H].map(Math.round);
        const h = Math.max(4, (y2 - y1) / lines);
        const ring0 = ringPts(x1, y1, x2, y2, h * 0.35);
        const bg0 = median(ring0);
        const rest = ring0.filter(p => dist(p, bg0) >= 30);
        const c2 = rest.length ? median(rest) : bg0;
        const photo = ring0.filter(p => dist(p, bg0) < 30 || dist(p, c2) < 30).length < ring0.length * 0.8;
        const mixed = pts => {
          let ink = false, bg = false;
          for (const p of pts) {
            const d = dist(p, bg0);
            if (d > 60) ink = true; else if (d < 30) bg = true;
            if (ink && bg) return true;
          }
          return false;
        };
        const col = (a, b) => x => mixed(function* () { for (let y = a; y <= b; y++) yield at(x, y); }());
        const row = (a, b) => y => mixed(function* () { for (let x = a; x <= b; x++) yield at(x, y); }());
        const others = boxes.filter((_, j) => j !== i);
        const hitCol = (a, b) => x => others.some(o => x >= o[0] && x <= o[2] && Math.min(b, o[3]) - Math.max(a, o[1]) > h * 0.3);
        const hitRow = (a, b) => y => others.some(o => y >= o[1] && y <= o[3] && Math.min(b, o[2]) - Math.max(a, o[0]) > h * 0.3);
        const exactBox = stage.dataset.ocr === '0';
        if (photo && !exactBox) {
          const inner = [];
          for (let y = y1; y < y2; y += Math.max(1, (y2 - y1) / 12))
            for (let x = x1; x < x2; x += Math.max(1, (x2 - x1) / 40)) inner.push(at(x, y));
          const far0 = inner.filter(p => dist(p, bg0) > 90);
          const lt = far0.filter(p => lum(p) > 128), dk = far0.filter(p => lum(p) <= 128);
          const text = (lt.length >= dk.length ? lt : dk);
          if (text.length) {
            const tc = median(text);
            const hits = pts => { let n = 0; for (const p of pts) if (dist(p, tc) < 40 && ++n >= 3) return true; return false; };
            const tcol = (a, b) => x => hits(function* () { for (let y = a; y <= b; y++) yield at(x, y); }());
            const trow = (a, b) => y => hits(function* () { for (let x = a; x <= b; x++) yield at(x, y); }());
            y2 = grow(y2, 1, h * 0.6, Math.max(1, h * 0.08), trow(x1, x2), hitRow(x1, x2));
            y1 = grow(y1, -1, h * 0.6, Math.max(1, h * 0.08), trow(x1, x2), hitRow(x1, x2));
            x2 = grow(x2, 1, h * 2, h * 0.5, tcol(y1, y2), hitCol(y1, y2));
            x1 = grow(x1, -1, h * 2, h * 0.5, tcol(y1, y2), hitCol(y1, y2));
          }
        }
        if (!photo && !exactBox) {
          y2 = grow(y2, 1, h * 0.7, Math.max(1, h * 0.08), row(x1, x2), hitRow(x1, x2));
          y1 = grow(y1, -1, h * 0.5, Math.max(1, h * 0.08), row(x1, x2), hitRow(x1, x2));
          x2 = grow(x2, 1, h * 10, h * 0.5, col(y1, y2), hitCol(y1, y2));
          x1 = grow(x1, -1, h * 10, h * 0.5, col(y1, y2), hitCol(y1, y2));
        }
        const m = Math.max(1, h * (photo ? 0.2 : 0.12));
        const bg = ringBg(x1, y1, x2, y2, m + 2);
        const inside = [];
        for (let y = y1; y < y2; y += Math.max(1, (y2 - y1) / 12))
          for (let x = x1; x < x2; x += Math.max(1, (x2 - x1) / 40)) inside.push(at(x, y));
        const far = inside.filter(p => dist(p, bg) > 90);
        const light = far.filter(p => lum(p) > 128), dark = far.filter(p => lum(p) <= 128);
        const main = light.length >= dark.length ? light : dark;
        inside.sort((a, b) => dist(b, bg) - dist(a, bg));
        const inkColor = main.length ? median(main) : inside.length ? median(inside.slice(0, Math.max(1, inside.length / 10 | 0))) : [0, 0, 0];
        const fg = dist(inkColor, bg) > 90 ? inkColor : (lum(bg) > 128 ? [17, 17, 17] : [245, 245, 245]);
        const rect = [Math.max(0, x1 - m), Math.max(0, y1 - m), Math.min(W, x2 + m), Math.min(H, y2 + m)];
        if (!photo) return { rect, h, bg: `rgb(${bg})`, fg: `rgb(${fg})` };
        const edge = lum(fg) > 128 ? '#000' : '#fff';
        return { rect, h, photo, edge, bg: `rgba(${bg},.6)`, fg: `rgb(${fg})`,
                 shadow: [[-1, -1], [1, -1], [-1, 1], [1, 1], [0, 0]].map(([a, b]) => `${a * 1.5}px ${b * 1.5}px 1px ${edge}`).join(',') };
      });
    }

    let covers;
    function build() {
      try { covers = analyze(); } catch { covers = fallback(); }
      labels.forEach((lb, i) => {
        let n = null;
        if (lb.ko && lb.ko !== (lb.src || lb.text)) {
          n = document.createElement('div');
          n.className = 'lb';
          fillRich(n, lb.ko, lb.math);
          n.title = '원문: ' + lb.text;
          if (covers[i].bg) { n.style.background = covers[i].bg; n.style.color = covers[i].fg; }
          if (covers[i].photo) { n.classList.add('photo'); n.style.textShadow = covers[i].shadow; }
        } else if (!lb.ko && !lb.keep && /[^\W\d_]{2}/u.test(lb.text) && cfg.failed) {
          n = document.createElement('div');
          n.className = 'fail';
          n.title = '번역 실패: ' + lb.text;
        }
        if (n) stage.append(n);
        nodes.push(n);
      });
      layout();
      new ResizeObserver(layout).observe(stage);
      page.covers = covers;
      ready();
    }

    function layout() {
      const s = stage.clientWidth / img.naturalWidth;
      labels.forEach((_, i) => {
        const n = nodes[i];
        if (!n) return;
        const [x1, y1, x2, y2] = covers[i].rect.map(v => v * s);
        const h = covers[i].h * s;
        Object.assign(n.style, { left: x1 + 'px', top: y1 + 'px', width: x2 - x1 + 'px', height: y2 - y1 + 'px' });
        if (n.className === 'fail') return;
        const multi = (labels[i].lines || 1) > 1;
        n.classList.toggle('wrap', multi);
        n.classList.toggle('block', multi);
        n.classList.toggle('center', labels[i].align === 'center');
        let size = h * 0.9;
        const fits = () => n.scrollWidth <= n.clientWidth + 1 && n.scrollHeight <= n.clientHeight + 1;
        n.style.fontSize = size + 'px';
        if (!multi) {
          while (!fits() && size > h * 0.6) n.style.fontSize = (size *= 0.92) + 'px';
          if (!fits()) n.classList.add('wrap');
        }
        while (!fits() && size > 7) n.style.fontSize = (size *= 0.92) + 'px';
      });
    }

    if (img.complete && img.naturalWidth) build(); else img.addEventListener('load', build);
    return page;
  }

  document.querySelectorAll('tr[data-i]').forEach(tr => {
    const n = () => allNodes[+tr.dataset.p]?.[+tr.dataset.i];
    tr.addEventListener('mouseenter', () => n()?.classList.add('hl'));
    tr.addEventListener('mouseleave', () => n()?.classList.remove('hl'));
  });

  const allPages = [];
  document.querySelectorAll('.stage').forEach(stage => {
    const p = +stage.dataset.p;
    allNodes[p] = [];
    allPages[p] = setupPage(stage, stage.querySelector('img'), allLabels[p], allNodes[p]);
  });

  // ---------------------------------------------------------- 번역본 저장
  const IS_PDF = !!cfg.pdf;
  const FONT = 'system-ui, "Pretendard", "Noto Sans KR", sans-serif';
  const KEEP_ALL = cfg.lang === 'ko';
  const CJK = /[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]/;
  const CJK_SPLIT = /[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]|[^\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]+/g;
  const MATH_FONT = '"Times New Roman", "Nimbus Roman", "Liberation Serif", serif';

  function pieces(text, math) {
    const out = [];
    text.split(/<x(\d+)\/>/).forEach((part, k) => {
      if (k % 2) { out.push({ math: math?.[+part] || [] }); return; }
      for (const w of part.split(/(\s+)/)) {
        if (!w) continue;
        if (/^\s+$/.test(w)) out.push({ sp: true });
        else if (!KEEP_ALL && CJK.test(w)) out.push(...w.match(CJK_SPLIT).map(t => ({ t })));
        else out.push({ t: w });
      }
    });
    return out;
  }

  const textFont = (size, weight) => `${weight} ${size}px ${FONT}`;
  const runFont = (st, size, weight) =>
    `${st.includes('i') ? 'italic ' : ''}${weight} ${/[\^_]/.test(st) ? size * 0.7 : size}px ${MATH_FONT}`;

  function pieceWidth(ctx, p, size, weight) {
    if (p.t !== undefined) { ctx.font = textFont(size, weight); return ctx.measureText(p.t).width; }
    return p.math.reduce((w, [t, st]) => { ctx.font = runFont(st, size, weight); return w + ctx.measureText(t).width; }, 0);
  }

  function layoutLines(ctx, ps, maxW, wrap, size, weight) {
    if (!wrap) return [ps.filter((p, k) => !(p.sp && (k === 0 || k === ps.length - 1)))];
    ctx.font = textFont(size, weight);
    const spaceW = ctx.measureText(' ').width;
    const lines = [];
    let cur = [], curW = 0, space = false;
    const push = () => { if (cur.length) lines.push(cur); cur = []; curW = 0; };
    for (const p of ps) {
      if (p.sp) { if (cur.length) space = true; continue; }
      const pw = pieceWidth(ctx, p, size, weight);
      if (cur.length && curW + (space ? spaceW : 0) + pw > maxW) push();
      else if (cur.length && space) { cur.push({ sp: true }); curW += spaceW; }
      space = false;
      if (!cur.length && pw > maxW && p.t !== undefined) {
        let part = '';
        ctx.font = textFont(size, weight);
        for (const ch of p.t) {
          if (part && ctx.measureText(part + ch).width > maxW) { cur.push({ t: part }); push(); part = ''; }
          part += ch;
        }
        if (part) { cur.push({ t: part }); ctx.font = textFont(size, weight); curW = ctx.measureText(part).width; }
        continue;
      }
      cur.push(p);
      curW += pw;
    }
    push();
    return lines;
  }

  function lineWidth(ctx, line, size, weight) {
    ctx.font = textFont(size, weight);
    const spaceW = ctx.measureText(' ').width;
    return line.reduce((w, p) => w + (p.sp ? spaceW : pieceWidth(ctx, p, size, weight)), 0);
  }

  function drawLine(ctx, line, x, y, size, weight, c, s) {
    ctx.font = textFont(size, weight);
    const spaceW = ctx.measureText(' ').width;
    const put = (t, font, dy) => {
      ctx.font = font;
      if (c.photo) { ctx.lineJoin = 'round'; ctx.lineWidth = 3 / s; ctx.strokeStyle = c.edge; ctx.strokeText(t, x, y + dy); }
      ctx.fillStyle = c.fg || '#111';
      ctx.fillText(t, x, y + dy);
      x += ctx.measureText(t).width;
    };
    for (const p of line) {
      if (p.sp) { x += spaceW; continue; }
      if (p.t !== undefined) { put(p.t, textFont(size, weight), 0); continue; }
      for (const [t, st] of p.math) put(t, runFont(st, size, weight), st.includes('^') ? -0.35 * size : st.includes('_') ? 0.2 * size : 0);
    }
  }

  function drawPage(page) {
    const { img, labels, covers } = page;
    const W = img.naturalWidth, H = img.naturalHeight;
    const s = page.stage.clientWidth / W || 1;
    const cv = document.createElement('canvas');
    cv.width = W; cv.height = H;
    const ctx = cv.getContext('2d');
    ctx.drawImage(img, 0, 0);
    labels.forEach((lb, i) => {
      if (!lb.ko || lb.ko === (lb.src || lb.text)) return;
      const c = covers[i];
      const [x1, y1, x2, y2] = c.rect;
      const bw = x2 - x1, bh = y2 - y1;
      ctx.save();
      ctx.beginPath();
      ctx.rect(x1, y1, bw, bh);
      ctx.clip();
      if (c.photo) {
        ctx.filter = `blur(${12 / s}px)`;
        ctx.drawImage(img, 0, 0);
        ctx.filter = 'none';
      }
      ctx.fillStyle = c.bg || '#ffffffee';
      ctx.fillRect(x1, y1, bw, bh);
      const multi = (lb.lines || 1) > 1, topLeft = multi && lb.align !== 'center';
      const lhFactor = multi ? 1.25 : 1.15;
      const weight = c.photo ? 800 : 500;
      const ps = pieces(lb.ko, lb.math);
      let size = c.h * 0.9, wrap = multi, lines;
      const fits = () => {
        lines = layoutLines(ctx, ps, bw, wrap, size, weight);
        return lines.every(l => lineWidth(ctx, l, size, weight) <= bw + 1) && lines.length * size * lhFactor <= bh + 1;
      };
      if (!multi) {
        while (!fits() && size > c.h * 0.6) size *= 0.92;
        if (!fits()) wrap = true;
      }
      while (!fits() && size > 7 / s) size *= 0.92;
      const lh = size * lhFactor;
      const top = topLeft ? y1 : y1 + (bh - lines.length * lh) / 2;
      ctx.textAlign = 'left';
      ctx.textBaseline = 'middle';
      lines.forEach((line, k) => {
        const x = topLeft ? x1 : x1 + (bw - lineWidth(ctx, line, size, weight)) / 2;
        drawLine(ctx, line, x, top + lh * k + lh / 2, size, weight, c, s);
      });
      ctx.restore();
    });
    return cv;
  }

  function makePdf(pages) {
    const enc = new TextEncoder();
    const parts = [], offsets = [];
    let size = 0;
    const add = x => { const b = typeof x === 'string' ? enc.encode(x) : x; parts.push(b); size += b.length; };
    const obj = (n, dict, stream) => {
      offsets[n] = size;
      add(`${n} 0 obj\n${dict}`);
      if (stream) { add('\nstream\n'); add(stream); add('\nendstream'); }
      add('\nendobj\n');
    };
    add('%PDF-1.4\n');
    add(new Uint8Array([37, 226, 227, 207, 211, 10]));
    obj(1, '<< /Type /Catalog /Pages 2 0 R >>');
    obj(2, `<< /Type /Pages /Kids [${pages.map((_, k) => `${3 + 3 * k} 0 R`).join(' ')}] /Count ${pages.length} >>`);
    pages.forEach((pg, k) => {
      const n = 3 + 3 * k, content = enc.encode(`q ${pg.ptW} 0 0 ${pg.ptH} 0 0 cm /Im0 Do Q`);
      obj(n, `<< /Type /Page /Parent 2 0 R /MediaBox [0 0 ${pg.ptW} ${pg.ptH}] /Resources << /XObject << /Im0 ${n + 2} 0 R >> >> /Contents ${n + 1} 0 R >>`);
      obj(n + 1, `<< /Length ${content.length} >>`, content);
      obj(n + 2, `<< /Type /XObject /Subtype /Image /Width ${pg.w} /Height ${pg.h} /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length ${pg.bytes.length} >>`, pg.bytes);
    });
    const xref = size, count = 3 + 3 * pages.length;
    add(`xref\n0 ${count}\n0000000000 65535 f \n` + offsets.slice(1).map(o => `${String(o).padStart(10, '0')} 00000 n \n`).join(''));
    add(`trailer\n<< /Size ${count} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`);
    return new Blob(parts, { type: 'application/pdf' });
  }

  const toBlob = (cv, type, q) => new Promise(r => cv.toBlob(r, type, q));
  const saveBtn = document.getElementById('save');
  saveBtn.addEventListener('click', async () => {
    const label = saveBtn.textContent;
    saveBtn.disabled = true;
    try {
      allPages.forEach(pg => { pg.img.loading = 'eager'; });
      const out = [];
      for (const [k, pg] of allPages.entries()) {
        saveBtn.textContent = allPages.length > 1 ? `만드는 중… ${k + 1}/${allPages.length}` : '만드는 중…';
        await pg.ready;
        const cv = drawPage(pg);
        if (!IS_PDF) { out.push(await toBlob(cv, 'image/png')); break; }
        const bytes = new Uint8Array(await (await toBlob(cv, 'image/jpeg', 0.9)).arrayBuffer());
        const pt = PAGE_PT[k] || [595, 595 * cv.height / cv.width];
        out.push({ bytes, w: cv.width, h: cv.height, ptW: pt[0], ptH: pt[1] });
      }
      const blob = IS_PDF ? makePdf(out) : out[0];
      const base = cfg.title.replace(/\.(pdf|png|jpe?g|webp|gif|bmp)$/i, '');
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = `[번역] ${base}.${IS_PDF ? 'pdf' : 'png'}`;
      document.body.append(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 60000);
    } catch (e) {
      alert('번역본을 만들지 못했습니다: ' + e.message);
    } finally {
      saveBtn.disabled = false;
      saveBtn.textContent = label;
    }
  });
})();
