<template>
  <section class="home-page" :data-testid="testIds.homePage">
    <div class="hero-card">
      <div class="hero-copy">
        <div class="hero-logo-row">
          <img class="hero-logo" src="/icon_256.png" alt="X-FAIS" />
          <div class="hero-logo-text">
            <span class="hero-kicker">{{ t('home.kicker') }}</span>
            <h1>{{ t('home.title') }}</h1>
          </div>
        </div>
        <p class="hero-subtitle">{{ t('home.subtitle') }}</p>
        <p class="hero-notice-inline"><strong>{{ t('home.heroPanel.notice') }}</strong></p>
        <p class="hero-open-source-notice">{{ t('home.heroPanel.openSourceNotice') }}</p>
        <div class="hero-actions">
          <!-- 普通版更新通道（AI 构建隐藏，2026-10-26 用户需求：AI 版的检查/
               下载一律走 AI 通道，杜绝 AI 版用户误下普通版安装包）。
               Normal-channel button, hidden in the AI build — the AI build's
               update check/download is ALWAYS the AI channel. -->
          <button
            v-if="!aiBuild"
            :class="availableUpdate ? 'hero-action update-available' : 'hero-action primary'"
            type="button"
            @click="availableUpdate ? downloadUpdate() : checkUpdate()"
          >
            {{ availableUpdate ? t('home.actions.downloadUpdate') : t('home.actions.checkUpdate') }}
          </button>
          <!-- AI 辅助版通道（普通版也展示，2026-10-26：普通版用户可一键检查/
               下载 AI 版；AI 版内这是唯一的更新通道）：有 AI 新版 → 红色
               「下载AI辅助版」；无 → 「检查AI辅助版」。读 OSS latest-ai.json。
               AI-assisted channel, shown in BOTH builds; in the AI build it is
               the ONLY update channel. -->
          <button
            :class="availableAiUpdate ? 'hero-action update-available' : 'hero-action secondary'"
            type="button"
            data-ai-id="home:ai-update"
            @click="availableAiUpdate ? downloadAiUpdate() : checkAiUpdate()"
          >
            {{ availableAiUpdate ? t('home.actions.downloadAiUpdate') : t('home.actions.checkAiUpdate') }}
          </button>
          <button
            class="hero-action secondary"
            type="button"
            data-ai-id="home:cite-pyfai"
            @click="openPyFAICitation"
          >
            {{ t('home.actions.citePyFAI') }}
          </button>
          <button
            class="hero-action secondary"
            type="button"
            @click="openCalib2Citation"
          >
            {{ t('home.actions.citeCalib2') }}
          </button>
          <button
            class="hero-action secondary"
            type="button"
            @click="openFabIOCitation"
          >
            {{ t('home.actions.citeFabIO') }}
          </button>
          <!-- AI 版专属：一键复制 agent 装配 skill 下载链接（普通版构建不渲染
               该节点）。AI build only: one-click copy of the agent-bootstrap
               skill link. -->
          <button
            v-if="aiBuild"
            class="hero-action secondary"
            type="button"
            data-ai-id="home:copy-agent-skill"
            @click="copyAgentSkillLink"
          >
            {{ t('home.actions.copyAgentSkill') }}
          </button>
        </div>
      </div>

      <div class="hero-panel">
        <div class="hero-links">
          <div class="hero-links-group">
            <span class="hero-label">{{ t('home.heroPanel.polymcrystal') }}</span>
            <a href="https://www.polymcrystal.com" target="_blank" rel="noopener">www.polymcrystal.com</a>
          </div>
          <hr class="hero-divider" />
          <div class="hero-links-group">
            <span class="hero-label">{{ t('home.heroPanel.official') }}</span>
            <a href="https://www.silx.org/" target="_blank" rel="noopener">silx.org</a>
            <a href="https://www.silx.org/doc/pyFAI/latest/" target="_blank" rel="noopener">pyFAI Docs</a>
          </div>
          <div class="hero-links-group">
            <span class="hero-label">{{ t('home.heroPanel.study') }}</span>
            <a href="https://www.silx.org/doc/pyFAI/latest/usage/index.html" target="_blank" rel="noopener">pyFAI Usage Guide</a>
          </div>
          <div class="hero-links-group">
            <span class="hero-label">{{ t('home.heroPanel.repositories') }}</span>
            <a href="https://github.com/silx-kit/pyFAI" target="_blank" rel="noopener">silx-kit/pyFAI</a>
            <a href="https://github.com/silx-kit/fabio" target="_blank" rel="noopener">silx-kit/fabio</a>
          </div>
        </div>
      </div>
    </div>

    <!-- Region navigation / 大区域导航 -->
    <nav class="region-nav">
      <a
        v-for="region in regions"
        :key="region.id"
        href="#"
        class="region-nav-item"
        :data-testid="`region-nav-${region.id}`"
        @click.prevent="scrollToRegion(region.id)"
      >
        {{ t(region.labelKey) }}
      </a>
    </nav>

    <!-- Row 1: Common Integration / 常用积分 -->
    <div id="region-integration" class="card-section">
      <h2 class="section-header">{{ t('home.sections.commonIntegration') }}</h2>
      <div class="card-row">
        <component
          v-for="card in integrationCards"
          :key="card.key"
          :is="isWebDisabledCard(card.key) ? 'span' : RouterLink"
          v-bind="isWebDisabledCard(card.key) ? {} : { to: card.route }"
          class="feature-card"
          :class="{ 'feature-card--web-disabled': isWebDisabledCard(card.key) }"
          :data-testid="`home-card-${card.key}`"
          :data-ai-id="`home:card:${card.key}`"
        >
          <span class="feature-icon">{{ card.icon }}</span>
          <h2>{{ t(`home.cards.${card.key}.title`) }}</h2>
          <p>{{ t(`home.cards.${card.key}.description`) }}</p>
          <span
            v-if="isWebDisabledCard(card.key)"
            class="feature-card-badge"
            :data-testid="`home-card-badge-${card.key}`"
          >{{ t('home.cards.desktopOnlyBadge') }}</span>
        </component>
      </div>
    </div>

    <!-- Row 2: GIWAXS / 掠入射衍射 -->
    <div id="region-giwaxs" class="card-section">
      <h2 class="section-header">{{ t('home.sections.giwaxs') }}</h2>
      <div class="card-row">
        <component
          v-for="card in fiberCards"
          :key="card.key"
          :is="isWebDisabledCard(card.key) ? 'span' : RouterLink"
          v-bind="isWebDisabledCard(card.key) ? {} : { to: card.route }"
          class="feature-card"
          :class="{ 'feature-card--web-disabled': isWebDisabledCard(card.key) }"
          :data-testid="`home-card-${card.key}`"
          :data-ai-id="`home:card:${card.key}`"
        >
          <span class="feature-icon">{{ card.icon }}</span>
          <h2>{{ t(`home.cards.${card.key}.title`) }}</h2>
          <p>{{ t(`home.cards.${card.key}.description`) }}</p>
          <span
            v-if="isWebDisabledCard(card.key)"
            class="feature-card-badge"
            :data-testid="`home-card-badge-${card.key}`"
          >{{ t('home.cards.desktopOnlyBadge') }}</span>
        </component>
      </div>
    </div>

    <!-- Row 3: Image Tools / 图像工具 -->
    <div id="region-imageTools" class="card-section">
      <h2 class="section-header">{{ t('home.sections.imageTools') }}</h2>
      <div class="card-row">
        <component
          v-for="card in imageCards"
          :key="card.key"
          :is="isWebDisabledCard(card.key) ? 'span' : RouterLink"
          v-bind="isWebDisabledCard(card.key) ? {} : { to: card.route }"
          class="feature-card"
          :class="{ 'feature-card--web-disabled': isWebDisabledCard(card.key) }"
          :data-testid="`home-card-${card.key}`"
          :data-ai-id="`home:card:${card.key}`"
        >
          <span class="feature-icon">{{ card.icon }}</span>
          <h2>{{ t(`home.cards.${card.key}.title`) }}</h2>
          <p>{{ t(`home.cards.${card.key}.description`) }}</p>
          <span
            v-if="isWebDisabledCard(card.key)"
            class="feature-card-badge"
            :data-testid="`home-card-badge-${card.key}`"
          >{{ t('home.cards.desktopOnlyBadge') }}</span>
        </component>
      </div>
    </div>

    <!-- Row 4: Background Subtraction (standalone) -->
    <div id="region-background" class="card-section">
      <h2 class="section-header">{{ t('home.sections.backgroundSubtraction') }}</h2>
      <div class="card-row">
        <component
          v-for="card in bgSubtractCards"
          :key="card.key"
          :is="isWebDisabledCard(card.key) ? 'span' : RouterLink"
          v-bind="isWebDisabledCard(card.key) ? {} : { to: card.route }"
          class="feature-card"
          :class="{ 'feature-card--web-disabled': isWebDisabledCard(card.key) }"
          :data-testid="`home-card-${card.key}`"
          :data-ai-id="`home:card:${card.key}`"
        >
          <span class="feature-icon">{{ card.icon }}</span>
          <h2>{{ t(`home.cards.${card.key}.title`) }}</h2>
          <p>{{ t(`home.cards.${card.key}.description`) }}</p>
          <span
            v-if="isWebDisabledCard(card.key)"
            class="feature-card-badge"
            :data-testid="`home-card-badge-${card.key}`"
          >{{ t('home.cards.desktopOnlyBadge') }}</span>
        </component>
      </div>
    </div>

    <!-- Application Zone / 应用专区 -->
    <div id="region-application" class="card-section">
      <h2 class="section-header">{{ t('home.sections.applicationZone') }}</h2>
      <div class="card-row">
        <component
          v-for="card in applicationCards"
          :key="card.key"
          :is="isWebDisabledCard(card.key) ? 'span' : RouterLink"
          v-bind="isWebDisabledCard(card.key) ? {} : { to: card.route }"
          class="feature-card"
          :class="{ 'feature-card--web-disabled': isWebDisabledCard(card.key) }"
          :data-testid="`home-card-${card.key}`"
          :data-ai-id="`home:card:${card.key}`"
        >
          <span class="feature-icon">{{ card.icon }}</span>
          <h2>{{ t(`home.cards.${card.key}.title`) }}</h2>
          <p>{{ t(`home.cards.${card.key}.description`) }}</p>
          <span
            v-if="isWebDisabledCard(card.key)"
            class="feature-card-badge"
            :data-testid="`home-card-badge-${card.key}`"
          >{{ t('home.cards.desktopOnlyBadge') }}</span>
        </component>
      </div>
    </div>

    <!-- Row 5: PyFAI辅助功能 -->
    <div id="region-pyfai" class="card-section">
      <h2 class="section-header">{{ t('home.sections.pyfaiTools') }}</h2>
      <div class="card-row">
        <component
          v-for="card in pyfaiCards"
          :key="card.key"
          :is="isWebDisabledCard(card.key) ? 'span' : RouterLink"
          v-bind="isWebDisabledCard(card.key) ? {} : { to: card.route }"
          class="feature-card"
          :class="{ 'feature-card--web-disabled': isWebDisabledCard(card.key) }"
          :data-testid="`home-card-${card.key}`"
          :data-ai-id="`home:card:${card.key}`"
        >
          <span class="feature-icon">{{ card.icon }}</span>
          <h2>{{ t(`home.cards.${card.key}.title`) }}</h2>
          <p>{{ t(`home.cards.${card.key}.description`) }}</p>
          <span
            v-if="isWebDisabledCard(card.key)"
            class="feature-card-badge"
            :data-testid="`home-card-badge-${card.key}`"
          >{{ t('home.cards.desktopOnlyBadge') }}</span>
        </component>
      </div>
    </div>

    <!-- Acknowledgments / 致谢 -->
    <section class="acknowledgments">
      <h2>{{ t('home.acknowledgments.title') }}</h2>
      <p>
        {{ t('home.acknowledgments.thanks') }}
        <a href="https://zcode.z.ai/" target="_blank" rel="noopener">Z-code</a>、
        <a href="https://github.com/deepseek-ai/deepseek-harness" target="_blank" rel="noopener">DeepSeek Harness</a>、
        <a href="https://github.com/anomalyco/opencode" target="_blank" rel="noopener">opencode</a>、
        <a href="https://github.com/code-yeongyu/oh-my-openagent" target="_blank" rel="noopener">oh-my-openagent</a>、
        <a href="https://github.com/esengine/DeepSeek-Reasonix" target="_blank" rel="noopener">Reasonix</a>
      </p>
      <p>
        {{ t('home.acknowledgments.models') }}
        <a href="https://bigmodel.cn/" target="_blank" rel="noopener">GLM 系列</a> /
        <a href="https://www.deepseek.com/" target="_blank" rel="noopener">DeepSeek 系列</a> /
        <a href="https://www.minimaxi.com/" target="_blank" rel="noopener">Minimax 系列</a> /
        <a href="https://tongyi.aliyun.com/" target="_blank" rel="noopener">Qwen 系列</a> /
        <a href="https://platform.xiaomimimo.com/docs/zh-CN/welcome" target="_blank" rel="noopener">MiMO 系列</a>
      </p>
      <p>
        {{ t('home.acknowledgments.developer') }}
        <a href="https://github.com/ICCAS-EPlab-PMP" target="_blank" rel="noopener">{{ t('home.acknowledgments.devOrg') }}</a>
        （<a href="https://ic.cas.cn/" target="_blank" rel="noopener">ICCAS</a> /
        <a href="http://eplab.iccas.ac.cn/" target="_blank" rel="noopener">EP</a> /
        <a href="http://pmp.iccas.ac.cn/" target="_blank" rel="noopener">PMP</a>）
      </p>
      <p>
        {{ t('home.heroPanel.contact') }}：
        <a href="https://github.com/ICCAS-EPlab-PMP/XFAIS/issues" target="_blank" rel="noopener">{{ t('home.heroPanel.issueHint') }}</a>
      </p>
    </section>
  </section>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { RouterLink } from 'vue-router'
