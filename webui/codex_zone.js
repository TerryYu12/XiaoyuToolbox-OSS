/**
 * 小宇工具箱 · OpenAI 专区与账号矩阵切换器 (Codex Switcher)
 * 从 app.js 拆分出来的独立专区脚本，暴露 window.initCodexPage 等入口。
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

  let _lastCodexStatus = null;
  let _lastCodexQuota = null;

  function initCodexPage() {
    if (!initCodexPage._done) {
      initCodexPage._done = true;
      const btnRefresh = document.getElementById('btnCodexRefresh');
      if (btnRefresh) btnRefresh.addEventListener('click', () => fetchCodexStatus());

      const btnSaveCurrent = document.getElementById('btnCodexSaveCurrent');
      if (btnSaveCurrent) btnSaveCurrent.addEventListener('click', () => window.saveCurrentCodexPrompt());

      const btnSaveActiveInline = document.getElementById('btnCodexSaveActiveInline');
      if (btnSaveActiveInline) btnSaveActiveInline.addEventListener('click', () => window.saveCurrentCodexPrompt());

      const btnOpenAddModal = document.getElementById('btnCodexOpenAddModal');
      if (btnOpenAddModal) btnOpenAddModal.addEventListener('click', () => window.openCodexModal());

      const btnCloseModal = document.getElementById('btnCloseCodexModal');
      if (btnCloseModal) btnCloseModal.addEventListener('click', () => window.closeCodexModal());

      const btnCancelModal = document.getElementById('btnCancelCodexModal');
      if (btnCancelModal) btnCancelModal.addEventListener('click', () => window.closeCodexModal());

      const btnSubmitModal = document.getElementById('btnSubmitCodexModal');
      if (btnSubmitModal) btnSubmitModal.addEventListener('click', () => submitCodexModal());

      const btnFillCurrent = document.getElementById('btnCodexFillFromCurrent');
      if (btnFillCurrent) btnFillCurrent.addEventListener('click', () => fillCodexModalFromCurrent());

      const btnVerifyRt = document.getElementById('btnCodexVerifyRt');
      const rtInput = document.getElementById('modalCodexRtInput');
      async function verifyAndExchangeCodexRt() {
        if (!rtInput) return;
        const rt = rtInput.value.trim();
        if (!rt) {
          alert('请先粘贴 OpenAI 刷新令牌 (RT)！');
          return;
        }
        if (btnVerifyRt) {
          btnVerifyRt.disabled = true;
          btnVerifyRt.innerHTML = '<i class="ph ph-spinner ph-spin"></i> 换取中…';
        }
        try {
          const resp = await fetch('/api/codex/exchange_rt', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ rt })
          });
          const ret = await resp.json();
          if (ret.ok) {
            const authEl = document.getElementById('modalCodexAuthContent');
            if (authEl) {
              authEl.value = ret.auth_content;
              updateCodexModalParsedPreview(ret.auth_content);
            }
            const nameInput = document.getElementById('modalCodexName');
            if (nameInput && !nameInput.value.trim() && ret.email) {
              nameInput.value = ret.email.split('@')[0];
            }
            alert(`Token 换取成功！已自动识别账号：${ret.email} (${(ret.plan_type || 'Plus').toUpperCase()})`);
          } else {
            alert('RT 换取失败: ' + (ret.error || '未知错误'));
          }
        } catch (e) {
          alert('换取请求异常: ' + e.message);
        } finally {
          if (btnVerifyRt) {
            btnVerifyRt.disabled = false;
            btnVerifyRt.innerHTML = '<i class="ph ph-check"></i> 识别并换取';
          }
        }
      }
      if (btnVerifyRt) btnVerifyRt.addEventListener('click', verifyAndExchangeCodexRt);
      if (rtInput) {
        rtInput.addEventListener('keydown', (e) => {
          if (e.key === 'Enter') {
            e.preventDefault();
            verifyAndExchangeCodexRt();
          }
        });
      }

      const fileInput = document.getElementById('modalCodexFileInput');
      if (fileInput) {
        fileInput.addEventListener('change', (e) => {
          const file = e.target.files && e.target.files[0];
          if (file) {
            const reader = new FileReader();
            reader.onload = (evt) => {
              const text = evt.target.result;
              const authEl = document.getElementById('modalCodexAuthContent');
              if (authEl) {
                authEl.value = text;
                updateCodexModalParsedPreview(text);
              }
            };
            reader.readAsText(file);
          }
        });
      }

      const authContentEl = document.getElementById('modalCodexAuthContent');
      if (authContentEl) {
        authContentEl.addEventListener('input', () => {
          updateCodexModalParsedPreview(authContentEl.value);
        });
      }

      function setupCodexPromptCopy(btnId, textId) {
        const btn = document.getElementById(btnId);
        const textEl = document.getElementById(textId);
        if (!btn || !textEl) return;

        const doCopy = async () => {
          const text = (textEl.innerText || textEl.textContent || '').trim();
          if (!text) return;
          let ok = false;
          try {
            if (navigator.clipboard && navigator.clipboard.writeText) {
              await navigator.clipboard.writeText(text);
              ok = true;
            }
          } catch (_) {}
          if (!ok) {
            try {
              const ta = document.createElement('textarea');
              ta.value = text;
              ta.style.position = 'fixed';
              ta.style.opacity = '0';
              document.body.appendChild(ta);
              ta.select();
              document.execCommand('copy');
              document.body.removeChild(ta);
              ok = true;
            } catch (_) {}
          }
          if (ok) {
            const oldHtml = btn.innerHTML;
            btn.innerHTML = '<i class="ph ph-check" style="color:#10b981;"></i><span style="color:#10b981;font-weight:600;">已复制！</span>';
            const oldBorder = textEl.style.borderColor;
            textEl.style.borderColor = 'rgba(16,185,129,0.7)';
            setTimeout(() => {
              btn.innerHTML = oldHtml;
              textEl.style.borderColor = oldBorder;
            }, 1800);
          } else {
            alert('复制失败，请手动选中文本复制');
          }
        };

        btn.addEventListener('click', doCopy);
        textEl.addEventListener('click', doCopy);
      }

      setupCodexPromptCopy('btnCopyCodexPrompt1', 'codexPromptText1');
      setupCodexPromptCopy('btnCopyCodexPrompt2', 'codexPromptText2');
    }
    fetchCodexStatus();
  }

  function updateCodexModalParsedPreview(text) {
    const card = document.getElementById('modalCodexParsedCard');
    const emailEl = document.getElementById('modalParsedEmail');
    const idEl = document.getElementById('modalParsedId');
    if (!card) return;
    if (!text || !text.trim()) {
      card.style.display = 'none';
      return;
    }
    try {
      const data = JSON.parse(text.trim());
      const tokens = data.tokens || {};
      let email = tokens.account_email || '未知邮箱';
      if (tokens.id_token) {
        const parts = tokens.id_token.split('.');
        if (parts.length >= 2) {
          try {
            const payload = JSON.parse(atob(parts[1].replace(/-/g, '+').replace(/_/g, '/')));
            if (payload.email) email = payload.email;
          } catch (_) {}
        }
      }
      const accId = tokens.account_id || '--';
      if (emailEl) emailEl.textContent = email;
      if (idEl) idEl.textContent = accId;
      card.style.display = 'block';

      const nameInput = document.getElementById('modalCodexName');
      if (nameInput && !nameInput.value.trim() && email && email !== '未知邮箱') {
        nameInput.value = email.split('@')[0];
      }
    } catch (_) {
      card.style.display = 'none';
    }
  }

  async function fillCodexModalFromCurrent() {
    try {
      const res = await fetch('/api/codex/status');
      if (!res.ok) return;
      const data = await res.json();
      if (!data.current_active || !data.current_active.email || data.current_active.email === '未知邮箱') {
        alert('当前客户端未检测到有效的已登录账号，请先在 Codex Desktop 登录！');
        return;
      }
      const authEl = document.getElementById('modalCodexAuthContent');
      const nameInput = document.getElementById('modalCodexName');
      if (nameInput && !nameInput.value.trim()) {
        nameInput.value = data.current_active.email.split('@')[0] || '当前账号';
      }
      if (authEl) {
        authEl.placeholder = '（将自动从当前客户端凭据提取）';
        authEl.value = JSON.stringify({
          auth_mode: 'chatgpt',
          tokens: {
            account_id: data.current_active.account_id,
            account_email: data.current_active.email
          },
          _notice: '点击保存将直接同步当前客户端完整凭据'
        }, null, 2);
        updateCodexModalParsedPreview(authEl.value);
      }
    } catch (e) {
      alert('读取当前登录态失败: ' + e.message);
    }
  }

  window.openCodexModal = function(profile) {
    const overlay = document.getElementById('codexModalOverlay');
    const titleEl = document.getElementById('codexModalTitle');
    const idEl = document.getElementById('modalCodexProfileId');
    const nameEl = document.getElementById('modalCodexName');
    const authEl = document.getElementById('modalCodexAuthContent');
    const rtInput = document.getElementById('modalCodexRtInput');
    const card = document.getElementById('modalCodexParsedCard');
    const btnDelModal = document.getElementById('btnDeleteFromModal');

    if (!overlay) return;
    if (rtInput) rtInput.value = '';
    if (profile) {
      if (titleEl) titleEl.innerHTML = '<i class="ph ph-note-pencil" style="margin-right:6px;"></i>编辑 Codex 预设账号';
      if (idEl) idEl.value = profile.id || '';
      if (nameEl) nameEl.value = profile.name || '';
      if (authEl) authEl.value = profile.authContents || '';
      updateCodexModalParsedPreview(profile.authContents || '');
      if (btnDelModal) {
        btnDelModal.style.display = 'inline-flex';
        btnDelModal.onclick = () => {
          window.closeCodexModal();
          window.deleteCodexProfile(profile.id, encodeURIComponent(profile.name));
        };
      }
    } else {
      if (titleEl) titleEl.innerHTML = '<i class="ph ph-user-plus" style="margin-right:6px;"></i>添加 Codex 预设账号';
      if (idEl) idEl.value = '';
      if (nameEl) nameEl.value = '';
      if (authEl) authEl.value = '';
      if (card) card.style.display = 'none';
      if (btnDelModal) btnDelModal.style.display = 'none';
    }
    overlay.style.display = 'flex';
  };

  window.openCodexModalById = function(profileId) {
    const profiles = (_lastCodexStatus && _lastCodexStatus.profiles) || [];
    const target = profiles.find(p => p.id === profileId);
    if (target) {
      window.openCodexModal(target);
    }
  };

  window.closeCodexModal = function() {
    const overlay = document.getElementById('codexModalOverlay');
    if (overlay) overlay.style.display = 'none';
  };

  async function submitCodexModal() {
    const idEl = document.getElementById('modalCodexProfileId');
    const nameEl = document.getElementById('modalCodexName');
    const authEl = document.getElementById('modalCodexAuthContent');
    const name = nameEl ? nameEl.value.trim() : '';
    const auth = authEl ? authEl.value.trim() : '';
    const profileId = idEl ? idEl.value.trim() : '';

    if (!name) {
      alert('请输入预设名称！');
      return;
    }

    if (auth.includes('_notice') && !profileId) {
      window.closeCodexModal();
      window.saveCurrentCodexPrompt(name);
      return;
    }

    if (!auth) {
      alert('请输入或导入 auth.json 凭据内容！');
      return;
    }

    try {
      const resp = await fetch('/api/codex/profile/save', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          id: profileId || undefined,
          name: name,
          auth_content: auth
        })
      });
      const ret = await resp.json();
      if (ret.ok) {
        window.closeCodexModal();
        const resEl = document.getElementById('codexSwitchResult');
        if (resEl) resEl.innerHTML = `<span style="color:#10b981;"><i class="ph ph-check-circle"></i> ${ret.message || '保存成功'}</span>`;
        fetchCodexStatus();
      } else {
        alert('保存失败: ' + (ret.error || '未知错误'));
      }
    } catch (e) {
      alert('保存异常: ' + e.message);
    }
  }

  window.saveCurrentCodexPrompt = async function(prefilledName) {
    const curr = _lastCodexStatus && _lastCodexStatus.current_active;
    const defaultName = prefilledName || (curr && curr.email && curr.email !== '未知邮箱' ? curr.email.split('@')[0] : '我的账号');
    const name = prompt('请输入新预设名称（将当前客户端已登录态保存至预设矩阵）：', defaultName);
    if (!name || !name.trim()) return;

    const resEl = document.getElementById('codexSwitchResult');
    if (resEl) resEl.innerHTML = '<span style="color:#339cff;"><i class="ph ph-spinner ph-spin"></i> 正在读取并保存当前客户端凭据...</span>';
    try {
      const resp = await fetch('/api/codex/save_current', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: name.trim() })
      });
      const ret = await resp.json();
      if (ret.ok) {
        if (resEl) resEl.innerHTML = `<span style="color:#10b981;"><i class="ph ph-check-circle"></i> ${ret.message}</span>`;
        fetchCodexStatus();
      } else {
        if (resEl) resEl.innerHTML = `<span style="color:#ef4444;"><i class="ph ph-warning"></i> 保存失败: ${ret.error || '未知错误'}</span>`;
      }
    } catch (e) {
      if (resEl) resEl.innerHTML = `<span style="color:#ef4444;"><i class="ph ph-warning"></i> 请求异常: ${e.message}</span>`;
    }
  };

  window.deleteCodexProfile = async function(profileId, encodedName) {
    const name = decodeURIComponent(encodedName || '');
    if (!confirm(`确认从账号矩阵中删除预设「${name || profileId}」吗？`)) {
      return;
    }
    const resEl = document.getElementById('codexSwitchResult');
    try {
      const resp = await fetch('/api/codex/profile/delete', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: profileId })
      });
      const ret = await resp.json();
      if (ret.ok) {
        if (resEl) resEl.innerHTML = `<span style="color:#10b981;"><i class="ph ph-check-circle"></i> ${ret.message || '已删除'}</span>`;
        fetchCodexStatus();
      } else {
        alert('删除失败: ' + (ret.error || '未知错误'));
      }
    } catch (e) {
      alert('删除异常: ' + e.message);
    }
  };

  window.moveCodexProfile = async function(profileId, direction) {
    const resEl = document.getElementById('codexSwitchResult');
    try {
      const resp = await fetch('/api/codex/profile/move', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: profileId, direction })
      });
      const ret = await resp.json();
      if (ret.ok) {
        fetchCodexStatus();
      } else {
        if (resEl) resEl.innerHTML = `<span style="color:#ef4444;"><i class="ph ph-warning"></i> 排序调整失败: ${ret.error || '未知错误'}</span>`;
      }
    } catch (e) {
      if (resEl) resEl.innerHTML = `<span style="color:#ef4444;"><i class="ph ph-warning"></i> 请求异常: ${e.message}</span>`;
    }
  };

  window.reorderCodexProfiles = async function(orderIds) {
    const resEl = document.getElementById('codexSwitchResult');
    try {
      const resp = await fetch('/api/codex/reorder', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ order: orderIds })
      });
      const ret = await resp.json();
      if (ret.ok) {
        if (resEl) resEl.innerHTML = `<span style="color:#10b981;"><i class="ph ph-check-circle"></i> 排序已更新并保存</span>`;
        fetchCodexStatus();
      } else {
        if (resEl) resEl.innerHTML = `<span style="color:#ef4444;"><i class="ph ph-warning"></i> 保存排序失败: ${ret.error || '未知错误'}</span>`;
      }
    } catch (e) {
      if (resEl) resEl.innerHTML = `<span style="color:#ef4444;"><i class="ph ph-warning"></i> 保存排序异常: ${e.message}</span>`;
    }
  };

  async function fetchCodexStatus() {
    try {
      const res = await fetch('/api/codex/status');
      if (!res.ok) return;
      const data = await res.json();
      _lastCodexStatus = data;
      renderCodexStatus(data);
      fetchCodexQuota();
    } catch (e) {
      console.error('fetchCodexStatus error:', e);
    }
  }

  async function fetchCodexQuota() {
    try {
      const res = await fetch('/api/codex/quota');
      if (!res.ok) return;
      const data = await res.json();
      _lastCodexQuota = data;
      renderCodexQuota(data);
    } catch (e) {
      console.error('fetchCodexQuota error:', e);
    }
  }

  function renderCodexQuota(quota) {
    const grid = document.getElementById('codexQuotaBarsGrid');
    const statusTextEl = document.getElementById('codexQuotaStatusText');
    const planBadge = document.getElementById('codexPlanBadge');
    if (!grid) return;

    if (!quota || !quota.ok) {
      if (statusTextEl) statusTextEl.innerHTML = '<span style="color:#eab308;">官方配额未连接</span>';
      grid.innerHTML = '<div style="padding:14px;text-align:center;font-size:13px;opacity:0.6;grid-column:1/-1;">暂未获取到 OpenAI 官方配额数据（请检查网络或点击右上角刷新）</div>';
      if (planBadge) planBadge.style.display = 'none';
      return;
    }

    if (planBadge) {
      planBadge.style.display = 'inline-flex';
      planBadge.textContent = (quota.plan_type || 'Plus').toUpperCase();
    }
    if (statusTextEl) statusTextEl.innerHTML = `<span style="color:#10b981;">● 实时在线 (${quota.updated_at || '就绪'})</span>`;

    const prim = quota.primary_window || {};
    const sec = quota.secondary_window || {};

    function formatReset(secCount, resetAt) {
      if (secCount && secCount > 0) {
        const hours = Math.floor(secCount / 3600);
        const mins = Math.floor((secCount % 3600) / 60);
        if (hours > 0) return `约 ${hours} 小时 ${mins} 分后重置`;
        return `约 ${mins} 分钟后重置`;
      }
      if (resetAt) {
        const diff = Math.round((resetAt * 1000 - Date.now()) / 1000);
        if (diff > 0) {
          const hours = Math.floor(diff / 3600);
          const mins = Math.floor((diff % 3600) / 60);
          if (hours > 0) return `约 ${hours} 小时 ${mins} 分后重置`;
          return `约 ${mins} 分钟后重置`;
        }
      }
      return '就绪';
    }

    function renderWindowCard(title, iconColor, desc, usedPct, resetHint) {
      const used = Math.max(0, Math.min(100, Math.round(usedPct || 0)));
      const remaining = 100 - used;
      let barColor = '#10b981';
      if (used >= 80) barColor = '#ef4444';
      else if (used >= 50) barColor = '#f59e0b';

      return `
        <div style="background:rgba(255,255,255,0.02);border:1px solid var(--border-color, rgba(255,255,255,0.06));border-radius:8px;padding:12px 14px;">
          <div style="font-size:13.5px;font-weight:600;display:flex;align-items:center;justify-content:space-between;margin-bottom:4px;">
            <div style="display:flex;align-items:center;gap:6px;">
              <i class="ph ph-sparkle" style="color:${iconColor};"></i> ${escapeHtml(title)}
            </div>
            <span style="font-size:11.5px;opacity:0.75;font-weight:normal;">剩余 ${remaining}%</span>
          </div>
          <div style="font-size:11.5px;opacity:0.65;margin-bottom:8px;">${escapeHtml(desc)}</div>
          <div style="margin-top:8px;">
            <div style="display:flex;justify-content:space-between;align-items:center;font-size:12px;margin-bottom:4px;">
              <span>已用: <strong>${used}%</strong> <span style="opacity:0.65;font-size:11px;">(${escapeHtml(resetHint)})</span></span>
              <strong style="color:${barColor};font-size:13px;">${used}%</strong>
            </div>
            <div style="background:rgba(255,255,255,0.08);border-radius:999px;height:7px;overflow:hidden;">
              <div style="background:${barColor};width:${used}%;height:100%;border-radius:999px;transition:width 0.3s ease;"></div>
            </div>
          </div>
        </div>
      `;
    }

    const primReset = formatReset(prim.reset_after_seconds, prim.reset_at);
    const secReset = formatReset(sec.reset_after_seconds, sec.reset_at);

    grid.innerHTML = `
      ${renderWindowCard('5 小时会话窗口 (Primary Window)', '#10b981', '官方 5 小时高频突发并发额度，耗尽后进入短暂冷却', prim.used_percent, primReset)}
      ${renderWindowCard('7 天周度额度 (Weekly Window)', '#3b82f6', '周度总体配额消耗进度，每周滚动重置', sec.used_percent, secReset)}
    `;
  }

  window.refreshCodexToken = async function(profileId) {
    const resEl = document.getElementById('codexSwitchResult');
    if (resEl) resEl.innerHTML = '<span style="color:#339cff;"><i class="ph ph-spinner ph-spin"></i> 正在向 OpenAI 请求轮换刷新 Token...</span>';
    try {
      const resp = await fetch('/api/codex/refresh_token', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: profileId })
      });
      const ret = await resp.json();
      if (ret.ok) {
        if (resEl) resEl.innerHTML = `<span style="color:#10b981;"><i class="ph ph-check-circle"></i> ${ret.message || 'Token 续期成功'}</span>`;
        fetchCodexStatus();
      } else {
        alert('续期失败: ' + (ret.error || '未知错误'));
      }
    } catch (e) {
      alert('续期请求异常: ' + e.message);
    }
  };

  function renderCodexStatus(data) {
    if (!data || !data.ok) return;
    const act = data.current_active || {};
    const emailEl = document.getElementById('codexActiveEmail');
    const idEl = document.getElementById('codexActiveId');
    const expEl = document.getElementById('codexActiveTokenExp');
    const refEl = document.getElementById('codexActiveRefresh');
    const badgeEl = document.getElementById('codexActiveBadge');

    const hasActiveLogin = act.email && act.email !== '未知邮箱';

    if (emailEl) emailEl.textContent = hasActiveLogin ? act.email : '未检测到登录态';
    if (idEl) idEl.textContent = act.account_id || '--';
    if (badgeEl) {
      if (hasActiveLogin) {
        badgeEl.textContent = '活跃中';
        badgeEl.className = 'hud-badge online';
      } else {
        badgeEl.textContent = '未登录';
        badgeEl.className = 'hud-badge offline';
      }
    }

    if (expEl) {
      if (act.has_refresh) {
        if (act.exp_minutes != null && act.exp_minutes > 0) {
          expEl.innerHTML = `<span style="color:#10b981;">有效 (剩余 ${act.exp_minutes} 分钟 · 支持 RT 续期)</span>`;
        } else {
          expEl.innerHTML = `<span style="color:#10b981;">支持 RT 续期 <span style="opacity:0.8;font-size:12px;">(点击表格「续期」即可刷新)</span></span>`;
        }
      } else if (act.exp_minutes != null) {
        if (act.exp_minutes > 0) {
          expEl.innerHTML = `<span style="color:#eab308;">短期有效 (剩余 ${act.exp_minutes} 分钟 · 无 RT)</span>`;
        } else {
          expEl.innerHTML = `<span style="color:#ef4444;">已过期 (${Math.abs(act.exp_minutes)} 分钟前)</span>`;
        }
      } else {
        expEl.textContent = '--';
      }
    }
    if (refEl) {
      refEl.innerHTML = act.has_refresh ? '<span style="color:#10b981;">● 正常 (已具备 RT，支持自动续期)</span>' : '<span style="color:#eab308;">无 RT (仅 Access Token)</span>';
    }

    if (data.active_quota) {
      renderCodexQuota(data.active_quota);
    }

    const profiles = data.profiles || [];
    const countEl = document.getElementById('codexMatrixCount');
    if (countEl) countEl.textContent = `共 ${profiles.length} 个预设`;

    const quickList = document.getElementById('codexQuickSwitchList');
    if (quickList) {
      if (profiles.length === 0) {
        quickList.innerHTML = `
          <div style="font-size:13px;opacity:0.6;padding:16px;text-align:center;">
            暂无已存账号预设。<br>点击右上角「<strong>存当前登录为预设</strong>」或「<strong>添加预设账号</strong>」即可开始使用。
          </div>
        `;
      } else {
        quickList.innerHTML = profiles.map((p, i) => {
          const info = p.info || {};
          const isAct = p.is_active;
          const emailText = info.email && info.email !== '未知邮箱' ? info.email : (p.id || '');
          const quotaPill = (isAct && _lastCodexQuota && _lastCodexQuota.ok && _lastCodexQuota.primary_window)
            ? `<span style="font-size:10.5px;background:rgba(16,185,129,0.2);color:#10b981;padding:1px 6px;border-radius:4px;flex-shrink:0;">5h剩 ${100 - (_lastCodexQuota.primary_window.used_percent || 0)}%</span>`
            : '';
          return `
            <div style="display:flex;justify-content:space-between;align-items:center;padding:9px 12px;background:${isAct ? 'rgba(51,156,255,0.12)' : 'rgba(255,255,255,0.04)'};border:1px solid ${isAct ? 'rgba(51,156,255,0.35)' : 'rgba(255,255,255,0.1)'};border-radius:8px;transition:all 0.15s;" onmouseover="if(!${isAct}){this.style.borderColor='rgba(51,156,255,0.5)';this.style.background='rgba(51,156,255,0.06)'}" onmouseout="if(!${isAct}){this.style.borderColor='rgba(255,255,255,0.1)';this.style.background='rgba(255,255,255,0.04)'}">
              <div style="display:flex;align-items:center;gap:10px;cursor:pointer;flex:1;min-width:0;" onclick="${isAct ? '' : `window.switchCodexTo('${p.id}')`}">
                <i class="ph ${isAct ? 'ph-user-check' : 'ph-user'}" style="color:${isAct ? '#339cff' : 'inherit'};font-size:18px;flex-shrink:0;"></i>
                <div style="display:flex;flex-direction:column;min-width:0;">
                  <div style="display:flex;align-items:center;gap:6px;">
                    <strong style="font-size:13.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${escapeHtml(p.name)}</strong>
                    ${isAct ? '<span style="font-size:10.5px;opacity:0.85;background:rgba(51,156,255,0.25);color:#339cff;padding:1px 6px;border-radius:4px;flex-shrink:0;">当前使用中</span>' : ''}
                    ${quotaPill}
                  </div>
                  <span style="font-size:11.5px;opacity:0.75;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${escapeHtml(emailText)}</span>
                </div>
              </div>
              <div style="display:flex;align-items:center;gap:4px;flex-shrink:0;margin-left:8px;">
                ${isAct ? '' : `<button class="btn-ghost sm" onclick="window.switchCodexTo('${p.id}')" title="一键切换到此账号"><i class="ph ph-lightning"></i> 切换</button>`}
                <button class="btn-ghost sm" onclick="event.stopPropagation();window.moveCodexProfile('${p.id}', 'up')" title="上移排序" ${i === 0 ? 'disabled style="opacity:0.25;cursor:not-allowed;"' : ''}><i class="ph ph-caret-up"></i></button>
                <button class="btn-ghost sm" onclick="event.stopPropagation();window.moveCodexProfile('${p.id}', 'down')" title="下移排序" ${i === profiles.length - 1 ? 'disabled style="opacity:0.25;cursor:not-allowed;"' : ''}><i class="ph ph-caret-down"></i></button>
                <button class="btn-ghost sm" style="color:#ef4444;" onclick="event.stopPropagation();window.deleteCodexProfile('${p.id}', '${encodeURIComponent(p.name)}')" title="从矩阵删除此账号"><i class="ph ph-trash"></i></button>
              </div>
            </div>
          `;
        }).join('');
      }
    }

    const tbody = document.getElementById('codexProfilesBody');
    if (tbody) {
      if (profiles.length === 0) {
        tbody.innerHTML = '<tr><td colspan="7" style="padding:16px;text-align:center;opacity:0.6;">暂无已登记账号预设，点击右上角即可添加</td></tr>';
      } else {
        tbody.innerHTML = profiles.map((p, i) => {
          const info = p.info || {};
          const isAct = p.is_active;
          const statusBadge = isAct
            ? '<span style="background:rgba(16,185,129,0.2);color:#10b981;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600;">当前使用</span>'
            : '<span style="background:rgba(255,255,255,0.06);opacity:0.6;padding:2px 8px;border-radius:999px;font-size:11px;">备用</span>';
          let expText = '--';
          if (info.exp_minutes != null) {
            expText = info.exp_minutes > 0 ? `剩 ${info.exp_minutes} 分钟` : `<span style="color:#ef4444;">已过期</span>`;
          }
          if (info.has_refresh) {
            expText += ' <span style="color:#10b981;font-size:10.5px;">(有RT)</span>';
          }
          const emailDisplay = info.email && info.email !== '未知邮箱' ? info.email : '--';
          const accIdDisplay = info.account_id && info.account_id !== '未知ID'
            ? (info.account_id.length > 13 ? info.account_id.slice(0, 13) + '...' : info.account_id)
            : '--';

          return `
            <tr draggable="true" data-profile-id="${p.id}" style="border-bottom:1px solid rgba(255,255,255,0.04);background:${isAct ? 'rgba(51,156,255,0.04)' : 'transparent'};transition:background 0.15s;">
              <td style="padding:10px;white-space:nowrap;">
                <span style="cursor:grab;display:inline-flex;align-items:center;padding:2px;opacity:0.6;margin-right:4px;" title="按住拖拽排序"><i class="ph ph-dots-six-vertical" style="font-size:15px;"></i></span>
                <button class="btn-ghost sm" onclick="window.moveCodexProfile('${p.id}', 'up')" title="上移" ${i === 0 ? 'disabled style="opacity:0.25;cursor:not-allowed;"' : ''}><i class="ph ph-arrow-up"></i></button>
                <button class="btn-ghost sm" onclick="window.moveCodexProfile('${p.id}', 'down')" title="下移" ${i === profiles.length - 1 ? 'disabled style="opacity:0.25;cursor:not-allowed;"' : ''}><i class="ph ph-arrow-down"></i></button>
                <button class="btn-ghost sm" onclick="window.moveCodexProfile('${p.id}', 'top')" title="置顶" ${i === 0 ? 'disabled style="opacity:0.25;cursor:not-allowed;"' : ''}><i class="ph ph-arrow-fat-line-up"></i></button>
              </td>
              <td style="padding:10px;">${statusBadge}</td>
              <td style="padding:10px;font-weight:600;">${escapeHtml(p.name || p.id)}</td>
              <td style="padding:10px;">${escapeHtml(emailDisplay)}</td>
              <td style="padding:10px;"><code style="font-size:11px;opacity:0.8;">${escapeHtml(accIdDisplay)}</code></td>
              <td style="padding:10px;">${expText}</td>
              <td style="padding:10px;text-align:right;white-space:nowrap;">
                ${isAct ? '<span style="font-size:12px;opacity:0.5;margin-right:8px;">生效中</span>' : `<button class="btn-ghost sm" onclick="window.switchCodexTo('${p.id}')" style="margin-right:6px;"><i class="ph ph-lightning"></i> 切换</button>`}
                ${info.has_refresh ? `<button class="btn-ghost sm" onclick="window.refreshCodexToken('${p.id}')" title="用 RT 换取最新 Token" style="margin-right:6px;"><i class="ph ph-arrows-clockwise"></i> 续期</button>` : ''}
                <button class="btn-ghost sm" onclick="window.openCodexModalById('${p.id}')" title="编辑预设" style="margin-right:6px;"><i class="ph ph-note-pencil"></i> 编辑</button>
                <button class="btn-ghost sm" style="color:#ef4444;" onclick="window.deleteCodexProfile('${p.id}', '${encodeURIComponent(p.name)}')"><i class="ph ph-trash"></i> 删除</button>
              </td>
            </tr>
          `;
        }).join('');
        initCodexTableDragAndDrop(tbody);
      }
    }
  }

  function initCodexTableDragAndDrop(tbody) {
    let draggedRow = null;
    const rows = tbody.querySelectorAll('tr[draggable="true"]');
    rows.forEach(row => {
      row.addEventListener('dragstart', (e) => {
        draggedRow = row;
        e.dataTransfer.effectAllowed = 'move';
        e.dataTransfer.setData('text/plain', row.getAttribute('data-profile-id') || '');
        row.style.opacity = '0.4';
      });
      row.addEventListener('dragover', (e) => {
        e.preventDefault();
        e.dataTransfer.dropEffect = 'move';
        row.style.outline = '2px dashed #339cff';
      });
      row.addEventListener('dragleave', () => {
        row.style.outline = '';
      });
      row.addEventListener('drop', (e) => {
        e.preventDefault();
        row.style.outline = '';
        if (draggedRow && draggedRow !== row) {
          const allRows = Array.from(tbody.querySelectorAll('tr[draggable="true"]'));
          const fromIdx = allRows.indexOf(draggedRow);
          const toIdx = allRows.indexOf(row);
          if (fromIdx > -1 && toIdx > -1) {
            const profileIds = allRows.map(r => r.getAttribute('data-profile-id'));
            const movedId = profileIds.splice(fromIdx, 1)[0];
            profileIds.splice(toIdx, 0, movedId);
            window.reorderCodexProfiles(profileIds);
          }
        }
      });
      row.addEventListener('dragend', () => {
        row.style.opacity = '1';
        rows.forEach(r => r.style.outline = '');
        draggedRow = null;
      });
    });
  }

  window.switchCodexTo = async function(target) {
    const resEl = document.getElementById('codexSwitchResult');
    if (resEl) resEl.innerHTML = '<span style="color:#339cff;"><i class="ph ph-spinner ph-spin"></i> 正在安全切换并重启客户端...</span>';
    try {
      const resp = await fetch('/api/codex/switch', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ target })
      });
      const ret = await resp.json();
      if (ret.ok) {
        if (resEl) resEl.innerHTML = `<span style="color:#10b981;"><i class="ph ph-check-circle"></i> ${ret.message}</span>`;
        fetchCodexStatus();
      } else {
        if (resEl) resEl.innerHTML = `<span style="color:#ef4444;"><i class="ph ph-warning"></i> 切换失败: ${ret.error || '未知错误'}</span>`;
      }
    } catch (e) {
      if (resEl) resEl.innerHTML = `<span style="color:#ef4444;"><i class="ph ph-warning"></i> 切换请求异常: ${e.message}</span>`;
    }
  };

  window.initCodexPage = initCodexPage;
  window.initCodexTableDragAndDrop = initCodexTableDragAndDrop;
})();
