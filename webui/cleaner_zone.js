/**
 * 小宇工具箱 · 磁盘清理 (Disk Cleaner) 前端逻辑
 * 从 app.js 拆分出来的独立专区脚本，暴露 window.initCleaner / window.launchNativeSpaceSniffer。
 */
(function () {
  'use strict';

  const escapeHtml = window.escapeHtml || function (s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  };

  let cleanerCands = [];
  let cleanerCandByUid = {};
  let cleanerFilter = { risk: 'all', cat: 'all', drive: 'all' };
  let cleanerSearchText = '';
  let cleanerDrives = [];
  let cleanerSelDrives = new Set();
  let cleanerPollTimer = null;
  let cleanerCleanTimer = null;
  let cleanerInitialized = false;
  let cleanerAiReportText = '';
  let cleanerAiReportPath = '';
  let cleanerProtPaths = [];

  const cleanerH = n => {
    const u = ['B', 'KB', 'MB', 'GB', 'TB'];
    let i = 0;
    while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
    return n.toFixed(1) + ' ' + u[i];
  };

  function initCleaner() {
    try {
      loadCleanerDrives();
    } catch (e) {
      console.error('initCleaner loadCleanerDrives error:', e);
    }
    if (!cleanerInitialized) {
      cleanerInitialized = true;
      const btnScan = document.getElementById('cleanerBtnScan');
      if (btnScan) btnScan.onclick = startCleanerScan;
      const btnEmptyRb = document.getElementById('cleanerBtnEmptyRb');
      if (btnEmptyRb) btnEmptyRb.onclick = emptyCleanerRecycleBin;
      const btnWinapp2 = document.getElementById('cleanerBtnWinapp2');
      if (btnWinapp2) btnWinapp2.onclick = openCleanerWinapp2;
      const btnElevate = document.getElementById('cleanerBtnElevate');
      if (btnElevate) btnElevate.onclick = cleanerElevate;
      const btnProtMgr = document.getElementById('cleanerBtnProtectMgr');
      if (btnProtMgr) btnProtMgr.onclick = toggleCleanerProtectMgr;
      const btnProtClose = document.getElementById('cleanerProtCloseBtn');
      if (btnProtClose) btnProtClose.onclick = () => toggleCleanerProtectMgr(false);
      const btnProtAdd = document.getElementById('cleanerProtAddBtn');
      if (btnProtAdd) btnProtAdd.onclick = () => addCleanerProtectedPath();
      const btnLaunchNative = document.getElementById('cleanerBtnLaunchNative');
      if (btnLaunchNative) btnLaunchNative.onclick = () => launchNativeSpaceSniffer();
      const btnAiReport = document.getElementById('cleanerBtnAiReport');
      if (btnAiReport) btnAiReport.onclick = openCleanerAiReport;
      const btnCloseAi = document.getElementById('cleanerBtnCloseAiModal');
      if (btnCloseAi) btnCloseAi.onclick = closeCleanerAiReport;
      const btnCopyAi = document.getElementById('cleanerBtnCopyAiMd');
      if (btnCopyAi) btnCopyAi.onclick = copyCleanerAiReport;
      const btnDlAi = document.getElementById('cleanerBtnDownloadAiMd');
      if (btnDlAi) btnDlAi.onclick = downloadCleanerAiReport;
      const chkAll = document.getElementById('cleanerChkAll');
      if (chkAll) chkAll.onchange = e => toggleCleanerAll(e.target.checked);
      const btnSelSafe = document.getElementById('cleanerBtnSelSafe');
      if (btnSelSafe) btnSelSafe.onclick = () => quickSelectCleaner('safe');
      const btnSelReview = document.getElementById('cleanerBtnSelReview');
      if (btnSelReview) btnSelReview.onclick = () => quickSelectCleaner('review');
      const btnClearSel = document.getElementById('cleanerBtnClearSel');
      if (btnClearSel) btnClearSel.onclick = clearCleanerSel;
      const btnPreview = document.getElementById('cleanerBtnPreview');
      if (btnPreview) btnPreview.onclick = () => doCleanerClean(true);
      const btnDoClean = document.getElementById('cleanerBtnDoClean');
      if (btnDoClean) btnDoClean.onclick = () => doCleanerClean(false);
    }
    loadCleanerProtectedPaths();
    fetch('/api/cleaner/status').then(r => r.json()).then(s => {
      if (s.has_result) loadCleanerResult();
      else if (s.scanning) {
        const box = document.getElementById('cleanerStatusBox');
        if (box) box.classList.add('show');
        const empty = document.getElementById('cleanerEmpty');
        if (empty) empty.style.display = 'none';
        pollCleanerStatus();
      }
    }).catch(() => {});
  }

  async function loadCleanerDrives(retryCount = 0) {
    const bar = document.getElementById('cleanerDrives');
    if (!bar) return;
    if (!bar.children.length || bar.querySelector('.cleaner-drive-error') || retryCount > 0) {
      bar.innerHTML = `<div class="cleaner-drive-loading"><div class="cleaner-spinner"></div><span>正在读取本机磁盘信息...</span></div>`;
    }
    try {
      const resp = await fetch('/api/cleaner/drives');
      if (!resp.ok) throw new Error('HTTP ' + resp.status);
      const j = await resp.json();
      cleanerDrives = j.drives || [];
      if (!cleanerDrives.length) {
        bar.innerHTML = `<div class="cleaner-drive-error">未检测到可用磁盘，<button type="button" class="btn-ghost sm" onclick="loadCleanerDrives(1)"><i class="ph ph-arrow-counter-clockwise"></i> 刷新</button></div>`;
        return;
      }
      const waBadge = document.getElementById('cleanerWaBadge');
      if (waBadge) {
        waBadge.textContent = j.has_winapp2 ? '社区规则库 (已启用)' : '社区规则库 (可更新)';
      }
      bar.innerHTML = cleanerDrives.map((d, i) => {
        const pct = d.used_pct || 0;
        const cls = pct >= 85 ? 'r' : pct >= 70 ? 'y' : 'g';
        const adv = d.type !== 3 ? '' :
          pct >= 85 ? '🔴 很满' : pct >= 70 ? '🟡 偏满' : '🟢 充裕';
        const isSys = d.drive[0].toUpperCase() === (j.sysdrive || 'C:')[0].toUpperCase();
        return `<div class="cleaner-drive-card" id="cleanerDrvCard${i}" onclick="toggleCleanerDrive(${i})">
          <div class="cleaner-drive-head">
            <span class="cleaner-drive-name">${escapeHtml(d.drive)}</span>
            ${isSys ? '<span class="cleaner-drive-tag">(系统盘)</span>' : ''}
          </div>
          <div class="cleaner-drive-meta">${escapeHtml(d.type_name || '')} · ${escapeHtml(d.label || '本地磁盘')} · 剩 ${cleanerH(d.free)}</div>
          <div class="cleaner-drive-bar"><div class="cleaner-drive-fill ${cls}" style="width:${pct}%"></div></div>
          <div class="cleaner-drive-adv"><span>${pct}% 已用</span><span>${adv}</span></div>
        </div>`;
      }).join('');
      cleanerSelDrives.clear();
      let selectedCount = 0;
      cleanerDrives.forEach((d, i) => {
        if (d.type === 3 && d.used_pct >= 70) {
          toggleCleanerDrive(i, true);
          selectedCount++;
        }
      });
      if (selectedCount === 0 && cleanerDrives.length > 0) {
        const sysIdx = cleanerDrives.findIndex(d => d.drive[0].toUpperCase() === (j.sysdrive || 'C:')[0].toUpperCase());
        toggleCleanerDrive(sysIdx >= 0 ? sysIdx : 0, true);
      }
    } catch (e) {
      console.error('loadCleanerDrives failed:', e);
      if (retryCount < 2) {
        setTimeout(() => loadCleanerDrives(retryCount + 1), 600);
      } else {
        bar.innerHTML = `<div class="cleaner-drive-error">读取磁盘失败 (${escapeHtml(e.message || String(e))})，<button type="button" class="btn-ghost sm" onclick="loadCleanerDrives(1)"><i class="ph ph-arrow-counter-clockwise"></i> 点击重试</button></div>`;
      }
    }
  }
  window.loadCleanerDrives = loadCleanerDrives;

  function toggleCleanerDrive(i, force) {
    const d = cleanerDrives[i];
    if (!d) return;
    const el = document.getElementById('cleanerDrvCard' + i);
    const on = force !== undefined ? force : !cleanerSelDrives.has(d.drive);
    if (on) {
      cleanerSelDrives.add(d.drive);
      if (el) el.classList.add('selected');
    } else {
      cleanerSelDrives.delete(d.drive);
      if (el) el.classList.remove('selected');
    }
  }
  window.toggleCleanerDrive = toggleCleanerDrive;

  function startCleanerScan() {
    const roots = [...cleanerSelDrives];
    const extra = (document.getElementById('cleanerExtraRoot')?.value || '').trim();
    const deep = document.getElementById('cleanerChkDeep')?.checked || false;
    if (extra) roots.push(extra);
    if (!roots.length) {
      alert('请先选择要扫描的磁盘或输入自定义目录');
      return;
    }
    const btnScan = document.getElementById('cleanerBtnScan');
    if (btnScan) btnScan.disabled = true;
    const elEmpty = document.getElementById('cleanerEmpty');
    const elMain = document.getElementById('cleanerMain');
    const elCards = document.getElementById('cleanerCards');
    const elDSumm = document.getElementById('cleanerDriveSumm');
    const elReport = document.getElementById('cleanerReport');
    if (elEmpty) elEmpty.style.display = 'none';
    if (elMain) elMain.style.display = 'none';
    if (elCards) elCards.style.display = 'none';
    if (elDSumm) elDSumm.classList.remove('show');
    if (elReport) elReport.classList.remove('show');
    const box = document.getElementById('cleanerStatusBox');
    if (box) box.classList.add('show');
    const txt = document.getElementById('cleanerStatusText');
    if (txt) txt.textContent = `开始${deep ? '全盘深扫' : '靶向快扫'} ${roots.join(', ')} ...`;

    fetch('/api/cleaner/scan', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ roots, deep })
    }).then(r => r.json()).then(j => {
      if (j.error) {
        if (txt) txt.textContent = '扫描启动错误: ' + j.error;
        if (box) box.classList.remove('show');
        if (btnScan) btnScan.disabled = false;
        return;
      }
      pollCleanerStatus();
    }).catch(e => {
      if (txt) txt.textContent = '请求失败: ' + e;
      if (btnScan) btnScan.disabled = false;
    });
  }

  function pollCleanerStatus() {
    clearTimeout(cleanerPollTimer);
    cleanerPollTimer = setTimeout(async () => {
      try {
        const resp = await fetch('/api/cleaner/status');
        if (!resp.ok) return;
        const s = await resp.json();
        const btnScan = document.getElementById('cleanerBtnScan');
        const box = document.getElementById('cleanerStatusBox');
        const txt = document.getElementById('cleanerStatusText');
        if (s.error) {
          if (txt) txt.textContent = '扫描出错: ' + s.error.split('\n')[0];
          if (btnScan) btnScan.disabled = false;
          return;
        }
        if (s.scanning) {
          if (txt) txt.textContent = s.scan_progress || '扫描中...';
          pollCleanerStatus();
        } else {
          if (box) box.classList.remove('show');
          if (btnScan) btnScan.disabled = false;
          await loadCleanerResult();
          if (window._autoOpenAiReportAfterScan) {
            window._autoOpenAiReportAfterScan = false;
            openCleanerAiReport();
          }
        }
      } catch (e) {
        pollCleanerStatus();
      }
    }, 600);
  }

  async function loadCleanerResult() {
    try {
      const resp = await fetch('/api/cleaner/result');
      if (!resp.ok) return;
      const j = await resp.json();
      if (j.error) {
        const empty = document.getElementById('cleanerEmpty');
        if (empty) { empty.textContent = j.error; empty.style.display = 'block'; }
        return;
      }
      cleanerCands = j.candidates || [];
      cleanerCandByUid = {};
      cleanerCands.forEach((c, i) => { c.uid = i; cleanerCandByUid[i] = c; });

      const cTotal = document.getElementById('cleanerTotalSize');
      const cCand = document.getElementById('cleanerCandCount');
      const cNFiles = document.getElementById('cleanerNFiles');
      if (cTotal) cTotal.textContent = j.total_size_h || '-';
      if (cCand) cCand.textContent = `${(j.summary && j.summary.count) || 0} 项 / ${(j.summary && j.summary.total_size_h) || '-'}`;
      if (cNFiles) cNFiles.textContent = `${(j.nfiles || 0).toLocaleString()} 个 / ${j.elapsed}s`;

      const perm = j.perm || {};
      const hint = document.getElementById('cleanerPermHint');
      const hintText = document.getElementById('cleanerPermText');
      if (!perm.is_admin && perm.locked_count > 0) {
        if (hintText) hintText.textContent = `以管理员身份运行可多清理 ${perm.locked_count} 项系统垃圾（${perm.locked_size_h}）：Windows 临时文件、更新缓存、错误报告等需要管理员权限。`;
        if (hint) hint.style.display = 'flex';
      } else {
        if (hint) hint.style.display = 'none';
      }

      const elCards = document.getElementById('cleanerCards');
      const elMain = document.getElementById('cleanerMain');
      const elEmpty = document.getElementById('cleanerEmpty');
      if (elCards) elCards.style.display = 'grid';
      if (elMain) elMain.style.display = 'block';
      if (elEmpty) elEmpty.style.display = 'none';

      const dsumm = document.getElementById('cleanerDriveSumm');
      const dsummBody = document.getElementById('cleanerDriveSummBody');
      if (dsumm && dsummBody) {
        if ((j.drives || []).length > 0) {
          dsummBody.innerHTML = j.drives.map(m =>
            `<div class="cleaner-drivesumm-row">
              <span class="dv">${escapeHtml(m.drive)} 盘</span>
              <span class="dt">占用 ${escapeHtml(m.total_h)} · 耗时 ${m.elapsed}s · ${m.nfiles.toLocaleString()} 个文件</span>
              <span class="dc">可清理 ${m.cand_count} 项 (${escapeHtml(m.cand_size_h)})</span>
            </div>`).join('');
          dsumm.classList.add('show');
        } else {
          dsumm.classList.remove('show');
        }
      }

      buildCleanerFilters();
      renderCleanerTable();

      const topDirsBox = document.getElementById('cleanerTopdirsBox');
      const topDirs = document.getElementById('cleanerTopdirs');
      if (topDirsBox && topDirs) {
        if (j.top_dirs && j.top_dirs.length) {
          topDirsBox.style.display = 'block';
          topDirs.innerHTML = j.top_dirs.map(([s, p]) =>
            `<div class="cleaner-topdirs-item"><span class="p" title="${escapeHtml(p)}">${escapeHtml(p)}</span><span>${escapeHtml(s)}</span></div>`).join('');
        } else {
          topDirsBox.style.display = 'none';
        }
      }

      updateCleanerSel();
    } catch (e) {
      console.error('loadCleanerResult failed:', e);
    }
  }

  function getCleanerCandDrive(c) {
    return (c.path || '')[0].toUpperCase();
  }

  function buildCleanerFilters() {
    const wrap = document.getElementById('cleanerFilters');
    if (!wrap) return;
    let html = `<div class="cleaner-filter-search">
      <i class="ph ph-magnifying-glass"></i>
      <input type="text" id="cleanerSearchInput" value="${escapeHtml(cleanerSearchText)}" placeholder="智能搜索应用、缓存性质、项目或路径（如 Gradle、Chrome、LunarCore、着色器）..." oninput="onCleanerSearch(this.value)">
    </div><div class="cleaner-chips-row">`;

    const risks = [['all', '全部风险'], ['safe', '✅ 安全'], ['review', '⚠️ 建议确认'], ['caution', '🛑 谨慎']];
    html += risks.map(([k, n]) =>
      `<span class="cleaner-chip ${cleanerFilter.risk === k ? 'on' : ''}" onclick="setCleanerFilter('risk','${k}')">${n}</span>`).join('');

    const drvs = [...new Set(cleanerCands.map(getCleanerCandDrive))].sort();
    if (drvs.length > 1) {
      html += '<span class="cleaner-filter-sep">|</span>';
      html += `<span class="cleaner-chip ${cleanerFilter.drive === 'all' ? 'on' : ''}" onclick="setCleanerFilter('drive','all')">全部盘</span>`;
      html += drvs.map(d => {
        const n = cleanerCands.filter(c => getCleanerCandDrive(c) === d).length;
        return `<span class="cleaner-chip ${cleanerFilter.drive === d ? 'on' : ''}" onclick="setCleanerFilter('drive','${d}')">${d} 盘 (${n})</span>`;
      }).join('');
    }

    const byCat = {};
    cleanerCands.forEach(c => {
      byCat[c.category_name] = (byCat[c.category_name] || 0) + 1;
    });
    const cats = Object.keys(byCat);
    if (cats.length > 1) {
      html += '<span class="cleaner-filter-sep">|</span>';
      html += `<span class="cleaner-chip ${cleanerFilter.cat === 'all' ? 'on' : ''}" onclick="setCleanerFilter('cat','all')">全部类别</span>`;
      html += cats.map(c =>
        `<span class="cleaner-chip ${cleanerFilter.cat === c ? 'on' : ''}" onclick="setCleanerFilter('cat','${c}')">${escapeHtml(c)} (${byCat[c]})</span>`).join('');
    }
    html += '</div>';
    wrap.innerHTML = html;
  }

  function onCleanerSearch(val) {
    cleanerSearchText = (val || '').trim();
    renderCleanerTable();
  }
  window.onCleanerSearch = onCleanerSearch;

  function setCleanerFilter(k, v) {
    cleanerFilter[k] = v;
    buildCleanerFilters();
    renderCleanerTable();
  }
  window.setCleanerFilter = setCleanerFilter;

  function filterCleanerCand(c) {
    const q = cleanerSearchText ? cleanerSearchText.toLowerCase() : '';
    const matchQ = !q || (
      (c.title || '').toLowerCase().indexOf(q) > -1 ||
      (c.path || '').toLowerCase().indexOf(q) > -1 ||
      (c.owner_app || '').toLowerCase().indexOf(q) > -1 ||
      (c.cache_type || '').toLowerCase().indexOf(q) > -1 ||
      (c.purpose || '').toLowerCase().indexOf(q) > -1 ||
      (c.insight || '').toLowerCase().indexOf(q) > -1
    );
    return matchQ &&
           (cleanerFilter.risk === 'all' || c.risk === cleanerFilter.risk) &&
           (cleanerFilter.cat === 'all' || c.category_name === cleanerFilter.cat) &&
           (cleanerFilter.drive === 'all' || getCleanerCandDrive(c) === cleanerFilter.drive);
  }

  function renderCleanerTable() {
    const tbody = document.getElementById('cleanerTbody');
    if (!tbody) return;
    const rows = cleanerCands.filter(filterCleanerCand);
    tbody.innerHTML = rows.map(c => `
      <tr class="row-${c.risk}">
        <td><input type="checkbox" class="cleaner-chk" ${c.selected ? 'checked' : ''} onchange="toggleCleanerOne(${c.uid}, this.checked)"></td>
        <td><span class="cleaner-badge ${c.risk}">${escapeHtml(c.risk_name)}</span></td>
        <td class="cleaner-size">${escapeHtml(c.size_h)}</td>
        <td>
          <div class="cleaner-title">
            <span class="cleaner-drvtag">${getCleanerCandDrive(c)}</span>
            <span style="font-weight:600">${escapeHtml(c.title)}</span>
            ${c.owner_app ? `<span class="cleaner-tag cleaner-tag-app" title="所属应用"><i class="ph ph-cube"></i> ${escapeHtml(c.owner_app)}</span>` : ''}
            ${c.cache_type ? `<span class="cleaner-tag cleaner-tag-type" title="缓存性质"><i class="ph ph-tag"></i> ${escapeHtml(c.cache_type)}</span>` : ''}
            ${c.is_ai_workspace ? `<span class="cleaner-tag cleaner-tag-ai" title="检测到 AI 工作区标记"><i class="ph ph-robot"></i> AI工作区</span>` : ''}
            ${c.git_dirty ? `<span class="cleaner-tag cleaner-tag-dirty" title="Git 仓库存在未提交修改"><i class="ph ph-git-branch"></i> 未提交</span>` : ''}
            ${c.is_group ? ` <span class="cleaner-tag-group">×${c.group_count} 项</span>` : ''}
            <span class="cleaner-type-icon">${c.is_dir ? '📁' : '📄'}</span>
            <button type="button" class="cleaner-btn-protect" onclick="protectCleanerCand(${c.uid})" title="加入永久保护区（后续扫描与清理均跳过）"><i class="ph ph-shield-plus"></i> 保护</button>
          </div>

          <div class="cleaner-path">${escapeHtml(c.path)}</div>

          ${(c.project_warning || c.is_project) ? `
          <div class="cleaner-proj-warn">
            <i class="ph ph-shield-warning"></i>
            <span>${escapeHtml(c.project_warning || `属于本地开发工程【${c.project_name || '代码工程'}】，代码受写保护；若清理需重建依赖`)}</span>
          </div>` : ''}

          ${c.insight ? `
          <div class="cleaner-insight">
            <i class="ph ph-lightbulb"></i>
            <span>${escapeHtml(c.insight)}</span>
          </div>` : ''}

          <div class="cleaner-smart-meta">
            <div class="cleaner-meta-row">
              <span class="cleaner-meta-lbl lbl-purpose">用途</span>
              <span class="cleaner-meta-val">${escapeHtml(c.purpose || c.description || (c.category_name ? `${c.category_name}相关缓存与临时文件` : '软件运行临时缓存'))}</span>
            </div>
            <div class="cleaner-meta-row">
              <span class="cleaner-meta-lbl lbl-impact">影响</span>
              <span class="cleaner-meta-val">${escapeHtml(c.recreate_cost || (c.risk === 'safe' ? '完全无损。临时交换或安装缓存，删除后系统或应用在需要时会自动重新创建。' : (c.risk === 'review' ? '不影响代码源文件。下次运行或调试时需重新下载/加载对应资源。' : '请谨慎核实，可能包含本地配置或资产。')))}</span>
            </div>
            <div class="cleaner-meta-row">
              <span class="cleaner-meta-lbl lbl-advice">建议</span>
              <span class="cleaner-meta-val highlight">${escapeHtml(c.advice || (c.risk === 'safe' ? '🟢 推荐清理：无副作用，可直接释放空间' : (c.risk === 'review' ? '🟡 建议确认：若近期不使用该工程/工具可清理' : '🔴 建议保留：存在一定重建成本')))}</span>
            </div>
            ${c.recovery_cmd ? `
            <div class="cleaner-meta-row">
              <span class="cleaner-meta-lbl lbl-recovery">恢复方案</span>
              <span class="cleaner-meta-val recovery-cmd">${escapeHtml(c.recovery_cmd)}</span>
            </div>` : ''}
          </div>
        </td>
      </tr>`).join('');
    updateCleanerSel();
  }

  function toggleCleanerOne(uid, checked) {
    const c = cleanerCandByUid[uid];
    if (!c) return;
    c.selected = checked;
    fetch('/api/cleaner/select', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ paths: [c.path], selected: checked })
    }).catch(() => {});
    updateCleanerSel();
  }
  window.toggleCleanerOne = toggleCleanerOne;

  function toggleCleanerAll(checked) {
    const rows = cleanerCands.filter(filterCleanerCand);
    rows.forEach(c => c.selected = checked);
    fetch('/api/cleaner/select', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ paths: rows.map(c => c.path), selected: checked })
    }).catch(() => {});
    renderCleanerTable();
  }

  function quickSelectCleaner(risk) {
    const rows = cleanerCands.filter(c => c.risk === risk);
    rows.forEach(c => c.selected = true);
    fetch('/api/cleaner/select', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ paths: rows.map(c => c.path), selected: true })
    }).catch(() => {});
    renderCleanerTable();
  }

  function clearCleanerSel() {
    cleanerCands.forEach(c => c.selected = false);
    fetch('/api/cleaner/select', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ paths: cleanerCands.map(c => c.path), selected: false })
    }).catch(() => {});
    renderCleanerTable();
  }

  function updateCleanerSel() {
    const sel = cleanerCands.filter(c => c.selected);
    const bytes = sel.reduce((a, c) => a + c.size, 0);
    const selCountEl = document.getElementById('cleanerSelCount');
    if (selCountEl) selCountEl.textContent = sel.length;
    const selSizeEl = document.getElementById('cleanerSelTotalSize');
    if (selSizeEl) selSizeEl.textContent = cleanerH(bytes);
    const cSel = document.getElementById('cleanerSelSize');
    if (cSel) cSel.textContent = cleanerH(bytes);
    const bar = document.getElementById('cleanerActionbar');
    if (bar) bar.style.display = cleanerCands.length ? 'block' : 'none';
  }

  async function doCleanerClean(dryRun) {
    const sel = cleanerCands.filter(c => c.selected);
    if (!sel.length) {
      alert('请先勾选要清理的项（默认全不勾选，查看清单后再确认）');
      return;
    }
    const bytes = sel.reduce((a, c) => a + c.size, 0);
    if (!dryRun) {
      const byRisk = {};
      sel.forEach(c => { byRisk[c.risk] = (byRisk[c.risk] || 0) + 1; });
      const riskTxt = ['safe', 'review', 'caution']
        .filter(k => byRisk[k])
        .map(k => `${({ safe: '✅安全', review: '⚠️建议确认', caution: '🛑谨慎' })[k]} ${byRisk[k]} 项`)
        .join('，');
      if (!confirm(`确认清理选中的 ${sel.length} 项（${cleanerH(bytes)}）？\n${riskTxt}\n\n所有文件将移入系统回收站，安全可恢复。`)) return;
    }
    const btnScan = document.getElementById('cleanerBtnScan');
    if (btnScan) btnScan.disabled = true;
    const box = document.getElementById('cleanerStatusBox');
    if (box) box.classList.add('show');
    const txt = document.getElementById('cleanerStatusText');
    if (txt) txt.textContent = dryRun ? '正在预览分析...' : '正在清理并移入回收站...';

    try {
      const resp = await fetch('/api/cleaner/clean', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ dry_run: dryRun, paths: sel.map(c => c.path) })
      });
      const j = await resp.json();
      if (btnScan) btnScan.disabled = false;
      if (j.error) {
        alert('清理提交错误: ' + j.error);
        if (box) box.classList.remove('show');
        return;
      }
      pollCleanerClean();
    } catch (e) {
      if (btnScan) btnScan.disabled = false;
      alert('网络请求失败: ' + e);
    }
  }

  function pollCleanerClean() {
    clearTimeout(cleanerCleanTimer);
    cleanerCleanTimer = setTimeout(async () => {
      try {
        const resp = await fetch('/api/cleaner/status');
        if (!resp.ok) return;
        const s = await resp.json();
        const box = document.getElementById('cleanerStatusBox');
        const txt = document.getElementById('cleanerStatusText');
        if (s.cleaning && s.cleaning.running) {
          if (txt) txt.textContent = `清理中 [${s.cleaning.done}/${s.cleaning.total}] ${s.cleaning.current || ''}`;
          if (box) box.classList.add('show');
          pollCleanerClean();
        } else {
          if (box) box.classList.remove('show');
          const rResp = await fetch('/api/cleaner/report');
          if (!rResp.ok) return;
          const rep = await rResp.json();
          if (!rep || rep.error) return;
          showCleanerReport(rep, rep.dry_run);
          const done = new Set(rep.cleaned_candidates || []);
          if (done.size) {
            cleanerCands = cleanerCands.filter(c => !done.has(c.path));
            cleanerCandByUid = {};
            cleanerCands.forEach((c, i) => { c.uid = i; cleanerCandByUid[i] = c; });
            renderCleanerTable();
            loadCleanerDrives();
          }
        }
      } catch (e) {
        pollCleanerClean();
      }
    }, 700);
  }

  function showCleanerReport(j, dryRun) {
    const title = document.getElementById('cleanerReportTitle');
    if (title) {
      title.innerHTML = dryRun
        ? `<i class="ph ph-eye"></i> 预览报告：预计可释放 ${escapeHtml(j.total_freed_h)}（未实际删除）`
        : `<i class="ph ph-check-circle"></i> 清理完成：逻辑释放 ${escapeHtml(j.total_freed_h)}${j.physical_freed_h ? ' | 物理增加 ' + escapeHtml(j.physical_freed_h) : ''}`;
    }
    const lines = (j.results || []).slice(0, 150).map(r => {
      const tag = { deleted: '删除', moved_to_trash: '回收站', skipped: '跳过', failed: '失败' }[r.action] || r.action;
      const sz = cleanerH(r.size || 0);
      return `[${tag}] ${sz.padStart(9)}  ${r.path}${r.reason ? '  (' + r.reason + ')' : ''}`;
    });
    if ((j.results || []).length > 150) lines.push(`... 共 ${j.results.length} 项（仅展示前 150 项）`);
    lines.push('');
    lines.push(`逻辑释放 (入回收站): ${j.total_freed_h || '0 B'} | 跳过: ${j.total_skipped || 0} | 失败: ${j.total_failed || 0}`);
    if (!dryRun && j.disk_deltas && Object.keys(j.disk_deltas).length) {
      for (const [drv, d] of Object.entries(j.disk_deltas)) {
        lines.push(`💾 [${drv} 盘物理可用增加] ${d.delta_h || '0 B'} (可用空间: ${d.before_h || ''} -> ${d.after_h || ''})`);
      }
    }
    if (!dryRun && j.recycle_bin_size_h) {
      lines.push(`ℹ️ 回收站当前实际占用 ${j.recycle_bin_size_h}（若物理可用空间未增加，请点击右上角“清空回收站”彻底释放）。`);
    }
    if (j.log_file) lines.push(`审计日志: ${j.log_file}`);
    const pre = document.getElementById('cleanerReportPre');
    if (pre) pre.textContent = lines.join('\n');
    const card = document.getElementById('cleanerReport');
    if (card) {
      card.classList.add('show');
      card.scrollIntoView({ behavior: 'smooth' });
    }
  }

  async function emptyCleanerRecycleBin() {
    if (!confirm('确定要清空 Windows 回收站吗？\n清空后回收站中的文件将无法恢复。')) return;
    const btn = document.getElementById('cleanerBtnEmptyRb');
    if (btn) btn.disabled = true;
    try {
      const resp = await fetch('/api/cleaner/empty_recycle_bin', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: '{}'
      });
      const j = await resp.json();
      if (j && j.ok) {
        alert('回收站已成功清空！');
        loadCleanerDrives();
      } else {
        alert('清空未完全完成或回收站已为空');
      }
    } catch (e) {
      alert('清空请求失败: ' + e);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function cleanerElevate() {
    if (!confirm('以管理员身份重启小宇工具箱以清理 Windows 临时文件、更新缓存与系统组件日志？\n点击确认将触发 Windows UAC 提示。')) return;
    try {
      const resp = await fetch('/api/cleaner/elevate', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
      const j = await resp.json();
      if (j && j.ok) {
        alert('已成功请求管理员权限启动，请在弹出的系统提示中允许。');
      } else {
        alert('提权重启请求失败，请尝试手动以管理员身份运行。');
      }
    } catch (e) {
      alert('请求错误: ' + e);
    }
  }

  async function openCleanerWinapp2() {
    try {
      const resp = await fetch('/api/cleaner/winapp2_info');
      const info = await resp.json();
      let msg = info.exists
        ? `社区规则库状态：\n路径：${info.path}\n体积：${info.size_h}，包含 ${info.rule_count} 条本机适用规则\n${info.summary}\n\n是否立即从 BleachBit 上游检查并更新规则库？`
        : `尚未安装 winapp2.ini 社区规则库。\n安装后可白嫖 4000+ 常见应用的高频缓存清理规则。\n\n是否立即从 GitHub 上游下载最新规则库？`;
      if (!confirm(msg)) return;
      const btn = document.getElementById('cleanerBtnWinapp2');
      if (btn) btn.disabled = true;
      const uResp = await fetch('/api/cleaner/update_winapp2', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
      const uj = await uResp.json();
      alert(uj.message || (uj.ok ? '规则库更新成功！' : '更新失败'));
      loadCleanerDrives();
    } catch (e) {
      alert('获取规则库信息失败: ' + e);
    } finally {
      const btn = document.getElementById('cleanerBtnWinapp2');
      if (btn) btn.disabled = false;
    }
  }

  function generateClientAiReport(candidates, drives) {
    const nowStr = new Date().toLocaleString('zh-CN', { hour12: false });
    const totalSize = (candidates || []).reduce((s, c) => s + (c.size || 0), 0);
    const totalCount = (candidates || []).length;

    const projCands = (candidates || []).filter(c => c.is_project || c.project_root || (c.project_warning && c.project_warning.length > 0));
    const safeCands = (candidates || []).filter(c => c.risk === 'safe' && !c.is_project);
    const reviewCands = (candidates || []).filter(c => c.risk === 'review' && !c.is_project);

    const lines = [];
    lines.push("# 🤖 磁盘清理与资产安全 AI 决策审计报告");
    lines.push("");
    lines.push(`> **生成时间**：${nowStr}`);
    lines.push(`> **扫描候选**：**${totalCount}** 项 | 逻辑释放潜力：**${cleanerH(totalSize)}**`);
    lines.push("");
    lines.push("## 🎯 给 AI 助手的审计指令 (Prompt to AI)");
    lines.push("```text");
    lines.push("你是一位资深的系统运维与全栈研发架构专家。");
    lines.push("请仔细审阅以下从用户电脑真实扫描出的【待清理候选清单】。重点审查以下风险：");
    lines.push("1. 本地代码工程与 Git 仓库：严格排查是否影响正在活跃开发的代码、是否包含未提交文件、重建依赖是否需要特殊网络/私有 Token；");
    lines.push("2. AI 模型与预训练权重：评估体积大、下载昂贵的大模型文件（HuggingFace / Ollama / PyTorch），确认是否仍有使用价值；");
    lines.push("3. 系统与日常软件缓存：识别可零风险清除的纯临时垃圾；");
    lines.push("请在审阅后，按以下三部分给出明确裁决：");
    lines.push("  [1] 【推荐直接清理清单】（注明预计释放体积，并给出确认理由）");
    lines.push("  [2] 【强烈建议保留清单】（详细说明为何不能动、动了会有何后果）");
    lines.push("  [3] 【一键安全清理执行建议】（提供可直接执行的精简路径或 CLI 命令）");
    lines.push("```");
    lines.push("");

    if (drives && drives.length > 0) {
      lines.push("## 📊 一、各盘扫描概况");
      lines.push("| 盘符 | 类型 | 剩余空间 | 使用率 | 状态 |");
      lines.push("|---|---|---|---|---|");
      drives.forEach(d => {
        lines.push(`| ${d.drive} | ${d.label || '本地磁盘'} | 剩 ${cleanerH(d.free)} | ${d.used_pct}% | ${d.used_pct >= 85 ? '🔴 很满' : (d.used_pct >= 70 ? '🟡 偏满' : '🟢 充裕')} |`);
      });
      lines.push("");
    }

    lines.push(`## 🏢 二、本地代码工程相关项 (${projCands.length} 项，共 ${cleanerH(projCands.reduce((s, c) => s + (c.size || 0), 0))})`);
    if (projCands.length > 0) {
      lines.push("*⚠️ 注意：以下清理项位于用户的本地开发工程或代码仓库内。虽然清理不会删除源代码文件（保存在 src/ 等目录下），但会清空本地依赖库或编译产物。*");
      lines.push("");
      projCands.forEach((c, idx) => {
        lines.push(`### ${idx + 1}. \`[${c.project_name || '本地工程'}]\` ${c.title}`);
        lines.push(`- **绝对路径**：\`${c.path}\``);
        lines.push(`- **占用体积**：**${c.size_h}** (${(c.size || 0).toLocaleString()} 字节) ${c.is_dir ? '(目录 📁)' : '(单文件 📄)'}`);
        lines.push(`- **归属工程根**：\`${c.project_root || '未明确工程根'}\``);
        lines.push(`- **所属应用/框架**：${c.owner_app || '前端/通用工程'}`);
        lines.push(`- **缓存性质**：${c.cache_type || '项目依赖/构建产物'}`);
        lines.push(`- **详细用途**：${c.purpose || c.description || '工程日常编译产物或第三方依赖库'}`);
        lines.push(`- **清理后果与重建代价**：${c.recreate_cost || '无损工程代码。下次运行需重新安装依赖或编译。'}`);
        lines.push(`- **规则建议**：${c.advice || '活跃项目建议保留；已归档工程可清理。'}`);
        if (c.recovery_cmd) lines.push(`- **恢复命令**：\`${c.recovery_cmd}\``);
        if (c.insight) lines.push(`- **智能探针洞察**：\`${c.insight}\``);
        lines.push("");
      });
    } else {
      lines.push("*(未检测到本地代码工程相关的待清理项，安全。)*\n");
    }

    const aiCands = (candidates || []).filter(c => (c.category === 'ai' || (c.path || '').toLowerCase().includes('huggingface') || (c.path || '').toLowerCase().includes('ollama')));
    lines.push(`## 🧠 三、AI 模型权重与大模型缓存 (${aiCands.length} 项，共 ${cleanerH(aiCands.reduce((s, c) => s + (c.size || 0), 0))})`);
    if (aiCands.length > 0) {
      lines.push("*⚠️ 注意：大模型文件通常体积巨大且下载流量高昂，请结合自身实际使用频率裁决。*");
      lines.push("");
      aiCands.forEach((c, idx) => {
        lines.push(`### ${idx + 1}. ${c.title}`);
        lines.push(`- **绝对路径**：\`${c.path}\``);
        lines.push(`- **占用体积**：**${c.size_h}**`);
        lines.push(`- **所属工具**：${c.owner_app || 'AI 工具链'}`);
        lines.push(`- **详细用途**：${c.purpose || '模型权重或推理缓存'}`);
        lines.push(`- **清理后果**：${c.recreate_cost || '删除后若代码重新推理需耗时重新下载大量流量。'}`);
        lines.push(`- **建议**：${c.advice || '只有确定不再使用的模型才建议删除。'}`);
        if (c.insight) lines.push(`- **包含模型**：\`${c.insight}\``);
        lines.push("");
      });
    } else {
      lines.push("*(未检测到大体积 AI 模型缓存。)*\n");
    }

    lines.push(`## ⚡ 四、系统与应用安全垃圾项 (${safeCands.length} 项，共 ${cleanerH(safeCands.reduce((s, c) => s + (c.size || 0), 0))})`);
    lines.push("*此类通常属于已安装更新残留、临时交换文件、网页离线静态副本，删后完全无损，下次按需重建。*");
    lines.push("");
    if (safeCands.length > 0) {
      lines.push("| 序号 | 规则名称 | 体积 | 绝对路径 | 详细用途 | 影响与重建 |");
      lines.push("|---|---|---|---|---|---|");
      safeCands.slice(0, 40).forEach((c, idx) => {
        const purp = (c.purpose || c.description || '临时交换文件').replace(/\|/g, ' ');
        const cost = (c.recreate_cost || '完全无损，自动重建').replace(/\|/g, ' ');
        lines.push(`| ${idx + 1} | ${c.title} | **${c.size_h}** | \`${c.path}\` | ${purp} | ${cost} |`);
      });
      if (safeCands.length > 40) {
        lines.push(`| ... | 另有 ${safeCands.length - 40} 个小项省略呈现 | ... | ... | ... | ... |`);
      }
      lines.push("");
    } else {
      lines.push("*(无安全项)*\n");
    }

    const otherReview = reviewCands.filter(c => !aiCands.includes(c));
    lines.push(`## ⚠️ 五、建议审阅项与备份档案 (${otherReview.length} 项，共 ${cleanerH(otherReview.reduce((s, c) => s + (c.size || 0), 0))})`);
    if (otherReview.length > 0) {
      lines.push("| 序号 | 规则名称 | 体积 | 绝对路径 | 建议说明 |");
      lines.push("|---|---|---|---|---|");
      otherReview.forEach((c, idx) => {
        const adv = (c.advice || c.purpose || '建议确认后再清理').replace(/\|/g, ' ');
        lines.push(`| ${idx + 1} | ${c.title} | **${c.size_h}** | \`${c.path}\` | ${adv} |`);
      });
      lines.push("");
    } else {
      lines.push("*(无其它建议审阅项)*\n");
    }

    lines.push("---");
    lines.push("## 📝 请 AI 专家开始裁决");
    lines.push("请通读上述各区清单，综合考虑 Master 的磁盘健康度与研发资产安全性，给出精确到项的决策指导方案。");

    return lines.join("\n");
  }

  async function openCleanerAiReport() {
    if (!cleanerCands || cleanerCands.length === 0) {
      const wantScan = confirm('当前尚未执行扫描，待清理候选清单为空。\n是否立即执行快速扫描，并在完成后自动呈现 AI 决策审计报告？');
      if (wantScan) {
        window._autoOpenAiReportAfterScan = true;
        startCleanerScan();
      }
      return;
    }
    const modal = document.getElementById('cleanerAiModalOverlay');
    const pre = document.getElementById('cleanerAiPre');
    const saveHint = document.getElementById('cleanerAiSaveHint');
    if (!modal || !pre) return;

    pre.textContent = '正在汇总资产分析与画像溯源，生成决策审计报告...';
    modal.style.display = 'flex';

    try {
      const resp = await fetch('/api/cleaner/export_ai_report', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: '{}'
      });
      if (resp.ok) {
        const j = await resp.json();
        cleanerAiReportText = j.markdown || '';
        cleanerAiReportPath = j.filepath || '';
        pre.textContent = cleanerAiReportText;
        if (saveHint) saveHint.textContent = cleanerAiReportPath ? `已留档: ${cleanerAiReportPath}` : '';
        return;
      }
    } catch (_) {}

    cleanerAiReportText = generateClientAiReport(cleanerCands, cleanerDrives);
    cleanerAiReportPath = '';
    pre.textContent = cleanerAiReportText;
    if (saveHint) saveHint.textContent = '即时生成 (可直接复制或下载)';
  }

  function closeCleanerAiReport() {
    const modal = document.getElementById('cleanerAiModalOverlay');
    if (modal) modal.style.display = 'none';
  }

  function copyCleanerAiReport() {
    if (!cleanerAiReportText) return;
    navigator.clipboard.writeText(cleanerAiReportText).then(() => {
      const btn = document.getElementById('cleanerBtnCopyAiMd');
      if (btn) {
        const orig = btn.innerHTML;
        btn.innerHTML = '<i class="ph ph-check"></i> 已复制到剪贴板！';
        setTimeout(() => { btn.innerHTML = orig; }, 2000);
      }
    }).catch(err => {
      alert('复制失败，请直接在文本框全选复制: ' + err);
    });
  }

  function downloadCleanerAiReport() {
    if (!cleanerAiReportText) return;
    const blob = new Blob([cleanerAiReportText], { type: 'text/markdown;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    const dStr = new Date().toISOString().replace(/[-:T.]/g, '').slice(0, 14);
    a.href = url;
    a.download = `ai_cleanup_decision_${dStr}.md`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
  }

  async function launchNativeSpaceSniffer(targetPath) {
    const btn = document.getElementById('cleanerBtnLaunchNative');
    const origHtml = btn ? btn.innerHTML : '';
    try {
      let p = (targetPath || '').trim();
      if (!p) {
        const extraInput = document.getElementById('cleanerExtraRoot');
        if (extraInput && extraInput.value.trim()) {
          p = extraInput.value.trim();
        } else if (cleanerSelDrives && cleanerSelDrives.size > 0) {
          p = [...cleanerSelDrives][0];
        } else if (cleanerDrives && cleanerDrives.length > 0) {
          p = cleanerDrives[0].drive;
        } else {
          p = 'C:\\';
        }
      }
      if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<i class="ph ph-spinner ph-spin"></i> 正在调起...';
      }
      const resp = await fetch('/api/cleaner/spacesniffer/native', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path: p })
      });
      const j = await resp.json();
      if (resp.ok && j.ok) {
        console.log('[spacesniffer] Native launched for', p, 'PID:', j.pid);
        if (btn) {
          btn.innerHTML = `<i class="ph ph-check"></i> 已调起 (${escapeHtml(p)})`;
          setTimeout(() => {
            if (btn) {
              btn.innerHTML = origHtml;
              btn.disabled = false;
            }
          }, 3000);
        }
      } else {
        if (btn) {
          btn.innerHTML = origHtml;
          btn.disabled = false;
        }
        alert(j.error || j.message || '调起官方原生 SpaceSniffer 失败');
      }
    } catch (e) {
      if (btn) {
        btn.innerHTML = origHtml;
        btn.disabled = false;
      }
      alert('调起请求异常: ' + e);
    }
  }

  async function loadCleanerProtectedPaths() {
    try {
      const resp = await fetch('/api/cleaner/protected_paths');
      if (!resp.ok) return;
      const j = await resp.json();
      renderCleanerProtectedPanel(j.paths || [], j.active_process_roots || [], j.env_caches || {});
    } catch (_) {}
  }

  function renderCleanerProtectedPanel(paths, activeRoots, envCaches) {
    cleanerProtPaths = paths || [];
    const cntEl = document.getElementById('cleanerProtCount');
    if (cntEl) cntEl.textContent = String(cleanerProtPaths.length);
    const listEl = document.getElementById('cleanerProtList');
    if (listEl) {
      if (!cleanerProtPaths.length) {
        listEl.innerHTML = '<div class="cleaner-prot-empty">暂无自定义保护路径（内置已默认保护 .claude / .gemini / .codex / .hermes / .openclaw / .workbuddy / .zcode / .ssh 等运行态目录）</div>';
      } else {
        listEl.innerHTML = cleanerProtPaths.map((p, idx) => `
          <div class="cleaner-prot-row">
            <span class="p" title="${escapeHtml(p)}">${escapeHtml(p)}</span>
            <button type="button" class="btn-ghost sm" onclick="removeCleanerProtectedIdx(${idx})">移除</button>
          </div>`).join('');
      }
    }
    const actEl = document.getElementById('cleanerProtActiveInfo');
    if (actEl) {
      const envEntries = Object.entries(envCaches || {});
      const parts = [];
      if (activeRoots && activeRoots.length) {
        parts.push(`运行时活跃工作区 (${activeRoots.length}): ${activeRoots.slice(0, 3).map(escapeHtml).join(' · ')}`);
      }
      if (envEntries.length) {
        parts.push(`环境变量缓存 (${envEntries.length}): ${envEntries.slice(0, 3).map(([k, v]) => escapeHtml(v)).join(', ')}`);
      }
      actEl.innerHTML = parts.join(' | ');
    }
  }

  function toggleCleanerProtectMgr(force) {
    const panel = document.getElementById('cleanerProtPanel');
    if (!panel) return;
    const show = force !== undefined ? force : (panel.style.display === 'none');
    panel.style.display = show ? 'block' : 'none';
    if (show) loadCleanerProtectedPaths();
  }

  async function addCleanerProtectedPath(explicitPath) {
    const inp = document.getElementById('cleanerProtInput');
    const path = (explicitPath !== undefined ? explicitPath : (inp ? inp.value : '')).trim();
    if (!path) {
      alert('请输入要保护的目录路径');
      return;
    }
    try {
      const resp = await fetch('/api/cleaner/protect_path', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path, action: 'add' })
      });
      const j = await resp.json();
      if (!resp.ok || !j.ok) {
        alert((j && j.message) || '添加保护失败');
        return;
      }
      if (explicitPath === undefined && inp) inp.value = '';
      await loadCleanerProtectedPaths();
      if (j.removed_candidates > 0) {
        const normP = path.replace(/[\\/]+/g, '/').toLowerCase().replace(/\/+$/, '');
        cleanerCands = cleanerCands.filter(c => {
          const cp = (c.path || '').replace(/[\\/]+/g, '/').toLowerCase().replace(/\/+$/, '');
          return !(cp === normP || cp.startsWith(normP + '/'));
        });
        cleanerCandByUid = {};
        cleanerCands.forEach((c, i) => { c.uid = i; cleanerCandByUid[i] = c; });
        renderCleanerTable();
      }
    } catch (e) {
      alert('请求失败: ' + e);
    }
  }

  async function removeCleanerProtectedPath(path) {
    try {
      const resp = await fetch('/api/cleaner/protect_path', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path, action: 'remove' })
      });
      const j = await resp.json();
      if (resp.ok && j.ok) {
        await loadCleanerProtectedPaths();
      }
    } catch (e) {
      alert('移除失败: ' + e);
    }
  }
  async function removeCleanerProtectedIdx(idx) {
    const path = cleanerProtPaths[idx];
    if (!path) return;
    await removeCleanerProtectedPath(path);
  }
  window.removeCleanerProtectedIdx = removeCleanerProtectedIdx;
  window.removeCleanerProtectedPath = removeCleanerProtectedPath;

  async function protectCleanerCand(uid) {
    const c = cleanerCandByUid[uid];
    if (!c || !c.path) return;
    await addCleanerProtectedPath(c.path);
  }
  window.protectCleanerCand = protectCleanerCand;

  window.initCleaner = initCleaner;
  window.launchNativeSpaceSniffer = launchNativeSpaceSniffer;
})();