import { useToast } from '@/lib/toast'
import { testIds } from '@/lib/testIds'
import { useTransport } from '@/lib/transport'
import {
  AGENT_SKILL_URL_GITHUB,
  AGENT_SKILL_URL_OSS,
  fetchLatestAiRelease,
  fetchLatestRelease,
  isNewerVersion,
  primaryDownloadUrl,
  type LatestReleaseInfo
} from '@/lib/updateCheck'
// AI 构建标记（普通版构建中 VITE_JEV_BUILD 未定义 → false，AI 通道全灭）
// AI-build marker (undefined in the normal build → the AI channel is dead code).
import { isJevBuild } from '@/lib/settings'

const { t, locale } = useI18n()
const toast = useToast()
const transport = useTransport()

/**
 * AI 版：一键复制 agent 装配 skill 的下载链接，按界面语言分流——
 * 中文 → OSS 直链（国内直连快），英文 → 团队库 LLM 分支 GitHub raw
 * 直链（海外可达）。普通版构建不渲染该按钮（aiBuild=false）。
 * AI build only: copy the agent-bootstrap skill link, locale-split
 * (zh → OSS, en → GitHub raw).
 */
function copyAgentSkillLink(): void {
  const url = locale.value === 'en' ? AGENT_SKILL_URL_GITHUB : AGENT_SKILL_URL_OSS
  void copyToClipboard(url).then(() => {
    toast.push({
      title: t('home.actions.copyAgentSkill'),
      message: `${url}\n${t('home.update.linkCopied')}`,
      tone: 'success'
    })
  })
}

