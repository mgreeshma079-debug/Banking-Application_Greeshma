/* Brightwater Bank web UI - vanilla JS single-page app.
 * Talks ONLY to the api-gateway via /api (nginx reverse proxy). All dynamic text is escaped.
 */
'use strict';

const API = '/api';
const app = document.getElementById('app');
const state = {
  token: sessionStorage.getItem('bw_token') || '',
  user: JSON.parse(sessionStorage.getItem('bw_user') || 'null'),
  accounts: [],
  profile: null,
  chat: [],
  authTab: 'login',
  payTab: 'transfer',
  adminTab: 'documents',
  pendingRequestId: newRequestId(),
};

// ------------------------------------------------------------------ helpers
function esc(v) {
  return String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
function newRequestId() {
  return 'tr-' + (crypto.randomUUID ? crypto.randomUUID() : Date.now() + '-' + Math.random().toString(16).slice(2));
}
function inr(v) {
  const n = Number(v || 0);
  return 'INR ' + n.toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}
function when(v) {
  if (!v) return '';
  const d = new Date(v);
  return isNaN(d) ? esc(v) : d.toLocaleString('en-IN', { dateStyle: 'medium', timeStyle: 'short' });
}
function toast(msg, kind = '') {
  const el = document.createElement('div');
  el.className = 'toast ' + kind;
  el.textContent = msg;
  document.getElementById('toasts').appendChild(el);
  setTimeout(() => el.remove(), 4500);
}
function formData(form) {
  return Object.fromEntries(new FormData(form).entries());
}
const isAdmin = () => state.user && state.user.role === 'ADMIN';

async function api(method, path, body, isForm = false) {
  const headers = {};
  if (state.token) headers.Authorization = 'Bearer ' + state.token;
  let payload;
  if (isForm) payload = body;
  else if (body !== undefined) { headers['Content-Type'] = 'application/json'; payload = JSON.stringify(body); }
  const res = await fetch(API + path, { method, headers, body: payload });
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = text; }
  if (res.status === 401 && state.token && !path.startsWith('/auth/')) {
    logout();
    toast('Your session has expired. Please log in again.', 'error');
  }
  if (!res.ok) {
    const err = new Error((data && data.error && data.error.message) || `Request failed (${res.status})`);
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return data;
}

function setSession(token, user) {
  state.token = token;
  state.user = user;
  sessionStorage.setItem('bw_token', token);
  sessionStorage.setItem('bw_user', JSON.stringify(user));
}
function logout() {
  state.token = '';
  state.user = null;
  state.accounts = [];
  state.profile = null;
  state.chat = [];
  sessionStorage.clear();
  location.hash = '';
  render();
}

// ------------------------------------------------------------------ auth view
function renderAuth() {
  const login = state.authTab === 'login';
  app.innerHTML = `
  <div class="auth-wrap">
    <section class="auth-hero">
      <div class="logo"><span class="logo-mark">B</span> Brightwater Bank</div>
      <div>
        <h1>Banking made simple,<br>with an assistant you can trust.</h1>
        <p>Open accounts, move money and view statements. Ask our AI assistant about fees and policies.
           Every answer cites the bank's official documents.</p>
        <ul>
          <li>Instant transfers with duplicate protection</li>
          <li>Plain-language explanations of your transactions</li>
          <li>Your data stays yours: personal details are masked</li>
        </ul>
      </div>
      <p class="small">Fictional bank built for the EY AI Training capstone.</p>
    </section>
    <section class="auth-panel">
      <div class="auth-card">
        <h1>${login ? 'Welcome back' : 'Create your account'}</h1>
        <p class="muted">${login ? 'Log in to continue to online banking.' : 'It takes less than a minute.'}</p>
        <div class="tabs">
          <button class="tab ${login ? 'active' : ''}" data-action="auth-tab" data-tab="login">Log in</button>
          <button class="tab ${login ? '' : 'active'}" data-action="auth-tab" data-tab="register">Register</button>
        </div>
        <form data-form="${login ? 'login' : 'register'}">
          <label>Username</label>
          <input name="username" required autocomplete="username" minlength="3" maxlength="50" pattern="[A-Za-z0-9_.\\-]+">
          ${login ? '' : '<label>Email</label><input name="email" type="email" required autocomplete="email">'}
          <label>Password</label>
          <input name="password" type="password" required minlength="${login ? 1 : 8}" autocomplete="${login ? 'current-password' : 'new-password'}">
          ${login ? '' : '<p class="small muted">At least 8 characters.</p>'}
          <button class="btn block" type="submit">${login ? 'Log in' : 'Create account'}</button>
        </form>
      </div>
    </section>
  </div>`;
}

// ------------------------------------------------------------------ shell
const NAV = [
  { id: 'dashboard', label: 'Dashboard', icon: '&#9776;', customer: true },
  { id: 'payments', label: 'Payments', icon: '&#8644;', customer: true },
  { id: 'statement', label: 'Statements', icon: '&#9783;', customer: true },
  { id: 'assistant', label: 'AI Assistant', icon: '&#10022;' },
  { id: 'notifications', label: 'Notifications', icon: '&#9993;', customer: true },
];

function currentRoute() {
  const r = (location.hash || '').replace('#/', '');
  const valid = NAV.map(n => n.id).concat(['admin']);
  if (valid.includes(r)) return r;
  return isAdmin() ? 'admin' : 'dashboard';
}

function renderShell(route, inner) {
  const nav = NAV.filter(n => !(isAdmin() && n.customer)).map(n =>
    `<a class="nav-item ${route === n.id ? 'active' : ''}" href="#/${n.id}"><span class="nav-icon">${n.icon}</span>${n.label}</a>`).join('');
  const adminNav = isAdmin()
    ? `<div class="nav-section">Administration</div>
       <a class="nav-item ${route === 'admin' ? 'active' : ''}" href="#/admin"><span class="nav-icon">&#9881;</span>Admin console</a>` : '';
  const initial = esc((state.user.username || '?').charAt(0).toUpperCase());
  app.innerHTML = `
  <div class="shell">
    <aside class="sidebar">
      <div class="logo"><span class="logo-mark">B</span> Brightwater</div>
      ${nav}${adminNav}
      <div class="sidebar-foot">Microservices + Azure OpenAI<br>Capstone demo</div>
    </aside>
    <div class="main">
      <header class="topbar">
        <div class="muted small" id="crumb">${esc(route.charAt(0).toUpperCase() + route.slice(1))}</div>
        <div class="userchip">
          <span class="badge ${isAdmin() ? 'violet' : 'info'}">${esc(state.user.role)}</span>
          <span>${esc(state.user.username)}</span>
          <span class="avatar">${initial}</span>
          <button class="btn secondary sm" data-action="logout">Log out</button>
        </div>
      </header>
      <main class="content" id="view">${inner}</main>
    </div>
  </div>`;
}

async function render() {
  if (!state.token || !state.user) return renderAuth();
  const route = currentRoute();
  renderShell(route, '<div class="empty">Loading...</div>');
  try {
    await VIEWS[route]();
  } catch (e) {
    view(`<div class="result error">${esc(e.message)}</div>`);
  }
  if (route === 'assistant') scrollChat();
}
function view(html) {
  const el = document.getElementById('view');
  if (el) el.innerHTML = html;
}

async function loadAccounts() {
  state.accounts = await api('GET', '/accounts');
  return state.accounts;
}
function accountOptions(selected) {
  if (!state.accounts.length) return '<option value="">No accounts yet</option>';
  return state.accounts.map(a => `<option value="${esc(a.account_number)}" ${a.account_number === selected ? 'selected' : ''}>
    ${esc(a.account_type)} · ${esc(a.account_number)} · ${inr(a.balance)}</option>`).join('');
}

// ------------------------------------------------------------------ dashboard
async function viewDashboard() {
  let profile = null;
  try { profile = await api('GET', '/customers/me'); } catch (e) { if (e.status !== 404) throw e; }
  state.profile = profile;
  if (!profile) {
    view(`
      <div class="page-head"><div><h1>Welcome, ${esc(state.user.username)}</h1>
      <p class="muted">Complete your profile to open your first account.</p></div></div>
      <div class="card">
        <h2>Create your customer profile</h2>
        <form data-form="profile">
          <div class="field-row">
            <div><label>Full name</label><input name="full_name" required minlength="2"></div>
            <div><label>Phone</label><input name="phone" required pattern="\\+?[0-9]{10,15}" placeholder="9876543210"></div>
          </div>
          <div class="field-row">
            <div><label>Email</label><input name="email" type="email" required></div>
            <div><label>Date of birth</label><input name="date_of_birth" type="date"></div>
          </div>
          <label>Address</label><input name="address" maxlength="300">
          <button class="btn block" type="submit">Save profile</button>
        </form>
      </div>`);
    return;
  }
  const [accounts, notes] = await Promise.all([loadAccounts(), api('GET', '/notifications?limit=6')]);
  const total = accounts.reduce((s, a) => s + Number(a.balance), 0);
  const cards = accounts.map(a => `
    <div class="account-card ${a.account_type === 'CURRENT' ? 'current' : ''}">
      <div class="acct-type">${esc(a.account_type)} account</div>
      <div class="acct-no">${esc(a.account_number)}</div>
      <div class="small">Available balance</div>
      <div class="acct-bal">${inr(a.balance)}</div>
      <div class="acct-actions">
        <a class="btn sm" href="#/payments">Move money</a>
        <button class="btn sm" data-action="goto-statement" data-account="${esc(a.account_number)}">Statement</button>
      </div>
    </div>`).join('');
  const noteList = notes.length ? notes.map(n => `
    <div class="list-item"><div>${esc(n.message)}<div class="small muted">${esc(n.event_type)}</div></div>
    <div class="small muted nowrap">${when(n.created_at)}</div></div>`).join('') : '<div class="empty">No notifications yet</div>';
  view(`
    <div class="page-head">
      <div><h1>Hello, ${esc(profile.full_name.split(' ')[0])}</h1>
      <p class="muted">Here is an overview of your accounts.</p></div>
      <form data-form="open-account" class="actions">
        <select name="account_type"><option value="SAVINGS">Savings account</option><option value="CURRENT">Current account</option></select>
        <button class="btn" type="submit">+ Open account</button>
      </form>
    </div>
    <div class="grid grid-3">
      <div class="card"><div class="stat-label">Total balance</div><div class="stat-value">${inr(total)}</div>
        <div class="stat-sub">${accounts.length} account(s)</div></div>
      <div class="card"><div class="stat-label">KYC status</div><div class="stat-value">
        <span class="badge ${profile.kyc_status === 'VERIFIED' ? 'ok' : profile.kyc_status === 'REJECTED' ? 'bad' : 'warn'}">${esc(profile.kyc_status)}</span></div>
        <div class="stat-sub">Customer ID ${esc(profile.customer_id.slice(0, 8))}</div></div>
      <div class="card"><div class="stat-label">Need help?</div>
        <p class="small muted">Ask the AI assistant about fees, limits or your recent transactions.</p>
        <a class="btn sm" href="#/assistant">Open assistant</a></div>
    </div>
    <h2 class="section-gap"></h2>
    <div class="grid grid-2">
      <div class="grid">${cards || '<div class="card empty">You have no accounts yet. Open one with the button above.</div>'}</div>
      <div class="card"><div class="card-head"><h2>Recent activity</h2><a href="#/notifications" class="small">View all</a></div>${noteList}</div>
    </div>`);
}

// ------------------------------------------------------------------ payments
async function viewPayments() {
  await loadAccounts();
  const t = state.payTab;
  const seg = ['transfer', 'deposit', 'withdraw'].map(x =>
    `<button class="${t === x ? 'active' : ''}" data-action="pay-tab" data-tab="${x}">${x.charAt(0).toUpperCase() + x.slice(1)}</button>`).join('');
  let form;
  if (!state.accounts.length) {
    form = '<div class="notice warn">Open an account on the dashboard first.</div>';
  } else if (t === 'transfer') {
    form = `
      <form data-form="transfer">
        <label>From account</label><select name="source_account">${accountOptions()}</select>
        <label>To account number</label><input name="destination_account" required placeholder="SB1234567890" pattern="[A-Z]{2}[0-9]{10}">
        <div class="field-row">
          <div><label>Amount (INR)</label><input name="amount" type="number" min="0.01" step="0.01" required></div>
          <div><label>Description</label><input name="description" maxlength="140" placeholder="e.g. Rent share"></div>
        </div>
        <label>Request ID (idempotency key)</label><input name="request_id" class="mono" value="${esc(state.pendingRequestId)}" readonly>
        <p class="small muted">If the network fails, retrying with the same request ID never debits you twice.</p>
        <div class="actions">
          <button class="btn" type="submit">Send money</button>
          <button class="btn secondary" type="button" data-action="new-request-id">New request ID</button>
        </div>
      </form>`;
  } else {
    form = `
      <form data-form="${t}">
        <label>Account</label><select name="account_number">${accountOptions()}</select>
        <div class="field-row">
          <div><label>Amount (INR)</label><input name="amount" type="number" min="0.01" step="0.01" required></div>
          <div><label>Description</label><input name="description" maxlength="140"></div>
        </div>
        <button class="btn block" type="submit">${t === 'deposit' ? 'Deposit funds' : 'Withdraw funds'}</button>
      </form>`;
  }
  view(`
    <div class="page-head"><div><h1>Payments</h1><p class="muted">Deposit, withdraw or transfer between accounts.</p></div></div>
    <div class="grid grid-2">
      <div class="card"><div class="segmented">${seg}</div>${form}<div id="pay-result"></div></div>
      <div class="card"><h2>Your accounts</h2>
        ${state.accounts.map(a => `<div class="list-item"><div><b>${esc(a.account_type)}</b><div class="small muted mono">${esc(a.account_number)}</div></div>
          <div class="right"><b>${inr(a.balance)}</b></div></div>`).join('') || '<div class="empty">No accounts</div>'}
      </div>
    </div>`);
}

function payResult(html, error = false) {
  const el = document.getElementById('pay-result');
  if (el) el.innerHTML = `<div class="result ${error ? 'error' : ''}">${html}</div>`;
}

// ------------------------------------------------------------------ statement
async function viewStatement() {
  await loadAccounts();
  const params = new URLSearchParams((location.hash.split('?')[1]) || '');
  const acct = sessionStorage.getItem('bw_stmt_acct') || (state.accounts[0] && state.accounts[0].account_number) || '';
  view(`
    <div class="page-head"><div><h1>Statements</h1><p class="muted">Newest first, with running balance.</p></div></div>
    <div class="card">
      <form data-form="statement" class="grid grid-4">
        <div><label>Account</label><select name="account">${accountOptions(acct)}</select></div>
        <div><label>From</label><input type="date" name="from" value="${esc(params.get('from') || '')}"></div>
        <div><label>To</label><input type="date" name="to" value="${esc(params.get('to') || '')}"></div>
        <div><label>&nbsp;</label><button class="btn" type="submit">Show statement</button></div>
      </form>
    </div>
    <div class="card section-gap" id="stmt"><div class="empty">Choose an account and click Show statement.</div></div>`);
  if (acct) await loadStatement(acct, '', '');
}

async function loadStatement(acct, from, to) {
  sessionStorage.setItem('bw_stmt_acct', acct);
  const q = new URLSearchParams();
  if (from) q.set('from', from);
  if (to) q.set('to', to);
  const s = await api('GET', `/accounts/${encodeURIComponent(acct)}/statement?${q}`);
  const rows = s.transactions.map(t => `
    <tr>
      <td class="nowrap">${when(t.date)}</td>
      <td>${esc(t.description || t.kind)}${t.counterparty_account ? `<div class="small muted">${t.direction === 'DEBIT' ? 'To' : 'From'} ${esc(t.counterparty_account)}</div>` : ''}</td>
      <td><span class="badge">${esc(t.kind)}</span></td>
      <td class="right amount-out">${t.direction === 'DEBIT' ? '- ' + inr(t.amount) : ''}</td>
      <td class="right amount-in">${t.direction === 'CREDIT' ? '+ ' + inr(t.amount) : ''}</td>
      <td class="right"><b>${inr(t.running_balance)}</b></td>
    </tr>`).join('');
  document.getElementById('stmt').innerHTML = `
    <div class="card-head"><h2>${esc(s.account_type)} · <span class="mono">${esc(s.account_number)}</span></h2>
      <div>Current balance <b>${inr(s.current_balance)}</b></div></div>
    <div class="table-wrap"><table>
      <thead><tr><th>Date</th><th>Details</th><th>Type</th><th class="right">Debit</th><th class="right">Credit</th><th class="right">Balance</th></tr></thead>
      <tbody>${rows || '<tr><td colspan="6" class="empty">No transactions in this period</td></tr>'}</tbody>
    </table></div>`;
}

// ------------------------------------------------------------------ notifications
async function viewNotifications() {
  const notes = await api('GET', '/notifications?limit=100');
  view(`
    <div class="page-head"><div><h1>Notifications</h1><p class="muted">Recorded asynchronously from bank events (RabbitMQ).</p></div></div>
    <div class="card">${notes.map(n => `
      <div class="list-item"><div>${esc(n.message)}<div class="small muted">${esc(n.event_type)} · ref ${esc(n.correlation_id || '-')}</div></div>
      <div class="small muted nowrap">${when(n.created_at)}</div></div>`).join('') || '<div class="empty">No notifications yet</div>'}</div>`);
}

// ------------------------------------------------------------------ AI assistant
const OUTCOME_STYLE = {
  ALLOWED: ['ok', 'Answered'], NOT_FOUND: ['', 'Not in documents'], NO_SOURCE_NO_ANSWER: ['', 'No source, no answer'],
  BLOCKED_PROMPT_INJECTION: ['bad', 'Blocked: prompt injection'], REFUSED_ACTION: ['warn', 'Refused: action request'],
  REFUSED_OTHER_CUSTOMER: ['warn', "Refused: other customer's data"], REFUSED_OUT_OF_SCOPE: ['warn', 'Refused: out of scope'],
  REFUSED_FINANCIAL_ADVICE: ['warn', 'Refused: financial advice'], ESCALATED: ['violet', 'Escalated to a human'],
  CONTENT_FILTERED: ['bad', 'Content filtered'], TOOL_ACCESS_DENIED: ['warn', 'Tool access denied'], INVALID_OUTPUT: ['bad', 'Invalid output'],
};
const SUGGESTIONS = [
  'What is the minimum balance for a savings account?',
  'What charges apply to an overseas card transaction?',
  'How many days do I have to dispute a card transaction?',
  'Am I eligible for a personal loan and what documents do I need?',
  'Explain my last 3 transactions',
  'What is the bank\'s share price today?',
];

function renderMessage(m) {
  if (m.role === 'user') return `<div class="msg user"><div class="bubble">${esc(m.text)}</div></div>`;
  if (m.pending) return '<div class="msg bot"><div class="bubble typing">Brightwater Assist is thinking...</div></div>';
  if (m.error) return `<div class="msg bot"><div class="bubble result error">${esc(m.error)}</div></div>`;
  const r = m.data;
  const [cls, label] = OUTCOME_STYLE[r.guardrails.outcome] || ['', r.guardrails.outcome];
  const sources = (r.sources || []).map(s => `<span class="source">${esc(s.document)} · p.${esc(s.page)}</span>`).join('');
  const tools = (r.tool_calls || []).map(t => `${esc(t.tool)}(${esc(JSON.stringify(t.arguments))}) → ${esc(t.status)}`).join('<br>');
  const pii = r.guardrails.pii_masked.length ? `<span class="badge warn">PII masked: ${esc(r.guardrails.pii_masked.join(', '))}</span>` : '';
  const conf = r.confidence && r.confidence !== 'n/a' ? `<span class="badge info">confidence: ${esc(r.confidence)}</span>` : '';
  return `
    <div class="msg bot">
      <div class="bubble">${esc(r.answer)}${sources ? `<div class="sources">${sources}</div>` : ''}</div>
      <div class="msg-meta"><span class="badge ${cls}">${esc(label)}</span>${pii}${conf}
        <span>${r.usage.total_tokens} tokens${r.usage.embedding_tokens ? ' + ' + r.usage.embedding_tokens + ' embedding' : ''}</span>
        <span>· $${Number(r.usage.estimated_cost_usd).toFixed(5)}</span><span>· ${Math.round(r.latency_ms)} ms</span></div>
      <details class="trace"><summary>Details</summary><dl class="kv">
        <dt>Use case</dt><dd>${esc(r.use_case)}</dd>
        <dt>Masked question</dt><dd>${esc(r.guardrails.masked_question)}</dd>
        ${r.model.prompt ? `<dt>Prompt template</dt><dd>${esc(r.model.prompt)}</dd>` : ''}
        <dt>Model</dt><dd>${esc(r.model.chat_deployment)}</dd>
        ${tools ? `<dt>Tool calls</dt><dd class="mono">${tools}</dd>` : ''}
        ${r.escalation.escalated ? `<dt>Escalation</dt><dd>${esc(r.escalation.reference)}</dd>` : ''}
        <dt>Correlation ID</dt><dd class="mono">${esc(r.correlation_id)}</dd>
      </dl></details>
      <div class="disclaimer">${esc(r.disclaimer)}</div>
    </div>`;
}

function viewAssistant() {
  const log = state.chat.length ? state.chat.map(renderMessage).join('') : `
    <div class="welcome"><h2>Hi, I'm Brightwater Assist</h2>
      <p>I answer questions about the bank's products, fees and policies, citing the official documents.
      I can also explain your recent transactions. I can't move money or give investment advice.</p>
      <div class="pill-row section-gap">${SUGGESTIONS.map(s => `<button class="pill" data-action="suggest" data-q="${esc(s)}">${esc(s)}</button>`).join('')}</div>
    </div>`;
  view(`
    <div class="page-head"><div><h1>AI Assistant</h1><p class="muted">Powered by Azure OpenAI, grounded in the bank's documents.</p></div>
      <div class="actions">${isAdmin() ? '' : '<button class="btn secondary" data-action="explain">Explain my last 3 transactions</button>'}
      <button class="btn secondary" data-action="clear-chat">Clear chat</button></div></div>
    <div class="card chat">
      <div class="chat-log" id="chat-log">${log}</div>
      <div class="chat-input"><form data-form="chat">
        <textarea name="question" placeholder="Ask about fees, limits, loans, disputes... (Enter to send)" maxlength="2000" required></textarea>
        <button class="btn" type="submit">Send</button>
      </form></div>
    </div>`);
  const ta = document.querySelector('[data-form="chat"] textarea');
  if (ta) {
    ta.focus();
    ta.addEventListener('keydown', e => {
      if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); ta.form.requestSubmit(); }
    });
  }
}
function scrollChat() {
  const el = document.getElementById('chat-log');
  if (el) el.scrollTop = el.scrollHeight;
}
function refreshChat() {
  const el = document.getElementById('chat-log');
  if (el) { el.innerHTML = state.chat.map(renderMessage).join(''); scrollChat(); }
}
async function ask(path, body, displayText) {
  state.chat.push({ role: 'user', text: displayText });
  const pending = { role: 'bot', pending: true };
  state.chat.push(pending);
  if (!document.getElementById('chat-log')) viewAssistant(); else refreshChat();
  try {
    pending.data = await api('POST', path, body);
  } catch (e) {
    pending.error = e.message;
  }
  pending.pending = false;
  refreshChat();
}

