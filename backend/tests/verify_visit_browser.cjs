const { spawn } = require('node:child_process');
const { mkdirSync, writeFileSync, openSync, mkdtempSync } = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const assert = require('node:assert/strict');
const net = require('node:net');

const root = process.cwd();
const logDir = mkdtempSync(path.join(os.tmpdir(), 'medikiosk-visit-'));
const output = process.env.MEDIKIOSK_BROWSER_REPORTS_DIR || path.join(root, 'reports', 'visit-review');
mkdirSync(output, { recursive: true });
const children = [];
function start(name, cmd, args, cwd, environment = {}) {
  const log = openSync(path.join(logDir, name + '.log'), 'w');
  const child = spawn(cmd, args, {
    cwd, stdio: ['ignore', log, log], windowsHide: true,
    env: { ...process.env, ...environment },
  });
  child.on('error', error => console.error(name, error));
  children.push(child);
}
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
async function freePorts(count) {
  const reservations = [];
  try {
    for (let index = 0; index < count; index++) {
      const server = net.createServer();
      reservations.push(server);
      await new Promise((resolve, reject) => {
        server.once('error', reject);
        server.listen(0, '127.0.0.1', resolve);
      });
    }
    return reservations.map(server => server.address().port);
  } finally {
    reservations.forEach(server => server.close());
  }
}
async function waitFor(check, name, max = 14000) {
  const end = Date.now() + max;
  while (Date.now() < end) {
    try { const value = await check(); if (value) return value; } catch {}
    await sleep(120);
  }
  throw new Error('Timed out: ' + name);
}
(async () => {
  const backend = path.join(root, 'backend');
  const frontend = path.join(root, 'frontend');
  const [apiPort, frontendPort, debuggerPort] = await freePorts(3);
  const apiOrigin = `http://127.0.0.1:${apiPort}`;
  const frontendOrigin = `http://127.0.0.1:${frontendPort}`;
  start('backend', path.join(backend, 'venv', 'Scripts', 'python.exe'), ['-X', 'utf8', '-u', 'tests/visit_fixtures.py'],
    backend, { PYTHONPATH: backend, MEDIKIOSK_KIOSK_DB_PATH: path.join(logDir, 'fixture.sqlite'),
      MEDIKIOSK_TEST_API_PORT: String(apiPort) });
  const viteConfig = { server: { host: '127.0.0.1', port: frontendPort, strictPort: true,
    proxy: { '/api': { target: apiOrigin, changeOrigin: true } } } };
  start('frontend', process.execPath, ['--input-type=module', '-e',
    `import { createServer } from 'vite'; await (await createServer(${JSON.stringify(viteConfig)})).listen();`], frontend);
  start('browser', 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe', [
    '--headless=new', `--remote-debugging-port=${debuggerPort}`, '--no-first-run', '--disable-background-networking',
    '--disable-gpu', '--disable-sync', '--user-data-dir=' + path.join(logDir, 'edge-profile'), 'about:blank',
  ], root);
  await Promise.all([
    waitFor(async () => (await fetch(apiOrigin + '/openapi.json')).ok, 'backend', 25000),
    waitFor(async () => (await fetch(frontendOrigin)).ok, 'frontend', 25000),
  ]);
  const testTab = await waitFor(async () => {
    const tabs = await (await fetch(`http://127.0.0.1:${debuggerPort}/json/list`)).json();
    return tabs.find(tab => tab.type === 'page' && tab.url === 'about:blank');
  }, 'browser test tab');
  const ws = new WebSocket(testTab.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });
  const pending = new Map();
  let requestId = 0;
  ws.onmessage = message => {
    const event = JSON.parse(message.data);
    const callback = pending.get(event.id);
    if (!callback) return;
    pending.delete(event.id);
    if (event.error) callback.reject(new Error(event.error.message));
    else callback.resolve(event.result);
  };
  const call = (method, params = {}) => new Promise((resolve, reject) => {
    const id = ++requestId;
    const timer = setTimeout(() => {
      pending.delete(id);
      reject(new Error('Browser command timed out: ' + method));
    }, 15000);
    pending.set(id, {
      resolve: value => { clearTimeout(timer); resolve(value); },
      reject: error => { clearTimeout(timer); reject(error); },
    });
    ws.send(JSON.stringify({ id, method, params }));
  });
  async function evaluate(expression) {
    const result = await call('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
    if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
    return result.result.value;
  }
  const js = JSON.stringify;
  const text = () => evaluate('document.body.innerText');
  const waitText = (needle, label = needle) => waitFor(async () => (await text())?.includes(needle), label);
  const waitPath = value => waitFor(() => evaluate(`location.pathname.startsWith(${js(value)})`), value);
  const click = selector => evaluate(`(()=>{const node=document.querySelector(${js(selector)}); if(!node)throw Error(${js(selector)}); node.click()})()`);
  const clickText = (selector, value) => evaluate(`(()=>{const node=[...document.querySelectorAll(${js(selector)})].find(n=>n.textContent.includes(${js(value)})); if(!node)throw Error(${js(value)}); node.click()})()`);
  const field = (selector, value) => evaluate(`(()=>{const node=document.querySelector(${js(selector)}); Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(node,${js(value)}); node.dispatchEvent(new Event('input',{bubbles:true}));})()`);
  const goto = target => call('Page.navigate', { url: frontendOrigin + target });
  const ready = () => waitFor(() => evaluate('document.querySelector(".figma-chatbot-input-field")?.disabled === false'), 'interview ready');
  async function screenshot(name) {
    const { cssContentSize } = await call('Page.getLayoutMetrics');
    const data = await call('Page.captureScreenshot', {
      format: 'png', captureBeyondViewport: true,
      clip: { x: 0, y: 0, width: cssContentSize.width, height: cssContentSize.height, scale: 1 },
    });
    writeFileSync(path.join(output, name), Buffer.from(data.data, 'base64'));
  }
  async function login(number) {
    await goto('/');
    await waitText('Sign in');
    await field('input[type=tel]', `999000000${number}`);
    await field('input[type=password]', 'Synthetic!1');
    await click('.patient-auth-submit');
    await waitPath('/profile');
    await click('[aria-label="Start Consultation"]');
    await waitPath('/consultation');
    await ready();
  }
  async function send(value) {
    await ready();
    await field('.figma-chatbot-input-field', value);
    await click('.figma-chatbot-send-btn');
  }
  const roster = { a: {}, b: {} };
  const opening = 'My stomach has been hurting since yesterday.';
  const complexOpening = 'My stomach pain has come back, and I want to know if it is the same problem.';
  const complexExchanges = [
    ['How does this pain compare with the upper abdominal burning you had in September?',
      "It started yesterday. It is lower down now, feels like a dull ache, and has been constant. I feel nauseated, but I haven't vomited."],
    ['What have you tried for this pain so far?',
      "A heating pad helped a little. The September famotidine helped then. I finished the 14-day course and haven't taken it since."],
    ['Were you able to get the abdominal ultrasound ordered at your October visit?',
      "Yes. I also had blood drawn the same day, but I don't know either result."],
    ['How strong is the pain right now, from 0 to 10?', 'Six out of ten.'],
    ["Is there anything else about this visit that you'd like us to record?", "No, that's all."],
  ];
  const comparison = "In October you described burning after meals. How does today's pain compare with that episode?";
  const ultrasound = 'Your last visit note mentions an ultrasound. Were you able to have it done?';
  await call('Page.enable');
  await call('Emulation.setDeviceMetricsOverride', { width: 1280, height: 950, deviceScaleFactor: 1, mobile: false });
  try {
    await login(1);
    await click('.figma-chatbot-lang-btn');
    await clickText('.figma-chatbot-lang-item', 'English');
    await send(opening);
    await waitText(comparison);
    await ready();
    const restoreIntercept = await call('Page.addScriptToEvaluateOnNewDocument', {
      source: `(() => {
        const original = fetch.bind(window);
        let attempts = 0;
        window.fetch = async (url, options) => {
          if (url !== '/api/v1/kiosk/session') return original(url, options);
          await new Promise(resolve => setTimeout(resolve, 0));
          if (options?.signal?.aborted) throw new DOMException('Aborted', 'AbortError');
          attempts++;
          if (attempts === 1) return new Response('{}', { status: 503 });
          if (attempts === 3) throw new TypeError('Synthetic network failure');
          return original(url, options);
        };
      })()`,
    });
    await call('Page.reload', { ignoreCache: true });
    await waitText('Your patient session could not be restored.');
    assert.equal(await evaluate('location.pathname'), '/consultation');
    await clickText('main button', 'Try again');
    await waitText('Your interview could not be restored.');
    assert.equal(await evaluate('document.querySelector(".figma-chatbot-input-field").disabled'), true);
    await clickText('[role=alert] button', 'Try again');
    await waitText(comparison);
    await waitText('About the same');
    await ready();
    await call('Page.removeScriptToEvaluateOnNewDocument', { identifier: restoreIntercept.identifier });
    roster.a.opening = opening;
    roster.a.question = comparison;
    roster.a.reply = "Last time it burned after meals. This time it's lower down and constant.";
    await send(roster.a.reply);
    roster.a.followup = 'How strong is the pain right now, from 0 to 10?';
    await waitText(roster.a.followup);
    await send("No, that's all");
    await waitText('Your visit summary could not be saved.');
    assert.equal(await evaluate('location.pathname'), '/consultation');
    await screenshot('failed-save.png');
    await clickText('button', 'Try saving again');
    await waitText('Saved in your medical records');
    const reviewPath = await evaluate('location.pathname');
    assert.ok(reviewPath.startsWith('/consultation/review/'));
    await waitText('Symptom details (SOCRATES)');
    assert.equal(await evaluate('document.querySelectorAll(".visit-review-symptoms dt").length'), 8);
    assert.equal(await evaluate('document.querySelectorAll(".visit-review-unestablished").length'), 5);
    await waitText('View original record');
    await screenshot('review.png');
    roster.a.review = await evaluate('document.querySelector("main").innerText');
    await call('Page.reload', { ignoreCache: true });
    await waitText('Saved in your medical records');
    assert.equal(await evaluate('location.pathname'), reviewPath);
    await waitText('Symptom details (SOCRATES)');
    await clickText('a', 'View original record');
    await waitText('The document file is unavailable.');
    await click('[aria-label="Close"]');
    await clickText('button.history-entry', 'Consultation summary');
    await waitText('Saved in your medical records');
    assert.equal(await evaluate('location.pathname'), reviewPath);
    const reviewId = reviewPath.split('/').at(-1);

    await goto('/upload-document');
    await waitFor(() => evaluate('!!document.querySelector(".figma-screen-upload input[type=file]")'), 'upload page');
    await evaluate(`(() => {
      const original = fetch.bind(window);
      const scanAttempts = window.scanAttempts = [];
      window.fetch = async (url, options) => {
        if (url !== '/api/v1/ocr/process-document') return original(url, options);
        const file = options.body.get('file');
        scanAttempts.push([file.name, await file.text()]);
        if (scanAttempts.length === 1) return new Response('{}', { status: 503 });
        if (scanAttempts.length === 2) throw new TypeError('Synthetic connection failure');
        if (scanAttempts.length === 3) return Response.json({ status: 'failed' });
        return Response.json({
          status: 'completed', quality_score: 90,
          extracted_data: { document_type: 'lab_report', clinic_or_hospital: 'Synthetic clinic' },
        });
      };
      const input = document.querySelector('.figma-screen-upload input[type=file]');
      const selection = new DataTransfer();
      selection.items.add(new File(['synthetic report'], 'report.webp', { type: 'image/webp' }));
      input.files = selection.files;
      input.dispatchEvent(new Event('change', { bubbles: true }));
    })()`);
    await waitText('The document scan could not be saved.');
    assert.ok(!(await text()).includes('SCAN COMPLETE'));
    await clickText('[role=alert] button', 'Try again');
    await waitText('The document scan could not be completed.');
    assert.ok(!(await text()).includes('SCAN COMPLETE'));
    await clickText('[role=alert] button', 'Try again');
    await waitFor(() => evaluate('window.scanAttempts.length === 3 && !document.querySelector(".figma-scan-hud-overlay")'),
      'scan service reported failure');
    await waitText('The document scan could not be completed.');
    assert.ok(!(await text()).includes('SCAN COMPLETE'));
    await clickText('[role=alert] button', 'Try again');
    await waitText('SCAN COMPLETE');
    assert.deepEqual(await evaluate('window.scanAttempts'), Array(4).fill(['report.webp', 'synthetic report']));

    await evaluate('fetch("/api/v1/kiosk/session/logout",{method:"POST"})');

    await login(2);
    await click('.figma-chatbot-lang-btn');
    await clickText('.figma-chatbot-lang-item', 'English');
    await send(opening);
    await waitText(ultrasound);
    await ready();
    roster.b = { opening, question: ultrasound, reply: "I had the ultrasound done; I don't know the result." };
    await send(roster.b.reply);
    await waitText('Where in your belly does it hurt?');
    roster.b.followup = 'Where in your belly does it hurt?';
    await click('.figma-chatbot-lang-btn');
    await clickText('.figma-chatbot-lang-item', 'Hindi');
    await send("No, that's all");
    await waitText('आपके मेडिकल रिकॉर्ड में सहेजा गया');
    await waitText('आपने हमें क्या बताया');
    await waitText('जानकारी नहीं मिली');
    await call('Page.reload', { ignoreCache: true });
    await waitText('आपके मेडिकल रिकॉर्ड में सहेजा गया');
    assert.equal(await evaluate(`fetch(${js('/api/v1/patient/history/visits/' + reviewId)}).then(r=>r.status)`), 404);
    assert.equal(await evaluate('fetch("/api/v1/patient/history/documents/11111111-1111-4111-8111-111111111111").then(r=>r.status)'), 404);
    writeFileSync(path.join(output, 'patient-a-summary.txt'), roster.a.review + '\n', 'utf8');
    writeFileSync(path.join(output, 'observed-journey.json'), JSON.stringify(roster, null, 2), 'utf8');
    await evaluate('fetch("/api/v1/kiosk/session/logout",{method:"POST"})');
    await login(4);
    await click('.figma-chatbot-lang-btn');
    await clickText('.figma-chatbot-lang-item', 'English');
    const greeting = 'Tell us what brought you in today.';
    await waitText(greeting);
    await send(complexOpening);
    for (const [question, answer] of complexExchanges) {
      await waitText(question);
      await send(answer);
    }
    await waitText('Saved in your medical records');
    await waitText('ALT: 34 U/L.');
    await waitText('Abdominal ultrasound report: gallbladder wall measures 2 mm.');
    await waitText('Famotidine 20 mg nightly listed as active.');
    const complexReview = await evaluate('document.querySelector("main").innerText');
    assert.ok(!complexReview.includes('ankle'));
    assert.equal(await evaluate('document.querySelectorAll(".visit-review-source").length'), 6);
    await screenshot('complex-follow-up.png');
    writeFileSync(path.join(output, 'complex-follow-up-summary.txt'), complexReview + '\n', 'utf8');
    const transcript = [
      'MediKiosk: ' + greeting, 'Patient: ' + complexOpening,
      ...complexExchanges.flatMap(([question, answer]) => ['MediKiosk: ' + question, 'Patient: ' + answer]),
    ];
    writeFileSync(path.join(output, 'complex-follow-up-transcript.txt'), transcript.join('\n') + '\n', 'utf8');
    console.log('Passed browser journey, scan and restore retries, summary retry, refresh, timeline, Hindi, isolation, and complex follow-up.');
  } catch (error) {
    console.error(await text().catch(() => 'No browser text'));
    await screenshot('browser-diagnostic.png').catch(() => {});
    throw error;
  } finally {
    ws.close();
  }
})().catch(error => {
  console.error(error);
  console.error('Local test logs:', logDir);
  process.exitCode = 1;
}).finally(() => children.forEach(child => child.kill()));