/** web 模式置灰的卡片：SFTP 远程数据同步与 pyFAI-calib2 启动器仅桌面版可用。
 *  置灰卡片渲染为 span（不渲染 router-link），导航从根源上不发生。
 *  Cards greyed out in web mode: SFTP sync and the pyFAI-calib2 launcher are
 *  desktop-only capabilities; disabled cards render as a plain <span> so no
 *  navigation happens at all. */
const WEB_DISABLED_CARDS: readonly string[] = ['remoteData', 'pyfaiCalib']
function isWebDisabledCard(key: string): boolean {
  return !transport.isDesktop() && WEB_DISABLED_CARDS.includes(key)
}

interface FeatureCard {
  key: string
  route: string
  icon: string
}

// Region navigation entries (anchor-jump targets). / 大区域导航条目（锚点跳转目标）。
const regions: Array<{ id: string; labelKey: string }> = [
  { id: 'integration', labelKey: 'home.sections.commonIntegration' },
  { id: 'giwaxs', labelKey: 'home.sections.giwaxs' },
  { id: 'imageTools', labelKey: 'home.sections.imageTools' },
  { id: 'background', labelKey: 'home.sections.backgroundSubtraction' },
  { id: 'application', labelKey: 'home.sections.applicationZone' },
  { id: 'pyfai', labelKey: 'home.sections.pyfaiTools' },
]