// ------------------------------------------------------------------ admin
async function viewAdmin() {
  const t = state.adminTab;
  const tabs = [['documents', 'Documents (Blob)'], ['knowledge', 'Knowledge base'], ['audit', 'AI audit log'],
                ['usage', 'Tokens & cost'], ['customers', 'Customers'], ['health', 'System health']];
  const seg = tabs.map(([id, label]) => `<button class="${t === id ? 'active' : ''}" data-action="admin-tab" data-tab="${id}">${label}</button>`).join('');
  view(`<div class="page-head"><div><h1>Admin console</h1><p class="muted">Documents, ingestion, governance and operations.</p></div></div>
        <div class="segmented">${seg}</div><div id="admin-body"><div class="empty">Loading...</div></div>`);
  const body = document.getElementById('admin-body');
  body.innerHTML = await ADMIN[t]();
}

const ADMIN = {
  async documents() {
    const d = await api('GET', '/documents');
    const rows = d.documents.map(x => `<tr><td><b>${esc(x.name)}</b><div class="small muted mono">${esc(x.blob_path)}</div></td>
      <td class="right">${(x.size_bytes / 1024).toFixed(1)} KB</td><td>${when(x.last_modified)}</td><td>${esc(x.uploaded_by || '-')}</td>
      <td class="right"><button class="btn danger sm" data-action="delete-doc" data-name="${esc(x.name)}">Delete</button></td></tr>`).join('');
    return `<div class="grid grid-2">
      <div class="card"><div class="card-head"><h2>Container: ${esc(d.container)}</h2><span class="badge info">${d.count} documents</span></div>
        <div class="table-wrap"><table><thead><tr><th>Document</th><th class="right">Size</th><th>Modified</th><th>By</th><th></th></tr></thead>
        <tbody>${rows || '<tr><td colspan="5" class="empty">No documents</td></tr>'}</tbody></table></div></div>
      <div class="card"><h2>Upload policy document</h2><p class="small muted">PDF, DOCX, TXT or MD, up to 20 MB. Stored in Azure Blob Storage.</p>
        <form data-form="upload"><input type="file" name="file" accept=".pdf,.docx,.txt,.md" required>
        <button class="btn block" type="submit">Upload to Blob Storage</button></form>
        <div class="notice section-gap">After uploading, open <b>Knowledge base</b> and run ingestion so the assistant can use the document.</div></div>
    </div>`;
  },
  async knowledge() {
    const s = await api('GET', '/ai/collection/stats');
    const docs = Object.entries(s.documents || {}).map(([k, v]) => `<div class="list-item"><span>${esc(k)}</span><b>${v} chunks</b></div>`).join('');
    return `<div class="grid grid-2">
      <div class="card"><div class="card-head"><h2>Vector database (Qdrant)</h2><span class="badge ${s.exists ? 'ok' : 'warn'}">${s.exists ? 'ready' : 'empty'}</span></div>
        <div class="grid grid-3">
          <div><div class="stat-label">Chunks</div><div class="stat-value">${s.points || 0}</div></div>
          <div><div class="stat-label">Documents</div><div class="stat-value">${s.document_count || 0}</div></div>
          <div><div class="stat-label">Vector size</div><div class="stat-value">${s.vector_size || '-'}</div></div>
        </div><div class="section-gap">${docs || '<div class="empty">No chunks yet. Run ingestion.</div>'}</div>
        <p class="small muted section-gap">Collection <span class="mono">${esc(s.collection)}</span> · distance ${esc(s.distance || '-')}</p></div>
      <div class="card"><h2>Run ingestion</h2>
        <p class="small muted">Reads every blob, extracts text, splits it into overlapping chunks, embeds them with Azure OpenAI and stores them in Qdrant.
        Unchanged documents are skipped, so there are no duplicate chunks.</p>
        <form data-form="ingest"><label class="nowrap"><input type="checkbox" name="force" class="inline-check"> Force re-embedding of all documents</label>
        <button class="btn block" type="submit">Run ingestion</button></form><div id="ingest-result"></div></div>
    </div>`;
  },
  async audit() {
    const rows = await api('GET', '/ai/audit?limit=50');
    const tr = rows.map(a => {
      const [cls, label] = OUTCOME_STYLE[a.guardrail_outcome] || ['', a.guardrail_outcome];
      return `<tr><td class="nowrap small">${when(a.timestamp)}</td><td class="small mono">${esc(a.user_id.slice(0, 8))}</td>
        <td><span class="badge ${cls}">${esc(label)}</span>${a.escalated ? ' <span class="badge violet">escalated</span>' : ''}</td>
        <td class="small">${esc(a.use_case)}<div class="muted">${esc(a.prompt_template ? a.prompt_template + '@' + a.prompt_version : '-')}</div></td>
        <td class="small">${esc(a.masked_question || '')}</td>
        <td class="right small">${a.total_tokens}<div class="muted">+${a.embedding_tokens} emb</div></td>
        <td class="small">${esc((a.retrieved_sources || []).slice(0, 3).map(s => s.document + (s.page ? ' p.' + s.page : '')).join(', '))}</td></tr>`;
    }).join('');
    return `<div class="card"><div class="card-head"><h2>Every AI request is audited</h2><span class="small muted">Masked text only, never raw PII</span></div>
      <div class="table-wrap"><table><thead><tr><th>Time</th><th>User</th><th>Guardrail outcome</th><th>Use case / prompt</th><th>Masked question</th><th class="right">Tokens</th><th>Sources</th></tr></thead>
      <tbody>${tr || '<tr><td colspan="7" class="empty">No AI requests yet</td></tr>'}</tbody></table></div></div>`;
  },
  async usage() {
    const [u, cfg] = await Promise.all([api('GET', '/ai/usage'), api('GET', '/ai/config')]);
    const cards = Object.entries(u.by_use_case).map(([k, v]) => `<div class="card"><div class="stat-label">${esc(k)}</div>
      <div class="stat-value">$${v.cost_per_1000_questions_usd}</div><div class="stat-sub">per 1,000 questions</div>
      <dl class="kv section-gap"><dt>Requests</dt><dd>${v.requests}</dd><dt>Avg prompt tokens</dt><dd>${v.avg_prompt_tokens}</dd>
      <dt>Avg completion tokens</dt><dd>${v.avg_completion_tokens}</dd><dt>Avg embedding tokens</dt><dd>${v.avg_embedding_tokens}</dd>
      <dt>Avg latency</dt><dd>${v.avg_latency_ms} ms</dd></dl></div>`).join('');
    const p = u.pricing_usd_per_1m_tokens;
    return `<div class="grid grid-3">${cards || '<div class="card empty">No model calls yet</div>'}</div>
      <div class="grid grid-2 section-gap">
        <div class="card"><h2>Pricing used (USD per 1M tokens)</h2><dl class="kv"><dt>Input</dt><dd>$${p.input}</dd><dt>Output</dt><dd>$${p.output}</dd><dt>Embedding</dt><dd>$${p.embedding}</dd></dl></div>
        <div class="card"><h2>Active configuration</h2><pre class="json">${esc(JSON.stringify(cfg, null, 2))}</pre></div>
      </div>`;
  },
  async customers() {
    const list = await api('GET', '/customers');
    const rows = list.map(c => `<tr><td><b>${esc(c.full_name)}</b><div class="small muted">${esc(c.email)}</div></td>
      <td class="small mono">${esc(c.customer_id.slice(0, 8))}</td><td>${when(c.created_at)}</td>
      <td><select data-action-change="kyc" data-id="${esc(c.customer_id)}">
        ${['PENDING', 'VERIFIED', 'REJECTED'].map(k => `<option ${k === c.kyc_status ? 'selected' : ''}>${k}</option>`).join('')}</select></td></tr>`).join('');
    return `<div class="card"><h2>Customers and KYC</h2><div class="table-wrap"><table>
      <thead><tr><th>Customer</th><th>ID</th><th>Created</th><th>KYC status</th></tr></thead>
      <tbody>${rows || '<tr><td colspan="4" class="empty">No customers yet</td></tr>'}</tbody></table></div></div>`;
  },
  async health() {
    const h = await api('GET', '/health');
    const rows = Object.entries(h.services).map(([k, v]) => `<tr><td><b>${esc(k)}</b></td>
      <td><span class="badge ${v.status === 'UP' ? 'ok' : 'bad'}">${esc(v.status)}</span></td>
      <td class="small">${esc(Object.entries(v.checks || {}).map(([a, b]) => a + ': ' + b).join(' · '))}</td></tr>`).join('');
    return `<div class="card"><div class="card-head"><h2>Microservices</h2><span class="badge ${h.status === 'UP' ? 'ok' : 'warn'}">gateway ${esc(h.status)}</span></div>
      <table><thead><tr><th>Service</th><th>Status</th><th>Checks</th></tr></thead><tbody>${rows}</tbody></table></div>`;
  },
};

