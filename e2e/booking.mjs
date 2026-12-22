import { spawn } from 'node:child_process'
import { existsSync, mkdtempSync, readdirSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

const BASE_URL = process.env.E2E_BASE_URL || 'http://127.0.0.1:5174'
const DEBUG_PORT = Number(process.env.E2E_CDP_PORT || 9222)
const TEST_EMAIL = `e2e-${Date.now()}@seatflow.test`
const TEST_NAME = 'E2E Tester'
const TEST_PASSWORD = 'e2e-strong-password-987!'

function findChrome() {
  const candidates = []
  if (process.env.CHROME_PATH) candidates.push(process.env.CHROME_PATH)

  const localAppData = process.env.LOCALAPPDATA
  if (localAppData) {
    const pwDir = join(localAppData, 'ms-playwright')
    if (existsSync(pwDir)) {
      for (const entry of readdirSync(pwDir).sort().reverse()) {
        if (entry.startsWith('chromium-')) {
          candidates.push(join(pwDir, entry, 'chrome-win64', 'chrome.exe'))
        }
      }
    }
  }

  candidates.push(
    'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
    'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe',
    '/usr/bin/google-chrome',
    '/usr/bin/chromium',
    '/usr/bin/chromium-browser',
  )

  const found = candidates.find(path => path && existsSync(path))
  if (!found) {
    throw new Error(`No Chrome/Chromium binary found. Tried:\n${candidates.join('\n')}`)
  }
  return found
}

async function waitForJson(url, timeoutMs = 15000) {
  const start = Date.now()
  while (Date.now() - start < timeoutMs) {
    try {
      const resp = await fetch(url)
      if (resp.ok) return await resp.json()
    } catch {
      // retry until ready
    }
    await new Promise(r => setTimeout(r, 150))
  }
  throw new Error(`Timed out waiting for ${url}`)
}

class CDPClient {
  constructor(wsUrl) {
    this.ws = new WebSocket(wsUrl)
    this.nextId = 1
    this.pending = new Map()
  }

  async connect() {
    await new Promise((resolve, reject) => {
      this.ws.addEventListener('open', resolve, { once: true })
      this.ws.addEventListener('error', reject, { once: true })
    })
    this.ws.addEventListener('message', event => {
      const msg = JSON.parse(String(event.data))
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id)
        this.pending.delete(msg.id)
        if (msg.error) reject(new Error(msg.error.message))
        else resolve(msg.result)
      }
    })
  }

  send(method, params = {}) {
    const id = this.nextId++
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject })
      this.ws.send(JSON.stringify({ id, method, params }))
    })
  }

  async eval(expression) {
    const result = await this.send('Runtime.evaluate', {
      expression,
      returnByValue: true,
      awaitPromise: true,
    })
    if (result.exceptionDetails) {
      throw new Error(`Page eval failed: ${result.exceptionDetails.text}`)
    }
    return result.result?.value
  }

  async waitFor(expression, label, timeoutMs = 15000) {
    const start = Date.now()
    while (Date.now() - start < timeoutMs) {
      const value = await this.eval(expression)
      if (value) return value
      await new Promise(r => setTimeout(r, 150))
    }
    const bodyText = await this.eval('document.body.innerText').catch(() => '<unavailable>')
    throw new Error(`Timed out waiting for ${label}. Page text:\n${bodyText}`)
  }

  close() {
    this.ws.close()
  }
}