function scrollToRegion(id: string): void {
  const el = document.getElementById(`region-${id}`)
  if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

// Row 1: Common Integration (3 cards)
const integrationCards: FeatureCard[] = [
  {
    key: 'integrate1d',
    route: '/workspace/integrate-1d',
    icon: '↗'
  },
  {
    key: 'integrateAzimuth',
    route: '/workspace/integrate-azimuth',
    icon: '⟳'
  },
  {
    key: 'integrateCake',
    route: '/workspace/integrate-cake',
    icon: '扇'
  }
]

// Application Zone / 应用专区（领域专用分析）
const applicationCards: FeatureCard[] = [
  {
    key: 'orientationAnalysis',
    route: '/workspace/orientation-analysis',
    icon: '⇅'
  },
  {
    key: 'lamellar',
    route: '/workspace/lamellar-analysis',
    icon: '≡'
  },
  {
    key: 'curveFitting',
    route: '/workspace/curve-fitting',
    icon: 'ƒ'
  },
  {
    key: 'remoteData',
    route: '/workspace/remote-data',
    icon: '⇅'
  },
  {
    key: 'compressArchive',
    route: '/workspace/compress',
    icon: '⇲'
  }
]

// Row 2: GIWAXS (1 card)
const fiberCards: FeatureCard[] = [
  {
    key: 'integrateFiber',
    route: '/workspace/integrate-fiber',
    icon: '◈'
  }
]

// Row 3: Image Tools (viewer + image stitch + H5 tools + mask maker)
const imageCards: FeatureCard[] = [
  {
    key: 'viewer',
    route: '/workspace/viewer',
    icon: '⊞'
  },
  {
    key: 'imageStitch',
    route: '/workspace/image-stitch',
    icon: '拼'
  },
  {
    key: 'maskMaker',
    route: '/workspace/mask-maker',
    icon: 'M'
  },
  {
    key: 'h5toolkit',
    route: '/workspace/h5-toolkit',
    icon: '⬗'
  }
]

// Row 4: Background Subtraction (standalone section)
const bgSubtractCards: FeatureCard[] = [
  {
    key: 'bgSubtract',
    route: '/workspace/bg-subtract',
    icon: '⊖'
  },
  {
    key: 'transmission',
    route: '/workspace/transmission',
    icon: '⤓'
  },
  {
    key: 'imageMath',
    route: '/workspace/image-math',
    icon: '⊕'
  }
]

// Row 5: PyFAI辅助功能（内置校正向导排在首位）
const pyfaiCards: FeatureCard[] = [
  {
    key: 'calibration',
    route: '/workspace/calibration',
    icon: '◎'
  },
  {
    key: 'cellCalibrantGenerator',
    route: '/workspace/cell-calibrant-generator',
    icon: '▣'
  },
  {
    key: 'pyfaiCalib',
    route: '/workspace/pyfai-calib',
    icon: '⚙'
  },
  {
    key: 'poniImporter',
    route: '/workspace/poni-importer',
    icon: 'P'
  }
]

// Disabled / Coming Soon cards
const disabledCards: FeatureCard[] = [
]

const showLogDirectory = async (): Promise<void> => {
  const meta = await transport.getAppMeta()
  toast.push({
    title: t('home.actions.showLogs'),
    message: t('home.logsToast', { path: meta.logDirectory }),
    tone: 'success'
  })
}

// 有新版本时「检测更新」按钮变红为「下载更新」 / red "Download Update" state when a newer release exists
const availableUpdate = ref<LatestReleaseInfo | null>(null)
// AI 辅助版通道（仅 AI 构建激活；普通版 aiBuild=false，逻辑全灭）
// AI-assisted channel (active only in the AI build; dead otherwise).
const aiBuild = isJevBuild()
const availableAiUpdate = ref<LatestReleaseInfo | null>(null)

onMounted(() => {
  // 每次打开应用静默检查更新：失败不打扰；发现新版则按钮变红并提醒。
  // AI 构建只检查 AI 通道（latest-ai.json）——普通通道按钮在该构建不渲染，
  // 自动检查也不跑，避免把普通版新版本误报给 AI 版用户（2026-10-26）。
  // The AI build checks ONLY the AI channel; the normal channel is neither
  // rendered nor auto-checked there.
  window.setTimeout(() => {
    if (!aiBuild) void autoCheckUpdate()
    void autoCheckAiUpdate()
  }, 2500)
})

async function autoCheckUpdate(): Promise<void> {
  try {
    const [meta, info] = await Promise.all([transport.getAppMeta(), fetchLatestRelease()])
    if (info && isNewerVersion(info.version, meta.appVersion)) {
      availableUpdate.value = info
      toast.push({
        title: t('home.update.newVersionTitle'),
        message: t('home.update.autoFound', { latest: info.version }),
        tone: 'success'
      })
    }
  } catch {
    // 自动检查失败保持静默，不打扰启动
  }
}

async function autoCheckAiUpdate(): Promise<void> {
  try {
    const [meta, info] = await Promise.all([transport.getAppMeta(), fetchLatestAiRelease()])
    if (info && isNewerVersion(info.version, meta.appVersion)) {
      availableAiUpdate.value = info
      toast.push({
        title: t('home.actions.downloadAiUpdate'),
        message: t('home.update.autoFound', { latest: info.version }),
        tone: 'success'
      })
    }
  } catch {
    // AI 通道失败静默
  }
}

function downloadUpdate(): void {
  const url = availableUpdate.value ? primaryDownloadUrl(availableUpdate.value) : ''
  if (url) window.open(url, '_blank', 'noopener')
}

function downloadAiUpdate(): void {
  const url = availableAiUpdate.value ? primaryDownloadUrl(availableAiUpdate.value) : ''
  if (url) window.open(url, '_blank', 'noopener')
}

async function checkAiUpdate(): Promise<void> {
  toast.push({
    title: t('home.actions.checkAiUpdate'),
    message: t('home.update.checking'),
    tone: 'info',
  })
  try {
    const [meta, info] = await Promise.all([transport.getAppMeta(), fetchLatestAiRelease()])
    if (info && isNewerVersion(info.version, meta.appVersion)) {
      availableAiUpdate.value = info
      const downloadUrl = primaryDownloadUrl(info)
      await copyToClipboard(downloadUrl)
      toast.push({
        title: t('home.update.newVersionTitle'),
        message: `${t('home.update.newVersion', { current: meta.appVersion, latest: info.version })}\n${downloadUrl}\n${t('home.update.linkCopied')}`,
        tone: 'success',
      })
    } else {
      toast.push({
        title: t('home.actions.checkAiUpdate'),
        message: t('home.update.upToDate', { version: meta.appVersion }),
        tone: 'info',
      })
    }
  } catch (err) {
    toast.push({
      title: t('home.actions.checkAiUpdate'),
      message: t('home.update.failed', { error: err instanceof Error ? err.message : String(err) }),
      tone: 'error',
    })
  }
}

async function copyToClipboard(text: string): Promise<void> {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text)
      return
    }
    // Fallback for non-secure contexts (e.g. file:// / packaged Electron renderer)
    const ta = document.createElement('textarea')
    ta.value = text
    ta.style.position = 'fixed'
    ta.style.opacity = '0'
    document.body.appendChild(ta)
    ta.focus()
    ta.select()
    document.execCommand('copy')
    document.body.removeChild(ta)
  } catch {
    /* ignore clipboard failures — the URL is still shown in the toast */
  }
}

