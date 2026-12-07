/* =====================================================================
   DrimeSync Web UI
   Synology DSM 7 inspired single page app (vanilla ES2020, no deps).
   ===================================================================== */

'use strict';

var API_BASE = '/api';
var SECTION_POLL_MS = 15000;
var LOG_POLL_MS = 3000;
var MANIFEST_PAGE_SIZE = 200;

var state = {
  authenticated: false,
  username: '',
  section: 'dashboard',
  status: null,
  jobs: [],
  jobNames: {},
  runs: [],
  runsFilterJob: '',
  runsFilterStatus: '',
  settings: null,
  tickTimer: null,
  logTimer: null,
  logRunId: null
};

var SECTION_TITLES = {
  dashboard: '概況',
  jobs: '備份工作',
  runs: '執行紀錄',
  settings: '設定'
};

var STATUS_TEXT = {
  success: '成功',
  failed: '失敗',
  running: '執行中',
  stopping: '停止中',
  queued: '已排隊',
  cancelled: '已取消'
};

var TRIGGER_TEXT = {
  manual: '手動',
  schedule: '排程',
  startup: '服務啟動'
};

var ACTION_TEXT = {
  backup: '備份',
  restore: '還原'
};

var MODE_TEXT = {
  copy: '只複製',
  mirror: '鏡像'
};

var DUP_TEXT = {
  replace: '覆蓋',
  skip: '略過',
  rename: '重新命名'
};

var FILE_STATUS_TEXT = {
  uploaded: '已上傳',
  failed: '失敗',
  skipped: '已略過',
  pending: '等待中'
};

/* ---------------------------------------------------------------------
   Small DOM helpers
   ------------------------------------------------------------------- */

function $(selector, root) {
  return (root || document).querySelector(selector);
}

function $$(selector, root) {
  return Array.prototype.slice.call((root || document).querySelectorAll(selector));
}

function byId(id) {
  return document.getElementById(id);
}

function append(parent, children) {
  if (children === null || children === undefined) return;
  var list = Array.isArray(children) ? children : [children];
  list.forEach(function (child) {
    if (child === null || child === undefined || child === false) return;
    if (child.nodeType) {
      parent.appendChild(child);
    } else {
      parent.appendChild(document.createTextNode(String(child)));
    }
  });
}

/* Build an element.  Text is always inserted as textContent so that
   server supplied strings can never inject markup. */
function h(tag, props, children) {
  var node = document.createElement(tag);
  if (props) {
    Object.keys(props).forEach(function (key) {
      var value = props[key];
      if (value === null || value === undefined || value === false) return;
      if (key === 'class') {
        node.className = value;
      } else if (key === 'text') {
        node.textContent = String(value);
      } else if (key === 'dataset') {
        Object.keys(value).forEach(function (name) {
          node.dataset[name] = value[name];
        });
      } else if (key.slice(0, 2) === 'on' && typeof value === 'function') {
        node.addEventListener(key.slice(2).toLowerCase(), value);
      } else if (value === true) {
        node.setAttribute(key, '');
      } else {
        node.setAttribute(key, String(value));
      }
    });
  }
  append(node, children);
  return node;
}

function icon(name, extraClass) {
  var svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('class', 'icon' + (extraClass ? ' ' + extraClass : ''));
  svg.setAttribute('aria-hidden', 'true');
  var use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
  use.setAttribute('href', '#' + name);
  use.setAttributeNS('http://www.w3.org/1999/xlink', 'xlink:href', '#' + name);
  svg.appendChild(use);
  return svg;
}

function clear(node) {
  while (node && node.firstChild) node.removeChild(node.firstChild);
}

function show(el, visible) {
  if (el) el.hidden = !visible;
}

/* ---------------------------------------------------------------------
   Formatting
   ------------------------------------------------------------------- */

function fmtBytes(value) {
  var num = Number(value);
  if (value === null || value === undefined || !isFinite(num) || num < 0) return '—';
  if (num === 0) return '0 B';
  var units = ['B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB'];
  var index = Math.min(Math.floor(Math.log(num) / Math.log(1024)), units.length - 1);
  var scaled = num / Math.pow(1024, index);
  if (index === 0) return Math.round(scaled) + ' B';
  return scaled.toFixed(scaled >= 100 ? 0 : 1) + ' ' + units[index];
}

function pad2(value) {
  return (value < 10 ? '0' : '') + value;
}

function fmtTime(timestamp) {
  if (timestamp === null || timestamp === undefined || timestamp === '') return '—';
  var seconds = Number(timestamp);
  if (!isFinite(seconds) || seconds <= 0) return '—';
  var date = new Date(seconds * 1000);
  return date.getFullYear() + '-' + pad2(date.getMonth() + 1) + '-' + pad2(date.getDate()) +
    ' ' + pad2(date.getHours()) + ':' + pad2(date.getMinutes()) + ':' + pad2(date.getSeconds());
}

function fmtDuration(startedAt, finishedAt, status) {
  var start = Number(startedAt);
  if (!startedAt || !isFinite(start) || start <= 0) return '—';
  var end = Number(finishedAt);
  if (!finishedAt || !isFinite(end) || end <= 0) {
    if (status === 'running') return '執行中';
    if (status === 'stopping') return '停止中';
    return '—';
  }
  var diff = Math.max(0, Math.round(end - start));
  if (diff < 60) return diff + ' 秒';
  var minutes = Math.floor(diff / 60);
  var seconds = diff % 60;
  if (minutes < 60) return minutes + ' 分 ' + seconds + ' 秒';
  var hours = Math.floor(minutes / 60);
  return hours + ' 小時 ' + (minutes % 60) + ' 分';
}

function fmtInterval(minutes) {
  var value = Number(minutes);
  if (!isFinite(value) || value <= 0) return '—';
  if (value % 1440 === 0) return '每 ' + (value / 1440) + ' 天';
  if (value % 60 === 0) return '每 ' + (value / 60) + ' 小時';
  return '每 ' + value + ' 分鐘';
}

function statusBadge(status) {
  var known = Object.prototype.hasOwnProperty.call(STATUS_TEXT, status);
  return h('span', { class: 'badge ' + (known ? 'badge-' + status : 'badge-neutral') },
    known ? STATUS_TEXT[status] : '未知');
}

/* ---------------------------------------------------------------------
   Toasts and confirmation dialog
   ------------------------------------------------------------------- */

function toast(message, kind) {
  var host = byId('toast-container');
  if (!host) return;
  var node = h('div', { class: 'toast' + (kind ? ' is-' + kind : ''), text: String(message) });
  host.appendChild(node);
  window.setTimeout(function () {
    if (node.parentNode) node.parentNode.removeChild(node);
  }, kind === 'error' ? 7000 : 4000);
}

function confirmDialog(message, options) {
  options = options || {};
  var modal = byId('confirm-modal');
  var okButton = byId('confirm-ok');
  var cancelButton = byId('confirm-cancel');
  var backdrop = $('.modal-backdrop', modal);
  return new Promise(function (resolve) {
    var settled = false;
    function finish(result) {
      if (settled) return;
      settled = true;
      modal.hidden = true;
      okButton.removeEventListener('click', onOk);
      cancelButton.removeEventListener('click', onCancel);
      backdrop.removeEventListener('click', onCancel);
      resolve(result);
    }
    function onOk() { finish(true); }
    function onCancel() { finish(false); }
    byId('confirm-title').textContent = options.title || '請確認';
    byId('confirm-message').textContent = String(message);
    okButton.textContent = options.okText || '確定';
    okButton.className = options.danger === false ? 'btn btn-primary' : 'btn btn-danger';
    okButton.addEventListener('click', onOk);
    cancelButton.addEventListener('click', onCancel);
    backdrop.addEventListener('click', onCancel);
    modal.hidden = false;
  });
}

/* ---------------------------------------------------------------------
   API helper
   ------------------------------------------------------------------- */

function ApiError(status, message) {
  this.name = 'ApiError';
  this.status = status;
  this.message = message || '操作失敗';
}
ApiError.prototype = Object.create(Error.prototype);
ApiError.prototype.constructor = ApiError;