async function run() {
  const chromePath = findChrome()
  const userDataDir = mkdtempSync(join(tmpdir(), 'seatflow-e2e-'))
  const chrome = spawn(
    chromePath,
    [
      '--headless=new',
      '--no-sandbox',
      '--no-first-run',
      '--no-default-browser-check',
      '--disable-gpu',
      '--disable-dev-shm-usage',
      '--remote-debugging-address=127.0.0.1',
      `--remote-debugging-port=${DEBUG_PORT}`,
      `--user-data-dir=${userDataDir}`,
      'about:blank',
    ],
    { stdio: ['ignore', 'ignore', 'pipe'] },
  )
  let chromeStderr = ''
  chrome.stderr?.on('data', chunk => {
    chromeStderr += String(chunk)
  })
  chrome.on('exit', code => {
    if (code !== null && code !== 0 && !chromeStderr.includes('exit')) {
      chromeStderr += `\n[chrome exited with code ${code}]`
    }
  })

  let cdp
  try {
    const targets = await waitForJson(`http://127.0.0.1:${DEBUG_PORT}/json/list`).catch(err => {
      throw new Error(`${err.message}\nChrome binary: ${chromePath}\nChrome stderr:\n${chromeStderr.slice(-1000)}`)
    })
    const pageTarget = targets.find(t => t.type === 'page') || targets[0]
    if (!pageTarget?.webSocketDebuggerUrl) {
      throw new Error('Could not find Chrome page debugging target')
    }

    cdp = new CDPClient(pageTarget.webSocketDebuggerUrl)
    await cdp.connect()
    await cdp.send('Page.enable')
    await cdp.send('Runtime.enable')

    const clickButtonByText = text =>
      `(() => {
        const btn = Array.from(document.querySelectorAll('button')).find(b => !b.disabled && b.textContent?.includes(${JSON.stringify(text)}));
        if (!btn) return false;
        btn.click();
        return true;
      })()`

    const setReactInput = (labelText, value) =>
      `(() => {
        const label = Array.from(document.querySelectorAll('label')).find(l => l.textContent?.includes(${JSON.stringify(labelText)}));
        const input = label?.querySelector('input');
        if (!input) return false;
        const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
        setter.call(input, ${JSON.stringify(value)});
        input.dispatchEvent(new Event('input', { bubbles: true }));
        input.dispatchEvent(new Event('change', { bubbles: true }));
        return true;
      })()`

    // 1. Discover events
    await cdp.send('Page.navigate', { url: BASE_URL })
    await cdp.waitFor(`document.body.innerText.includes('Jazz Under the Stars')`, 'event discovery list')

    // 2. Open event seat map and pick seat A1
    await cdp.waitFor(clickButtonByText('Find your seats'), 'Find your seats button')
    await cdp.waitFor(
      `(() => {
        const seat = document.querySelector('button[aria-label="A1, available"]');
        if (!seat) return false;
        seat.click();
        return true;
      })()`,
      'seat A1 button',
    )

    // 3. Click Hold -> prompted to sign in -> register new account
    await cdp.waitFor(clickButtonByText('Hold 1 seat'), 'Hold 1 seat button (auth gate)')
    await cdp.waitFor(`document.body.innerText.includes('Welcome back.')`, 'Sign in modal')
    await cdp.waitFor(clickButtonByText('Create an account'), 'switch to register')
    await cdp.waitFor(`document.body.innerText.includes('Make it a night.')`, 'Register modal')
    await cdp.waitFor(setReactInput('Your name', TEST_NAME), 'name input')
    await cdp.waitFor(setReactInput('Email address', TEST_EMAIL), 'email input')
    await cdp.waitFor(setReactInput('Password', TEST_PASSWORD), 'password input')
    await cdp.waitFor(
      `(() => {
        const btn = document.querySelector('.auth-modal form button');
        if (!btn || btn.disabled) return false;
        btn.click();
        return true;
      })()`,
      'Create account submit',
    )
    await cdp.waitFor(`document.body.innerText.includes(${JSON.stringify(TEST_NAME)})`, 'signed-in user name')

    // 4. Place hold on A1 and verify countdown timer starts
    await cdp.waitFor(clickButtonByText('Hold 1 seat'), 'Hold 1 seat button (authenticated)')
    const timerText = await cdp.waitFor(
      `document.querySelector('[data-testid="countdown-timer"]')?.textContent?.trim()`,
      'countdown timer',
    )
    if (!/^\d{2}:\d{2}$/.test(timerText)) {
      throw new Error(`Unexpected countdown timer format: ${timerText}`)
    }

    // 5. Confirm reservation and capture booking reference
    await cdp.waitFor(clickButtonByText('Confirm reservation'), 'Confirm reservation button')
    const reference = await cdp.waitFor(
      `(() => {
        if (!document.body.innerText.includes('It’s a date.')) return null;
        const rows = Array.from(document.querySelectorAll('.receipt > div'));
        const refRow = rows.find(r => r.textContent?.includes('BOOKING REFERENCE'));
        return refRow?.querySelector('b')?.textContent?.trim() || null;
      })()`,
      'booking receipt reference',
    )
    const receiptSeats = await cdp.eval(
      `Array.from(document.querySelectorAll('.receipt > div')).find(r => r.textContent?.includes('YOUR SEATS'))?.querySelector('b')?.textContent?.trim()`,
    )
    if (receiptSeats !== 'A1') {
      throw new Error(`Expected receipt seat A1, got: ${receiptSeats}`)
    }

    // 6. Navigate to My bookings and verify booking is listed
    await cdp.waitFor(clickButtonByText('View my bookings'), 'View my bookings button')
    await cdp.waitFor(
      `document.body.innerText.includes(${JSON.stringify(reference)}) && document.body.innerText.includes('CONFIRMED')`,
      'booking in My bookings',
    )

    // 7. Full reload to verify cookie session + DB persistence
    await cdp.send('Page.reload', { ignoreCache: true })
    await cdp.waitFor(`document.body.innerText.includes(${JSON.stringify(TEST_NAME)})`, 'session after reload')
    await cdp.waitFor(clickButtonByText('My bookings'), 'My bookings nav button after reload')
    await cdp.waitFor(
      `document.body.innerText.includes(${JSON.stringify(reference)}) && document.body.innerText.includes('CONFIRMED')`,
      'booking in My bookings after reload',
    )

    console.log(`[e2e] PASS: register -> hold (${timerText}) -> confirm (${reference}, A1) -> My bookings persisted after reload`)
  } finally {
    if (cdp) cdp.close()
    chrome.kill()
    try {
      rmSync(userDataDir, { recursive: true, force: true })
    } catch {
      // best-effort cleanup
    }
  }
}

run().catch(err => {
  console.error(`[e2e] FAIL: ${err.message}`)
  process.exit(1)
})
