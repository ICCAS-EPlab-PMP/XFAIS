<template>
  <section class="bg-subtract-page">
    <!-- Header / 页头 -->
    <header class="bgs-header">
      <h1>{{ t('bgSubtract.title') }}</h1>
      <p class="bgs-subtitle">{{ t('bgSubtract.subtitle') }}</p>
      <div class="bgs-notice">
        <span class="bgs-notice-icon">ℹ</span>
        <span>{{ t('bgSubtract.simpleNotice') }}</span>
      </div>
    </header>

    <div class="bgs-layout">
      <!-- ===== Sidebar: controls / 侧边栏：控制面板 ===== -->
      <aside class="bgs-sidebar">
        <!-- Mode toggle / 模式切换 -->
        <div class="bgs-card">
          <h3 class="bgs-card-title">{{ t('bgSubtract.mode') }}</h3>
          <div class="bgs-radio-row">
            <label class="bgs-radio-label">
              <input v-model="mode" type="radio" value="single" />
              <span>{{ t('bgSubtract.modeSingle') }}</span>
            </label>
            <label class="bgs-radio-label">
              <input v-model="mode" type="radio" value="batch" />
              <span>{{ t('bgSubtract.modeBatch') }}</span>
            </label>
          </div>
        </div>

        <!-- File selection / 文件选择 -->
        <div class="bgs-card">
          <h3 class="bgs-card-title">{{ t('bgSubtract.fileSelection') }}</h3>

          <!-- Single mode: multi-file selection / 单文件模式：多文件选择（支持拖放 / drop target） -->
          <template v-if="mode === 'single'">
            <div
              class="bgs-file-actions"
              :class="{ 'bgs-file-actions--drop': fileDrop.isDragging.value }"
              @dragenter="fileDrop.onDragEnter"
              @dragover="fileDrop.onDragOver"
              @dragleave="fileDrop.onDragLeave"
              @drop="fileDrop.onDrop"
            >
              <button type="button" class="bgs-btn" data-ai-id="bg:files" @click="handleChooseSampleFiles">
                {{ t('bgSubtract.selectFiles') }}
              </button>
              <RemotePickerButton mode="files" @picked="paths => applySampleFilePaths(paths)" />
              <ServerPickerButton
                v-if="!transport.isDesktop()"
                mode="files"
                @picked="paths => applySampleFilePaths(paths)"
              />
              <div class="bgs-import-mode">
                <span class="bgs-import-mode-label">{{ t('bgSubtract.importMode') }}</span>
                <label class="bgs-radio-label">
                  <input v-model="importMode" type="radio" value="replace" />
                  <span>{{ t('bgSubtract.importReplace') }}</span>
                </label>
                <label class="bgs-radio-label">
                  <input v-model="importMode" type="radio" value="append" />
                  <span>{{ t('bgSubtract.importAppend') }}</span>
                </label>
              </div>
              <span v-if="samplePaths.length" class="bgs-file-summary">
                {{ t('bgSubtract.fileCount', { count: samplePaths.length }) }}
              </span>
              <span v-else class="bgs-file-summary bgs-file-summary--muted">
                {{ t('bgSubtract.noFilesSelected') }}
              </span>
              <span class="bgs-file-summary bgs-file-summary--muted bgs-drop-hint">
                {{ t('business.fileSelection.dropZoneHint') }}
              </span>
            </div>

            <!-- File list / 文件列表 -->
            <div v-if="samplePaths.length > 0" class="bgs-file-list-wrap">
              <div class="bgs-file-list-header">
                <span class="bgs-file-list-title">{{ t('bgSubtract.fileList') }}</span>
              </div>
              <div class="bgs-file-list">
                <div
                  v-for="(fp, idx) in samplePaths"
                  :key="fp"
                  class="bgs-file-list-item"
                  :class="{ 'bgs-file-list-item--active': idx === currentSampleIndex }"
                  @click="currentSampleIndex = idx"
                >
                  <span class="bgs-file-list-name" :title="fp">{{ extractFileName(fp) }}</span>
                  <button
                    type="button"
                    class="bgs-file-list-remove"
                    :title="t('bgSubtract.removeFile')"
                    @click.stop="removeSampleFile(idx)"
                  >✕</button>
                </div>
              </div>
            </div>

            <FileDialogButton
              v-model="bgPath"
              mode="openFile"
              :label="t('bgSubtract.bgFile')"
              :filters="dataFileFilters"
              data-ai-id="bg:background"
            />
          </template>

          <!-- Batch mode: folder selection + scan / 批量模式：文件夹选择 + 扫描 -->
          <template v-else>
            <!-- Web mode: browsers cannot pick a server-side folder, so the
                 batch source is a multi-file selection (the backend then
                 writes each "_subtracted" file next to its source).
                 / web 模式：浏览器无法选择服务器端文件夹，批量改为多选文件
                 （后端把每个 "_subtracted" 结果写到源文件旁）。 -->
            <button
              v-if="!transport.isDesktop()"
              type="button"
              class="bgs-btn"
              data-ai-id="bg:batch-files"
              @click="handleChooseBatchFiles"
            >
              {{ t('bgSubtract.selectFiles') }}
            </button>
            <FileDialogButton
              v-else
              v-model="sampleFolder"
              mode="openFolder"
              :label="t('bgSubtract.sampleFolder')"
            />
            <div v-if="batchFolderFiles.length > 0" class="bgs-folder-info">
              {{ t('bgSubtract.folderFileCount', { count: batchFolderFiles.length }) }}
            </div>
            <div v-if="batchFolderFiles.length > 0" class="bgs-file-list-wrap">
              <div class="bgs-file-list">
                <div
                  v-for="(fp, idx) in batchFolderFiles"
                  :key="fp"
                  class="bgs-file-list-item"
                  :class="{ 'bgs-file-list-item--active': idx === currentSampleIndex }"
                  @click="currentSampleIndex = idx"
                >
                  <span class="bgs-file-list-name" :title="fp">{{ extractFileName(fp) }}</span>
                </div>
              </div>
            </div>
            <FileDialogButton
              v-model="bgPath"
              mode="openFile"
              :label="t('bgSubtract.bgFile')"
              :filters="dataFileFilters"
              data-ai-id="bg:background"
            />
          </template>
        </div>

        <!-- Ionchamber section / 电离室部分 -->
        <div class="bgs-card">
          <h3 class="bgs-card-title">{{ t('bgSubtract.ionchamber') }}</h3>

          <div class="bgs-radio-row">
            <label class="bgs-radio-label">
              <input v-model="transmissionSource" type="radio" value="manual" />
              <span>{{ t('bgSubtract.transManual') }}</span>
            </label>
            <label class="bgs-radio-label" :class="{ 'bgs-radio-label--disabled': tooManyFilesForPerFile }">
              <input v-model="transmissionSource" type="radio" value="per-file" :disabled="tooManyFilesForPerFile" />
              <span>{{ t('bgSubtract.transPerFile') }}</span>
            </label>
            <label class="bgs-radio-label">
              <input v-model="transmissionSource" type="radio" value="ionchamber" />
              <span>{{ t('bgSubtract.transIonchamber') }}</span>
            </label>
            <label class="bgs-radio-label">
              <input v-model="transmissionSource" type="radio" value="file" data-testid="bg-trans-file-radio" />
              <span>{{ t('bgSubtract.sourceFile') }}</span>
            </label>
            <label class="bgs-radio-label">
              <input v-model="transmissionSource" type="radio" value="log" data-testid="bg-trans-log-radio" />
              <span>{{ t('bgSubtract.sourceLog') }}</span>
            </label>
          </div>

          <!-- Over-limit notice: shown whenever the per-file option is out of
               reach (any source mode), so the user is always told WHY it is
               disabled. / 超限提示：只要超出逐文件上限就显示（与当前来源模式
               无关），用户始终能知道选项为何不可用。 -->
          <div v-if="tooManyFilesForPerFile" class="bgs-match-warning">
            ⚠ {{ t('bgSubtract.tooManyFilesWarning', { limit: PER_FILE_TRANSMISSION_LIMIT }) }}
          </div>

          <!-- Manual transmission / 手动透射率 -->
          <div v-if="transmissionSource === 'manual'" class="bgs-field">
            <label class="bgs-label">{{ t('bgSubtract.transmissionValue') }} (%)</label>
            <NumberField
              :model-value="manualTransmission"
              class="bgs-input"
              min="0"
              max="100"
              step="0.1"
              @update:model-value="(v) => { if (v != null) manualTransmission = v }"
            />
          </div>

          <!-- Compact popover entries / 紧凑浮窗入口：per-file 与 ionchamber
               的完整控件已搬到下方 Teleport 浮窗，侧栏只留打开按钮 + 一行
               状态摘要，不再有大块内联面板。
               The full per-file / ionchamber controls now live in the
               teleported popovers below; the sidebar keeps only a trigger
               button and a one-line status summary. -->
          <button
            v-if="transmissionSource === 'per-file'"
            type="button"
            class="bgs-btn"
            :data-testid="testIds.bgPerFilePopoverTrigger"
            @click="openPerFilePopover"
          >
            {{ t('bgSubtract.transPerFile') }}
          </button>
          <!-- Independent of the per-file trigger: after a successful
               ionchamber match the source flips to 'per-file', but the
               ionchamber popover (holding the match table) must stay
               reachable. / 与逐文件入口相互独立：电离室匹配成功后来源切到
               'per-file'，但存放匹配表的电离室浮窗入口必须仍可见。 -->
          <template v-if="transmissionSource === 'ionchamber' || ionchamberMatches.length > 0">
            <button
              type="button"
              class="bgs-btn"
              :data-testid="testIds.bgIonPopoverTrigger"
              @click="openIonPopover"
            >
              {{ t('bgSubtract.ionPopoverOpen') }}
            </button>
            <div v-if="!bgIonchamberPath" class="bgs-match-warning">
              ⚠ {{ t('bgSubtract.noBgIonchamberWarning') }}
            </div>
          </template>

          <!-- One-line status summary / 一行状态摘要（浮窗关闭后在此反映结果） -->
          <p v-if="transmissionSummaryText" class="bgs-file-summary">
            {{ transmissionSummaryText }}
          </p>
        </div>

        <!-- Transmission file import / 透过率文件导入 -->
        <div class="bgs-card">
          <h3 class="bgs-card-title">{{ t('bgSubtract.transFile') }}</h3>
          <!-- Stay visible after a successful match even though the source
               auto-switched to per-file — otherwise the match table the user
               just earned vanishes with the card. / 匹配成功后来源会自动切到
               “分别设置”，卡片内容必须随之保留——否则刚得到的匹配表跟着卡片
               一起消失。 -->
          <p
            v-if="transmissionSource !== 'file' && transmissionMatches.length === 0"
            class="bgs-file-summary bgs-file-summary--muted"
          >
            {{ t('bgSubtract.transFileHint') }}
          </p>
          <template v-else>
            <FileDialogButton
              v-model="transmissionFile"
              mode="openFile"
              :label="t('bgSubtract.transFilePick')"
              :filters="transmissionFileFilters"
              data-ai-id="bg:trans-file-pick"
            />
            <button
              type="button"
              class="bgs-btn"
              :disabled="!canMatchTransmissionFile"
              data-ai-id="bg:trans-file-match"
              data-testid="bg-trans-file-match"
              @click="handleMatchTransmissionFile"
            >
              {{ matchingTransmissionFile ? t('bgSubtract.transFileMatching') : t('bgSubtract.transFileMatch') }}
            </button>

            <!-- Match results table / 匹配结果表 -->
            <div v-if="transmissionMatches.length > 0" class="bgs-match-table-wrap" data-testid="bg-trans-match-table">
              <div v-if="allTransmissionUnmatched" class="bgs-match-warning">
                ⚠ {{ t('bgSubtract.transFileNoMatch') }}
              </div>
              <table class="bgs-match-table">
                <thead>
                  <tr>
                    <th>{{ t('bgSubtract.transMatchColFile') }}</th>
                    <th class="bgs-col-num">{{ t('bgSubtract.transMatchColTrans') }}</th>
                    <th>{{ t('bgSubtract.transMatchColNote') }}</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="m in transmissionMatches" :key="m.data_file">
                    <td :title="m.data_file">{{ extractFileName(m.data_file) }}</td>
                    <td class="bgs-col-num">{{ typeof m.transmission === 'number' ? (m.transmission * 100).toFixed(2) + '%' : '—' }}</td>
                    <td
                      :class="{ 'bgs-error-cell': typeof m.transmission !== 'number' }"
                      :title="m.note || (m.matched_file ? extractFileName(m.matched_file) : '')"
                    >
                      {{ m.note || (m.matched_file ? extractFileName(m.matched_file) : '') }}
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </template>
        </div>

        <!-- Transmission log ("计算文件") popover / 透过率日志（计算文件）小浮窗 -->
        <!-- Sidebar keeps only the entry point: title, one-line description,
             the popover trigger and a match summary. The full matching UI
             lives in the popover below (teleported to <body>).
             / 侧栏只留入口：标题、一行说明、打开浮窗按钮与匹配摘要；完整
             匹配界面在下方浮窗中（teleport 到 body）。 -->
        <div class="bgs-card">
          <h3 class="bgs-card-title">{{ t('bgSubtract.transLog') }}</h3>
          <p class="bgs-file-summary bgs-file-summary--muted">
            {{ t('bgSubtract.transLogHint') }}
          </p>
          <button
            type="button"
            class="bgs-btn"
            :data-testid="testIds.bgTransPopoverTrigger"
            @click="openTransLogPopover"
          >
            {{ t('bgSubtract.transLogOpen') }}
          </button>
          <p v-if="transLogSummaryText" class="bgs-file-summary" :data-testid="testIds.bgTransSummary">
            {{ transLogSummaryText }}
          </p>
        </div>

        <!-- Export settings / 导出设置 -->
        <div class="bgs-card">
          <h3 class="bgs-card-title">{{ t('bgSubtract.export') }}</h3>
          <!-- Web mode cannot pick a server-side folder; results download
               automatically instead — say so, or the dead dir picker reads
               as broken. / web 模式无法选择服务器目录，结果改为自动下载
               ——必须说明，否则点不动的目录按钮像坏了。 -->
          <div v-if="!transport.isDesktop()" class="bgs-match-warning">
            {{ t('bgSubtract.webExportNote') }}
          </div>
          <FileDialogButton
            v-if="transport.isDesktop()"
            v-model="outputDir"
            mode="openFolder"
            :label="t('bgSubtract.outputDir')"
          />
          <div class="bgs-field">
            <label class="bgs-label">{{ t('bgSubtract.outputFormat') }}</label>
            <select v-model="outputFormat" class="bgs-select">
              <option value="h5">HDF5</option>
              <option value="edf">EDF</option>
              <option value="tif">TIFF</option>
            </select>
          </div>
        </div>

        <!-- Execute / 执行 -->
        <div class="bgs-card">
          <!-- Say WHY the run button is disabled — a greyed-out button with no
               explanation reads as "stuck at step 1" (user report 2026-10-29:
               ionchamber matching done but the subtraction step unreachable).
               / 明确告知执行按钮为何不可用——只变灰不解释会让用户以为卡在
               第一步（2026-10-29 用户反馈：电离室匹配完成却进不了扣除）。 -->
          <div v-if="missingPrerequisites.length > 0" class="bgs-match-warning">
            ⚠ {{ t('bgSubtract.executeBlocked', { items: missingPrerequisites.join(' / ') }) }}
          </div>
          <button
            type="button"
            class="bgs-btn bgs-btn-primary"
            :disabled="!canSubtract"
            data-ai-id="bg:run"
            @click="handleSubtract"
          >
            {{ mode === 'batch' ? t('bgSubtract.startBatch') : t('bgSubtract.execute') }}
          </button>
        </div>
      </aside>

      <!-- ===== Main area / 主区域 ===== -->
      <main class="bgs-main">
        <!-- Row 1: Sample + Background side by side / 样品与背景并列 -->
        <div class="bgs-two-row">
          <!-- Sample panel / 样品面板 -->
          <div class="bgs-panel">
            <div class="bgs-panel-header">
              <span class="bgs-panel-title">{{ t('bgSubtract.tabSample') }}</span>
            </div>
            <div v-if="samplePreviewLoading" class="bgs-preview-loading">
              {{ t('bgSubtract.loading') }}
            </div>
            <div v-else-if="samplePreviewUrl" class="bgs-panel-image">
              <ImagePreview
                :image-b64="samplePreviewUrl"
                :show-colorbar="false"
                :placeholder="t('bgSubtract.noImage')"
                :render-min="climMode === 'manual' ? climMin : undefined"
                :render-max="climMode === 'manual' ? climMax : undefined"
                :use-log-scale="useLog"
              />
            </div>
            <div v-else class="bgs-preview-empty">
              {{ t('bgSubtract.noPreview') }}
            </div>
            <div v-if="samplePreviewStats" class="bgs-panel-stats">
              <span>Min: {{ formatSci(samplePreviewStats.min) }}</span>
              <span>Max: {{ formatSci(samplePreviewStats.max) }}</span>
              <span>Mean: {{ formatSci(samplePreviewStats.mean) }}</span>
            </div>
          </div>

          <!-- Background panel / 背景面板 -->
          <div class="bgs-panel">
            <div class="bgs-panel-header">
              <span class="bgs-panel-title">{{ t('bgSubtract.tabBackground') }}</span>
              <span v-if="bgPath" class="bgs-panel-file-hint">{{ extractFileName(bgPath) }}</span>
            </div>
            <div v-if="bgPreviewLoading" class="bgs-preview-loading">
              {{ t('bgSubtract.loading') }}
            </div>
            <div v-else-if="bgPreviewUrl" class="bgs-panel-image">
              <ImagePreview
                :image-b64="bgPreviewUrl"
                :show-colorbar="false"
                :placeholder="t('bgSubtract.noImage')"
                :render-min="climMode === 'manual' ? climMin : undefined"
                :render-max="climMode === 'manual' ? climMax : undefined"
                :use-log-scale="useLog"
              />
            </div>
            <div v-else class="bgs-preview-empty">
              {{ t('bgSubtract.noPreview') }}
            </div>
            <div v-if="bgPreviewStats" class="bgs-panel-stats">
              <span>Min: {{ formatSci(bgPreviewStats.min) }}</span>
              <span>Max: {{ formatSci(bgPreviewStats.max) }}</span>
              <span>Mean: {{ formatSci(bgPreviewStats.mean) }}</span>
            </div>
          </div>
        </div>

        <!-- Display settings / 显示设置 -->
        <div class="bgs-card bgs-display-bar">
          <div class="bgs-display-row">
            <div class="bgs-field" style="min-width:140px">
              <label class="bgs-label">{{ t('bgSubtract.colormap') }}</label>
              <select v-model="colormap" class="bgs-select">
                <option v-for="cm in colormapOptions" :key="cm" :value="cm">{{ cm }}</option>
              </select>
            </div>
            <label class="bgs-toggle-label" style="white-space:nowrap">
              <input v-model="useLog" type="checkbox" />
              <span>{{ t('bgSubtract.logScale') }}</span>
            </label>
            <div class="bgs-radio-row">
              <label class="bgs-radio-label">
                <input v-model="climMode" type="radio" value="auto" />
                <span>{{ t('bgSubtract.contrastAuto') }}</span>
              </label>
              <label class="bgs-radio-label">
                <input v-model="climMode" type="radio" value="manual" />
                <span>{{ t('bgSubtract.contrastManual') }}</span>
              </label>
            </div>
            <template v-if="climMode === 'manual'">
              <div class="bgs-field">
                <label class="bgs-label">Min</label>
                <NumberField
                  :model-value="climMin"
                  class="bgs-input bgs-input-sm"
                  step="any"
                  @update:model-value="climMin = $event ?? 0"
                />
              </div>
              <div class="bgs-field">
                <label class="bgs-label">Max</label>
                <NumberField
                  :model-value="climMax"
                  class="bgs-input bgs-input-sm"
                  step="any"
                  @update:model-value="climMax = $event ?? 0"
                />
              </div>
            </template>
          </div>
        </div>

        <!-- Result panel / 结果面板 -->
        <div v-if="resultPreviewUrl || resultPreviewLoading" class="bgs-panel bgs-result-panel-single">
          <div class="bgs-panel-header">
            <span class="bgs-panel-title">{{ t('bgSubtract.tabResult') }}</span>
          </div>
          <div v-if="resultPreviewLoading" class="bgs-preview-loading">
            {{ t('bgSubtract.loading') }}
          </div>
          <div v-else-if="resultPreviewUrl" class="bgs-panel-image">
            <ImagePreview
              :image-b64="resultPreviewUrl"
              :show-colorbar="false"
              :placeholder="t('bgSubtract.noImage')"
              :render-min="climMode === 'manual' ? climMin : undefined"
              :render-max="climMode === 'manual' ? climMax : undefined"
              :use-log-scale="useLog"
            />
          </div>
          <div v-if="resultPreviewStats" class="bgs-panel-stats">
            <span>Min: {{ formatSci(resultPreviewStats.min) }}</span>
            <span>Max: {{ formatSci(resultPreviewStats.max) }}</span>
            <span>Mean: {{ formatSci(resultPreviewStats.mean) }}</span>
          </div>
        </div>

        <!-- Thumbnail strip below result / 缩略图在结果下方 -->
        <div
          v-if="currentSamplePaths.length > 1 && (thumbnailItems.length || thumbnailsLoading)"
          class="bgs-thumb-strip"
        >
          <ThumbnailStrip
            :items="thumbnailItems"
            :selected-index="currentSampleIndex"
            :current-page="1"
            :total-pages="1"
            :page-size="100"
            :loading="thumbnailsLoading"
            :sync-with-main="false"
            :columns-per-row="6"
            @select="onThumbnailSelect"
          />
        </div>

        <!-- Progress bar / 进度条 -->
        <TaskProgressBar
          v-if="state === 'running'"
          :task-id="taskId"
          :progress="progress"
          :message="progressMessage"
          @cancel="handleCancel"
        />

        <!-- Error state / 错误状态 -->
        <div v-if="state === 'error'" class="bgs-error">
          <p>{{ t('bgSubtract.errorPrefix') }} {{ errorMessage }}</p>
        </div>

        <!-- Batch result summary / 批量结果摘要 -->
        <ResultSummary
          v-if="batchResultSummary"
          :summary="batchResultSummary"
        />

        <!-- Empty state / 空状态 -->
        <div v-if="state === 'idle' && !samplePreviewUrl && !batchResultSummary" class="bgs-empty">
          <p>{{ t('bgSubtract.emptyState') }}</p>
        </div>
      </main>
    </div>

    <!-- Transmission log popover ("计算文件", formats A/B) — teleported to
         <body> so the narrow sidebar cannot clip it; closes on backdrop
         click or Esc.
         / 透过率日志（计算文件）小浮窗——teleport 到 body 避免被窄侧栏
         裁切；点遮罩或 Esc 关闭。 -->
    <Teleport to="body">
      <div
        v-if="transLogPopoverOpen"
        class="bgs-popover-backdrop"
        @click.self="closeTransLogPopover"
      >
        <div
          ref="transLogPanelEl"
          class="bgs-popover"
          :data-testid="testIds.bgTransPopover"
          role="dialog"
          aria-modal="true"
          tabindex="-1"
          @keydown.esc="closeTransLogPopover"
        >
          <div class="bgs-popover-header">
            <h3 class="bgs-popover-title">{{ t('bgSubtract.transLog') }}</h3>
            <button
              type="button"
              class="bgs-popover-close"
              title="Esc"
              @click="closeTransLogPopover"
            >✕</button>
          </div>

          <p class="bgs-ion-hint">{{ t('bgSubtract.transLogPopoverHint') }}</p>

          <!-- a. Log file (FileReader, works on desktop & web) /
               a. 日志文件（FileReader，桌面与 web 通用） -->
          <div class="bgs-field">
            <label class="bgs-label">{{ t('bgSubtract.transLogFileLabel') }}</label>
            <input
              ref="transLogFileInput"
              type="file"
              class="bgs-input bgs-input-file"
              accept=".txt,.log,.text,.out"
              :data-testid="testIds.bgTransLogFile"
              @change="onTransLogFileSelected"
            />
            <p v-if="transLogFileName" class="bgs-file-summary">{{ transLogFileName }}</p>
          </div>

          <!-- b. Format / counter / reference position — changing any of
               them re-runs the parse on the SAME in-memory log text.
               / b. 格式 / 计数器 / 参考位置——任一变化都用同一份内存中的
               日志文本重新调用解析。 -->
          <div class="bgs-field">
            <label class="bgs-label">{{ t('bgSubtract.transLogFormat') }}</label>
            <select
              v-model="transLogFormat"
              class="bgs-select"
              :data-testid="testIds.bgTransFormat"
              :disabled="!transLogLogText || transLogParsing"
              @change="requestTransLogParse(false)"
            >
              <option value="auto">{{ t('bgSubtract.transLogFmtAuto') }}</option>
              <option value="A">{{ t('bgSubtract.transLogFmtA') }}</option>
              <option value="B">{{ t('bgSubtract.transLogFmtB') }}</option>
            </select>
          </div>

          <div v-if="transLogEntries.length > 0" class="bgs-field">
            <label class="bgs-label">{{ t('bgSubtract.transLogCounter') }}</label>
            <select
              v-model="transLogCounter"
              class="bgs-select"
              :data-testid="testIds.bgTransCounter"
              :disabled="transLogParsing"
              @change="requestTransLogParse(false)"
            >
              <option v-for="c in transLogCounters" :key="c" :value="c">{{ c }}</option>
            </select>
          </div>

          <div v-if="transLogEntries.length > 0" class="bgs-field">
            <label class="bgs-label">{{ t('bgSubtract.transLogRefPosition') }}</label>
            <select
              v-model="transLogRefKey"
              class="bgs-select"
              :data-testid="testIds.bgTransRefPosition"
              :disabled="transLogParsing"
              @change="requestTransLogParse(false)"
            >
              <option value="">—</option>
              <option v-for="e in transLogEntries" :key="entryKey(e)" :value="entryKey(e)">
                {{ transLogEntryLabel(e) }}
              </option>
            </select>
            <p v-if="!transLogRefKey" class="bgs-match-warning">
              ⚠ {{ t('bgSubtract.transLogRefRequired') }}
            </p>
          </div>

          <!-- c. Parser / data warnings / c. 解析与结果告警 -->
          <div v-if="transLogWarnings.length > 0" class="bgs-match-warning">
            <div v-for="(w, i) in transLogWarnings" :key="i">⚠ {{ w }}</div>
          </div>

          <!-- d. Match table: loaded sample files × parsed positions /
               d. 匹配表：已载入样品文件 × 解析出的位置条目 -->
          <div v-if="transLogEntries.length > 0" class="bgs-popover-table-wrap">
            <div class="bgs-popover-toolbar">
              <span class="bgs-file-summary" :data-testid="testIds.bgTransCount">
                {{ t('bgSubtract.transLogSelectedCount', {
                  count: transLogCheckedCount,
                  max: TRANSMISSION_LOG_ROW_LIMIT,
                }) }}
              </span>
              <button
                type="button"
                class="bgs-btn bgs-btn--compact"
                :data-testid="testIds.bgTransAutofill"
                @click="autofillTransLogByOrder"
              >
                {{ t('bgSubtract.transLogAutofill') }}
              </button>
            </div>
            <table class="bgs-match-table">
              <thead>
                <tr>
                  <th class="bgs-col-check">{{ t('bgSubtract.transLogColInclude') }}</th>
                  <th>{{ t('bgSubtract.transLogColFile') }}</th>
                  <th>{{ t('bgSubtract.transLogColPosition') }}</th>
                  <th>{{ t('bgSubtract.transLogColTrans') }}</th>
                  <th>{{ t('bgSubtract.transLogColManual') }}</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="fp in transLogRows" :key="fp">
                  <td class="bgs-col-check">
                    <input
                      type="checkbox"
                      class="bgs-checkbox"
                      :checked="transLogRowChecked[fp] ?? false"
                      :disabled="(transLogRowChecked[fp] ?? false) === false
                        && transLogCheckedCount >= TRANSMISSION_LOG_ROW_LIMIT"
                      :title="transLogCheckedCount >= TRANSMISSION_LOG_ROW_LIMIT
                        && (transLogRowChecked[fp] ?? false) === false
                        ? t('bgSubtract.transLogSelectionLimit', { max: TRANSMISSION_LOG_ROW_LIMIT })
                        : undefined"
                      :data-testid="testIds.bgTransRowCheck"
                      @change="onTransLogRowChecked(fp, $event)"
                    />
                  </td>
                  <td :title="fp">{{ extractFileName(fp) }}</td>
                  <td>
                    <select
                      class="bgs-select bgs-select--compact"
                      :value="transLogRowAssign[fp] ?? ''"
                      :data-testid="testIds.bgTransRowSelect"
                      @change="onTransLogAssign(fp, $event)"
                    >
                      <option value="">{{ t('bgSubtract.transLogUnmatched') }}</option>
                      <option v-for="e in transLogEntries" :key="entryKey(e)" :value="entryKey(e)">
                        {{ transLogEntryLabel(e) }}
                      </option>
                    </select>
                  </td>
                  <td>
                    <span v-if="transLogPreviewPct(fp) != null">
                      {{ transLogPreviewPct(fp)!.toFixed(2) }}%
                    </span>
                    <span v-else-if="transLogRowAssign[fp]" class="bgs-error-cell">—</span>
                    <span v-else>—</span>
                  </td>
                  <td>
                    <input
                      v-if="!transLogRowAssign[fp]"
                      type="number"
                      class="bgs-input bgs-input-tiny"
                      min="0"
                      max="100"
                      step="0.1"
                      placeholder="%"
                      :value="transLogRowManual[fp] ?? ''"
                      :data-testid="testIds.bgTransRowManual"
                      @input="onTransLogManualInput(fp, $event)"
                    />
                    <span
                      v-if="!transLogRowAssign[fp] && transLogManualInvalid(fp)"
                      class="bgs-manual-invalid"
                    >
                      {{ t('bgSubtract.transLogManualInvalid') }}
                    </span>
                  </td>
                </tr>
              </tbody>
            </table>
            <p v-if="transLogRows.length > TRANSMISSION_LOG_ROW_LIMIT" class="bgs-ion-hint">
              {{ t('bgSubtract.transLogSelectionLimit', { max: TRANSMISSION_LOG_ROW_LIMIT }) }}
            </p>
          </div>

          <p v-if="transLogLogText && transLogEntries.length === 0 && !transLogParsing" class="bgs-match-warning">
            ⚠ {{ t('bgSubtract.transLogNoEntries') }}
          </p>

          <!-- e. Apply: write checked rows into the per-file map /
               e. 应用：把勾选行写入逐文件透过率映射 -->
          <div class="bgs-popover-footer">
            <button
              type="button"
              class="bgs-btn bgs-btn--primary"
              :disabled="transLogCheckedCount === 0 || transLogParsing"
              :data-testid="testIds.bgTransApply"
              @click="applyTransLog"
            >
              {{ transLogParsing ? t('bgSubtract.matching') : t('bgSubtract.transLogApply') }}
            </button>
          </div>
        </div>
      </div>
    </Teleport>

    <!-- Ionchamber matching popover — teleported to <body>, same shell as the
         transmission-log popover (backdrop / ✕ / Esc). All controls and the
         match-results table moved here from the sidebar; state and handlers
         are unchanged.
         / 电离室匹配小浮窗——teleport 到 body，与日志浮窗同款外壳（遮罩/
         ✕/Esc）。全部控件与匹配结果表由侧栏搬入；状态与处理函数不变。 -->
    <Teleport to="body">
      <div
        v-if="ionPopoverOpen"
        class="bgs-popover-backdrop"
        @click.self="closeIonPopover"
      >
        <div
          ref="ionPanelEl"
          class="bgs-popover"
          :data-testid="testIds.bgIonPopover"
          role="dialog"
          aria-modal="true"
          tabindex="-1"
          @keydown.esc="closeIonPopover"
        >
          <div class="bgs-popover-header">
            <h3 class="bgs-popover-title">{{ t('bgSubtract.transIonchamber') }}</h3>
            <button
              type="button"
              class="bgs-popover-close"
              title="Esc"
              @click="closeIonPopover"
            >✕</button>
          </div>

          <FileDialogButton
            v-model="ionchamberFolder"
            mode="openFolder"
            :label="t('bgSubtract.ionchamberFolder')"
          />

          <!-- Background ionchamber file / 背景电离室文件 -->
          <FileDialogButton
            v-model="bgIonchamberPath"
            mode="openFile"
            :label="t('bgSubtract.bgIonchamberFile')"
            :filters="[{ name: 'All Files', extensions: ['*'] }]"
          />
          <div v-if="!bgIonchamberPath" class="bgs-match-warning">
            ⚠ {{ t('bgSubtract.noBgIonchamberWarning') }}
          </div>

          <!-- Ionchamber mode / 计算模式（单通道 or 前后通道） -->
          <div class="bgs-field">
            <label class="bgs-label">{{ t('bgSubtract.ionMode') }}</label>
            <select v-model="ionchamberMode" class="bgs-select" data-testid="bg-ion-mode">
              <option value="single">{{ t('bgSubtract.ionModeSingle') }}</option>
              <option value="dual">{{ t('bgSubtract.ionModeDual') }}</option>
            </select>
          </div>

          <!-- Ionchamber channel selector / 电离室通道选择（单通道） -->
          <div v-if="ionchamberMode === 'single'" class="bgs-field">
            <label class="bgs-label">{{ t('bgSubtract.ionchamberChannel') }}</label>
            <select v-model="ionchamberChannel" class="bgs-select">
              <option value="Ionchamber0">Ionchamber0 (I₀)</option>
              <option value="Ionchamber1">Ionchamber1 (I₁)</option>
              <option value="Ionchamber2">Ionchamber2 (I₂)</option>
            </select>
          </div>

          <!-- Dual mode: before/after channel pairs / 前后通道模式 -->
          <template v-else>
            <p class="bgs-ion-formula">{{ t('bgSubtract.ionDualFormula') }}</p>
            <div class="bgs-dual-grid">
              <div class="bgs-field">
                <label class="bgs-label">{{ t('bgSubtract.ionSampleBefore') }}</label>
                <select v-model="ionSampleBefore" class="bgs-select">
                  <option value="Ionchamber0">Ionchamber0 (I₀)</option>
                  <option value="Ionchamber1">Ionchamber1 (I₁)</option>
                  <option value="Ionchamber2">Ionchamber2 (I₂)</option>
                </select>
              </div>
              <div class="bgs-field">
                <label class="bgs-label">{{ t('bgSubtract.ionSampleAfter') }}</label>
                <select v-model="ionSampleAfter" class="bgs-select">
                  <option value="Ionchamber0">Ionchamber0 (I₀)</option>
                  <option value="Ionchamber1">Ionchamber1 (I₁)</option>
                  <option value="Ionchamber2">Ionchamber2 (I₂)</option>
                </select>
              </div>
              <div class="bgs-field">
                <label class="bgs-label">{{ t('bgSubtract.ionBgBefore') }}</label>
                <select v-model="ionBgBefore" class="bgs-select">
                  <option value="Ionchamber0">Ionchamber0 (I₀)</option>
                  <option value="Ionchamber1">Ionchamber1 (I₁)</option>
                  <option value="Ionchamber2">Ionchamber2 (I₂)</option>
                </select>
              </div>
              <div class="bgs-field">
                <label class="bgs-label">{{ t('bgSubtract.ionBgAfter') }}</label>
                <select v-model="ionBgAfter" class="bgs-select">
                  <option value="Ionchamber0">Ionchamber0 (I₀)</option>
                  <option value="Ionchamber1">Ionchamber1 (I₁)</option>
                  <option value="Ionchamber2">Ionchamber2 (I₂)</option>
                </select>
              </div>
            </div>
            <div v-if="ionchamberDualInvalid" class="bgs-match-warning">
              ⚠ {{ t('bgSubtract.ionDualInvalid') }}
            </div>
            <p class="bgs-ion-hint">{{ t('bgSubtract.ionFormulaHint') }}</p>
          </template>

          <!-- Ionchamber method selector / 电离室计算方法 -->
          <div class="bgs-field">
            <label class="bgs-label">{{ t('bgSubtract.ionchamberMethod') }}</label>
            <select v-model="ionchamberMethod" class="bgs-select">
              <option value="median">{{ t('bgSubtract.methodMedian') }}</option>
              <option value="mean">{{ t('bgSubtract.methodMean') }}</option>
              <option value="trimmed_mean">{{ t('bgSubtract.methodTrimmedMean') }}</option>
            </select>
          </div>

          <!-- Match threshold slider / 匹配阈值滑块 -->
          <div class="bgs-field">
            <label class="bgs-label">
              {{ t('bgSubtract.matchThreshold') }}: {{ minScore.toFixed(2) }}
            </label>
            <input
              v-model.number="minScore"
              type="range"
              class="bgs-slider"
              min="0"
              max="1"
              step="0.05"
            />
          </div>

          <!-- Regex pattern / 正则表达式 -->
          <div class="bgs-field">
            <label class="bgs-label">{{ t('bgSubtract.matchRegex') }}</label>
            <input
              v-model="regexPattern"
              type="text"
              class="bgs-input"
              :placeholder="t('bgSubtract.matchRegexHint')"
            />
          </div>

          <button
            type="button"
            class="bgs-btn"
            :disabled="!canMatchIonchamber"
            :data-testid="testIds.bgIonMatchBtn"
            @click="handleMatchIonchamber"
          >
            {{ matchingIonchamber ? t('bgSubtract.matching') : t('bgSubtract.matchBtn') }}
          </button>

          <!-- Match results table / 匹配结果表（可滚动） -->
          <div
            v-if="ionchamberMatches.length > 0"
            class="bgs-match-table-wrap"
            :data-testid="testIds.bgIonResultTable"
          >
            <!-- Warning if no background ionchamber provided / 如果没有提供背景电离室文件 -->
            <div v-if="!bgIonchamberPath" class="bgs-match-warning">
              ⚠ {{ t('bgSubtract.noBgIonchamberWarning') }}
            </div>
            <table class="bgs-match-table">
              <thead>
                <tr>
                  <th>{{ t('bgSubtract.matchColFile') }}</th>
                  <th>{{ t('bgSubtract.matchColIon') }}</th>
                  <th>{{ t('bgSubtract.matchColScore') }}</th>
                  <th>{{ t('bgSubtract.matchColTrans') }}</th>
                  <th>{{ t('bgSubtract.matchColNote') }}</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="m in ionchamberMatches" :key="m.data_file">
                  <td :title="m.data_file">{{ extractFileName(m.data_file) }}</td>
                  <td>{{ m.matched_ion ?? '—' }}</td>
                  <td
                    :class="{ 'bgs-warn-cell': typeof m.score === 'number' && m.score < 0.8 }"
                    :title="m.method"
                  >{{ typeof m.score === 'number' ? m.score.toFixed(3) : '—' }}</td>
                  <td>{{ typeof m.transmission === 'number' ? (m.transmission * 100).toFixed(2) + '%' : '—' }}</td>
                  <td :class="{ 'bgs-error-cell': m.error, 'bgs-warn-cell': !m.error && ionMatchWarn(m) }">{{ ionMatchNote(m) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </Teleport>

    <!-- Per-file transmission popover — one table for BOTH single and batch
         modes; values written by the log / ionchamber matches are visible and
         editable here. / 逐文件透过率小浮窗——单文件与批量模式共用一张表；
         日志/电离室匹配写入的值在此可见可改。 -->
    <Teleport to="body">
      <div
        v-if="perFilePopoverOpen"
        class="bgs-popover-backdrop"
        @click.self="closePerFilePopover"
      >
        <div
          ref="perFilePanelEl"
          class="bgs-popover"
          :data-testid="testIds.bgPerFilePopover"
          role="dialog"
          aria-modal="true"
          tabindex="-1"
          @keydown.esc="closePerFilePopover"
        >
          <div class="bgs-popover-header">
            <h3 class="bgs-popover-title">{{ t('bgSubtract.transPerFile') }}</h3>
            <button
              type="button"
              class="bgs-popover-close"
              title="Esc"
              @click="closePerFilePopover"
            >✕</button>
          </div>

          <div class="bgs-popover-toolbar">
            <span class="bgs-file-summary">
              {{ t('bgSubtract.perFileSetCount', {
                set: perFileSetCount,
                total: currentSamplePaths.length,
              }) }}
            </span>
          </div>

          <div v-if="currentSamplePaths.length > 0" class="bgs-match-table-wrap">
            <table class="bgs-match-table">
              <thead>
                <tr>
                  <th>{{ t('bgSubtract.matchColFile') }}</th>
                  <th>{{ t('bgSubtract.perFileColTrans') }}</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="fp in currentSamplePaths" :key="fp">
                  <td :title="fp">{{ extractFileName(fp) }}</td>
                  <td>
                    <NumberField
                      :model-value="perFileTransmissions[fp] ?? null"
                      class="bgs-input bgs-input-tiny"
                      min="0"
                      max="100"
                      step="0.1"
                      placeholder="%"
                      :data-testid="testIds.bgPerFileInput"
                      @update:model-value="(v) => { if (v != null) { perFileTransmissions[fp] = v; perFileAutoFilled.delete(fp) } }"
                    />
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <p v-else class="bgs-file-summary bgs-file-summary--muted">
            {{ t('bgSubtract.noFilesSelected') }}
          </p>

          <div class="bgs-popover-footer">
            <button
              type="button"
              class="bgs-btn bgs-btn--primary"
              :data-testid="testIds.bgPerFileDone"
              @click="closePerFilePopover"
            >
              {{ t('bgSubtract.perFileDone') }}
            </button>
          </div>
        </div>
      </div>
    </Teleport>
  </section>
</template>

<script setup lang="ts">
/**
 * BgSubtractView.vue — 背景减除页面
 * Background subtraction page: single/batch processing with ionchamber matching,
 * multi-file selection, folder scanning, and image display controls.
 */
import { ref, computed, watch, onUnmounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { useToast } from '@/lib/toast'
import { useTransport } from '@/lib/transport'
import { clearWorkspace, reportWorkspace } from '@/lib/workspace-state'
import { testIds } from '@/lib/testIds'
import type { TaskBinaryPayload } from '@/lib/transport'
import { createImportDropZone, extensionsFromFilters } from '@/lib/fileDrop'
import { COLORMAP_PRESETS } from '@/lib/chart-utils'

import FileDialogButton from '@/components/business/FileDialogButton.vue'
import RemotePickerButton from '@/components/business/RemotePickerButton.vue'
import ServerPickerButton from '@/components/business/ServerPickerButton.vue'
import TaskProgressBar from '@/components/business/TaskProgressBar.vue'
import NumberField from '@/components/common/NumberField.vue'
import ResultSummary from '@/components/business/ResultSummary.vue'
import type { ResultSummaryData } from '@/components/business/ResultSummary.vue'
import ThumbnailStrip from '@/components/business/ThumbnailStrip.vue'
import type { ThumbnailItem } from '@/components/business/ThumbnailStrip.vue'
import ImagePreview from '@/components/charts/ImagePreview.vue'

// === Type definitions / 类型定义 ===

interface IonchamberMatch {
  data_file: string
  matched_ion: string | null
  score?: number
  method?: string
  transmission?: number
  note?: string
  error?: string
  transmission_computed?: boolean
}

/** One row of the transmission-file match table (basename match, case-insensitive).
 *  透过率文件匹配表的一行（按文件名匹配，大小写不敏感）。 */
interface TransmissionFileMatch {
  data_file: string
  matched_file: string | null
  transmission: number | null
  note?: string
}

/** One position entry of the transmission log ("计算文件", formats A/B).
 *  Fields arrive incrementally from the backend — every one is tolerated
 *  missing (key falls back to the numeric position).
 *  透过率日志（计算文件，A/B 两种格式）的一条位置条目。后端字段按渐进
 *  方式补齐——每个字段都做缺失容错（key 缺失回退数字位置号）。 */
interface TransLogEntry {
  key?: string
  position?: number | null
  label?: string
  counter_value?: number | null
  transmission_pct?: number | null
  timestamp?: string | null
  data_file?: string | null
  line?: number
}

/** `data.parse` of transmission_log_parse. / transmission_log_parse 的
 *  ``data.parse`` 返回段。 */
interface TransLogParse {
  format?: 'A' | 'B'
  counters?: string[]
  counter?: string | null
  reference_position?: number | null
  warnings?: string[]
  positions?: TransLogEntry[]
}

interface BatchResult {
  success_count: number
  failed_count: number
  failed_files: string[]
  /** Absolute paths of exported files (web mode downloads these). */
  output_files?: string[]
  output_dir: string
  elapsed: number
}

interface PreviewStats {
  min: number
  max: number
  mean: number
  shape?: [number, number]
}

type PageState = 'idle' | 'running' | 'done' | 'error'
type Mode = 'single' | 'batch'
type TransmissionSource = 'manual' | 'per-file' | 'ionchamber' | 'file' | 'log'
type ImportMode = 'replace' | 'append'

// === Composables / 组合函数 ===

const { t } = useI18n()
const toast = useToast()
const transport = useTransport()

// === Colormap options / 色图选项 ===

const colormapOptions = [
  'smooth_WAXS_foxtrot',
  'smooth_WAXS_fit2D',
  ...Object.keys(COLORMAP_PRESETS).filter(k => k !== 'foxtrot' && k !== 'fit2d'),
] as string[]

// === Mode & state / 模式与状态 ===

const mode = ref<Mode>('single')
const state = ref<PageState>('idle')
const taskId = ref<string | null>(null)
const progress = ref(0)
const progressMessage = ref<string | null>(null)
const errorMessage = ref('')

// === File selection / 文件选择 ===

const samplePaths = ref<string[]>([])
const bgPath = ref<string | null>(null)
const sampleFolder = ref<string | null>(null)
const importMode = ref<ImportMode>('replace')
const currentSampleIndex = ref(0)
const batchFolderFiles = ref<string[]>([])

const dataFileFilters = [
  { name: 'Detector Images', extensions: ['edf', 'tif', 'tiff', 'h5', 'hdf5'] },
]

// === Ionchamber / 电离室 ===

const ionchamberFolder = ref<string | null>(null)
const bgIonchamberPath = ref<string | null>(null)
const ionchamberMatches = ref<IonchamberMatch[]>([])
/** True once match results were backfilled into perFileTransmissions, so the
 *  run can refuse files that are not covered. / 匹配结果是否已回填逐文件
 *  透射率——用于拒绝未被覆盖的文件，避免静默按 100% 扣除。 */
const ionchamberBackfilled = ref(false)
const manualTransmission = ref(100)
const perFileTransmissions = ref<Record<string, number>>({})
/** Paths whose perFileTransmissions value is still an untouched auto-filled
 *  default (see applySampleFilePaths). Any explicit write removes the path
 *  from this set so the coverage guard can tell a real value from a silent
 *  fallback. / 仍为「未经明确写入的自动预填默认值」的路径；任何明确写入
 *  都会把路径移出集合，让覆盖度守卫能区分真实赋值与静默回退。 */
const perFileAutoFilled = ref(new Set<string>())
const transmissionSource = ref<TransmissionSource>('manual')
const matchingIonchamber = ref(false)
const minScore = ref(0.4)
const regexPattern = ref('')
const ionchamberChannel = ref('Ionchamber0')
const ionchamberMethod = ref<'median' | 'mean' | 'trimmed_mean'>('median')
/** Transmission calculation mode: single channel ratio or the before/after
 *  pair formula T = (sample_after/sample_before)·(bg_before/bg_after)
 *  (corrected 2026-11-06 — the 2026-11-04 first version was its reciprocal).
 *  / 透射率计算模式：单通道比值，或前后通道公式 T = 样品后/样品前 × 背景前/
 *  背景后（2026-11-06 用户指正后修正——2026-11-04 首版恰为其倒数）。 */
const ionchamberMode = ref<'single' | 'dual'>('single')
const ionSampleBefore = ref('Ionchamber0')
const ionSampleAfter = ref('Ionchamber1')
const ionBgBefore = ref('Ionchamber0')
const ionBgAfter = ref('Ionchamber1')
/** Before/after channels must differ or the formula degenerates to 100%.
 *  前后通道必须不同，否则公式恒为 100%。 */
const ionchamberDualInvalid = computed(() =>
  ionchamberMode.value === 'dual'
  && (ionSampleBefore.value === ionSampleAfter.value
    || ionBgBefore.value === ionBgAfter.value))

// === Transmission file (CSV/JSON from the transmission page) / 透过率文件 ===

const transmissionFile = ref<string | null>(null)
const transmissionMatches = ref<TransmissionFileMatch[]>([])
const matchingTransmissionFile = ref(false)
const transmissionFileFilters = [
  { name: 'Transmission Files', extensions: ['csv', 'json'] },
  { name: 'All Files', extensions: ['*'] },
]

// === Transmission log popover ("计算文件", formats A/B) /
// === 透过率日志浮窗（计算文件，A/B 两种格式）===

/** Per-round participation cap. / 单轮参与的文件数上限。 */
const TRANSMISSION_LOG_ROW_LIMIT = 50

const transLogPopoverOpen = ref(false)
/** Raw log text — re-sent verbatim on counter/reference changes so the
 *  backend never re-reads a file. / 日志原文——换计数器/参考位置时原样
 *  重发，后端不重新读文件。 */
const transLogLogText = ref('')
const transLogFileName = ref('')
const transLogParsing = ref(false)
const transLogFormat = ref<'auto' | 'A' | 'B'>('auto')
/** Selected counter ('' = backend default). / 选中的计数器（'' = 后端默认）。 */
const transLogCounter = ref('')
/** Entry key of the reference position ('' = none yet). / 参考位置的条目
 *  键（'' = 尚未选择）。 */
const transLogRefKey = ref('')
const transLogParseData = ref<TransLogParse | null>(null)
const transLogEntries = ref<TransLogEntry[]>([])
const transLogTransmissions = ref<Record<string, number | null>>({})
const transLogWarnings = ref<string[]>([])
/** Per-file matching state keyed by sample path:
 *  RowAssign → entry key ('' = unmatched), RowManual → manual % text,
 *  RowChecked → participates in this round.
 *  按样品路径存放的逐行匹配状态：RowAssign → 条目键（'' = 未匹配）、
 *  RowManual → 手输百分比文本、RowChecked → 是否参与本轮。 */
const transLogRowAssign = ref<Record<string, string>>({})
const transLogRowManual = ref<Record<string, string>>({})
const transLogRowChecked = ref<Record<string, boolean>>({})
/** Paths this popover has written across ALL rounds — used to tell apart a
 *  value it owns from one typed elsewhere. Accumulated across rounds (see
 *  applyTransLog), never wholesale cleared. / 本浮窗历轮写入过的路径——用于
 *  区分「本浮窗写入的值」与其它来源的值；跨轮累积，不做整体清空。 */
const transLogAppliedPaths = ref<string[]>([])
/** Hidden file input element (desktop & web share the FileReader path).
 *  隐藏的文件输入元素（桌面与 web 共用 FileReader 路径）。 */
const transLogFileInput = ref<HTMLInputElement | null>(null)
/** Popover panel element — focused on open so Esc reaches the handler.
 *  浮窗面板元素——打开时聚焦，让 Esc 能命中处理函数。 */
const transLogPanelEl = ref<HTMLDivElement | null>(null)

/** Global Esc closes the popover while it is open. / 浮窗打开期间全局 Esc
 *  关闭浮窗。 */
function onTransLogKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape' && transLogPopoverOpen.value) {
    closeTransLogPopover()
  }
}

// === Ionchamber & per-file popovers / 电离室与逐文件浮窗 ===

const ionPopoverOpen = ref(false)
const ionPanelEl = ref<HTMLDivElement | null>(null)
const perFilePopoverOpen = ref(false)
const perFilePanelEl = ref<HTMLDivElement | null>(null)

function onIonKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape' && ionPopoverOpen.value) closeIonPopover()
}

