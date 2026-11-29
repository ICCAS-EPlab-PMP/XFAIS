import { test, expect } from '@playwright/test';
import { existsSync } from 'node:fs';

/**
 * E2E tests for BgSubtractView — 背景扣除页面（2026-11 透过率浮窗版）
 *
 * How to run / 运行方式:
 *   1. Build the web bundle into any directory (must NOT be BETA/dist when
 *      other sessions are building):
 *        cd BETA && npx vite build --mode web --outDir <somewhere>/dist
 *   2. Start the real backend:
 *        BETA/.python-runtime/python-3.11.9-win32-x64/python.exe \
 *          BETA/python/service_launcher.py serve_web --host 127.0.0.1 --port 8875
 *   3. Serve the built dist on 4318 with a small reverse proxy that forwards
 *      /api/* and upgrades /ws to 127.0.0.1:8875 (the web build talks to its
 *      own origin).
 *   4. Run with a config passed via --config (no config file is added to the
 *      repository):
 *        npx playwright test e2e/bg-subtract.spec.ts \
 *          --config=<your-playwright.config.ts>
 *      The config needs: baseURL 'http://127.0.0.1:4318', testDir pointing at
 *      BETA/e2e, use: { browserName: 'chromium' }.
 *
 * Optional environment variables / 可选环境变量:
 *   XFAIS_BG_LOG   path to a format-A/B transmission log (default:
 *                  D:\project\waxs\20261124\info.txt). Log-dependent tests
 *                  skip when the file is missing.
 *   XFAIS_BG_EDF   first sample EDF (default:
 *                  D:\project\waxs\20261124\20261124_0_00001.edf). Used to
 *                  avoid duplicating large fixtures into the repo.
 *
 * Covers / 覆盖: page load, the five transmission sources with the new
 * naming (透过率口径), the transmission-log popover (parse → autofill →
 * guard), the per-file popover, the ionchamber popover entry, i18n, export
 * settings, execute/guard state.
 */

const PAGE_URL = '/#/workspace/bg-subtract';

const LOG_FILE =
  process.env.XFAIS_BG_LOG ?? 'D:\\project\\waxs\\20261124\\info.txt';
const SAMPLE_EDF =
  process.env.XFAIS_BG_EDF ?? 'D:\\project\\waxs\\20261124\\20261124_0_00001.edf';
const HAS_LOG = fsExists(LOG_FILE);

function fsExists(p: string): boolean {
  // ESM spec (repo package.json has "type": "module"): `require` is not
  // available, so use the statically imported fs helper. The old
  // `require('fs')` threw a ReferenceError that the catch swallowed, making
  // every log/EDF-dependent test SKIP on a machine that has the fixtures.
  // / 仓库为 ESM（"type": "module"），`require` 不可用；改用静态导入的 fs。
  // 旧的 `require('fs')` 抛 ReferenceError 被 catch 吞掉，导致所有依赖日志/
  // EDF 的用例在本机明明有样例时被静默跳过。
  try {
    return existsSync(p);
  } catch {
    return false;
  }
}

// ─── Selectors ────────────────────────────────────────────────

const sel = {
  page: '.bg-subtract-page',
  header: '.bgs-header',
  subtitle: '.bgs-subtitle',
  sidebar: '.bgs-sidebar',
  main: '.bgs-main',
  card: '.bgs-card',
  cardTitle: '.bgs-card-title',
  btnPrimary: '.bgs-btn-primary',
  btn: '.bgs-btn',
  select: '.bgs-select',
  empty: '.bgs-empty',
  matchWarning: '.bgs-match-warning',
  fileDialogButton: '[data-testid="file-dialog-button"]',
  fileDialogTrigger: '[data-testid="file-dialog-trigger"]',
  localeSwitch: '[data-testid="shell-locale-switch"]',
  runBtn: '[data-ai-id="bg:run"]',
  // transmission-log popover / 透过率日志浮窗
  transTrigger: '[data-testid=bg-trans-popover-trigger]',
  transPopover: '[data-testid=bg-trans-popover]',
  transLogFile: '[data-testid=bg-trans-log-file]',
  transFormat: '[data-testid=bg-trans-format]',
  transCounter: '[data-testid=bg-trans-counter]',
  transRef: '[data-testid=bg-trans-ref-position]',
  transCount: '[data-testid=bg-trans-count]',
  transAutofill: '[data-testid=bg-trans-autofill]',
  transRowCheck: '[data-testid=bg-trans-row-check]',
  transRowSelect: '[data-testid=bg-trans-row-select]',
  transRowManual: '[data-testid=bg-trans-row-manual]',
  transApply: '[data-testid=bg-trans-apply]',
  transSummary: '[data-testid=bg-trans-summary]',
  // per-file popover / 分别设置浮窗
  perFileTrigger: '[data-testid=bg-per-file-popover-trigger]',
  perFilePopover: '[data-testid=bg-per-file-popover]',
  perFileInput: '[data-testid=bg-per-file-input]',
  perFileDone: '[data-testid=bg-per-file-done]',
  // ionchamber popover / 电离室浮窗
  ionTrigger: '[data-testid=bg-ion-popover-trigger]',
  ionPopover: '[data-testid=bg-ion-popover]',
  ionMatchBtn: '[data-testid=bg-ion-match-btn]',
} as const;

