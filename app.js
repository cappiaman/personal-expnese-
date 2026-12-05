const state = {
  token: localStorage.getItem('af_token') || '',
  user: null,
  backendRuntime: 'python',
  meta: { companies: [], projects: [], expense_types: [], currency_symbol: '₹', organization_name: 'AccountsFlow' },
  accounts: [],
  statements: [],
  queue: [],
  queueIndex: 0,
  currentStatementFilter: null,
  taggerViewMode: 'list',
  taggerAllTxns: [],
  taggerSelectedIds: [],
  taggerBulkTargetIds: null,
  taggerEditorOpenInList: false,
  taggerCurrentSimilarIds: [],
  taggerCurrentVendorTerm: '',
  homePeriod: 'all',
  detailAccountId: null,
  detailPeriod: 'all',
  previousPage: 'dashboard',
  stagedUploadFiles: [],
  currentClassification: 'company_expense',
  currentPaymentMode: 'UPI',
  currentBillAvailable: false,
  currentSuggestion: null,
};

const BUCKET_LABELS = {
  company_expense: 'Paid for Company Expense',
  business: 'Paid for Company Expense',
  brother_advance: 'Gave Brother for Company Expense',
  personal: 'Personal Expense',
  transfer: 'CC Bill / Self Transfer / Income',
};

const KIND_LABELS = {
  bank_account: 'Bank Account',
  credit_card: 'Credit Card',
  paytm: 'Paytm App',
  cred: 'CRED App',
};

const FX_RATES = {
  INR: 1.0,
  VND: 0.00335,
  USD: 85.0,
  EUR: 92.0,
  GBP: 108.0,
  AED: 23.15,
  SGD: 63.5,
  THB: 2.5,
};

const $ = (id) => document.getElementById(id);