function api(path, options) {
  options = options || {};
  var init = {
    method: options.method || 'GET',
    credentials: 'same-origin',
    headers: { 'Accept': 'application/json' }
  };
  if (options.body !== undefined && options.body !== null) {
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(options.body);
  }
  return fetch(API_BASE + path, init).then(function (response) {
    return response.text().then(function (text) {
      var data = null;
      if (text) {
        try { data = JSON.parse(text); } catch (err) { data = null; }
      }
      if (response.status === 401) {
        handleUnauthorized();
        throw new ApiError(401, (data && data.error) || '登入狀態已失效，請重新登入。');
      }
      if (!response.ok) {
        throw new ApiError(response.status, (data && data.error) || ('伺服器回應 ' + response.status));
      }
      if (data && data.ok === false) {
        throw new ApiError(response.status || 400, data.error || '操作失敗');
      }
      return data || {};
    });
  }, function () {
    throw new ApiError(0, '無法連線到 DrimeSync 服務');
  });
}

/* ---------------------------------------------------------------------
   Session handling
   ------------------------------------------------------------------- */

function handleUnauthorized() {
  if (state.authenticated) {
    showLogin('登入狀態已失效，請重新登入。');
  }
}

function showLogin(message) {
  state.authenticated = false;
  stopTimers();
  show(byId('app'), false);
  show(byId('login-screen'), true);
  var banner = byId('login-error');
  if (message) {
    banner.textContent = String(message);
    banner.hidden = false;
  } else {
    banner.textContent = '';
    banner.hidden = true;
  }
  byId('login-password').value = '';
}

function enterApp(username) {
  state.authenticated = true;
  state.username = username || '';
  show(byId('login-screen'), false);
  show(byId('app'), true);
  byId('current-user').textContent = state.username;
  setSection(state.section);
  scheduleTick();
}

function doLogin(event) {
  event.preventDefault();
  var button = byId('login-submit');
  var banner = byId('login-error');
  var username = (byId('login-username').value || '').trim() || 'admin';
  var password = byId('login-password').value || '';
  button.disabled = true;
  button.textContent = '登入中…';
  api('/session', { method: 'POST', body: { username: username, password: password } })
    .then(function (data) {
      button.disabled = false;
      button.textContent = '登入';
      byId('login-password').value = '';
      enterApp(data.username || username);
    })
    .catch(function (err) {
      button.disabled = false;
      button.textContent = '登入';
      banner.textContent = err.message || '登入失敗';
      banner.hidden = false;
    });
}

function doLogout() {
  api('/session', { method: 'DELETE' })
    .catch(function () { /* the cookie is dropped locally anyway */ })
    .then(function () {
      showLogin('已登出。');
    });
}

/* ---------------------------------------------------------------------
   Navigation and polling
   ------------------------------------------------------------------- */

function setSection(name) {
  if (!SECTION_TITLES[name]) name = 'dashboard';
  state.section = name;
  $$('.nav-item').forEach(function (button) {
    button.classList.toggle('is-active', button.getAttribute('data-section') === name);
  });
  $$('.section').forEach(function (section) {
    section.hidden = section.id !== 'section-' + name;
  });
  byId('page-title').textContent = SECTION_TITLES[name];
  refreshCurrent(false);
}

function refreshCurrent(quiet) {
  if (!state.authenticated) return Promise.resolve();
  if (state.section === 'dashboard') return refreshDashboard(quiet);
  if (state.section === 'jobs') return refreshJobs(quiet);
  if (state.section === 'runs') return refreshRuns(quiet);
  if (state.section === 'settings') return refreshSettings(quiet);
  return Promise.resolve();
}

function hasActiveRun() {
  return state.runs.some(function (run) { return run.status === 'running'; });
}

function scheduleTick() {
  window.clearTimeout(state.tickTimer);
  if (!state.authenticated) return;
  var delay = (state.section === 'runs' && hasActiveRun()) ? LOG_POLL_MS : SECTION_POLL_MS;
  state.tickTimer = window.setTimeout(function () {
    if (!state.authenticated) return;
    /* The settings form is never refreshed automatically: it would wipe
       what the user is currently typing. */
    if (state.section === 'dashboard') refreshDashboard(true);
    else if (state.section === 'jobs') refreshJobs(true);
    else if (state.section === 'runs') refreshRuns(true);
    scheduleTick();
  }, delay);
}

function stopTimers() {
  window.clearTimeout(state.tickTimer);
  window.clearInterval(state.logTimer);
  state.tickTimer = null;
  state.logTimer = null;
}

function buildJobNames() {
  var names = {};
  state.jobs.forEach(function (job) {
    names[job.id] = job.name || ('工作 #' + job.id);
  });
  state.jobNames = names;
}

function jobName(jobId) {
  return state.jobNames[jobId] || ('工作 #' + jobId);
}

/* ---------------------------------------------------------------------
   Dashboard
   ------------------------------------------------------------------- */

function refreshDashboard(quiet) {
  return Promise.all([api('/status'), api('/jobs')]).then(function (results) {
    state.status = results[0] || {};
    state.jobs = (results[1] && results[1].jobs) || [];
    buildJobNames();
    renderDashboard();
  }).catch(function (err) {
    if (!quiet) toast(err.message, 'error');
  });
}

function renderDashboard() {
  var status = state.status || {};
  var rclone = status.rclone || {};
  var runs = status.runs || [];

  var tokenValue = byId('stat-token');
  tokenValue.textContent = status.token_set ? '已連線' : '未設定';
  tokenValue.className = 'stat-value ' + (status.token_set ? 'is-ok' : 'is-warn');
  byId('stat-token-sub').textContent = status.token_set
    ? 'Drime API token 已設定'
    : '請於「設定」貼上 Drime API token';

  var rcloneValue = byId('stat-rclone');
  rcloneValue.textContent = rclone.available ? (rclone.version || '已安裝') : '未安裝';
  rcloneValue.className = 'stat-value ' + (rclone.available ? '' : 'is-bad');
  byId('stat-rclone-sub').textContent = rclone.available
    ? '傳輸引擎運作正常'
    : '找不到 rclone 執行檔，無法傳輸';

  byId('stat-jobs').textContent = String(status.jobs !== undefined ? status.jobs : state.jobs.length);
  byId('stat-jobs-sub').textContent = '已啟用 ' + (status.enabled_jobs || 0) + ' 個工作';

  var lastRun = runs.length ? runs[0] : null;
  var lastValue = byId('stat-last-run');
  if (lastRun) {
    var started = fmtTime(lastRun.started_at);
    lastValue.textContent = started === '—' ? '—' : started;
    lastValue.className = 'stat-value';
    byId('stat-last-run-sub').textContent = jobName(lastRun.job_id) + '・' +
      (STATUS_TEXT[lastRun.status] || lastRun.status || '');
  } else {
    lastValue.textContent = '尚無紀錄';
    lastValue.className = 'stat-value';
    byId('stat-last-run-sub').textContent = '尚未執行過任何工作';
  }

  byId('app-version').textContent = status.version ? ('v' + status.version) : 'v—';

  renderDashboardAlerts(status);
  renderDashboardRuns(runs);
}

function renderDashboardAlerts(status) {
  var host = byId('dash-alerts');
  clear(host);

  if (!status.token_set) {
    var cta = h('div', { class: 'alert alert-cta' }, [
      icon('i-alert', 'alert-icon'),
      h('div', { class: 'alert-body' }, [
        h('div', { class: 'alert-title', text: '尚未設定 Drime API token' }),
        h('div', { class: 'alert-text', text: '請至 Drime 設定 → 開發者 → API access tokens 建立 token，再貼到「設定」頁面。' }),
        h('div', { class: 'btn-row' }, [
          h('button', {
            class: 'btn btn-primary', type: 'button', text: '前往設定',
            onclick: function () { setSection('settings'); }
          })
        ])
      ])
    ]);
    host.appendChild(cta);
  }

  var rclone = status.rclone || {};
  if (rclone.available === false) {
    host.appendChild(h('div', { class: 'alert alert-danger' }, [
      icon('i-alert', 'alert-icon'),
      h('div', { class: 'alert-body' }, [
        h('div', { class: 'alert-title', text: 'rclone 未安裝，無法執行備份' }),
        h('div', { class: 'alert-text', text: '請確認 DrimeSync 套件內含 rclone 執行檔，並重新啟動服務。' })
      ])
    ]));
  }
}