async function checkUpdate(): Promise<void> {
  toast.push({
    title: t('home.actions.checkUpdate'),
    message: t('home.update.checking'),
    tone: 'info',
  })

  try {
    const [meta, info] = await Promise.all([transport.getAppMeta(), fetchLatestRelease()])
    if (!info) {
      toast.push({
        title: t('home.actions.checkUpdate'),
        message: t('home.update.failed', { error: t('home.update.sourceUnreachable') }),
        tone: 'error',
      })
      return
    }

    if (isNewerVersion(info.version, meta.appVersion)) {
      availableUpdate.value = info
      const downloadUrl = primaryDownloadUrl(info)
      // 成功检查到新版本时自动复制下载链接到剪贴板
      await copyToClipboard(downloadUrl)
      toast.push({
        title: t('home.update.newVersionTitle'),
        message: `${t('home.update.newVersion', { current: meta.appVersion, latest: info.version })}\n${downloadUrl}\n${t('home.update.linkCopied')}`,
        tone: 'success',
      })
    } else {
      toast.push({
        title: t('home.actions.checkUpdate'),
        message: t('home.update.upToDate', { version: meta.appVersion }),
        tone: 'info',
      })
    }
  } catch (err) {
    toast.push({
      title: t('home.actions.checkUpdate'),
      message: t('home.update.failed', { error: err instanceof Error ? err.message : String(err) }),
      tone: 'error',
    })
  }
}