function escapeHtml(str) {
  if (str === null || str === undefined) return '';
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function fmtMoney(amount) {
  const sym = state.meta.currency_symbol || '₹';
  const num = Number(amount || 0);
  return `${sym}${num.toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function bucketBadge(cls) {
  if (cls === 'brother_advance') return '<span class="badge badge-amber">Brother (Company)</span>';
  if (cls === 'personal') return '<span class="badge badge-purple">Personal</span>';
  if (cls === 'transfer') return '<span class="badge badge-slate">Transfer / CC Bill</span>';
  return '<span class="badge badge-blue">Company Paid</span>';
}

function kindBadge(kind) {
  const label = KIND_LABELS[kind] || 'Bank Account';
  const cls =
    kind === 'credit_card'
      ? 'badge-purple'
      : kind === 'paytm'
      ? 'badge-blue'
      : kind === 'cred'
      ? 'badge-amber'
      : 'badge-slate';
  return `<span class="badge ${cls}">${escapeHtml(label)}</span>`;
}

function toast(msg, type = 'info') {
  const el = document.createElement('div');
  el.className = `toast ${type}`;
  el.textContent = msg;
  $('toast-container').appendChild(el);
  setTimeout(() => el.remove(), 4600);
}

function getApiBaseUrl() {
  const saved = (localStorage.getItem('af_api_base') || '').trim();
  const configured =
    (window.ACCOUNTSFLOW_CONFIG && window.ACCOUNTSFLOW_CONFIG.API_BASE_URL) || '';
  return (saved || configured).replace(/\/+$/, '');
}

async function api(path, options = {}) {
  const headers = options.headers ? { ...options.headers } : {};
  if (state.token) headers.Authorization = `Bearer ${state.token}`;
  if (!(options.body instanceof FormData) && options.body && !headers['Content-Type']) {
    headers['Content-Type'] = 'application/json';
  }
  const resp = await fetch(`${getApiBaseUrl()}${path}`, { ...options, headers });
  const isJson = (resp.headers.get('content-type') || '').includes('application/json');
  const data = isJson ? await resp.json() : await resp.text();
  if (!resp.ok) {
    const detail = (data && data.detail) || (typeof data === 'string' ? data : 'Request failed');
    throw new Error(detail);
  }
  return data;
}

/* ================= AUTH & INIT ================= */
function isClientMode() {
  const qs = new URLSearchParams(window.location.search);
  return state.backendRuntime === 'php' || qs.get('client_mode') === '1';
}

async function detectBackendRuntime() {
  try {
    const res = await fetch(`${getApiBaseUrl()}/api/health`);
    if (res.ok) {
      const data = await res.json();
      if (data && data.runtime) state.backendRuntime = data.runtime;
      state.health = data || {};
    }
  } catch {
    // ignore health probe failures here; caller handles connectivity
  }
}

async function init() {
  bindEvents();
  await detectBackendRuntime();
  if (state.token) {
    try {
      const res = await api('/api/auth/me');
      state.user = res.user;
      routeByUserStatus();
      return;
    } catch {
      localStorage.removeItem('af_token');
      state.token = '';
    }
  }
  showAuthView();
}

async function showAuthView() {
  $('auth-view').classList.remove('hidden');
  $('pending-view').classList.add('hidden');
  $('app-shell').classList.add('hidden');

  const base = getApiBaseUrl();
  if ($('api-base-url-input')) $('api-base-url-input').value = base;

  try {
    await detectBackendRuntime();
    const boot = await api('/api/auth/bootstrap');
    $('first-admin-banner').classList.toggle('hidden', boot.has_users);
    $('approval-note-banner').classList.toggle('hidden', !boot.has_users);
    if ($('api-server-box')) {
      $('api-server-box').classList.toggle('hidden', !base);
    }
    if ($('api-server-status')) {
      $('api-server-status').textContent = base
        ? `Connected: ${base}`
        : `Connected (${state.backendRuntime === 'php' ? 'Hostinger PHP + SQLite' : 'Local Python Server'})`;
    }
  } catch {
    if ($('api-server-box')) $('api-server-box').classList.remove('hidden');
    if ($('api-server-form-wrap')) $('api-server-form-wrap').classList.remove('hidden');
    if ($('api-server-notice')) $('api-server-notice').classList.remove('hidden');
    if ($('api-server-status')) {
      $('api-server-status').textContent = 'Backend API unreachable. Check your deployment or enter an external backend URL above.';
    }
  }
}

function routeByUserStatus() {
  const user = state.user;
  if (!user) return showAuthView();
  if (user.status !== 'active') {
    $('auth-view').classList.add('hidden');
    $('app-shell').classList.add('hidden');
    $('pending-view').classList.remove('hidden');
    $('pending-user-email').textContent = user.email;
    $('pending-user-status').textContent = user.status.toUpperCase();
    $('pending-title').textContent =
      user.status === 'pending'
        ? 'Awaiting Admin Authorization'
        : `Account ${user.status.charAt(0).toUpperCase() + user.status.slice(1)}`;
    $('pending-desc').textContent =
      user.status === 'pending'
        ? 'Your account is created. Once the Admin approves you, click "Check Approval Status" to enter.'
        : 'Your access is currently restricted. Please contact the workspace Admin.';
    return;
  }

  $('auth-view').classList.add('hidden');
  $('pending-view').classList.add('hidden');
  $('app-shell').classList.remove('hidden');

  $('sidebar-user-name').textContent = user.name;
  $('sidebar-user-role').textContent = user.role === 'admin' ? 'Admin' : 'Authorized Member';
  $('nav-admin').classList.toggle('hidden', user.role !== 'admin');
  $('btn-quick-company').classList.toggle('hidden', user.role !== 'admin');
  $('btn-quick-project').classList.toggle('hidden', user.role !== 'admin');

  loadWorkspaceData();
}

async function loadWorkspaceData() {
  try {
    const [metaRes, accRes, stmtRes] = await Promise.all([
      api('/api/meta/options'),
      api('/api/accounts'),
      api('/api/statements'),
    ]);
    state.meta = metaRes;
    state.accounts = accRes.accounts || [];
    state.statements = stmtRes.statements || [];

    $('org-title').textContent = state.meta.organization_name || 'AccountsFlow';
    if (state.meta.last_sync_at) {
      $('sidebar-sync-status').textContent = `Last sync: ${state.meta.last_sync_at.slice(0, 16).replace('T', ' ')}`;
    }

    populateSelectors();
    renderAccounts();
    renderStatements();
    await loadMainDashboard();
    if (state.user.role === 'admin') {
      loadAdminPendingBadge();
    }
  } catch (err) {
    toast(err.message, 'error');
  }
}

function populateSelectors() {
  const accOptions = state.accounts
    .map((a) => `<option value="${a.id}">${escapeHtml(a.account_name)} (${escapeHtml(KIND_LABELS[a.account_kind] || a.bank_name)})</option>`)
    .join('');

  const prevUploadVal = $('upload-account-select').value;
  $('upload-account-select').innerHTML =
    `<option value="auto">AI Auto-Detect Account / Credit Card / Paytm / CRED (Recommended)</option>${accOptions}`;
  if (prevUploadVal && (prevUploadVal === 'auto' || state.accounts.some((a) => String(a.id) === prevUploadVal))) {
    $('upload-account-select').value = prevUploadVal;
  } else {
    $('upload-account-select').value = 'auto';
  }
  $('auto-create-wrap').classList.toggle('hidden', $('upload-account-select').value !== 'auto');
  $('ledger-filter-account').innerHTML = `<option value="">All Sources</option>${accOptions}`;
  if ($('tagger-list-account')) {
    const prevTagAcc = $('tagger-list-account').value;
    $('tagger-list-account').innerHTML = `<option value="">All Sources</option>${accOptions}`;
    if (prevTagAcc) $('tagger-list-account').value = prevTagAcc;
  }

  const stmtOptions = state.statements
    .map((s) => `<option value="${s.id}">${escapeHtml(s.filename)} (${s.untagged_count} untagged)</option>`)
    .join('');
  $('tagger-statement-filter').innerHTML = `<option value="">All Statements (Pending &amp; Tagged)</option>${stmtOptions}`;
  if (state.currentStatementFilter) $('tagger-statement-filter').value = String(state.currentStatementFilter);

  const coOptions = state.meta.companies
    .map((c) => `<option value="${c.id}">${escapeHtml(c.name)}</option>`)
    .join('');
  $('dash-filter-company').innerHTML = `<option value="">All Companies</option>${coOptions}`;
  $('acc-default-company').innerHTML = `<option value="">None</option>${coOptions}`;
  $('new-project-company').innerHTML = `<option value="">Shared (All Companies)</option>${coOptions}`;
  $('tag-company').innerHTML = `<option value="">Select company...</option>${coOptions}`;

  populateExpenseTypeSelect(state.currentClassification || 'company_expense', $('tag-expense-type') ? $('tag-expense-type').value : '');
}

function getAllowedExpenseKinds(classification, direction = 'DEBIT') {
  const norm = classification === 'business' ? 'company_expense' : (classification || 'company_expense');
  if (norm === 'personal') return ['personal'];
  if (norm === 'transfer') return ['transfer', 'income'];
  return direction === 'CREDIT' ? ['income', 'expense'] : ['expense'];
}

function populateExpenseTypeSelect(classification, selectedVal = '', direction = 'DEBIT') {
  const sel = $('tag-expense-type');
  if (!sel) return;
  const allowed = getAllowedExpenseKinds(classification, direction);
  const filtered = (state.meta.expense_types || []).filter((e) => allowed.includes(e.kind));
  const opts = filtered
    .map((e) => `<option value="${escapeHtml(e.name)}">${escapeHtml(e.name)}</option>`)
    .join('');
  const placeholder =
    classification === 'personal'
      ? 'Select personal expense type...'
      : classification === 'transfer'
      ? 'Select transfer / receipt type...'
      : 'Select business expense type...';
  sel.innerHTML = `<option value="">${placeholder}</option>${opts}`;

  const exists = filtered.some((e) => e.name === selectedVal);
  if (selectedVal && exists) {
    sel.value = selectedVal;
  } else if (selectedVal && !exists && selectedVal === sel.dataset.savedExact) {
    sel.innerHTML += `<option value="${escapeHtml(selectedVal)}">${escapeHtml(selectedVal)}</option>`;
    sel.value = selectedVal;
  } else if (classification === 'personal') {
    const defPersonal = filtered.find((e) => e.name.toLowerCase().includes('personal')) || filtered[0];
    sel.value = defPersonal ? defPersonal.name : '';
  } else {
    sel.value = '';
  }
}

function populateProjectSelect(companyId, selectedProjectId = '') {
  const projects = state.meta.projects.filter(
    (p) => !p.company_id || !companyId || String(p.company_id) === String(companyId)
  );
  const opts = projects
    .map((p) => `<option value="${p.id}">${escapeHtml(p.name)}${p.company_name ? '' : ' (Shared)'}</option>`)
    .join('');
  $('tag-project').innerHTML = `<option value="">None / General</option>${opts}`;
  if (selectedProjectId) $('tag-project').value = String(selectedProjectId);
}

/* ================= NAVIGATION ================= */
function switchPage(pageName) {
  if (pageName !== 'source-detail') {
    state.previousPage = pageName;
  }
  document.querySelectorAll('.nav-item').forEach((b) => b.classList.toggle('active', b.dataset.page === pageName));
  document.querySelectorAll('.page').forEach((p) => p.classList.toggle('hidden', p.id !== `page-${pageName}`));

  const titles = {
    dashboard: ['Main Dashboard (All)', 'Overall dashboard — click any Bank Account or Credit Card to view its statement & insights'],
    'company-dashboard': ['Company Dashboard', 'Direct Company Expenses & Brother Advances across all companies and projects'],
    'personal-dashboard': ['Personal Dashboard', 'Personal expenses separated cleanly from company accounting'],
    'credit-cards': ['Credit Card Analysis', 'Card-wise spend, Company vs Personal split, and card transactions'],
    'source-detail': ['Account / Card Dashboard', 'Statement breakdown, insights & transactions for this source'],
    accounts: ['Bank, App & Card Sources', 'Connect your 2 bank accounts, Paytm, CRED, and Credit Cards'],
    upload: ['Upload Statement', 'Import CSV, Excel (Paytm/Bank), or PDF statements with zero duplicates'],
    tagger: ['Tag Transactions (1-by-1)', 'Dedicated workflow to review and tag every transaction one by one'],
    ledger: ['Transactions Ledger', 'Search and filter every transaction across all sources'],
    bills: ['Missing Bills', 'Track and upload missing bills for Company & Brother expenses'],
    exports: ['CA Reports & Excel Sync', 'Export CA PDF / Excel, re-upload Excel edits, and sync to Google Drive & Sheets'],
    admin: ['Admin & Authorizations', 'Approve users, manage masters, and configure Google Drive & Sheets'],
  };
  const [title, sub] = titles[pageName] || ['', ''];
  $('page-title').textContent = title;
  $('page-subtitle').textContent = sub;

  if (pageName === 'dashboard') loadMainDashboard();
  if (pageName === 'company-dashboard') loadCompanyDashboard();
  if (pageName === 'personal-dashboard') loadPersonalDashboard();
  if (pageName === 'credit-cards') loadCreditCardDashboard();
  if (pageName === 'ledger') loadLedger();
  if (pageName === 'bills') loadMissingBills();
  if (pageName === 'tagger') loadQueueIntoPage({ preserveFilters: true });
  if (pageName === 'admin' && state.user.role === 'admin') loadAdminAll();
}
window.switchPage = switchPage;

function computePeriodRange(periodKey) {
  const now = new Date();
  const y = now.getFullYear();
  const m = now.getMonth();
  const pad = (n) => String(n).padStart(2, '0');
  if (periodKey === 'month') {
    const lastDay = new Date(y, m + 1, 0).getDate();
    return { from: `${y}-${pad(m + 1)}-01`, to: `${y}-${pad(m + 1)}-${pad(lastDay)}`, label: now.toLocaleString('en-US', { month: 'short', year: 'numeric' }) };
  }
  if (periodKey === 'quarter') {
    const q = Math.floor(m / 3);
    const startM = q * 3;
    const endM = startM + 2;
    const lastDay = new Date(y, endM + 1, 0).getDate();
    return { from: `${y}-${pad(startM + 1)}-01`, to: `${y}-${pad(endM + 1)}-${pad(lastDay)}`, label: `Q${q + 1} ${y}` };
  }
  if (periodKey === 'year') {
    return { from: `${y}-01-01`, to: `${y}-12-31`, label: `Year ${y}` };
  }
  return { from: '', to: '', label: 'All Time' };
}

function getDashboardFilterParams() {
  const params = new URLSearchParams();
  if ($('dash-filter-company').value) params.set('company_id', $('dash-filter-company').value);
  if ($('dash-filter-from').value) params.set('date_from', $('dash-filter-from').value);
  if ($('dash-filter-to').value) params.set('date_to', $('dash-filter-to').value);
  return params;
}

function renderModeBars(container, modes) {
  const maxMode = Math.max(...(modes || []).map((m) => m.total_debit || 0), 1);
  container.innerHTML = modes && modes.length
    ? modes
        .map((m) => {
          const pct = Math.round(((m.total_debit || 0) / maxMode) * 100);
          return `<div class="bar-row">
            <div class="bar-meta">
              <span>${escapeHtml(m.payment_mode)} (${m.txn_count} txns)</span>
              <span class="mono">${fmtMoney(m.total_debit)}</span>
            </div>
            <div class="bar-track"><div class="bar-fill" style="width:${pct}%"></div></div>
          </div>`;
        })
        .join('')
    : '<p class="muted small">No transactions yet.</p>';
}

function renderCreditCardTiles(container, cards) {
  if (!cards || !cards.length) {
    container.innerHTML = '<p class="muted small">No Credit Cards connected yet. Click "+ Add Credit Card" to add yours.</p>';
    return;
  }
  container.innerHTML = cards
    .map(
      (c) => `<button type="button" class="cc-visual-card" onclick="openSourceDetail(${c.bank_account_id || c.id})">
        <div class="cc-card-top">
          <div>
            <div style="font-size:11.5px;opacity:0.8;text-transform:uppercase;letter-spacing:0.06em">${escapeHtml(c.bank_name)}</div>
            <strong style="font-size:16px">${escapeHtml(c.account_name)}</strong>
          </div>
          <div class="cc-chip"></div>
        </div>
        <div class="cc-number">•••• •••• •••• ${escapeHtml(c.account_number_last4 || 'XXXX')}</div>
        <div>
          <div style="font-size:11px;opacity:0.75;text-transform:uppercase">Period Spend</div>
          <div class="cc-spend-val">${fmtMoney(c.total_debit)}</div>
        </div>
        <div class="cc-card-foot">
          <span>Company: ${fmtMoney(c.company_spend)} · Personal: ${fmtMoney(c.personal_spend)}</span>
          <span>Open Card →</span>
        </div>
      </button>`
    )
    .join('');
}

function renderBankAccountButtons(container, sources) {
  const nonCards = (sources || []).filter((a) => a.account_kind !== 'credit_card');
  if (!nonCards.length) {
    container.innerHTML = '<p class="muted small">No Bank Accounts or Payment Apps connected yet. Click "+ Manage Sources" to add yours.</p>';
    return;
  }
  container.innerHTML = nonCards
    .map(
      (a) => `<button type="button" class="source-btn-card" onclick="openSourceDetail(${a.bank_account_id || a.id})">
        <div class="source-btn-top">
          <div>
            <strong>${escapeHtml(a.account_name)}</strong>
            <div class="muted small">${escapeHtml(a.bank_name)}${a.account_number_last4 ? ` ••••${escapeHtml(a.account_number_last4)}` : ''}</div>
          </div>
          ${kindBadge(a.account_kind)}
        </div>
        <div>
          <span class="muted tiny">Spend in Period</span>
          <div class="source-btn-spend text-red">${fmtMoney(a.total_debit)}</div>
        </div>
        <div class="source-btn-meta">
          <span>Inflow: ${fmtMoney(a.total_credit)}</span>
          <span>CC Bills: ${fmtMoney(a.cc_bills_or_transfers_paid)}</span>
          <span>${a.untagged_count > 0 ? `<span class="badge badge-amber">${a.untagged_count} untagged</span>` : '<span class="badge badge-green">Tagged</span>'}</span>
        </div>
      </button>`
    )
    .join('');
}

async function loadMainDashboard() {
  const params = getDashboardFilterParams();
  params.set('scope', 'all');
  const accParams = new URLSearchParams();
  if ($('dash-filter-from').value) accParams.set('date_from', $('dash-filter-from').value);
  if ($('dash-filter-to').value) accParams.set('date_to', $('dash-filter-to').value);

  const [data, accPeriodRes] = await Promise.all([
    api(`/api/summary?${params.toString()}`),
    api(`/api/accounts?${accParams.toString()}`),
  ]);
  const ov = data.overview || {};
  const periodAccounts = accPeriodRes.accounts || [];

  $('kpi-co-exp-debit').textContent = fmtMoney(ov.company_expense_debits);
  $('kpi-co-exp-sub').textContent = `${ov.company_expense_count || 0} direct company txns`;
  $('kpi-brother-debit').textContent = fmtMoney(ov.brother_advance_debits);
  $('kpi-brother-sub').textContent = `${ov.brother_advance_count || 0} advances to brother`;
  $('kpi-per-debit').textContent = fmtMoney(ov.personal_debits);
  $('kpi-per-sub').textContent = `${ov.personal_count || 0} personal txns`;
  $('kpi-missing-bills').textContent = ov.business_bills_missing_count || 0;
  $('kpi-missing-bills-amt').textContent = `${fmtMoney(ov.business_bills_missing_amount)} unbilled · ${ov.untagged_count || 0} untagged`;

  $('sidebar-untagged-badge').textContent = ov.untagged_count || 0;
  $('sidebar-missing-bills-badge').textContent = ov.business_bills_missing_count || 0;

  renderBankAccountButtons($('home-bank-buttons-grid'), periodAccounts);
  renderCreditCardTiles($('home-credit-cards-grid'), periodAccounts.filter((a) => a.account_kind === 'credit_card'));

  const buckets = data.by_bucket || [];
  $('summary-bucket-table').innerHTML = buckets.length
    ? `<table><thead><tr><th>Transaction Bucket</th><th class="num">Txns</th><th class="num">Outflow (Debit)</th><th class="num">Inflow (Credit)</th><th class="num">Bills Yes / No</th></tr></thead><tbody>
      ${buckets
        .map(
          (b) => `<tr>
            <td>${bucketBadge(b.bucket)} <strong style="margin-left:6px">${escapeHtml(b.label)}</strong></td>
            <td class="num">${b.txn_count}</td>
            <td class="num text-red">${fmtMoney(b.total_debit)}</td>
            <td class="num text-green">${fmtMoney(b.total_credit)}</td>
            <td class="num">${b.bills_yes || 0} / <span class="${b.bills_no ? 'text-red' : ''}">${b.bills_no || 0}</span></td>
          </tr>`
        )
        .join('')}
      </tbody></table>`
    : '<p class="muted small">Upload and tag statements to see your combined 3-bucket summary.</p>';

  const ccBills = data.cc_bill_payments || [];
  $('home-cc-bills-table').innerHTML = ccBills.length
    ? `<table><thead><tr><th>Date</th><th>Paid From</th><th>Description</th><th class="num">Amount</th></tr></thead><tbody>
      ${ccBills
        .map(
          (p) => `<tr>
            <td class="mono small">${escapeHtml(p.txn_date)}</td>
            <td><strong>${escapeHtml(p.account_name)}</strong></td>
            <td class="small">${escapeHtml(p.description || p.raw_narration)}</td>
            <td class="num">${fmtMoney(p.amount)}</td>
          </tr>`
        )
        .join('')}
      </tbody></table>`
    : '<p class="muted small">No Credit Card bill payments or self transfers recorded in this period.</p>';

  renderModeBars($('summary-mode-bars'), data.by_payment_mode);

  $('summary-month-table').innerHTML = data.by_month.length
    ? `<table><thead><tr><th>Month</th><th class="num">Txns</th><th class="num">Company Paid</th><th class="num">Gave Brother</th><th class="num">Personal</th><th class="num">Business Inflow</th></tr></thead><tbody>
      ${data.by_month
        .map(
          (m) => `<tr>
            <td class="mono"><strong>${escapeHtml(m.month)}</strong></td>
            <td class="num">${m.txn_count}</td>
            <td class="num text-red">${fmtMoney(m.company_expense_debit)}</td>
            <td class="num text-amber">${fmtMoney(m.brother_advance_debit)}</td>
            <td class="num">${fmtMoney(m.personal_debit)}</td>
            <td class="num text-green">${fmtMoney(m.business_credit)}</td>
          </tr>`
        )
        .join('')}
      </tbody></table>`
    : '<p class="muted small">Monthly summary appears once statements are uploaded.</p>';
}

async function openSourceDetail(accountId, keepPeriod = false) {
  state.detailAccountId = Number(accountId);
  if (!keepPeriod) {
    state.detailPeriod = state.homePeriod || 'all';
  }
  document.querySelectorAll('#detail-period-pills .seg-pill').forEach((b) => {
    b.classList.toggle('active', b.dataset.period === state.detailPeriod);
  });
  const range = computePeriodRange(state.detailPeriod);
  $('detail-period-label').textContent = range.label;

  const prev = state.previousPage || 'dashboard';
  document.querySelectorAll('.nav-item').forEach((b) => b.classList.remove('active'));
  document.querySelectorAll('.page').forEach((p) => p.classList.toggle('hidden', p.id !== 'page-source-detail'));
  state.previousPage = prev;

  const params = new URLSearchParams();
  if (range.from) params.set('date_from', range.from);
  if (range.to) params.set('date_to', range.to);

  const data = await api(`/api/accounts/${accountId}/detail?${params.toString()}`);
  const acc = data.account;
  const ov = (data.summary && data.summary.overview) || {};

  $('page-title').textContent = acc.account_name;
  $('page-subtitle').textContent = `${KIND_LABELS[acc.account_kind] || acc.account_kind} · ${acc.bank_name}${acc.account_number_last4 ? ` ••••${acc.account_number_last4}` : ''}`;

  $('detail-title').textContent = acc.account_name;
  $('detail-kind-badge').textContent = KIND_LABELS[acc.account_kind] || acc.account_kind;
  $('detail-subtitle').textContent = `${acc.bank_name}${acc.account_number_last4 ? ` ••••${acc.account_number_last4}` : ''} · Scope: ${acc.account_scope}`;

  $('detail-kpi-debit').textContent = fmtMoney(ov.total_debits);
  $('detail-kpi-credit').textContent = `Credits/Inflow: ${fmtMoney(ov.total_credits)}`;
  $('detail-kpi-company').textContent = fmtMoney(ov.company_expense_debits);
  $('detail-kpi-brother').textContent = `Brother: ${fmtMoney(ov.brother_advance_debits)}`;
  $('detail-kpi-personal').textContent = fmtMoney(ov.personal_debits);
  $('detail-kpi-untagged').textContent = `${ov.untagged_count || 0} untagged`;
  $('detail-kpi-transfers').textContent = fmtMoney(ov.transfer_volume);
  $('detail-kpi-missing').textContent = `${ov.business_bills_missing_count || 0} missing bills`;

  $('detail-expense-table').innerHTML = (data.summary.by_expense_type || []).length
    ? `<table><thead><tr><th>Expense Type</th><th class="num">Txns</th><th class="num">Outflow</th><th class="num">UPI</th><th class="num">Cash</th></tr></thead><tbody>
      ${data.summary.by_expense_type
        .map(
          (e) => `<tr>
            <td><strong>${escapeHtml(e.expense_type)}</strong></td>
            <td class="num">${e.txn_count}</td>
            <td class="num">${fmtMoney(e.total_debit)}</td>
            <td class="num muted">${fmtMoney(e.upi_debit)}</td>
            <td class="num muted">${fmtMoney(e.cash_debit)}</td>
          </tr>`
        )
        .join('')}
      </tbody></table>`
    : '<p class="muted small">No transactions in this period.</p>';

  $('detail-month-table').innerHTML = (data.summary.by_month || []).length
    ? `<table><thead><tr><th>Month</th><th class="num">Company</th><th class="num">Brother</th><th class="num">Personal</th><th class="num">Inflow</th></tr></thead><tbody>
      ${data.summary.by_month
        .map(
          (m) => `<tr>
            <td class="mono"><strong>${escapeHtml(m.month)}</strong></td>
            <td class="num text-red">${fmtMoney(m.company_expense_debit)}</td>
            <td class="num text-amber">${fmtMoney(m.brother_advance_debit)}</td>
            <td class="num">${fmtMoney(m.personal_debit)}</td>
            <td class="num text-green">${fmtMoney(m.business_credit)}</td>
          </tr>`
        )
        .join('')}
      </tbody></table>`
    : '<p class="muted small">No monthly breakdown yet.</p>';

  $('detail-statements-table').innerHTML = (data.statements || []).length
    ? `<table><thead><tr><th>File</th><th>Period</th><th class="num">Rows</th><th>Action</th></tr></thead><tbody>
      ${data.statements
        .map(
          (s) => `<tr>
            <td><strong>${escapeHtml(s.filename)}</strong></td>
            <td class="mono small">${escapeHtml(s.period_start || '-')} → ${escapeHtml(s.period_end || '-')}</td>
            <td class="num">${s.imported_rows}</td>
            <td><button class="btn btn-primary btn-xs" onclick="openQueuePage({ statement_id: ${s.id} })">Tag (${s.untagged_count || 0})</button></td>
          </tr>`
        )
        .join('')}
      </tbody></table>`
    : '<p class="muted small">No statements uploaded for this source yet.</p>';

  const ccPay = data.related_cc_payments || [];
  $('detail-cc-payments-table').innerHTML = ccPay.length
    ? `<table><thead><tr><th>Date</th><th>Account</th><th>Description</th><th class="num">Amount</th></tr></thead><tbody>
      ${ccPay
        .map(
          (p) => `<tr>
            <td class="mono small">${escapeHtml(p.txn_date)}</td>
            <td>${escapeHtml(p.account_name)}</td>
            <td class="small">${escapeHtml(p.description || p.raw_narration)}</td>
            <td class="num">${fmtMoney(p.amount)}</td>
          </tr>`
        )
        .join('')}
      </tbody></table>`
    : '<p class="muted small">No Credit Card bill payments linked yet.</p>';

  const emiSum = (data.summary && data.summary.emi_summary) || {};
  const isCard = acc.account_kind === 'credit_card' || (emiSum.total_count || 0) > 0;
  if ($('detail-emi-section')) {
    $('detail-emi-section').classList.toggle('hidden', !isCard);
    if (isCard) {
      renderEmiSummarySection('detail', emiSum, $('detail-emi-table'), null);
    }
  }

  $('detail-txn-count').textContent = (data.transactions || []).length;
  renderTransactionTable($('detail-txns-table'), data.transactions || []);
}
window.openSourceDetail = openSourceDetail;

function emiComponentBadge(comp) {
  if (comp === 'principal') return '<span class="badge badge-blue">Principal</span>';
  if (comp === 'interest') return '<span class="badge badge-amber">Extra / Interest</span>';
  if (comp === 'tax') return '<span class="badge badge-purple">Tax (GST)</span>';
  if (comp === 'charges') return '<span class="badge badge-red">Charges</span>';
  return '<span class="badge badge-slate">EMI</span>';
}

function renderEmiSummarySection(prefix, emiSummary, tableEl, repaymentsEl) {
  const s = emiSummary || {};
  const p = s.principal || { count: 0, amount: 0 };
  const i = s.interest || { count: 0, amount: 0 };
  const t = s.tax || { count: 0, amount: 0 };
  const c = s.charges || { count: 0, amount: 0 };

  if ($(`${prefix}-emi-principal`)) $(`${prefix}-emi-principal`).textContent = fmtMoney(p.amount);
  if ($(`${prefix}-emi-principal-sub`)) $(`${prefix}-emi-principal-sub`).textContent = `${p.count || 0} installments`;
  if ($(`${prefix}-emi-interest`)) $(`${prefix}-emi-interest`).textContent = fmtMoney(i.amount);
  if ($(`${prefix}-emi-interest-sub`)) $(`${prefix}-emi-interest-sub`).textContent = `${i.count || 0} interest entries`;
  if ($(`${prefix}-emi-tax`)) $(`${prefix}-emi-tax`).textContent = fmtMoney(t.amount);
  if ($(`${prefix}-emi-tax-sub`)) $(`${prefix}-emi-tax-sub`).textContent = `${t.count || 0} tax entries`;
  if ($(`${prefix}-emi-charges`)) $(`${prefix}-emi-charges`).textContent = fmtMoney(c.amount);
  if ($(`${prefix}-emi-charges-sub`)) $(`${prefix}-emi-charges-sub`).textContent = `${c.count || 0} fee entries`;

  const items = s.items || [];
  if (tableEl) {
    window._txnCache = window._txnCache || {};
    items.forEach((x) => (window._txnCache[x.id] = x));
    tableEl.innerHTML = items.length
      ? `<table><thead><tr><th>Date</th><th>Card</th><th>Component</th><th>Plan / Details</th><th class="num">Amount</th><th>Status</th></tr></thead><tbody>
        ${items
          .map(
            (r) => `<tr class="clickable-row" onclick="openSingleTransaction(${r.id})">
              <td class="mono small">${escapeHtml(r.txn_date)}</td>
              <td class="small">${escapeHtml(r.account_name || '-')}</td>
              <td>${emiComponentBadge(r.emi_component)}</td>
              <td>
                <strong>${escapeHtml(r.emi_plan || r.expense_type || 'EMI')}</strong>
                <div class="muted tiny">${escapeHtml((r.description || r.raw_narration || '').slice(0, 62))}</div>
              </td>
              <td class="num text-red"><strong>${fmtMoney(r.amount)}</strong></td>
              <td><span class="badge ${r.tag_status === 'tagged' ? 'badge-green' : 'badge-amber'}">${escapeHtml(r.tag_status)}</span></td>
            </tr>`
          )
          .join('')}
        </tbody></table>`
      : '<p class="muted small">No EMI / Tax / Card Charges detected yet. Click <strong>Auto-Detect &amp; Tag EMI Now</strong> to scan existing statements.</p>';
  }

  const pays = s.card_repayments || [];
  if (repaymentsEl) {
    repaymentsEl.innerHTML = pays.length
      ? `<table><thead><tr><th>Date</th><th>Paid Via / Received On</th><th>Mode &amp; Details</th><th class="num">Amount</th></tr></thead><tbody>
        ${pays
          .map(
            (r) => `<tr>
              <td class="mono small">${escapeHtml(r.txn_date)}</td>
              <td><strong>${escapeHtml(r.account_name)}</strong><div class="muted tiny">${escapeHtml(KIND_LABELS[r.account_kind] || r.bank_name)}</div></td>
              <td class="small">
                <span class="badge ${r.direction === 'CREDIT' ? 'badge-green' : 'badge-blue'}">${r.direction === 'CREDIT' ? 'Received on Card' : 'Paid From Source'}</span>
                ${escapeHtml((r.description || r.raw_narration || '').slice(0, 56))}
              </td>
              <td class="num ${r.direction === 'CREDIT' ? 'text-green' : 'text-red'}"><strong>${fmtMoney(r.amount)}</strong></td>
            </tr>`
          )
          .join('')}
        </tbody></table>`
      : '<p class="muted small">Upload Bank, Paytm or CRED statements showing card bill payments (or card credits) to track how EMIs/cards were paid.</p>';
  }
}

async function runAutoDetectEmi(bankAccountId = null) {
  try {
    const res = await api('/api/transactions/auto-detect-emi', {
      method: 'POST',
      body: JSON.stringify({ bank_account_id: bankAccountId || null, auto_tag_untagged: true }),
    });
    toast(
      `Scanned ${res.scanned_count || 0} entries · Detected ${res.detected_count || 0} EMI/Charge items · Auto-tagged ${res.tagged_count || 0} new entries!`,
      'success'
    );
    await refreshActiveViewsAfterDelete();
  } catch (err) {
    toast(err.message, 'error');
  }
}

async function loadCompanyDashboard() {
  const [sumData, txnsData] = await Promise.all([
    api('/api/summary?scope=company'),
    api('/api/transactions?classification=business&limit=200'),
  ]);
  const ov = sumData.overview || {};
  $('co-kpi-direct').textContent = fmtMoney(ov.company_expense_debits);
  $('co-kpi-direct-sub').textContent = `${ov.company_expense_count || 0} direct txns`;
  $('co-kpi-brother').textContent = fmtMoney(ov.brother_advance_debits);
  $('co-kpi-brother-sub').textContent = `${ov.brother_advance_count || 0} brother advances`;
  $('co-kpi-total').textContent = fmtMoney(ov.business_debits);
  $('co-kpi-inflow').textContent = `Inflow: ${fmtMoney(ov.business_credits)}`;
  $('co-kpi-missing').textContent = ov.business_bills_missing_count || 0;
  $('co-kpi-missing-amt').textContent = `${fmtMoney(ov.business_bills_missing_amount)} unbilled`;

  $('co-company-table').innerHTML = sumData.by_company.length
    ? `<table><thead><tr><th>Company</th><th>Bucket</th><th class="num">Txns</th><th class="num">Outflow</th><th class="num">Missing Bills</th></tr></thead><tbody>
      ${sumData.by_company
        .map(
          (c) => `<tr>
            <td><strong>${escapeHtml(c.company_name)}</strong></td>
            <td>${bucketBadge(c.classification)}</td>
            <td class="num">${c.txn_count}</td>
            <td class="num text-red">${fmtMoney(c.total_debit)}</td>
            <td class="num">${c.missing_bills}</td>
          </tr>`
        )
        .join('')}
      </tbody></table>`
    : '<p class="muted small">No company expenses tagged yet.</p>';

  $('co-project-table').innerHTML = sumData.by_project.length
    ? `<table><thead><tr><th>Company</th><th>Project</th><th class="num">Txns</th><th class="num">Outflow</th></tr></thead><tbody>
      ${sumData.by_project
        .map(
          (p) => `<tr>
            <td>${escapeHtml(p.company_name)}</td>
            <td><strong>${escapeHtml(p.project_name)}</strong></td>
            <td class="num">${p.txn_count}</td>
            <td class="num">${fmtMoney(p.total_debit)}</td>
          </tr>`
        )
        .join('')}
      </tbody></table>`
    : '<p class="muted small">No project expenses tagged yet.</p>';

  $('co-expense-table').innerHTML = sumData.by_expense_type.length
    ? `<table><thead><tr><th>Expense Type</th><th class="num">Outflow</th><th class="num">UPI</th><th class="num">Cash</th></tr></thead><tbody>
      ${sumData.by_expense_type
        .map(
          (e) => `<tr>
            <td><strong>${escapeHtml(e.expense_type)}</strong></td>
            <td class="num">${fmtMoney(e.total_debit)}</td>
            <td class="num muted">${fmtMoney(e.upi_debit)}</td>
            <td class="num muted">${fmtMoney(e.cash_debit)}</td>
          </tr>`
        )
        .join('')}
      </tbody></table>`
    : '<p class="muted small">No company expense categories yet.</p>';

  renderModeBars($('co-mode-bars'), sumData.by_payment_mode);
  renderTransactionTable($('co-txns-table'), txnsData.transactions || []);
}

async function loadPersonalDashboard() {
  const [sumData, txnsData] = await Promise.all([
    api('/api/summary?scope=personal'),
    api('/api/transactions?classification=personal&limit=200'),
  ]);
  const ov = sumData.overview || {};
  $('per-kpi-debit').textContent = fmtMoney(ov.personal_debits);
  $('per-kpi-count').textContent = `${ov.personal_count || 0} tagged personal txns`;
  $('per-kpi-credit').textContent = fmtMoney(ov.personal_credits);
  const activeAccounts = (sumData.by_account || []).filter((a) => (a.txn_count || 0) > 0).length;
  $('per-kpi-accounts').textContent = activeAccounts;

  $('per-expense-table').innerHTML = sumData.by_expense_type.length
    ? `<table><thead><tr><th>Category</th><th class="num">Txns</th><th class="num">Outflow</th><th class="num">UPI</th><th class="num">Cash</th></tr></thead><tbody>
      ${sumData.by_expense_type
        .map(
          (e) => `<tr>
            <td><strong>${escapeHtml(e.expense_type)}</strong></td>
            <td class="num">${e.txn_count}</td>
            <td class="num">${fmtMoney(e.total_debit)}</td>
            <td class="num muted">${fmtMoney(e.upi_debit)}</td>
            <td class="num muted">${fmtMoney(e.cash_debit)}</td>
          </tr>`
        )
        .join('')}
      </tbody></table>`
    : '<p class="muted small">No personal transactions tagged yet.</p>';

  renderModeBars($('per-mode-bars'), sumData.by_payment_mode);
  renderTransactionTable($('per-txns-table'), txnsData.transactions || []);
}

async function loadCreditCardDashboard() {
  const [sumData, txnsData] = await Promise.all([
    api('/api/summary?scope=credit_card'),
    api('/api/transactions?account_kind=credit_card&limit=200'),
  ]);
  const ov = sumData.overview || {};
  $('cc-kpi-total').textContent = fmtMoney(ov.total_debits);
  $('cc-kpi-count').textContent = `${ov.total_count || 0} card transactions`;
  $('cc-kpi-company').textContent = fmtMoney(ov.company_expense_debits);
  $('cc-kpi-brother').textContent = `Brother: ${fmtMoney(ov.brother_advance_debits)}`;
  $('cc-kpi-personal').textContent = fmtMoney(ov.personal_debits);
  $('cc-kpi-credits').textContent = `Credits/Refunds: ${fmtMoney(ov.total_credits)}`;
  $('cc-kpi-untagged').textContent = ov.untagged_count || 0;
  $('cc-kpi-missing-bills').textContent = `${ov.business_bills_missing_count || 0} missing bills`;

  const cards = sumData.by_card || [];
  renderCreditCardTiles($('cc-cards-grid-page'), cards);
  $('cc-cards-table').innerHTML = cards.length
    ? `<table><thead><tr><th>Credit Card</th><th class="num">Company</th><th class="num">Brother</th><th class="num">Personal</th><th class="num">Total Spend</th><th>Action</th></tr></thead><tbody>
      ${cards
        .map(
          (c) => `<tr class="clickable-row" onclick="openSourceDetail(${c.bank_account_id})">
            <td><strong>${escapeHtml(c.account_name)}</strong><div class="muted small">${escapeHtml(c.bank_name)}${c.account_number_last4 ? ` ••••${escapeHtml(c.account_number_last4)}` : ''}</div></td>
            <td class="num">${fmtMoney(c.company_spend)}</td>
            <td class="num text-amber">${fmtMoney(c.brother_spend)}</td>
            <td class="num">${fmtMoney(c.personal_spend)}</td>
            <td class="num text-red"><strong>${fmtMoney(c.total_debit)}</strong></td>
            <td><button class="btn btn-primary btn-xs" onclick="event.stopPropagation();openSourceDetail(${c.bank_account_id})">Open Card</button></td>
          </tr>`
        )
        .join('')}
      </tbody></table>`
    : '<p class="muted small">No Credit Cards added yet. Go to "Bank, App & Card Sources" to add your Credit Cards.</p>';

  $('cc-expense-table').innerHTML = sumData.by_expense_type.length
    ? `<table><thead><tr><th>Category</th><th class="num">Txns</th><th class="num">Spend</th></tr></thead><tbody>
      ${sumData.by_expense_type
        .map(
          (e) => `<tr>
            <td><strong>${escapeHtml(e.expense_type)}</strong></td>
            <td class="num">${e.txn_count}</td>
            <td class="num">${fmtMoney(e.total_debit)}</td>
          </tr>`
        )
        .join('')}
      </tbody></table>`
    : '<p class="muted small">Upload a Credit Card statement to view category analysis.</p>';

  renderEmiSummarySection('cc', sumData.emi_summary || {}, $('cc-emi-table'), $('cc-how-paid-table'));
  renderTransactionTable($('cc-txns-table'), txnsData.transactions || []);
}

/* ================= ACCOUNTS & STATEMENTS ================= */
function renderAccounts() {
  $('accounts-count-badge').textContent = state.accounts.length;
  const wrap = $('accounts-list');
  if (!state.accounts.length) {
    wrap.innerHTML = '<p class="muted small">No sources connected yet. Add your 2 Bank Accounts, Paytm, CRED, and Credit Cards on the left.</p>';
    return;
  }
  wrap.innerHTML = state.accounts
    .map(
      (a) => `<div class="account-item">
        <div>
          <div class="row-gap-sm">
            <strong>${escapeHtml(a.account_name)}</strong>
            ${kindBadge(a.account_kind)}
            <span class="badge ${a.account_scope === 'personal' ? 'badge-purple' : 'badge-slate'}">${escapeHtml(a.account_scope)}</span>
          </div>
          <div class="muted small">${escapeHtml(a.bank_name)}${a.account_number_last4 ? ` ••••${escapeHtml(a.account_number_last4)}` : ''} · ${a.statement_count || 0} statements · ${a.txn_count || 0} txns</div>
        </div>
        <div class="row-gap-sm">
          <button class="btn btn-secondary btn-xs" onclick="openSourceDetail(${a.id})">Open Insights</button>
          ${a.untagged_count > 0 ? `<button class="btn btn-accent btn-xs" onclick="openQueuePage({ bank_account_id: ${a.id} })">Tag ${a.untagged_count}</button>` : '<span class="badge badge-green">All tagged</span>'}
          <button class="btn btn-danger btn-xs" onclick="deleteAccount(${a.id}, '${escapeHtml(a.account_name)}')">Delete</button>
        </div>
      </div>`
    )
    .join('');
}

function renderStatements() {
  const wrap = $('statements-table-wrap');
  if (!state.statements.length) {
    wrap.innerHTML = '<p class="muted small">No statements uploaded yet.</p>';
    return;
  }
  wrap.innerHTML = `<table>
    <thead>
      <tr>
        <th>File</th>
        <th>Source</th>
        <th>Period</th>
        <th class="num">Imported</th>
        <th class="num">Untagged</th>
        <th>Actions</th>
      </tr>
    </thead>
    <tbody>
      ${state.statements
        .map(
          (s) => `<tr>
            <td><strong>${escapeHtml(s.filename)}</strong> <span class="badge badge-slate">${escapeHtml((s.file_type || '').toUpperCase())}</span></td>
            <td>
              <select class="small" style="padding:4px 8px;min-width:140px" onchange="reassignStatement(${s.id}, this.value)">
                ${state.accounts
                  .map(
                    (a) => `<option value="${a.id}" ${a.id === s.bank_account_id ? 'selected' : ''}>${escapeHtml(a.account_name)}</option>`
                  )
                  .join('')}
              </select>
            </td>
            <td class="mono small">${escapeHtml(s.period_start || '-')} → ${escapeHtml(s.period_end || '-')}</td>
            <td class="num">${s.imported_rows}${s.duplicate_rows || s.cross_duplicate_rows ? ` <span class="muted small">(${s.duplicate_rows + (s.cross_duplicate_rows || 0)} dup skipped)</span>` : ''}</td>
            <td class="num">${s.untagged_count > 0 ? `<span class="badge badge-amber">${s.untagged_count} pending</span>` : '<span class="badge badge-green">Done</span>'}</td>
            <td class="row-gap-sm">
              <button class="btn btn-primary btn-xs" onclick="openQueuePage({ statement_id: ${s.id} })">
                ${s.untagged_count > 0 ? 'Tag Queue' : 'Edit'}
              </button>
              <button class="btn btn-secondary btn-xs" onclick="downloadPdfNow(${s.id})">PDF</button>
              <button class="btn btn-secondary btn-xs" onclick="downloadExcelNow(${s.id})">Excel</button>
              <button class="btn btn-danger btn-xs" onclick="deleteStatement(${s.id}, '${escapeHtml(s.filename)}')">Delete</button>
            </td>
          </tr>`
        )
        .join('')}
    </tbody>
  </table>`;
}

/* ================= LEDGER & MISSING BILLS ================= */
async function loadLedger() {
  const params = new URLSearchParams();
  if ($('ledger-search').value.trim()) params.set('search', $('ledger-search').value.trim());
  if ($('ledger-filter-account').value) params.set('bank_account_id', $('ledger-filter-account').value);
  if ($('ledger-filter-status').value) params.set('tag_status', $('ledger-filter-status').value);
  if ($('ledger-filter-class').value) params.set('classification', $('ledger-filter-class').value);
  if ($('ledger-filter-mode').value) params.set('payment_mode', $('ledger-filter-mode').value);

  const data = await api(`/api/transactions?${params.toString()}`);
  $('ledger-total-count').textContent = data.total;
  renderTransactionTable($('ledger-table-wrap'), data.transactions);
}

async function loadMissingBills() {
  const data = await api('/api/transactions?classification=business&bill_available=0&tag_status=tagged');
  const debitsOnly = (data.transactions || []).filter((t) => t.direction === 'DEBIT');
  renderTransactionTable($('missing-bills-table-wrap'), debitsOnly);
}

function renderTransactionTable(container, txns) {
  if (!txns.length) {
    container.innerHTML = '<p class="muted small">No matching transactions found.</p>';
    return;
  }
  window._txnCache = window._txnCache || {};
  txns.forEach((t) => (window._txnCache[t.id] = t));

  container.innerHTML = `<table>
    <thead>
      <tr>
        <th>Date</th>
        <th>Source</th>
        <th>Bucket</th>
        <th>Payee / Description</th>
        <th>Company / Project</th>
        <th>Mode</th>
        <th>Bill</th>
        <th class="num">Amount</th>
        <th>Status</th>
        <th></th>
      </tr>
    </thead>
    <tbody>
      ${txns
        .map((t) => {
          const isDebit = t.direction === 'DEBIT';
          const statusCls = t.tag_status === 'tagged' ? 'badge-green' : t.tag_status === 'skipped' ? 'badge-slate' : 'badge-amber';
          const companyLabel =
            t.classification === 'personal'
              ? '<span class="muted">Personal</span>'
              : t.classification === 'transfer'
              ? '<span class="muted">Transfer / CC Bill</span>'
              : `${escapeHtml(t.company_name || '-')}${t.project_name ? ` / <span class="muted">${escapeHtml(t.project_name)}</span>` : ''}`;
          return `<tr class="clickable-row" onclick="openSingleTransaction(${t.id})">
            <td class="mono small">${escapeHtml(t.txn_date)}</td>
            <td>${escapeHtml(t.account_name)}${t.merged_sources && t.merged_sources.includes(',') ? ` <span class="badge badge-green" title="Merged across ${escapeHtml(t.merged_sources)}">Merged</span>` : ''}</td>
            <td>${bucketBadge(t.classification)}</td>
            <td>
              <strong>${escapeHtml(t.description || t.extracted_payee || 'Transaction')}</strong>
              <button type="button" class="inline-vendor-btn" onclick="event.stopPropagation();jumpToSimilarVendor(${t.id})" title="Find all similar transactions for this vendor">Find Similar</button>
              <div class="muted tiny" style="text-transform:none;font-weight:400">${escapeHtml((t.raw_narration || '').slice(0, 62))}</div>
            </td>
            <td>${companyLabel}</td>
            <td><span class="badge badge-slate">${escapeHtml(t.payment_mode || t.detected_mode || '-')}</span></td>
            <td>${t.bill_available ? '<span class="badge badge-green">Yes</span>' : '<span class="badge badge-red">No</span>'}</td>
            <td class="num ${isDebit ? 'text-red' : 'text-green'}">
              ${isDebit ? '-' : '+'}${fmtMoney(t.amount)}
              ${t.original_currency && t.original_currency !== 'INR' && t.original_amount ? `<div class="muted tiny" style="font-weight:500">${Number(t.original_amount).toLocaleString('en-IN')} ${escapeHtml(t.original_currency)}</div>` : ''}
            </td>
            <td><span class="badge ${statusCls}">${escapeHtml(t.tag_status)}</span></td>
            <td><button class="btn btn-danger btn-xs" type="button" onclick="event.stopPropagation();deleteTransaction(${t.id})">Delete</button></td>
          </tr>`;
        })
        .join('')}
    </tbody>
  </table>`;
}

async function refreshActiveViewsAfterDelete() {
  await loadWorkspaceData();
  if (!$('page-source-detail').classList.contains('hidden') && state.detailAccountId) {
    await openSourceDetail(state.detailAccountId, true);
  }
  if (!$('page-company-dashboard').classList.contains('hidden')) await loadCompanyDashboard();
  if (!$('page-personal-dashboard').classList.contains('hidden')) await loadPersonalDashboard();
  if (!$('page-credit-cards').classList.contains('hidden')) await loadCreditCardDashboard();
  if (!$('page-ledger').classList.contains('hidden')) await loadLedger();
  if (!$('page-bills').classList.contains('hidden')) await loadMissingBills();
}

window.deleteTransaction = async function (txnId) {
  if (!confirm('Delete this transaction entry permanently?')) return false;
  try {
    await api(`/api/transactions/${txnId}`, { method: 'DELETE' });
    toast('Transaction deleted', 'success');
    await refreshActiveViewsAfterDelete();
    return true;
  } catch (err) {
    toast(err.message, 'error');
    return false;
  }
};

window.deleteAccount = async function (accountId, name) {
  if (!confirm(`Delete "${name}" and ALL of its statements and transactions?`)) return false;
  try {
    await api(`/api/accounts/${accountId}`, { method: 'DELETE' });
    toast(`Deleted "${name}"`, 'success');
    if (state.detailAccountId === Number(accountId)) {
      state.detailAccountId = null;
      switchPage(state.previousPage || 'dashboard');
    }
    await refreshActiveViewsAfterDelete();
    return true;
  } catch (err) {
    toast(err.message, 'error');
    return false;
  }
};

window.deleteStatement = async function (statementId, filename) {
  if (!confirm(`Delete statement "${filename}" and all transactions imported from it?`)) return false;
  try {
    await api(`/api/statements/${statementId}`, { method: 'DELETE' });
    toast(`Deleted statement "${filename}"`, 'success');
    await refreshActiveViewsAfterDelete();
    return true;
  } catch (err) {
    toast(err.message, 'error');
    return false;
  }
};

window.reassignStatement = async function (statementId, newAccountId) {
  try {
    const res = await api(`/api/statements/${statementId}/account`, {
      method: 'PATCH',
      body: JSON.stringify({ bank_account_id: Number(newAccountId) }),
    });
    toast(`Moved statement to ${res.account_name}`, 'success');
    await refreshActiveViewsAfterDelete();
  } catch (err) {
    toast(err.message, 'error');
  }
};

/* ================= DEDICATED TAGGING WORKFLOW (LIST VIEW + SIMILAR VENDOR BULK + FOCUS) ================= */
function extractVendorKey(txn) {
  let raw = (txn && (txn.extracted_payee || txn.raw_narration)) || '';
  raw = String(raw)
    .replace(/\b(money\s+sent\s+to|sent\s+to|paid\s+to|transfer\s+to|received\s+from|payment\s+(?:to|from)|paid\s+via)\b/gi, ' ')
    .replace(/\b(UPI|IMPS|NEFT|RTGS|POS|ATM|DR|CR|TO|FROM|BY|PAID|PAYTM|CRED|SO|S\/O|DO|D\/O|WO|W\/O)\b/gi, ' ')
    .replace(/[a-zA-Z0-9._-]+@[a-zA-Z0-9._-]+/g, ' ')
    .replace(/\b\d{5,}\b/g, ' ')
    .replace(/[/|_*-]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
  const words = raw.split(' ').filter((w) => w.length >= 2 && !/^\d+$/.test(w));
  return (words.slice(0, 2).join(' ') || words[0] || txn.extracted_payee || 'Transaction').trim();
}

function normalizeVendorToken(text) {
  return String(text || '')
    .toLowerCase()
    .replace(/[^a-z0-9\s]/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
}

function getTxnSearchHaystack(t) {
  return normalizeVendorToken(
    [t.extracted_payee, t.description, t.raw_narration, t.upi_id, t.reference_no, t.account_name].filter(Boolean).join(' ')
  );
}

function findMatchingTransactions(term, pool) {
  const clean = normalizeVendorToken(term);
  if (!clean) return [];
  const words = clean.split(' ').filter((w) => w.length >= 3);
  return (pool || []).filter((t) => {
    const hay = getTxnSearchHaystack(t);
    if (hay.includes(clean)) return true;
    // Also match near-variants like "shadab food" <-> "shadab foods" using singular stem
    const stem = clean.endsWith('s') && clean.length > 4 ? clean.slice(0, -1) : clean;
    if (stem.length >= 4 && hay.includes(stem)) return true;
    return words.length >= 2 && words.every((w) => hay.includes(w.endsWith('s') && w.length > 4 ? w.slice(0, -1) : w));
  });
}

function buildVendorStats(txns) {
  const groups = {};
  (txns || []).forEach((t) => {
    const label = extractVendorKey(t);
    const key = normalizeVendorToken(label);
    if (!key || key === 'transaction' || key.length < 3) return;
    // Reuse an existing close key (e.g., "shadab food" & "shadab foods")
    let targetKey = key;
    if (!groups[key]) {
      const singular = key.endsWith('s') && key.length > 4 ? key.slice(0, -1) : key;
      const existingKey = Object.keys(groups).find(
        (k) => k === singular || k + 's' === key || (k.length >= 5 && (k.includes(singular) || singular.includes(k)))
      );
      if (existingKey) targetKey = existingKey;
    }
    if (!groups[targetKey]) {
      groups[targetKey] = { key: targetKey, label, count: 0, untagged: 0, debit: 0, ids: [] };
    }
    groups[targetKey].count += 1;
    if (t.tag_status !== 'tagged') groups[targetKey].untagged += 1;
    if (t.direction === 'DEBIT') groups[targetKey].debit += Number(t.amount || 0);
    groups[targetKey].ids.push(t.id);
  });
  return Object.values(groups).sort((a, b) => b.count - a.count || b.debit - a.debit);
}

function getFilteredListTxns() {
  const pool = state.taggerAllTxns || [];
  const stmtId = $('tagger-statement-filter') ? $('tagger-statement-filter').value : '';
  const accId = $('tagger-list-account') ? $('tagger-list-account').value : '';
  const statusVal = $('tagger-list-status') ? $('tagger-list-status').value : 'all';
  const searchRaw = $('tagger-list-search') ? $('tagger-list-search').value.trim() : '';

  let filtered = pool.slice();
  if (stmtId) filtered = filtered.filter((t) => String(t.statement_id) === String(stmtId));
  if (accId) filtered = filtered.filter((t) => String(t.bank_account_id) === String(accId));
  if (statusVal === 'untagged') {
    filtered = filtered.filter((t) => t.tag_status === 'untagged' || t.tag_status === 'skipped');
  } else if (statusVal === 'tagged') {
    filtered = filtered.filter((t) => t.tag_status === 'tagged');
  }

  let vendorFilteredPool = null;
  if (searchRaw) {
    filtered = findMatchingTransactions(searchRaw, filtered);
    vendorFilteredPool = findMatchingTransactions(searchRaw, pool);
  }
  return { filtered, vendorFilteredPool, searchRaw };
}

function renderTaggerBulkBar() {
  const bar = $('tagger-bulk-bar');
  if (!bar) return;
  const count = state.taggerSelectedIds.length;
  bar.classList.toggle('hidden', count === 0);
  if ($('tagger-bulk-count')) $('tagger-bulk-count').textContent = count;
}

function renderTaggerListView() {
  const listPanel = $('tagger-list-panel');
  if (!listPanel) return;

  const isList = state.taggerViewMode === 'list';
  listPanel.classList.toggle('hidden', !isList);
  document.querySelectorAll('#tagger-view-mode-pills .seg-pill').forEach((b) => {
    b.classList.toggle('active', b.dataset.view === state.taggerViewMode);
  });
  if (!isList) return;

  if (!state.taggerEditorOpenInList) {
    $('tag-txn-form').classList.add('hidden');
  }
  $('tag-complete-state').classList.add('hidden');

  const pool = state.taggerAllTxns || [];
  const stmtId = $('tagger-statement-filter') ? $('tagger-statement-filter').value : '';
  const accId = $('tagger-list-account') ? $('tagger-list-account').value : '';
  let scopedPool = pool;
  if (stmtId) scopedPool = scopedPool.filter((t) => String(t.statement_id) === String(stmtId));
  if (accId) scopedPool = scopedPool.filter((t) => String(t.bank_account_id) === String(accId));

  const vendorStats = buildVendorStats(scopedPool);
  window._vendorStatsByKey = {};
  window._txnVendorCount = {};
  vendorStats.forEach((v) => {
    window._vendorStatsByKey[v.key] = v;
    v.ids.forEach((id) => {
      window._txnVendorCount[id] = v;
    });
  });

  const { filtered, vendorFilteredPool, searchRaw } = getFilteredListTxns();
  window._txnCache = window._txnCache || {};
  pool.forEach((t) => (window._txnCache[t.id] = t));
  window._lastListFilteredIds = filtered.map((t) => t.id);

  const untaggedTotal = scopedPool.filter((t) => t.tag_status !== 'tagged').length;
  if (!state.taggerEditorOpenInList) {
    $('tag-progress-badge').textContent = `${filtered.length} Shown · ${untaggedTotal} Untagged`;
    $('tag-modal-title').textContent = 'Tag Transactions — Click Any Row or Vendor';
  }

  // Render Top Frequent Vendor Chips
  const topVendors = vendorStats.slice(0, 12);
  const activeSearchNorm = normalizeVendorToken(searchRaw);
  $('tagger-vendor-chips-wrap').innerHTML = topVendors.length
    ? `<span class="muted tiny" style="margin-right:4px">FREQUENT VENDORS:</span>` +
      topVendors
        .map((v) => {
          const isAct = activeSearchNorm && (v.key === activeSearchNorm || activeSearchNorm.includes(v.key));
          return `<button type="button" class="vendor-chip ${isAct ? 'active' : ''}" data-vendor-key="${escapeHtml(v.key)}">
            <span>${escapeHtml(v.label)}</span>
            <span class="vc-count">${v.count}× · ${fmtMoney(v.debit)}</span>
          </button>`;
        })
        .join('')
    : '';
  $('tagger-vendor-chips-wrap').querySelectorAll('.vendor-chip').forEach((btn) => {
    btn.addEventListener('click', () => {
      const v = window._vendorStatsByKey[btn.dataset.vendorKey];
      if (v) filterListByVendor(v.label, true);
    });
  });

  // Render Vendor Match Banner when filtering by vendor / search
  const vBanner = $('tagger-vendor-banner');
  if (searchRaw && vendorFilteredPool) {
    const vUntagged = vendorFilteredPool.filter((t) => t.tag_status !== 'tagged');
    const vDebit = vendorFilteredPool.filter((t) => t.direction === 'DEBIT').reduce((s, t) => s + Number(t.amount || 0), 0);
    const vCredit = vendorFilteredPool.filter((t) => t.direction !== 'DEBIT').reduce((s, t) => s + Number(t.amount || 0), 0);
    vBanner.classList.remove('hidden');
    $('tagger-vendor-title').textContent = `Similar / Vendor Filter: "${searchRaw}" — ${vendorFilteredPool.length} payment(s) found`;
    $('tagger-vendor-stats').textContent =
      `${vUntagged.length} untagged · ${vendorFilteredPool.length - vUntagged.length} tagged · Total Paid: ${fmtMoney(vDebit)}` +
      (vCredit > 0 ? ` · Credits: ${fmtMoney(vCredit)}` : '');
    window._currentVendorMatches = vendorFilteredPool;
    window._currentVendorUntagged = vUntagged;
    if ($('btn-vendor-select-untagged')) {
      $('btn-vendor-select-untagged').textContent = `Select Untagged (${vUntagged.length})`;
      $('btn-vendor-select-untagged').disabled = vUntagged.length === 0;
    }
    if ($('btn-vendor-select-all')) {
      $('btn-vendor-select-all').textContent = `Select All (${vendorFilteredPool.length})`;
    }
    if ($('btn-vendor-bulk-tag')) {
      $('btn-vendor-bulk-tag').textContent = `Tag All ${vendorFilteredPool.length} Matching Together`;
    }
  } else {
    vBanner.classList.add('hidden');
  }

  renderTaggerBulkBar();

  const wrap = $('tagger-list-table-wrap');
  if (!filtered.length) {
    wrap.innerHTML = `<div class="empty-state" style="padding:26px;text-align:center">
      <p class="muted">No transactions match the current filter.</p>
      <button type="button" class="btn btn-secondary btn-sm" onclick="clearTaggerListFilters()">Show All Transactions</button>
    </div>`;
    return;
  }

  const selectedSet = new Set(state.taggerSelectedIds);
  const allVisibleSelected = filtered.length > 0 && filtered.every((t) => selectedSet.has(t.id));

  wrap.innerHTML = `<table>
    <thead>
      <tr>
        <th style="width:32px"><input id="tagger-select-all-cb" type="checkbox" ${allVisibleSelected ? 'checked' : ''} title="Select all visible" /></th>
        <th>Date</th>
        <th>Source</th>
        <th>Vendor / Narration (Click badge to filter similar)</th>
        <th>Tag &amp; Description</th>
        <th class="num">Amount</th>
        <th>Status</th>
        <th>Actions</th>
      </tr>
    </thead>
    <tbody>
      ${filtered
        .map((t) => {
          const isDebit = t.direction === 'DEBIT';
          const checked = selectedSet.has(t.id);
          const vInfo = window._txnVendorCount[t.id];
          const vCount = vInfo ? vInfo.count : 1;
          const vLabel = vInfo ? vInfo.label : extractVendorKey(t);
          const statusCls = t.tag_status === 'tagged' ? 'badge-green' : t.tag_status === 'skipped' ? 'badge-slate' : 'badge-amber';
          return `<tr class="clickable-row ${checked ? 'selected-row' : ''}" onclick="openTxnFromList(${t.id})">
            <td onclick="event.stopPropagation()">
              <input type="checkbox" ${checked ? 'checked' : ''} onchange="toggleListTxnSelect(${t.id}, this.checked)" />
            </td>
            <td class="mono small">${escapeHtml(t.txn_date)}</td>
            <td>${escapeHtml(t.account_name)}${t.merged_sources && t.merged_sources.includes(',') ? ` <span class="badge badge-green">Merged</span>` : ''}</td>
            <td>
              <div>
                <strong>${escapeHtml(t.extracted_payee || extractVendorKey(t))}</strong>
                <button type="button" class="inline-vendor-btn" data-vendor-name="${escapeHtml(vLabel)}" onclick="event.stopPropagation();filterListByVendor(this.dataset.vendorName, true)" title="See all payments to this vendor">
                  ${vCount > 1 ? `${vCount}× Similar` : 'Filter Similar'}
                </button>
              </div>
              <div class="muted tiny" style="text-transform:none;font-weight:400">${escapeHtml((t.raw_narration || '').slice(0, 72))}</div>
            </td>
            <td>
              ${t.tag_status === 'tagged' ? bucketBadge(t.classification) : '<span class="badge badge-slate">Needs Tag</span>'}
              <div class="small" style="margin-top:3px">${escapeHtml(t.description || (t.company_name ? t.company_name : '-'))}</div>
            </td>
            <td class="num ${isDebit ? 'text-red' : 'text-green'}">
              <strong>${isDebit ? '-' : '+'}${fmtMoney(t.amount)}</strong>
              ${t.original_currency && t.original_currency !== 'INR' && t.original_amount ? `<div class="muted tiny">${Number(t.original_amount).toLocaleString('en-IN')} ${escapeHtml(t.original_currency)}</div>` : ''}
            </td>
            <td><span class="badge ${statusCls}">${escapeHtml(t.tag_status)}</span></td>
            <td class="row-gap-sm" onclick="event.stopPropagation()">
              <button type="button" class="btn btn-primary btn-xs" onclick="openTxnFromList(${t.id})">Tag</button>
              <button type="button" class="btn btn-danger btn-xs" onclick="deleteTransactionFromList(${t.id})">Del</button>
            </td>
          </tr>`;
        })
        .join('')}
    </tbody>
  </table>`;

  const masterCb = $('tagger-select-all-cb');
  if (masterCb) {
    masterCb.addEventListener('change', (e) => {
      if (e.target.checked) {
        const union = new Set([...state.taggerSelectedIds, ...window._lastListFilteredIds]);
        state.taggerSelectedIds = Array.from(union);
      } else {
        const visible = new Set(window._lastListFilteredIds);
        state.taggerSelectedIds = state.taggerSelectedIds.filter((id) => !visible.has(id));
      }
      renderTaggerListView();
    });
  }
}

window.toggleListTxnSelect = function (txnId, isChecked) {
  if (isChecked) {
    if (!state.taggerSelectedIds.includes(txnId)) state.taggerSelectedIds.push(txnId);
  } else {
    state.taggerSelectedIds = state.taggerSelectedIds.filter((id) => id !== txnId);
  }
  renderTaggerListView();
};

window.filterListByVendor = function (vendorName, showAllStatuses = true) {
  state.taggerViewMode = 'list';
  state.taggerCurrentVendorTerm = vendorName || '';
  if ($('tagger-list-search')) $('tagger-list-search').value = vendorName || '';
  if (showAllStatuses && $('tagger-list-status')) $('tagger-list-status').value = 'all';
  renderTaggerListView();
};

window.clearTaggerListFilters = function () {
  state.taggerCurrentVendorTerm = '';
  state.taggerSelectedIds = [];
  if ($('tagger-list-search')) $('tagger-list-search').value = '';
  if ($('tagger-list-status')) $('tagger-list-status').value = 'all';
  if ($('tagger-list-account')) $('tagger-list-account').value = '';
  if ($('tagger-statement-filter')) $('tagger-statement-filter').value = '';
  state.currentStatementFilter = null;
  renderTaggerListView();
};

window.jumpToSimilarVendor = async function (txnId) {
  const txn = window._txnCache && window._txnCache[txnId];
  const vendor = txn ? extractVendorKey(txn) : '';
  await openQueuePage({ vendor_search: vendor });
};

window.deleteTransactionFromList = async function (txnId) {
  const ok = await window.deleteTransaction(txnId);
  if (ok) {
    state.taggerAllTxns = state.taggerAllTxns.filter((t) => t.id !== txnId);
    state.queue = state.queue.filter((t) => t.id !== txnId);
    state.taggerSelectedIds = state.taggerSelectedIds.filter((id) => id !== txnId);
    renderTaggerListView();
  }
};

function populateEditorFormForTxn(txn, bulkIds = null, bulkLabel = '') {
  state.taggerBulkTargetIds = bulkIds && bulkIds.length > 0 ? bulkIds : null;
  const isBulk = Boolean(state.taggerBulkTargetIds);
  const inList = state.taggerViewMode === 'list';

  $('tag-txn-form').classList.remove('hidden');
  $('tag-complete-state').classList.add('hidden');
  if ($('btn-close-tag-editor')) $('btn-close-tag-editor').classList.toggle('hidden', !inList);

  if (isBulk) {
    $('tag-editor-mode-label').textContent = `Bulk Tagging ${bulkIds.length} Selected Transactions Together${bulkLabel ? ` (${bulkLabel})` : ''}`;
    $('tag-progress-badge').textContent = `Bulk (${bulkIds.length})`;
    $('tag-modal-title').textContent = bulkLabel ? `Tag All: ${bulkLabel}` : `Bulk Tag ${bulkIds.length} Transactions`;
    const totalSum = state.taggerAllTxns
      .filter((t) => bulkIds.includes(t.id) && t.direction === 'DEBIT')
      .reduce((s, t) => s + Number(t.amount || 0), 0);
    $('tag-txn-date').textContent = `${bulkIds.length} selected rows`;
    $('tag-txn-dir').textContent = 'BULK';
    $('tag-txn-dir').className = 'badge badge-blue';
    $('tag-txn-balance').textContent = '';
    $('tag-txn-amount').textContent = fmtMoney(totalSum);
    $('tag-txn-amount').className = 'text-red';
    $('tag-raw-narration').textContent = `Applying one classification & description across all ${bulkIds.length} chosen transactions (each transaction keeps its own original amount & date).`;
    $('tag-orig-amount').disabled = true;
    $('tag-inr-amount').disabled = true;
    $('tag-orig-currency').disabled = true;
    $('tag-inr-amount').required = false;
  } else {
    $('tag-editor-mode-label').textContent = inList ? 'Editing Selected Row' : `Queue Item ${state.queueIndex + 1} of ${state.queue.length}`;
    $('tag-progress-badge').textContent = inList ? 'Quick Edit' : `Transaction ${state.queueIndex + 1} of ${state.queue.length}`;
    $('tag-account-badge').textContent = `${txn.account_name} (${KIND_LABELS[txn.account_kind] || txn.account_scope})`;
    $('tag-modal-title').textContent = txn.extracted_payee || 'Tag Transaction';
    $('tag-txn-date').textContent = txn.txn_date;
    const isDebit = txn.direction === 'DEBIT';
    $('tag-txn-dir').textContent = txn.direction;
    $('tag-txn-dir').className = `badge ${isDebit ? 'badge-red' : 'badge-green'}`;
    $('tag-txn-balance').textContent =
      txn.closing_balance !== null && txn.closing_balance !== undefined ? `Bal: ${fmtMoney(txn.closing_balance)}` : '';
    $('tag-txn-amount').textContent = `${isDebit ? '-' : '+'}${fmtMoney(txn.amount)}`;
    $('tag-txn-amount').className = isDebit ? 'text-red' : 'text-green';
    $('tag-raw-narration').textContent = txn.raw_narration || '-';
    $('tag-orig-amount').disabled = false;
    $('tag-inr-amount').disabled = false;
    $('tag-orig-currency').disabled = false;
    $('tag-inr-amount').required = true;
  }

  const chips = [];
  if (txn.extracted_payee) chips.push(`Payee: ${txn.extracted_payee}`);
  if (txn.upi_id) chips.push(`UPI ID: ${txn.upi_id}`);
  if (txn.reference_no) chips.push(`Ref/UTR: ${txn.reference_no}`);
  if (txn.detected_mode) chips.push(`Detected: ${txn.detected_mode}`);
  if (txn.original_currency && txn.original_currency !== 'INR') {
    chips.push(`FX: ${Number(txn.original_amount || 0).toLocaleString('en-IN')} ${txn.original_currency} → ${fmtMoney(txn.amount)}`);
  }
  if (txn.merged_sources) chips.push(`Sources: ${txn.merged_sources}`);
  if (txn.statement_filename) chips.push(`File: ${txn.statement_filename}`);
  $('tag-extracted-chips').innerHTML = chips.map((c) => `<span class="info-chip">${escapeHtml(c)}</span>`).join('');

  const origCur = txn.original_currency || 'INR';
  const origAmt = txn.original_amount !== null && txn.original_amount !== undefined ? Number(txn.original_amount) : Number(txn.amount);
  $('tag-orig-currency').value = FX_RATES[origCur] ? origCur : 'INR';
  $('tag-orig-cur-label').textContent = origCur;
  $('tag-orig-amount').value = origAmt;
  $('tag-inr-amount').value = Number(txn.amount);

  const extra = txn.extra_metadata || {};
  const extraKeys = Object.keys(extra);
  if (!isBulk && extraKeys.length) {
    $('tag-extra-details').classList.remove('hidden');
    $('tag-extra-grid').innerHTML = extraKeys
      .map((k) => `<div class="info-chip"><strong>${escapeHtml(k)}:</strong> ${escapeHtml(extra[k])}</div>`)
      .join('');
  } else {
    $('tag-extra-details').classList.add('hidden');
  }

  state.currentSuggestion = txn.suggested_rule || null;
  if (state.currentSuggestion) {
    $('tag-rule-banner').classList.remove('hidden');
    $('tag-rule-label').textContent = `${state.currentSuggestion.match_pattern} → ${
      BUCKET_LABELS[state.currentSuggestion.classification] || state.currentSuggestion.classification
    }`;
  } else {
    $('tag-rule-banner').classList.add('hidden');
  }

  let initClass = txn.classification || 'company_expense';
  if (initClass === 'business') initClass = 'company_expense';
  if (txn.tag_status !== 'tagged' && txn.classification !== 'transfer') {
    initClass = txn.account_scope === 'personal' ? 'personal' : 'company_expense';
  }
  $('tag-expense-type').dataset.savedExact = txn.expense_type || '';
  setClassification(initClass, txn.direction || 'DEBIT');

  const defaultCompanyId =
    txn.company_id || txn.default_company_id || (state.meta.companies[0] && state.meta.companies[0].id) || '';
  $('tag-company').value = defaultCompanyId ? String(defaultCompanyId) : '';
  populateProjectSelect($('tag-company').value, txn.project_id || '');

  populateExpenseTypeSelect(initClass, txn.expense_type || '', txn.direction || 'DEBIT');
  $('tag-description').value = txn.description || (txn.extracted_payee ? `Payment to ${txn.extracted_payee}` : '');

  const mode = txn.payment_mode || txn.suggested_payment_mode || 'UPI';
  setPaymentMode(mode);
  setBillAvailable(Boolean(txn.bill_available));
  $('tag-bill-number').value = isBulk ? '' : (txn.bill_number || '');
  $('tag-bill-file').value = '';
  $('tag-existing-bill').textContent = !isBulk && txn.bill_file_path ? 'Bill file already attached' : '';

  const vendorKey = bulkLabel || extractVendorKey(txn);
  $('tag-save-rule').checked = isBulk;
  $('tag-rule-pattern').value = vendorKey;

  // Render live table of all matching transactions right below the Similar/Bulk banner
  updateSimilarPreviewSection(
    isBulk
      ? state.taggerAllTxns.filter((t) => bulkIds.includes(t.id))
      : null,
    vendorKey,
    isBulk
  );

  $('btn-tag-prev').classList.toggle('hidden', inList || isBulk);
  $('btn-tag-skip').classList.toggle('hidden', isBulk);
  $('btn-tag-delete').classList.toggle('hidden', isBulk);
  $('btn-tag-prev').disabled = state.queueIndex === 0;
  $('btn-tag-save').textContent = isBulk
    ? `Apply Tag to All ${bulkIds.length} Selected`
    : inList
    ? 'Save Transaction'
    : 'Save & Next →';
}

function renderSimilarRowsTable(rows, vendorKey, isBulkMode) {
  const simBanner = $('tag-similar-banner');
  const simRowsWrap = $('tag-similar-rows-wrap');
  const simBtn = $('btn-tag-apply-similar');
  if (!simBanner || !simRowsWrap) return;

  if (!rows || (!isBulkMode && rows.length <= 1)) {
    simBanner.classList.add('hidden');
    if (simBtn) simBtn.classList.add('hidden');
    state.taggerCurrentSimilarIds = [];
    return;
  }

  simBanner.classList.remove('hidden');
  if ($('tag-similar-search-input') && document.activeElement !== $('tag-similar-search-input')) {
    $('tag-similar-search-input').value = vendorKey || '';
  }

  // Keep valid checked IDs or default check all matching rows
  const rowIds = rows.map((r) => r.id);
  const existingSet = new Set(state.taggerCurrentSimilarIds || []);
  const hasOverlap = rowIds.some((id) => existingSet.has(id));
  if (!hasOverlap && !window._similarManualEmpty) {
    state.taggerCurrentSimilarIds = rowIds.slice();
  } else {
    state.taggerCurrentSimilarIds = rowIds.filter((id) => existingSet.has(id));
  }
  const checkedSet = new Set(state.taggerCurrentSimilarIds);

  const untaggedCount = rows.filter((s) => s.tag_status !== 'tagged').length;
  const totalDebit = rows.filter((s) => s.direction === 'DEBIT').reduce((s, x) => s + Number(x.amount || 0), 0);
  const totalCredit = rows.filter((s) => s.direction !== 'DEBIT').reduce((s, x) => s + Number(x.amount || 0), 0);

  $('tag-similar-title').textContent =
    `Paid "${vendorKey || 'Vendor'}" ${rows.length} time(s) (${untaggedCount} untagged · Outflow ${fmtMoney(totalDebit)}` +
    (totalCredit > 0 ? ` · Inflow ${fmtMoney(totalCredit)}` : '') +
    ')';
  $('tag-similar-sub').textContent = `${checkedSet.size} of ${rows.length} checked to merge/tag together — uncheck any row below to skip it:`;

  window._similarPreviewPool = rows;
  simRowsWrap.innerHTML = `<table class="mini-similar-table" style="font-size:12px">
    <thead>
      <tr>
        <th style="width:28px"><input id="similar-master-cb" type="checkbox" ${checkedSet.size === rows.length ? 'checked' : ''} title="Toggle all similar" /></th>
        <th>Date</th>
        <th>Source</th>
        <th>Payee / Raw Narration</th>
        <th>Current Tag</th>
        <th class="num">Amount</th>
        <th>Status</th>
      </tr>
    </thead>
    <tbody>
      ${rows
        .map((r) => {
          const isDeb = r.direction === 'DEBIT';
          const chk = checkedSet.has(r.id);
          const stCls = r.tag_status === 'tagged' ? 'badge-green' : 'badge-amber';
          return `<tr class="${chk ? 'selected-row' : ''}">
            <td><input type="checkbox" ${chk ? 'checked' : ''} onchange="toggleSimilarPreviewRow(${r.id}, this.checked)" /></td>
            <td class="mono small">${escapeHtml(r.txn_date)}</td>
            <td class="small">${escapeHtml(r.account_name || '')}</td>
            <td>
              <strong>${escapeHtml(r.extracted_payee || 'Transaction')}</strong>
              <div class="muted tiny">${escapeHtml((r.raw_narration || '').slice(0, 68))}</div>
            </td>
            <td class="small">${r.tag_status === 'tagged' ? `${escapeHtml(BUCKET_LABELS[r.classification] || r.classification)} · ${escapeHtml(r.description || '')}` : '<span class="muted">Untagged</span>'}</td>
            <td class="num ${isDeb ? 'text-red' : 'text-green'}"><strong>${isDeb ? '-' : '+'}${fmtMoney(r.amount)}</strong></td>
            <td><span class="badge ${stCls}">${escapeHtml(r.tag_status)}</span></td>
          </tr>`;
        })
        .join('')}
    </tbody>
  </table>`;

  const masterCb = $('similar-master-cb');
  if (masterCb) {
    masterCb.addEventListener('change', (e) => {
      window._similarManualEmpty = !e.target.checked;
      state.taggerCurrentSimilarIds = e.target.checked ? rows.map((r) => r.id) : [];
      if (isBulkMode) state.taggerBulkTargetIds = state.taggerCurrentSimilarIds.slice();
      renderSimilarRowsTable(rows, vendorKey, isBulkMode);
    });
  }

  if (simBtn) {
    if (isBulkMode) {
      simBtn.classList.add('hidden');
      $('btn-tag-save').textContent = `Apply Tag to ${checkedSet.size} Checked Transaction(s)`;
    } else {
      simBtn.classList.toggle('hidden', checkedSet.size === 0);
      simBtn.textContent = `Save & Apply to ${checkedSet.size} Checked Similar ('${vendorKey}')`;
    }
  }
}

function updateSimilarPreviewSection(explicitRows, vendorKey, isBulkMode) {
  window._similarManualEmpty = false;
  window._similarIsBulkMode = isBulkMode;
  state.taggerCurrentVendorTerm = vendorKey || '';
  const pool = state.taggerAllTxns.length ? state.taggerAllTxns : state.queue;
  const rows = explicitRows || (vendorKey && vendorKey.length >= 2 ? findMatchingTransactions(vendorKey, pool) : []);
  state.taggerCurrentSimilarIds = rows.map((s) => s.id);
  renderSimilarRowsTable(rows, vendorKey, isBulkMode);
}

window.toggleSimilarPreviewRow = function (txnId, isChecked) {
  if (isChecked) {
    window._similarManualEmpty = false;
    if (!state.taggerCurrentSimilarIds.includes(txnId)) state.taggerCurrentSimilarIds.push(txnId);
  } else {
    state.taggerCurrentSimilarIds = state.taggerCurrentSimilarIds.filter((id) => id !== txnId);
    if (!state.taggerCurrentSimilarIds.length) window._similarManualEmpty = true;
  }
  if (window._similarIsBulkMode) {
    state.taggerBulkTargetIds = state.taggerCurrentSimilarIds.slice();
  }
  renderSimilarRowsTable(window._similarPreviewPool || [], state.taggerCurrentVendorTerm, window._similarIsBulkMode);
};

window.openTxnFromList = function (txnId) {
  const txn = (state.taggerAllTxns || []).find((t) => t.id === txnId) || (window._txnCache && window._txnCache[txnId]);
  if (!txn) return;
  state.taggerEditorOpenInList = true;
  state.queue = [txn];
  state.queueIndex = 0;
  populateEditorFormForTxn(txn, null, '');
  $('tag-txn-form').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
};

window.openBulkTagEditor = function (ids, label = '') {
  if (!ids || !ids.length) return toast('Select at least one transaction', 'error');
  const first = (state.taggerAllTxns || []).find((t) => t.id === ids[0]);
  if (!first) return;
  state.taggerEditorOpenInList = true;
  state.queue = [first];
  state.queueIndex = 0;
  populateEditorFormForTxn(first, ids, label || extractVendorKey(first));
  $('tag-txn-form').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
};

async function loadQueueIntoPage({ statement_id = null, bank_account_id = null, vendor_search = null, preserveFilters = false } = {}) {
  if (!preserveFilters) {
    state.currentStatementFilter = statement_id || null;
    if ($('tagger-statement-filter')) {
      $('tagger-statement-filter').value = statement_id ? String(statement_id) : '';
    }
    if ($('tagger-list-account')) {
      $('tagger-list-account').value = bank_account_id ? String(bank_account_id) : '';
    }
  }
  const activeStmt = $('tagger-statement-filter') && $('tagger-statement-filter').value ? Number($('tagger-statement-filter').value) : statement_id;

  const qParams = new URLSearchParams();
  if (activeStmt) qParams.set('statement_id', activeStmt);
  if (bank_account_id) qParams.set('bank_account_id', bank_account_id);

  const [qRes, allRes] = await Promise.all([
    api(`/api/transactions/queue?${qParams.toString()}`),
    api('/api/transactions?limit=2000'),
  ]);
  state.queue = qRes.queue || [];
  state.queueIndex = 0;
  state.taggerAllTxns = allRes.transactions || [];

  if (!state.queue.length && activeStmt) {
    state.queue = state.taggerAllTxns.filter((t) => Number(t.statement_id) === Number(activeStmt));
  }

  if (vendor_search) {
    state.taggerViewMode = 'list';
    if ($('tagger-list-search')) $('tagger-list-search').value = vendor_search;
    if ($('tagger-list-status')) $('tagger-list-status').value = 'all';
    state.taggerEditorOpenInList = false;
  } else if (!preserveFilters && $('tagger-list-status')) {
    const hasUntagged = state.taggerAllTxns.some((t) => t.tag_status !== 'tagged');
    $('tagger-list-status').value = hasUntagged ? 'untagged' : 'all';
  }

  renderTaggerListView();
  if (state.taggerViewMode === 'focus') {
    renderTaggerCurrent();
  }
}

async function openQueuePage(opts = {}) {
  switchPage('tagger');
  await loadQueueIntoPage(opts);
}
window.openQueuePage = openQueuePage;

window.openSingleTransaction = async function (txnId) {
  const txn = window._txnCache && window._txnCache[txnId];
  if (!txn) return;
  state.currentStatementFilter = txn.statement_id || null;
  state.taggerViewMode = 'list';
  state.taggerEditorOpenInList = true;
  switchPage('tagger');
  if (!state.taggerAllTxns.length) {
    const allRes = await api('/api/transactions?limit=2000');
    state.taggerAllTxns = allRes.transactions || [];
  }
  state.queue = [txn];
  state.queueIndex = 0;
  renderTaggerListView();
  populateEditorFormForTxn(txn, null, '');
};

function renderTaggerCurrent() {
  if (state.taggerViewMode === 'list') {
    renderTaggerListView();
    return;
  }
  if ($('tagger-list-panel')) $('tagger-list-panel').classList.add('hidden');

  if (state.queueIndex >= state.queue.length) {
    $('tag-txn-form').classList.add('hidden');
    $('tag-complete-state').classList.remove('hidden');
    $('tag-progress-badge').textContent = 'Completed';
    $('tag-modal-title').textContent = 'Queue Complete';
    return;
  }

  const txn = state.queue[state.queueIndex];
  populateEditorFormForTxn(txn, null, '');
}

function setClassification(val, directionOverride = null) {
  const norm = val === 'business' ? 'company_expense' : val;
  state.currentClassification = norm;
  document.querySelectorAll('#pill-classification .seg-pill').forEach((b) => {
    b.classList.toggle('active', b.dataset.val === norm);
  });
  const needsCompany = norm === 'company_expense' || norm === 'brother_advance';
  $('company-project-row').classList.toggle('hidden', !needsCompany);
  const currentTxn = state.queue && state.queue[state.queueIndex];
  const dir = directionOverride || (currentTxn && currentTxn.direction) || 'DEBIT';
  populateExpenseTypeSelect(norm, $('tag-expense-type') ? $('tag-expense-type').value : '', dir);
}

function setPaymentMode(val) {
  const validModes = ['UPI', 'Cash', 'Card', 'Bank Transfer', 'Cheque', 'Other'];
  const normalized = validModes.includes(val) ? val : 'Other';
  state.currentPaymentMode = normalized;
  document.querySelectorAll('#pill-payment-mode .mode-pill').forEach((b) => {
    b.classList.toggle('active', b.dataset.val === normalized);
  });
}

function setBillAvailable(flag) {
  state.currentBillAvailable = Boolean(flag);
  document.querySelectorAll('#pill-bill .seg-pill').forEach((b) => {
    b.classList.toggle('active', b.dataset.val === String(state.currentBillAvailable));
  });
  $('bill-extra-fields').classList.toggle('hidden', !state.currentBillAvailable);
}

function collectTagPayload(tagStatus = 'tagged') {
  return {
    tag_status: tagStatus,
    classification: state.currentClassification,
    company_id: $('tag-company').value ? Number($('tag-company').value) : null,
    project_id: $('tag-project').value ? Number($('tag-project').value) : null,
    expense_type: $('tag-expense-type').value || null,
    description: $('tag-description').value.trim(),
    payment_mode: state.currentPaymentMode,
    bill_available: state.currentBillAvailable,
    bill_number: $('tag-bill-number').value.trim() || null,
    amount: $('tag-inr-amount').value ? Number($('tag-inr-amount').value) : null,
    original_currency: $('tag-orig-currency').value || 'INR',
    original_amount: $('tag-orig-amount').value ? Number($('tag-orig-amount').value) : null,
    save_rule: $('tag-save-rule').checked,
    rule_pattern: $('tag-rule-pattern').value.trim() || null,
  };
}

async function saveCurrentTransaction(tagStatus = 'tagged', applyIds = null) {
  const targetBulkIds = applyIds || state.taggerBulkTargetIds;
  if (targetBulkIds && targetBulkIds.length > 0) {
    const payload = collectTagPayload(tagStatus);
    payload.txn_ids = targetBulkIds;
    if (!payload.rule_pattern && state.taggerCurrentVendorTerm) {
      payload.rule_pattern = state.taggerCurrentVendorTerm;
    }
    const res = await api('/api/transactions/bulk-tag', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
    toast(`Tagged ${res.updated_count || targetBulkIds.length} matching transactions!`, 'success');
    state.taggerBulkTargetIds = null;
    state.taggerSelectedIds = [];
    if (state.taggerViewMode === 'list') {
      state.taggerEditorOpenInList = false;
      $('tag-txn-form').classList.add('hidden');
    }
    await Promise.all([loadWorkspaceData(), loadQueueIntoPage({ preserveFilters: true })]);
    return;
  }

  const txn = state.queue[state.queueIndex];
  if (!txn) return;
  const payload = collectTagPayload(tagStatus);

  await api(`/api/transactions/${txn.id}`, {
    method: 'PATCH',
    body: JSON.stringify(payload),
  });

  const billFile = $('tag-bill-file').files[0];
  if (state.currentBillAvailable && billFile) {
    const fd = new FormData();
    fd.append('file', billFile);
    await api(`/api/transactions/${txn.id}/bill`, { method: 'POST', body: fd });
  }

  if (state.taggerViewMode === 'list') {
    toast(tagStatus === 'tagged' ? 'Transaction saved!' : 'Transaction skipped', 'success');
    state.taggerEditorOpenInList = false;
    $('tag-txn-form').classList.add('hidden');
    await Promise.all([loadWorkspaceData(), loadQueueIntoPage({ preserveFilters: true })]);
  } else {
    state.queueIndex += 1;
    renderTaggerCurrent();
    await loadWorkspaceData();
  }
}

/* ================= ADMIN PANEL ================= */
async function loadAdminPendingBadge() {
  try {
    const res = await api('/api/auth/users');
    const pending = (res.users || []).filter((u) => u.status === 'pending').length;
    const badge = $('sidebar-pending-users-badge');
    badge.textContent = pending;
    badge.classList.toggle('hidden', pending === 0);
  } catch {}
}

async function loadAdminAll() {
  await Promise.all([loadAdminUsers(), loadAdminMasters(), loadAdminSettings(), loadAdminRules(), loadAdminAudit()]);
}

async function loadAdminUsers() {
  const res = await api('/api/auth/users');
  const users = res.users || [];
  const pending = users.filter((u) => u.status === 'pending').length;
  $('sidebar-pending-users-badge').textContent = pending;
  $('sidebar-pending-users-badge').classList.toggle('hidden', pending === 0);

  $('admin-users-table-wrap').innerHTML = `<table>
    <thead><tr><th>Name</th><th>Email</th><th>Role</th><th>Status</th><th>Joined</th><th>Actions</th></tr></thead>
    <tbody>
      ${users
        .map((u) => {
          const isSelf = u.id === state.user.id;
          const statusCls = u.status === 'active' ? 'badge-green' : u.status === 'pending' ? 'badge-amber' : 'badge-red';
          return `<tr>
            <td><strong>${escapeHtml(u.name)}</strong>${isSelf ? ' <span class="muted small">(You)</span>' : ''}</td>
            <td>${escapeHtml(u.email)}</td>
            <td><span class="badge ${u.role === 'admin' ? 'badge-blue' : 'badge-slate'}">${escapeHtml(u.role)}</span></td>
            <td><span class="badge ${statusCls}">${escapeHtml(u.status)}</span></td>
            <td class="mono small">${escapeHtml((u.created_at || '').slice(0, 10))}</td>
            <td class="row-gap-sm">
              ${!isSelf && u.status !== 'active' ? `<button class="btn btn-accent btn-xs" onclick="adminUpdateUser(${u.id}, {status:'active'})">Authorize</button>` : ''}
              ${!isSelf && u.status === 'pending' ? `<button class="btn btn-danger btn-xs" onclick="adminUpdateUser(${u.id}, {status:'rejected'})">Reject</button>` : ''}
              ${!isSelf && u.status === 'active' ? `<button class="btn btn-danger btn-xs" onclick="adminUpdateUser(${u.id}, {status:'suspended'})">Suspend</button>` : ''}
              ${!isSelf && u.status === 'active' ? `<button class="btn btn-secondary btn-xs" onclick="adminUpdateUser(${u.id}, {role:'${u.role === 'admin' ? 'member' : 'admin'}'})">Make ${u.role === 'admin' ? 'Member' : 'Admin'}</button>` : ''}
            </td>
          </tr>`;
        })
        .join('')}
    </tbody>
  </table>`;
}

window.adminUpdateUser = async function (userId, payload) {
  try {
    await api(`/api/auth/users/${userId}`, { method: 'PATCH', body: JSON.stringify(payload) });
    toast('User authorization updated', 'success');
    await loadAdminUsers();
  } catch (err) {
    toast(err.message, 'error');
  }
};

function renderAdminExpenseTypes() {
  const showAll = Boolean(state.adminShowAllExpenseTypes);
  const selectedKind = $('new-expense-kind') ? $('new-expense-kind').value : 'expense';
  const kindLabels = {
    expense: 'Business Expense',
    income: 'Income / Receipt',
    personal: 'Personal',
    transfer: 'Transfer',
  };
  const items = (state.meta.expense_types || []).filter((e) => showAll || e.kind === selectedKind);
  if ($('admin-expense-kind-hint')) {
    $('admin-expense-kind-hint').textContent = showAll
      ? `Showing all ${items.length} categories`
      : `Showing ${kindLabels[selectedKind] || selectedKind} only (${items.length})`;
  }
  if ($('btn-admin-expense-show-all')) {
    $('btn-admin-expense-show-all').textContent = showAll ? `Filter: ${kindLabels[selectedKind] || selectedKind}` : 'Show All';
  }
  $('admin-expense-types-list').innerHTML = items.length
    ? items
        .map(
          (e) => `<span class="master-chip">${escapeHtml(e.name)}${showAll ? ` <span class="muted tiny">(${escapeHtml(e.kind)})</span>` : ''} <button onclick="deleteMaster('expense-types', ${e.id})" title="Remove">✕</button></span>`
        )
        .join('')
    : `<p class="muted small">No ${escapeHtml(kindLabels[selectedKind] || selectedKind)} types added yet.</p>`;
}

async function loadAdminMasters() {
  const meta = await api('/api/meta/options');
  state.meta = meta;
  populateSelectors();

  $('admin-companies-list').innerHTML = meta.companies
    .map(
      (c) => `<span class="master-chip">${escapeHtml(c.name)} <button onclick="deleteMaster('companies', ${c.id})" title="Remove">✕</button></span>`
    )
    .join('');
  $('admin-projects-list').innerHTML = meta.projects
    .map(
      (p) => `<span class="master-chip">${escapeHtml(p.name)}${p.company_name ? ` (${escapeHtml(p.company_name)})` : ''} <button onclick="deleteMaster('projects', ${p.id})" title="Remove">✕</button></span>`
    )
    .join('');
  renderAdminExpenseTypes();
}

window.deleteMaster = async function (kind, id) {
  try {
    await api(`/api/admin/${kind}/${id}`, { method: 'DELETE' });
    await loadAdminMasters();
    toast('Removed', 'success');
  } catch (err) {
    toast(err.message, 'error');
  }
};

function extractGoogleId(input) {
  const val = (input || '').trim();
  const folderMatch = val.match(/\/folders\/([a-zA-Z0-9_-]+)/);
  if (folderMatch) return folderMatch[1];
  const sheetMatch = val.match(/\/spreadsheets\/d\/([a-zA-Z0-9_-]+)/);
  if (sheetMatch) return sheetMatch[1];
  return val;
}

async function loadAdminSettings() {
  const [setRes, gsRes] = await Promise.all([api('/api/admin/settings'), api('/api/admin/apps-script')]);
  const s = setRes.settings || {};
  const folderId = s.google_drive_folder_id || '1jMuTAE25-zPk0D2SN02jG3svLHfdS9mI';
  const sheetId = (s.google_spreadsheet_id || '1ADh2nzdS4z8w6gUpxfKloh7P-7qulSO_cFjBiJVmlyY').trim();
  const scriptUrl = (s.apps_script_url || 'https://script.google.com/macros/s/AKfycbyVu6IzgcvKsympM9oCLgN-JL-SgaD-4jFjY9S2dGjgpOpYNkRx9KWFYKmIBaVH3htY/exec').trim();
  $('set-org-name').value = s.organization_name || 'AccountsFlow';
  $('set-currency').value = s.currency_symbol || '₹';
  $('set-sync-mode').value = s.google_sync_mode || 'apps_script';
  $('set-folder-id').value = folderId;
  $('set-sheet-id').value = sheetId;
  $('set-script-url').value = scriptUrl;
  $('set-script-secret').value = s.apps_script_secret || '';
  $('set-sa-json').value = s.service_account_json || '';
  toggleSyncModeFields();
  $('apps-script-code').textContent = gsRes.code || '';

  if ($('btn-open-drive-folder') && folderId) {
    $('btn-open-drive-folder').href = `https://drive.google.com/drive/folders/${folderId}`;
  }
  if ($('btn-open-google-sheet')) {
    $('btn-open-google-sheet').classList.toggle('hidden', !sheetId);
    if (sheetId) $('btn-open-google-sheet').href = `https://docs.google.com/spreadsheets/d/${sheetId}/edit`;
  }
  if ($('storage-mode-badge')) {
    const h = state.health || {};
    const mode = h.storage_mode || (state.backendRuntime === 'php' ? 'php' : 'local_python');
    const isPersistent = mode.includes('persistent') || mode === 'env_custom';
    $('storage-mode-badge').textContent = isPersistent
      ? 'Persistent (Deploy-Safe)'
      : state.backendRuntime === 'php'
      ? 'Local public_html (Use Drive/JSON Backup)'
      : 'Local Python SQLite';
    $('storage-mode-badge').className = `badge ${isPersistent ? 'badge-green' : 'badge-amber'}`;
    if ($('storage-mode-desc') && h.storage_dir) {
      $('storage-mode-desc').textContent = `Active storage directory: ${h.storage_dir}. Connected Drive Folder: ${folderId}.`;
    }
  }
}

function toggleSyncModeFields() {
  const mode = $('set-sync-mode').value;
  $('apps-script-fields').classList.toggle('hidden', mode !== 'apps_script');
  $('service-account-fields').classList.toggle('hidden', mode !== 'service_account');
}

async function loadAdminRules() {
  const res = await api('/api/transactions/rules');
  const rules = res.rules || [];
  $('admin-rules-table-wrap').innerHTML = rules.length
    ? `<table><thead><tr><th>Keyword</th><th>Bucket</th><th>Company</th><th>Project</th><th>Type</th><th>Mode</th><th></th></tr></thead><tbody>
      ${rules
        .map(
          (r) => `<tr>
            <td><strong>${escapeHtml(r.match_pattern)}</strong></td>
            <td>${bucketBadge(r.classification)}</td>
            <td>${escapeHtml(r.company_name || '-')}</td>
            <td>${escapeHtml(r.project_name || '-')}</td>
            <td>${escapeHtml(r.expense_type || '-')}</td>
            <td>${escapeHtml(r.payment_mode || '-')}</td>
            <td><button class="btn btn-danger btn-xs" onclick="deleteRule(${r.id})">Delete</button></td>
          </tr>`
        )
        .join('')}
      </tbody></table>`
    : '<p class="muted small">No auto-tagging rules saved yet.</p>';
}

window.deleteRule = async function (id) {
  await api(`/api/transactions/rules/${id}`, { method: 'DELETE' });
  loadAdminRules();
};

async function loadAdminAudit() {
  const res = await api('/api/admin/audit-logs?limit=60');
  const logs = res.logs || [];
  $('admin-audit-table-wrap').innerHTML = `<table>
    <thead><tr><th>Time (UTC)</th><th>User</th><th>Action</th><th>Details</th></tr></thead>
    <tbody>
      ${logs
        .map(
          (l) => `<tr>
            <td class="mono small">${escapeHtml(l.created_at)}</td>
            <td>${escapeHtml(l.user_email || '-')}</td>
            <td><span class="badge badge-slate">${escapeHtml(l.action)}</span></td>
            <td class="small">${escapeHtml(l.details || '')}</td>
          </tr>`
        )
        .join('')}
    </tbody>
  </table>`;
}

/* ================= GOOGLE SYNC, CA EXCEL, CA PDF, RE-UPLOAD ================= */
async function syncGoogleNow(ev) {
  const triggerBtn = (ev && ev.currentTarget) || (typeof event !== 'undefined' && event && event.currentTarget) || null;
  const origLabel = triggerBtn ? triggerBtn.textContent : '';
  if (triggerBtn) {
    triggerBtn.disabled = true;
    triggerBtn.textContent = 'Syncing Sheets...';
  }
  const statusEl = $('sync-live-status');
  const setStatus = (txt, cls = 'muted small') => {
    if (statusEl) {
      statusEl.textContent = txt;
      statusEl.className = cls;
    }
  };
  try {
    setStatus('Step 1/2: Pushing all transactions, tabs & cloud backup to Google Sheet...');
    toast('Step 1/2: Syncing transactions & CA tabs to Google Sheet...');
    const sheetsRes = await api('/api/sync/google?phase=sheets', { method: 'POST' });

    if (sheetsRes.spreadsheet_url && $('btn-sync-open-sheet')) {
      $('btn-sync-open-sheet').href = sheetsRes.spreadsheet_url;
    }
    if (sheetsRes.spreadsheet_url && $('btn-open-google-sheet')) {
      $('btn-open-google-sheet').href = sheetsRes.spreadsheet_url;
      $('btn-open-google-sheet').classList.remove('hidden');
    }

    if (triggerBtn) triggerBtn.textContent = 'Uploading Drive Files...';
    setStatus('Step 2/2: Uploading attached bills & statements to Google Drive...');
    let finalMsg = sheetsRes.message || 'Synced to Google Sheet!';
    try {
      const filesRes = await api('/api/sync/google?phase=files', { method: 'POST' });
      const extraStmts = Number(filesRes.uploaded_statements || 0);
      const extraBills = Number(filesRes.uploaded_bills || 0);
      const rem = Number(filesRes.remaining_files || 0);
      if (extraStmts || extraBills || rem) {
        finalMsg = `${sheetsRes.synced_rows ?? ''} rows synced to ${sheetsRes.synced_tabs || ''} Sheet tabs · Uploaded ${extraStmts} statement(s) & ${extraBills} bill(s)${rem ? ` (${rem} more queued — click Sync again)` : ''}`;
      }
      setStatus(finalMsg, 'small text-green');
      toast(finalMsg, 'success');
    } catch (fileErr) {
      const warnMsg = `Google Sheet updated (${sheetsRes.synced_rows ?? 0} rows across ${sheetsRes.synced_tabs || ''} tabs), but Drive file upload hit an issue: ${fileErr.message}`;
      setStatus(warnMsg, 'small text-amber');
      toast(warnMsg, 'error');
    }

    await loadWorkspaceData();
    if (state.user && state.user.role === 'admin') await loadAdminSettings();
  } catch (err) {
    setStatus(`Sync failed: ${err.message}`, 'small text-red');
    toast(err.message, 'error');
  } finally {
    if (triggerBtn) {
      triggerBtn.disabled = false;
      triggerBtn.textContent = origLabel;
    }
  }
}
window.syncGoogleNow = syncGoogleNow;

async function downloadExport(endpoint, filename, statementId = null, bankAccountId = null) {
  try {
    const params = statementId
      ? new URLSearchParams({ statement_id: String(statementId) })
      : bankAccountId
      ? new URLSearchParams({ bank_account_id: String(bankAccountId) })
      : getDashboardFilterParams();

    if (isClientMode() && window.AccountsFlowClient) {
      const qs = params.toString();
      const [txns, summary, accRes] = await Promise.all([
        api(`/api/transactions?limit=5000${qs ? `&${qs}` : ''}`),
        api(`/api/summary${qs ? `?${qs}` : ''}`),
        api('/api/accounts'),
      ]);
      const orgName = (state.meta && state.meta.organization_name) || 'AccountsFlow';
      const txnList = txns.transactions || txns.items || [];
      const accList = accRes.accounts || accRes.items || state.accounts || [];
      if (endpoint.includes('export-excel')) {
        window.AccountsFlowClient.exportCaExcelClient(txnList, summary, accList, orgName);
        toast('Generated CA Excel report (.xlsx)', 'success');
      } else {
        window.AccountsFlowClient.exportCaPdfClient(txnList, summary, orgName);
        toast('Generated CA PDF report (.pdf)', 'success');
      }
      return;
    }

    const qs = params.toString();
    const urlPath = qs ? `${endpoint}?${qs}` : endpoint;
    const resp = await fetch(`${getApiBaseUrl()}${urlPath}`, {
      headers: { Authorization: `Bearer ${state.token}` },
    });
    if (!resp.ok) throw new Error('Export failed');
    const blob = await resp.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    a.click();
    URL.revokeObjectURL(url);
  } catch (err) {
    toast(err.message, 'error');
  }
}

window.downloadExcelNow = (stmtId = null) => downloadExport('/api/sync/export-excel', 'AccountsFlow_CA_Report.xlsx', stmtId);
window.downloadPdfNow = (stmtId = null) => downloadExport('/api/sync/export-pdf', 'AccountsFlow_CA_Report.pdf', stmtId);

/* ================= EVENTS ================= */
function bindEvents() {
  $('tab-login').addEventListener('click', () => {
    $('tab-login').classList.add('active');
    $('tab-register').classList.remove('active');
    $('login-form').classList.remove('hidden');
    $('register-form').classList.add('hidden');
  });
  $('tab-register').addEventListener('click', () => {
    $('tab-register').classList.add('active');
    $('tab-login').classList.remove('active');
    $('register-form').classList.remove('hidden');
    $('login-form').classList.add('hidden');
  });

  if ($('btn-toggle-api-box')) {
    $('btn-toggle-api-box').addEventListener('click', () => {
      $('api-server-form-wrap').classList.toggle('hidden');
    });
  }
  if ($('btn-save-api-url')) {
    $('btn-save-api-url').addEventListener('click', async () => {
      const raw = ($('api-base-url-input').value || '').trim().replace(/\/+$/, '');
      if (raw && !/^https?:\/\//i.test(raw)) {
        return toast('Backend URL must start with https:// or http://', 'error');
      }
      localStorage.setItem('af_api_base', raw);
      $('api-server-status').textContent = 'Testing connection...';
      try {
        const health = await api('/api/health');
        if (health && health.ok) {
          toast('Connected to backend server!', 'success');
          await showAuthView();
        }
      } catch (err) {
        $('api-server-status').textContent = `Could not reach backend: ${err.message}`;
        toast(`Could not reach backend: ${err.message}`, 'error');
      }
    });
  }

  $('login-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    try {
      const res = await api('/api/auth/login', {
        method: 'POST',
        body: JSON.stringify({ email: $('login-email').value, password: $('login-password').value }),
      });
      state.token = res.token;
      state.user = res.user;
      localStorage.setItem('af_token', res.token);
      routeByUserStatus();
    } catch (err) {
      toast(err.message, 'error');
    }
  });

  $('register-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    try {
      const res = await api('/api/auth/register', {
        method: 'POST',
        body: JSON.stringify({
          name: $('reg-name').value,
          email: $('reg-email').value,
          password: $('reg-password').value,
        }),
      });
      state.token = res.token;
      state.user = res.user;
      localStorage.setItem('af_token', res.token);
      toast(res.message, 'success');
      routeByUserStatus();
    } catch (err) {
      toast(err.message, 'error');
    }
  });

  const logout = () => {
    state.token = '';
    state.user = null;
    localStorage.removeItem('af_token');
    showAuthView();
  };
  $('btn-logout').addEventListener('click', logout);
  $('btn-pending-logout').addEventListener('click', logout);
  $('btn-refresh-auth').addEventListener('click', async () => {
    try {
      const res = await api('/api/auth/me');
      state.user = res.user;
      routeByUserStatus();
      if (state.user.status === 'pending') toast('Still awaiting Admin approval');
    } catch (err) {
      toast(err.message, 'error');
    }
  });

  document.querySelectorAll('.nav-item').forEach((btn) => {
    btn.addEventListener('click', () => switchPage(btn.dataset.page));
  });

  $('btn-dash-apply').addEventListener('click', loadMainDashboard);
  $('btn-dash-reset').addEventListener('click', () => {
    state.homePeriod = 'all';
    document.querySelectorAll('#home-period-pills .seg-pill').forEach((b) => b.classList.toggle('active', b.dataset.period === 'all'));
    $('dash-filter-company').value = '';
    $('dash-filter-from').value = '';
    $('dash-filter-to').value = '';
    loadMainDashboard();
  });

  document.querySelectorAll('#home-period-pills .seg-pill').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.homePeriod = btn.dataset.period;
      document.querySelectorAll('#home-period-pills .seg-pill').forEach((b) => b.classList.toggle('active', b === btn));
      const range = computePeriodRange(state.homePeriod);
      $('dash-filter-from').value = range.from;
      $('dash-filter-to').value = range.to;
      loadMainDashboard();
    });
  });

  document.querySelectorAll('#detail-period-pills .seg-pill').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.detailPeriod = btn.dataset.period;
      if (state.detailAccountId) openSourceDetail(state.detailAccountId, true);
    });
  });
  $('btn-detail-back').addEventListener('click', () => switchPage(state.previousPage || 'dashboard'));
  $('btn-detail-upload').addEventListener('click', () => {
    switchPage('upload');
    if (state.detailAccountId) $('upload-account-select').value = String(state.detailAccountId);
  });
  $('btn-detail-tag').addEventListener('click', () => {
    if (state.detailAccountId) openQueuePage({ bank_account_id: state.detailAccountId });
  });
  $('btn-detail-pdf').addEventListener('click', () => {
    if (state.detailAccountId) downloadExport('/api/sync/export-pdf', 'AccountsFlow_Source_Report.pdf', null, state.detailAccountId);
  });
  $('btn-detail-excel').addEventListener('click', () => {
    if (state.detailAccountId) downloadExport('/api/sync/export-excel', 'AccountsFlow_Source_Report.xlsx', null, state.detailAccountId);
  });
  $('btn-detail-delete').addEventListener('click', () => {
    if (state.detailAccountId) {
      window.deleteAccount(state.detailAccountId, $('detail-title').textContent || 'this source');
    }
  });
  if ($('btn-cc-auto-detect-emi')) {
    $('btn-cc-auto-detect-emi').addEventListener('click', () => runAutoDetectEmi(null));
  }
  if ($('btn-detail-auto-detect-emi')) {
    $('btn-detail-auto-detect-emi').addEventListener('click', () => runAutoDetectEmi(state.detailAccountId));
  }
  $('detail-fx-currency').addEventListener('change', () => {
    const cur = $('detail-fx-currency').value;
    if (FX_RATES[cur]) $('detail-fx-rate').value = FX_RATES[cur];
  });
  $('btn-detail-convert-fx').addEventListener('click', async () => {
    if (!state.detailAccountId) return;
    const cur = $('detail-fx-currency').value;
    const rate = Number($('detail-fx-rate').value);
    if (!rate || rate <= 0) return toast('Enter a valid INR exchange rate', 'error');
    if (!confirm(`Convert all transactions on this source from ${cur} to INR using rate 1 ${cur} = ₹${rate}?`)) return;
    try {
      const res = await api(`/api/accounts/${state.detailAccountId}/recalculate-currency`, {
        method: 'POST',
        body: JSON.stringify({ currency_code: cur, exchange_rate: rate }),
      });
      toast(`Converted ${res.updated_count} transactions (${cur} → INR @ ${rate})`, 'success');
      await refreshActiveViewsAfterDelete();
    } catch (err) {
      toast(err.message, 'error');
    }
  });

  $('tag-orig-currency').addEventListener('change', () => {
    const cur = $('tag-orig-currency').value;
    $('tag-orig-cur-label').textContent = cur;
    const origAmt = Number($('tag-orig-amount').value || 0);
    const rate = FX_RATES[cur] || 1.0;
    if (origAmt > 0) {
      $('tag-inr-amount').value = (origAmt * rate).toFixed(2);
    }
  });
  $('tag-orig-amount').addEventListener('input', () => {
    const cur = $('tag-orig-currency').value;
    const origAmt = Number($('tag-orig-amount').value || 0);
    const rate = FX_RATES[cur] || 1.0;
    if (origAmt > 0 && cur !== 'INR') {
      $('tag-inr-amount').value = (origAmt * rate).toFixed(2);
    } else if (origAmt > 0 && cur === 'INR') {
      $('tag-inr-amount').value = origAmt.toFixed(2);
    }
  });

  $('btn-ledger-apply').addEventListener('click', loadLedger);
  $('ledger-search').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') loadLedger();
  });

  // Add Source (Bank / Paytm / CRED / Credit Card)
  $('add-account-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    try {
      await api('/api/accounts', {
        method: 'POST',
        body: JSON.stringify({
          account_kind: $('acc-kind').value,
          account_name: $('acc-name').value,
          bank_name: $('acc-bank').value,
          account_number_last4: $('acc-last4').value || null,
          account_scope: $('acc-scope').value,
          default_company_id: $('acc-default-company').value ? Number($('acc-default-company').value) : null,
        }),
      });
      $('add-account-form').reset();
      toast('Source added!', 'success');
      await loadWorkspaceData();
    } catch (err) {
      toast(err.message, 'error');
    }
  });

  // Re-upload Edited Excel on Exports page
  $('reupload-excel-input').addEventListener('change', (e) => {
    const f = e.target.files[0];
    $('reupload-file-label').textContent = f ? `Selected: ${f.name}` : 'Reads "Master Ledger (Editable)" by Txn ID';
  });
  $('reupload-excel-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const f = $('reupload-excel-input').files[0];
    if (!f) return toast('Please choose an .xlsx file', 'error');
    const btn = $('btn-reupload-submit');
    btn.disabled = true;
    btn.textContent = 'Applying edits...';
    try {
      let res;
      if (isClientMode() && window.AccountsFlowClient) {
        const rows = await window.AccountsFlowClient.parseEditedExcelClient(f);
        res = await api('/api/sync/import-parsed-excel', {
          method: 'POST',
          body: JSON.stringify({ rows, auto_sync_google: $('reupload-auto-google').checked }),
        });
      } else {
        const fd = new FormData();
        fd.append('file', f);
        fd.append('auto_sync_google', $('reupload-auto-google').checked ? 'true' : 'false');
        res = await api('/api/sync/import-excel', { method: 'POST', body: fd });
      }
      let msg = `Updated ${res.updated_count} transactions from Excel (${res.unchanged_count} unchanged).`;
      if (res.google_sync_result) msg += ' Synced to Google Drive & Sheets!';
      if (res.google_sync_error) msg += ` (Google Sync note: ${res.google_sync_error})`;
      toast(msg, 'success');
      $('reupload-excel-form').reset();
      $('reupload-file-label').textContent = 'Reads "Master Ledger (Editable)" by Txn ID';
      await loadWorkspaceData();
    } catch (err) {
      toast(err.message, 'error');
    } finally {
      btn.disabled = false;
      btn.textContent = 'Import Excel Edits & Update Dashboard';
    }
  });

  // Statement Dropzone & Multi-File Batch Upload
  const renderStagedFiles = () => {
    const listEl = $('staged-files-list');
    if (!state.stagedUploadFiles.length) {
      listEl.classList.add('hidden');
      listEl.innerHTML = '';
      $('selected-file-label').textContent = 'Select multiple CSV, Excel (Paytm/Bank), CRED & Credit Card PDF/CSV files at once';
      return;
    }
    listEl.classList.remove('hidden');
    $('selected-file-label').textContent = `${state.stagedUploadFiles.length} file(s) ready to upload`;
    listEl.innerHTML = state.stagedUploadFiles
      .map(
        (f, idx) => `<div class="account-item" style="padding:8px 12px">
          <div>
            <strong>${escapeHtml(f.name)}</strong>
            <span class="muted small" style="margin-left:8px">${(f.size / 1024).toFixed(1)} KB</span>
          </div>
          <button type="button" class="btn btn-ghost btn-xs" onclick="removeStagedFile(${idx})">✕</button>
        </div>`
      )
      .join('');
  };

  window.removeStagedFile = (idx) => {
    state.stagedUploadFiles.splice(idx, 1);
    renderStagedFiles();
  };

  const addStagedFiles = (fileList) => {
    for (const f of Array.from(fileList || [])) {
      const dup = state.stagedUploadFiles.some((x) => x.name === f.name && x.size === f.size);
      if (!dup) state.stagedUploadFiles.push(f);
    }
    renderStagedFiles();
  };

  $('upload-account-select').addEventListener('change', () => {
    $('auto-create-wrap').classList.toggle('hidden', $('upload-account-select').value !== 'auto');
  });

  $('statement-file-input').addEventListener('change', (e) => {
    if (e.target.files.length) {
      addStagedFiles(e.target.files);
      e.target.value = '';
    }
  });
  $('dropzone').addEventListener('dragover', (e) => {
    e.preventDefault();
    $('dropzone').classList.add('dragover');
  });
  $('dropzone').addEventListener('dragleave', () => $('dropzone').classList.remove('dragover'));
  $('dropzone').addEventListener('drop', (e) => {
    e.preventDefault();
    $('dropzone').classList.remove('dragover');
    if (e.dataTransfer.files.length) {
      addStagedFiles(e.dataTransfer.files);
    }
  });

  $('upload-statement-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const accountMode = $('upload-account-select').value || 'auto';
    if (!state.stagedUploadFiles.length) return toast('Please choose or drop at least one statement file', 'error');

    const btn = $('btn-upload-submit');
    btn.disabled = true;
    btn.textContent = `Analyzing ${state.stagedUploadFiles.length} file(s)...`;
    try {
      let res;
      if (isClientMode() && window.AccountsFlowClient) {
        const parsedFiles = [];
        for (const file of state.stagedUploadFiles) {
          parsedFiles.push(await window.AccountsFlowClient.parseStatementFileClient(file));
        }
        res = await api('/api/statements/import-parsed-batch', {
          method: 'POST',
          body: JSON.stringify({
            account_mode: accountMode,
            auto_create_missing: $('upload-auto-create').checked,
            files: parsedFiles,
          }),
        });
      } else {
        const fd = new FormData();
        fd.append('account_mode', accountMode);
        fd.append('auto_create_missing', $('upload-auto-create').checked ? 'true' : 'false');
        for (const file of state.stagedUploadFiles) {
          fd.append('files', file);
        }
        res = await api('/api/statements/upload-batch', { method: 'POST', body: fd });
      }
      const statsMsg = `Processed ${res.total_files} file(s): Imported ${res.total_imported} new transactions · Skipped ${res.total_duplicates} exact duplicates · Merged ${res.total_cross_duplicates} cross-source UTR matches.`;
      toast(statsMsg, res.total_imported > 0 ? 'success' : 'info');

      $('upload-result-card').classList.remove('hidden');
      $('upload-result-title').textContent = `Batch Import Complete (${res.total_files} files)`;
      $('upload-result-stats').textContent = statsMsg;
      $('upload-batch-breakdown').innerHTML = `<table>
        <thead><tr><th>File</th><th>Detected / Assigned Source</th><th class="num">Imported</th><th>Status</th></tr></thead>
        <tbody>
          ${(res.results || [])
            .map((r) => {
              const badge =
                r.status === 'imported'
                  ? '<span class="badge badge-green">Imported</span>'
                  : r.status === 'duplicate_file'
                  ? '<span class="badge badge-amber">Duplicate File</span>'
                  : '<span class="badge badge-red">Error</span>';
              const sourceHtml = r.account_name
                ? `<strong>${escapeHtml(r.account_name)}</strong> ${kindBadge(r.account_kind)} ${r.auto_created ? '<span class="badge badge-blue">Auto-Created</span>' : ''}<div class="muted small">${escapeHtml(r.match_reason || '')}</div>`
                : `<span class="text-red small">${escapeHtml(r.error || 'Failed')}</span>`;
              return `<tr>
                <td><strong>${escapeHtml(r.filename)}</strong></td>
                <td>${sourceHtml}</td>
                <td class="num">${r.imported_count || 0}${r.cross_duplicate_count ? ` <span class="muted small">(${r.cross_duplicate_count} merged)</span>` : ''}</td>
                <td>${badge}</td>
              </tr>`;
            })
            .join('')}
        </tbody>
      </table>`;

      const firstImported = (res.results || []).find((r) => r.status === 'imported' && r.imported_count > 0);
      $('btn-upload-start-tagging').onclick = () =>
        openQueuePage(res.total_files === 1 && firstImported ? { statement_id: firstImported.statement_id } : {});

      state.stagedUploadFiles = [];
      renderStagedFiles();
      await loadWorkspaceData();
    } catch (err) {
      toast(err.message, 'error');
    } finally {
      btn.disabled = false;
      btn.textContent = 'Auto-Detect & Import All Statements';
    }
  });

  // Tagger List View + Similar Vendor Filter + 1-by-1 Focus controls
  document.querySelectorAll('#tagger-view-mode-pills .seg-pill').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.taggerViewMode = btn.dataset.view;
      state.taggerEditorOpenInList = false;
      state.taggerBulkTargetIds = null;
      if (state.taggerViewMode === 'list') {
        renderTaggerListView();
      } else {
        renderTaggerCurrent();
      }
    });
  });
  if ($('btn-complete-to-list')) {
    $('btn-complete-to-list').addEventListener('click', () => {
      state.taggerViewMode = 'list';
      state.taggerEditorOpenInList = false;
      renderTaggerListView();
    });
  }
  if ($('btn-close-tag-editor')) {
    $('btn-close-tag-editor').addEventListener('click', () => {
      state.taggerEditorOpenInList = false;
      state.taggerBulkTargetIds = null;
      $('tag-txn-form').classList.add('hidden');
      renderTaggerListView();
    });
  }
  $('tagger-statement-filter').addEventListener('change', () => {
    const val = $('tagger-statement-filter').value;
    state.currentStatementFilter = val ? Number(val) : null;
    if (state.taggerViewMode === 'list') {
      renderTaggerListView();
    } else {
      loadQueueIntoPage({ statement_id: state.currentStatementFilter });
    }
  });
  if ($('tagger-list-search')) {
    $('tagger-list-search').addEventListener('input', () => renderTaggerListView());
  }
  if ($('tagger-list-status')) {
    $('tagger-list-status').addEventListener('change', () => renderTaggerListView());
  }
  if ($('tagger-list-account')) {
    $('tagger-list-account').addEventListener('change', () => renderTaggerListView());
  }
  if ($('btn-tagger-clear-filter')) {
    $('btn-tagger-clear-filter').addEventListener('click', window.clearTaggerListFilters);
  }
  if ($('btn-vendor-clear')) {
    $('btn-vendor-clear').addEventListener('click', () => filterListByVendor('', false));
  }
  if ($('btn-vendor-select-untagged')) {
    $('btn-vendor-select-untagged').addEventListener('click', () => {
      state.taggerSelectedIds = (window._currentVendorUntagged || []).map((t) => t.id);
      renderTaggerListView();
    });
  }
  if ($('btn-vendor-select-all')) {
    $('btn-vendor-select-all').addEventListener('click', () => {
      state.taggerSelectedIds = (window._currentVendorMatches || []).map((t) => t.id);
      renderTaggerListView();
    });
  }
  if ($('btn-vendor-bulk-tag')) {
    $('btn-vendor-bulk-tag').addEventListener('click', () => {
      const ids = (window._currentVendorMatches || []).map((t) => t.id);
      const term = $('tagger-list-search') ? $('tagger-list-search').value.trim() : '';
      openBulkTagEditor(ids, term);
    });
  }
  if ($('btn-tag-selected-open')) {
    $('btn-tag-selected-open').addEventListener('click', () => {
      openBulkTagEditor(state.taggerSelectedIds.slice(), '');
    });
  }
  if ($('btn-tag-clear-selection')) {
    $('btn-tag-clear-selection').addEventListener('click', () => {
      state.taggerSelectedIds = [];
      renderTaggerListView();
    });
  }
  if ($('tag-similar-search-input')) {
    $('tag-similar-search-input').addEventListener('input', (e) => {
      const term = e.target.value.trim();
      const pool = state.taggerAllTxns.length ? state.taggerAllTxns : state.queue;
      const matches = term.length >= 2 ? findMatchingTransactions(term, pool) : [];
      window._similarManualEmpty = false;
      state.taggerCurrentVendorTerm = term;
      state.taggerCurrentSimilarIds = matches.map((m) => m.id);
      if (window._similarIsBulkMode) state.taggerBulkTargetIds = state.taggerCurrentSimilarIds.slice();
      renderSimilarRowsTable(matches, term, window._similarIsBulkMode);
    });
  }
  if ($('btn-similar-select-untagged')) {
    $('btn-similar-select-untagged').addEventListener('click', () => {
      const pool = window._similarPreviewPool || [];
      state.taggerCurrentSimilarIds = pool.filter((r) => r.tag_status !== 'tagged').map((r) => r.id);
      window._similarManualEmpty = state.taggerCurrentSimilarIds.length === 0;
      if (window._similarIsBulkMode) state.taggerBulkTargetIds = state.taggerCurrentSimilarIds.slice();
      renderSimilarRowsTable(pool, state.taggerCurrentVendorTerm, window._similarIsBulkMode);
    });
  }
  if ($('btn-similar-select-all')) {
    $('btn-similar-select-all').addEventListener('click', () => {
      const pool = window._similarPreviewPool || [];
      window._similarManualEmpty = false;
      state.taggerCurrentSimilarIds = pool.map((r) => r.id);
      if (window._similarIsBulkMode) state.taggerBulkTargetIds = state.taggerCurrentSimilarIds.slice();
      renderSimilarRowsTable(pool, state.taggerCurrentVendorTerm, window._similarIsBulkMode);
    });
  }
  if ($('btn-tag-filter-similar')) {
    $('btn-tag-filter-similar').addEventListener('click', () => {
      if (state.taggerCurrentVendorTerm) {
        state.taggerEditorOpenInList = false;
        filterListByVendor(state.taggerCurrentVendorTerm, true);
      }
    });
  }
  if ($('btn-tag-apply-similar')) {
    $('btn-tag-apply-similar').addEventListener('click', async () => {
      try {
        await saveCurrentTransaction('tagged', state.taggerCurrentSimilarIds);
      } catch (err) {
        toast(err.message, 'error');
      }
    });
  }

  document.querySelectorAll('#pill-classification .seg-pill').forEach((btn) => {
    btn.addEventListener('click', () => setClassification(btn.dataset.val));
  });
  document.querySelectorAll('#pill-payment-mode .mode-pill').forEach((btn) => {
    btn.addEventListener('click', () => setPaymentMode(btn.dataset.val));
  });
  document.querySelectorAll('#pill-bill .seg-pill').forEach((btn) => {
    btn.addEventListener('click', () => setBillAvailable(btn.dataset.val === 'true'));
  });
  $('tag-company').addEventListener('change', () => populateProjectSelect($('tag-company').value));

  $('btn-apply-rule').addEventListener('click', () => {
    const r = state.currentSuggestion;
    if (!r) return;
    setClassification(r.classification || 'company_expense');
    if (r.company_id) $('tag-company').value = String(r.company_id);
    populateProjectSelect($('tag-company').value, r.project_id || '');
    if (r.expense_type) $('tag-expense-type').value = r.expense_type;
    if (r.default_description) $('tag-description').value = r.default_description;
    if (r.payment_mode) setPaymentMode(r.payment_mode);
    setBillAvailable(Boolean(r.bill_available));
    toast('Applied saved suggestion', 'success');
  });

  $('tag-txn-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    try {
      await saveCurrentTransaction('tagged');
    } catch (err) {
      toast(err.message, 'error');
    }
  });
  $('btn-tag-skip').addEventListener('click', async () => {
    try {
      await saveCurrentTransaction('skipped');
    } catch (err) {
      toast(err.message, 'error');
    }
  });
  $('btn-tag-prev').addEventListener('click', () => {
    if (state.queueIndex > 0) {
      state.queueIndex -= 1;
      renderTaggerCurrent();
    }
  });
  $('btn-tag-delete').addEventListener('click', async () => {
    const txn = state.queue[state.queueIndex];
    if (!txn) return;
    const deleted = await window.deleteTransaction(txn.id);
    if (deleted) {
      state.queue.splice(state.queueIndex, 1);
      if (state.queueIndex >= state.queue.length && state.queueIndex > 0) {
        state.queueIndex -= 1;
      }
      renderTaggerCurrent();
    }
  });

  $('btn-quick-company').addEventListener('click', async () => {
    const name = prompt('Enter new Company name:');
    if (!name || !name.trim()) return;
    const res = await api('/api/admin/companies', { method: 'POST', body: JSON.stringify({ name: name.trim() }) });
    await loadWorkspaceData();
    $('tag-company').value = String(res.company.id);
    populateProjectSelect(res.company.id);
  });
  $('btn-quick-project').addEventListener('click', async () => {
    const name = prompt('Enter new Project name:');
    if (!name || !name.trim()) return;
    const companyId = $('tag-company').value ? Number($('tag-company').value) : null;
    const res = await api('/api/admin/projects', { method: 'POST', body: JSON.stringify({ name: name.trim(), company_id: companyId }) });
    await loadWorkspaceData();
    populateProjectSelect(companyId, res.project.id);
  });

  // Admin subtabs & forms
  document.querySelectorAll('.subtab').forEach((btn) => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('.subtab').forEach((b) => b.classList.toggle('active', b === btn));
      document.querySelectorAll('.admintab').forEach((t) => t.classList.toggle('hidden', t.id !== `admintab-${btn.dataset.admintab}`));
    });
  });

  $('add-company-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    await api('/api/admin/companies', {
      method: 'POST',
      body: JSON.stringify({ name: $('new-company-name').value, code: $('new-company-code').value || null }),
    });
    $('add-company-form').reset();
    await loadAdminMasters();
    toast('Company saved', 'success');
  });

  $('add-project-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    await api('/api/admin/projects', {
      method: 'POST',
      body: JSON.stringify({
        name: $('new-project-name').value,
        company_id: $('new-project-company').value ? Number($('new-project-company').value) : null,
      }),
    });
    $('add-project-form').reset();
    await loadAdminMasters();
    toast('Project added', 'success');
  });

  if ($('new-expense-kind')) {
    $('new-expense-kind').addEventListener('change', () => {
      state.adminShowAllExpenseTypes = false;
      renderAdminExpenseTypes();
    });
  }
  if ($('btn-admin-expense-show-all')) {
    $('btn-admin-expense-show-all').addEventListener('click', () => {
      state.adminShowAllExpenseTypes = !state.adminShowAllExpenseTypes;
      renderAdminExpenseTypes();
    });
  }

  $('add-expense-type-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    await api('/api/admin/expense-types', {
      method: 'POST',
      body: JSON.stringify({ name: $('new-expense-name').value, kind: $('new-expense-kind').value }),
    });
    $('new-expense-name').value = '';
    await loadAdminMasters();
    toast('Expense type added', 'success');
  });

  $('set-sync-mode').addEventListener('change', toggleSyncModeFields);

  $('google-settings-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    try {
      await api('/api/admin/settings', {
        method: 'PUT',
        body: JSON.stringify({
          organization_name: $('set-org-name').value,
          currency_symbol: $('set-currency').value,
          google_sync_mode: $('set-sync-mode').value,
          google_drive_folder_id: extractGoogleId($('set-folder-id').value),
          google_spreadsheet_id: extractGoogleId($('set-sheet-id').value),
          apps_script_url: $('set-script-url').value,
          apps_script_secret: $('set-script-secret').value,
          service_account_json: $('set-sa-json').value,
        }),
      });
      toast('Google Drive & Sheets settings saved!', 'success');
      await loadWorkspaceData();
    } catch (err) {
      toast(err.message, 'error');
    }
  });

  $('btn-test-google').addEventListener('click', async () => {
    try {
      const res = await api('/api/sync/test', { method: 'POST' });
      toast(res.message, 'success');
    } catch (err) {
      toast(err.message, 'error');
    }
  });

  $('btn-copy-gs').addEventListener('click', async () => {
    await navigator.clipboard.writeText($('apps-script-code').textContent);
    toast('Apps Script Code.gs copied to clipboard!', 'success');
  });

  $('btn-admin-sync-now').addEventListener('click', syncGoogleNow);

  if ($('btn-download-json-backup')) {
    $('btn-download-json-backup').addEventListener('click', async () => {
      try {
        const resp = await fetch(`${getApiBaseUrl()}/api/admin/backup-json`, {
          headers: { Authorization: `Bearer ${state.token}` },
        });
        if (!resp.ok) throw new Error('Backup download failed');
        const blob = await resp.blob();
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = `AccountsFlow_Full_Backup_${new Date().toISOString().slice(0, 10)}.json`;
        a.click();
        URL.revokeObjectURL(url);
        toast('Downloaded full workspace JSON backup', 'success');
      } catch (err) {
        toast(err.message, 'error');
      }
    });
  }

  if ($('restore-json-input')) {
    $('restore-json-input').addEventListener('change', async (e) => {
      const f = e.target.files && e.target.files[0];
      e.target.value = '';
      if (!f) return;
      if (!confirm(`Restore workspace data from '${f.name}'? Existing matching IDs will be updated cleanly.`)) return;
      try {
        const text = await f.text();
        const parsed = JSON.parse(text);
        const res = await api('/api/admin/restore-json', {
          method: 'POST',
          body: JSON.stringify(parsed),
        });
        const total = Object.values(res.restored || {}).reduce((a, b) => a + Number(b || 0), 0);
        toast(`Restored ${total} records from JSON backup!`, 'success');
        await loadWorkspaceData();
        await loadAdminSettings();
      } catch (err) {
        toast(`Restore failed: ${err.message}`, 'error');
      }
    });
  }

  if ($('btn-restore-google')) {
    $('btn-restore-google').addEventListener('click', async () => {
      if (!confirm('Pull latest AccountsFlow_Full_Backup.json from your connected Google Drive folder?')) return;
      try {
        const res = await api('/api/sync/restore-from-google', { method: 'POST' });
        const total = Object.values(res.restored || {}).reduce((a, b) => a + Number(b || 0), 0);
        toast(`Restored ${total} records from Google Drive backup!`, 'success');
        await loadWorkspaceData();
        await loadAdminSettings();
      } catch (err) {
        toast(err.message, 'error');
      }
    });
  }

  $('btn-during-excel').addEventListener('click', () => window.downloadExcelNow(state.currentStatementFilter));
  $('btn-during-pdf').addEventListener('click', () => window.downloadPdfNow(state.currentStatementFilter));
}

init();
