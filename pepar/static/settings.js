(() => {
  const $ = id => document.getElementById(id);
  const form = $('settings-form');
  const statusEl = $('save-status');

  const setNotice = (msg, ok = true) => {
    statusEl.textContent = msg;
    statusEl.className = ok ? 'notice ok-text' : 'notice err';
  };

  const setTestMsg = (id, msg, ok = true) => {
    const el = $(id);
    el.textContent = msg;
    el.className = ok ? 'test-result ok-text' : 'test-result err';
  };

  $('test-llm').addEventListener('click', async () => {
    const btn = $('test-llm');
    btn.disabled = true;
    setTestMsg('llm-test-result', '연결 확인 중…', true);
    try {
      const r = await fetch('/api/settings/test', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ kind: 'llm', url: $('llm-url').value }),
      });
      if (r.status === 401) { location.reload(); return; }
      const d = await r.json();
      if (!d.ok) {
        setTestMsg('llm-test-result', d.error || '연결에 실패했습니다.', false);
      } else {
        const loaded = d.loaded?.length ? ` · 로드됨: ${d.loaded.join(', ')}` : '';
        setTestMsg('llm-test-result', `연결 성공 (${d.endpoint}, 모델 ${d.count}개${loaded})`, true);
      }
    } catch (e) {
      setTestMsg('llm-test-result', '요청 실패: ' + e.message, false);
    } finally {
      btn.disabled = false;
    }
  });

  $('test-ocr').addEventListener('click', async () => {
    const btn = $('test-ocr');
    btn.disabled = true;
    setTestMsg('ocr-test-result', '연결 확인 중…', true);
    try {
      const r = await fetch('/api/settings/test', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ kind: 'ocr', url: $('ocr-url').value }),
      });
      if (r.status === 401) { location.reload(); return; }
      const d = await r.json();
      if (d.configured === false) {
        setTestMsg('ocr-test-result', d.message || '비전 LLM OCR 모드로 동작합니다.', true);
      } else if (!d.ok) {
        setTestMsg('ocr-test-result', `연결 실패: ${d.error || '응답 없음'}`, false);
      } else {
        const langs = Array.isArray(d.supported_langs) ? ` · 지원 언어: ${d.supported_langs.join(', ')}` : '';
        setTestMsg('ocr-test-result', `연결 성공 (${d.engine || 'external-ocr'}${langs})`, true);
      }
    } catch (e) {
      setTestMsg('ocr-test-result', '요청 실패: ' + e.message, false);
    } finally {
      btn.disabled = false;
    }
  });

  form.addEventListener('submit', async e => {
    e.preventDefault();
    const saveBtn = $('save-btn');
    saveBtn.disabled = true;
    setNotice('저장 중…', true);
    try {
      const payload = {
        llm_url: $('llm-url').value.trim(),
        ocr_url: $('ocr-url').value.trim(),
        ocr_fallback_model: $('ocr-fallback-model').value.trim(),
        allow_private_urls: $('allow-private-urls').checked,
        keep_scripts: $('keep-scripts').checked,
      };
      const r = await fetch('/api/settings', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      if (r.status === 401) { location.reload(); return; }
      const d = await r.json();
      if (!r.ok || d.error) throw new Error(d.error || `HTTP ${r.status}`);
      $('llm-url').value = d.llm_url;
      $('ocr-url').value = d.ocr_url;
      $('ocr-fallback-model').value = d.ocr_fallback_model;
      $('allow-private-urls').checked = !!d.allow_private_urls;
      $('keep-scripts').checked = !!d.keep_scripts;
      setNotice('설정을 저장했습니다. 즉시 적용됩니다.', true);
    } catch (err) {
      setNotice(err.message, false);
    } finally {
      saveBtn.disabled = false;
    }
  });

  $('reset-btn').addEventListener('click', async () => {
    if (!confirm('웹에서 바꾼 설정을 지우고 config.toml / 환경 변수 기본값으로 되돌릴까요?')) return;
    const btn = $('reset-btn');
    btn.disabled = true;
    try {
      const r = await fetch('/api/settings/reset', { method: 'POST' });
      if (r.status === 401) { location.reload(); return; }
      const d = await r.json();
      $('llm-url').value = d.llm_url;
      $('ocr-url').value = d.ocr_url;
      $('ocr-fallback-model').value = d.ocr_fallback_model;
      $('allow-private-urls').checked = !!d.allow_private_urls;
      $('keep-scripts').checked = !!d.keep_scripts;
      setNotice('기본 설정으로 되돌렸습니다.', true);
    } catch (err) {
      setNotice('초기화 실패: ' + err.message, false);
    } finally {
      btn.disabled = false;
    }
  });
})();