function openPyFAICitation(): void {
  window.open('https://doi.org/10.1107/S1600576715004306', '_blank', 'noopener')
}

function openCalib2Citation(): void {
  // Calibration tools paper (calib2) / 标定工具论文（calib2）
  window.open('https://doi.org/10.1107/S1600577520000776', '_blank', 'noopener')
}

function openFabIOCitation(): void {
  window.open('https://doi.org/10.1107/S0021889813000150', '_blank', 'noopener')
}
</script>

<style scoped>
.home-page {
  display: flex;
  flex-direction: column;
  gap: 28px;
}

.hero-card {
  display: grid;
  grid-template-columns: minmax(0, 1.4fr) minmax(300px, 0.8fr);
  gap: 20px;
  padding: 24px;
  border-radius: 28px;
  background: rgba(255, 255, 255, 0.84);
  border: 1px solid rgba(226, 232, 240, 0.88);
  box-shadow: 0 24px 48px rgba(15, 23, 42, 0.06);
}

.hero-kicker {
  display: inline-flex;
  margin-bottom: 14px;
  padding: 8px 16px;
  border-radius: 999px;
  color: var(--primary);
  background: var(--primary-bg);
  font-size: 0.95rem;
  font-weight: 700;
  letter-spacing: 0.04em;
  text-transform: uppercase;
}

.hero-copy h1 {
  font-size: 2.6rem;
  margin-bottom: 6px;
}

.hero-subtitle {
  color: #000;
  font-size: 1.05rem;
  line-height: 1.6;
  margin: 4px 0 0;
}

