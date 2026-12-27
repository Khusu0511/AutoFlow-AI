// Puppeteer browser service. The Python agent calls these endpoints over HTTP.
// One browser, one page per run: login state persists across tool calls.
//
// Env: PORT (4000), PUPPETEER_EXECUTABLE_PATH (use a system Chrome), PUPPETEER_HEADLESS (true|shell),
//      BROWSER_ARGS (comma-separated extra Chrome flags, e.g. --no-sandbox inside containers)
const express = require('express');
const fs = require('fs');
const path = require('path');
const puppeteer = require('puppeteer');

// Runs inside the page. Gives every visible interactive element a numeric id so the model never
// writes selectors. Ids are reassigned on every snapshot.
const SNAPSHOT = () => {
  document.querySelectorAll('[data-aid]').forEach(e => e.removeAttribute('data-aid'));
  const sel = 'a,button,input,select,textarea,[role=button]';
  let i = 0;
  const els = [];
  document.querySelectorAll(sel).forEach(el => {
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height || el.type === 'hidden') return;
    el.setAttribute('data-aid', String(++i));
    const tag = el.tagName.toLowerCase();
    const isField = ['input', 'select', 'textarea'].includes(tag) && !['submit', 'button'].includes(el.type);
    const lab = el.labels && el.labels[0] ? el.labels[0].innerText : '';
    els.push({
      id: i, tag, type: el.type || '',
      label: isField
        ? (lab || el.getAttribute('aria-label') || el.placeholder || el.name || '').trim().slice(0, 60)
        : (el.innerText || el.value || el.getAttribute('aria-label') || '').trim().slice(0, 80),
      value: isField && el.type !== 'password' ? String(el.value || '').slice(0, 60) : '',
      options: tag === 'select' ? [...el.options].map(o => o.text.trim()).slice(0, 12) : undefined,
      href: el.getAttribute('href') || '',
      form: el.type === 'submit' && el.form ? new URL(el.form.action).pathname : undefined,
      fields: el.type === 'submit' && el.form && location.pathname === '/new'
        ? Object.fromEntries(new FormData(el.form)) : undefined,
      disabled: !!el.disabled
    });
  });
  return { title: document.title, url: location.href,
           text: document.body.innerText.slice(0, 2500), elements: els };
};

let browser, context, page, runDir = '.', shotN = 0, approved = null;
const vendor = new URL(process.env.VENDOR_URL || 'http://localhost:8001').origin;
const finance = new URL(process.env.FINANCEDESK_URL || 'http://localhost:8002').origin;

// Validate each request, including redirect targets and the actual form body.
function intercept(request) {
  const u = new URL(request.url());
  if (request.method() === 'GET') {
    if ((u.origin === vendor && /^\/(?:login|vendors(?:\/\d+\/(?:invoices|quotes))?)?$/.test(u.pathname)) ||
        (u.origin === finance && /^\/(?:login|new|payables)?$/.test(u.pathname))) {
      return request.continue();
    }
  } else if (request.method() === 'POST' && approved && u.href === finance + '/new') {
    const expected = approved;
    approved = null;
    const entries = [...new URLSearchParams(request.postData())];
    if (entries.length === 4 && new Set(entries.map(([k]) => k)).size === 4 &&
        entries.every(([k, v]) => Object.hasOwn(expected.fields, k) && expected.fields[k] === v)) {
      return request.continue({ headers: { ...request.headers(), 'x-operation-id': expected.action_id } });
    }
  }
  return request.abort('blockedbyclient');
}
const sleep = ms => new Promise(r => setTimeout(r, ms));
const byId = id => `[data-aid='${Number(id)}']`;

async function snapshot() {
  for (let attempt = 0; attempt < 3; attempt++) {
    try {
      await sleep(300);
      await page.waitForNetworkIdle({ idleTime: 300, timeout: 8000 }).catch(() => {});
      const snap = await page.evaluate(SNAPSHOT);
      shotN += 1;
      snap.screenshot = path.join(runDir, `shot_${String(shotN).padStart(3, '0')}.png`);
      await page.screenshot({ path: snap.screenshot });
      return snap;
    } catch (e) {
      if (attempt === 2) throw e;   // a navigation may have destroyed the page context: retry
    }
  }
}

async function launch() {
  const headless = process.env.PUPPETEER_HEADLESS === 'shell' ? 'shell' : true;
  const args = (process.env.BROWSER_ARGS || '').split(',').map(s => s.trim()).filter(Boolean);
  return puppeteer.launch({ headless, args });
}

