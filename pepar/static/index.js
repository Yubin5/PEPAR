(() => {
  const cfg = JSON.parse(document.getElementById('pepar-init').textContent);
  const DEFAULT_LANG = cfg.defaultLang;
  const DEFAULT_SRC_LANG = cfg.defaultSrcLang;
  const TEXT_MAX = cfg.textMax;
  const OCR_INFO = cfg.ocrInfo || {};
  const OCR_FALLBACK_MODEL = cfg.ocrFallbackModel || '';
  const DEFAULT_OCR_LANGS = new Set(['en', 'zh', 'ja', 'ko', 'es', 'fr', 'de']);

  const $ = id => document.getElementById(id);
  const sel = $('model');
  const langSel = $('lang');
  const langText = $('lang-text');
  const srcLangSel = $('src-lang');
  const srcLangText = $('src-lang-text');
  const swapBtn = $('swap-lang');

  // 마지막 선택값 복원
  const restore = (key, el, checkOption = false) => {
    try {
      const v = localStorage.getItem(key);
      if (v && (!checkOption || [...el.options].some(o => o.value === v))) el.value = v;
    } catch {}
  };
  restore('pepar-model', sel, true);
  restore('pepar-lang', langSel, true);
  restore('pepar-src-lang', srcLangSel, true);
  restore('pepar-lang-text', langText);
  restore('pepar-src-lang-text', srcLangText);

  const saveStore = (k, v) => { try { localStorage.setItem(k, v); } catch {} };
  sel.addEventListener('change', () => { saveStore('pepar-model', sel.value); updateOcrHint(); });
  langText.addEventListener('input', () => saveStore('pepar-lang-text', langText.value));
  srcLangText.addEventListener('input', () => saveStore('pepar-src-lang-text', srcLangText.value));

  const ocrSupports = srcCode => {
    if (!OCR_INFO.configured) return false;
    if (!srcCode || srcCode === DEFAULT_SRC_LANG) return true;
    if (srcCode === 'other') return false;
    if (Array.isArray(OCR_INFO.supported_langs)) return OCR_INFO.supported_langs.includes(srcCode);
    return DEFAULT_OCR_LANGS.has(srcCode);
  };

  const hasVisionAvailable = () => {
    if (OCR_FALLBACK_MODEL) return true;
    const opt = sel.selectedOptions[0];
    if (!opt) return false;
    return !!opt.dataset.vision;
  };

  const hasAnyVisionModel = () => {
    if (OCR_FALLBACK_MODEL) return true;
    return [...sel.options].some(o => o.dataset.vision === '1');
  };

  const updateLangUI = () => {
    const customDst = langSel.value === 'other';
    langText.hidden = !customDst;
    langText.disabled = !customDst;
    const customSrc = srcLangSel.value === 'other';
    srcLangText.hidden = !customSrc;
    srcLangText.disabled = !customSrc;
    $('lang-warn').hidden = !customDst && !customSrc;
    swapBtn.disabled = srcLangSel.value === DEFAULT_SRC_LANG;
    updateOcrHint();
  };

  const updateOcrHint = () => {
    const hint = $('ocr-hint');
    const warn = $('vision-warn');
    const src = srcLangSel.value;

    if (OCR_INFO.configured) {
      if (ocrSupports(src)) {
        warn.hidden = true;
        if (src === DEFAULT_SRC_LANG) {
          hint.textContent = OCR_INFO.ok
            ? `OCR 서버(${OCR_INFO.engine})가 우선 읽고, 인식률이 낮거나 미지원 문자면 비전 모델로 자동 전환합니다.`
            : '외부 OCR 서버가 설정되어 있으나 현재 응답하지 않습니다. 설정 페이지에서 연결을 확인해 주세요.';
        } else {
          hint.textContent = OCR_INFO.ok
            ? `OCR 서버(${OCR_INFO.engine})로 글자를 읽습니다. 텍스트 전용 모델로도 번역할 수 있습니다.`
            : '외부 OCR 서버가 설정되어 있으나 현재 응답하지 않습니다. 설정 페이지에서 연결을 확인해 주세요.';
        }
        hint.className = OCR_INFO.ok ? 'hint' : 'hint warn';
      } else {
        hint.textContent = '선택한 원문 언어는 OCR 서버가 지원하지 않아 비전 모델(VLM)로 읽습니다.';
        hint.className = 'hint';
        warn.hidden = hasVisionAvailable() || hasAnyVisionModel() || !sel.options.length;
      }
    } else {
      hint.textContent = '현재 비전 모델(VLM)로 이미지를 읽습니다. 설정에서 외부 OCR 서버를 연결하면 텍스트 모델도 사용할 수 있습니다.';
      hint.className = 'hint';
      warn.hidden = hasVisionAvailable() || !sel.options.length;
    }
  };

  langSel.addEventListener('change', () => {
    saveStore('pepar-lang', langSel.value);
    updateLangUI();
    if (langSel.value === 'other') langText.focus();
  });
  srcLangSel.addEventListener('change', () => {
    saveStore('pepar-src-lang', srcLangSel.value);
    updateLangUI();
    if (srcLangSel.value === 'other') srcLangText.focus();
  });
  swapBtn.addEventListener('click', () => {
    if (srcLangSel.value === DEFAULT_SRC_LANG) return;
    const prevSrc = srcLangSel.value, prevDst = langSel.value;
    const prevSrcTxt = srcLangText.value, prevDstTxt = langText.value;
    srcLangSel.value = prevDst;
    langSel.value = prevSrc;
    srcLangText.value = prevDstTxt;
    langText.value = prevSrcTxt;
    saveStore('pepar-src-lang', srcLangSel.value);
    saveStore('pepar-lang', langSel.value);
    saveStore('pepar-src-lang-text', srcLangText.value);
    saveStore('pepar-lang-text', langText.value);
    updateLangUI();
  });
  updateLangUI();

  const slotOf = (model, lang) => lang === DEFAULT_LANG ? model : `${model}@${lang}`;
  const el = (tag, props = {}, ...kids) => {
    const e = document.createElement(tag);
    Object.assign(e, props);
    for (const k of kids) if (k != null) e.append(k);
    return e;
  };
  const langTag = d => {
    const hasSrc = d.src_lang && d.src_lang !== DEFAULT_SRC_LANG;
    const hasDst = d.lang && d.lang !== DEFAULT_LANG;
    if (!hasSrc && !hasDst) return null;
    const text = hasSrc ? `${d.src_lang_name} → ${d.lang_name}` : d.lang_name;
    return el('span', {
      className: d.custom_lang ? 'tag custom-lang' : 'tag',
      textContent: text,
      title: d.custom_lang ? '직접 입력한 언어 (지원 불안정)' : '',
    });
  };

  const setTab = name => {
    for (const b of document.querySelectorAll('.tabs [data-tab]')) b.setAttribute('aria-selected', String(b.dataset.tab === name));
    $('panel-url').hidden = name !== 'url';
    $('panel-pdf').hidden = name !== 'pdf';
    $('panel-image').hidden = name !== 'image';
    $('panel-text').hidden = name !== 'text';
    updateOcrHint();
    saveStore('pepar-tab', name);
  };
  for (const b of document.querySelectorAll('.tabs [data-tab]')) b.addEventListener('click', () => setTab(b.dataset.tab));
  try { const t = localStorage.getItem('pepar-tab'); if (['pdf', 'image', 'text'].includes(t)) setTab(t); } catch {}

  const textArea = $('text');
  const showCount = () => {
    const n = textArea.value.length;
    $('text-count').textContent = n ? `${n.toLocaleString()} / ${TEXT_MAX.toLocaleString()}자` : '';
  };
  restore('pepar-text-draft', textArea);
  textArea.addEventListener('input', () => { showCount(); saveStore('pepar-text-draft', textArea.value); });
  showCount();

  const fileInput = $('image'), pdfInput = $('pdf'), htmlInput = $('html-file');
  const isPdf = f => f.type === 'application/pdf' || /\.pdf$/i.test(f.name);
  const isHtml = f => ['text/html', 'application/xhtml+xml', 'multipart/related', 'message/rfc822'].includes(f.type) || /\.(?:x?html?|mhtml?)$/i.test(f.name);
  const showFile = () => {
    const f = fileInput.files[0];
    $('file-label').textContent = f ? f.name : '이미지 선택 · 끌어놓기 · 붙여넣기';
  };
  const showPdf = () => {
    const f = pdfInput.files[0];
    $('pdf-label').textContent = f ? f.name : 'PDF 선택 · 끌어놓기';
  };
  const showHtml = () => {
    const f = htmlInput.files[0];
    $('html-label').textContent = f ? f.name : '또는 HTML/MHTML 파일 선택 · 끌어놓기';
  };
  const put = (input, f) => {
    const dt = new DataTransfer();
    dt.items.add(f);
    input.files = dt.files;
  };
  const setFile = f => {
    if (!f) return false;
    if (isPdf(f)) { put(pdfInput, f); setTab('pdf'); showPdf(); return true; }
    if (isHtml(f)) { put(htmlInput, f); setTab('url'); showHtml(); return true; }
    if (!f.type.startsWith('image/')) return false;
    put(fileInput, f);
    setTab('image');
    showFile();
    return true;
  };
  fileInput.addEventListener('change', showFile);
  pdfInput.addEventListener('change', showPdf);
  htmlInput.addEventListener('change', showHtml);
  for (const drop of [$('drop'), $('drop-pdf'), $('drop-html')]) {
    drop.addEventListener('dragover', e => { e.preventDefault(); drop.classList.add('drag'); });
    drop.addEventListener('dragleave', () => drop.classList.remove('drag'));
    drop.addEventListener('drop', e => { e.preventDefault(); drop.classList.remove('drag'); setFile(e.dataTransfer.files[0]); });
  }
  $('url-submit').addEventListener('click', e => {
    if (!$('url').value.trim()) { e.preventDefault(); $('url').focus(); }
  });
  $('url').addEventListener('keydown', e => {
    if (e.key === 'Enter') { e.preventDefault(); $('url-submit').click(); }
  });
  $('html-submit').addEventListener('click', e => {
    if (!htmlInput.files.length) { e.preventDefault(); htmlInput.click(); }
  });
  $('pdf-submit').addEventListener('click', e => {
    if (!pdfInput.files.length) { e.preventDefault(); pdfInput.click(); }
  });
  $('pdf-url-submit').addEventListener('click', e => {
    if (!$('pdf-url').value.trim()) { e.preventDefault(); $('pdf-url').focus(); }
  });
  $('pdf-url').addEventListener('keydown', e => {
    if (e.key === 'Enter') { e.preventDefault(); $('pdf-url-submit').click(); }
  });
  document.addEventListener('paste', e => {
    const f = [...(e.clipboardData?.files || [])].find(f => f.type.startsWith('image/'));
    if (f && setFile(new File([f], f.name && f.name !== 'image.png' ? f.name : `붙여넣은 이미지 ${new Date().toLocaleString()}.png`, { type: f.type }))) e.preventDefault();
  });
  $('image-submit').addEventListener('click', e => {
    if (!fileInput.files.length) { e.preventDefault(); fileInput.click(); return; }
    const needsVlm = !ocrSupports(srcLangSel.value);
    if (needsVlm && !hasVisionAvailable() && !hasAnyVisionModel() && !confirm(`${sel.value}은(는) 이미지를 읽지 못하는 모델로 보입니다. 그래도 보낼까요?`)) {
      e.preventDefault();
    } else if (needsVlm && !OCR_FALLBACK_MODEL && /-e[24]b$/.test(sel.value) && !confirm(`${sel.value}은(는) 작은 모델이라 글자 위치와 내용이 부정확합니다. gemma4-12b를 권장합니다.\n그래도 ${sel.value}로 번역할까요?`)) {
      e.preventDefault();
    }
  });
  $('form').addEventListener('submit', e => {
    if (srcLangSel.value === 'other' && !srcLangText.value.trim()) {
      e.preventDefault();
      srcLangText.focus();
      return;
    }
    if (langSel.value === 'other' && !langText.value.trim()) {
      e.preventDefault();
      langText.focus();
      return;
    }
    if (e.submitter?.id === 'text-submit' && !textArea.value.trim()) {
      e.preventDefault();
      textArea.focus();
      return;
    }
    e.preventDefault();
    send(e.submitter || $('panel-url').querySelector('button[type="submit"]'));
  });

  const notice = (err, ...parts) => {
    $('notice').className = err ? 'notice err' : 'notice';
    $('notice').replaceChildren(...parts);
  };
  const openLink = href => el('a', { href, target: '_blank', textContent: '열기' });
  const watching = new Map();

  async function send(btn) {
    const panel = btn.closest('[id^="panel-"]');
    const method = (btn.getAttribute('formmethod') || 'get').toUpperCase();
    const fd = new FormData();
    fd.append('model', sel.value);
    fd.append('lang', langSel.value);
    if (langSel.value === 'other') fd.append('lang_text', langText.value);
    fd.append('src_lang', srcLangSel.value);
    if (srcLangSel.value === 'other') fd.append('src_lang_text', srcLangText.value);
    for (const x of panel.querySelectorAll('input[name], textarea[name]')) {
      if (x.type === 'file') { if (method === 'POST' && x.files[0]) fd.append(x.name, x.files[0]); }
      else fd.append(x.name, x.value);
    }
    let url = btn.getAttribute('formaction') || $('form').getAttribute('action');
    const init = { method, headers: { Accept: 'application/json' } };
    if (method === 'GET') url += '?' + new URLSearchParams(fd); else init.body = fd;
    btn.disabled = true;
    notice(false, '보내는 중…');
    try {
      const r = await fetch(url, init);
      if (r.status === 401) { location.reload(); return; }
      const data = await r.json().catch(() => ({ error: `요청을 처리하지 못했습니다 (HTTP ${r.status}).` }));
      if (!r.ok || data.error) throw new Error(data.error || `HTTP ${r.status}`);
      if (data.status === 'done') {
        notice(false, '이미 번역한 문서입니다 · ', openLink(data.href));
      } else {
        notice(false, data.status === 'running' ? '이미 번역 중입니다. 아래 「번역 중」에서 확인하세요.'
                                                : '번역을 시작했습니다. 아래 「번역 중」에서 확인하세요.');
        watching.set(`${data.model}/${data.key}`, data.href);
        clearPanel(panel);
      }
      pollNow();
    } catch (err) {
      notice(true, err.message);
    } finally {
      btn.disabled = false;
    }
  }

  function clearPanel(panel) {
    for (const x of panel.querySelectorAll('input[name], textarea[name]')) x.value = '';
    showFile(); showPdf(); showCount();
    if (panel.contains(textArea)) { try { localStorage.removeItem('pepar-text-draft'); } catch {} }
  }

  const dur = s => s >= 3600 ? `${Math.floor(s / 3600)}시간 ${Math.round(s % 3600 / 60)}분`
                 : s >= 60 ? `${Math.floor(s / 60)}분 ${s % 60}초` : `${s}초`;
  const host = u => { try { return new URL(u).hostname; } catch { return u || ''; } };
  const kindOf = x => x.kind || (x.key.startsWith('i-') ? 'image' : x.key.startsWith('t-') ? 'text' : x.key.startsWith('p-') ? 'pdf' : 'doc');
  const KIND_LABEL = { doc: '문서', pdf: 'PDF', image: '이미지', text: '텍스트' };
  const UNIT = { doc: '블록', pdf: '문단', image: '라벨', text: '블록' };
  const sourceOf = (key, url) => key.startsWith('w-') ? host(url) : 'arXiv';
  const kindTag = x => el('span', { className: `tag kind kind-${kindOf(x)}`, textContent: KIND_LABEL[kindOf(x)] });

  function when(iso) {
    const d = new Date(iso), s = (Date.now() - d) / 1000;
    const rel = s < 60 ? '방금' : s < 3600 ? `${Math.floor(s / 60)}분 전` : s < 86400 ? `${Math.floor(s / 3600)}시간 전`
              : s < 86400 * 30 ? `${Math.floor(s / 86400)}일 전` : null;
    const abs = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')} `
              + `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
    return rel ? `${rel} (${abs})` : abs;
  }

  function highlight(text, terms) {
    const frag = document.createDocumentFragment();
    const ts = terms.filter(Boolean).map(t => t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
    if (!ts.length) { frag.append(text); return frag; }
    const re = new RegExp(`(${ts.join('|')})`, 'gi');
    text.split(re).forEach((part, i) => frag.append(i % 2 ? el('mark', { textContent: part }) : part));
    return frag;
  }

  let jobKeys = new Set();

  function renderJobs(jobs) {
    $('jobs-section').hidden = !jobs.length;
    $('jobs-count').textContent = jobs.length ? `${jobs.length}개` : '';
    $('jobs').replaceChildren(...jobs.map(j => {
      const href = `/view/${encodeURIComponent(j.model)}/${encodeURIComponent(j.key)}`;
      const bar = el('div', { className: 'bar' }, el('div'));
      let status;
      if (j.stage === 'error') {
        bar.hidden = true;
        const dismiss = el('button', { type: 'button', className: 'more', textContent: '×', title: '닫기' });
        dismiss.addEventListener('click', async () => {
          await fetch(`/api/jobs/${encodeURIComponent(j.model)}/${encodeURIComponent(j.key)}`, { method: 'DELETE' }).catch(() => {});
          pollNow();
        });
        status = el('span', { className: 'err' }, `실패: ${j.message} · `, el('a', { href, target: '_blank', textContent: '다시 시도' }), ' ', dismiss);
      } else if (j.stage === 'queued') {
        bar.classList.add('queued');
        bar.firstChild.style.width = '0%';
        const w = j.wait ? ` · 약 ${dur(j.wait)}${j.wait_partial ? ' 이상' : ''} 뒤 시작` : '';
        status = `대기 중 · 앞선 작업 ${j.ahead}개${w}`;
      } else if (j.stage === 'reading') {
        if (j.total > 1 && j.done) bar.firstChild.style.width = j.done / j.total * 100 + '%'; else bar.classList.add('indeterminate');
        status = '글자를 읽는 중…' + (j.total > 1 ? ` ${j.done} / ${j.total}` : '');
      } else if (j.stage === 'fetching' || (j.stage === 'translating' && !j.total)) {
        bar.classList.add('indeterminate');
        status = '원문을 가져오는 중…';
      } else {
        const pct = j.total ? j.done / j.total * 100 : 0;
        if (j.done === 0) bar.classList.add('indeterminate'); else bar.firstChild.style.width = pct + '%';
        status = j.done === 0 ? `0 / ${j.total} 블록`
               : `${j.done} / ${j.total} 블록 (${Math.round(pct)}%)` + (j.eta != null ? ` · 남은 시간 약 ${dur(j.eta)}` : '');
      }
      if (j.stage !== 'error') {
        const stop = el('button', { type: 'button', className: 'linkbtn', textContent: j.cancelling ? '취소 중…' : '취소', disabled: !!j.cancelling });
        stop.addEventListener('click', async () => {
          stop.disabled = true;
          await fetch(`/api/jobs/${encodeURIComponent(j.model)}/${encodeURIComponent(j.key)}`, { method: 'DELETE' }).catch(() => {});
          pollNow();
        });
        status = el('span', {}, status, ' · ', stop);
      }
      return el('li', {},
        el('a', { href, target: '_blank', textContent: j.title || j.url || j.key }),
        el('div', { className: 'meta' },
          kindTag(j),
          kindOf(j) === 'doc' || (kindOf(j) === 'pdf' && !j.key.startsWith('p-')) ? el('span', { textContent: sourceOf(j.key, j.url) }) : null,
          el('span', { className: 'tag', textContent: j.llm || j.model }),
          langTag(j)),
        bar,
        el('div', { className: 'status' }, status));
    }));
  }

  async function pollJobs() {
    let jobs = [];
    try {
      const r = await fetch('/api/jobs');
      if (r.status === 401) { location.reload(); return; }
      jobs = await r.json();
    } catch {}
    const active = jobs.filter(j => j.stage !== 'error');
    const now = new Set(active.map(j => `${j.model}/${j.key}`));
    for (const [k, href] of watching) {
      if (now.has(k)) continue;
      const failed = jobs.find(j => `${j.model}/${j.key}` === k && j.stage === 'error');
      if (failed) notice(true, `번역에 실패했습니다: ${failed.message}`);
      else notice(false, '번역이 끝났습니다 · ', openLink(href));
      watching.delete(k);
    }
    if ([...jobKeys].some(k => !now.has(k))) loadDocs();
    jobKeys = now;
    renderJobs(jobs);
    clearTimeout(pollTimer);
    pollTimer = setTimeout(pollJobs, active.length ? 2000 : 5000);
  }
  let pollTimer;
  const pollNow = () => { clearTimeout(pollTimer); pollJobs(); };

  let docs = [];
  let contentHits = new Map();
  let searchSeq = 0;

  async function loadDocs() {
    try { docs = await (await fetch('/api/docs')).json(); } catch { docs = []; }
    renderDocs();
  }

  let kinds = new Set(Object.keys(KIND_LABEL));
  try { const s = JSON.parse(localStorage.getItem('pepar-kinds')); if (Array.isArray(s)) kinds = new Set(s.filter(k => k in KIND_LABEL)); } catch {}
  for (const b of document.querySelectorAll('#kind-filter [data-kind]')) b.addEventListener('click', () => {
    kinds.has(b.dataset.kind) ? kinds.delete(b.dataset.kind) : kinds.add(b.dataset.kind);
    saveStore('pepar-kinds', JSON.stringify([...kinds]));
    renderDocs();
  });

  function renderDocs() {
    const q = $('search').value.trim().toLowerCase();
    const terms = q.split(/\s+/).filter(Boolean);
    const matched = docs.filter(d => {
      if (!terms.length) return true;
      const hay = `${d.title} ${d.where} ${KIND_LABEL[kindOf(d)]} ${d.model} ${d.lang_name} ${d.src_lang_name || ''} ${d.ocr_engine || ''} ${d.url} ${d.key}`.toLowerCase();
      return terms.every(t => hay.includes(t)) || contentHits.has(`${d.model}/${d.key}`);
    });
    const counts = { doc: 0, pdf: 0, image: 0, text: 0 };
    for (const d of matched) counts[kindOf(d)]++;
    for (const b of document.querySelectorAll('#kind-filter [data-kind]')) {
      b.setAttribute('aria-pressed', String(kinds.has(b.dataset.kind)));
      b.querySelector('.n').textContent = counts[b.dataset.kind];
    }
    const shown = matched.filter(d => kinds.has(kindOf(d)));
    $('docs-count').textContent = terms.length || kinds.size < Object.keys(KIND_LABEL).length ? `${shown.length} / ${docs.length}개` : `${docs.length}개`;
    if (!shown.length) {
      const msg = !docs.length ? '아직 번역한 문서가 없습니다.' : !kinds.size ? '표시할 종류를 하나 이상 켜 주세요.'
                : terms.length ? '검색 결과가 없습니다.' : '선택한 종류의 번역 결과가 없습니다.';
      $('docs').replaceChildren(el('li', { className: 'empty', textContent: msg }));
      return;
    }
    $('docs').replaceChildren(...shown.map(d => {
      const hit = contentHits.get(`${d.model}/${d.key}`);
      const kind = kindOf(d);
      const meta = el('div', { className: 'meta' },
        kindTag(d),
        kind === 'doc' || (kind === 'pdf' && !d.key.startsWith('p-')) ? el('span', { textContent: d.where }) : null,
        el('span', { className: 'tag', textContent: d.llm }),
        langTag(d),
        d.ocr_engine ? el('span', { className: 'tag ocr', textContent: `OCR: ${d.ocr_engine}` }) : null,
        el('span', { textContent: when(d.translated_at), title: '번역한 시각' }));
      if (d.blocks) meta.append(el('span', { textContent: `${d.blocks}${kind === 'image' ? '개 라벨' : UNIT[kind]}` + (d.seconds ? ` · ${dur(d.seconds)} 소요` : '') }));
      if (d.failed) meta.append(el('span', { className: 'warn' }, `실패 ${d.failed}${UNIT[kind]} · `,
        el('a', { href: '#', textContent: '재번역', title: '실패한 항목만 다시 번역', onclick: e => { e.preventDefault(); retranslate(d, true); } })));
      const more = el('button', { className: 'more', type: 'button', textContent: '⋯', title: '더 보기' });
      more.setAttribute('aria-haspopup', 'menu');
      more.setAttribute('aria-expanded', 'false');
      more.addEventListener('click', e => { e.stopPropagation(); openMenu(more, d); });
      return el('li', {},
        kind === 'image' ? el('img', { className: 'thumb', src: `/image/${encodeURIComponent(d.key)}`, loading: 'lazy', alt: '' })
          : kind === 'pdf' ? el('img', { className: 'thumb', src: `/pdf/${encodeURIComponent(d.key)}/1.png`, loading: 'lazy', alt: '', style: 'object-position: top' }) : null,
        el('div', { className: 'body' },
          el('a', { href: docHref(d), target: '_blank' }, highlight(d.title, terms)),
          meta,
          hit ? el('div', { className: 'snippet' }, highlight(hit.snippet, [q]), hit.count > 1 ? ` (${hit.count}곳)` : '') : null),
        more);
    }));
  }

  const docHref = (d, q = '') => `/view/${encodeURIComponent(d.model)}/${encodeURIComponent(d.key)}${q}`;

  let menu = null;
  function closeMenu() {
    if (!menu) return;
    menu.anchor.setAttribute('aria-expanded', 'false');
    menu.remove();
    menu = null;
  }
  function openMenu(anchor, d) {
    const same = menu && menu.anchor === anchor;
    closeMenu();
    if (same) return;
    menu = el('div', { className: 'menu', role: 'menu' },
      el('a', { href: docHref(d), target: '_blank', textContent: '열기' }),
      d.failed ? el('button', { type: 'button', textContent: `실패 ${d.failed}${UNIT[kindOf(d)]}만 다시 번역`, onclick: () => { closeMenu(); retranslate(d, true); } }) : null,
      el('button', { type: 'button', textContent: '전체 다시 번역', onclick: () => { closeMenu(); retranslate(d, false); } }),
      el('button', { type: 'button', className: 'danger', textContent: '삭제…', onclick: () => { closeMenu(); confirmDelete(d); } }));
    menu.anchor = anchor;
    anchor.setAttribute('aria-expanded', 'true');
    document.body.append(menu);
    const r = anchor.getBoundingClientRect();
    const left = Math.max(8, Math.min(r.right - menu.offsetWidth, innerWidth - menu.offsetWidth - 8));
    menu.style.left = left + scrollX + 'px';
    menu.style.top = r.bottom + scrollY + 4 + 'px';
    menu.querySelector('a, button').focus();
  }
  document.addEventListener('click', e => { if (menu && !menu.contains(e.target)) closeMenu(); });
  document.addEventListener('keydown', e => { if (e.key === 'Escape') closeMenu(); });
  addEventListener('resize', closeMenu);

  function retranslate(d, failedOnly) {
    const dlg = $('retranslate'), pick = $('retranslate-model');
    const image = kindOf(d) === 'image';
    const src = d.src_lang && d.src_lang !== DEFAULT_SRC_LANG ? d.src_lang : srcLangSel.value;
    const allowTextOnly = OCR_INFO.configured && ocrSupports(src);
    $('retranslate-title').textContent = failedOnly ? `실패한 ${UNIT[kindOf(d)]}만 다시 번역` : '전체 다시 번역';
    $('retranslate-text').textContent = `“${d.title}”`;
    pick.replaceChildren(...[...sel.options].map(o => {
      const opt = el('option', { value: o.value, textContent: o.textContent });
      opt.disabled = image && !allowTextOnly && !OCR_FALLBACK_MODEL && !o.dataset.vision;
      return opt;
    }));
    pick.value = d.llm;
    if (pick.selectedOptions[0]?.disabled) pick.selectedIndex = [...pick.options].findIndex(o => !o.disabled);
    dlg.returnValue = '';
    dlg.onclose = () => {
      if (dlg.returnValue !== 'ok' || !pick.value) return;
      const srcQ = src && src !== DEFAULT_SRC_LANG ? `&src_lang=${encodeURIComponent(src)}` : '';
      location.href = failedOnly
        ? docHref(d, '?retry_failed=1' + (pick.value !== d.llm ? `&with=${encodeURIComponent(pick.value)}` : '') + srcQ)
        : docHref({ model: slotOf(pick.value, d.lang), key: d.key }, '?retranslate=1' + srcQ);
    };
    dlg.showModal();
  }

  function confirmDelete(d) {
    const dlg = $('confirm-delete');
    $('confirm-text').textContent = `“${d.title}” (${d.llm}${d.lang !== DEFAULT_LANG ? ' · ' + d.lang_name : ''}) 번역을 삭제합니다. 되돌릴 수 없습니다.`;
    dlg.returnValue = '';
    dlg.onclose = async () => {
      if (dlg.returnValue !== 'ok') return;
      try {
        const r = await fetch(`/api/docs/${encodeURIComponent(d.model)}/${encodeURIComponent(d.key)}`, { method: 'DELETE' });
        if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || `HTTP ${r.status}`);
      } catch (err) {
        alert('삭제하지 못했습니다: ' + err.message);
      }
      contentHits.delete(`${d.model}/${d.key}`);
      loadDocs();
    };
    dlg.showModal();
  }

  let timer;
  $('search').addEventListener('input', () => {
    renderDocs();
    clearTimeout(timer);
    timer = setTimeout(async () => {
      const q = $('search').value.trim();
      const seq = ++searchSeq;
      let hits = [];
      if (q.length >= 2) { try { hits = await (await fetch('/api/search?q=' + encodeURIComponent(q))).json(); } catch {} }
      if (seq !== searchSeq) return;
      contentHits = new Map(hits.map(h => [`${h.model}/${h.key}`, h]));
      renderDocs();
    }, 300);
  });

  loadDocs();
  pollJobs();
  setInterval(renderDocs, 60000);
})();
