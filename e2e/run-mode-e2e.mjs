/**
 * run-mode-e2e.mjs — foreground/background run-mode E2E (web mode, AI build).
 *
 * Chain: Playwright page (agentLink WS) ⇄ serve_web AgentBridge ⇄ this script
 * POSTing /api/agent_task. Verifies:
 *   1. a presentable task asks the user in-app; choosing 前台展示 renders the
 *      pulse card (progress/images/result) and the reply says display.source=user
 *   2. leaving the dialog unanswered falls back to background (source=timeout)
 *      and nothing is mirrored to the page
 *   3. an explicit display=background skips the question entirely
 *
 * Run with XFAIS_AGENT_BRIDGE=1 XFAIS_AGENT_ASK_TIMEOUT=3.
 */
import { chromium } from 'playwright'

const BASE = process.env.XFAIS_E2E_URL ?? 'http://127.0.0.1:18799'
let failures = 0
const check = (name, cond, extra = '') => {
  const ok = !!cond
  if (!ok) failures += 1
  console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${extra ? ` — ${extra}` : ''}`)
}

const CHI = []
const INT = []
for (let i = 0; i < 181; i += 1) {
  const chi = i
  CHI.push(chi)
  INT.push(10 + 40 * Math.exp(-((chi - 90) ** 2) / (2 * 12 ** 2)) + 18 * Math.exp(-((chi - 20) ** 2) / (2 * 10 ** 2)))
}

function orientationParams() {
  return {
    inputMode: 'curves',
    chi: CHI,
    intensity: INT,
    methods: ['hermans'],
    scatteringGeometry: 'transmission',
    symmetry: 'auto',
    missing: 'interp',
  }
}

async function agentTask(body) {
  const resp = await fetch(`${BASE}/api/agent_task`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  return resp.json()
}

const browser = await chromium.launch(
  process.env.XFAIS_CHROME_PATH ? { executablePath: process.env.XFAIS_CHROME_PATH } : {},
)
const page = await browser.newPage()
const pageErrors = []
page.on('pageerror', (err) => pageErrors.push(String(err)))
await page.goto(BASE, { waitUntil: 'domcontentloaded' })
await page.waitForTimeout(3000)

// ── 1. foreground: question → user clicks 前台展示 → pulse card fills ────────
const fgPromise = agentTask({
  command: 'orientation_analysis',
  params: orientationParams(),
  timeout_s: 90,
})
const fgModal = page.waitForSelector('[data-ai-id="agent:run-mode-foreground"]', { timeout: 15000 })
await fgModal
check('run-mode question shown', true)
const modalText = await page.textContent('.agc-dialog')
check('question mentions both modes', /前台展示/.test(modalText) && /后台处理/.test(modalText))
await page.click('[data-ai-id="agent:run-mode-foreground"]')
const fg = await fgPromise
check('foreground display reported', fg.display?.mode === 'foreground' && fg.display?.source === 'user', JSON.stringify(fg.display))
check('foreground task ok', fg.ok === true, String(fg.error ?? ''))
await page.waitForSelector('.agp-card', { timeout: 8000 })
const pulseText = await page.textContent('.agp-card')
check('pulse card visible', /AI 任务/.test(pulseText), pulseText.slice(0, 60))
check('pulse card finished', /已完成/.test(pulseText), pulseText.slice(0, 80))
check('pulse card has result summary', /results×1/.test(pulseText), pulseText.slice(0, 120))

// ── 2. close the card, then leave the NEXT dialog unanswered → background ────
await page.click('.agp-close')
await page.waitForTimeout(200)
const bgPromise = agentTask({
  command: 'orientation_analysis',
  params: orientationParams(),
  timeout_s: 90,
})
await page.waitForSelector('[data-ai-id="agent:run-mode-foreground"]', { timeout: 15000 })
const bg = await bgPromise
check('timeout falls back to background', bg.display?.mode === 'background' && bg.display?.source === 'timeout', JSON.stringify(bg.display))
check('timeout task still ran', bg.ok === true, String(bg.error ?? ''))
await page.waitForTimeout(400)
const cardCount = await page.locator('.agp-card').count()
check('no pulse card for background run', cardCount === 0, `cards=${cardCount}`)

// ── 3. explicit display=background skips the question entirely ───────────────
const askQuestionsBefore = await page.locator('.agc-dialog').count()
const direct = await agentTask({
  command: 'orientation_analysis',
  params: { ...orientationParams(), _agent_display: 'background' },
  timeout_s: 60,
})
check('explicit background', direct.display?.mode === 'background' && direct.display?.source === 'agent', JSON.stringify(direct.display))
check('explicit background ok', direct.ok === true, String(direct.error ?? ''))
check('no modal for explicit background', askQuestionsBefore === 0)

// ── 4. non-presentable route never asks ──────────────────────────────────────
const plain = await agentTask({ command: 'list_space_groups', params: {}, timeout_s: 60 })
check('non-presentable → background', plain.display?.mode === 'background' && plain.display?.source === 'not_presentable', JSON.stringify(plain.display))
check('non-presentable ok', plain.ok === true, String(plain.error ?? ''))

check('zero pageerror', pageErrors.length === 0, pageErrors.slice(0, 2).join(' | '))

await browser.close()
console.log(failures === 0 ? 'ALL PASS' : `${failures} FAILURES`)
process.exit(failures === 0 ? 0 : 1)