/** Open the ionchamber popover (backdrop / ✕ / Esc share the log-popover
 *  pattern). Only one popover is open at a time.
 *  / 打开电离室浮窗（遮罩/✕/Esc 与日志浮窗同款），同一时刻只开一个浮窗。 */
function openIonPopover(): void {
  if (ionPopoverOpen.value) return
  closeTransLogPopover()
  closePerFilePopover()
  ionPopoverOpen.value = true
  window.addEventListener('keydown', onIonKeydown)
  requestAnimationFrame(() => ionPanelEl.value?.focus())
}

function closeIonPopover(): void {
  if (!ionPopoverOpen.value) return
  ionPopoverOpen.value = false
  window.removeEventListener('keydown', onIonKeydown)
}

function onPerFileKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape' && perFilePopoverOpen.value) closePerFilePopover()
}

/** Open the per-file popover. Bounded by the existing per-file cap: the
 *  radio itself is disabled above PER_FILE_TRANSMISSION_LIMIT, so this is a
 *  safety net only. / 打开逐文件浮窗；沿用既有上限（超限单选已禁用，此处
 *  仅作兜底）。 */
function openPerFilePopover(): void {
  if (tooManyFilesForPerFile.value || perFilePopoverOpen.value) return
  closeTransLogPopover()
  closeIonPopover()
  perFilePopoverOpen.value = true
  window.addEventListener('keydown', onPerFileKeydown)
  requestAnimationFrame(() => perFilePanelEl.value?.focus())
}