function renderDashboardRuns(runs) {
  var body = byId('dash-runs-body');
  clear(body);
  show(byId('dash-runs-empty'), !runs.length);
  show(byId('dash-runs-wrap'), !!runs.length);

  runs.forEach(function (run) {
    var row = h('tr', {}, [
      h('td', {}, statusBadge(run.status)),
      h('td', { class: 'cell-wrap', text: jobName(run.job_id) }),
      h('td', { text: TRIGGER_TEXT[run.trigger] || run.trigger || '—' }),
      h('td', { class: 'col-num', text: String(run.uploaded_files || 0) }),
      h('td', { class: 'col-num', text: String(run.skipped_files || 0) }),
      h('td', { class: 'col-num', text: String(run.failed_files || 0) }),
      h('td', { text: fmtDuration(run.started_at, run.finished_at, run.status) }),
      runActionCell(run, '檢視日誌')
    ]);
    body.appendChild(row);
  });
}

/* ---------------------------------------------------------------------
   Jobs
   ------------------------------------------------------------------- */

function refreshJobs(quiet) {
  return api('/jobs').then(function (data) {
    state.jobs = (data && data.jobs) || [];
    buildJobNames();
    renderJobs();
  }).catch(function (err) {
    if (!quiet) toast(err.message, 'error');
  });
}

function renderJobs() {
  var body = byId('jobs-body');
  clear(body);
  show(byId('jobs-empty'), !state.jobs.length);
  show(byId('jobs-wrap'), !!state.jobs.length);
  state.jobs.forEach(function (job) {
    body.appendChild(jobRow(job));
  });
}

function jobRow(job) {
  var enabled = !!Number(job.enabled);
  var toggle = h('button', {
    class: 'switch' + (enabled ? ' is-on' : ''),
    type: 'button',
    role: 'switch',
    'aria-checked': enabled ? 'true' : 'false',
    title: enabled ? '已啟用，按一下停用' : '已停用，按一下啟用',
    dataset: { action: 'toggle', job: String(job.id) }
  }, h('span', { class: 'knob' }));

  var remoteLabel = (job.remote_path && String(job.remote_path).trim())
    ? String(job.remote_path)
    : '（工作區根目錄）';

  return h('tr', {}, [
    h('td', { class: 'cell-wrap', text: job.name || '未命名工作' }),
    h('td', { class: 'cell-path', text: job.local_path || '—' }),
    h('td', {}, [
      h('span', { class: 'tag', text: '工作區 ' + (job.remote_workspace_id || '0') }),
      ' ',
      h('span', { class: 'cell-path', text: remoteLabel })
    ]),
    h('td', {}, h('span', { class: 'tag', text: MODE_TEXT[job.mode] || job.mode || '—' })),
    h('td', { text: job.schedule_enabled ? fmtInterval(job.schedule_interval_min) : '未啟用' }),
    h('td', { text: fmtTime(job.last_run_at) }),
    h('td', {}, toggle),
    h('td', { class: 'col-actions' }, h('div', { class: 'btn-row' }, [
      actionButton('run', job.id, 'i-play', '執行'),
      actionButton('cancel', job.id, 'i-stop', '取消'),
      actionButton('edit', job.id, 'i-edit', '編輯'),
      actionButton('restore', job.id, 'i-restore', '還原'),
      actionButton('manifest', job.id, 'i-files', '檔案清單'),
      actionButton('delete', job.id, 'i-trash', '刪除', 'btn-danger')
    ]))
  ]);
}

function actionButton(action, jobId, iconName, label, extraClass) {
  return h('button', {
    class: 'btn btn-sm ' + (extraClass || ''),
    type: 'button',
    title: label,
    dataset: { action: action, job: String(jobId) }
  }, [icon(iconName), h('span', { text: label })]);
}

function handleJobAction(action, jobId) {
  var job = null;
  state.jobs.forEach(function (item) {
    if (Number(item.id) === Number(jobId)) job = item;
  });
  if (!job) return;

  if (action === 'toggle') {
    var next = Number(job.enabled) ? 0 : 1;
    api('/jobs/' + job.id, { method: 'PUT', body: { enabled: next } })
      .then(function () {
        toast(next ? '已啟用「' + job.name + '」' : '已停用「' + job.name + '」', 'success');
        refreshJobs(false);
      })
      .catch(function (err) { toast(err.message, 'error'); });
    return;
  }

  if (action === 'run') {
    api('/jobs/' + job.id + '/run', { method: 'POST' })
      .then(function (data) {
        if (data && data.queued) {
          toast('「' + job.name + '」已排隊，前面還有工作執行中', 'warn');
        } else {
          toast('已開始執行「' + job.name + '」', 'success');
        }
        refreshJobs(false);
        refreshRuns(true);
      })
      .catch(function (err) {
        toast(err.status === 409 ? '此工作已在執行中' : err.message, err.status === 409 ? 'warn' : 'error');
      });
    return;
  }

  if (action === 'cancel') {
    api('/jobs/' + job.id + '/cancel', { method: 'POST' })
      .then(function (data) {
        toast(data && data.cancelled ? '已要求取消此工作' : '此工作目前沒有可取消的執行', 'warn');
        refreshJobs(false);
      })
      .catch(function (err) { toast(err.message, 'error'); });
    return;
  }

  if (action === 'edit') {
    openWizard(job);
    return;
  }

  if (action === 'manifest') {
    openManifest(job);
    return;
  }

  if (action === 'restore') {
    openRestore(job);
    return;
  }

  if (action === 'delete') {
    confirmDialog('確定要刪除備份工作「' + (job.name || '') + '」嗎？此操作無法復原，雲端的檔案不會被刪除。', {
      title: '刪除工作',
      okText: '刪除'
    }).then(function (confirmed) {
      if (!confirmed) return;
      api('/jobs/' + job.id, { method: 'DELETE' })
        .then(function () {
          toast('已刪除「' + (job.name || '') + '」', 'success');
          refreshJobs(false);
        })
        .catch(function (err) { toast(err.message, 'error'); });
    });
  }
}

/* ---------------------------------------------------------------------
   Local folder picker (shared by the wizard and the restore dialog)
   ------------------------------------------------------------------- */

var pickers = {};

function initLocalPicker(prefix) {
  pickers[prefix] = { shares: [], path: '', parent: null };
  loadShares(prefix);
  browseLocal(prefix, '');
}

function pickerElement(prefix, suffix) {
  return byId(prefix + '-' + suffix);
}

function loadShares(prefix) {
  var picker = pickers[prefix];
  return api('/local/shares').then(function (data) {
    picker.shares = (data && data.shares) || [];
    var list = pickerElement(prefix, 'shares');
    clear(list);
    if (!picker.shares.length) {
      list.appendChild(h('li', { class: 'list-empty', text: '找不到共用資料夾' }));
      return;
    }
    picker.shares.forEach(function (share) {
      var button = h('button', { class: 'share-item', type: 'button', title: share.path || '' }, [
        icon('i-folder'),
        h('span', { text: share.name || '' }),
        h('span', { class: 'share-path', text: share.path || '' })
      ]);
      button.addEventListener('click', function () {
        selectLocalPath(prefix, share.path);
        browseLocal(prefix, share.path);
      });
      list.appendChild(h('li', {}, button));
    });
  }).catch(function (err) { toast(err.message, 'error'); });
}

function browseLocal(prefix, path) {
  var picker = pickers[prefix];
  var target = path || '/volume1';
  return api('/local/list?path=' + encodeURIComponent(target)).then(function (data) {
    var result = (data && data.result) || {};
    picker.path = result.path || target;
    picker.parent = result.parent || null;
    var label = pickerElement(prefix, 'browse-path');
    if (label) label.textContent = picker.path;
    var list = pickerElement(prefix, 'browse-list');
    clear(list);
    var folders = (result.entries || []).filter(function (entry) { return entry.is_dir; });
    if (!folders.length) {
      list.appendChild(h('li', { class: 'list-empty', text: '沒有子資料夾' }));
      return;
    }
    folders.forEach(function (entry) {
      var button = h('button', { class: 'folder-item', type: 'button', title: entry.path || '' }, [
        icon('i-folder'),
        h('span', { text: entry.name || '' }),
        h('span', { class: 'folder-path', text: entry.path || '' })
      ]);
      button.addEventListener('click', function () {
        selectLocalPath(prefix, entry.path);
        browseLocal(prefix, entry.path);
      });
      list.appendChild(h('li', {}, button));
    });
  }).catch(function (err) { toast(err.message, 'error'); });
}

