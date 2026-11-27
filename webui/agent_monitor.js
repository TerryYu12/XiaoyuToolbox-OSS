/**
 * 小宇工具箱 · Agent 专区「实时监控」前端交互逻辑（#/agent/monitor）
 * 数据源：GET /api/agent-monitor/state（纯本地只读轮询，fingerprint 无变化短路）
 * 对外约定：window.initAgentMonitorPage / window.stopAgentMonitorPoll
 */
(function () {
  'use strict';

  var amState = {
    data: null,
    selectedSid: null,
    workerFilter: 'all',
    searchQuery: '',
    autoFollow: true,
    lastFingerprint: '',
    pollTimer: null,
    inFlight: false,
    expandedKeys: new Set(),
    userToggledTraces: new Map(),
    userToggledGroups: new Map(),
    lastTurnKey: ''
  };

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function relPath(full, cwd) {
    if (!cwd || !full) return full || '';
    var nf = String(full).replace(/\\/g, '/');
    var nc = String(cwd).replace(/\\/g, '/').replace(/\/$/, '');
    return nf.toLowerCase().indexOf(nc.toLowerCase() + '/') === 0 ? nf.slice(nc.length + 1) : full;
  }

  function fmtDur(s) {
    if (s == null || isNaN(s)) return '';
    var sec = Math.max(0, Math.floor(s));
    var m = Math.floor(sec / 60);
    var r = sec % 60;
    return m > 0 ? m + '分' + String(r).padStart(2, '0') + '秒' : r + '秒';
  }

  function fmtClock(ts) {
    if (!ts || ts === '-') return '';
    return ts.length >= 16 ? ts.slice(5, 16) : ts;
  }

  function fmtCompactTok(n) {
    if (!n) return '0';
    return n >= 1000 ? (n / 1000).toFixed(1) + 'k' : String(n);
  }

  function workerInfo(w) {
    if (w === 'agy') return { label: 'AGY', full: 'AGY', cls: 'am-wk-agy' };
    if (w === 'claude') return { label: 'Sonnet', full: 'Sonnet 子代理', cls: 'am-wk-claude' };
    return { label: 'Codex', full: 'Codex', cls: 'am-wk-codex' };
  }

  function dispatcherName(s) {
    return s.dispatcher === 'antigravity' || s.direction === 'ag_to_codex' ? 'Antigravity' : 'Claude';
  }

  function renderDiff(diff) {
    if (!diff) return '<div class="am-diff-ln" style="color:var(--tx3)">(无 diff)</div>';
    return String(diff).split('\n').map(function (ln) {
      var cls = 'am-diff-ln';
      if (ln.indexOf('@@') === 0) cls += ' am-diff-hunk';
      else if (ln.indexOf('+') === 0 && ln.indexOf('+++') !== 0) cls += ' am-diff-add';
      else if (ln.indexOf('-') === 0 && ln.indexOf('---') !== 0) cls += ' am-diff-del';
      return '<div class="' + cls + '">' + esc(ln) + '</div>';
    }).join('');
  }

  function captureExpanded() {
    var root = document.getElementById('pgAgentMonitor');
    if (!root) return;
    amState.expandedKeys.clear();
    root.querySelectorAll('details[data-key]').forEach(function (el) {
      var k = el.getAttribute('data-key');
      if (!k) return;
      if (el.open) amState.expandedKeys.add(k);
      if (el.classList.contains('am-trace')) amState.userToggledTraces.set(k, el.open);
      else if (el.classList.contains('am-proj-group')) amState.userToggledGroups.set(k, el.open);
    });
  }

  function matchesFilter(s) {
    var wk = s.worker || 'codex';
    if (amState.workerFilter !== 'all' && wk !== amState.workerFilter) return false;
    var q = amState.searchQuery.trim().toLowerCase();
    if (!q) return true;
    var blob = [s.title || '', s.worktree || '', wk, s.project || '', s.cwd || '', s.model || '']
      .concat((s.turns || []).map(function (t) { return (t.prompt || '') + ' ' + (t.final_message || ''); }))
      .join(' ');
    return blob.toLowerCase().indexOf(q) > -1;
  }

  function setLivePill(ok, text) {
    var pill = document.getElementById('amLivePill');
    var txt = document.getElementById('amLiveText');
    if (!pill || !txt) return;
    pill.classList.toggle('live-off', !ok);
    txt.textContent = text;
  }

  function renderHeaderChips() {
    var data = amState.data || {};
    var acctEl = document.getElementById('amAcctChips');
    if (acctEl) {
      var acc = data.active_accounts || {};
      var chips = [];
      if (acc.codex_email) {
        chips.push('<span class="am-chip" title="当前 Codex 活跃账号">' + esc('Codex: ' + acc.codex_email) + '</span>');
      }
      if (acc.agy_label || acc.agy_email) {
        var agyText = acc.agy_label ? acc.agy_label + (acc.agy_email ? ' · ' + acc.agy_email : '') : acc.agy_email;
        chips.push('<span class="am-chip" title="当前 AGY 活跃账号">' + esc('AGY: ' + agyText) + '</span>');
      }
      var sec = data.codex_quota && data.codex_quota.secondary_used_percent;
      if (sec != null && !isNaN(Number(sec))) {
        var pct = Math.round(Number(sec));
        chips.push('<span class="am-chip ' + (pct >= 80 ? 'warn' : '') + '" title="Codex 周额度已用">Codex 周额 ' + pct + '%</span>');
      }
      acctEl.innerHTML = chips.join('');
    }
    var followBtn = document.getElementById('amFollowBtn');
    if (followBtn) {
      followBtn.classList.toggle('on', amState.autoFollow);
    }
  }

  function render() {
    captureExpanded();
    renderHeaderChips();
    var data = amState.data || {};
    var sessions = data.sessions || [];

    var filterEl = document.getElementById('amWorkerFilters');
    if (filterEl) {
      var counts = { all: sessions.length, codex: 0, agy: 0, claude: 0 };
      sessions.forEach(function (s) {
        var wk = s.worker || 'codex';
        if (counts[wk] != null) counts[wk] += 1;
      });
      var tabs = [
        { k: 'all', label: '全部' },
        { k: 'codex', label: 'Codex' },
        { k: 'agy', label: 'AGY' },
        { k: 'claude', label: 'Sonnet' }
      ];
      filterEl.innerHTML = tabs.map(function (t) {
        return '<button type="button" class="am-wf-pill ' + (amState.workerFilter === t.k ? 'on' : '')
          + '" data-wf="' + t.k + '">' + t.label + '<span class="am-wf-cnt">' + counts[t.k] + '</span></button>';
      }).join('');
      filterEl.querySelectorAll('.am-wf-pill').forEach(function (btn) {
        btn.onclick = function () {
          amState.workerFilter = btn.getAttribute('data-wf') || 'all';
          render();
        };
      });
    }

    var list = sessions.filter(matchesFilter);
    var running = list.find(function (s) { return s.status === 'running'; });
    if (amState.autoFollow && running) {
      amState.selectedSid = running.session_id;
    } else if (!amState.selectedSid || !list.some(function (s) { return s.session_id === amState.selectedSid; })) {
      amState.selectedSid = (running || list[0]) ? (running || list[0]).session_id : null;
    }

    // Group by normalized repo root
    var groups = [];
    var groupMap = {};
    list.forEach(function (s) {
      var gKey = String(s.group_cwd || s.cwd || s.project || 'unknown').toLowerCase();
      var g = groupMap[gKey];
      if (!g) {
        g = { key: gKey, name: s.project || '未命名项目', cwd: s.group_cwd || s.cwd || '', hasRunning: false, sessions: [] };
        groupMap[gKey] = g;
        groups.push(g);
      }
      if (s.status === 'running') g.hasRunning = true;
      g.sessions.push(s);
    });

    var sideEl = document.getElementById('amSideList');
    if (sideEl) {
      sideEl.innerHTML = groups.length ? groups.map(function (g, gi) {
        var dKey = 'proj:' + g.key;
        var hasSel = g.sessions.some(function (s) { return s.session_id === amState.selectedSid; });
        var isOpen = amState.userToggledGroups.has(dKey)
          ? Boolean(amState.userToggledGroups.get(dKey))
          : (hasSel || g.hasRunning || gi === 0);
        var items = g.sessions.map(function (s) {
          var wi = workerInfo(s.worker || 'codex');
          var title = (s.title || ((s.turns[0] && s.turns[0].prompt) || '').split('\n')[0] || '协作会话').trim();
          var dotCls = s.status === 'running' ? 'run' : (s.status === 'failed' ? 'err' : 'done');
          var wtHtml = s.worktree ? '<span class="am-wt-pill" title="' + esc(s.worktree) + '">' + esc(s.worktree) + '</span>' : '';
          return '<button type="button" class="am-sess-btn ' + (s.session_id === amState.selectedSid ? 'on' : '') + '" data-sid="' + esc(s.session_id) + '">'
            + '<div class="am-sess-row1"><span class="am-sess-title">' + esc(title) + '</span><span class="am-dot ' + dotCls + '"></span></div>'
            + '<div class="am-sess-row2"><span class="am-wk-badge ' + wi.cls + '">' + wi.label + '</span>' + wtHtml
            + '<span class="am-sess-meta">' + esc(s.model) + ' · ' + esc(fmtClock(s.updated_fmt)) + '</span></div></button>';
        }).join('');

        return '<details class="am-proj-group" data-key="' + esc(dKey) + '" ' + (isOpen ? 'open' : '') + '>'
          + '<summary class="am-proj-head" title="' + esc(g.cwd) + '"><i class="ph ph-caret-right am-proj-chev"></i>'
          + '<i class="ph ph-folder-simple" style="color:var(--acc)"></i>'
          + '<span class="am-proj-name">' + esc(g.name) + '</span>'
          + (g.hasRunning ? '<span class="am-dot run"></span>' : '')
          + '<span class="am-proj-cnt">' + g.sessions.length + '</span></summary>'
          + '<div class="am-proj-items">' + items + '</div></details>';
      }).join('') : '<div class="am-empty">暂无匹配的派单会话</div>';

      sideEl.querySelectorAll('.am-sess-btn').forEach(function (btn) {
        btn.onclick = function () {
          amState.selectedSid = btn.getAttribute('data-sid');
          amState.autoFollow = false;
          render();
        };
      });
    }

    var sess = list.find(function (s) { return s.session_id === amState.selectedSid; });
    var metaEl = document.getElementById('amThreadMeta');
    var feedEl = document.getElementById('amFeed');
    if (!feedEl) return;

    if (!sess) {
      if (metaEl) metaEl.innerHTML = '';
      feedEl.innerHTML = '<div class="am-empty">暂无匹配的 Agent 会话，等待 Codex / AGY / Claude 子代理写入日志…</div>';
      return;
    }

    var wi = workerInfo(sess.worker || 'codex');
    var dName = dispatcherName(sess);
    var latest = sess.turns[sess.turns.length - 1];
    var tok = latest && latest.tokens;
    var cachedPct = tok && tok.input ? Math.min(100, Math.round((tok.cached / tok.input) * 100)) : 0;

    if (metaEl) {
      var bits = [dName + ' → ' + wi.full, sess.model + (sess.effort ? ' · ' + sess.effort : ''), sess.turns.length + ' 轮'];
      if (sess.worktree) bits.push('wt: ' + sess.worktree);
      if (tok && tok.total) bits.push(fmtCompactTok(tok.total) + ' tokens · ' + cachedPct + '% 缓存');
      metaEl.innerHTML = '<div class="am-thread-title" title="' + esc(sess.cwd) + '">'
        + '<span class="am-wk-badge ' + wi.cls + '">' + wi.label + '</span>'
        + '<span class="am-thread-name">' + esc(sess.title || sess.project) + '</span>'
        + (sess.status === 'running' ? '<span class="am-dot run" title="执行中"></span>' : '')
        + '</div><div class="am-thread-sub">' + esc(bits.join('  ·  ')) + '</div>';
    }

    feedEl.innerHTML = (sess.turns || []).map(function (t, idx) {
      var tKey = sess.session_id + ':' + t.turn_id;
      var isRun = t.status === 'running';
      var promptLines = (t.prompt || '').trim().split('\n');
      var isLong = promptLines.length > 6 || (t.prompt || '').length > 420;
      var pKey = tKey + ':prompt';
      var pOpen = amState.expandedKeys.has(pKey);
      var promptBody = isLong
        ? esc(promptLines.slice(0, 5).join('\n'))
          + '<details class="am-more-prompt" data-key="' + esc(pKey) + '" ' + (pOpen ? 'open' : '') + '>'
          + '<summary>' + (pOpen ? '收起完整派单内容' : '展开完整派单内容（共 ' + promptLines.length + ' 行）') + '</summary>'
          + '<pre class="am-prompt-full">' + esc(t.prompt) + '</pre></details>'
        : esc(t.prompt || '(等待指令)');

      var promptHtml = '<div class="am-msg-row right">'
        + '<div class="am-speaker"><span class="am-mono">' + esc(fmtClock(t.started_fmt)) + '</span>'
        + '<span>第 ' + (idx + 1) + ' 轮派单</span>'
        + (t.dispatcher_model ? '<span class="am-mono">' + esc(t.dispatcher_model) + '</span>' : '')
        + '<span class="am-speaker-name">' + esc(dName) + '</span></div>'
        + '<div class="am-prompt-bubble">' + promptBody + '</div></div>';

      var traceKey = tKey + ':trace';
      var traceOpen = amState.userToggledTraces.has(traceKey) ? Boolean(amState.userToggledTraces.get(traceKey)) : isRun;
      var durTxt = isRun ? '执行中' : (t.status === 'failed' ? '执行失败' : (t.status === 'aborted' ? '已中止' : '已完成执行'));
      var sumBits = [durTxt];
      if (t.cmd_count > 0) sumBits.push(t.cmd_count + ' 条命令');
      if (t.files && t.files.length > 0) sumBits.push(t.files.length + ' 个文件');
      if (t.duration_s != null) sumBits.push(fmtDur(t.duration_s));

      var stepsHtml = (t.events || []).map(function (ev, eIdx) {
        var eKey = tKey + ':ev:' + eIdx;
        if (ev.kind === 'commentary') {
          return '<div class="am-note">' + esc(ev.text) + '</div>';
        }
        if (ev.kind === 'command') {
          var ok = ev.exit_code === 0;
          var stCls = ev.exit_code == null ? 'am-st-run' : (ok ? 'am-st-ok' : 'am-st-err');
          var stTxt = ev.exit_code == null ? '运行中' : (ok ? '通过' : '退出 ' + ev.exit_code);
          return '<details class="am-step-box" data-key="' + esc(eKey) + '" ' + (amState.expandedKeys.has(eKey) ? 'open' : '') + '>'
            + '<summary><span class="am-mono" style="color:var(--tx3)">$</span>'
            + '<span class="am-cmd-preview">' + esc(ev.cmd) + '</span>'
            + '<span class="am-step-pill ' + stCls + '">' + stTxt + (ev.duration_s != null ? ' · ' + ev.duration_s + 's' : '') + '</span></summary>'
            + '<pre class="am-step-out">' + esc(ev.output || '(无终端输出)') + '</pre></details>';
        }
        if (ev.kind === 'file_change') {
          return (ev.changes || []).map(function (ch, cIdx) {
            var cKey = eKey + ':f:' + cIdx;
            var kLbl = ch.kind === 'add' ? '新建' : (ch.kind === 'delete' ? '删除' : '修改');
            var kCls = ch.kind === 'add' ? 'am-st-ok' : (ch.kind === 'delete' ? 'am-st-err' : 'am-st-run');
            return '<details class="am-step-box" data-key="' + esc(cKey) + '" ' + (amState.expandedKeys.has(cKey) ? 'open' : '') + '>'
              + '<summary><span class="am-step-pill ' + kCls + '">' + kLbl + '</span>'
              + '<span class="am-file-name">' + esc(relPath(ch.path, sess.cwd)) + '</span>'
              + '<span style="font-size:11px;color:var(--tx3)">Diff ▾</span></summary>'
              + '<div class="am-diff">' + renderDiff(ch.diff) + '</div></details>';
          }).join('');
        }
        return '';
      }).join('');

      var chipsHtml = (t.files && t.files.length)
        ? '<div class="am-touched">' + t.files.map(function (f) {
            var mk = f.kind === 'add' ? '+' : (f.kind === 'delete' ? '-' : '~');
            return '<span class="am-file-chip"><span>' + mk + '</span><span>' + esc(relPath(f.path, sess.cwd)) + '</span></span>';
          }).join('') + '</div>'
        : '';

      var traceHtml = ((t.events && t.events.length) || isRun)
        ? '<details class="am-trace ' + (isRun ? 'running' : '') + '" data-key="' + esc(traceKey) + '" ' + (traceOpen ? 'open' : '') + '>'
          + '<summary class="am-trace-sum"><i class="ph ph-sparkle" style="color:var(--acc)"></i>'
          + '<span style="flex:1;font-weight:500">' + esc(sumBits.join(' · ')) + '</span><span style="color:var(--tx3)">▾</span></summary>'
          + '<div class="am-trace-body">' + (stepsHtml || '<div style="font-size:12px;color:var(--tx3)">等待返回第一步动作…</div>') + '</div></details>'
        : '';

      var replyHtml = t.final_message
        ? '<div class="am-reply">' + esc(t.final_message) + chipsHtml + '</div>'
        : (chipsHtml ? '<div class="am-reply">' + chipsHtml + '</div>' : '');

      var execHtml = '<div class="am-msg-row left">'
        + '<div class="am-speaker"><span class="am-speaker-name">' + esc(wi.full) + '</span>'
        + '<span class="am-mono">' + esc(t.model || sess.model) + (t.effort ? ' · ' + esc(t.effort) : '') + '</span></div>'
        + '<div class="am-exec-col">' + traceHtml + replyHtml + '</div></div>';

      return '<div class="am-round">' + promptHtml + execHtml + '</div>';
    }).join('');

    var tKeyNow = sess.session_id + ':' + (latest ? latest.turn_id + ':' + (latest.events || []).length + ':' + latest.status : '');
    if (amState.autoFollow && tKeyNow !== amState.lastTurnKey) {
      amState.lastTurnKey = tKeyNow;
      var scroller = document.getElementById('amFeedScroll');
      if (scroller) scroller.scrollTop = scroller.scrollHeight;
    }
  }

  async function pollOnce() {
    if (amState.inFlight) return;
    amState.inFlight = true;
    try {
      var qs = amState.lastFingerprint ? '?fingerprint=' + encodeURIComponent(amState.lastFingerprint) : '';
      var resp = await fetch('/api/agent-monitor/state' + qs, { cache: 'no-store' });
      if (!resp.ok) throw new Error('HTTP ' + resp.status);
      var json = await resp.json();
      if (json.fingerprint) amState.lastFingerprint = json.fingerprint;
      if (json.changed !== false) {
        amState.data = json;
        render();
      }
      setLivePill(true, '实时同步');
    } catch (e) {
      setLivePill(false, '重连中');
    } finally {
      amState.inFlight = false;
    }
  }

  function wireEventsOnce() {
    if (wireEventsOnce._done) return;
    wireEventsOnce._done = true;
    var searchEl = document.getElementById('amSearch');
    if (searchEl) {
      searchEl.oninput = function () {
        amState.searchQuery = searchEl.value;
        render();
      };
    }
    var followBtn = document.getElementById('amFollowBtn');
    if (followBtn) {
      followBtn.onclick = function () {
        amState.autoFollow = !amState.autoFollow;
        render();
      };
    }
    var refreshBtn = document.getElementById('amRefreshBtn');
    if (refreshBtn) {
      refreshBtn.onclick = function () {
        amState.lastFingerprint = '';
        pollOnce();
      };
    }
  }

  function stopAgentMonitorPoll() {
    if (amState.pollTimer) {
      clearInterval(amState.pollTimer);
      amState.pollTimer = null;
    }
  }

  function initAgentMonitorPage() {
    wireEventsOnce();
    stopAgentMonitorPoll();
    pollOnce();
    amState.pollTimer = setInterval(pollOnce, 1200);
  }

  window.initAgentMonitorPage = initAgentMonitorPage;
  window.stopAgentMonitorPoll = stopAgentMonitorPoll;
})();