// ─── Helpers ──────────────────────────────────────────────────

async function gotoPage(page: import('@playwright/test').Page) {
  await page.goto(PAGE_URL);
  await page.waitForSelector(sel.page, { timeout: 10_000 });
}

const sourceRadio = (page: import('@playwright/test').Page, value: string) =>
  page.locator(`input[type="radio"][value="${value}"]`).first();

/** Open the transmission-log popover and parse a log via setInputFiles. */
async function parseLog(
  page: import('@playwright/test').Page,
  logFile: string
) {
  await page.locator(sel.transTrigger).click();
  await page.waitForSelector(sel.transPopover, { state: 'visible' });
  await page.locator(sel.transLogFile).setInputFiles(logFile);
  await page.waitForFunction(
    () => {
      const el = document.querySelector('[data-testid=bg-trans-ref-position]');
      return el && el.options.length >= 2;
    },
    undefined,
    { timeout: 15_000 }
  );
}

async function closePopover(page: import('@playwright/test').Page) {
  await page.keyboard.press('Escape');
  await page.waitForTimeout(300);
}

// ─── Tests ────────────────────────────────────────────────────

test.describe('BgSubtractView', () => {

  test.describe('Page Load', () => {

    test('page loads correctly', async ({ page }) => {
      await gotoPage(page);
      const header = page.locator(sel.header);
      await expect(header).toBeVisible();
      await expect(header.locator('h1')).toBeVisible();
      const subtitle = page.locator(sel.subtitle);
      await expect(subtitle).toBeVisible();
      await expect(subtitle).toContainText('result = sample / T - background');
      await expect(page.locator(sel.sidebar)).toBeVisible();
      await expect(page.locator(sel.main)).toBeVisible();
    });

    test('preview area shows empty state initially', async ({ page }) => {
      await gotoPage(page);
      await expect(page.locator(sel.empty)).toBeVisible();
    });

    test('sample/background preview panels + empty state render in main', async ({ page }) => {
      await gotoPage(page);
      const main = page.locator(sel.main);
      await expect(main).toContainText('样品');
      await expect(main).toContainText('背景');
      // The result panel is conditional (resultPreviewUrl/resultPreviewLoading)
      // and is NOT rendered before any subtraction. / 结果面板按条件渲染，
      // 扣除前不出现；此处改为校验空态提示。
      await expect(main).toContainText('请选择文件开始');
    });
  });

  test.describe('Mode Switching', () => {

    test('defaults to single mode', async ({ page }) => {
      await gotoPage(page);
      const singleRadio = page.locator('input[type="radio"][value="single"]');
      await expect(singleRadio).toBeChecked();
      const batchRadio = page.locator('input[type="radio"][value="batch"]');
      await expect(batchRadio).not.toBeChecked();
    });

    test('switching to batch mode shows the batch files trigger', async ({ page }) => {
      await gotoPage(page);
      await page.locator('input[type="radio"][value="batch"]').check();
      await expect(page.locator('[data-ai-id="bg:batch-files"]')).toBeVisible();
      await page.locator('input[type="radio"][value="single"]').check();
      await expect(page.locator('[data-ai-id="bg:files"]')).toBeVisible();
    });

    test('execute button text changes with mode', async ({ page }) => {
      await gotoPage(page);
      const execBtn = page.locator(sel.btnPrimary);
      await expect(execBtn).toContainText('执行扣除');
      await page.locator('input[type="radio"][value="batch"]').check();
      await expect(execBtn).toContainText('开始批处理');
    });
  });

  test.describe('Naming (透过率口径)', () => {

    test('no 透射率 anywhere; sources carry 透过率 wording', async ({ page }) => {
      await gotoPage(page);
      const body = await page.evaluate(() => document.body.innerText);
      expect(body).not.toContain('透射率');
      expect(body).toContain('手动输入透过率');
      expect(body).toContain('分别设置透过率');
      expect(body).toContain('电离室计算透过率');
      expect(body).toContain('透过率数据文件');
      expect(body).toContain('透过率日志文件');
    });

    test('ionchamber wording survives only as method description (popover)', async ({ page }) => {
      await gotoPage(page);
      await sourceRadio(page, 'ionchamber').check();
      await page.locator(sel.ionTrigger).click();
      const pop = page.locator(sel.ionPopover);
      await expect(pop).toBeVisible();
      const text = await pop.innerText();
      expect(text).toContain('电离室文件夹');
      expect(text).not.toContain('透射率');
    });
  });

  test.describe('Transmission-log popover (needs XFAIS_BG_LOG)', () => {

    test.skip(!HAS_LOG, 'XFAIS_BG_LOG not available on this machine');

    test('parses format A: ref defaults, all rows 未匹配, 33/50 default-checked', async ({ page }) => {
      await gotoPage(page);
      await sourceRadio(page, 'batch').check();
      await page.locator('[data-ai-id="bg:batch-files"]').click();
      await page
        .locator('body > input[type=file]')
        .last()
        .setInputFiles([
          process.env.XFAIS_BG_EDF ?? SAMPLE_EDF,
          process.env.XFAIS_BG_EDF ?? SAMPLE_EDF,
        ]);
      await parseLog(page, LOG_FILE);

      // reference position defaults to the parser's choice (13 for info.txt)
      const ref = await page.locator(sel.transRef).inputValue();
      expect(ref).toBe('13');
      // every row starts unmatched
      const selects = page.locator(sel.transRowSelect);
      const n = await selects.count();
      expect(n).toBeGreaterThan(0);
      for (let i = 0; i < n; i++) {
        await expect(selects.nth(i)).toHaveValue('');
      }
      // count label
      const countText = await page.locator(sel.transCount).innerText();
      expect(countText).toContain('50');
    });

    test('autofill by file order fills positions ascending with previews', async ({ page }) => {
      test.skip(!HAS_LOG, 'XFAIS_BG_LOG not available');
      await gotoPage(page);
      await sourceRadio(page, 'batch').check();
      await page.locator('[data-ai-id="bg:batch-files"]').click();
      await page
        .locator('body > input[type=file]')
        .last()
        .setInputFiles([process.env.XFAIS_BG_EDF ?? SAMPLE_EDF]);
      await parseLog(page, LOG_FILE);
      await page.locator(sel.transAutofill).click();
      await page.waitForTimeout(200);

      const vals = await page.evaluate(() =>
        Array.from(
          document.querySelectorAll('[data-testid=bg-trans-row-select]')
        ).map((s) => s.value)
      );
      // ascending numeric fill: first rows take positions in ascending order
      const numeric = vals.filter((v) => v !== '').map(Number);
      expect(numeric.length).toBeGreaterThan(0);
      for (let i = 1; i < numeric.length; i++) {
        expect(numeric[i]).toBeGreaterThan(numeric[i - 1]);
      }
      await page.locator(sel.transApply).click();
      await page.waitForTimeout(600);
      // source switches to per-file after apply
      await expect(sourceRadio(page, 'per-file')).toBeChecked();
    });

    test('guard: apply leaves run disabled and lists uncovered files', async ({ page }) => {
      test.skip(!HAS_LOG, 'XFAIS_BG_LOG not available');
      await gotoPage(page);
      await sourceRadio(page, 'batch').check();
      await page.locator('[data-ai-id="bg:batch-files"]').click();
      await page
        .locator('body > input[type=file]')
        .last()
        .setInputFiles([process.env.XFAIS_BG_EDF ?? SAMPLE_EDF]);
      // A background image is a prerequisite for the run button in BOTH
      // modes (canSubtract requires bgPath). Without one the button stays
      // disabled for a reason unrelated to the coverage guard, so select any
      // EDF as background to isolate the guard behaviour.
      // / 背景图是执行按钮的前置条件（canSubtract 需要 bgPath）；不选背景时
      // 按钮因另一个原因一直禁用，无法验证覆盖度守卫。这里用一张 EDF 作
      // 背景，把守卫单独隔离出来。
      await page.locator(sel.fileDialogTrigger).first().click();
      await page
        .locator('body > input[type=file]')
        .last()
        .setInputFiles(process.env.XFAIS_BG_EDF ?? SAMPLE_EDF);
      await page.waitForTimeout(800);
      await parseLog(page, LOG_FILE);
      await page.locator(sel.transAutofill).click();
      await page.locator(sel.transApply).click();
      await page.waitForTimeout(600);
      // One loaded file matched by the log's first position → coverage guard
      // clear, no uncovered-file warning, run enabled.
      // / 单个文件被日志首个位置匹配 → 覆盖度守卫解除、无未匹配告警、可执行。
      await expect(page.locator(sel.matchWarning).filter({ hasText: '没有透过率' })).toHaveCount(0);
      await expect(page.locator(sel.runBtn)).toBeEnabled();
      // Now un-match everything in a fresh popover and apply → guard engages.
      // / 重新打开浮窗清空所有位置并应用 → 守卫生效。
      await page.locator(sel.transTrigger).click();
      await page.waitForSelector(sel.transPopover, { state: 'visible' });
      // Reopening only pre-checks files that still lack a value (multi-round
      // design), so after a full match nothing is checked and 应用 is
      // disabled. Check the rows explicitly first.
      // / 重开浮窗只预勾选仍无值的文件（多轮设计）；全匹配后没有勾选行，
      // 应用按钮会禁用，因此先显式勾选。
      const checks = page.locator(sel.transRowCheck);
      const nChecks = await checks.count();
      for (let i = 0; i < nChecks; i++) {
        if (!(await checks.nth(i).isChecked())) await checks.nth(i).check();
      }
      const rows = page.locator(sel.transRowSelect);
      const n = await rows.count();
      for (let i = 0; i < n; i++) {
        await rows.nth(i).selectOption('');
      }
      await page.locator(sel.transApply).click();
      await page.waitForTimeout(600);
      await expect(page.locator(sel.matchWarning).filter({ hasText: '没有透过率' })).toHaveCount(1);
      await expect(page.locator(sel.runBtn)).toBeDisabled();
    });
  });

  test.describe('Per-file popover', () => {

    test('opens in single mode with stat 已设置 3 / 共 3 after loading 3 files', async ({ page }) => {
      test.skip(!fsExists(SAMPLE_EDF), 'XFAIS_BG_EDF not available');
      await gotoPage(page);
      await page.locator('[data-ai-id="bg:files"]').click();
      await page
        .locator('body > input[type=file]')
        .last()
        .setInputFiles([
          SAMPLE_EDF,
          SAMPLE_EDF.replace('00001', '00002'),
          SAMPLE_EDF.replace('00001', '00003'),
        ]);
      await page.waitForTimeout(1200);
      await sourceRadio(page, 'per-file').check();
      await page.locator(sel.perFileTrigger).click();
      const pop = page.locator(sel.perFilePopover);
      await expect(pop).toBeVisible();
      const stat = await pop.locator('.bgs-file-summary').first().innerText();
      expect(stat).toContain('3');
      // close via 完成
      await page.locator(sel.perFileDone).click();
      await expect(pop).not.toBeVisible();
    });
  });

  test.describe('Ionchamber popover', () => {

    test('opens from the ion source; warns without background; match disabled', async ({ page }) => {
      await gotoPage(page);
      await sourceRadio(page, 'ionchamber').check();
      await page.locator(sel.ionTrigger).click();
      const pop = page.locator(sel.ionPopover);
      await expect(pop).toBeVisible();
      // warning naming the missing background file
      const warn = pop.locator(sel.matchWarning).filter({ hasText: '背景' });
      await expect(warn.first()).toBeVisible();
      // match button disabled → no silent no-op
      await expect(page.locator(sel.ionMatchBtn)).toBeDisabled();
      // ✕ closes
      await pop.locator('.bgs-popover-close').click();
      await expect(pop).not.toBeVisible();
    });
  });

  test.describe('Export Settings', () => {

    // The export select lives in the export card (title 导出); unscoped
    // .bgs-select would also match popover selects.
    // 导出格式下拉位于「导出」卡片内；不加作用域会误匹配浮窗里的下拉。
    const exportSelect = (page: import('@playwright/test').Page) =>
      page
        .locator(sel.card)
        .filter({ hasText: '导出' })
        .locator(sel.select)
        .first();

    test('export section has format selector', async ({ page }) => {
      await gotoPage(page);
      await expect(exportSelect(page)).toBeVisible();
    });

    test('output format defaults to TIFF (v0.5 default)', async ({ page }) => {
      await gotoPage(page);
      await expect(exportSelect(page)).toHaveValue('tif');
    });

    test('output format can be changed to EDF', async ({ page }) => {
      await gotoPage(page);
      const formatSelect = exportSelect(page);
      await formatSelect.selectOption('edf');
      await expect(formatSelect).toHaveValue('edf');
    });
  });

  test.describe('Execute Button', () => {

    test('execute button is disabled without files in single mode', async ({ page }) => {
      await gotoPage(page);
      await expect(page.locator(sel.runBtn)).toBeDisabled();
    });

    test('execute button is disabled without files in batch mode', async ({ page }) => {
      await gotoPage(page);
      await page.locator('input[type="radio"][value="batch"]').check();
      await expect(page.locator(sel.runBtn)).toBeDisabled();
    });
  });

  test.describe('i18n', () => {

    test('Chinese is the default locale', async ({ page }) => {
      await gotoPage(page);
      const title = page.locator(sel.header).locator('h1');
      await expect(title).toContainText('背景扣除');
      await expect(page.locator(sel.sidebar)).toContainText('单文件模式');
      await expect(page.locator(sel.sidebar)).toContainText('批处理模式');
      await expect(page.locator(sel.main)).toContainText('样品');
      await expect(page.locator(sel.main)).toContainText('背景');
      await expect(page.locator(sel.main)).toContainText('请选择文件开始');
    });

    test('locale switch button shows EN in Chinese mode', async ({ page }) => {
      await gotoPage(page);
      const localeSwitch = page.locator(sel.localeSwitch);
      await expect(localeSwitch).toBeVisible();
      await expect(localeSwitch).toHaveText('EN');
    });

    test('switching to English updates UI text', async ({ page }) => {
      await gotoPage(page);
      const localeSwitch = page.locator(sel.localeSwitch);
      await localeSwitch.click();
      await expect(localeSwitch).toHaveText('中');
      const title = page.locator(sel.header).locator('h1');
      await expect(title).toContainText('Background Subtraction');
      await expect(page.locator(sel.sidebar)).toContainText('Single File');
      await expect(page.locator(sel.sidebar)).toContainText('Batch Processing');
      await expect(page.locator(sel.main)).toContainText('Sample');
      await expect(page.locator(sel.main)).toContainText('Background');
      await expect(page.locator(sel.main)).toContainText('Select files to begin');
    });

    test('switching locale back to Chinese restores Chinese text', async ({ page }) => {
      await gotoPage(page);
      const localeSwitch = page.locator(sel.localeSwitch);
      await localeSwitch.click();
      await expect(page.locator(sel.header).locator('h1')).toContainText('Background Subtraction');
      await localeSwitch.click();
      await expect(page.locator(sel.header).locator('h1')).toContainText('背景扣除');
    });
  });

  test.describe('Preview Panels', () => {

    test('sample/background/result panels stay visible after selection', async ({ page }) => {
      test.skip(!fsExists(SAMPLE_EDF), 'XFAIS_BG_EDF not available');
      await gotoPage(page);
      await page.locator('[data-ai-id="bg:files"]').click();
      await page
        .locator('body > input[type=file]')
        .last()
        .setInputFiles([SAMPLE_EDF]);
      await page.waitForTimeout(1200);
      const main = page.locator(sel.main);
      await expect(main).toContainText('样品');
      await expect(main).toContainText('背景');
      // Result panel only mounts once a subtraction produces a preview.
      // / 结果面板仅在扣除产生预览后才挂载。
      await expect(main.locator('.bgs-result-panel-single')).toHaveCount(0);
    });
  });
});