function selectLocalPath(prefix, path) {
  var value = path || '';
  if (prefix === 'wiz') {
    wizard.values.local_path = value;
    byId('wiz-local-path').textContent = value || '尚未選擇';
  } else {
    restoreState.target = value;
    byId('restore-target-path').textContent = value || '尚未選擇';
  }
}

/* ---------------------------------------------------------------------
   Job wizard
   ------------------------------------------------------------------- */

var wizard = {
  job: null,
  step: 1,
  values: null,
  workspaces: [],
  account: null,
  tree: null,
  selectedPath: '',
  manual: false,
  loadedWorkspace: null
};

function defaultWizardValues() {
  return {
    name: '',
    local_path: '',
    remote_workspace_id: '0',
    remote_path: '',
    include_patterns: '',
    exclude_patterns: '',
    max_size_mb: 0,
    min_size_kb: 0,
    follow_symlinks: 0,
    mode: 'copy',
    duplicate_policy: 'replace',
    schedule_enabled: 0,
    schedule_interval_min: 360,
    run_on_start: 0,
    enabled: 1
  };
}

var WIZARD_HINTS = {
  1: '請輸入一個容易辨識的工作名稱。',
  2: '選擇要備份的本機資料夾。',
  3: '選擇 Drime 上的目標資料夾。',
  4: '設定要包含或排除的檔案。',
  5: '設定排程與同步行為。',
  6: '確認設定後儲存。'
};

function openWizard(job) {
  wizard.job = job || null;
  wizard.step = 1;
  wizard.values = defaultWizardValues();
  wizard.workspaces = [];
  wizard.account = null;
  wizard.tree = null;
  wizard.loadedWorkspace = null;
  wizard.selectedPath = '';
  wizard.manual = false;

  if (job) {
    Object.keys(wizard.values).forEach(function (key) {
      if (job[key] !== undefined && job[key] !== null) wizard.values[key] = job[key];
    });
    wizard.selectedPath = String(job.remote_path || '').replace(/^\/+|\/+$/g, '');
  }

  byId('wizard-title').textContent = job ? '編輯備份工作' : '新增備份工作';
  byId('wiz-name').value = wizard.values.name || '';
  byId('wiz-local-path').textContent = wizard.values.local_path || '尚未選擇';
  byId('wiz-remote-path').value = wizard.values.remote_path || '';
  byId('wiz-remote-path-manual').value = '';
  byId('wiz-include').value = wizard.values.include_patterns || '';
  byId('wiz-exclude').value = wizard.values.exclude_patterns || '';
  byId('wiz-max-size').value = wizard.values.max_size_mb || 0;
  byId('wiz-min-size').value = wizard.values.min_size_kb || 0;
  byId('wiz-symlinks').checked = !!Number(wizard.values.follow_symlinks);
  byId('wiz-schedule-enabled').checked = !!Number(wizard.values.schedule_enabled);
  byId('wiz-schedule-interval').value = wizard.values.schedule_interval_min || 60;
  byId('wiz-run-on-start').checked = !!Number(wizard.values.run_on_start);
  setRadio('wiz-mode', wizard.values.mode || 'copy');
  setRadio('wiz-dup', wizard.values.duplicate_policy || 'replace');

  byId('wizard-modal').hidden = false;
  initLocalPicker('wiz');
  renderWizardStep();
}

function setRadio(name, value) {
  var inputs = $$('input[name="' + name + '"]');
  inputs.forEach(function (input) {
    input.checked = input.value === value;
  });
}

function radioValue(name) {
  var inputs = $$('input[name="' + name + '"]');
  var found = '';
  inputs.forEach(function (input) {
    if (input.checked) found = input.value;
  });
  return found;
}

function renderWizardStep() {
  $$('.wizard-step').forEach(function (panel) {
    panel.hidden = Number(panel.getAttribute('data-step')) !== wizard.step;
  });
  $$('#wizard-steps .step').forEach(function (item) {
    var number = Number(item.getAttribute('data-step'));
    item.classList.toggle('is-active', number === wizard.step);
    item.classList.toggle('is-done', number < wizard.step);
  });
  byId('wizard-hint').textContent = WIZARD_HINTS[wizard.step] || '';
  byId('wizard-prev').disabled = wizard.step === 1;
  show(byId('wizard-next'), wizard.step < 6);
  show(byId('wizard-save'), wizard.step === 6);

  if (wizard.step === 3) {
    ensureDrimeContext();
  }
  if (wizard.step === 6) {
    renderWizardSummary();
  }
}

function validateWizardStep(step) {
  if (step === 1) {
    if (!byId('wiz-name').value.trim()) {
      toast('請輸入工作名稱', 'error');
      byId('wiz-name').focus();
      return false;
    }
  }
  if (step === 2) {
    if (!wizard.values.local_path) {
      toast('請選擇要備份的本機資料夾', 'error');
      return false;
    }
  }
  if (step === 3) {
    if (!wizard.values.remote_workspace_id && wizard.values.remote_workspace_id !== '0') {
      toast('請選擇工作區', 'error');
      return false;
    }
  }
  return true;
}

function wizardNext() {
  if (!validateWizardStep(wizard.step)) return;
  wizard.step = Math.min(6, wizard.step + 1);
  renderWizardStep();
}

function wizardPrev() {
  wizard.step = Math.max(1, wizard.step - 1);
  renderWizardStep();
}

function collectWizardValues() {
  wizard.values.name = byId('wiz-name').value.trim();
  wizard.values.include_patterns = byId('wiz-include').value.trim();
  wizard.values.exclude_patterns = byId('wiz-exclude').value.trim();
  wizard.values.max_size_mb = Number(byId('wiz-max-size').value || 0);
  wizard.values.min_size_kb = Number(byId('wiz-min-size').value || 0);
  wizard.values.follow_symlinks = byId('wiz-symlinks').checked ? 1 : 0;
  wizard.values.schedule_enabled = byId('wiz-schedule-enabled').checked ? 1 : 0;
  wizard.values.schedule_interval_min = Number(byId('wiz-schedule-interval').value || 60);
  wizard.values.run_on_start = byId('wiz-run-on-start').checked ? 1 : 0;
  wizard.values.mode = radioValue('wiz-mode') || 'copy';
  wizard.values.duplicate_policy = radioValue('wiz-dup') || 'replace';
  wizard.values.remote_path = byId('wiz-remote-path').value.trim();
  wizard.values.remote_workspace_id = byId('wiz-workspace').value || '0';
}

function saveWizard() {
  collectWizardValues();
  if (!wizard.values.name) {
    toast('請輸入工作名稱', 'error');
    wizard.step = 1;
    renderWizardStep();
    return;
  }
  if (!wizard.values.local_path) {
    toast('請選擇要備份的本機資料夾', 'error');
    wizard.step = 2;
    renderWizardStep();
    return;
  }
  var payload = {
    name: wizard.values.name,
    local_path: wizard.values.local_path,
    remote_workspace_id: wizard.values.remote_workspace_id,
    remote_path: wizard.values.remote_path,
    mode: wizard.values.mode,
    duplicate_policy: wizard.values.duplicate_policy,
    include_patterns: wizard.values.include_patterns,
    exclude_patterns: wizard.values.exclude_patterns,
    max_size_mb: wizard.values.max_size_mb,
    min_size_kb: wizard.values.min_size_kb,
    follow_symlinks: wizard.values.follow_symlinks,
    schedule_enabled: wizard.values.schedule_enabled,
    schedule_interval_min: wizard.values.schedule_interval_min,
    run_on_start: wizard.values.run_on_start,
    enabled: wizard.values.enabled
  };
  var request = wizard.job
    ? api('/jobs/' + wizard.job.id, { method: 'PUT', body: payload })
    : api('/jobs', { method: 'POST', body: payload });
  request.then(function () {
    toast(wizard.job ? '已更新工作設定' : '已建立新的備份工作', 'success');
    byId('wizard-modal').hidden = true;
    refreshJobs(false);
  }).catch(function (err) {
    toast(err.message, 'error');
  });
}

/* ----------------------- step 3: Drime destination -------------------- */

function ensureDrimeContext() {
  if (!wizard.workspaces.length) {
    loadDrimeWorkspaces();
  }
}