const app = express();
app.use(express.json());

const route = (name, fn) => app.post('/' + name, async (req, res) => {
  try {
    res.json(await fn(req.body || {}));
  } catch (e) {
    const cls = e.name !== 'TimeoutError' ? 'unknown'
      : /selector/i.test(e.message) ? 'element_not_found' : 'timeout';
    res.status(422).json({ error_class: cls, error: String(e.message).slice(0, 300) });
  }
});

route('start', async ({ run_dir, vendor: vp, finance: fd }) => {
  if (vendor !== vp || finance !== fd) throw new Error('Service origins disagree with worker configuration');
  runDir = run_dir || '.';
  fs.mkdirSync(runDir, { recursive: true });
  browser = browser || await launch();
  if (context) await context.close();
  context = await browser.createBrowserContext();
  page = await context.newPage();
  approved = null;
  await page.setRequestInterception(true);
  page.on('request', intercept);
  await page.setViewport({ width: 1280, height: 900 });
  page.setDefaultTimeout(8000);
  page.on('dialog', d => d.dismiss().catch(() => {}));
  shotN = 0;
  return { ok: true };
});

route('session', async ({ system, token }) => {
  const isVendor = system === 'vendor_portal';
  if ((!isVendor && system !== 'financedesk') || !/^[a-f0-9]{32}$/.test(token)) throw new Error('Invalid session');
  await context.setCookie({ name: isVendor ? 'vp_session' : 'fd_session', value: token,
    url: isVendor ? vendor : finance, httpOnly: true, path: '/' });
  return { ok: true };
});

route('goto', async ({ url }) => {
  await page.goto(url, { waitUntil: 'domcontentloaded' });
  return snapshot();
});

route('read', () => snapshot());

route('click', async ({ id, fields, action_id }) => {
  const h = await page.waitForSelector(byId(id), { visible: true });
  if (fields && /^[a-f0-9]{32}$/.test(action_id)) approved = { fields, action_id };
  try {
    await h.click();
    return await snapshot();
  } finally {
    approved = null;
  }
});

route('type', async ({ id, text }) => {
  const h = await page.waitForSelector(byId(id), { visible: true });
  if (await h.evaluate(el => el.type === 'password')) throw new Error('Use scoped login');
  await h.click({ clickCount: 3 });   // select existing text so typing replaces it
  await h.type(String(text));
  return snapshot();
});

route('select', async ({ id, value }) => {
  await page.waitForSelector(byId(id), { visible: true });
  await page.evaluate((q, v) => {
    const s = document.querySelector(q);
    const o = [...s.options].find(o => o.text.trim() === v || o.value === v);
    if (!o) throw new Error('option not found: ' + v);
    s.value = o.value;
    s.dispatchEvent(new Event('change', { bubbles: true }));
  }, byId(id), value);
  return snapshot();
});

route('download', async ({ id }) => {
  const h = await page.waitForSelector(byId(id), { visible: true });
  const href = await h.evaluate(a => a.href);
  const url = new URL(href);
  const match = url.pathname.match(/^\/invoices\/(\d+)\.pdf$/);
  if (url.origin !== vendor || !match || url.search || url.username || url.password) {
    throw new Error('Only portal invoice downloads are permitted');
  }
  const session = (await context.cookies()).find(c => c.name === 'vp_session');
  if (!session) throw new Error('Sign in first');
  const r = await fetch(href, { redirect: 'error', headers: { cookie: 'vp_session=' + session.value } });
  if (!r.ok || !r.headers.get('content-type')?.startsWith('application/pdf')) throw new Error('Invalid PDF response');
  const file = path.join(runDir, path.basename(url.pathname));
  fs.writeFileSync(file, Buffer.from(await r.arrayBuffer()));
  return { path: file, document_id: Number(match[1]) };
});

route('close', async () => {
  if (context) await context.close();
  context = approved = null;
  page = null;
  return { ok: true };
});

app.get('/health', (req, res) => res.json({ ok: true }));

const server = app.listen(process.env.PORT || 4000, '127.0.0.1', () =>
  console.log(`browser service on :${server.address().port}`));
process.on('SIGINT', async () => { if (browser) await browser.close(); process.exit(0); });
process.on('SIGTERM', async () => { if (browser) await browser.close(); process.exit(0); });