.hero-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  margin-top: 14px;
}

.hero-action {
  border: none;
  border-radius: 999px;
  padding: 12px 20px;
  font-weight: 600;
  font-size: 0.95rem;
  cursor: pointer;
  transition: opacity var(--transition-fast);
}

.hero-action.secondary {
  background: rgba(15, 23, 42, 0.85);
  color: var(--text-inverse);
  transition: all 0.25s cubic-bezier(0.4, 0, 0.2, 1);
}

.hero-action.secondary:hover {
  background: rgba(15, 23, 42, 1);
  transform: translateY(-2px);
  box-shadow: 0 4px 12px rgba(15, 23, 42, 0.3);
}

.hero-action.secondary:active {
  transform: translateY(0);
  box-shadow: 0 2px 4px rgba(15, 23, 42, 0.2);
}

.hero-action.primary {
  background: var(--primary);
  color: var(--text-inverse);
  transition: all 0.25s cubic-bezier(0.4, 0, 0.2, 1);
}

.hero-action.primary:hover {
  background: var(--primary);
  filter: brightness(1.1);
  transform: translateY(-2px);
  box-shadow: 0 4px 12px rgba(var(--primary-rgb, 37, 99, 235), 0.4);
}

.hero-action.primary:active {
  transform: translateY(0);
  box-shadow: 0 2px 4px rgba(var(--primary-rgb, 37, 99, 235), 0.3);
}

/* 有新版本可下载：按钮变红并轻微呼吸提示 */
.hero-action.update-available {
  background: #dc2626;
  color: var(--text-inverse);
  transition: all 0.25s cubic-bezier(0.4, 0, 0.2, 1);
  animation: update-available-pulse 2s ease-in-out infinite;
}

.hero-action.update-available:hover {
  background: #b91c1c;
  transform: translateY(-2px);
  box-shadow: 0 4px 12px rgba(220, 38, 38, 0.4);
}

.hero-action.update-available:active {
  transform: translateY(0);
  box-shadow: 0 2px 4px rgba(220, 38, 38, 0.3);
}

@keyframes update-available-pulse {
  0%,
  100% {
    box-shadow: 0 0 0 0 rgba(220, 38, 38, 0.45);
  }

  50% {
    box-shadow: 0 0 0 8px rgba(220, 38, 38, 0);
  }
}

.hero-panel {
  position: relative;
  padding: 20px;
  border-radius: 24px;
  background: linear-gradient(180deg, rgba(30, 64, 175, 0.94), rgba(30, 58, 138, 0.94));
  color: var(--text-inverse);
  overflow: hidden;
}

.hero-panel::after {
  content: '';
  position: absolute;
  inset: auto -40px -40px auto;
  width: 160px;
  height: 160px;
  border-radius: 50%;
  background: rgba(255, 255, 255, 0.08);
}

.hero-panel-title {
  display: inline-flex;
  margin-bottom: 14px;
  font-family: var(--font-mono);
  font-size: 1.25rem;
  font-weight: 700;
  letter-spacing: 0.05em;
  text-transform: uppercase;
}

.hero-logo-row {
  display: flex;
  align-items: center;
  gap: 18px;
}

.hero-logo {
  width: 80px;
  height: 80px;
  border-radius: 16px;
  object-fit: cover;
  flex-shrink: 0;
}

.hero-logo-text {
  display: flex;
  flex-direction: column;
}