function loadDrimeWorkspaces() {
  var hint = byId('wiz-drime-hint');
  hint.textContent = '正在讀取工作區…';
  return api('/drime/test', { method: 'POST' }).then(function (data) {
    var account = (data && data.account) || {};
    wizard.account = account;
    wizard.workspaces = account.workspaces || [];
    hint.textContent = '';
    renderWorkspaceOptions();
    var select = byId('wiz-workspace');
    var wanted = wizard.values.remote_workspace_id;
    var exists = wizard.workspaces.some(function (ws) { return String(ws.id) === String(wanted); });
    if (!exists && wizard.workspaces.length) {
      var fallback = wizard.workspaces.filter(function (ws) { return ws.is_default; })[0] || wizard.workspaces[0];
      wizard.values.remote_workspace_id = String(fallback.id);
      select.value = String(fallback.id);
    }
    loadDrimeTree(wizard.values.remote_workspace_id);
  }).catch(function (err) {
    hint.textContent = '';
    var box = h('div', { class: 'help' }, [
      h('span', { text: err.message + '。請先於「設定」貼上 Drime API token。' }),
      ' ',
      h('button', {
        class: 'btn-link', type: 'button', text: '前往設定',
        onclick: function () {
          byId('wizard-modal').hidden = true;
          setSection('settings');
        }
      })
    ]);
    byId('wiz-drime-hint').appendChild(box);
  });
}

function renderWorkspaceOptions() {
  var select = byId('wiz-workspace');
  clear(select);
  if (!wizard.workspaces.length) {
    select.appendChild(h('option', { value: '0', text: '（無法取得工作區）' }));
    return;
  }
  wizard.workspaces.forEach(function (workspace) {
    var label = workspace.name || ('工作區 ' + workspace.id);
    if (workspace.is_default) label += '（預設）';
    select.appendChild(h('option', { value: String(workspace.id), text: label }));
  });
  select.value = String(wizard.values.remote_workspace_id || '0');
}

function loadDrimeTree(workspaceId) {
  var treeHost = byId('wiz-tree');
  treeHost.textContent = '';
  treeHost.appendChild(h('div', { class: 'list-empty', text: '載入中…' }));
  return api('/drime/tree?workspace_id=' + encodeURIComponent(workspaceId)).then(function (data) {
    wizard.tree = (data && data.tree) || [];
    wizard.loadedWorkspace = String(workspaceId);
    renderDrimeTree();
  }).catch(function (err) {
    clear(treeHost);
    treeHost.appendChild(h('div', { class: 'list-empty', text: err.message }));
  });
}

function renderDrimeTree() {
  var host = byId('wiz-tree');
  clear(host);

  var rootButton = h('button', {
    class: 'tree-label' + (!wizard.manual && wizard.selectedPath === '' ? ' is-active' : ''),
    type: 'button',
    text: '（工作區根目錄）'
  });
  rootButton.addEventListener('click', function () {
    selectRemotePath('', rootButton);
  });
  host.appendChild(rootButton);

  if (!wizard.tree.length) {
    host.appendChild(h('div', { class: 'list-empty', text: '此工作區沒有資料夾' }));
    return;
  }
  host.appendChild(buildTreeLevel(wizard.tree, ''));
}

function buildTreeLevel(nodes, parentPath) {
  var list = h('ul', { class: 'tree-list' });
  nodes.forEach(function (node) {
    var name = node.name || '';
    var path = parentPath ? parentPath + '/' + name : name;
    var children = node.children || [];
    var item = h('li', { class: 'tree-item' });
    var row = h('div', { class: 'tree-row' });
    var toggle = h('button', {
      class: 'tree-toggle' + (children.length ? '' : ' is-leaf'),
      type: 'button',
      'aria-expanded': 'true',
      'aria-label': '展開或收合'
    }, children.length ? icon('i-chevron-down') : null);

    var label = h('button', {
      class: 'tree-label' + (wizard.selectedPath === path ? ' is-active' : ''),
      type: 'button',
      title: path
    }, name);

    label.addEventListener('click', function () {
      selectRemotePath(path, label);
    });

    row.appendChild(toggle);
    row.appendChild(label);
    item.appendChild(row);

    if (children.length) {
      var childList = buildTreeLevel(children, path);
      item.appendChild(childList);
      toggle.addEventListener('click', function () {
        var expanded = toggle.getAttribute('aria-expanded') === 'true';
        toggle.setAttribute('aria-expanded', expanded ? 'false' : 'true');
        childList.hidden = expanded;
        var chevron = $('use', toggle);
        if (chevron) chevron.setAttribute('href', expanded ? '#i-chevron' : '#i-chevron-down');
      });
    }

    list.appendChild(item);
  });
  return list;
}

function selectRemotePath(path, labelNode) {
  wizard.selectedPath = path;
  wizard.manual = false;
  wizard.values.remote_path = path;
  byId('wiz-remote-path').value = path;
  byId('wiz-remote-path-manual').value = '';
  $$('#wiz-tree .tree-label').forEach(function (node) {
    node.classList.remove('is-active');
  });
  if (labelNode) labelNode.classList.add('is-active');
}

function applyManualRemotePath() {
  var value = byId('wiz-remote-path-manual').value.trim().replace(/^\/+|\/+$/g, '');
  wizard.selectedPath = '';
  wizard.manual = true;
  wizard.values.remote_path = value;
  byId('wiz-remote-path').value = value;
  $$('#wiz-tree .tree-label').forEach(function (node) {
    node.classList.remove('is-active');
  });
}

/* --------------------------- step 6 summary -------------------------- */

function renderWizardSummary() {
  collectWizardValues();
  var body = byId('wiz-summary');
  clear(body);
  var rows = [
    ['工作名稱', wizard.values.name || '—'],
    ['本機資料夾', wizard.values.local_path || '—'],
    ['Drime 目標', '工作區 ' + wizard.values.remote_workspace_id + '／' + (wizard.values.remote_path || '（根目錄）')],
    ['包含樣式', wizard.values.include_patterns || '（不過濾）'],
    ['排除樣式', wizard.values.exclude_patterns || '（不過濾）'],
    ['最大檔案大小', wizard.values.max_size_mb ? wizard.values.max_size_mb + ' MiB' : '不限'],
    ['最小檔案大小', wizard.values.min_size_kb ? wizard.values.min_size_kb + ' KiB' : '不限'],
    ['追蹤符號連結', Number(wizard.values.follow_symlinks) ? '是' : '否'],
    ['同步模式', MODE_TEXT[wizard.values.mode] || wizard.values.mode],
    ['重複檔名處理', DUP_TEXT[wizard.values.duplicate_policy] || wizard.values.duplicate_policy],
    ['排程', Number(wizard.values.schedule_enabled) ? fmtInterval(wizard.values.schedule_interval_min) : '未啟用'],
    ['服務啟動時執行', Number(wizard.values.run_on_start) ? '是' : '否']
  ];
  rows.forEach(function (row) {
    body.appendChild(h('tr', {}, [
      h('td', { text: row[0] }),
      h('td', { text: String(row[1]) })
    ]));
  });
}

/* ---------------------------------------------------------------------
   Runs and the log drawer
   ------------------------------------------------------------------- */

function refreshRuns(quiet) {
  return Promise.all([api('/runs'), api('/jobs')]).then(function (results) {
    state.runs = (results[0] && results[0].runs) || [];
    state.jobs = (results[1] && results[1].jobs) || [];
    buildJobNames();
    renderRunFilters();
    renderRuns();
  }).catch(function (err) {
    if (!quiet) toast(err.message, 'error');
  });
}

function renderRunFilters() {
  var select = byId('runs-filter-job');
  var current = select.value;
  clear(select);
  select.appendChild(h('option', { value: '', text: '全部工作' }));
  state.jobs.forEach(function (job) {
    select.appendChild(h('option', { value: String(job.id), text: job.name || ('工作 #' + job.id) }));
  });
  select.value = current && state.jobs.some(function (job) { return String(job.id) === current; })
    ? current : '';
  state.runsFilterJob = select.value;
}