function closePerFilePopover(): void {
  if (!perFilePopoverOpen.value) return
  perFilePopoverOpen.value = false
  window.removeEventListener('keydown', onPerFileKeydown)
}

// === Display settings / 显示设置 ===

const colormap = ref('smooth_WAXS_foxtrot')
const useLog = ref(false)
const climMode = ref<'auto' | 'manual'>('auto')
const climMin = ref(0)
const climMax = ref(1)

// Debounce timer for contrast changes / 对比度变化防抖定时器
let contrastDebounceTimer: ReturnType<typeof setTimeout> | null = null

// === Preview / 预览 ===

// Per-panel preview data / 每栏独立预览数据
const samplePreviewUrl = ref<string | null>(null)
const samplePreviewStats = ref<PreviewStats | null>(null)
const samplePreviewLoading = ref(false)
const bgPreviewUrl = ref<string | null>(null)
const bgPreviewStats = ref<PreviewStats | null>(null)
const bgPreviewLoading = ref(false)
const resultPreviewUrl = ref<string | null>(null)
const resultPreviewStats = ref<PreviewStats | null>(null)
const resultPreviewLoading = ref(false)

// Thumbnail strip / 缩略图
const thumbnailItems = ref<ThumbnailItem[]>([])
const thumbnailsLoading = ref(false)