.hero-links {
  position: relative;
  z-index: 1;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.hero-links-group {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 8px;
}

.hero-divider {
  border: none;
  border-top: 1px solid rgba(255, 255, 255, 0.2);
  margin: 4px 0;
}

.hero-label {
  font-size: 1rem;
  font-weight: 600;
  letter-spacing: 0.06em;
  text-transform: uppercase;
  opacity: 0.7;
  min-width: 0;
}

.hero-links-group a {
  color: rgba(255, 255, 255, 0.92);
  text-decoration: none;
  font-size: 1.15rem;
  transition: color 0.15s ease, text-decoration-color 0.15s ease;
  border-bottom: 1px solid transparent;
}

.hero-links-group a:hover {
  color: #fff;
  border-bottom-color: rgba(255, 255, 255, 0.5);
}

.hero-xfais-link {
  font-size: 1.35rem;
  font-weight: 800;
  letter-spacing: 0.06em;
}

.hero-sep {
  opacity: 0.4;
  padding: 0 2px;
}

/* pyFAI/fabIO notice — inline below subtitle */
.hero-notice-inline {
  font-size: 1rem;
  color: #000;
  margin: 0 0 8px;
  line-height: 1.6;
}

/* Open source notice */
.hero-open-source-notice {
  font-size: 0.9rem;
  color: #555;
  margin: 0 0 12px;
  line-height: 1.6;
  font-style: italic;
}

/* Acknowledgments footer — left aligned */
.acknowledgments {
  padding: 28px 24px;
  border-top: 1px solid var(--border);
  text-align: left;
}

.acknowledgments h2 {
  font-size: 1.15rem;
  font-weight: 700;
  color: var(--text-primary);
  margin: 0 0 12px;
}

.acknowledgments p {
  font-size: 0.95rem;
  color: var(--text-secondary);
  margin: 0 0 6px;
  line-height: 1.7;
}

.acknowledgments p:last-child {
  margin-bottom: 0;
}

.acknowledgments a {
  color: var(--primary);
  text-decoration: none;
  font-weight: 500;
  transition: color 0.15s ease;
}

.acknowledgments a:hover {
  text-decoration: underline;
}

/* Section headers */
/* Region navigation — sticky anchor-jump bar / 大区域导航（粘性锚点跳转条）*/
.region-nav {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  padding: 10px 12px;
  margin-bottom: 8px;
  background: var(--surface, #fff);
  border: 1px solid var(--border, #e2e8f0);
  border-radius: 10px;
  position: sticky;
  top: 8px;
  z-index: 10;
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.04);
}
.region-nav-item {
  font-size: 0.85rem;
  font-weight: 600;
  color: #2563eb;
  text-decoration: none;
  padding: 6px 12px;
  border-radius: 6px;
  background: rgba(37, 99, 235, 0.08);
  cursor: pointer;
  transition: background 0.15s;
}
.region-nav-item:hover {
  background: rgba(37, 99, 235, 0.18);
}

.card-section {
  display: flex;
  flex-direction: column;
  gap: 14px;
  scroll-margin-top: 64px;
}

.section-header {
  font-size: 1.25rem;
  font-weight: 700;
  color: var(--text-primary);
  margin: 0;
  padding-bottom: 4px;
  border-bottom: 2px solid rgba(226, 232, 240, 0.6);
}

/* Card rows — uniform grid, all cards same size */
.card-row {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 18px;
}

.feature-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 24px;
  border-radius: 24px;
  background: rgba(255, 255, 255, 0.78);
  border: 1px solid rgba(226, 232, 240, 0.9);
  box-shadow: var(--shadow-card);
  text-decoration: none;
  color: inherit;
  transition: transform var(--transition-fast), box-shadow var(--transition-fast),
    border-color var(--transition-fast);
  position: relative;
}

.feature-card:hover {
  transform: translateY(-3px);
  box-shadow: var(--shadow-md);
  border-color: var(--border-hover);
}

/* Disabled card state */
.feature-card--disabled {
  opacity: 0.4;
  cursor: not-allowed;
  pointer-events: none;
}

.feature-card--disabled:hover {
  transform: none;
  box-shadow: var(--shadow-card);
  border-color: rgba(226, 232, 240, 0.9);
}

/* Web-mode greyed card (desktop-only capability, visible but inert) */
.feature-card--web-disabled {
  opacity: 0.45;
}

.feature-card--web-disabled:hover {
  transform: none;
  box-shadow: var(--shadow-card);
  border-color: rgba(226, 232, 240, 0.9);
}

.feature-card-badge {
  margin-top: auto;
  align-self: flex-start;
  font-size: 11px;
  padding: 2px 8px;
  border-radius: 999px;
  background: rgba(100, 116, 139, 0.14);
  color: #475569;
}

.badge-coming-soon {
  position: absolute;
  top: 12px;
  right: 12px;
  padding: 3px 8px;
  border-radius: 999px;
  background: rgba(156, 163, 175, 0.2);
  color: var(--text-secondary);
  font-size: 0.7rem;
  font-weight: 600;
  letter-spacing: 0.02em;
}

.feature-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 40px;
  height: 40px;
  border-radius: var(--radius-md);
  background: var(--primary-bg);
  color: var(--primary);
  font-size: 1.2rem;
  font-weight: 700;
}

.feature-card h2 {
  font-size: 1.1rem;
  font-weight: 700;
  color: var(--text-primary);
  margin: 0;
}

.feature-card p {
  font-size: 0.95rem;
  color: var(--text-secondary);
  margin: 0;
  line-height: 1.6;
}

@media (max-width: 1100px) {
  .hero-card {
    grid-template-columns: 1fr;
  }

  .card-row {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 640px) {
  .card-row {
    grid-template-columns: 1fr;
  }
}
</style>