function runActionCell(run, viewLabel) {
  var buttons = [
    h('button', {
      class: 'btn-link', type: 'button', text: viewLabel || '檢視',
      onclick: function (event) { event.stopPropagation(); openLog(run.id); }
    })
  ];
  if (run.status === 'running') {
    buttons.push(h('button', {
      class: 'btn-link is-warn', type: 'button', text: '停止',
      title: '停止這次執行',
      onclick: function (event) { event.stopPropagation(); cancelRun(run); }
    }));
  } else if (run.status === 'stopping') {
    buttons.push(h('span', {
      class: 'btn-link is-muted', text: '停止中…',
      title: '正在停止這次執行'
    }));
  } else if (run.status === 'queued') {
    buttons.push(h('button', {
      class: 'btn-link is-warn', type: 'button', text: '取消排隊',
      title: '這次執行還在排隊中，可以取消',
      onclick: function (event) { event.stopPropagation(); cancelRun(run); }
    }));
  }
  buttons.push(h('button', {
    class: 'btn-link is-danger', type: 'button', text: '刪除',
    title: '刪除這筆執行紀錄',
    onclick: function (event) { event.stopPropagation(); deleteRun(run); }
  }));
  return h('td', { class: 'btn-row' }, buttons);
}

function cancelRun(run) {
  api('/runs/' + run.id + '/stop', { method: 'POST' })
    .then(function (data) {
      toast((data && data.message) || '已要求停止', data && data.pending ? 'warn' : 'success');
      refreshRuns(true);
      refreshJobs(true);
    })
    .catch(function (err) { toast(err.message, 'error'); });
}

function deleteRun(run) {
  confirmDialog('確定要刪除執行紀錄 #' + run.id + ' 嗎？此操作無法復原。', {
    title: '刪除執行紀錄',
    okText: '刪除'
  }).then(function (confirmed) {
    if (!confirmed) return;
    api('/runs/' + run.id, { method: 'DELETE' })
      .then(function () {
        toast('已刪除執行紀錄 #' + run.id, 'success');
        if (state.logRunId === run.id) closeLog();
        refreshRuns(true);
        refreshDashboard(true);
      })
      .catch(function (err) { toast(err.message, 'error'); });
  });
}

function renderRuns() {
  var statusFilter = byId('runs-filter-status').value;
  state.runsFilterStatus = statusFilter;
  var jobFilter = byId('runs-filter-job').value;
  state.runsFilterJob = jobFilter;

  var runs = state.runs.filter(function (run) {
    if (jobFilter && String(run.job_id) !== String(jobFilter)) return false;
    if (statusFilter && run.status !== statusFilter) return false;
    return true;
  });

  var body = byId('runs-body');
  clear(body);
  show(byId('runs-empty'), !runs.length);
  show(byId('runs-wrap'), !!runs.length);

  runs.forEach(function (run) {
    var row = h('tr', { class: 'is-clickable' }, [
      h('td', { text: '#' + run.id }),
      h('td', {}, statusBadge(run.status)),
      h('td', { class: 'cell-wrap', text: jobName(run.job_id) }),
      h('td', { text: ACTION_TEXT[run.action] || run.action || '—' }),
      h('td', { text: TRIGGER_TEXT[run.trigger] || run.trigger || '—' }),
      h('td', { text: fmtTime(run.started_at) }),
      h('td', { class: 'col-num', text: String(run.uploaded_files || 0) }),
      h('td', { class: 'col-num', text: String(run.skipped_files || 0) }),
      h('td', { class: 'col-num', text: String(run.failed_files || 0) }),
      h('td', { class: 'col-num', text: String(run.deleted_files || 0) }),
      h('td', { class: 'col-num', text: fmtBytes(run.bytes_uploaded) }),
      h('td', { text: fmtDuration(run.started_at, run.finished_at, run.status) }),
      runActionCell(run, '檢視')
    ]);
    row.addEventListener('click', function () { openLog(run.id); });
    body.appendChild(row);
  });
}

function openLog(runId) {
  state.logRunId = runId;
  byId('log-title').textContent = '執行紀錄 #' + runId;
  byId('log-body').textContent = '';
  byId('log-meta').textContent = '';
  byId('log-status').textContent = '載入中…';
  byId('log-modal').hidden = false;
  loadLog();
  window.clearInterval(state.logTimer);
  state.logTimer = window.setInterval(function () {
    if (byId('log-modal').hidden) return;
    loadLog();
  }, LOG_POLL_MS);
}

function closeLog() {
  window.clearInterval(state.logTimer);
  state.logTimer = null;
  byId('log-modal').hidden = true;
}

function loadLog() {
  if (!state.logRunId) return Promise.resolve();
  return api('/runs/' + state.logRunId).then(function (data) {
    var run = (data && data.run) || {};
    var logs = (data && data.logs) || [];
    renderLogMeta(run);
    renderLogLines(logs);
    var status = byId('log-status');
    var live = run.status === 'running' || run.status === 'stopping'
      || run.status === 'queued';
    status.textContent = live
      ? (STATUS_TEXT[run.status] || run.status) + '…（每 3 秒自動更新）'
      : (STATUS_TEXT[run.status] || run.status || '') + '（已停止更新）';
    if (!live) {
      window.clearInterval(state.logTimer);
      state.logTimer = null;
    }
  }).catch(function (err) {
    byId('log-status').textContent = err.message;
  });
}

function renderLogMeta(run) {
  var host = byId('log-meta');
  clear(host);
  var items = [
    ['工作', jobName(run.job_id)],
    ['狀態', STATUS_TEXT[run.status] || run.status || '—'],
    ['類型', ACTION_TEXT[run.action] || run.action || '—'],
    ['觸發', TRIGGER_TEXT[run.trigger] || run.trigger || '—'],
    ['開始', fmtTime(run.started_at)],
    ['結束', fmtTime(run.finished_at)],
    ['耗時', fmtDuration(run.started_at, run.finished_at, run.status)],
    ['上傳/略過/失敗', (run.uploaded_files || 0) + ' / ' + (run.skipped_files || 0) + ' / ' + (run.failed_files || 0)],
    ['上傳量', fmtBytes(run.bytes_uploaded)]
  ];
  items.forEach(function (item) {
    host.appendChild(h('span', {}, [
      h('span', { class: 'muted', text: item[0] + '：' }),
      h('span', { text: String(item[1]) })
    ]));
  });
  if (run.message) {
    host.appendChild(h('span', {}, [
      h('span', { class: 'muted', text: '訊息：' }),
      h('span', { text: String(run.message) })
    ]));
  }
}

function renderLogLines(logs) {
  var host = byId('log-body');
  clear(host);
  if (!logs.length) {
    host.appendChild(h('div', { class: 'log-empty', text: '沒有日誌內容' }));
    return;
  }
  logs.forEach(function (entry) {
    var level = String(entry.level || 'info').toLowerCase();
    if (level !== 'info' && level !== 'warn' && level !== 'error') level = 'info';
    host.appendChild(h('div', { class: 'log-line is-' + level }, [
      h('span', { class: 'log-time', text: fmtTime(entry.ts) }),
      h('span', { class: 'log-level', text: level }),
      h('span', { class: 'log-msg', text: String(entry.message || '') })
    ]));
  });
  host.scrollTop = host.scrollHeight;
}

/* ---------------------------------------------------------------------
   Manifest and restore
   ------------------------------------------------------------------- */

var manifestState = {
  job: null,
  files: [],
  filter: '',
  page: 0
};

function openManifest(job) {
  manifestState.job = job;
  manifestState.files = [];
  manifestState.filter = '';
  manifestState.page = 0;
  byId('manifest-title').textContent = '檔案清單 — ' + (job.name || '');
  byId('manifest-search').value = '';
  byId('manifest-modal').hidden = false;
  loadManifest(job.id);
}

function loadManifest(jobId) {
  return api('/jobs/' + jobId + '/manifest').then(function (data) {
    manifestState.files = (data && data.files) || [];
    manifestState.page = 0;
    renderManifest();
  }).catch(function (err) {
    toast(err.message, 'error');
  });
}

function filteredManifest() {
  var needle = (manifestState.filter || '').toLowerCase();
  if (!needle) return manifestState.files;
  return manifestState.files.filter(function (file) {
    return String(file.rel_path || '').toLowerCase().indexOf(needle) >= 0;
  });
}