// === Batch result / 批量结果 ===

const batchResult = ref<BatchResult | null>(null)

// === Export / 导出 ===

const outputDir = ref<string | null>(null)
const outputFormat = ref<'h5' | 'edf' | 'tif'>('tif')

// === Cleanup functions / 清理函数 ===

let cleanupProgress: (() => void) | null = null
let cleanupResult: (() => void) | null = null
let cleanupError: (() => void) | null = null
let cleanupBinaryData: (() => void) | null = null

// === Computed / 计算属性 ===

const currentSamplePaths = computed(() => {
  if (mode.value === 'single') return samplePaths.value
  return batchFolderFiles.value
})

/** Number of match rows with a usable transmission. / 有可用透射率的匹配行数。 */
const matchedTransmissionCount = computed(() =>
  ionchamberMatches.value.filter(
    m => typeof m.transmission === 'number' && m.transmission > 0
  ).length
)

/** Current sample files WITH a usable per-file transmission — the per-file
 *  popover / sidebar headline. / 当前已有可用逐文件透过率的样品文件数——
 *  逐文件浮窗与侧栏摘要使用。 */
const perFileSetCount = computed(() =>
  currentSamplePaths.value.filter(fp => {
    const value = perFileTransmissions.value[fp]
    return typeof value === 'number' && value > 0
  }).length
)

/** Current sample files WITHOUT a usable per-file transmission — the
 *  ionchamber sidebar summary. / 当前尚无可用逐文件透过率的样品文件数——
 *  电离室侧栏摘要使用。 */
const ionUncoveredCount = computed(() =>
  currentSamplePaths.value.length - perFileSetCount.value
)

/** One-line sidebar summary: once ionchamber matches exist they dominate
 *  (matched / uncovered), otherwise per-file shows set / total; file / log /
 *  manual sources keep their own cards. / 侧栏单行摘要：有电离室匹配结果时
 *  显示「已匹配 / 未覆盖」，否则逐文件显示「已设置 / 共」；透过率文件、
 *  日志、手动来源仍由各自卡片/输入框表达。 */
const transmissionSummaryText = computed<string>(() => {
  if (currentSamplePaths.value.length === 0) return ''
  if (transmissionSource.value === 'ionchamber' || ionchamberMatches.value.length > 0) {
    return t('bgSubtract.ionSummary', {
      matched: matchedTransmissionCount.value,
      uncovered: ionUncoveredCount.value,
    })
  }
  if (transmissionSource.value === 'per-file') {
    return t('bgSubtract.perFileSetCount', {
      set: perFileSetCount.value,
      total: currentSamplePaths.value.length,
    })
  }
  return ''
})

/** Files in the current selection with no ionchamber transmission after a
 *  backfill. They must not silently run at T=1.0. / 回填后仍无电离室透射率
 *  的文件——不得静默按 T=1.0 扣除。 */
const ionchamberUncoveredCount = computed(() => {
  if (!ionchamberBackfilled.value) return 0
  // Only the per-file/ionchamber/log/file paths consume the matched values;
  // if the user deliberately switched to a manual global value that is an
  // explicit choice, not a silent fallback. The log and file sources are
  // included because their apply / transmission-file match also fills the
  // per-file map (and the radio may stay on 'log' or 'file' when the file
  // count exceeds PER_FILE_TRANSMISSION_LIMIT).
  // / 仅逐文件/电离室/日志/文件来源消费匹配值；用户主动改为手动全局值属于
  // 明确选择，不算静默回退。日志与透过率文件来源同样消费逐文件映射
  // （文件数超上限时单选会停留在 'log'/'file'），故一并纳入守卫。
  if (
    transmissionSource.value !== 'ionchamber'
    && transmissionSource.value !== 'per-file'
    && transmissionSource.value !== 'log'
    && transmissionSource.value !== 'file'
  ) {
    return 0
  }
  // Count against the actual per-file map so a value the user typed in the
  // per-file popover also clears the blocker. / 以逐文件映射为准，用户在
  // 逐文件浮窗手填的值同样能解除阻塞。
  return currentSamplePaths.value.filter(fp => {
    const value = perFileTransmissions.value[fp]
    return !(typeof value === 'number' && value > 0)
  }).length
})

const canSubtract = computed(() => {
  if (state.value === 'running') return false
  // Desktop requires an explicit output dir in BOTH modes: single-file runs
  // must also land on disk (the legacy single path computed a preview but
  // never saved — user report 2026-10-23 "subtracted but nothing exported").
  // Web mode has NO folder picker (browsers cannot browse the server), so
  // NEITHER mode requires one there: results are saved next to the uploaded
  // samples and auto-downloaded via /api/download (2026-11-04: batch used to
  // stay blocked on the missing output dir in web mode).
  // 桌面模式两种方式都要求显式输出目录：单文件执行同样要落盘（旧单文件
  // 路径只算不存，2026-10-23 用户报告"发生了扣除但不导出"的根因）。
  // web 模式没有目录选择器（浏览器无法浏览服务器目录），两种模式都不要求
  // 输出目录：结果保存到样品上传目录旁并经 /api/download 自动下载
  // （2026-11-04：批量此前在 web 下被缺失的输出目录卡死）。
  const requireOutDir = transport.isDesktop()
  const ionchamberReady = transmissionSource.value !== 'ionchamber'
    || matchedTransmissionCount.value > 0
  return currentSamplePaths.value.length > 0 && !!bgPath.value
    && (!requireOutDir || !!outputDir.value) && ionchamberReady
    && ionchamberUncoveredCount.value === 0
})

// Publish progress to the workspace-state bridge for the AI guided tour
// (Jev build); inert in the main build — no AI module is imported.
// 向状态桥上报进度供教学模式使用；主线构建中为惰性。
watch(
  [samplePaths, batchFolderFiles, bgPath, outputDir, state, canSubtract],
  () => {
    reportWorkspace('bg-subtract', {
      filesCount: currentSamplePaths.value.length,
      hasPoni: false,
      canRun: canSubtract.value,
      phase: state.value,
      extras: {
        hasBackground: Boolean(bgPath.value),
        hasOutputDir: Boolean(outputDir.value),
      },
    })
  },
  { immediate: true, deep: true }
)
onUnmounted(() => clearWorkspace('bg-subtract'))

const canMatchIonchamber = computed(() => {
  const hasFiles = mode.value === 'batch'
    ? batchFolderFiles.value.length > 0
    : samplePaths.value.length > 0
  // The background ionchamber file is required — without it the backend
  // cannot compute any transmission and now rejects the match explicitly.
  // 背景电离室文件为必需项——没有它后端算不出任何透射率（现在会明确拒绝）。
  return hasFiles && !!ionchamberFolder.value && !!bgIonchamberPath.value
    && !matchingIonchamber.value
    && !ionchamberDualInvalid.value
})

/** Human-readable list of what still blocks the run button. The button is
 *  disabled without these; showing the list keeps users from being stuck at
 *  an unexplained grey button. / 仍阻塞执行的条件清单，避免用户面对一个
 *  没有任何解释的灰色按钮。 */
const missingPrerequisites = computed<string[]>(() => {
  const items: string[] = []
  if (currentSamplePaths.value.length === 0) items.push(t('bgSubtract.reqSamples'))
  if (!bgPath.value) items.push(t('bgSubtract.reqBackground'))
  if (transport.isDesktop() && !outputDir.value) {
    items.push(t('bgSubtract.reqOutput'))
  }
  if (transmissionSource.value === 'ionchamber' && matchedTransmissionCount.value === 0) {
    items.push(t('bgSubtract.reqIonchamberMatch'))
  }
  if (ionchamberUncoveredCount.value > 0) {
    items.push(t('bgSubtract.reqIonchamberCoverage', {
      count: ionchamberUncoveredCount.value,
    }))
  }
  return items
})

/** Transmission-file matching: files present + a transmission file chosen.
 *  In batch mode a selected folder is enough — the backend scans it itself. */
const canMatchTransmissionFile = computed(() => {
  const hasFiles = mode.value === 'batch'
    ? !!sampleFolder.value || batchFolderFiles.value.length > 0
    : samplePaths.value.length > 0
  return hasFiles && !!transmissionFile.value && !matchingTransmissionFile.value
})

/** True when a match attempt produced no usable transmission at all. */
const allTransmissionUnmatched = computed(() =>
  transmissionMatches.value.length > 0
  && transmissionMatches.value.every(m => typeof m.transmission !== 'number')
)

// === Transmission log popover computeds & helpers /
// === 透过率日志浮窗的计算属性与辅助函数 ===

/** Sample files currently loaded — the popover's match rows.
 *  当前已载入的样品文件——浮窗匹配表的行。 */
const transLogRows = computed<string[]>(() => currentSamplePaths.value)

/** Stable entry key with the documented fallback. / 稳定条目键（含约定回退）。 */
function entryKey(entry: TransLogEntry): string {
  if (typeof entry.key === 'string' && entry.key !== '') return entry.key
  return String(entry.position ?? '')
}

/** Available counters from the last parse. / 最近一次解析给出的计数器列表。 */
const transLogCounters = computed<string[]>(() =>
  transLogParseData.value?.counters ?? []
)

/** Checked row count for this round. / 本轮勾选的行数。 */
const transLogCheckedCount = computed(() =>
  transLogRows.value.filter(fp => transLogRowChecked.value[fp] === true).length
)

/** Card summary "matched N · unmatched M" — shown once a parse exists.
 *  Both numbers come from the actual per-file map: matched = current sample
 *  files that HAVE a per-file transmission, M = those that have none (the
 *  same coverage the run guard enforces), not the per-round position
 *  assignment state.
 *  卡片摘要「已匹配 N · 未匹配 M」——解析完成后显示；两者均以实际逐文件
 *  映射为准：matched = 当前已有逐文件透过率的样品文件，M = 尚无逐文件
 *  透过率的数量（与执行守卫同一口径），而非单轮的位置指派状态。 */
const transLogSummaryText = computed<string>(() => {
  if (transLogEntries.value.length === 0 || transLogRows.value.length === 0) {
    return ''
  }
  // "Matched" = files with an EXPLICIT per-file transmission; untouched
  // auto-filled defaults do NOT count. / 「已匹配」= 有明确逐文件透过率的
  // 文件；未经改动的预填默认值不计入。
  const matched = transLogRows.value.filter(fp => hasExplicitTransmission(fp)).length
  return t('bgSubtract.transLogSummary', {
    matched,
    unmatched: transLogRows.value.length - matched,
  })
})

/** Select-option / row label for one entry: 「位置 N · 计数 ·（时间）」;
 *  non-numeric entries show their label instead of the position.
 *  条目的下拉/行内文案：「位置 N · 计数 ·（时间）」；非数字条目显示其
 *  标签。 */
function transLogEntryLabel(entry: TransLogEntry): string {
  const parts: string[] = []
  if (typeof entry.label === 'string' && entry.label !== '') {
    parts.push(entry.label)
  } else if (typeof entry.position === 'number') {
    parts.push(`${t('bgSubtract.transLogColPosition')} ${entry.position}`)
  } else {
    parts.push('—')
  }
  if (typeof entry.counter_value === 'number') {
    parts.push(formatSci(entry.counter_value))
  }
  if (typeof entry.timestamp === 'string' && entry.timestamp !== '') {
    parts.push(`(${entry.timestamp})`)
  }
  return parts.join(' · ')
}

/** Transmission preview (percent) of the row's CURRENTLY assigned entry —
 *  read-only; null hides the number.
 *  该行当前所指条目的透过率预览（百分比）——只读；null 时不显示数字。 */
function transLogPreviewPct(fp: string): number | null {
  const key = transLogRowAssign.value[fp]
  if (!key) return null
  const value = transLogTransmissions.value[key]
  return typeof value === 'number' ? value : null
}

/** Manual input validity: empty (untouched) is fine, anything else must be
 *  a number within 0–100. / 手输有效性：留空（未填）允许；非空必须是
 *  0–100 之间的数字。 */
function transLogManualInvalid(fp: string): boolean {
  const raw = transLogRowManual.value[fp]
  if (raw == null || raw.trim() === '') return false
  const value = Number(raw)
  return !Number.isFinite(value) || value < 0 || value > 100
}

/** Row checkbox toggle (bounded by the per-round limit).
 *  行勾选切换（受单轮上限约束）。 */
function onTransLogRowChecked(fp: string, event: Event): void {
  const checked = (event.target as HTMLInputElement).checked
  if (checked && transLogCheckedCount.value >= TRANSMISSION_LOG_ROW_LIMIT) {
    // Template already disables this case; guard again for safety.
    // 模板已禁用该情形，这里再兜底一次。
    ;(event.target as HTMLInputElement).checked = false
    return
  }
  transLogRowChecked.value = { ...transLogRowChecked.value, [fp]: checked }
}

/** Position dropdown change — selecting a position CLEARS the manual value
 *  (they are mutually exclusive sources for one row).
 *  位置下拉变化——选中位置即清除手输值（两者对一行互斥）。 */
function onTransLogAssign(fp: string, event: Event): void {
  const key = (event.target as HTMLSelectElement).value
  transLogRowAssign.value = { ...transLogRowAssign.value, [fp]: key }
  if (key) {
    const manual = { ...transLogRowManual.value }
    delete manual[fp]
    transLogRowManual.value = manual
  }
}

/** Manual input change — typing a value CLEARS the position assignment.
 *  手输变化——输入即清除位置指派。 */
function onTransLogManualInput(fp: string, event: Event): void {
  const raw = (event.target as HTMLInputElement).value
  transLogRowManual.value = { ...transLogRowManual.value, [fp]: raw }
  if (raw.trim() !== '') {
    const assign = { ...transLogRowAssign.value }
    delete assign[fp]
    transLogRowAssign.value = assign
  }
}

// Per-file transmission cap (user request 2026-10-13: raised 10 → 100). The
// UI keeps the per-file inputs for up to 100 sample images; beyond that the
// radio is disabled AND the user is explicitly told (visible warning + toast
// on the forced switch) instead of the option silently greying out — the
// previous behaviour read as "the feature disappeared" after importing many
// images. / 逐文件透过率上限（2026-10-13 用户要求：10 → 100）。≤100 张仍可
// 逐文件设置；超出时禁用单选并明确告知（警示条 + 强切时的 toast），而非像
// 从前那样选项悄悄变灰——用户导入多图后误以为功能丢失。
const PER_FILE_TRANSMISSION_LIMIT = 100
const tooManyFilesForPerFile = computed(() => currentSamplePaths.value.length > PER_FILE_TRANSMISSION_LIMIT)