const VIEWS = {
  dashboard: viewDashboard, payments: viewPayments, statement: viewStatement,
  notifications: viewNotifications, assistant: viewAssistant, admin: viewAdmin,
};

// ------------------------------------------------------------------ events
document.addEventListener('click', async e => {
  const el = e.target.closest('[data-action]');
  if (!el) return;
  const a = el.dataset.action;
  try {
    if (a === 'auth-tab') { state.authTab = el.dataset.tab; renderAuth(); }
    else if (a === 'logout') logout();
    else if (a === 'pay-tab') { state.payTab = el.dataset.tab; viewPayments(); }
    else if (a === 'admin-tab') { state.adminTab = el.dataset.tab; viewAdmin(); }
    else if (a === 'new-request-id') { state.pendingRequestId = newRequestId(); document.querySelector('[name="request_id"]').value = state.pendingRequestId; }
    else if (a === 'goto-statement') { sessionStorage.setItem('bw_stmt_acct', el.dataset.account); location.hash = '#/statement'; }
    else if (a === 'suggest') {
      const q = el.dataset.q;
      if (/explain my last/i.test(q)) ask('/ai/explain-transactions', { count: 3 }, q);
      else ask('/ai/chat', { question: q }, q);
    }
    else if (a === 'explain') ask('/ai/explain-transactions', { count: 3 }, 'Explain my last 3 transactions');
    else if (a === 'clear-chat') { state.chat = []; viewAssistant(); }
    else if (a === 'delete-doc') {
      if (!confirm(`Delete ${el.dataset.name} from Blob Storage?`)) return;
      await api('DELETE', '/documents/' + encodeURIComponent(el.dataset.name));
      toast('Document deleted. Run ingestion to remove its chunks.', 'ok');
      viewAdmin();
    }
  } catch (err) { toast(err.message, 'error'); }
});