function renderManifest() {
  var files = filteredManifest();
  var pages = Math.max(1, Math.ceil(files.length / MANIFEST_PAGE_SIZE));
  if (manifestState.page >= pages) manifestState.page = pages - 1;
  var start = manifestState.page * MANIFEST_PAGE_SIZE;
  var slice = files.slice(start, start + MANIFEST_PAGE_SIZE);

  var body = byId('manifest-body');
  clear(body);
  show(byId('manifest-empty'), !files.length);
  show(byId('manifest-wrap'), !!files.length);

  slice.forEach(function (file) {
    body.appendChild(h('tr', {}, [
      h('td', { class: 'cell-path', text: file.rel_path || '' }),
      h('td', { class: 'col-num', text: fmtBytes(file.size) }),
      h('td', {}, h('span', { class: 'tag', text: FILE_STATUS_TEXT[file.status] || file.status || '—' })),
      h('td', { text: fmtTime(file.last_synced_at) })
    ]));
  });

  byId('manifest-count').textContent = '共 ' + files.length + ' 個檔案';
  byId('manifest-page').textContent = '第 ' + (manifestState.page + 1) + ' / ' + pages + ' 頁';
  byId('manifest-prev').disabled = manifestState.page <= 0;
  byId('manifest-next').disabled = manifestState.page >= pages - 1;
}

var restoreState = {
  job: null,
  files: [],
  selected: {},
  filter: '',
  page: 0,
  target: ''
};

function openRestore(job) {
  restoreState.job = job;
  restoreState.files = [];
  restoreState.selected = {};
  restoreState.filter = '';
  restoreState.page = 0;
  restoreState.target = job.local_path || '';
  byId('restore-title').textContent = '還原檔案 — ' + (job.name || '');
  byId('restore-search').value = '';
  byId('restore-select-all').checked = false;
  byId('restore-result').textContent = '';
  byId('restore-result').className = 'restore-result';
  byId('restore-target-path').textContent = restoreState.target || '尚未選擇';
  byId('restore-modal').hidden = false;
  initLocalPicker('restore');
  loadRestoreManifest(job.id);
}

function loadRestoreManifest(jobId) {
  return api('/jobs/' + jobId + '/manifest').then(function (data) {
    restoreState.files = (data && data.files) || [];
    restoreState.page = 0;
    renderRestoreManifest();
  }).catch(function (err) {
    toast(err.message, 'error');
  });
}

function filteredRestoreFiles() {
  var needle = (restoreState.filter || '').toLowerCase();
  if (!needle) return restoreState.files;
  return restoreState.files.filter(function (file) {
    return String(file.rel_path || '').toLowerCase().indexOf(needle) >= 0;
  });
}

function renderRestoreManifest() {
  var files = filteredRestoreFiles();
  var pages = Math.max(1, Math.ceil(files.length / MANIFEST_PAGE_SIZE));
  if (restoreState.page >= pages) restoreState.page = pages - 1;
  var start = restoreState.page * MANIFEST_PAGE_SIZE;
  var slice = files.slice(start, start + MANIFEST_PAGE_SIZE);

  var body = byId('restore-body');
  clear(body);
  show(byId('restore-empty'), !files.length);
  show(byId('restore-wrap'), !!files.length);

  slice.forEach(function (file) {
    var relPath = file.rel_path || '';
    var checked = !!restoreState.selected[relPath];
    var checkbox = h('input', { type: 'checkbox' });
    checkbox.checked = checked;
    checkbox.addEventListener('change', function () {
      if (checkbox.checked) {
        restoreState.selected[relPath] = true;
      } else {
        delete restoreState.selected[relPath];
      }
      updateRestoreCount();
    });
    body.appendChild(h('tr', {}, [
      h('td', { class: 'col-check' }, checkbox),
      h('td', { class: 'cell-path', text: relPath }),
      h('td', { class: 'col-num', text: fmtBytes(file.size) }),
      h('td', {}, h('span', { class: 'tag', text: FILE_STATUS_TEXT[file.status] || file.status || '—' })),
      h('td', { text: fmtTime(file.last_synced_at) })
    ]));
  });

  updateRestoreCount();
  byId('restore-page').textContent = '第 ' + (restoreState.page + 1) + ' / ' + pages + ' 頁';
  byId('restore-prev').disabled = restoreState.page <= 0;
  byId('restore-next').disabled = restoreState.page >= pages - 1;
}

function updateRestoreCount() {
  var files = filteredRestoreFiles();
  var selected = Object.keys(restoreState.selected).length;
  byId('restore-count').textContent = '共 ' + files.length + ' 個檔案，已選 ' + selected + ' 個';
}

function toggleRestoreSelection() {
  var files = filteredRestoreFiles();
  var allSelected = files.length > 0 && files.every(function (file) {
    return !!restoreState.selected[file.rel_path || ''];
  });
  if (allSelected) {
    files.forEach(function (file) { delete restoreState.selected[file.rel_path || '']; });
  } else {
    files.forEach(function (file) { restoreState.selected[file.rel_path || ''] = true; });
  }
  renderRestoreManifest();
}

function startRestore() {
  if (!restoreState.job) return;
  if (!restoreState.target) {
    toast('請選擇還原目標資料夾', 'error');
    return;
  }
  var files = Object.keys(restoreState.selected);
  var payload = {
    job_id: restoreState.job.id,
    target_path: restoreState.target,
    files: files
  };
  byId('restore-start').disabled = true;
  api('/restore', { method: 'POST', body: payload })
    .then(function (data) {
      var result = byId('restore-result');
      result.className = 'restore-result is-ok';
      clear(result);
      result.appendChild(h('div', {
        text: '已建立還原工作，執行編號 #' + (data && data.run_id) +
          (files.length ? '（共 ' + files.length + ' 個檔案）' : '（整個工作目錄）')
      }));
      result.appendChild(h('div', { class: 'btn-row' }, h('button', {
        class: 'btn btn-sm', type: 'button', text: '檢視日誌',
        onclick: function () {
          byId('restore-modal').hidden = true;
          openLog(data.run_id);
        }
      })));
      toast('還原工作已啟動', 'success');
    })
    .catch(function (err) {
      toast(err.message, 'error');
    })
    .then(function () {
      byId('restore-start').disabled = false;
    });
}

/* ---------------------------------------------------------------------
   Settings
   ------------------------------------------------------------------- */

function refreshSettings(quiet) {
  return api('/settings').then(function (data) {
    state.settings = (data && data.settings) || {};
    fillSettings();
  }).catch(function (err) {
    if (!quiet) toast(err.message, 'error');
  });
}

function fillSettings() {
  var settings = state.settings || {};
  var drime = settings.drime || {};
  var server = settings.server || {};
  var transfer = settings.transfer || {};
  var auth = settings.auth || {};

  byId('set-token').value = '';
  byId('set-token-hint').textContent = drime.token_set
    ? ('已設定 token（' + (drime.token_masked || '********') + '），留空代表不變更')
    : '尚未設定 token';
  clear(byId('set-workspace'));
  byId('set-workspace').appendChild(h('option', { value: drime.workspace_id || '0', text: '工作區 ' + (drime.workspace_id || '0') }));

  byId('set-port').value = server.port === undefined ? '' : server.port;
  byId('set-session-hours').value = server.session_hours === undefined ? '' : server.session_hours;
  byId('set-chunk-size').value = transfer.chunk_size || '';
  byId('set-concurrency').value = transfer.upload_concurrency === undefined ? '' : transfer.upload_concurrency;
  byId('set-max-jobs').value = transfer.max_concurrent_jobs === undefined ? '' : transfer.max_concurrent_jobs;
  byId('set-bandwidth').value = transfer.bandwidth_limit || '';
  byId('set-retries').value = transfer.retries === undefined ? '' : transfer.retries;
  byId('set-username').value = auth.username || '';
  byId('set-password').value = '';
  byId('set-password2').value = '';
  byId('set-password-hint').textContent = auth.password_set
    ? '密碼已設定，輸入新密碼即可變更。'
    : '尚未設定密碼，請設定一組新密碼。';
}