const batchResultSummary = computed<ResultSummaryData | null>(() => {
  if (!batchResult.value) return null
  return {
    total: batchResult.value.success_count + batchResult.value.failed_count,
    success: batchResult.value.success_count,
    failed: batchResult.value.failed_count,
    elapsed: batchResult.value.elapsed,
  }
})

// === Watchers / 监听器 ===

// Reload preview when contrast settings change (debounced to prevent bounce)
// 对比度设置变化时重新加载预览（防抖以避免值弹回）
let suppressContrastReload = false

watch([climMode, climMin, climMax, useLog], () => {
  if (suppressContrastReload) return
  // Skip if values are invalid (e.g. user is mid-typing) / 跳过无效值
  if (climMode.value === 'manual') {
    if (!Number.isFinite(climMin.value) || !Number.isFinite(climMax.value)) return
  }
  // Debounce: wait for user to finish typing / 防抖：等待用户输入完毕
  if (contrastDebounceTimer) clearTimeout(contrastDebounceTimer)
  contrastDebounceTimer = setTimeout(() => {
    contrastDebounceTimer = null
    if (state.value === 'idle') {
      reloadAllPreviews()
    }
  }, 400)
})

watch(sampleFolder, (folder) => {
  batchFolderFiles.value = []
  currentSampleIndex.value = 0
  if (folder) {
    void scanFolder(folder)
  }
})

// Reload panels when current sample index changes / 样品索引变化时重新加载面板
watch(currentSampleIndex, () => {
  if (currentSamplePaths.value.length > 0) {
    loadSamplePanel()
    if (resultPreviewUrl.value || state.value === 'done') {
      loadResultPanel()
    }
  }
})

// Auto-load background panel when bgPath changes / 背景文件变化时自动加载
watch(bgPath, (newPath) => {
  if (newPath) {
    loadBgPanel()
  } else {
    if (bgPreviewUrl.value?.startsWith('blob:')) URL.revokeObjectURL(bgPreviewUrl.value)
    bgPreviewUrl.value = null
    bgPreviewStats.value = null
  }
})

// Force switch away from per-file when over the limit — WITH a toast, so the
// forced fallback is never silent (user request 2026-10-13: 超出数量请告知用户).
// 超出逐文件上限时强制切回统一模式——附 toast 提示，绝不静默切换。
watch(tooManyFilesForPerFile, (tooMany) => {
  if (tooMany && transmissionSource.value === 'per-file') {
    transmissionSource.value = 'manual'
    toast.push({
      title: t('bgSubtract.title'),
      message: t('bgSubtract.tooManyFilesWarning', { limit: PER_FILE_TRANSMISSION_LIMIT }),
      tone: 'warning',
    })
  }
})

// === Helpers / 辅助函数 ===

/** Note cell for an ionchamber match row: error, backend note, method badge
 *  for continuous-scan fallbacks, and a >100% transmission hint.
 *  电离室匹配行的备注列：错误 / 后端备注 / 就近与时间窗方法标记 / 超 100% 提示。 */
function ionMatchNote(m: IonchamberMatch): string {
  const parts: string[] = []
  if (m.error) parts.push(m.error)
  else if (m.note) parts.push(m.note)
  else if (m.method === 'time_window') parts.push(t('bgSubtract.ionMethodTimeWindow'))
  else if (m.method === 'base_num_nearest') parts.push(t('bgSubtract.ionMethodNearest'))
  if (typeof m.transmission === 'number' && m.transmission > 1) {
    parts.push(t('bgSubtract.ionTransOverHint'))
  }
  return parts.join(' · ')
}

/** True when the row needs attention: weak name match or T over 100%.
 *  需要注意的行：弱命名匹配或透射率超 100%。 */
function ionMatchWarn(m: IonchamberMatch): boolean {
  return (typeof m.score === 'number' && m.score < 0.8)
    || (typeof m.transmission === 'number' && m.transmission > 1)
}

function extractFileName(filePath: string): string {
  const sep = filePath.includes('/') ? '/' : '\\'
  const parts = filePath.split(sep)
  return parts[parts.length - 1] || filePath
}

function formatSci(value: number): string {
  if (!Number.isFinite(value)) return '—'
  if (value === 0) return '0'
  return value.toExponential(3)
}

/** Scalar fallback: the first USABLE matched transmission (rows without a
 *  computed value must not shadow one that has it). / 标量回退：第一个真正
 *  算出的匹配透射率（无值行不得遮挡有值行）。 */
function getMatchedTransmission(): number {
  const computedMatch = ionchamberMatches.value.find(
    m => typeof m.transmission === 'number' && m.transmission > 0
  )
  if (computedMatch?.transmission) return computedMatch.transmission
  return manualTransmission.value / 100
}

/** Per-file map (ratios) built from matched ionchamber transmissions — sent
 *  with the run so the matched values take effect for every file, mirroring
 *  the transmission-file import flow. / 由电离室匹配结果构建的逐文件映射
 *  （小数比率），随执行一起发送，让匹配值对每个文件生效，与透过率文件导入
 *  流程一致。 */
function getMatchedTransmissions(): Record<string, number> {
  const result: Record<string, number> = {}
  for (const m of ionchamberMatches.value) {
    if (typeof m.transmission === 'number' && m.transmission > 0) {
      result[m.data_file] = m.transmission
    }
  }
  return result
}

function getPerFileTransmissions(): Record<string, number> {
  const result: Record<string, number> = {}
  for (const fp of currentSamplePaths.value) {
    const pct = perFileTransmissions.value[fp] ?? manualTransmission.value
    result[fp] = pct / 100  // convert % to ratio
  }
  return result
}

function getRenderSettingsParams(): Record<string, unknown> {
  const params: Record<string, unknown> = {
    cmap: colormap.value,
    use_log: useLog.value,
  }
  if (climMode.value === 'manual') {
    params.clim_min = climMin.value
    params.clim_max = climMax.value
  }
  return params
}

/** True only when the file has an EXPLICIT per-file transmission (a real
 *  value, not an untouched auto-filled default). / 仅当文件有「明确」逐文件
 *  透过率（真实赋值，而非未改动的自动预填默认值）时为真。 */
function hasExplicitTransmission(fp: string): boolean {
  const value = perFileTransmissions.value[fp]
  return typeof value === 'number' && value > 0
    && !perFileAutoFilled.value.has(fp)
}

/** After a match takes effect, drop the still-untouched auto-filled defaults
 *  from the current sample files so the coverage guard lists them instead of
 *  silently subtracting at T=1. / 匹配生效后，清除当前样品文件里仍未改动的
 *  预填默认值，让覆盖度守卫把它们列出，而不是静默按 T=1 扣除。 */
function dropUntouchedPrefills(): void {
  for (const fp of currentSamplePaths.value) {
    if (perFileAutoFilled.value.has(fp)) {
      delete perFileTransmissions.value[fp]
      perFileAutoFilled.value.delete(fp)
    }
  }
}

function removeSampleFile(index: number): void {
  const fp = samplePaths.value[index]
  samplePaths.value.splice(index, 1)
  if (fp) {
    delete perFileTransmissions.value[fp]
    perFileAutoFilled.value.delete(fp)
  }
  if (currentSampleIndex.value >= samplePaths.value.length) {
    currentSampleIndex.value = Math.max(0, samplePaths.value.length - 1)
  }
}

// === Multi-file selection / 多文件选择 ===

/** Apply a batch of sample file paths honoring the replace/append import mode. */
function applySampleFilePaths(paths: string[]): void {
  let toPrefill: string[]
  if (importMode.value === 'append') {
    const existingSet = new Set(samplePaths.value)
    const newFiles = paths.filter(p => !existingSet.has(p))
    samplePaths.value = [...samplePaths.value, ...newFiles]
    toPrefill = newFiles  // only genuinely new files get a default / 仅新文件预填
  } else {
    samplePaths.value = paths
    currentSampleIndex.value = 0
    // Replace mode: keep per-file values and the auto-fill tracking set in
    // sync with the new selection, so a stale default cannot later be
    // mistaken for an explicit value. / replace 模式：同步逐文件值与集合，
    // 避免过期默认值日后被误认为明确赋值。
    const kept = new Set(paths)
    for (const p of Object.keys(perFileTransmissions.value)) {
      if (!kept.has(p)) delete perFileTransmissions.value[p]
    }
    for (const p of [...perFileAutoFilled.value]) {
      if (!kept.has(p)) perFileAutoFilled.value.delete(p)
    }
    toPrefill = paths
  }
  // Initialize per-file transmission defaults / 初始化逐文件透射率默认值
  for (const p of toPrefill) {
    if (perFileTransmissions.value[p] === undefined) {
      perFileTransmissions.value[p] = manualTransmission.value  // copy current manual value as default
      perFileAutoFilled.value.add(p)  // 登记为未经明确写入的预填默认值
    }
  }
  // Load sample panel after file selection / 选择文件后加载样品面板
  if (samplePaths.value.length > 0) {
    loadSamplePanel()
    generateThumbnails()
  }
}

async function handleChooseSampleFiles(): Promise<void> {
  const result = await transport.selectFiles({
    filters: dataFileFilters,
    multiSelections: true,
  })
  if (!result) return
  applySampleFilePaths(Array.isArray(result) ? result : [result])
}

/**
 * Web-mode batch source picker (2026-11-04): with no server-side folder
 * picker available, the batch list is filled by a multi-file selection. The
 * run then sends ``data_files`` and the backend writes each result next to
 * its source file.
 * web 模式的批量来源选择（2026-11-04）：没有服务器端目录选择器，批量列表
 * 改由多选文件填充；执行时发送 data_files，后端把结果写到各源文件旁。
 */
async function handleChooseBatchFiles(): Promise<void> {
  const result = await transport.selectFiles({
    filters: dataFileFilters,
    multiSelections: true,
  })
  if (!result) return
  batchFolderFiles.value = Array.isArray(result) ? result : [result]
  currentSampleIndex.value = 0
  if (batchFolderFiles.value.length > 0) {
    loadSamplePanel()
    generateThumbnails()
  }
}

// Drag & drop onto the sample file area mirrors the select-files button.
// (Dropping a folder routes through the batch-mode folder scan only in
// desktop mode; in web mode a toast explains folders are unsupported.)
const fileDrop = createImportDropZone({
  transport,
  extensions: () => extensionsFromFilters(dataFileFilters),
  onFiles: (paths) => applySampleFilePaths(paths),
  onFolder: (folder) => {
    // Single mode has no folder list UI — switch into it like the batch picker.
    mode.value = 'batch'
    sampleFolder.value = folder
  },
})

// === Folder scanning / 文件夹扫描 ===

async function scanFolder(folder: string): Promise<void> {
  try {
    const response = await transport.submitTask('bg_subtract', {
      action: 'scan_folder',
      folder,
    })
    const unsubResult = transport.onTaskResult(response.taskId, (payload) => {
      const data = payload.data as { files: string[]; count: number }
      batchFolderFiles.value = data.files ?? []
      currentSampleIndex.value = 0
      if (batchFolderFiles.value.length > 0) {
        loadSamplePanel()
        generateThumbnails()
      }
      unsubResult()
      unsubError()
    })
    const unsubError = transport.onTaskError(response.taskId, (payload) => {
      toast.push({
        title: t('bgSubtract.errorTitle'),
        message: payload.error,
        tone: 'error',
      })
      unsubResult()
      unsubError()
    })
  } catch (err) {
    toast.push({
      title: t('bgSubtract.errorTitle'),
      message: err instanceof Error ? err.message : String(err),
      tone: 'error',
    })
  }
}

// === Ionchamber matching / 电离室匹配 ===

async function handleMatchIonchamber(): Promise<void> {
  const files = currentSamplePaths.value
  if (files.length === 0 || !ionchamberFolder.value) return
  if (!bgIonchamberPath.value) {
    toast.push({
      title: t('bgSubtract.errorTitle'),
      message: t('bgSubtract.errorNoBgIonchamber'),
      tone: 'error',
    })
    return
  }
  if (ionchamberDualInvalid.value) {
    toast.push({
      title: t('bgSubtract.errorTitle'),
      message: t('bgSubtract.ionDualInvalid'),
      tone: 'error',
    })
    return
  }

  matchingIonchamber.value = true
  // Drop values from the previous match so a re-match cannot leave stale
  // transmissions behind for files the new match does not cover.
  // 清除上一次匹配回填的值，避免重新匹配后遗留过期透射率。
  for (const m of ionchamberMatches.value) {
    delete perFileTransmissions.value[m.data_file]
    perFileAutoFilled.value.delete(m.data_file)
  }
  ionchamberBackfilled.value = false
  ionchamberMatches.value = []

  try {
    // Web batch mode has no folder path — send the selected files instead.
    // web 批量模式没有文件夹路径——改发选中的文件列表。
    const batchOnWeb = mode.value === 'batch' && !transport.isDesktop()
    const response = await transport.submitTask('bg_subtract', {
      action: 'ionchamber_match',
      sample_folder: mode.value === 'batch' && !batchOnWeb ? sampleFolder.value : undefined,
      data_files: mode.value === 'single'
        ? [...files]
        : (batchOnWeb ? [...batchFolderFiles.value] : undefined),
      ionchamber_folder: ionchamberFolder.value,
      bg_ionchamber_path: bgIonchamberPath.value || undefined,
      ionchamber_channel: ionchamberChannel.value,
      ionchamber_method: ionchamberMethod.value,
      ionchamber_mode: ionchamberMode.value,
      ionchamber_sample_before: ionSampleBefore.value,
      ionchamber_sample_after: ionSampleAfter.value,
      ionchamber_bg_before: ionBgBefore.value,
      ionchamber_bg_after: ionBgAfter.value,
      min_score: minScore.value,
      regex_pattern: regexPattern.value || undefined,
    })

    const unsubResult = transport.onTaskResult(response.taskId, (payload) => {
      const data = payload.data as { matches?: IonchamberMatch[] }
      const matches = Array.isArray(data.matches) ? data.matches : []
      ionchamberMatches.value = matches
      matchingIonchamber.value = false

      // Backfill the per-file transmission map exactly like the
      // transmission-file import does: the matched values are what the run
      // consumes, and switching to per-file makes them visible/editable.
      // Rows without a value must not inherit a stale value from an earlier
      // match. / 与透过率文件导入一致：把匹配值回填到逐文件映射并切源，
      // 执行时按这些值扣除；未算出值的行清掉旧值，避免张冠李戴。
      let matched = 0
      let missing = 0
      for (const m of matches) {
        if (typeof m.transmission === 'number' && m.transmission > 0) {
          // Round to 4 decimals of a percent (same rationale as the
          // transmission-file flow: full-float ratios overflow the input).
          // 百分比保留 4 位小数（与透过率文件流程一致）。
          perFileTransmissions.value[m.data_file] =
            Math.round(m.transmission * 100 * 1e4) / 1e4
          perFileAutoFilled.value.delete(m.data_file)  // 明确回填，注销预填登记
          matched += 1
        } else {
          delete perFileTransmissions.value[m.data_file]
          perFileAutoFilled.value.delete(m.data_file)
          missing += 1
        }
      }

      if (matched > 0) {
        // Drop untouched auto-filled defaults so the coverage guard lists the
        // files this match did not cover. / 清除未改动的预填默认值，让覆盖度
        // 守卫把本次未覆盖的文件列出。
        dropUntouchedPrefills()
        ionchamberBackfilled.value = true
        if (!tooManyFilesForPerFile.value) {
          transmissionSource.value = 'per-file'
        }
        toast.push({
          title: t('bgSubtract.ionchamber'),
          message: t('bgSubtract.ionchamberMatchApplied', { matched, missing }),
          tone: missing > 0 ? 'warning' : 'success',
        })
        if (resultPreviewUrl.value || state.value === 'done') {
          loadResultPanel()
        }
      } else {
        toast.push({
          title: t('bgSubtract.errorTitle'),
          message: matches.length > 0
            ? t('bgSubtract.ionchamberNoTransmission')
            : t('bgSubtract.ionchamberNoMatch'),
          tone: 'error',
        })
      }

      unsubResult()
      unsubError()
    })

    const unsubError = transport.onTaskError(response.taskId, (payload) => {
      matchingIonchamber.value = false
      toast.push({
        title: t('bgSubtract.errorTitle'),
        message: payload.error,
        tone: 'error',
      })
      unsubResult()
      unsubError()
    })
  } catch (err) {
    matchingIonchamber.value = false
    toast.push({
      title: t('bgSubtract.errorTitle'),
      message: err instanceof Error ? err.message : String(err),
      tone: 'error',
    })
  }
}

// === Transmission file matching / 透过率文件匹配 ===

/**
 * Match the imported transmission CSV/JSON against the current data files by
 * basename (backend does the normalization), fill the per-file map, and switch
 * the source to per-file so the matched values take effect.
 * 按文件名把导入的透过率表与当前数据文件匹配（归一化在后端），填充逐文件
 * 透过率映射并切到“分别设置”来源，使匹配值生效。
 */
