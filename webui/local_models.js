/**
 * 小宇工具箱 · 划词翻译本地模型管理面板
 */
(function () {
  'use strict';

  const API_BASE = '';
  const escapeHtml = window.escapeHtml || function (s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  };

  const PROFILE_LABELS = {
    auto: '自动识别',
    qwen_think: 'Qwen / 关思考链',
    hy_mt: 'HY-MT 混元专译',
    translategemma: 'TranslateGemma',
    generic_chat: '通用 Chat',
  };

  const SOURCE_LABELS = {
    managed: '托管',
    hermes: 'Hermes',
    custom: '导入',
  };

  const FIT_LABELS = {
    recommended: '推荐',
    ok: '可用',
    tight: '显存偏紧',
  };

  const state = {
    status: null,
    activeTab: 'my',
    open: false,
    advOpen: false,
    confirmDeletePath: '',
    confirmTimer: null,
    notice: null,
    pollTimer: null,
    pollCount: 0,
    prevActiveDlIds: new Set(),
  };

  function normPath(p) {
    return String(p || '').trim().replace(/\//g, '\\').toLowerCase();
  }

  function fileBase(p) {
    const s = String(p || '').trim();
    const idx = Math.max(s.lastIndexOf('\\'), s.lastIndexOf('/'));
    return idx >= 0 ? s.slice(idx + 1) : s;
  }

  function fmtSpeed(bps) {
    const n = Number(bps || 0);
    if (!n) return '';
    if (n >= 1024 * 1024) return (n / (1024 * 1024)).toFixed(1) + ' MB/s';
    return Math.max(1, Math.round(n / 1024)) + ' KB/s';
  }

  function fmtBytesGB(bytes) {
    const b = Number(bytes || 0);
    if (!b) return '0 GB';
    if (b >= 1024 ** 3) return (b / (1024 ** 3)).toFixed(2) + ' GB';
    return (b / (1024 ** 2)).toFixed(0) + ' MB';
  }

  function isModelActive(item, st) {
    if (!st || st.provider !== 'managed') return false;
    const act = st.active_model || '';
    if (!act) return false;
    if (normPath(item.path) === normPath(act)) return true;
    if (act.indexOf('\\') === -1 && act.indexOf('/') === -1) {
      return String(item.filename || '').toLowerCase() === act.toLowerCase();
    }
    return false;
  }

  function activeRuntimeTask(st) {
    const dls = st?.downloads || {};
    for (const k of Object.keys(dls)) {
      if (k.startsWith('runtime:')) {
        const t = dls[k];
        if (t && ['queued', 'downloading', 'extracting'].includes(t.state)) return t;
      }
    }
    return null;
  }

  function hasActiveWork(st) {
    if (!st) return false;
    if (st.provider === 'managed' && st.backend_state === 'starting') return true;
    const dls = st.downloads || {};
    return Object.values(dls).some((t) => ['queued', 'downloading', 'verifying', 'extracting'].includes(t?.state));
  }

  function setNotice(kind, text) {
    state.notice = text ? { kind, text } : null;
    renderNotice();
  }

  function renderNotice() {
    const box = document.getElementById('lmNoticeBox');
    if (!box) return;
    if (!state.notice || !state.notice.text) {
      box.hidden = true;
      box.textContent = '';
      box.className = 'lm-notice';
      return;
    }
    box.hidden = false;
    box.className = 'lm-notice ' + (state.notice.kind || 'info');
    box.textContent = state.notice.text;
  }

  function emitUpdate() {
    try {
      window.dispatchEvent(new CustomEvent('xy-local-model-changed', {
        detail: state.status,
      }));
    } catch (_) {}
  }

  function syncPolling(st) {
    const active = hasActiveWork(st);
    if (active && !state.pollTimer) {
      state.pollCount = 0;
      state.pollTimer = setInterval(async () => {
        state.pollCount += 1;
        if (state.pollCount > 900) {
          stopPoll();
          return;
        }
        await refresh({ silent: true, probe: false });
      }, 800);
    } else if (!active && state.pollTimer) {
      stopPoll();
    }
  }

  function stopPoll() {
    if (state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
  }

  async function apiGet(path) {
    const resp = await fetch(API_BASE + path, { cache: 'no-store' });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);
    return data;
  }

  async function apiPost(path, body) {
    const resp = await fetch(API_BASE + path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {}),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);
    return data;
  }

  function tryPatchProgressOnly(data) {
    const panel = document.getElementById('localModelPanel');
    if (!panel || !state.open) return false;
    const activeEl = document.activeElement;
    if (activeEl && panel.contains(activeEl) && activeEl.tagName === 'INPUT') {
      return true;
    }
    const dls = data?.downloads || {};
    const curActive = new Set(
      Object.values(dls)
        .filter((t) => ['queued', 'downloading', 'verifying', 'extracting'].includes(t?.state))
        .map((t) => `${t.task_id}:${t.state}`)
    );
    const sameSet = curActive.size === state.prevActiveDlIds.size
      && [...curActive].every((x) => state.prevActiveDlIds.has(x));
    if (!sameSet || curActive.size === 0) {
      state.prevActiveDlIds = curActive;
      return false;
    }
    // 仅更新进度条与文本，避免闪烁与重绘中断
    let patched = false;
    for (const t of Object.values(dls)) {
      const fill = panel.querySelector(`[data-lm-prog-fill="${CSS.escape(t.task_id)}"]`);
      const txt = panel.querySelector(`[data-lm-prog-txt="${CSS.escape(t.task_id)}"]`);
      if (fill && txt) {
        fill.style.width = `${t.percent || 0}%`;
        txt.textContent = formatTaskMeta(t);
        patched = true;
      }
    }
    return patched;
  }

  function formatTaskMeta(t) {
    if (!t) return '';
    if (t.state === 'verifying') return '校验 GGUF…';
    if (t.state === 'extracting') return '解压安装…';
    if (t.state === 'queued') return '准备下载…';
    const spd = fmtSpeed(t.speed_bps);
    const parts = [`${t.percent || 0}%`];
    if (t.total_bytes) parts.push(`${fmtBytesGB(t.downloaded_bytes)} / ${fmtBytesGB(t.total_bytes)}`);
    if (spd) parts.push(spd);
    if (t.mirror) parts.push(t.mirror);
    return parts.join(' · ');
  }

  async function refresh(opts) {
    const o = opts || {};
    try {
      const q = o.probe ? '?probe=1' : '';
      const data = await apiGet('/api/translate/local/status' + q);
      const prevBs = state.status?.backend_state;
      state.status = data;
      emitUpdate();
      syncPolling(data);

      if (prevBs === 'starting' && data.backend_state === 'running' && data.running) {
        setNotice('ok', `已就绪: ${data.active_display}`);
      } else if (prevBs === 'starting' && data.backend_state === 'error') {
        setNotice('err', '8899 启动失败，请检查模型或显存');
      }

      if (state.open) {
        if (!tryPatchProgressOnly(data)) {
          render();
        }
      }
      return data;
    } catch (e) {
      if (!o.silent && state.open) {
        setNotice('err', '读取状态失败: ' + (e.message || e));
      }
      return null;
    }
  }

  async function applySelect(payload, msgText) {
    try {
      const res = await apiPost('/api/translate/local/select', payload);
      if (res.status) {
        state.status = res.status;
        emitUpdate();
        syncPolling(res.status);
      } else {
        await refresh({ silent: true, probe: false });
      }
      if (res.warning) {
        setNotice('warn', res.warning);
      } else if (res.restarting) {
        setNotice('info', `${msgText || '已保存'}，正在热重启 8899…`);
      } else if (msgText) {
        setNotice('ok', msgText);
      }
      if (state.open) render();
    } catch (e) {
      setNotice('err', '保存失败: ' + (e.message || e));
    }
  }

  async function handleToggle(action) {
    try {
      const res = await apiPost('/api/translate/local/toggle', { action });
      if (!res.ok) {
        setNotice('err', res.error || '操作失败');
        return;
      }
      setNotice('info', action === 'stop' ? '已停止 8899' : (action === 'restart' ? '正在重启 8899…' : '正在启动 8899…'));
      await refresh({ silent: true, probe: false });
    } catch (e) {
      setNotice('err', '启停失败: ' + (e.message || e));
    }
  }

  async function handlePick(kind) {
    try {
      const res = await apiPost('/api/translate/local/pick', { kind });
      if (res.cancelled || !res.path) return;
      if (kind === 'dir') {
        await applySelect({ local_models_dir: res.path }, `目录已设为 ${res.path}`);
      } else if (kind === 'runtime_exe') {
        await applySelect({ local_runtime_path: res.path }, `内核已设为 ${fileBase(res.path)}`);
      } else if (kind === 'gguf') {
        if (res.gguf && !res.gguf.valid_gguf) {
          setNotice('err', res.gguf.error || '无效 GGUF 文件');
          return;
        }
        await applySelect(
          {
            add_custom_model: res.path,
            activate: true,
            local_provider: 'managed',
            trans_engine: 'local',
          },
          `已导入 ${fileBase(res.path)}`
        );
      }
    } catch (e) {
      setNotice('err', '选择失败: ' + (e.message || e));
    }
  }

  async function handleStartModelDownload(modelId) {
    try {
      setNotice(null, '');
      await apiPost('/api/translate/local/model/download', { model_id: modelId });
      await refresh({ silent: true, probe: false });
    } catch (e) {
      setNotice('err', '下载启动失败: ' + (e.message || e));
    }
  }

  async function handleStartRuntimeInstall(backend) {
    try {
      setNotice(null, '');
      await apiPost('/api/translate/local/runtime/install', { backend });
      await refresh({ silent: true, probe: false });
    } catch (e) {
      setNotice('err', '内核安装失败: ' + (e.message || e));
    }
  }

  async function handleCancelDownload(taskId, discard) {
    try {
      const res = await apiPost('/api/translate/local/download/cancel', { task_id: taskId, discard: Boolean(discard) });
      if (res.status) {
        state.status = res.status;
        syncPolling(res.status);
      }
      if (discard) setNotice('info', '已取消并清理临时文件');
      if (state.open) render();
    } catch (e) {
      setNotice('err', '取消失败: ' + (e.message || e));
    }
  }

  async function handleDeleteModel(path) {
    if (state.confirmDeletePath !== path) {
      state.confirmDeletePath = path;
      clearTimeout(state.confirmTimer);
      state.confirmTimer = setTimeout(() => {
        if (state.confirmDeletePath === path) {
          state.confirmDeletePath = '';
          if (state.open) render();
        }
      }, 3000);
      render();
      return;
    }
    state.confirmDeletePath = '';
    clearTimeout(state.confirmTimer);
    try {
      const res = await apiPost('/api/translate/local/model/delete', { path });
      if (res.status) {
        state.status = res.status;
        emitUpdate();
      }
      setNotice('ok', `已删除 ${fileBase(path)}`);
      render();
    } catch (e) {
      setNotice('err', e.message || '删除失败');
    }
  }

  function renderHeader(st) {
    const prov = st.provider || 'managed';
    const bs = st.backend_state || 'stopped';
    let dotCls = 'offline';
    let stTxt = '未启动';
    let stCls = '';
    if (st.running) {
      dotCls = 'online';
      stTxt = prov === 'managed' ? `运行中 :${st.port || 8899}` : '已连接';
      stCls = 'ok';
    } else if (prov === 'managed' && bs === 'starting') {
      dotCls = 'lm-status-dot-starting';
      stTxt = '加载中';
      stCls = 'warn';
    } else if (prov !== 'managed') {
      stTxt = '未连接';
    }

    const hw = st.hardware || {};
    const hwText = hw.short_gpu
      ? `${hw.short_gpu}${hw.vram_gb ? ` · ${hw.vram_gb}G` : ''}`
      : (hw.ram_gb ? `内存 ${hw.ram_gb}G` : '');

    let ctrlBtns = '';
    if (prov === 'managed') {
      if (st.running) {
        ctrlBtns = `
          <button type="button" class="lm-btn-xs" id="lmBtnRestart">重启</button>
          <button type="button" class="lm-btn-xs" id="lmBtnStop">停止</button>
        `;
      } else {
        ctrlBtns = `<button type="button" class="lm-btn-xs primary" id="lmBtnStart" ${bs === 'starting' ? 'disabled' : ''}>启动 8899</button>`;
      }
    }

    const rtTask = activeRuntimeTask(st);
    const rt = st.runtime || {};
    const hasCustomRt = Boolean((st.config || {}).local_runtime_path);
    let rtRowHtml = '';

    if (rtTask) {
      rtRowHtml = `
        <div class="lm-rt-row">
          <div class="lm-prog-wrap">
            <span class="lm-rt-lbl">${escapeHtml(rtTask.name)}</span>
            <div class="lm-prog-col">
              <div class="lm-prog-track">
                <div class="lm-prog-fill" data-lm-prog-fill="${escapeHtml(rtTask.task_id)}" style="width:${rtTask.percent || 0}%"></div>
              </div>
            </div>
            <span class="lm-prog-meta" data-lm-prog-txt="${escapeHtml(rtTask.task_id)}">${escapeHtml(formatTaskMeta(rtTask))}</span>
            <button type="button" class="lm-btn-xs" data-lm-cancel="${escapeHtml(rtTask.task_id)}">取消</button>
          </div>
        </div>
      `;
    } else {
      const rtDesc = rt.found
        ? `${rt.version_hint || 'llama-server'} · ${SOURCE_LABELS[rt.source] || rt.source}`
        : '未安装 llama-server';
      const recBk = hw.recommended_backend || 'vulkan';
      let rtActions = '';
      if (!rt.found) {
        rtActions = `
          <button type="button" class="lm-btn-xs ${recBk === 'vulkan' ? 'primary' : ''}" data-lm-rt="vulkan">装 Vulkan (30MB)</button>
          <button type="button" class="lm-btn-xs" data-lm-rt="cuda">CUDA</button>
          <button type="button" class="lm-btn-xs ${recBk === 'cpu' ? 'primary' : ''}" data-lm-rt="cpu">CPU</button>
          <button type="button" class="lm-btn-xs" id="lmBtnPickRuntime">指定 exe</button>
        `;
      } else {
        rtActions = `
          <select id="lmRtInstallSel" class="lm-mini-sel" aria-label="选择内核后端">
            <option value="vulkan" ${recBk === 'vulkan' ? 'selected' : ''}>Vulkan (30MB)</option>
            <option value="cuda">CUDA (778MB)</option>
            <option value="cpu" ${recBk === 'cpu' ? 'selected' : ''}>CPU (27MB)</option>
          </select>
          <button type="button" class="lm-btn-xs" id="lmBtnInstallRtSel">更换内核</button>
          <button type="button" class="lm-btn-xs" id="lmBtnPickRuntime">指定 exe</button>
          ${hasCustomRt ? '<button type="button" class="lm-btn-xs" id="lmBtnClearRuntime">自动</button>' : ''}
        `;
      }
      rtRowHtml = `
        <div class="lm-rt-row">
          <div class="lm-rt-info">
            <span class="lm-rt-lbl">内核</span>
            <span class="lm-rt-val ${rt.found ? '' : 'missing'}" title="${escapeHtml(rt.path || '')}">${escapeHtml(rtDesc)}</span>
          </div>
          <div class="lm-rt-acts">${rtActions}</div>
        </div>
      `;
    }

    return `
      <div class="lm-head-row">
        <div class="lm-head-left">
          <span class="status-dot ${dotCls}"></span>
          <span class="lm-active-name">${escapeHtml(st.active_display || '本地模型')}</span>
          <span class="lm-state-text ${stCls}">${escapeHtml(stTxt)}</span>
          ${hwText ? `<span class="lm-hw-text">· ${escapeHtml(hwText)}</span>` : ''}
        </div>
        <div class="lm-head-acts">
          ${ctrlBtns}
          <button type="button" class="lm-btn-xs" id="lmBtnClose" title="收起面板" aria-label="收起">×</button>
        </div>
      </div>
      ${rtRowHtml}
      <div id="lmNoticeBox" class="lm-notice" role="status" aria-live="polite" hidden></div>
    `;
  }

  function renderMyModelsTab(st) {
    const models = st.local_models || [];
    const cfg = st.config || {};
    const curProf = cfg.local_model_profile || 'auto';
    const profiles = st.profiles || [];
    const runningBusy = st.provider === 'managed' && st.running;

    const listHtml = models.length
      ? `<div class="lm-model-list">${models.map((m) => {
          const active = isModelActive(m, st);
          const gguf = m.gguf || {};
          const parts = [`${m.size_gb} GB`];
          if (gguf.file_type) parts.push(gguf.file_type);
          if (gguf.architecture) parts.push(gguf.architecture);
          parts.push(SOURCE_LABELS[m.source] || m.source);
          if (gguf.valid_gguf === false) parts.push('头异常');

          const isConfirming = state.confirmDeletePath === m.path;
          let extraAct = '';
          if (m.source === 'managed' && !(active && runningBusy)) {
            extraAct = `<button type="button" class="lm-btn-xs danger lm-btn-del-model" data-path="${escapeHtml(m.path)}">${isConfirming ? '确认删' : '删除'}</button>`;
          } else if (m.source === 'custom') {
            extraAct = `<button type="button" class="lm-btn-xs lm-btn-remove-model" data-path="${escapeHtml(m.path)}">移除</button>`;
          }

          return `
            <div class="lm-model-row ${active ? 'active' : ''}">
              <div class="lm-row-main">
                <span class="status-dot ${active ? 'online' : ''}" style="${active ? '' : 'opacity:.35'}"></span>
                <span class="lm-row-name" title="${escapeHtml(m.path)}">${escapeHtml(m.name)}</span>
                <span class="lm-row-meta">${escapeHtml(parts.join(' · '))}</span>
              </div>
              <div class="lm-row-acts">
                ${active
                  ? '<span class="lm-using-txt">使用中</span>'
                  : `<button type="button" class="lm-btn-xs lm-btn-use-model" data-path="${escapeHtml(m.path)}">切换</button>`}
                ${extraAct}
              </div>
            </div>
          `;
        }).join('')}</div>`
      : '<div class="lm-empty">暂无本地模型，可点右上角「导入」或切到「推荐下载」</div>';

    const profOpts = profiles.map((p) => (
      `<option value="${escapeHtml(p.id)}" ${p.id === curProf ? 'selected' : ''}>${escapeHtml(p.label)}</option>`
    )).join('');
    const profSummary = PROFILE_LABELS[curProf] || curProf;

    return `
      <div class="lm-tabpanel-inner">
        <div class="lm-dir-line">
          <span>目录:</span>
          <span class="lm-dir-path" title="${escapeHtml(st.models_dir || '')}">${escapeHtml(st.models_dir || '')}</span>
        </div>
        ${listHtml}
        <details class="lm-adv" id="lmAdvDetails" ${state.advOpen ? 'open' : ''}>
          <summary class="lm-adv-summary">
            <i class="ph ph-sliders"></i>
            <span>启动参数 · ${escapeHtml(profSummary)} · ngl ${escapeHtml(String(cfg.ngl ?? 99))} · ctx ${escapeHtml(String(cfg.ctx ?? 4096))} · 线程 ${escapeHtml(String(cfg.threads ?? 6))}</span>
          </summary>
          <form class="lm-params-form" id="lmParamsForm">
            <div class="lm-field">
              <label for="lmProfileSel">模板</label>
              <select id="lmProfileSel" name="local_model_profile" class="ctl">${profOpts}</select>
            </div>
            <div class="lm-field">
              <label for="lmNglInput">GPU 层 (-ngl)</label>
              <input id="lmNglInput" name="ngl" type="text" inputmode="numeric" class="hud-input" value="${escapeHtml(String(cfg.ngl ?? 99))}">
            </div>
            <div class="lm-field">
              <label for="lmCtxInput">上下文 (-c)</label>
              <input id="lmCtxInput" name="ctx" type="text" inputmode="numeric" class="hud-input" value="${escapeHtml(String(cfg.ctx ?? 4096))}">
            </div>
            <div class="lm-field">
              <label for="lmThreadsInput">线程 (-t)</label>
              <input id="lmThreadsInput" name="threads" type="text" inputmode="numeric" class="hud-input" value="${escapeHtml(String(cfg.threads ?? 6))}">
            </div>
            <div class="lm-field">
              <button type="submit" class="lm-btn-xs primary" id="lmBtnSaveParams" style="height:30px;padding:0 12px;">保存</button>
            </div>
          </form>
        </details>
      </div>
    `;
  }

  function renderRecommendedTab(st) {
    const recs = st.recommended || [];
    const runningBusy = st.provider === 'managed' && st.running;

    const cards = recs.map((r) => {
      const dl = r.download_task;
      const isDlActive = dl && ['queued', 'downloading', 'verifying'].includes(dl.state);
      const isCur = st.provider === 'managed' && r.installed && (
        normPath(r.installed_path) === normPath(st.active_model)
        || (r.installed_filename && String(r.installed_filename).toLowerCase() === String(st.active_model || '').toLowerCase())
      );
      const fitText = FIT_LABELS[r.fit] || '';
      const specText = `${r.size_gb} GB · ${r.vram_gb}G 显存 · ${r.spec || r.langs}`;

      let footHtml = '';
      if (isDlActive) {
        footHtml = `
          <div class="lm-prog-wrap">
            <div class="lm-prog-col">
              <div class="lm-prog-track">
                <div class="lm-prog-fill" data-lm-prog-fill="${escapeHtml(dl.task_id)}" style="width:${dl.percent || 0}%"></div>
              </div>
              <div class="lm-prog-meta" data-lm-prog-txt="${escapeHtml(dl.task_id)}">${escapeHtml(formatTaskMeta(dl))}</div>
            </div>
            <button type="button" class="lm-btn-xs" data-lm-cancel="${escapeHtml(dl.task_id)}">取消</button>
          </div>
        `;
      } else if (dl && dl.state === 'error') {
        footHtml = `
          <span class="lm-prog-meta" style="color:var(--err);max-width:58%;" title="${escapeHtml(dl.error)}">${escapeHtml(dl.error || '下载失败')}</span>
          <div class="lm-row-acts">
            <button type="button" class="lm-btn-xs primary lm-btn-dl" data-model-id="${escapeHtml(r.id)}">重试</button>
            <button type="button" class="lm-btn-xs" data-lm-discard="${escapeHtml(dl.task_id)}">清除</button>
          </div>
        `;
      } else if (r.installed) {
        const isConfirming = state.confirmDeletePath === r.installed_path;
        const delBtn = (r.installed_source === 'managed' && !(isCur && runningBusy))
          ? `<button type="button" class="lm-btn-xs danger lm-btn-del-model" data-path="${escapeHtml(r.installed_path)}">${isConfirming ? '确认删' : '删除'}</button>`
          : '';
        footHtml = `
          <div class="lm-row-acts">
            ${isCur
              ? '<span class="lm-using-txt">使用中</span>'
              : `<button type="button" class="lm-btn-xs primary lm-btn-use-model" data-path="${escapeHtml(r.installed_path)}">启用</button>`}
            ${delBtn}
          </div>
          <div class="lm-rec-links">
            <a href="${escapeHtml(r.modelscope_url)}" target="_blank" rel="noopener noreferrer">ModelScope</a>
            <a href="${escapeHtml(r.huggingface_url)}" target="_blank" rel="noopener noreferrer">HF</a>
          </div>
        `;
      } else if (r.partial_bytes > 0) {
        const taskId = `model:${r.id}`;
        footHtml = `
          <div class="lm-row-acts">
            <button type="button" class="lm-btn-xs primary lm-btn-dl" data-model-id="${escapeHtml(r.id)}">续传 ${escapeHtml(String(r.partial_percent))}%</button>
            <button type="button" class="lm-btn-xs" data-lm-discard="${escapeHtml(taskId)}">清除</button>
          </div>
          <div class="lm-rec-links">
            <a href="${escapeHtml(r.modelscope_url)}" target="_blank" rel="noopener noreferrer">ModelScope</a>
            <a href="${escapeHtml(r.huggingface_url)}" target="_blank" rel="noopener noreferrer">HF</a>
          </div>
        `;
      } else {
        footHtml = `
          <button type="button" class="lm-btn-xs primary lm-btn-dl" data-model-id="${escapeHtml(r.id)}">下载</button>
          <div class="lm-rec-links">
            <a href="${escapeHtml(r.modelscope_url)}" target="_blank" rel="noopener noreferrer">ModelScope</a>
            <a href="${escapeHtml(r.huggingface_url)}" target="_blank" rel="noopener noreferrer">HF</a>
          </div>
        `;
      }

      return `
        <article class="lm-rec-card ${isCur ? 'active' : ''}">
          <div class="lm-rec-top">
            <span class="lm-rec-title">${escapeHtml(r.name)} · ${escapeHtml(r.quant || 'Q4_K_M')}</span>
            <span class="lm-fit-lbl ${escapeHtml(r.fit || '')}">${escapeHtml(fitText)}</span>
          </div>
          <div class="lm-rec-spec">${escapeHtml(specText)}</div>
          <div class="lm-rec-foot">${footHtml}</div>
        </article>
      `;
    }).join('');

    return `<div class="lm-tabpanel-inner"><div class="lm-rec-grid">${cards}</div></div>`;
  }

  function renderExternalTab(st) {
    const ext = st.external || {};
    const ol = ext.ollama || {};
    const lms = ext.lmstudio || {};
    const cfg = st.config || {};
    const prov = st.provider || 'managed';

    const renderCard = (kind, title, svc, urlKey, modelKey, defaultUrl) => {
      const urlVal = cfg[urlKey] || svc.url || defaultUrl;
      const curModel = cfg[modelKey] || '';
      const isProvActive = prov === kind;
      const models = svc.models || [];
      const chips = models.length
        ? models.map((m) => {
            const active = isProvActive && m.name === curModel;
            return `<button type="button" class="lm-ext-chip ${active ? 'active' : ''}" data-ext-kind="${kind}" data-ext-model="${escapeHtml(m.name)}">${escapeHtml(m.name)}</button>`;
          }).join('')
        : `<span style="font-size:11.5px;color:var(--tx3);">${svc.available ? '无可用模型' : '未运行'}</span>`;

      return `
        <div class="lm-ext-card">
          <div class="lm-ext-head">
            <span class="lm-ext-title">
              <span class="status-dot ${svc.available ? 'online' : 'offline'}"></span>
              ${escapeHtml(title)}
            </span>
            <span style="font-size:11.5px;color:${isProvActive ? 'var(--acc-tx)' : 'var(--tx3)'};">${isProvActive ? '使用中' : (svc.available ? '在线' : '未连接')}</span>
          </div>
          <div class="lm-url-row">
            <label for="lmExtUrl_${kind}" class="lm-visually-hidden">${escapeHtml(title)} 地址</label>
            <input id="lmExtUrl_${kind}" type="text" class="hud-input" value="${escapeHtml(urlVal)}" autocorrect="off" autocapitalize="none" spellcheck="false">
            <button type="button" class="lm-btn-xs lm-btn-save-ext-url" data-ext-kind="${kind}">应用</button>
          </div>
          <div class="lm-ext-models">${chips}</div>
        </div>
      `;
    };

    return `
      <div class="lm-tabpanel-inner">
        <div class="lm-ext-grid">
          ${renderCard('ollama', 'Ollama', ol, 'local_ollama_url', 'local_ollama_model', 'http://127.0.0.1:11434')}
          ${renderCard('lmstudio', 'LM Studio', lms, 'local_lmstudio_url', 'local_lmstudio_model', 'http://127.0.0.1:1234')}
        </div>
      </div>
    `;
  }

  function render() {
    const panel = document.getElementById('localModelPanel');
    if (!panel) return;
    if (!state.status) {
      panel.innerHTML = '<div class="lm-empty">读取本地状态…</div>';
      return;
    }

    const st = state.status;
    const tabs = [
      { id: 'my', label: `我的模型 (${(st.local_models || []).length})` },
      { id: 'rec', label: `推荐下载 (${(st.recommended || []).length})` },
      { id: 'ext', label: '外部服务' },
    ];

    const tabBtns = tabs.map((t) => {
      const sel = state.activeTab === t.id;
      return `<button type="button" class="lm-tab" role="tab" id="lmTab_${t.id}" data-lm-tab="${t.id}" aria-selected="${sel ? 'true' : 'false'}" tabindex="${sel ? '0' : '-1'}">${escapeHtml(t.label)}</button>`;
    }).join('');

    let tabActs = '';
    if (state.activeTab === 'my') {
      tabActs = `
        <button type="button" class="lm-btn-xs" id="lmBtnPickDir">目录</button>
        <button type="button" class="lm-btn-xs" id="lmBtnImportGguf">导入</button>
        <button type="button" class="lm-btn-xs" id="lmBtnRefreshMy">刷新</button>
      `;
    } else if (state.activeTab === 'ext') {
      tabActs = '<button type="button" class="lm-btn-xs" id="lmBtnProbeExt">重新探测</button>';
    }

    panel.innerHTML = `
      <div class="lm-panel">
        ${renderHeader(st)}
        <div class="lm-tab-bar">
          <div class="lm-tablist" role="tablist" aria-label="本地模型管理标签页">
            ${tabBtns}
          </div>
          <div class="lm-tab-acts">${tabActs}</div>
        </div>
        <div role="tabpanel" aria-labelledby="lmTab_my" ${state.activeTab === 'my' ? '' : 'hidden'}>
          ${state.activeTab === 'my' ? renderMyModelsTab(st) : ''}
        </div>
        <div role="tabpanel" aria-labelledby="lmTab_rec" ${state.activeTab === 'rec' ? '' : 'hidden'}>
          ${state.activeTab === 'rec' ? renderRecommendedTab(st) : ''}
        </div>
        <div role="tabpanel" aria-labelledby="lmTab_ext" ${state.activeTab === 'ext' ? '' : 'hidden'}>
          ${state.activeTab === 'ext' ? renderExternalTab(st) : ''}
        </div>
      </div>
    `;

    renderNotice();
    bindPanelEvents(panel);
  }

  function bindPanelEvents(panel) {
    const tabBtns = Array.from(panel.querySelectorAll('.lm-tab'));
    tabBtns.forEach((btn, idx) => {
      btn.addEventListener('click', () => {
        state.activeTab = btn.getAttribute('data-lm-tab') || 'my';
        render();
      });
      btn.addEventListener('keydown', (e) => {
        let nextIdx = -1;
        if (e.key === 'ArrowRight') nextIdx = (idx + 1) % tabBtns.length;
        else if (e.key === 'ArrowLeft') nextIdx = (idx - 1 + tabBtns.length) % tabBtns.length;
        else if (e.key === 'Home') nextIdx = 0;
        else if (e.key === 'End') nextIdx = tabBtns.length - 1;
        if (nextIdx >= 0) {
          e.preventDefault();
          const target = tabBtns[nextIdx];
          state.activeTab = target.getAttribute('data-lm-tab') || 'my';
          render();
          panel.querySelector(`#lmTab_${state.activeTab}`)?.focus();
        }
      });
    });

    panel.querySelector('#lmBtnClose')?.addEventListener('click', () => togglePanel(false));
    panel.querySelector('#lmBtnStart')?.addEventListener('click', () => handleToggle('start'));
    panel.querySelector('#lmBtnStop')?.addEventListener('click', () => handleToggle('stop'));
    panel.querySelector('#lmBtnRestart')?.addEventListener('click', () => handleToggle('restart'));
    panel.querySelector('#lmBtnPickRuntime')?.addEventListener('click', () => handlePick('runtime_exe'));
    panel.querySelector('#lmBtnClearRuntime')?.addEventListener('click', () => {
      applySelect({ local_runtime_path: '' }, '已切回自动探测内核');
    });

    panel.querySelectorAll('[data-lm-rt]').forEach((btn) => {
      btn.addEventListener('click', () => handleStartRuntimeInstall(btn.getAttribute('data-lm-rt')));
    });
    panel.querySelector('#lmBtnInstallRtSel')?.addEventListener('click', () => {
      const bk = panel.querySelector('#lmRtInstallSel')?.value || 'vulkan';
      handleStartRuntimeInstall(bk);
    });

    panel.querySelector('#lmBtnPickDir')?.addEventListener('click', () => handlePick('dir'));
    panel.querySelector('#lmBtnImportGguf')?.addEventListener('click', () => handlePick('gguf'));
    panel.querySelector('#lmBtnRefreshMy')?.addEventListener('click', async () => {
      await refresh({ probe: false });
      setNotice('ok', '已刷新');
    });

    panel.querySelectorAll('.lm-btn-use-model').forEach((btn) => {
      btn.addEventListener('click', () => {
        const p = btn.getAttribute('data-path') || '';
        if (!p) return;
        applySelect(
          { local_provider: 'managed', local_model: p, trans_engine: 'local' },
          `已切换到 ${fileBase(p)}`
        );
      });
    });

    panel.querySelectorAll('.lm-btn-del-model').forEach((btn) => {
      btn.addEventListener('click', () => {
        const p = btn.getAttribute('data-path') || '';
        if (p) handleDeleteModel(p);
      });
    });

    panel.querySelectorAll('.lm-btn-remove-model').forEach((btn) => {
      btn.addEventListener('click', () => {
        const p = btn.getAttribute('data-path') || '';
        if (p) applySelect({ remove_custom_model: p }, `已移除 ${fileBase(p)}`);
      });
    });

    panel.querySelectorAll('.lm-btn-dl').forEach((btn) => {
      btn.addEventListener('click', () => {
        const id = btn.getAttribute('data-model-id') || '';
        if (id) handleStartModelDownload(id);
      });
    });

    panel.querySelectorAll('[data-lm-cancel]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const tid = btn.getAttribute('data-lm-cancel') || '';
        if (tid) handleCancelDownload(tid, false);
      });
    });

    panel.querySelectorAll('[data-lm-discard]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const tid = btn.getAttribute('data-lm-discard') || '';
        if (tid) handleCancelDownload(tid, true);
      });
    });

    const adv = panel.querySelector('#lmAdvDetails');
    if (adv) {
      adv.addEventListener('toggle', () => {
        state.advOpen = Boolean(adv.open);
      });
    }

    const form = panel.querySelector('#lmParamsForm');
    if (form) {
      form.addEventListener('submit', async (e) => {
        e.preventDefault();
        const submitBtn = panel.querySelector('#lmBtnSaveParams');
        const prof = panel.querySelector('#lmProfileSel')?.value || 'auto';
        const ngl = parseInt(panel.querySelector('#lmNglInput')?.value || '99', 10);
        const ctx = parseInt(panel.querySelector('#lmCtxInput')?.value || '4096', 10);
        const threads = parseInt(panel.querySelector('#lmThreadsInput')?.value || '6', 10);
        if (Number.isNaN(ngl) || Number.isNaN(ctx) || Number.isNaN(threads)) {
          setNotice('err', '参数必须为整数');
          return;
        }
        if (submitBtn) submitBtn.disabled = true;
        try {
          await applySelect({ local_model_profile: prof, ngl, ctx, threads }, '启动参数已保存');
        } finally {
          if (submitBtn) submitBtn.disabled = false;
        }
      });
    }

    panel.querySelector('#lmBtnProbeExt')?.addEventListener('click', async () => {
      await refresh({ probe: true });
      const ext = state.status?.external || {};
      const okCount = (ext.ollama?.available ? 1 : 0) + (ext.lmstudio?.available ? 1 : 0);
      setNotice(okCount ? 'ok' : 'warn', okCount ? `已发现 ${okCount} 个在线服务` : '未发现运行中的服务');
    });

    panel.querySelectorAll('.lm-btn-save-ext-url').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const kind = btn.getAttribute('data-ext-kind');
        const url = (panel.querySelector(`#lmExtUrl_${kind}`)?.value || '').trim();
        if (!url) return;
        const key = kind === 'ollama' ? 'local_ollama_url' : 'local_lmstudio_url';
        await applySelect({ [key]: url }, '地址已更新');
        await refresh({ probe: true });
      });
    });

    panel.querySelectorAll('.lm-ext-chip').forEach((chip) => {
      chip.addEventListener('click', () => {
        const kind = chip.getAttribute('data-ext-kind');
        const mdl = chip.getAttribute('data-ext-model') || '';
        const url = (panel.querySelector(`#lmExtUrl_${kind}`)?.value || '').trim();
        const payload = { local_provider: kind, trans_engine: 'local' };
        if (kind === 'ollama') {
          payload.local_ollama_model = mdl;
          if (url) payload.local_ollama_url = url;
        } else {
          payload.local_lmstudio_model = mdl;
          if (url) payload.local_lmstudio_url = url;
        }
        applySelect(payload, `已切换至 ${mdl}`);
      });
    });
  }

  function togglePanel(forceOpen) {
    const panel = document.getElementById('localModelPanel');
    const btn = document.getElementById('btnToggleLocalModels');
    if (!panel) return;
    const next = typeof forceOpen === 'boolean' ? forceOpen : panel.hidden;
    state.open = next;
    panel.hidden = !next;
    if (btn) btn.setAttribute('aria-expanded', next ? 'true' : 'false');
    if (next) {
      render();
      refresh({ silent: false, probe: true });
    }
  }

  function getDisplayName() {
    return state.status?.active_display || '';
  }

  function init() {
    if (!init._done) {
      init._done = true;
      document.getElementById('btnToggleLocalModels')?.addEventListener('click', () => togglePanel());
    }
    refresh({ silent: true, probe: false });
  }

  window.LocalModelsUI = {
    init,
    refresh,
    togglePanel,
    getDisplayName,
  };
})();