function testDrimeConnection() {
  var result = byId('set-test-result');
  result.className = 'test-result';
  result.textContent = '測試中…';

  // A token that was just pasted has to be stored before the connection is
  // tested - otherwise the request is answered with the old configuration
  // and always fails with "no token configured".
  var pending = byId('set-token').value.trim();
  var store = pending
    ? api('/settings', { method: 'PUT', body: { drime: { token: pending } } })
    : Promise.resolve(null);

  store.then(function (data) {
    if (pending) {
      byId('set-token').value = '';
      var drime = (data && data.settings && data.settings.drime) || {};
      byId('set-token-hint').textContent = drime.token_set
        ? ('已設定 token（' + (drime.token_masked || '********') + '），留空代表不變更')
        : '尚未設定 token';
      if (data && data.settings) {
        state.settings = data.settings;
      }
    }
    return api('/drime/test', { method: 'POST' });
  }).then(function (data) {
    var account = (data && data.account) || {};
    result.className = 'test-result is-ok';
    clear(result);
    result.appendChild(h('div', { text: '連線成功：' + (account.name || '(未提供名稱)') + (account.email ? '（' + account.email + '）' : '') }));
    var workspaces = account.workspaces || [];
    if (workspaces.length) {
      result.appendChild(h('div', { class: 'muted', text: '工作區：' + workspaces.map(function (ws) {
        return (ws.name || ('#' + ws.id)) + (ws.is_default ? '（預設）' : '');
      }).join('、') }));
    }
    var select = byId('set-workspace');
    var current = select.value;
    clear(select);
    workspaces.forEach(function (ws) {
      select.appendChild(h('option', {
        value: String(ws.id),
        text: (ws.name || ('工作區 ' + ws.id)) + (ws.is_default ? '（預設）' : '')
      }));
    });
    if (!workspaces.length) {
      select.appendChild(h('option', { value: current || '0', text: '工作區 ' + (current || '0') }));
    } else if (workspaces.some(function (ws) { return String(ws.id) === String(current); })) {
      select.value = current;
    }
  }).catch(function (err) {
    result.className = 'test-result is-bad';
    result.textContent = '測試失敗：' + err.message;
  });
}

function saveSettings(event) {
  event.preventDefault();
  var settings = state.settings || {};
  var defaults = settings.defaults || {};
  var password = byId('set-password').value || '';
  var password2 = byId('set-password2').value || '';
  if (password && password !== password2) {
    toast('兩次輸入的新密碼不一致', 'error');
    return;
  }

  var payload = {
    drime: {
      workspace_id: byId('set-workspace').value || '0'
    },
    server: {
      bind: (settings.server && settings.server.bind) || '0.0.0.0',
      port: Number(byId('set-port').value || 5055),
      session_hours: Number(byId('set-session-hours').value || 72)
    },
    transfer: {
      chunk_size: byId('set-chunk-size').value.trim(),
      upload_concurrency: Number(byId('set-concurrency').value || 4),
      max_concurrent_jobs: Math.max(1, Number(byId('set-max-jobs').value || 1)),
      bandwidth_limit: byId('set-bandwidth').value.trim(),
      retries: Number(byId('set-retries').value || 3)
    },
    defaults: {
      mode: defaults.mode || 'copy',
      duplicate_policy: defaults.duplicate_policy || 'replace'
    }
  };

  var token = byId('set-token').value.trim();
  if (token) payload.drime.token = token;

  var username = byId('set-username').value.trim();
  var auth = {};
  if (username) auth.username = username;
  if (password) auth.password = password;
  if (Object.keys(auth).length) payload.auth = auth;

  api('/settings', { method: 'PUT', body: payload })
    .then(function (data) {
      state.settings = (data && data.settings) || state.settings;
      fillSettings();
      byId('settings-saved').textContent = '已儲存於 ' + fmtTime(Date.now() / 1000);
      toast('設定已儲存', 'success');
    })
    .catch(function (err) { toast(err.message, 'error'); });
}

/* ---------------------------------------------------------------------
   Event wiring
   ------------------------------------------------------------------- */

function closeModal(modal) {
  if (!modal) return;
  if (modal.id === 'log-modal') {
    closeLog();
    return;
  }
  modal.hidden = true;
}

function bindEvents() {
  byId('login-form').addEventListener('submit', doLogin);
  byId('logout-btn').addEventListener('click', doLogout);

  byId('nav').addEventListener('click', function (event) {
    var button = event.target.closest('.nav-item');
    if (!button) return;
    setSection(button.getAttribute('data-section'));
  });

  byId('job-new').addEventListener('click', function () { openWizard(null); });

  byId('jobs-body').addEventListener('click', function (event) {
    var button = event.target.closest('button[data-action]');
    if (!button) return;
    handleJobAction(button.getAttribute('data-action'), Number(button.getAttribute('data-job')));
  });

  byId('runs-filter-job').addEventListener('change', renderRuns);
  byId('runs-filter-status').addEventListener('change', renderRuns);
  byId('runs-refresh').addEventListener('click', function () { refreshRuns(false); });

  /* wizard */
  byId('wizard-next').addEventListener('click', wizardNext);
  byId('wizard-prev').addEventListener('click', wizardPrev);
  byId('wizard-save').addEventListener('click', saveWizard);
  byId('wiz-browse-up').addEventListener('click', function () {
    var picker = pickers.wiz;
    if (picker && picker.parent) browseLocal('wiz', picker.parent);
  });
  byId('wiz-browse-select').addEventListener('click', function () {
    var picker = pickers.wiz;
    if (picker && picker.path) selectLocalPath('wiz', picker.path);
  });
  byId('wiz-workspace').addEventListener('change', function () {
    wizard.values.remote_workspace_id = byId('wiz-workspace').value || '0';
    loadDrimeTree(wizard.values.remote_workspace_id);
  });
  byId('wiz-remote-path-manual').addEventListener('input', applyManualRemotePath);

  /* manifest */
  byId('manifest-search').addEventListener('input', function () {
    manifestState.filter = byId('manifest-search').value || '';
    manifestState.page = 0;
    renderManifest();
  });
  byId('manifest-prev').addEventListener('click', function () {
    manifestState.page = Math.max(0, manifestState.page - 1);
    renderManifest();
  });
  byId('manifest-next').addEventListener('click', function () {
    manifestState.page = manifestState.page + 1;
    renderManifest();
  });

  /* restore */
  byId('restore-search').addEventListener('input', function () {
    restoreState.filter = byId('restore-search').value || '';
    restoreState.page = 0;
    renderRestoreManifest();
  });
  byId('restore-select-all').addEventListener('change', toggleRestoreSelection);
  byId('restore-prev').addEventListener('click', function () {
    restoreState.page = Math.max(0, restoreState.page - 1);
    renderRestoreManifest();
  });
  byId('restore-next').addEventListener('click', function () {
    restoreState.page = restoreState.page + 1;
    renderRestoreManifest();
  });
  byId('restore-browse-up').addEventListener('click', function () {
    var picker = pickers.restore;
    if (picker && picker.parent) browseLocal('restore', picker.parent);
  });
  byId('restore-browse-select').addEventListener('click', function () {
    var picker = pickers.restore;
    if (picker && picker.path) selectLocalPath('restore', picker.path);
  });
  byId('restore-start').addEventListener('click', startRestore);

  /* settings */
  byId('settings-form').addEventListener('submit', saveSettings);
  byId('set-test').addEventListener('click', testDrimeConnection);
  byId('set-token-toggle').addEventListener('click', function () {
    var input = byId('set-token');
    var visible = input.type === 'text';
    input.type = visible ? 'password' : 'text';
    var use = $('use', this);
    if (use) {
      use.setAttribute('href', visible ? '#i-eye' : '#i-eye-off');
      use.setAttributeNS('http://www.w3.org/1999/xlink', 'xlink:href', visible ? '#i-eye' : '#i-eye-off');
    }
  });

  /* modal close buttons and backdrops */
  document.addEventListener('click', function (event) {
    var closer = event.target.closest('[data-close]');
    if (!closer) return;
    var modal = closer.closest('.modal');
    closeModal(modal);
  });

  document.addEventListener('keydown', function (event) {
    if (event.key !== 'Escape') return;
    var open = $$('.modal').filter(function (modal) { return !modal.hidden; });
    if (!open.length) return;
    var top = open[open.length - 1];
    if (top.id === 'confirm-modal') return;
    closeModal(top);
  });
}

/* ---------------------------------------------------------------------
   Boot
   ------------------------------------------------------------------- */

function init() {
  bindEvents();
  api('/session').then(function (data) {
    if (data && data.authenticated) {
      enterApp(data.username);
    } else {
      showLogin();
    }
  }).catch(function (err) {
    showLogin(err.status === 0
      ? '無法連線到 DrimeSync 服務，請確認套件已在 DSM 中啟動。'
      : null);
  });
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', init);
} else {
  init();
}