async function handleMatchTransmissionFile(): Promise<void> {
  if (!canMatchTransmissionFile.value) return

  matchingTransmissionFile.value = true
  transmissionMatches.value = []

  try {
    // Web batch mode has no folder path — send the selected files instead.
    // web 批量模式没有文件夹路径——改发选中的文件列表。
    const batchOnWeb = mode.value === 'batch' && !transport.isDesktop()
    const response = await transport.submitTask('bg_subtract', {
      action: 'transmission_file_match',
      data_files: mode.value === 'single'
        ? [...samplePaths.value]
        : (batchOnWeb ? [...batchFolderFiles.value] : undefined),
      sample_folder: mode.value === 'batch' && !batchOnWeb ? sampleFolder.value ?? undefined : undefined,
      transmission_file: transmissionFile.value ?? undefined,
    })

    const unsubResult = transport.onTaskResult(response.taskId, (payload) => {
      const data = payload.data as { matches?: TransmissionFileMatch[] }
      const matches = Array.isArray(data.matches) ? data.matches : []
      transmissionMatches.value = matches
      matchingTransmissionFile.value = false

      const matched = matches.filter(
        (m): m is TransmissionFileMatch & { transmission: number } =>
          typeof m.transmission === 'number'
      )
      const missing = matches.length - matched.length
      if (matched.length > 0) {
        for (const m of matched) {
          // Round to 4 decimals of a percent — the raw ratio is a full float
          // (e.g. 60.00000008788259) that overflows the narrow per-file input
          // ("60.0E") and adds false precision the measurement never had.
          // 百分比保留 4 位小数——原始比值是全长浮点（如 60.00000008788259），
          // 会撑爆窄输入框（显示 "60.0E"）并带出测量根本没有的假精度。
          perFileTransmissions.value[m.data_file] =
            Math.round(m.transmission * 100 * 1e4) / 1e4
          perFileAutoFilled.value.delete(m.data_file)  // 明确回填，注销预填登记
        }
        // 与电离室/日志流程一致：先清除未改动的预填默认值，再激活覆盖度
        // 守卫，让本次未覆盖的文件被列出并阻止执行（不静默按 T=1 扣除）。
        // Same as the ionchamber/log flows: drop untouched auto-filled defaults
        // then activate the coverage guard so uncovered files block the run.
        dropUntouchedPrefills()
        ionchamberBackfilled.value = true
        // Switch to per-file so the filled values are visible/editable — except
        // over the per-file limit (the radio is disabled there); 'file' already
        // resolves to the same per-file numbers downstream.
        // 切到“分别设置”以显示/编辑已填值——超过逐文件上限时该单选被禁用，
        // 保持 'file' 来源即可（下游同样按逐文件数值处理）。
        if (!tooManyFilesForPerFile.value) {
          transmissionSource.value = 'per-file'
        }
        toast.push({
          title: t('bgSubtract.transFile'),
          message: t('bgSubtract.transFileApplied', { matched: matched.length, missing }),
          tone: missing > 0 ? 'warning' : 'success',
        })
        // The result preview depends on the transmission — refresh it so the
        // screen never shows a result computed with the previous values.
        // 结果预览依赖透射率——立即刷新，避免屏幕停留在旧值算出的结果上。
        if (resultPreviewUrl.value || state.value === 'done') {
          loadResultPanel()
        }
      } else {
        toast.push({
          title: t('bgSubtract.transFile'),
          message: t('bgSubtract.transFileNoMatch'),
          tone: 'error',
        })
      }

      unsubResult()
      unsubError()
    })

    const unsubError = transport.onTaskError(response.taskId, (payload) => {
      matchingTransmissionFile.value = false
      toast.push({
        title: t('bgSubtract.errorTitle'),
        message: payload.error,
        tone: 'error',
      })
      unsubResult()
      unsubError()
    })
  } catch (err) {
    matchingTransmissionFile.value = false
    toast.push({
      title: t('bgSubtract.errorTitle'),
      message: err instanceof Error ? err.message : String(err),
      tone: 'error',
    })
  }
}

// === Transmission log popover flow ("计算文件", formats A/B) /
// === 透过率日志浮窗流程（计算文件，A/B 两种格式）===

/**
 * Open the popover and (re)build the per-row state from the CURRENT sample
 * list: the first files WITHOUT an existing per-file transmission are
 * checked (up to the per-round cap) and filename-consistent log entries seed
 * the position assignments.
 * 打开浮窗并按当前样品列表（重）建逐行状态：默认勾选前 N 个尚无逐文件
 * 透过率的文件；data_file 文件名一致的日志条目作为位置指派种子。
 */
function openTransLogPopover(): void {
  const checked: Record<string, boolean> = {}
  let quota = TRANSMISSION_LOG_ROW_LIMIT
  for (const fp of transLogRows.value) {
    // Only files WITHOUT an explicit per-file transmission are pre-checked;
    // untouched auto-filled defaults still need a match or manual entry.
    // 仅默认勾选「尚无明确逐文件透过率」的文件；未改动的预填默认值仍需
    // 匹配或手输。
    if (!hasExplicitTransmission(fp) && quota > 0) {
      checked[fp] = true
      quota -= 1
    } else {
      checked[fp] = false
    }
  }
  transLogRowChecked.value = checked
  transLogRowManual.value = {}
  seedAssignmentsFromDataFiles()
  transLogPopoverOpen.value = true
  // Global Esc listener as a safety net (the panel itself also handles Esc
  // while focused). / 全局 Esc 监听兜底（面板聚焦时自身也会处理 Esc）。
  window.addEventListener('keydown', onTransLogKeydown)
  // Focus the panel so its Esc keydown works right away.
  // 聚焦面板，让 Esc 键处理立即可用。
  requestAnimationFrame(() => transLogPanelEl.value?.focus())
}

/** Close the popover (backdrop click / ✕ / Esc). 关闭浮窗（遮罩/✕/Esc）。 */
function closeTransLogPopover(): void {
  if (!transLogPopoverOpen.value) return
  transLogPopoverOpen.value = false
  window.removeEventListener('keydown', onTransLogKeydown)
}

/**
 * Read the chosen log with FileReader — one code path for desktop and web —
 * and parse it right away; re-selecting re-parses.
 * 用 FileReader 读取所选日志（桌面与 web 共用该路径）并立即解析；重新
 * 选择即重新解析。
 */
function onTransLogFileSelected(event: Event): void {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  // Reset so the same file can be re-selected. / 重置以便可重复选择同一文件。
  input.value = ''
  if (!file) return
  const reader = new FileReader()
  reader.onload = () => {
    transLogLogText.value = String(reader.result ?? '')
    transLogFileName.value = file.name
    transLogFormat.value = 'auto'
    transLogCounter.value = ''
    transLogRefKey.value = ''
    transLogParseData.value = null
    transLogEntries.value = []
    transLogTransmissions.value = {}
    transLogWarnings.value = []
    transLogRowAssign.value = {}
    transLogRowManual.value = {}
    void requestTransLogParse(true)
  }
  reader.onerror = () => {
    toast.push({
      title: t('bgSubtract.errorTitle'),
      message: `${t('bgSubtract.errorPrefix')}${file.name}`,
      tone: 'error',
    })
  }
  reader.readAsText(file)
}

/**
 * Seed row assignments from the parsed entries: a data_file basename equal
 * to a sample's basename maps that entry — nothing else is auto-assigned
 * (manual matching is the whole point of this popover).
 * 以解析条目的 data_file 文件名与样品一致为唯一自动指派来源；其余行留
 * 「未匹配」（手动匹配正是这个浮窗的本意）。
 */
function seedAssignmentsFromDataFiles(): void {
  const assign: Record<string, string> = {}
  for (const fp of transLogRows.value) {
    const base = extractFileName(fp).toLowerCase()
    const hit = transLogEntries.value.find(
      e =>
        typeof e.data_file === 'string' &&
        extractFileName(e.data_file).toLowerCase() === base
    )
    if (hit) assign[fp] = entryKey(hit)
  }
  transLogRowAssign.value = assign
}

/**
 * Run `transmission_log_parse` on the in-memory log text. `resetDefaults`
 * re-seeds counter / reference position from the backend answer (after a new
 * file); otherwise the user's current choices are sent back so the backend
 * recomputes `transmissions` without re-reading anything.
 * 对内存中的日志文本执行 transmission_log_parse。resetDefaults=true 时按
 * 后端答案重置计数器/参考位置（新文件解析后）；否则把用户当前选择原样
 * 带回，后端据此重算 transmissions（不重读任何文件）。
 */
async function requestTransLogParse(resetDefaults: boolean): Promise<void> {
  const logText = transLogLogText.value
  if (!logText || transLogParsing.value) return

  transLogParsing.value = true
  const refEntry = transLogEntries.value.find(
    e => entryKey(e) === transLogRefKey.value
  )
  const payload: Record<string, unknown> = {
    action: 'transmission_log_parse',
    log_text: logText,
  }
  if (transLogFormat.value !== 'auto') payload.format = transLogFormat.value
  if (transLogCounter.value !== '') payload.counter = transLogCounter.value
  if (refEntry) {
    // Numeric position → number; legacy labelled references (e.g. "Position
    // blank:") have no numeric position, so send their stable key instead —
    // the backend resolves ref_position by key too.
    // 数字位置直接传数字；旧版标签参考（如 "Position blank:"）没有数字位置，
    // 改传稳定 key（后端同样支持按 key 指定参考）。
    payload.ref_position = typeof refEntry.position === 'number'
      ? refEntry.position
      : entryKey(refEntry)
  }

  try {
    const response = await transport.submitTask('bg_subtract', payload)

    const unsubResult = transport.onTaskResult(response.taskId, (res) => {
      transLogParsing.value = false
      const data = res.data as {
        status?: string
        message?: string
        parse?: TransLogParse
        transmissions?: Record<string, number | null>
        reference_key?: string | null
        counter?: string | null
        warnings?: string[]
        count?: number
      }
      if (data.status === 'error') {
        toast.push({
          title: t('bgSubtract.errorTitle'),
          message: data.message ?? t('bgSubtract.transLogNoEntries'),
          tone: 'error',
        })
        unsubResult()
        unsubError()
        return
      }
      transLogParseData.value = data.parse ?? null
      // positions arrive incrementally — tolerate a missing array.
      // positions 字段渐进补齐——缺失时容错为空数组。
      transLogEntries.value = Array.isArray(data.parse?.positions)
        ? (data.parse!.positions as TransLogEntry[])
        : []
      transLogTransmissions.value = data.transmissions ?? {}
      transLogWarnings.value = [
        ...(data.parse?.warnings ?? []),
        ...(data.warnings ?? []),
      ]

      if (resetDefaults) {
        transLogCounter.value =
          typeof data.counter === 'string' && data.counter !== ''
            ? data.counter
            : ''
        transLogRefKey.value =
          typeof data.reference_key === 'string' ? data.reference_key : ''
        seedAssignmentsFromDataFiles()
      } else if (typeof data.counter === 'string' && data.counter !== '') {
        // Echo the effective counter so the dropdown matches the result.
        // 回显生效的计数器，使下拉与结果一致。
        transLogCounter.value = data.counter
      }

      if (transLogEntries.value.length === 0) {
        toast.push({
          title: t('bgSubtract.transLog'),
          message: t('bgSubtract.transLogNoEntries'),
          tone: 'warning',
        })
      } else {
        toast.push({
          title: t('bgSubtract.transLog'),
          message: t('bgSubtract.transLogParsedToast', {
            count:
              typeof data.count === 'number'
                ? data.count
                : transLogEntries.value.length,
            format: transLogParseData.value?.format ?? '?',
            counter: data.counter ?? transLogCounter.value ?? '—',
          }),
          tone: 'success',
        })
      }

      unsubResult()
      unsubError()
    })

    const unsubError = transport.onTaskError(response.taskId, (res) => {
      transLogParsing.value = false
      toast.push({
        title: t('bgSubtract.errorTitle'),
        message: res.error,
        tone: 'error',
      })
      unsubResult()
      unsubError()
    })
  } catch (err) {
    transLogParsing.value = false
    toast.push({
      title: t('bgSubtract.errorTitle'),
      message: err instanceof Error ? err.message : String(err),
      tone: 'error',
    })
  }
}

/**
 * User-invoked bulk fill (explicit button only): filename-consistent entries
 * map to their sample first, then the remaining rows take the remaining
 * entries in ascending numeric position order. The fill is a suggestion —
 * every row stays editable afterwards.
 * 用户点击后才生效的批量填入：data_file 文件名与样品一致的条目优先对应，
 * 其余行按位置号从小到大依次填入剩余条目。填入只是建议——之后每行仍可
 * 逐个修改。
 */
function autofillTransLogByOrder(): void {
  // Numeric positions ascending; entries without a numeric position (labels
  // such as "blank") sort last, keeping their parse order.
  // 数字位置升序；无数字位置的条目（如 blank 标签）排最后，保持解析顺序。
  const ordered = [...transLogEntries.value].sort((a, b) => {
    const pa = typeof a.position === 'number' ? a.position : Number.POSITIVE_INFINITY
    const pb = typeof b.position === 'number' ? b.position : Number.POSITIVE_INFINITY
    return pa - pb
  })
  const used = new Set<string>()
  const assign: Record<string, string> = {}
  // 1) filename-consistent pairs first / 文件名一致优先
  for (const fp of transLogRows.value) {
    const base = extractFileName(fp).toLowerCase()
    const hit = ordered.find(
      e =>
        !used.has(entryKey(e)) &&
        typeof e.data_file === 'string' &&
        extractFileName(e.data_file).toLowerCase() === base
    )
    if (hit) {
      assign[fp] = entryKey(hit)
      used.add(entryKey(hit))
    }
  }
  // 2) remaining rows take remaining entries in ascending order /
  //    其余行按位置升序依次取剩余条目
  let cursor = 0
  for (const fp of transLogRows.value) {
    if (assign[fp]) continue
    while (cursor < ordered.length && used.has(entryKey(ordered[cursor]))) {
      cursor += 1
    }
    if (cursor >= ordered.length) break
    assign[fp] = entryKey(ordered[cursor])
    used.add(entryKey(ordered[cursor]))
  }
  transLogRowAssign.value = assign
  // A filled position supersedes the manual input. / 已填位置取代手输值。
  transLogRowManual.value = {}
}

/**
 * Apply this round: ONLY the rows checked in this round are touched; unchecked
 * rows keep whatever they had (values written in earlier rounds survive).
 * A checked row takes the matched transmission (position preview) or the
 * manual value; a checked row with NEITHER clears a value that THIS popover
 * wrote in an earlier round and counts as unmatched. Percentages keep 4
 * decimals, exactly like the ionchamber / transmission-file backfills.
 * 应用本轮：只处理本轮勾选的行；未勾选行一律不动（前几轮写入的值保留）。
 * 勾选行取位置匹配值（预览）或手输值；两者皆无的勾选行清掉本浮窗早前
 * 写入的值并计入「未匹配」。百分比与电离室/透过率文件回填一致，保留 4 位小数。
 */
function applyTransLog(): void {
  let matched = 0
  let manual = 0
  let skipped = 0
  const written: string[] = []
  const processed: string[] = []
  const previouslyApplied = new Set(transLogAppliedPaths.value)
  for (const fp of transLogRows.value) {
    if (transLogRowChecked.value[fp] !== true) continue
    processed.push(fp)
    let value: number | null = null
    const preview = transLogPreviewPct(fp)
    if (preview != null) {
      value = preview
      matched += 1
    } else {
      const raw = transLogRowManual.value[fp]
      if (raw != null && raw.trim() !== '') {
        const parsed = Number(raw)
        if (Number.isFinite(parsed) && parsed >= 0 && parsed <= 100) {
          value = parsed
          manual += 1
        }
      }
    }
    if (value == null) {
      // Checked but neither matched nor manually filled: drop a value this
      // popover wrote in an earlier round (if any) and count as unmatched.
      // 本轮勾选但既无匹配也无手输：清掉本浮窗早前写入的值（若有）并计入
      // 未匹配；其它来源写入的值与未勾选行完全不动。
      if (previouslyApplied.has(fp)) {
        delete perFileTransmissions.value[fp]
        perFileAutoFilled.value.delete(fp)
      }
      skipped += 1
      continue
    }
    // 4-decimal percent, no false precision. / 百分比 4 位小数，不带假精度。
    perFileTransmissions.value[fp] = Math.round(value * 1e4) / 1e4
    perFileAutoFilled.value.delete(fp)  // 明确写入，注销预填登记
    written.push(fp)
  }
  // Accumulate across rounds: old set minus rows processed this round, union
  // the rows written this round. Unchecked rows are never dropped, so a
  // multi-round match (≤50 files per round) keeps every earlier value.
  // 跨轮累积：旧集合减去本轮处理过的行，再并上本轮写入的行；未勾选行从不
  // 清理，多轮匹配（单轮 ≤50 个文件）因此保留前几轮全部结果。
  const processedSet = new Set(processed)
  const accumulated = new Set(
    transLogAppliedPaths.value.filter(fp => !processedSet.has(fp))
  )
  for (const fp of written) accumulated.add(fp)
  transLogAppliedPaths.value = [...accumulated]

  toast.push({
    title: t('bgSubtract.transLog'),
    message: t('bgSubtract.transLogAppliedToast', {
      applied: written.length,
      matched,
      manual,
      skipped,
    }),
    tone: written.length > 0 && skipped === 0 ? 'success' : 'warning',
  })
  if (written.length > 0) {
    // Activate the existing coverage guard: files with no per-file
    // transmission must be listed and block the run instead of silently
    // borrowing the scalar/first-file transmission. First drop untouched
    // auto-filled defaults so they cannot masquerade as covered files.
    // 激活既有覆盖度守卫：没有逐文件透过率的文件会被列出并阻止执行，
    // 绝不静默借用标量/首文件透过率。先清除未改动的预填默认值，避免它们
    // 伪装成已覆盖文件。
    dropUntouchedPrefills()
    ionchamberBackfilled.value = true
    if (!tooManyFilesForPerFile.value) {
      transmissionSource.value = 'per-file'
    }
    // Refresh the result preview — it depends on the transmission.
    // 刷新结果预览——它依赖透过率。
    if (resultPreviewUrl.value || state.value === 'done') {
      loadResultPanel()
    }
  }
  transLogPopoverOpen.value = false
}