document.addEventListener('change', async e => {
  const el = e.target.closest('[data-action-change="kyc"]');
  if (!el) return;
  try {
    await api('PATCH', `/customers/${encodeURIComponent(el.dataset.id)}/kyc`, { kyc_status: el.value });
    toast('KYC status updated', 'ok');
  } catch (err) { toast(err.message, 'error'); }
});

document.addEventListener('submit', async e => {
  const form = e.target.closest('form[data-form]');
  if (!form) return;
  e.preventDefault();
  const kind = form.dataset.form;
  const btn = form.querySelector('button[type="submit"]');
  if (btn) btn.disabled = true;
  const f = formData(form);
  try {
    if (kind === 'login') {
      const r = await api('POST', '/auth/login', { username: f.username, password: f.password });
      setSession(r.access_token, { username: f.username, role: r.role, user_id: r.user_id });
      location.hash = r.role === 'ADMIN' ? '#/admin' : '#/dashboard';
      render();
    } else if (kind === 'register') {
      await api('POST', '/auth/register', f);
      const r = await api('POST', '/auth/login', { username: f.username, password: f.password });
      setSession(r.access_token, { username: f.username, role: r.role, user_id: r.user_id });
      toast('Account created. Welcome!', 'ok');
      location.hash = '#/dashboard';
      render();
    } else if (kind === 'profile') {
      const body = { full_name: f.full_name, email: f.email, phone: f.phone, address: f.address || null, date_of_birth: f.date_of_birth || null };
      await api('POST', '/customers', body);
      toast('Profile saved', 'ok');
      viewDashboard();
    } else if (kind === 'open-account') {
      const acct = await api('POST', '/accounts', { account_type: f.account_type });
      toast(`Account ${acct.account_number} opened`, 'ok');
      viewDashboard();
    } else if (kind === 'deposit' || kind === 'withdraw') {
      const r = await api('POST', '/transactions/' + kind, { account_number: f.account_number, amount: f.amount, description: f.description || null });
      await viewPayments();
      payResult(`${kind === 'deposit' ? 'Deposited' : 'Withdrew'} ${inr(r.amount)}. New balance: <b>${inr(r.balance_after)}</b>`);
    } else if (kind === 'transfer') {
      const r = await api('POST', '/transactions/transfer', {
        request_id: f.request_id, source_account: f.source_account, destination_account: f.destination_account.trim().toUpperCase(),
        amount: f.amount, description: f.description || null });
      const replay = r.idempotent_replay;
      if (!replay) state.pendingRequestId = newRequestId();
      await viewPayments();
      payResult(replay
        ? `Duplicate request detected (same request ID). The original transfer was returned and <b>you were not charged twice</b>. Balance: ${inr(r.balance_after)}`
        : `Sent ${inr(r.amount)} to ${esc(r.destination_account)}. New balance: <b>${inr(r.balance_after)}</b><div class="small">Transaction ${esc(r.transaction_id)}</div>`);
    } else if (kind === 'statement') {
      await loadStatement(f.account, f.from, f.to);
    } else if (kind === 'chat') {
      const q = (f.question || '').trim();
      if (!q) return;
      form.reset();
      await ask('/ai/chat', { question: q }, q);
    } else if (kind === 'upload') {
      const fd = new FormData(form);
      const r = await api('POST', '/documents', fd, true);
      toast(`Uploaded ${r.name} to Blob Storage`, 'ok');
      viewAdmin();
    } else if (kind === 'ingest') {
      const out = document.getElementById('ingest-result');
      out.innerHTML = '<div class="notice">Ingestion running: reading blobs, chunking, embedding...</div>';
      const r = await api('POST', '/ai/ingest', { force: !!f.force });
      const rows = r.results.map(x => `<tr><td>${esc(x.document)}</td><td><span class="badge ${x.status === 'failed' ? 'bad' : x.status === 'unchanged' ? '' : 'ok'}">${esc(x.status)}</span></td>
        <td class="right">${x.chunks ?? '-'}</td></tr>`).join('');
      out.innerHTML = `<div class="result">Done in ${r.duration_s}s · ${r.total_chunks_in_collection} chunks in collection · ${r.embedding_tokens} embedding tokens</div>
        <table class="section-gap"><thead><tr><th>Document</th><th>Status</th><th class="right">Chunks</th></tr></thead><tbody>${rows}</tbody></table>`;
      toast('Ingestion complete', 'ok');
    }
  } catch (err) {
    if (kind === 'deposit' || kind === 'withdraw' || kind === 'transfer') payResult(esc(err.message), true);
    else if (kind === 'ingest') document.getElementById('ingest-result').innerHTML = `<div class="result error">${esc(err.message)}</div>`;
    else toast(err.message, 'error');
  } finally {
    if (btn && document.body.contains(btn)) btn.disabled = false;
  }
});

window.addEventListener('hashchange', render);
render();