// === Preview / 预览 ===

function cleanupPreviewListeners(): void {
  cleanupBinaryData?.()
  cleanupBinaryData = null
}

// Load preview into a specific panel's refs / 加载预览到指定面板的 ref
function loadPanelPreview(
  tab: 'sample' | 'background' | 'result',
  urlRef: { value: string | null },
  statsRef: { value: PreviewStats | null },
  loadingRef: { value: boolean }
): void {
  loadingRef.value = true
  suppressContrastReload = true
  if (urlRef.value?.startsWith('blob:')) {
    URL.revokeObjectURL(urlRef.value)
  }
  urlRef.value = null
  statsRef.value = null
  cleanupPreviewListeners()

  let filePath: string | null = null
  let previewAction: string

  const files = currentSamplePaths.value

  switch (tab) {
    case 'sample':
      filePath = files.length > 0 ? files[currentSampleIndex.value] ?? files[0] ?? null : null
      previewAction = 'preview_sample'
      break
    case 'background':
      filePath = bgPath.value
      previewAction = 'preview_background'
      break
    case 'result':
      filePath = files.length > 0 ? files[currentSampleIndex.value] ?? files[0] ?? null : null
      previewAction = 'preview_result'
      break
    default:
      loadingRef.value = false
      return
  }

  if (!filePath) {
    loadingRef.value = false
    return
  }

  const params: Record<string, unknown> = {
    action: previewAction,
    sample_path: filePath,
    bg_path: bgPath.value,
    ...getRenderSettingsParams(),
  }

  if (tab === 'result') {
    // 'file' (imported transmission file) behaves exactly like 'per-file':
    // the match step has already populated the per-file map.
    // 'file'（导入的透过率文件）与“分别设置”同义：匹配步骤已填好逐文件映射。
    if (transmissionSource.value === 'per-file' || transmissionSource.value === 'file') {
      const currentFile = files[currentSampleIndex.value]
      params.transmission = (perFileTransmissions.value[currentFile] ?? manualTransmission.value) / 100
    } else if (transmissionSource.value === 'manual') {
      params.transmission = manualTransmission.value / 100
    } else {
      params.transmission = getMatchedTransmission()
    }
  }

  transport.submitTask('bg_subtract', params).then((response) => {
    cleanupBinaryData = transport.onTaskBinaryData(response.taskId, (payload: TaskBinaryPayload) => {
      if (payload.data) {
        const blob = new Blob([payload.data], { type: payload.mime || 'image/png' })
        if (urlRef.value?.startsWith('blob:')) {
          URL.revokeObjectURL(urlRef.value)
        }
        urlRef.value = URL.createObjectURL(blob)
      }
    })

    const unsubResult = transport.onTaskResult(response.taskId, (payload) => {
      const data = payload.data as { stats?: PreviewStats }
      if (data.stats) {
        statsRef.value = data.stats
        if (climMode.value === 'auto' && tab === 'sample') {
          climMin.value = data.stats.min
          climMax.value = data.stats.max
        }
      }
      loadingRef.value = false
      suppressContrastReload = false
      unsubResult()
      unsubError()
    })

    const unsubError = transport.onTaskError(response.taskId, (payload) => {
      loadingRef.value = false
      suppressContrastReload = false
      toast.push({
        title: t('bgSubtract.errorTitle'),
        message: payload.error,
        tone: 'error',
      })
      unsubResult()
      unsubError()
    })
  }).catch((err: unknown) => {
    loadingRef.value = false
    suppressContrastReload = false
    toast.push({
      title: t('bgSubtract.errorTitle'),
      message: err instanceof Error ? err.message : String(err),
      tone: 'error',
    })
  })
}

// Reload all visible panels / 重新加载所有可见面板
function reloadAllPreviews(): void {
  loadPanelPreview('sample', samplePreviewUrl, samplePreviewStats, samplePreviewLoading)
  if (bgPath.value) {
    loadPanelPreview('background', bgPreviewUrl, bgPreviewStats, bgPreviewLoading)
  }
  if (resultPreviewUrl.value || state.value === 'done') {
    loadPanelPreview('result', resultPreviewUrl, resultPreviewStats, resultPreviewLoading)
  }
}

// Load sample panel (called when files are selected) / 加载样品面板
function loadSamplePanel(): void {
  loadPanelPreview('sample', samplePreviewUrl, samplePreviewStats, samplePreviewLoading)
}

// Load background panel / 加载背景面板
function loadBgPanel(): void {
  if (bgPath.value) {
    loadPanelPreview('background', bgPreviewUrl, bgPreviewStats, bgPreviewLoading)
  }
}

// Load result panel / 加载结果面板
function loadResultPanel(): void {
  loadPanelPreview('result', resultPreviewUrl, resultPreviewStats, resultPreviewLoading)
}

// Generate thumbnails for sample files / 为样品文件生成缩略图
async function generateThumbnails(): Promise<void> {
  const paths = currentSamplePaths.value
  if (paths.length <= 1) {
    thumbnailItems.value = []
    return
  }

  thumbnailsLoading.value = true
  const items: ThumbnailItem[] = []

  for (let i = 0; i < paths.length; i++) {
    const path = paths[i]
    const label = extractFileName(path)
    try {
      const result = await new Promise<any>((resolve, reject) => {
        transport.submitTask('bg_subtract', {
          action: 'preview_sample',
          sample_path: path,
          bg_path: bgPath.value,
          ...getRenderSettingsParams(),
        }).then((response) => {
          let b64Data = ''
          const unsubBinary = transport.onTaskBinaryData(response.taskId, (payload: TaskBinaryPayload) => {
            if (payload.data) {
              const bytes = new Uint8Array(payload.data)
              let binary = ''
              for (let j = 0; j < bytes.byteLength; j++) {
                binary += String.fromCharCode(bytes[j])
              }
              b64Data = btoa(binary)
            }
          })
          const unsubResult = transport.onTaskResult(response.taskId, () => {
            unsubBinary()
            unsubResult()
            unsubError()
            resolve({ b64: b64Data })
          })
          const unsubError = transport.onTaskError(response.taskId, (p) => {
            unsubBinary()
            unsubResult()
            unsubError()
            reject(new Error(p.error))
          })
        }).catch(reject)
      })
      items.push({ index: i, b64: result.b64 || '', label })
    } catch {
      items.push({ index: i, b64: '', label })
    }
  }

  thumbnailItems.value = items
  thumbnailsLoading.value = false
}

// Handle thumbnail click / 缩略图点击处理
function onThumbnailSelect(index: number): void {
  currentSampleIndex.value = index
  // Watcher on currentSampleIndex handles panel reloading
}

// === Subtraction execution / 执行减除 ===

async function handleSubtract(): Promise<void> {
  if (state.value === 'running') return

  // Programmatic callers can bypass the disabled button — refuse with the
  // same explicit reason instead of silently running with a fallback T.
  // 程序化调用可能绕过禁用状态——同样给出明确原因，绝不静默按回退透射率执行。
  if (missingPrerequisites.value.length > 0) {
    toast.push({
      title: t('bgSubtract.errorTitle'),
      message: t('bgSubtract.executeBlocked', {
        items: missingPrerequisites.value.join(' / '),
      }),
      tone: 'error',
    })
    return
  }

  state.value = 'running'
  progress.value = 0
  progressMessage.value = null
  errorMessage.value = ''
  batchResult.value = null

  const params: Record<string, unknown> = mode.value === 'single'
    ? {
        // All single-mode runs (1 file or many) go through the batch action:
        // it is the only path that saves "_subtracted" files to disk. The
        // legacy 'subtract' action computed a preview and never exported —
        // fixed after the 2026-10-23 user report "subtracted but not
        // exported". / 单文件模式（无论选几张）统一走 batch 动作：只有
        // 它会把 "_subtracted" 结果落盘。旧 'subtract' 动作只算预览从不
        // 导出——2026-10-23 用户报告"发生了扣除但不导出"后修复。
        action: 'batch',
        // IMPORTANT: spread into a plain array — passing the reactive Proxy
        // directly makes Electron's structured-clone IPC throw
        // "An object could not be cloned." Matches Integrate1dView convention.
        // 重要：展开为普通数组——直接传响应式 Proxy 会导致 Electron 结构化克隆
        // IPC 抛出 "An object could not be cloned."，与 Integrate1dView 保持一致。
        data_files: [...samplePaths.value],
        bg_path: bgPath.value,
        output_dir: outputDir.value,
        output_format: outputFormat.value,
        ionchamber_folder: transmissionSource.value === 'ionchamber'
          ? ionchamberFolder.value ?? undefined
          : undefined,
        bg_ionchamber_path: transmissionSource.value === 'ionchamber'
          ? bgIonchamberPath.value || undefined
          : undefined,
        ionchamber_channel: transmissionSource.value === 'ionchamber'
          ? ionchamberChannel.value
          : undefined,
        ionchamber_method: transmissionSource.value === 'ionchamber'
          ? ionchamberMethod.value
          : undefined,
        ionchamber_mode: transmissionSource.value === 'ionchamber'
          ? ionchamberMode.value
          : undefined,
        ionchamber_sample_before: transmissionSource.value === 'ionchamber'
          ? ionSampleBefore.value
          : undefined,
        ionchamber_sample_after: transmissionSource.value === 'ionchamber'
          ? ionSampleAfter.value
          : undefined,
        ionchamber_bg_before: transmissionSource.value === 'ionchamber'
          ? ionBgBefore.value
          : undefined,
        ionchamber_bg_after: transmissionSource.value === 'ionchamber'
          ? ionBgAfter.value
          : undefined,
      }
    : {
        action: 'batch',
        // Web mode has no folder picker: send the explicitly selected files
        // (the backend then defaults the output dir to their own folder).
        // web 模式没有目录选择器：发送显式选中的文件列表（后端默认写到
        // 这些文件所在目录）。
        ...(transport.isDesktop()
          ? { folder_path: sampleFolder.value }
          : { data_files: [...batchFolderFiles.value] }),
        bg_path: bgPath.value,
        ionchamber_folder: transmissionSource.value === 'ionchamber'
          ? ionchamberFolder.value ?? undefined
          : undefined,
        bg_ionchamber_path: transmissionSource.value === 'ionchamber'
          ? bgIonchamberPath.value || undefined
          : undefined,
        ionchamber_channel: transmissionSource.value === 'ionchamber'
          ? ionchamberChannel.value
          : undefined,
        ionchamber_method: transmissionSource.value === 'ionchamber'
          ? ionchamberMethod.value
          : undefined,
        ionchamber_mode: transmissionSource.value === 'ionchamber'
          ? ionchamberMode.value
          : undefined,
        ionchamber_sample_before: transmissionSource.value === 'ionchamber'
          ? ionSampleBefore.value
          : undefined,
        ionchamber_sample_after: transmissionSource.value === 'ionchamber'
          ? ionSampleAfter.value
          : undefined,
        ionchamber_bg_before: transmissionSource.value === 'ionchamber'
          ? ionBgBefore.value
          : undefined,
        ionchamber_bg_after: transmissionSource.value === 'ionchamber'
          ? ionBgAfter.value
          : undefined,
        output_dir: transport.isDesktop() ? outputDir.value : undefined,
        output_format: outputFormat.value,
      }

  // Set transmission params / 设置透射率参数
  // NOTE: The Python batch handler only reads the scalar `transmission` (plus
  // per-file values it computes itself from an ionchamber folder). The legacy
  // code only set transmission in single mode, silently forcing T=1.0 in batch
  // mode. Apply it in both modes now so the user's choice is respected.
  // 注意：Python 批量端只读取标量 `transmission`（以及它自己根据电离室文件夹
  // 计算出的逐文件值）。旧代码仅在 single 模式下设置透射率，导致 batch 模式
  // 下被静默忽略（T=1.0）。现在两种模式都设置，以尊重用户选择。
  // 'file' (imported transmission file) and 'log' (acquisition-log Ct0) are
  // equivalent to 'per-file' — the match/apply step has already filled
  // perFileTransmissions.
  // 'file'（导入的透过率文件）与 'log'（采集日志 Ct0）都和“分别设置”等价
  // ——匹配/应用步骤已填好逐文件映射。
  if (
    transmissionSource.value === 'per-file'
    || transmissionSource.value === 'file'
    || transmissionSource.value === 'log'
  ) {
    if (mode.value === 'single' && samplePaths.value.length === 1) {
      params.transmission = (perFileTransmissions.value[samplePaths.value[0]] ?? manualTransmission.value) / 100
    } else if (mode.value === 'single' && samplePaths.value.length > 1) {
      // Multi-file single mode: keep per-file map for forward compat, and also
      // set a scalar fallback (first file's value) since the backend reads scalar.
      // 多文件单选模式：保留逐文件映射以向前兼容，并设置标量回退（首文件值），
      // 因为后端只读取标量。
      params.transmissions = getPerFileTransmissions()
      const firstPath = samplePaths.value[0]
      params.transmission = (perFileTransmissions.value[firstPath] ?? manualTransmission.value) / 100
    } else {
      // Batch (folder) mode: the backend consumes the per-file `transmissions`
      // map (exact path first, basename fallback); keep the first file's value
      // as the scalar fallback. / 批量（文件夹）模式：后端逐文件消费
      // `transmissions` 映射（精确路径优先，文件名回退）；首文件值作标量回退。
      params.transmissions = getPerFileTransmissions()
      const firstPath = currentSamplePaths.value[0]
      params.transmission = firstPath
        ? (perFileTransmissions.value[firstPath] ?? manualTransmission.value) / 100
        : manualTransmission.value / 100
    }
  } else if (transmissionSource.value === 'manual') {
    params.transmission = manualTransmission.value / 100
  } else {
    // ionchamber: send the matched per-file values so they take effect for
    // every file even if the backend cannot rescan the folder; the scalar is
    // only a fallback. The backend still recomputes from the folder when it
    // can and rejects the run when transmission is missing.
    // 电离室：把匹配到的逐文件值随请求发送，即使后端无法重新扫描文件夹也能
    // 生效；标量仅作回退。后端能重算时仍会重算，缺值时明确报错。
    params.transmissions = getMatchedTransmissions()
    params.transmission = getMatchedTransmission()
  }

  try {
    const response = await transport.submitTask('bg_subtract', params)
    taskId.value = response.taskId

    cleanupProgress = transport.onTaskProgress(response.taskId, (payload) => {
      progress.value = payload.progress
      progressMessage.value = payload.message ?? null
    })

    cleanupResult = transport.onTaskResult(response.taskId, (payload) => {
      // Every run goes through the batch action now, so the result is always
      // a BatchResult. 现在所有执行都走 batch 动作，结果恒为 BatchResult。
      const data = payload.data as BatchResult
      batchResult.value = data
      // Refresh the result panel after every run — preview_result now
      // renders the actual subtracted image instead of the raw sample.
      // 每次执行后刷新结果面板——preview_result 现在渲染真实扣除结果，
      // 而非原始样品图。
      loadResultPanel()
      generateThumbnails()
      const summaryText = mode.value === 'single' && samplePaths.value.length === 1
        ? t('bgSubtract.subtractComplete')
        : t('bgSubtract.batchComplete', {
            success: data.success_count,
            failed: data.failed_count,
          })
      toast.push({
        title: t('bgSubtract.successTitle'),
        // Always tell the user WHERE files went — a bare "done" toast with
        // no files in the expected place reads as a silent failure
        // (2026-10-23 report). / 始终告知导出去向——只说"完成"而目录里
        // 没文件，用户会当成静默失败。
        message: !transport.isDesktop() && (data.output_files?.length ?? 0) > 0
          ? t('bgSubtract.exportedDownload', { count: data.output_files!.length })
          : `${summaryText} → ${data.output_dir ?? ''}`,
        tone: 'success',
      })
      // Web mode: fetch the exported files back through /api/download —
      // the browser cannot browse the server-side output location.
      // web 模式：经 /api/download 取回导出文件——浏览器无法浏览服务器
      // 侧的输出位置（桌面模式用户直接去输出目录拿）。
      if (!transport.isDesktop() && data.output_files?.length) {
        for (const serverPath of data.output_files) {
          transport.downloadFile(serverPath, extractFileName(serverPath)).catch(() => {
            toast.push({
              title: t('bgSubtract.errorTitle'),
              message: `${extractFileName(serverPath)}: download failed`,
              tone: 'error',
            })
          })
        }
      }
      taskId.value = null
      state.value = 'done'
      progress.value = 1
    })

    cleanupError = transport.onTaskError(response.taskId, (payload) => {
      taskId.value = null
      errorMessage.value = payload.error
      state.value = 'error'
      toast.push({
        title: t('bgSubtract.errorTitle'),
        message: payload.error,
        tone: 'error',
      })
    })
  } catch (err) {
    errorMessage.value = err instanceof Error ? err.message : String(err)
    state.value = 'error'
    toast.push({
      title: t('bgSubtract.errorTitle'),
      message: errorMessage.value,
      tone: 'error',
    })
  }
}

// === Cancel / 取消 ===

async function handleCancel(): Promise<void> {
  const tid = taskId.value
  taskId.value = null
  state.value = 'idle'
  progress.value = 0
  cleanupListeners()
  if (tid) {
    try { await transport.cancelTask(tid) } catch { /* already finished */ }
  }
}

// === Cleanup / 清理 ===

function cleanupListeners(): void {
  cleanupProgress?.()
  cleanupProgress = null
  cleanupResult?.()
  cleanupResult = null
  cleanupError?.()
  cleanupError = null
  cleanupPreviewListeners()
}

onUnmounted(() => {
  if (samplePreviewUrl.value?.startsWith('blob:')) URL.revokeObjectURL(samplePreviewUrl.value)
  if (bgPreviewUrl.value?.startsWith('blob:')) URL.revokeObjectURL(bgPreviewUrl.value)
  if (resultPreviewUrl.value?.startsWith('blob:')) URL.revokeObjectURL(resultPreviewUrl.value)
  window.removeEventListener('keydown', onTransLogKeydown)
  cleanupListeners()
  if (contrastDebounceTimer) clearTimeout(contrastDebounceTimer)
})
</script>

<style scoped>
.bg-subtract-page {
  display: flex;
  flex-direction: column;
  gap: 24px;
}

.bgs-header {
  padding-bottom: 8px;
}

.bgs-header h1 {
  font-size: 1.5rem;
  font-weight: 700;
  margin: 0 0 6px;
  color: var(--text-primary);
}

.bgs-subtitle {
  font-size: 0.9375rem;
  color: var(--text-secondary);
  margin: 0;
}

.bgs-layout {
  display: grid;
  grid-template-columns: minmax(280px, 380px) minmax(0, 1fr);
  gap: 24px;
  align-items: start;
}

/* Sidebar / 侧边栏 */
.bgs-sidebar {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

/* Card / 卡片 */
.bgs-card {
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  padding: 14px 16px;
  display: flex;
  flex-direction: column;
  gap: 12px;
  background: var(--bg-surface);
}

.bgs-card-title {
  font-size: 0.9375rem;
  font-weight: 600;
  color: var(--text-primary);
  margin: 0;
}

/* Main area / 主区域 */
.bgs-main {
  display: flex;
  flex-direction: column;
  gap: 20px;
}

/* Radio row / 单选行 */
.bgs-radio-row {
  display: flex;
  align-items: center;
  gap: 16px;
  /* The transmission-source row grew to FOUR options (manual / per-file /
   * ionchamber / file) and the 4th radio clipped against the card edge at
   * 1440px (visual review 2026-10-25) — wrap instead of clip.
   * 透射率来源一行增至四项（手动/逐文件/电离室/文件）后，1440px 下第 4 个
   * 单选被卡片边缘裁掉（视觉审查 2026-10-25）——换行而非裁切。 */
  flex-wrap: wrap;
  row-gap: 6px;
}

.bgs-radio-label {
  display: flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
  font-size: 0.875rem;
  color: var(--text-primary);
  white-space: nowrap;
}

.bgs-radio-label input[type="radio"] {
  accent-color: var(--primary);
  width: 14px;
  height: 14px;
}

/* Field / 字段 */
.bgs-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.bgs-label {
  font-size: 0.8125rem;
  color: var(--text-secondary);
  font-weight: 500;
}

.bgs-input {
  padding: 8px 10px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border);
  background: var(--bg-surface);
  color: var(--text-primary);
  font-family: var(--font-mono);
  font-size: 0.875rem;
  transition: border-color var(--transition-fast);
}

.bgs-input:focus {
  outline: none;
  border-color: var(--border-focus);
  box-shadow: 0 0 0 2px rgba(59, 130, 246, 0.15);
}

.bgs-select {
  padding: 8px 10px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border);
  background: var(--bg-surface);
  color: var(--text-primary);
  font-size: 0.875rem;
  transition: border-color var(--transition-fast);
}

.bgs-select:focus {
  outline: none;
  border-color: var(--border-focus);
  box-shadow: 0 0 0 2px rgba(59, 130, 246, 0.15);
}

/* Compact select for the log pairing table cells. / 日志配对表单元格内的紧凑下拉。 */
.bgs-select--compact {
  padding: 2px 4px;
  font-size: 0.6875rem;
  max-width: 200px;
}

/* Ionchamber dual formula line / 前后通道公式行 */
.bgs-ion-formula {
  margin: 0;
  font-family: var(--font-mono);
  font-size: 0.75rem;
  font-weight: 600;
  color: var(--text-primary);
  background: rgba(59, 130, 246, 0.08);
  border: 1px solid rgba(59, 130, 246, 0.2);
  border-radius: var(--radius-md);
  padding: 6px 10px;
}

/* <100% sanity hint under the formula. / 公式下方的 <100% 提示。 */
.bgs-ion-hint {
  margin: 0;
  font-size: 0.75rem;
  line-height: 1.5;
  color: var(--text-secondary);
}

.bgs-slider {
  width: 100%;
  accent-color: var(--primary);
}

/* Toggle / 切换 */
.bgs-toggle-label {
  display: flex;
  align-items: center;
  gap: 8px;
  cursor: pointer;
  font-size: 0.875rem;
  color: var(--text-primary);
}

.bgs-toggle-label input[type="checkbox"] {
  accent-color: var(--primary);
  width: 14px;
  height: 14px;
}

/* File actions / 文件操作 */
.bgs-file-actions {
  display: flex;
  flex-direction: column;
  gap: 8px;
  border-radius: var(--radius-md);
  padding: 2px;
  transition: background var(--transition-fast), box-shadow var(--transition-fast);
}

/* Drop-target highlight & hint / 拖放高亮与提示 */
.bgs-file-actions--drop {
  background: var(--primary-bg);
  box-shadow: 0 0 0 2px var(--primary-light);
}

.bgs-drop-hint {
  font-size: 0.75rem;
  /* --text-muted measured ~2.56:1 on white (visual review 2026-10-25);
   * slate-500 clears 4.5:1. Same fix as TransmissionView.
   * 继承的 --text-muted 白底实测约 2.56:1（视觉审查 2026-10-25）；
   * slate-500 达标。与透过率页同步修。 */
  color: #64748b;
}

.bgs-import-mode {
  display: flex;
  align-items: center;
  gap: 12px;
}

.bgs-import-mode-label {
  font-size: 0.8125rem;
  color: var(--text-secondary);
  font-weight: 500;
}

.bgs-file-summary {
  font-size: 0.8125rem;
  color: var(--text-primary);
  font-weight: 500;
}

.bgs-file-summary--muted {
  color: var(--text-muted);
  font-style: italic;
}

.bgs-folder-info {
  font-size: 0.8125rem;
  color: var(--accent-secondary, var(--primary));
  font-weight: 500;
}

/* File list / 文件列表 */
.bgs-file-list-wrap {
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  overflow: hidden;
}

.bgs-file-list-header {
  padding: 6px 10px;
  background: var(--bg-surface);
  border-bottom: 1px solid var(--border);
}

.bgs-file-list-title {
  font-size: 0.75rem;
  font-weight: 600;
  color: var(--text-secondary);
  text-transform: uppercase;
  letter-spacing: 0.04em;
}

.bgs-file-list {
  max-height: 180px;
  overflow-y: auto;
}

.bgs-file-list-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 4px 10px;
  cursor: pointer;
  transition: background var(--transition-fast);
  border-bottom: 1px solid var(--border);
}

.bgs-file-list-item:last-child {
  border-bottom: none;
}

.bgs-file-list-item:hover {
  background: var(--bg-hover);
}

.bgs-file-list-item--active {
  background: rgba(59, 130, 246, 0.1);
}

.bgs-file-list-name {
  font-family: var(--font-mono);
  font-size: 0.75rem;
  color: var(--text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  flex: 1;
}

.bgs-file-list-remove {
  border: none;
  background: transparent;
  color: var(--text-muted);
  font-size: 0.75rem;
  cursor: pointer;
  padding: 2px 4px;
  line-height: 1;
  flex-shrink: 0;
}

.bgs-file-list-remove:hover {
  color: var(--error);
}

/* Buttons / 按钮 */
.bgs-btn {
  padding: 8px 16px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border);
  background: var(--bg-surface);
  color: var(--text-primary);
  font-size: 0.8125rem;
  font-weight: 500;
  cursor: pointer;
  transition: border-color var(--transition-fast), box-shadow var(--transition-fast);
}

.bgs-btn:hover:not(:disabled) {
  border-color: var(--border-hover);
  box-shadow: var(--shadow-sm);
}

.bgs-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.bgs-btn-primary {
  padding: 12px 32px;
  border: none;
  background: var(--primary);
  color: var(--text-inverse);
  font-size: 0.9375rem;
  font-weight: 600;
}

.bgs-btn-primary:hover:not(:disabled) {
  opacity: 0.9;
  box-shadow: none;
}

/* Match table / 匹配表 */
.bgs-match-table-wrap {
  max-height: 200px;
  overflow-y: auto;
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
}

.bgs-match-warning {
  padding: 8px 12px;
  background: rgba(245, 158, 11, 0.1);
  border-bottom: 1px solid rgba(245, 158, 11, 0.3);
  /* amber-700: amber-600 measured ~2.9:1 on the pale strip (visual review
   * 2026-10-25). / amber-700：amber-600 在浅琥珀条上实测约 2.9:1。 */
  color: #b45309;
  font-size: 0.75rem;
  font-weight: 500;
}

.bgs-match-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.75rem;
}

.bgs-match-table th {
  position: sticky;
  top: 0;
  background: var(--bg-surface);
  font-weight: 600;
  text-align: left;
  padding: 6px 8px;
  border-bottom: 1px solid var(--border);
  z-index: 1;
  color: var(--text-secondary);
  white-space: nowrap;
}

.bgs-match-table td {
  padding: 4px 8px;
  border-bottom: 1px solid var(--border);
  color: var(--text-primary);
  font-family: var(--font-mono);
  font-size: 0.6875rem;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 140px;
}

/* Numeric column: header and cells share ONE alignment (visual review
 * 2026-10-25 caught header-left / value-right mismatch).
 * 数值列：表头与单元格统一右对齐（视觉审查 2026-10-25 发现表头左对齐、
 * 数值右对齐不一致）。 */
.bgs-match-table .bgs-col-num {
  text-align: right;
}

.bgs-error-cell {
  color: var(--error);
  font-weight: 500;
}

/* Attention rows: weak name match (<0.8) or transmission over 100%.
 * amber-700: 4.5:1 on white, distinct from the error red.
 * 需要注意的行：弱命名匹配（<0.8）或透射率超 100%。amber-700 白底对比
 * 4.5:1，与错误红区分。 */
.bgs-warn-cell {
  color: #b45309;
  font-weight: 500;
}

/* Dual-mode before/after channel grid: 2×2 on narrow cards.
 * 前后通道模式的 2×2 通道选择网格。 */
.bgs-dual-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px 12px;
  width: 100%;
}

.bgs-match-table tr:hover td {
  background: var(--bg-hover);
}

/* Preview section / 预览区域 */
.bgs-preview-section {
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  overflow: hidden;
}

/* Notice banner / 提示横幅 */
.bgs-notice {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 14px;
  margin-top: 12px;
  border-radius: var(--radius-md);
  background: rgba(59, 130, 246, 0.08);
  border: 1px solid rgba(59, 130, 246, 0.2);
  color: var(--primary, #3b82f6);
  font-size: 0.8125rem;
  line-height: 1.5;
}

.bgs-notice-icon {
  font-size: 1rem;
  flex-shrink: 0;
}

/* Two-row layout: sample + background side by side / 样品与背景并列 */
.bgs-two-row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}

/* Thumbnail strip below result / 缩略图在结果下方 */
.bgs-thumb-strip {
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  overflow: auto;
  background: var(--bg-surface);
  max-height: 320px;
}

.bgs-result-panel-single {
  min-height: 280px;
}

.bgs-panel-file-hint {
  font-weight: 400;
  font-family: var(--font-mono);
  font-size: 0.75rem;
  color: var(--text-muted);
  margin-left: 8px;
}

/* Individual panel / 单个面板 */
.bgs-panel {
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  overflow: hidden;
  display: flex;
  flex-direction: column;
  background: var(--bg-surface);
}

.bgs-panel-header {
  padding: 8px 12px;
  background: var(--bg-surface);
  border-bottom: 1px solid var(--border);
}

.bgs-panel-title {
  font-size: 0.8125rem;
  font-weight: 600;
  color: var(--text-primary);
  text-transform: uppercase;
  letter-spacing: 0.04em;
}

.bgs-panel-image {
  flex: 1;
  min-height: 0;
}

.bgs-panel-stats {
  display: flex;
  gap: 12px;
  padding: 6px 10px;
  border-top: 1px solid var(--border);
  font-size: 0.6875rem;
  font-family: var(--font-mono);
  color: var(--text-secondary);
  background: var(--bg-surface);
  flex-wrap: wrap;
}

/* Preview loading & empty / 预览加载与空状态 */
.bgs-preview-loading {
  padding: 40px 24px;
  text-align: center;
  color: var(--text-muted);
  font-size: 0.9375rem;
}

.bgs-preview-empty {
  padding: 40px 24px;
  text-align: center;
  color: var(--text-muted);
  font-size: 0.9375rem;
}

/* Error / 错误 */
.bgs-error {
  padding: 14px 18px;
  border-radius: var(--radius-md);
  background: rgba(239, 68, 68, 0.1);
  border: 1px solid rgba(239, 68, 68, 0.3);
  color: var(--error);
  font-size: 0.875rem;
}

.bgs-error p {
  margin: 0;
}

/* Empty state / 空状态 */
.bgs-empty {
  padding: 40px 24px;
  text-align: center;
  color: var(--text-muted);
  font-size: 0.9375rem;
}

.bgs-empty p {
  margin: 0;
}

/* Display bar below image / 图像下方显示栏 */
.bgs-display-bar {
  padding: 10px 14px;
}

.bgs-display-row {
  display: flex;
  align-items: flex-end;
  gap: 16px;
  flex-wrap: wrap;
}

.bgs-input-sm {
  width: 100px;
  padding: 4px 8px;
  font-size: 0.8125rem;
}

.bgs-input-tiny {
  width: 60px;
  padding: 2px 6px;
  font-size: 0.6875rem;
  text-align: right;
  flex-shrink: 0;
}

.bgs-radio-label--disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.bgs-radio-label--disabled input[type="radio"] {
  cursor: not-allowed;
}

/* Responsive / 响应式 */
@media (max-width: 1200px) {
  .bgs-two-row {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 960px) {
  .bgs-layout {
    grid-template-columns: 1fr;
  }

  .bgs-two-row {
    grid-template-columns: 1fr;
  }
}

/* Transmission log popover / 透过率日志小浮窗（teleport 到 <body>；scoped
   数据属性对 teleport 内容同样生效，bgs- 前缀类名保持与页内样式隔离）。
   The popover is teleported to <body>; scoped data attributes still apply to
   teleported content, and the bgs- prefix keeps these rules namespaced. */
.bgs-popover-backdrop {
  position: fixed;
  inset: 0;
  background: rgba(0, 0, 0, 0.45);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 1000;
}

.bgs-popover {
  width: min(760px, 94vw);
  max-height: 86vh;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 12px;
  background: var(--bg-surface);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  padding: 16px;
  box-shadow: 0 12px 40px rgba(0, 0, 0, 0.18);
  outline: none;
}

.bgs-popover-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.bgs-popover-title {
  margin: 0;
  font-size: 1rem;
  font-weight: 600;
  color: var(--text-primary);
}

.bgs-popover-close {
  border: none;
  background: transparent;
  color: var(--text-secondary);
  font-size: 0.9375rem;
  cursor: pointer;
  padding: 4px 6px;
}

.bgs-popover-close:hover {
  color: var(--text-primary);
}

.bgs-popover-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.bgs-popover-table-wrap {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.bgs-popover-footer {
  display: flex;
  justify-content: flex-end;
  gap: 12px;
}

.bgs-btn--compact {
  padding: 5px 12px;
  font-size: 0.75rem;
}

.bgs-btn--primary {
  background: var(--color-primary, #1e40af);
  border-color: var(--color-primary, #1e40af);
  color: #fff;
}

.bgs-btn--primary:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.bgs-input-file {
  padding: 6px 8px;
  font-size: 0.8125rem;
}

.bgs-checkbox {
  width: 15px;
  height: 15px;
  accent-color: var(--color-primary, #1e40af);
  cursor: pointer;
}

.bgs-col-check {
  width: 48px;
  text-align: center;
}

.bgs-manual-invalid {
  display: block;
  margin-top: 2px;
  font-size: 0.6875rem;
  color: var(--color-danger, #b91c1c);
}
</style>
