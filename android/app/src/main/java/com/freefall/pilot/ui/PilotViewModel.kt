package com.freefall.pilot.ui

import android.app.Application
import android.content.Context
import android.graphics.Bitmap
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.Uri
import android.provider.OpenableColumns
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.freefall.pilot.BuildConfig
import com.freefall.pilot.audio.VoiceRecorder
import com.freefall.pilot.data.ApkUpdateInfo
import com.freefall.pilot.data.DesktopWindow
import com.freefall.pilot.data.DiagnosticsSummary
import com.freefall.pilot.data.OrcaRole
import com.freefall.pilot.data.PilotStatus
import com.freefall.pilot.data.PilotStore
import com.freefall.pilot.data.StagedAttachment
import com.freefall.pilot.data.StopReceipt
import com.freefall.pilot.data.TaskItem
import com.freefall.pilot.data.TrackpadAccumulator
import com.freefall.pilot.data.VoiceAndScreenLogic
import com.freefall.pilot.data.VoiceCandidate
import com.freefall.pilot.data.VoiceDeliveryDecision
import com.freefall.pilot.data.VoiceRecordingSnapshot
import com.freefall.pilot.net.PilotApi
import com.freefall.pilot.service.PilotEventRelay
import com.freefall.pilot.service.PilotForegroundService
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.WebSocket
import java.io.File
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicInteger

data class PilotUiState(
    val isPaired: Boolean = false,
    val baseUrl: String = "",
    val lanUrl: String = "",
    val remoteUrl: String = "",
    val usingRemoteLink: Boolean = false,
    val deviceName: String = "Windows-PC",
    val darkTheme: Boolean = false,
    val selectedTab: Int = 0, // 0 = AI Takeover, 1 = System Commands
    val selectedAgent: String = "codex",
    val selectionVersion: Int = 0,
    val selectionConfirmed: Boolean = false,
    val selectionLegacyUnconfirmed: Boolean = false,
    val agentSwitchingTo: String? = null,
    val requestedModel: String? = null,
    val oneShotTargetAgent: String? = null,
    val ambiguousVoiceCandidates: List<VoiceCandidate> = emptyList(),
    val pendingVoiceDraftPayload: String = "",
    val probingTools: Boolean = false,
    val diagnostics: DiagnosticsSummary? = null,
    val diagnosticsLoading: Boolean = false,
    val stagedAttachment: StagedAttachment? = null,
    val stagingFrame: Boolean = false,
    val voiceAutoSend: Boolean = false,
    val autoSendRelay: Boolean = true,
    val guideDismissed: Boolean = false,
    val touchControlEnabled: Boolean = true,
    val activePanel: String = "none", // none | trackpad | keyboard | remote
    val trackpadSubMode: String = "pad", // pad | wasd
    val trackpadSensitivity: Int = 1, // 0 = 精细, 1 = 标准, 2 = 快速
    val trackpadGameRawMode: Boolean = false, // true = raw relative MOUSEEVENTF_MOVE for 3D games
    val wasdMode: String = "mouse", // mouse | wasd | arrows
    val wasdStepLevel: Int = 1, // 0 = 2px, 1 = 8px, 2 = 24px
    val inputWsConnected: Boolean = false,
    val trackpadDragging: Boolean = false,
    val uploadingFile: Boolean = false,
    val windows: List<DesktopWindow> = emptyList(),
    val imeText: String = "",
    val streaming: Boolean = true,
    val streamQuality: String = "auto", // auto | turbo | smooth | hd | native
    val activeFrameTier: String = "smooth",
    val lastFrameIsSettle: Boolean = false,
    val screenStaleSeconds: Int = 0,
    val awaitingFirstFrame: Boolean = false,
    val fullscreen: Boolean = false,
    val fullscreenFill: Boolean = false,
    val streamInterrupted: Boolean = false,
    val reconnecting: Boolean = false,
    val connectionError: String? = null,
    val status: PilotStatus? = null,
    val tasks: List<TaskItem> = emptyList(),
    val screenBitmap: Bitmap? = null,
    val inputText: String = "",
    val replyTargetTask: TaskItem? = null,
    val draftRequestId: String? = null,
    val submitting: Boolean = false,
    val answerDrafts: Map<Int, String> = emptyMap(),
    val answerRequestIds: Map<Int, String> = emptyMap(),
    val lastStopReceipt: StopReceipt? = null,
    val stopPending: Boolean = false,
    val isRecording: Boolean = false,
    val isTranscribing: Boolean = false,
    val voiceForcePcDirect: Boolean = false,
    val phoneVoiceFallbackTick: Int = 0,
    val phoneVoiceFallbackPcDirect: Boolean = false,
    val micAmplitude: Float = 0f,
    val toastMessage: String? = null,
    val pairingBusy: Boolean = false,
    val pairingError: String? = null,
    val activeSinceSec: Long? = null,
    val nowSec: Long = System.currentTimeMillis() / 1000,
    val availableUpdate: ApkUpdateInfo? = null,
    val dismissedUpdateCode: Int = 0,
    val updateDownloading: Boolean = false,
    val updateProgress: Int = 0,
    val updateReadyApkPath: String? = null,
    val updateInstallTick: Int = 0,
) {
    val replyTargetId: Int? get() = replyTargetTask?.localId
}

class PilotViewModel(app: Application) : AndroidViewModel(app) {
    val store = PilotStore(app)
    val api = PilotApi(store)
    private val recorder = VoiceRecorder()

    private val _ui = MutableStateFlow(
        PilotUiState(
            isPaired = store.isPaired,
            baseUrl = store.baseUrl,
            lanUrl = store.lanUrl,
            remoteUrl = store.remoteUrl,
            deviceName = store.deviceName,
            darkTheme = store.darkTheme,
            selectedAgent = store.selectedAgent,
            streamQuality = store.streamQuality,
            voiceAutoSend = store.voiceAutoSend,
            autoSendRelay = store.autoSendRelay,
            guideDismissed = store.guideDismissed,
        ),
    )
    val ui: StateFlow<PilotUiState> = _ui.asStateFlow()

    private var inForeground = false
    private var mjpegJob: Job? = null
    private var refreshDebounceJob: Job? = null
    private var reconnectWatchdogJob: Job? = null
    private var networkChangeJob: Job? = null
    private var connectivityCallback: ConnectivityManager.NetworkCallback? = null
    private val trackpadAcc = TrackpadAccumulator()
    private val pendingRelX = AtomicInteger(0)
    private val pendingRelY = AtomicInteger(0)
    private var relFlushJob: Job? = null
    private var inputWsReconnectJob: Job? = null
    private var inputWs: WebSocket? = null
    private var screenWs: WebSocket? = null
    private var inputWsBaseUrl: String = ""
    private var mjpegBaseUrl: String = ""
    private val screenQualityGen = AtomicInteger(1)
    private val switchRequestSeq = AtomicInteger(0)
    @Volatile
    private var lastFrameMonoMs: Long = 0L
    @Volatile
    private var inputWsOpen = false
    private val wasdHoldJobs = ConcurrentHashMap<String, Job>()
    private var voiceJob: Job? = null
    private var attachmentJob: Job? = null
    private var lastCloudCheckMs: Long = 0L
    @Volatile
    private var activeVoiceSessionId: String = ""
    @Volatile
    private var activeVoiceSnapshot: VoiceRecordingSnapshot? = null
    @Volatile
    private var activeVoicePcDirect: Boolean = false

    init {
        // Tick countdown timers, live elapsed timer & stale-screen detector while in foreground
        viewModelScope.launch {
            while (isActive) {
                delay(1000)
                val cur = _ui.value
                val nowMonoMs = System.nanoTime() / 1_000_000L
                val stale = if (inForeground && cur.streaming && cur.screenBitmap != null && !cur.streamInterrupted) {
                    VoiceAndScreenLogic.staleSeconds(lastFrameMonoMs, nowMonoMs, 2000L)
                } else 0
                val hasLive = cur.status?.pendingConfirms?.isNotEmpty() == true || cur.activeSinceSec != null
                if (inForeground && (hasLive || stale != cur.screenStaleSeconds)) {
                    _ui.update { it.copy(nowSec = System.currentTimeMillis() / 1000, screenStaleSeconds = stale) }
                }
            }
        }
        // Subscribe to single SSE relay owned by PilotForegroundService (zero duplicate sockets)
        viewModelScope.launch {
            PilotEventRelay.events.collect { evType ->
                if (inForeground && store.isPaired) {
                    if (evType == "sse.connected") {
                        refreshAll(forceProbeAll = false)
                        if (_ui.value.streaming && (_ui.value.streamInterrupted || _ui.value.screenBitmap == null)) {
                            startMjpegLoop()
                        }
                    } else {
                        scheduleDebouncedRefresh()
                    }
                }
            }
        }
        registerNetworkCallback()
        if (store.isPaired) {
            runCatching { PilotForegroundService.start(getApplication()) }
        }
    }

    private fun registerNetworkCallback() {
        runCatching {
            val cm = getApplication<Application>().getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager ?: return
            val cb = object : ConnectivityManager.NetworkCallback() {
                override fun onAvailable(network: Network) = onSystemNetworkChanged()
                override fun onLost(network: Network) = onSystemNetworkChanged()
                override fun onCapabilitiesChanged(network: Network, caps: NetworkCapabilities) {
                    if (caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET) ||
                        caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN) ||
                        caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)
                    ) {
                        onSystemNetworkChanged()
                    }
                }
            }
            cm.registerDefaultNetworkCallback(cb)
            connectivityCallback = cb
        }
    }

    private fun onSystemNetworkChanged() {
        if (!store.isPaired) return
        networkChangeJob?.cancel()
        networkChangeJob = viewModelScope.launch {
            delay(500)
            if (inForeground && store.isPaired) {
                reconnectNow(silent = true)
            }
        }
    }

    override fun onCleared() {
        connectivityCallback?.let { cb ->
            runCatching {
                val cm = getApplication<Application>().getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager
                cm?.unregisterNetworkCallback(cb)
            }
        }
        connectivityCallback = null
        networkChangeJob?.cancel()
        reconnectWatchdogJob?.cancel()
        releaseAllHeldControls()
        closeInputSocket()
        recorder.cancel()
        mjpegJob?.cancel()
        refreshDebounceJob?.cancel()
        super.onCleared()
    }

    /** Called by MainActivity.onStart() / onStop() — pauses MJPEG in background to save battery & PC screen. */
    fun onForegroundChanged(foreground: Boolean) {
        inForeground = foreground
        if (!store.isPaired) return
        if (foreground) {
            ensureReconnectWatchdog()
            reconnectNow(silent = true)
        } else {
            reconnectWatchdogJob?.cancel()
            reconnectWatchdogJob = null
            releaseAllHeldControls()
            closeInputSocket()
            mjpegJob?.cancel()
            mjpegJob = null
            if (_ui.value.isRecording) cancelVoiceRecording()
        }
    }

    private fun ensureReconnectWatchdog() {
        if (reconnectWatchdogJob?.isActive == true) return
        reconnectWatchdogJob = viewModelScope.launch {
            while (isActive && inForeground && store.isPaired) {
                delay(4000)
                val cur = _ui.value
                val disconnected = cur.status == null || cur.connectionError != null ||
                    (cur.streaming && cur.streamInterrupted && cur.screenBitmap == null)
                if (disconnected && !cur.reconnecting) {
                    val ok = refreshAllSuspend(forceProbeAll = true)
                    if (ok && inForeground && store.isPaired) {
                        ensureInputSocket()
                        if (_ui.value.streaming && (mjpegJob?.isActive != true || _ui.value.streamInterrupted || _ui.value.screenBitmap == null)) {
                            startMjpegLoop()
                        }
                    }
                }
            }
        }
    }

    fun reconnectNow(silent: Boolean = false) {
        if (!store.isPaired) return
        if (!silent) showToast("正在自动探测 Wi-Fi / 组网链路并重连…")
        _ui.update { it.copy(reconnecting = true) }
        viewModelScope.launch {
            val ok = refreshAllSuspend(forceProbeAll = true)
            if (inForeground && store.isPaired && ok) {
                ensureInputSocket()
                if (_ui.value.streaming) startMjpegLoop() else refreshSnapshot()
            } else if (inForeground && store.isPaired && !ok && _ui.value.streaming && mjpegJob?.isActive != true) {
                // Keep screen stream loop alive so recovery is immediate when host returns
                startMjpegLoop()
            }
        }
    }

    private fun scheduleDebouncedRefresh() {
        refreshDebounceJob?.cancel()
        refreshDebounceJob = viewModelScope.launch {
            delay(350)
            refreshAll()
        }
    }

    fun showToast(msg: String) {
        _ui.update { it.copy(toastMessage = msg) }
        viewModelScope.launch {
            delay(2800)
            _ui.update { if (it.toastMessage == msg) it.copy(toastMessage = null) else it }
        }
    }

    fun toggleTheme() {
        val next = !_ui.value.darkTheme
        store.darkTheme = next
        _ui.update { it.copy(darkTheme = next) }
    }

    fun setTab(tab: Int) {
        _ui.update {
            it.copy(
                selectedTab = tab,
                replyTargetTask = if (tab == 1) null else it.replyTargetTask,
                draftRequestId = null,
            )
        }
    }

    fun selectAgent(agentId: String, requestedModel: String? = null) {
        val cleanId = agentId.trim().lowercase()
        val prevAgent = _ui.value.selectedAgent
        val reqToken = switchRequestSeq.incrementAndGet()
        // Immediate <16ms UI feedback ("正在切换…") while awaiting PC server confirmation
        _ui.update {
            it.copy(
                agentSwitchingTo = cleanId,
                ambiguousVoiceCandidates = emptyList(),
                pendingVoiceDraftPayload = "",
                draftRequestId = null,
            )
        }
        if (!store.isPaired) {
            store.selectedAgent = cleanId
            _ui.update { it.copy(selectedAgent = cleanId, agentSwitchingTo = null, selectionConfirmed = false) }
            return
        }
        val t0 = System.nanoTime()
        viewModelScope.launch {
            val res = api.selectAgent(cleanId, requestedModel)
            val elapsedMs = (System.nanoTime() - t0) / 1_000_000.0
            if (res.ok && res.data != null) {
                val sel = res.data
                val curVer = _ui.value.selectionVersion
                if (!VoiceAndScreenLogic.shouldApplySwitchConfirmation(reqToken, switchRequestSeq.get(), sel.selectionVersion, curVer)) {
                    return@launch
                }
                store.selectedAgent = sel.selectedAgent
                _ui.update {
                    val effectiveAgent = it.replyTargetTask?.agent ?: sel.selectedAgent
                    it.copy(
                        selectedAgent = sel.selectedAgent,
                        selectionVersion = sel.selectionVersion,
                        selectionConfirmed = true,
                        selectionLegacyUnconfirmed = false,
                        agentSwitchingTo = null,
                        requestedModel = sel.requestedModel,
                        stagedAttachment = if (effectiveAgent == "codex") it.stagedAttachment else null,
                    )
                }
                val modelHint = sel.modelLabel.ifBlank { "模型未回传" }
                showToast("已切换至 ${sel.shortName} · $modelHint")
                launch { runCatching { api.reportClientDiagnostics(mapOf("switch_confirm_ms" to elapsedMs)) } }
            } else if (res.code == 404) {
                // Backward compatibility with <= v0.4.13 PC hosts without /api/v1/session/select-agent
                if (reqToken < switchRequestSeq.get()) return@launch
                store.selectedAgent = cleanId
                _ui.update {
                    it.copy(
                        selectedAgent = cleanId,
                        selectionConfirmed = false,
                        selectionLegacyUnconfirmed = true,
                        agentSwitchingTo = null,
                        requestedModel = requestedModel,
                    )
                }
                showToast("手机已选，旧版电脑端未确认（建议升级电脑端）")
            } else {
                // Server rejected (disabled / unavailable / unsupported model) -> keep previous agent!
                if (reqToken < switchRequestSeq.get()) return@launch
                _ui.update { it.copy(selectedAgent = prevAgent, agentSwitchingTo = null) }
                showToast(res.message.ifBlank { "切换助手失败，已保留原选择" })
            }
        }
    }

    fun probeTools() {
        if (_ui.value.probingTools || !store.isPaired) return
        _ui.update { it.copy(probingTools = true) }
        viewModelScope.launch {
            val res = api.probeTools()
            _ui.update { it.copy(probingTools = false) }
            if (res.ok) {
                showToast("已完成本机 AI 工具检测")
                refreshAll()
            } else {
                showToast(res.message.ifBlank { "检测失败，请检查电脑连接" })
            }
        }
    }

    fun toggleToolEnabled(toolId: String, enabled: Boolean) {
        viewModelScope.launch {
            val res = api.updateToolEnabled(toolId, enabled)
            if (res.ok) {
                showToast(if (enabled) "已启用该助手" else "已停用该助手")
                refreshAll()
            } else {
                showToast(res.message.ifBlank { "修改状态失败" })
            }
        }
    }

    fun updateRoleMapping(roleId: String, agentId: String) {
        viewModelScope.launch {
            val res = api.updateRoles(mapOf(roleId to agentId))
            if (res.ok) {
                showToast("已更新角色分工（仅作用于当前电脑）")
                refreshAll()
            } else {
                showToast(res.message.ifBlank { "角色配置失败" })
            }
        }
    }

    fun loadDiagnostics() {
        if (!store.isPaired) return
        _ui.update { it.copy(diagnosticsLoading = true) }
        viewModelScope.launch {
            val res = api.getDiagnostics()
            _ui.update {
                it.copy(
                    diagnosticsLoading = false,
                    diagnostics = res.data ?: it.diagnostics,
                )
            }
            if (!res.ok) showToast(res.message.ifBlank { "无法获取诊断数据" })
        }
    }

    fun toggleDesktopIsland(enabled: Boolean) {
        viewModelScope.launch {
            val res = api.updateIslandConfig(enabled = enabled)
            if (res.ok) {
                showToast(if (enabled) "已开启电脑桌面状态条（灵动岛）" else "已隐藏桌面状态条")
                refreshAll()
            } else {
                showToast(res.message.ifBlank { "切换状态条失败" })
            }
        }
    }

    fun toggleIslandFollowLume(follow: Boolean) {
        viewModelScope.launch {
            val res = api.updateIslandConfig(followLume = follow)
            if (res.ok) {
                showToast(if (follow) "已开启 Lume 位置跟随（检测到 Lume 时贴合下方）" else "已切回顶部居中独立显示")
                refreshAll()
            } else {
                showToast(res.message.ifBlank { "设置跟随模式失败" })
            }
        }
    }

    fun clearAmbiguousVoiceCandidates() {
        _ui.update { it.copy(ambiguousVoiceCandidates = emptyList(), pendingVoiceDraftPayload = "") }
    }

    fun pickAmbiguousCandidate(candidateId: String) {
        val payload = _ui.value.pendingVoiceDraftPayload.trim()
        _ui.update { it.copy(ambiguousVoiceCandidates = emptyList(), pendingVoiceDraftPayload = "") }
        if (payload.isNotBlank()) {
            submitInput(overrideText = payload, overrideAgent = candidateId)
        } else {
            selectAgent(candidateId)
        }
    }

    fun stagePreviewAttachment() {
        if (_ui.value.stagingFrame) return
        attachmentJob = viewModelScope.launch {
            _ui.update { it.copy(stagingFrame = true) }
            val r = api.stagePreviewFrame()
            if (!isActive) return@launch
            if (r.ok && r.data?.bitmap != null) {
                _ui.update { it.copy(stagingFrame = false, stagedAttachment = r.data, draftRequestId = null) }
            } else if (r.ok) {
                _ui.update { it.copy(stagingFrame = false) }
                showToast("截图无法预览，未添加到消息")
            } else {
                _ui.update { it.copy(stagingFrame = false) }
                showToast(r.message.ifBlank { "无法固定预览帧，请检查画面状态" })
            }
        }
    }

    fun clearStagedAttachment() {
        attachmentJob?.cancel()
        _ui.update { it.copy(stagedAttachment = null, stagingFrame = false, draftRequestId = null) }
    }

    fun toggleVoiceAutoSend() {
        val next = !_ui.value.voiceAutoSend
        store.voiceAutoSend = next
        _ui.update { it.copy(voiceAutoSend = next) }
        showToast(if (next) "已切换：说完松手直接发给 AI" else "已切换：说完先转成文字，核对后再发")
    }

    fun toggleAutoSendRelay() {
        val next = !_ui.value.autoSendRelay
        store.autoSendRelay = next
        _ui.update { it.copy(autoSendRelay = next) }
        showToast(if (next) "核对窗口后将自动粘贴并发送" else "已切换：仅复制到电脑剪贴板，不自动回车")
    }

    fun dismissGuide() {
        store.guideDismissed = true
        _ui.update { it.copy(guideDismissed = true) }
    }

    fun showGuideAgain() {
        store.guideDismissed = false
        _ui.update { it.copy(guideDismissed = false) }
    }

    fun updateBackupUrls(lan: String, remote: String) {
        store.lanUrl = lan
        store.remoteUrl = remote
        _ui.update { it.copy(lanUrl = store.lanUrl, remoteUrl = store.remoteUrl) }
        showToast("已保存双地址容灾配置，正在自动切换测试…")
        reconnectNow(silent = true)
    }

    fun toggleTouchControl() {
        if (_ui.value.status?.highRiskBlocked == true && !_ui.value.touchControlEnabled) {
            showToast("公网穿透模式下已禁用直接触控注入")
            return
        }
        val next = !_ui.value.touchControlEnabled
        _ui.update { it.copy(touchControlEnabled = next) }
        showToast(if (next) "轻点画面使左键单击，长按使用右键" else "已切换到仅查看画面")
    }

    fun toggleStreaming() {
        val next = !_ui.value.streaming
        _ui.update { it.copy(streaming = next) }
        if (next && inForeground) startMjpegLoop() else {
            mjpegJob?.cancel()
            mjpegJob = null
            if (inForeground) refreshSnapshot()
        }
    }

    fun setStreamQuality(quality: String, silent: Boolean = false) {
        val q = VoiceAndScreenLogic.normalizeQuality(quality)
        val changed = _ui.value.streamQuality != q
        store.streamQuality = q
        _ui.update { it.copy(streamQuality = q) }
        if (!silent) {
            val label = when (q) {
                "auto" -> "自动（流畅跟手 + 静止补清帧）"
                "native" -> "原画/4K 零缩放 4:4:4"
                "turbo" -> "极速5G（1024px 超低延迟）"
                "smooth" -> "流畅（1280px）"
                else -> "高清 1080p 4:4:4"
            }
            showToast("画质已切换：$label")
        }
        if (store.isPaired && changed) {
            val nextGen = screenQualityGen.incrementAndGet()
            // Send in-band over existing screen WS with ZERO disconnect/reconnect!
            val sentInline = screenWs?.send("q:$q:$nextGen") == true
            if (!sentInline) {
                viewModelScope.launch {
                    runCatching { api.setViewport(hwnd = null, includeHwnd = false, quality = q) }
                }
                if (inForeground && _ui.value.streaming) {
                    startMjpegLoop()
                } else if (inForeground) {
                    refreshSnapshot()
                }
            }
        }
    }

    fun cycleStreamQuality() {
        setStreamQuality(VoiceAndScreenLogic.nextQualityCycle(_ui.value.streamQuality))
    }

    /** Fullscreen ONLY changes layout — NEVER overrides the user's chosen quality tier! */
    fun setFullscreen(enabled: Boolean) {
        if (_ui.value.fullscreen == enabled) return
        val keptQuality = VoiceAndScreenLogic.resolveFullscreenQuality(_ui.value.streamQuality)
        if (enabled) {
            _ui.update { it.copy(fullscreen = true, streamQuality = keptQuality) }
            ensureInputSocket()
        } else {
            releaseAllHeldControls()
            _ui.update { it.copy(fullscreen = false, streamQuality = keptQuality) }
        }
    }

    fun toggleFullscreenFill() {
        val next = !_ui.value.fullscreenFill
        _ui.update { it.copy(fullscreenFill = next) }
        showToast(if (next) "已切换：横屏铺满显示" else "已切换：完整比例显示")
    }

    fun refreshSnapshot() {
        viewModelScope.launch {
            val bmp = api.fetchSnapshot()
            if (bmp != null) _ui.update { it.copy(screenBitmap = bmp) }
        }
    }

    fun updateInput(text: String) {
        _ui.update { it.copy(inputText = text, draftRequestId = null) }
    }

    fun setReplyTarget(task: TaskItem?) {
        _ui.update {
            val effectiveAgent = task?.agent ?: it.selectedAgent
            it.copy(
                replyTargetTask = task,
                selectedTab = 0,
                draftRequestId = null,
                stagedAttachment = if (effectiveAgent == "codex") it.stagedAttachment else null,
            )
        }
        if (task != null) {
            val agentName = _ui.value.status?.agents?.find { it.id == task.agent }?.shortName ?: task.agent
            showToast("接下来将续聊 $agentName 任务 #${task.localId}")
        }
    }

    fun updateAnswerDraft(localId: Int, text: String) {
        _ui.update {
            it.copy(
                answerDrafts = it.answerDrafts + (localId to text),
                answerRequestIds = it.answerRequestIds - localId,
            )
        }
    }

    // -- Pairing ------------------------------------------------------------

    fun pairFromQr(rawQr: String) {
        val parsed = api.parsePairQr(rawQr)
        if (parsed == null) {
            _ui.update { it.copy(pairingError = "二维码格式无效，请扫描电脑 /pair 页面的配对码") }
            return
        }
        pairManual(parsed.first, parsed.second)
    }

    fun pairManual(baseUrl: String, invite: String) {
        if (baseUrl.isBlank() || invite.isBlank()) {
            _ui.update { it.copy(pairingError = "请填写电脑地址与一次性配对码") }
            return
        }
        viewModelScope.launch {
            _ui.update { it.copy(pairingBusy = true, pairingError = null) }
            val res = api.pair(baseUrl, invite)
            if (res.ok) {
                _ui.update {
                    it.copy(
                        isPaired = true,
                        baseUrl = store.baseUrl,
                        lanUrl = store.lanUrl,
                        remoteUrl = store.remoteUrl,
                        deviceName = store.deviceName,
                        selectedAgent = store.selectedAgent,
                        streamQuality = store.streamQuality,
                        selectionVersion = 0,
                        selectionConfirmed = false,
                        selectionLegacyUnconfirmed = false,
                        requestedModel = null,
                        pairingBusy = false,
                        pairingError = null,
                    )
                }
                showToast(res.message)
                runCatching { PilotForegroundService.start(getApplication()) }
                if (inForeground) {
                    refreshAll()
                    ensureInputSocket()
                    if (_ui.value.streaming) startMjpegLoop()
                }
            } else {
                _ui.update { it.copy(pairingBusy = false, pairingError = res.message) }
            }
        }
    }

    fun unpair() {
        releaseAllHeldControls()
        closeInputSocket()
        cancelVoiceRecording()
        clearStagedAttachment()
        mjpegJob?.cancel()
        mjpegJob = null
        PilotForegroundService.stop(getApplication())
        store.clearPairing()
        _ui.update {
            it.copy(
                isPaired = false,
                stopPending = false,
                activePanel = "none",
                inputText = "",
                imeText = "",
                status = null,
                tasks = emptyList(),
                screenBitmap = null,
                stagedAttachment = null,
                replyTargetTask = null,
                draftRequestId = null,
                answerDrafts = emptyMap(),
                answerRequestIds = emptyMap(),
                lastStopReceipt = null,
            )
        }
    }

    // -- Live Data ----------------------------------------------------------

    fun refreshAll(forceProbeAll: Boolean = false) {
        if (!store.isPaired) return
        viewModelScope.launch {
            refreshAllSuspend(forceProbeAll = forceProbeAll)
        }
    }

    private suspend fun refreshAllSuspend(forceProbeAll: Boolean = false): Boolean {
        if (!store.isPaired) return false
        if (_ui.value.status == null || forceProbeAll) {
            _ui.update { it.copy(reconnecting = true) }
        }
        val prevBaseUrl = _ui.value.baseUrl
        val stRes = api.getStatus(forceProbeAll = forceProbeAll)
        if (stRes.code == 401) {
            showToast("设备会话已被吊销或过期，请重新扫码配对")
            unpair()
            return false
        }
        if (!stRes.ok) {
            _ui.update {
                it.copy(
                    reconnecting = false,
                    baseUrl = store.baseUrl,
                    lanUrl = store.lanUrl,
                    remoteUrl = store.remoteUrl,
                    connectionError = stRes.message.ifBlank { "连接电脑失败，请检查电脑服务与网络" },
                )
            }
            return false
        }
        val tkRes = api.getTasks(40)
        val prevRemote = _ui.value.usingRemoteLink
        val nowRemote = store.remoteUrl.isNotBlank() &&
            store.baseUrl == store.remoteUrl &&
            store.baseUrl != store.lanUrl
        _ui.update {
            val st = stRes.data ?: it.status
            val srvSel = st?.sessionSelection
            // NEVER silently jump to validIds.first()! Adopt server-confirmed selection only if newer or initial.
            val nextAgent = when {
                it.agentSwitchingTo != null -> it.selectedAgent
                srvSel != null && srvSel.confirmed && srvSel.selectionVersion > it.selectionVersion -> srvSel.selectedAgent
                it.selectedAgent.isBlank() && srvSel != null && srvSel.selectedAgent.isNotBlank() -> srvSel.selectedAgent
                else -> it.selectedAgent
            }
            val nextVer = if (srvSel != null && srvSel.selectionVersion > it.selectionVersion) srvSel.selectionVersion else it.selectionVersion
            val nextConfirmed = if (srvSel != null && srvSel.confirmed && srvSel.selectedAgent == nextAgent) true else it.selectionConfirmed
            val tasksList = tkRes.data ?: it.tasks
            val hasActive = tasksList.any { t -> t.source == "pilot" && (t.state == "active" || t.state == "queued") }
            val now = System.currentTimeMillis() / 1000
            val viewportPaused = st?.brain?.viewportStatus == "paused_unavailable"
            val keepStopReceipt = when {
                st?.estopLocked == true -> it.lastStopReceipt
                it.lastStopReceipt?.stopStatus in listOf("partial", "unconfirmed") -> it.lastStopReceipt
                else -> null
            }
            it.copy(
                reconnecting = false,
                connectionError = null,
                baseUrl = store.baseUrl,
                lanUrl = store.lanUrl,
                remoteUrl = store.remoteUrl,
                usingRemoteLink = nowRemote,
                selectedAgent = nextAgent,
                selectionVersion = nextVer,
                selectionConfirmed = nextConfirmed,
                status = st,
                deviceName = st?.deviceName ?: it.deviceName,
                tasks = tasksList,
                screenBitmap = if (viewportPaused) null else it.screenBitmap,
                stagedAttachment = if (viewportPaused) null else it.stagedAttachment,
                lastStopReceipt = keepStopReceipt,
                touchControlEnabled = if (st?.highRiskBlocked == true) false else it.touchControlEnabled,
                activeSinceSec = if (hasActive) (it.activeSinceSec ?: now) else null,
                nowSec = now,
                availableUpdate = pickNewerUpdate(
                    st?.apk?.takeIf { apk -> apk.available && apk.versionCode > BuildConfig.VERSION_CODE },
                    it.availableUpdate?.takeIf { apk -> apk.source == "github" && apk.versionCode > BuildConfig.VERSION_CODE },
                ),
            )
        }
        val nowMs = System.currentTimeMillis()
        if (nowMs - lastCloudCheckMs > 30 * 60 * 1000L) {
            lastCloudCheckMs = nowMs
            viewModelScope.launch {
                val cloud = api.checkCloudRelease()
                val cApk = cloud.data
                if (cloud.ok && cApk != null && cApk.versionCode > BuildConfig.VERSION_CODE) {
                    _ui.update { cur ->
                        cur.copy(availableUpdate = pickNewerUpdate(cur.availableUpdate, cApk))
                    }
                }
            }
        }
        if (store.baseUrl.isNotBlank() && store.baseUrl != prevBaseUrl) {
            PilotEventRelay.requestSseReconnect()
            closeInputSocket()
            ensureInputSocket()
            if (inForeground && _ui.value.streaming && mjpegBaseUrl != store.baseUrl) {
                startMjpegLoop()
            }
        }
        // In `auto` mode, reconnect flag handles LAN <-> 5G seamlessly; NEVER overwrite a user's manual quality lock!
        if (prevRemote != nowRemote && _ui.value.streamQuality == "auto" && inForeground && _ui.value.streaming) {
            startMjpegLoop()
            showToast(if (nowRemote) "已切至远程/组网链路（自动画质优先保流畅）" else "已切回局域网 Wi-Fi（自动画质 + 静止补清）")
        }
        return true
    }

    private fun startMjpegLoop() {
        mjpegJob?.cancel()
        screenWs = null
        mjpegBaseUrl = store.baseUrl
        _ui.update { it.copy(awaitingFirstFrame = true) }
        mjpegJob = viewModelScope.launch {
            var reconnects = 0
            while (isActive && inForeground && store.isPaired && _ui.value.streaming) {
                val q = _ui.value.streamQuality
                val remote = _ui.value.usingRemoteLink
                val attemptBase = store.baseUrl
                mjpegBaseUrl = attemptBase
                val initGen = screenQualityGen.get()
                val wsOpened = api.streamScreenWs(
                    quality = q,
                    isRemote = remote,
                    expectedQualityGenProvider = { screenQualityGen.get() },
                    onSocketReady = { sock ->
                        screenWs = sock
                        if (sock != null && screenQualityGen.get() != initGen) {
                            sock.send("q:${_ui.value.streamQuality}:${screenQualityGen.get()}")
                        }
                    },
                    onStall = { _, _ ->
                        val nowMono = System.nanoTime() / 1_000_000L
                        val stale = VoiceAndScreenLogic.staleSeconds(lastFrameMonoMs, nowMono, 2000L).coerceAtLeast(2)
                        _ui.update { it.copy(screenStaleSeconds = stale) }
                    },
                ) { pkt ->
                    if (isActive && inForeground) {
                        lastFrameMonoMs = System.nanoTime() / 1_000_000L
                        reconnects = 0
                        _ui.update {
                            it.copy(
                                screenBitmap = pkt.bitmap,
                                activeFrameTier = if (pkt.tier != "unknown") pkt.tier else it.activeFrameTier,
                                lastFrameIsSettle = pkt.isSettleCrisp,
                                screenStaleSeconds = 0,
                                awaitingFirstFrame = false,
                                streamInterrupted = false,
                                connectionError = null,
                                reconnecting = false,
                            )
                        }
                    }
                }
                if (!wsOpened && isActive && inForeground && store.isPaired && _ui.value.streaming) {
                    // Failover FIRST before attempting legacy MJPEG (avoids wasting 8s on an unreachable IP!)
                    val probe = api.getStatus(forceProbeAll = true)
                    if (probe.ok) {
                        if (store.baseUrl != attemptBase) {
                            refreshAll(forceProbeAll = false)
                            continue
                        }
                        // Same host IS reachable via HTTP -> legacy server without /screen/ws, use MJPEG fallback
                        api.streamMjpeg(quality = q) { bmp ->
                            if (isActive && inForeground) {
                                lastFrameMonoMs = System.nanoTime() / 1_000_000L
                                reconnects = 0
                                _ui.update {
                                    it.copy(
                                        screenBitmap = bmp,
                                        screenStaleSeconds = 0,
                                        awaitingFirstFrame = false,
                                        streamInterrupted = false,
                                        connectionError = null,
                                        reconnecting = false,
                                    )
                                }
                            }
                        }
                    } else if (probe.code == 401) {
                        showToast("设备会话已被吊销或过期，请重新扫码配对")
                        unpair()
                        return@launch
                    } else {
                        _ui.update {
                            it.copy(
                                reconnecting = false,
                                connectionError = probe.message.ifBlank { it.connectionError },
                            )
                        }
                    }
                }
                if (isActive && inForeground) {
                    reconnects++
                    _ui.update { it.copy(streamInterrupted = true, awaitingFirstFrame = true) }
                    launch { runCatching { api.reportClientDiagnostics(emptyMap(), mapOf("stream_reconnects" to 1)) } }
                    val backoffMs = when {
                        reconnects <= 2 -> 1200L
                        reconnects <= 5 -> 2500L
                        else -> 4000L
                    }
                    delay(backoffMs)
                }
            }
        }
    }

    // -- Actions ------------------------------------------------------------

    fun wakeApp(appId: String) {
        viewModelScope.launch {
            val r = api.wakeApp(appId)
            showToast(r.data ?: r.message.ifBlank { "操作已发送" })
            delay(800)
            refreshAll()
        }
    }

    private fun taskSubmitToast(task: TaskItem, fallbackAgentLabel: String): String = when {
        task.state == "failed" || task.outcome == "error" ->
            task.reply?.take(80) ?: "执行失败，请查看历史详情"
        task.state == "stopped" || task.outcome == "stopped" ->
            "任务已停止"
        task.outcome == "copied" ->
            "已复制到电脑剪贴板，尚未发送"
        task.outcome == "sent_unconfirmed" ->
            "已尝试粘贴发送给 $fallbackAgentLabel，请查看电脑核实"
        task.outcome == "launch_requested" ->
            "已请求电脑打开目标，请查看电脑"
        task.outcome == "previewed" ->
            "已生成演练预览，未操作电脑"
        task.outcome == "needs_input" ->
            "等待你回答：${task.question?.take(40) ?: ""}"
        task.outcome == "completed" ->
            "已收到 $fallbackAgentLabel 回复（#${task.localId}）"
        task.state == "stale_unknown" ->
            "状态未知，请查看电脑核查"
        else ->
            "已受理任务 #${task.localId}（$fallbackAgentLabel 处理中）"
    }

    fun submitInput(
        overrideText: String? = null,
        overrideAgent: String? = null,
        overrideRequestedModel: String? = null,
    ) {
        val cur = _ui.value
        if (cur.submitting) return
        val text = (overrideText ?: cur.inputText).trim()
        if (text.isBlank()) return
        val reqId = if (overrideText == null) {
            cur.draftRequestId ?: UUID.randomUUID().toString()
        } else {
            UUID.randomUUID().toString()
        }
        _ui.update {
            it.copy(
                submitting = true,
                oneShotTargetAgent = if (overrideAgent != null && overrideAgent != cur.selectedAgent) overrideAgent else null,
                draftRequestId = if (overrideText == null) reqId else it.draftRequestId,
            )
        }

        viewModelScope.launch {
            try {
                if (cur.selectedTab == 1 && overrideAgent == null) {
                    val r = api.submitCommand(text)
                    when {
                        r.confirmRequired -> {
                            if (overrideText == null) _ui.update { it.copy(inputText = "", draftRequestId = null) }
                            showToast("请在确认卡片中核对电脑操作")
                        }
                        r.ok -> {
                            if (overrideText == null) _ui.update { it.copy(inputText = "", draftRequestId = null) }
                            showToast(r.data ?: "已执行")
                        }
                        else -> showToast(r.message.ifBlank { "命令未执行，输入已保留" })
                    }
                    refreshAll()
                    return@launch
                }
                val replyTask = if (overrideAgent == null) cur.replyTargetTask else null
                if (replyTask != null) {
                    val att = if (replyTask.agent == "codex") cur.stagedAttachment else null
                    val r = api.replyTask(replyTask.localId, text, att, reqId)
                    if (r.ok && r.data != null) {
                        val parentLabel = cur.status?.agents?.find { it.id == replyTask.agent }?.shortName ?: replyTask.agent
                        _ui.update {
                            it.copy(
                                inputText = if (overrideText == null) "" else it.inputText,
                                replyTargetTask = null,
                                stagedAttachment = null,
                                draftRequestId = null,
                            )
                        }
                        showToast(taskSubmitToast(r.data, parentLabel))
                    } else {
                        if (r.code == 409 || r.code == 410) {
                            _ui.update { it.copy(stagedAttachment = null) }
                        }
                        if (overrideText != null && cur.inputText.isBlank()) {
                            _ui.update { it.copy(inputText = text, draftRequestId = reqId) }
                        }
                        showToast(
                            if (r.code == 0) "网络中断，结果未确认；草稿已保留，已刷新核对，重试不会重复派发"
                            else r.message.ifBlank { "续聊未受理，草稿已保留" },
                        )
                    }
                    refreshAll()
                    return@launch
                }

                // Deterministic intent check for BOTH reviewed voice drafts (voiceAutoSend=false) and typed commands
                var effectiveAgent = (overrideAgent ?: cur.selectedAgent).trim().lowercase()
                var effectiveText = text
                var effectiveModel = overrideRequestedModel ?: cur.requestedModel
                if (overrideAgent == null && overrideRequestedModel == null) {
                    val resolved = api.resolveVoiceIntent(text, applySwitch = true)
                    if (resolved.ok && resolved.data != null) {
                        val (intent, confirmedSel) = resolved.data
                        when (intent.kind) {
                            "stop_takeover" -> {
                                if (overrideText == null) _ui.update { it.copy(inputText = "", draftRequestId = null) }
                                emergencyStop()
                                return@launch
                            }
                            "pc_command" -> {
                                val cmdRes = api.submitCommand(intent.payload)
                                if (cmdRes.ok || cmdRes.confirmRequired) {
                                    if (overrideText == null) _ui.update { it.copy(inputText = "", draftRequestId = null) }
                                }
                                showToast(
                                    if (cmdRes.confirmRequired) "请在确认卡片中核对电脑操作"
                                    else (cmdRes.data ?: cmdRes.message.ifBlank { "已执行" }),
                                )
                                refreshAll()
                                return@launch
                            }
                            "switch_agent" -> {
                                if (confirmedSel != null) {
                                    store.selectedAgent = confirmedSel.selectedAgent
                                    _ui.update {
                                        it.copy(
                                            inputText = if (overrideText == null) "" else it.inputText,
                                            draftRequestId = null,
                                            selectedAgent = confirmedSel.selectedAgent,
                                            selectionVersion = confirmedSel.selectionVersion,
                                            selectionConfirmed = true,
                                            selectionLegacyUnconfirmed = false,
                                            agentSwitchingTo = null,
                                            requestedModel = confirmedSel.requestedModel,
                                        )
                                    }
                                    showToast("已切换至 ${confirmedSel.shortName} · ${confirmedSel.modelLabel.ifBlank { "模型未回传" }}")
                                } else {
                                    showToast(intent.switchError ?: "切换助手失败，已保留原选择")
                                }
                                return@launch
                            }
                            "ambiguous" -> {
                                _ui.update {
                                    it.copy(
                                        ambiguousVoiceCandidates = intent.candidates,
                                        pendingVoiceDraftPayload = intent.payload,
                                    )
                                }
                                showToast("目标助手存在多个匹配，请点选候选助手")
                                return@launch
                            }
                            "oneshot_delegate" -> {
                                if (!intent.targetAgent.isNullOrBlank() && intent.payload.isNotBlank()) {
                                    effectiveAgent = intent.targetAgent
                                    effectiveText = intent.payload
                                    _ui.update { it.copy(oneShotTargetAgent = effectiveAgent) }
                                }
                            }
                            "model_request" -> {
                                if (!intent.requestedModel.isNullOrBlank() && intent.payload.isNotBlank()) {
                                    effectiveModel = intent.requestedModel
                                    effectiveText = intent.payload
                                }
                            }
                        }
                    }
                }

                val targetInfo = cur.status?.agents?.find { it.id == effectiveAgent }
                if (targetInfo != null && !targetInfo.available) {
                    showToast("助手「${targetInfo.shortName}」当前不可用（${targetInfo.detail.ifBlank { "未就绪" }}），请先切换可用助手")
                    return@launch
                }

                val att = if (effectiveAgent == "codex") cur.stagedAttachment else null
                val r = api.submitTask(
                    agent = effectiveAgent,
                    text = effectiveText,
                    stagedAttachment = att,
                    autoSend = cur.autoSendRelay,
                    requestId = reqId,
                    requestedModel = effectiveModel,
                )
                val label = cur.status?.agents?.find { it.id == effectiveAgent }?.shortName ?: effectiveAgent
                if (r.ok && r.data != null) {
                    _ui.update {
                        it.copy(
                            inputText = if (overrideText == null) "" else it.inputText,
                            stagedAttachment = null,
                            draftRequestId = null,
                            oneShotTargetAgent = null,
                        )
                    }
                    showToast(taskSubmitToast(r.data, label))
                } else {
                    if (r.code == 409 || r.code == 410) {
                        _ui.update { it.copy(stagedAttachment = null) }
                    }
                    if (overrideText != null && cur.inputText.isBlank()) {
                        _ui.update { it.copy(inputText = text, draftRequestId = reqId) }
                    }
                    showToast(
                        if (r.code == 0) "网络中断，结果未确认；草稿已保留，已刷新核对，重试不会重复派发"
                        else r.message.ifBlank { "发送失败，草稿已保留" },
                    )
                }
                refreshAll()
            } finally {
                _ui.update { it.copy(submitting = false, oneShotTargetAgent = null) }
            }
        }
    }

    fun answerNeedsInput(localId: Int) {
        val cur = _ui.value
        val cleaned = (cur.answerDrafts[localId] ?: "").trim()
        if (cleaned.isBlank()) return
        val reqId = cur.answerRequestIds[localId] ?: UUID.randomUUID().toString()
        _ui.update { it.copy(answerRequestIds = it.answerRequestIds + (localId to reqId)) }
        viewModelScope.launch {
            val r = api.replyTask(localId, cleaned, null, reqId)
            if (r.ok && r.data != null) {
                _ui.update {
                    it.copy(
                        answerDrafts = it.answerDrafts - localId,
                        answerRequestIds = it.answerRequestIds - localId,
                    )
                }
                showToast("已受理回答，新任务 #${r.data.localId}")
            } else {
                showToast(
                    if (r.code == 0) "网络中断，回答草稿已保留；刷新核对后重试不会重复派发"
                    else r.message.ifBlank { "回答未受理，草稿已保留" },
                )
            }
            refreshAll()
        }
    }

    fun resumeControl() {
        viewModelScope.launch {
            val r = api.resumeControl()
            if (r.ok) {
                _ui.update { it.copy(lastStopReceipt = null) }
                showToast("已恢复控制，请核对电脑上的任务状态")
            } else {
                showToast(r.message.ifBlank { "恢复控制失败" })
            }
            refreshAll()
        }
    }

    fun sendSystemCommand(text: String) {
        viewModelScope.launch {
            val r = api.submitCommand(text)
            when {
                r.confirmRequired -> showToast("请在确认卡片中核对电脑操作")
                r.ok -> showToast(r.data ?: "已执行")
                else -> showToast(r.message)
            }
            refreshAll()
        }
    }

    fun resolveConfirm(confirmId: String, approved: Boolean, pin: String?) {
        viewModelScope.launch {
            val r = api.resolveConfirm(confirmId, approved, pin)
            showToast(if (r.ok) (r.data ?: "已完成") else r.message)
            refreshAll()
        }
    }

    fun switchFreefallMode(mode: String) {
        viewModelScope.launch {
            val r = api.switchFreefallMode(mode)
            when {
                r.confirmRequired -> showToast("开启「会动鼠标打字」需要在确认卡片中批准")
                r.ok -> showToast(r.data ?: "模式已切换")
                else -> showToast(r.message)
            }
            refreshAll()
        }
    }

    fun switchCodexSandbox(sandbox: String) {
        viewModelScope.launch {
            val r = api.switchCodexSandbox(sandbox)
            when {
                r.confirmRequired -> showToast("开启「完全控制电脑」需要在确认卡片中批准")
                r.ok -> showToast(r.data ?: "模式已切换")
                else -> showToast(r.message)
            }
            refreshAll()
        }
    }

    fun sendScreenTap(nx: Float, ny: Float, rightClick: Boolean = false) {
        if (!_ui.value.touchControlEnabled) return
        viewModelScope.launch {
            val r = api.sendTouchInput(if (rightClick) "right_click" else "click", nx = nx, ny = ny)
            if (!r.ok && (r.code == 403 || r.code == 423)) showToast(r.message)
        }
    }

    fun sendScreenDoubleTap(nx: Float, ny: Float) {
        if (!_ui.value.touchControlEnabled) return
        viewModelScope.launch {
            val r = api.sendTouchInput("double", nx = nx, ny = ny)
            if (!r.ok && (r.code == 403 || r.code == 423)) showToast(r.message)
        }
    }

    fun sendQuickKeys(keys: List<String>) {
        val arr = keys.joinToString(",") { "\"$it\"" }
        if (sendWsInput("""{"a":"press","keys":[$arr]}""")) return
        viewModelScope.launch {
            val r = api.sendTouchInput("press", keys = keys)
            if (!r.ok && (r.code == 403 || r.code == 423)) showToast(r.message)
        }
    }

    fun sendScroll(dy: Int) {
        if (sendWsInput("""{"a":"scroll_here","dy":$dy}""")) return
        viewModelScope.launch {
            val r = api.sendTouchInput("scroll_here", dy = dy)
            if (!r.ok && (r.code == 403 || r.code == 423)) showToast(r.message)
        }
    }

    // -- Low-latency Real-Time Input WebSocket ------------------------------

    private fun ensureInputSocket() {
        if (!inForeground || !store.isPaired) return
        if (_ui.value.status?.highRiskBlocked == true || _ui.value.status?.estopLocked == true) return
        if (inputWs != null && inputWsBaseUrl == store.baseUrl) return
        if (inputWs != null) {
            closeInputSocket()
        }
        inputWsBaseUrl = store.baseUrl
        inputWs = api.openInputWebSocket(
            onOpen = {
                inputWsOpen = true
                _ui.update { it.copy(inputWsConnected = true) }
            },
            onLocked = {
                releaseAllHeldControls()
                showToast("已处于急停锁定状态，点击恢复控制后可继续操作")
            },
            onClosed = {
                inputWsOpen = false
                inputWs = null
                inputWsBaseUrl = ""
                _ui.update { it.copy(inputWsConnected = false) }
                if (inForeground && store.isPaired && (_ui.value.activePanel == "trackpad" || _ui.value.activePanel == "keyboard" || _ui.value.fullscreen)) {
                    inputWsReconnectJob?.cancel()
                    inputWsReconnectJob = viewModelScope.launch {
                        delay(600)
                        if (inForeground && store.isPaired) ensureInputSocket()
                    }
                }
            },
        )
    }

    private fun closeInputSocket() {
        inputWsReconnectJob?.cancel()
        inputWsReconnectJob = null
        val ws = inputWs
        inputWs = null
        inputWsOpen = false
        inputWsBaseUrl = ""
        if (ws != null) {
            runCatching { ws.send("""{"a":"release_all"}""") }
            runCatching { ws.close(1000, "closed") }
        }
        _ui.update { it.copy(inputWsConnected = false) }
    }

    private fun sendWsInput(payload: String): Boolean {
        if (_ui.value.status?.highRiskBlocked == true || _ui.value.status?.estopLocked == true) return false
        val ws = inputWs
        if (ws == null) {
            ensureInputSocket()
            return false
        }
        if (!inputWsOpen) return false
        return runCatching { ws.send(payload) }.getOrDefault(false)
    }

    // -- Desktop controls: Window Switcher, Watch, Virtual Trackpad, WASD, IME, File Upload --

    fun setActivePanel(panel: String) {
        val next = if (_ui.value.activePanel == panel) "none" else panel
        if (next != "trackpad") releaseAllHeldControls()
        _ui.update { it.copy(activePanel = next) }
        if (next == "trackpad" || next == "keyboard") ensureInputSocket()
    }

    fun setTrackpadSubMode(mode: String) {
        if (mode != "pad" && mode != "wasd") return
        releaseAllHeldControls()
        trackpadAcc.reset()
        _ui.update { it.copy(trackpadSubMode = mode) }
        ensureInputSocket()
    }

    fun setTrackpadSensitivity(level: Int) {
        val clamped = level.coerceIn(0, 2)
        trackpadAcc.reset()
        _ui.update { it.copy(trackpadSensitivity = clamped) }
    }

    fun toggleTrackpadGameRawMode() {
        val next = !_ui.value.trackpadGameRawMode
        trackpadAcc.reset()
        _ui.update { it.copy(trackpadGameRawMode = next) }
        showToast(if (next) "已开启 3D 游戏视角模式（原始相对鼠标）" else "已切回普通桌面光标模式")
    }

    fun setWasdMode(mode: String) {
        if (mode !in listOf("mouse", "wasd", "arrows")) return
        releaseAllHeldControls()
        _ui.update { it.copy(wasdMode = mode) }
        ensureInputSocket()
    }

    fun setWasdStepLevel(level: Int) {
        _ui.update { it.copy(wasdStepLevel = level.coerceIn(0, 2)) }
    }

    fun resetTrackpadAccum() {
        trackpadAcc.reset()
    }

    fun releaseAllHeldControls() {
        wasdHoldJobs.values.forEach { it.cancel() }
        wasdHoldJobs.clear()
        relFlushJob?.cancel()
        pendingRelX.set(0)
        pendingRelY.set(0)
        trackpadAcc.reset()
        if (!sendWsInput("""{"a":"release_all"}""")) {
            if (store.isPaired && _ui.value.status?.highRiskBlocked != true) {
                viewModelScope.launch { runCatching { api.sendTouchInput("release_all") } }
            }
        }
    }

    fun onWasdPress(dir: String) {
        if (_ui.value.status?.highRiskBlocked == true || _ui.value.status?.estopLocked == true) return
        ensureInputSocket()
        val mode = _ui.value.wasdMode
        if (mode == "mouse") {
            wasdHoldJobs.remove(dir)?.cancel()
            val step = TrackpadAccumulator.wasdStepPx(_ui.value.wasdStepLevel)
            val (ix, iy) = TrackpadAccumulator.wasdDirectionVector(dir, step)
            sendRelativeDeltaImmediate(ix, iy)
            wasdHoldJobs[dir] = viewModelScope.launch {
                delay(160) // Distinguishes crisp single pixel tap vs continuous hold glide
                val holdStart = System.currentTimeMillis()
                while (isActive && (_ui.value.activePanel == "trackpad" || _ui.value.fullscreen) && _ui.value.wasdMode == "mouse" && _ui.value.status?.estopLocked != true) {
                    val curStep = TrackpadAccumulator.wasdStepPx(_ui.value.wasdStepLevel)
                    val elapsed = System.currentTimeMillis() - holdStart
                    val accel = if (elapsed > 650) 1.6f else 1.0f
                    val tickPx = ((curStep * 0.65f) * accel).toInt().coerceAtLeast(1)
                    val (dx, dy) = TrackpadAccumulator.wasdDirectionVector(dir, tickPx)
                    sendRelativeDeltaImmediate(dx, dy)
                    delay(24) // ~42Hz smooth continuous aim
                }
            }
            return
        }
        val keyName = TrackpadAccumulator.wasdKeyForMode(dir, mode)
        onKeyHoldPress(keyName)
    }

    fun onWasdRelease(dir: String) {
        val mode = _ui.value.wasdMode
        wasdHoldJobs.remove(dir)?.cancel()
        if (mode == "mouse") return
        val keyName = TrackpadAccumulator.wasdKeyForMode(dir, mode)
        onKeyHoldRelease(keyName)
    }

    fun onKeyHoldPress(keyName: String) {
        if (_ui.value.status?.highRiskBlocked == true || _ui.value.status?.estopLocked == true) return
        ensureInputSocket()
        if (sendWsInput("""{"a":"key_down","key":"$keyName"}""")) return
        viewModelScope.launch {
            val r = api.sendTouchInput("key_down", key = keyName)
            if (!r.ok && (r.code == 403 || r.code == 423)) showToast(r.message)
        }
    }

    fun onKeyHoldRelease(keyName: String) {
        if (sendWsInput("""{"a":"key_up","key":"$keyName"}""")) return
        viewModelScope.launch {
            runCatching { api.sendTouchInput("key_up", key = keyName) }
        }
    }

    private fun sendRelativeDeltaImmediate(dx: Int, dy: Int) {
        if (dx == 0 && dy == 0) return
        val act = if (_ui.value.trackpadGameRawMode) "move_rel_raw" else "move_rel"
        if (sendWsInput("""{"a":"$act","dx":$dx,"dy":$dy}""")) return
        viewModelScope.launch { api.sendTouchInput(act, dx = dx, dy = dy) }
    }

    fun updateImeText(text: String) {
        _ui.update { it.copy(imeText = text) }
    }

    fun refreshWindows() {
        viewModelScope.launch {
            val r = api.getWindows()
            if (r.ok && r.data != null) {
                _ui.update { it.copy(windows = r.data) }
            }
        }
    }

    fun selectViewport(hwnd: Long?, title: String?) {
        clearStagedAttachment()
        viewModelScope.launch {
            val r = api.setViewport(hwnd = hwnd, title = title, includeHwnd = true)
            if (r.ok) {
                showToast(if (hwnd == null) "已切回整块电脑屏幕" else "已锁定桌面区域：${r.data}")
                refreshAll()
                refreshSnapshot()
            } else {
                showToast(r.message)
            }
        }
    }

    fun toggleWatchWindow() {
        val next = !(_ui.value.status?.brain?.watchActive == true)
        viewModelScope.launch {
            val r = api.setViewport(hwnd = null, includeHwnd = false, watch = next)
            if (r.ok) {
                showToast(if (next) "已关注此画面：画面暂时稳定时会提醒你查看（不代表任务已完成）" else "已取消画面关注")
                refreshAll()
            } else {
                showToast(r.message)
            }
        }
    }

    fun trackpadMove(dx: Float, dy: Float) {
        if (_ui.value.status?.highRiskBlocked == true || _ui.value.status?.estopLocked == true) return
        val (sx, sy) = trackpadAcc.accumulate(dx, dy, _ui.value.trackpadSensitivity)
        if (sx == 0 && sy == 0) return
        pendingRelX.addAndGet(sx)
        pendingRelY.addAndGet(sy)
        if (relFlushJob?.isActive == true) return
        ensureInputSocket()
        relFlushJob = viewModelScope.launch {
            while (isActive && (pendingRelX.get() != 0 || pendingRelY.get() != 0)) {
                val rx = pendingRelX.getAndSet(0)
                val ry = pendingRelY.getAndSet(0)
                if ((_ui.value.activePanel != "trackpad" && !_ui.value.fullscreen) || _ui.value.status?.estopLocked == true) break
                val act = if (_ui.value.trackpadGameRawMode) "move_rel_raw" else "move_rel"
                if (rx != 0 || ry != 0) {
                    if (sendWsInput("""{"a":"$act","dx":$rx,"dy":$ry}""")) {
                        delay(10) // 100Hz ultra-low-latency WebSocket streaming
                    } else {
                        api.sendTouchInput(act, dx = rx, dy = ry)
                        delay(24)
                    }
                } else {
                    delay(10)
                }
            }
        }
    }

    fun trackpadClick(right: Boolean = false, doubleClick: Boolean = false) {
        val act = when {
            right -> "right_click_here"
            doubleClick -> "double_here"
            else -> "click_here"
        }
        if (sendWsInput("""{"a":"$act"}""")) return
        viewModelScope.launch {
            val r = api.sendTouchInput(act)
            if (!r.ok && (r.code == 403 || r.code == 423)) showToast(r.message)
        }
    }

    fun toggleTrackpadDrag() {
        val next = !_ui.value.trackpadDragging
        _ui.update { it.copy(trackpadDragging = next) }
        val act = if (next) "mouse_down_here" else "mouse_up_here"
        if (sendWsInput("""{"a":"$act"}""")) return
        viewModelScope.launch {
            val r = api.sendTouchInput(act)
            if (!r.ok && (r.code == 403 || r.code == 423)) {
                _ui.update { it.copy(trackpadDragging = false) }
                showToast(r.message)
            }
        }
    }

    fun sendImeTextToPc(pressEnter: Boolean = false) {
        val txt = _ui.value.imeText
        if (txt.isEmpty()) return
        viewModelScope.launch {
            val r = api.sendTouchInput("paste_text", text = txt)
            if (!r.ok) {
                showToast(r.message)
                return@launch
            }
            _ui.update { if (it.imeText == txt) it.copy(imeText = "") else it }
            if (pressEnter) {
                delay(60)
                api.sendTouchInput("press", keys = listOf("return"))
            }
            showToast(if (pressEnter) "已输入到电脑并回车" else "已输入到电脑当前光标处")
        }
    }

    fun uploadUriToPc(context: Context, uri: Uri, autoPaste: Boolean = true) {
        viewModelScope.launch {
            _ui.update { it.copy(uploadingFile = true) }
            val result = withContext(Dispatchers.IO) {
                runCatching {
                    var name = "file_${System.currentTimeMillis()}"
                    context.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
                        if (c.moveToFirst()) {
                            val idx = c.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                            if (idx >= 0) {
                                val got = c.getString(idx)
                                if (!got.isNullOrBlank()) name = got
                            }
                        }
                    }
                    val bytes = context.contentResolver.openInputStream(uri)?.use { it.readBytes() }
                        ?: throw IllegalStateException("无法读取所选文件")
                    if (bytes.size > 30 * 1024 * 1024) {
                        throw IllegalStateException("文件超过 30MB 限制")
                    }
                    name to bytes
                }
            }
            result.onFailure {
                _ui.update { s -> s.copy(uploadingFile = false) }
                showToast("读取文件失败：${it.message}")
            }.onSuccess { (name, bytes) ->
                val res = api.uploadFile(name, bytes, autoPaste = autoPaste)
                _ui.update { s -> s.copy(uploadingFile = false) }
                showToast(res.data ?: res.message)
            }
        }
    }

    fun acknowledgeStaleTask(localId: Int, resolution: String = "verified") {
        viewModelScope.launch {
            val r = api.acknowledgeTask(localId, resolution)
            if (r.ok) {
                showToast("任务 #$localId 已标记为人工核查")
            } else {
                showToast(r.message.ifBlank { "核查确认失败" })
            }
            refreshAll()
        }
    }

    // -- In-App OTA Self-Update (PC Local + GitHub Releases Cloud Mirror + SHA-256 Verified) --

    private fun pickNewerUpdate(a: ApkUpdateInfo?, b: ApkUpdateInfo?): ApkUpdateInfo? = when {
        a == null -> b
        b == null -> a
        b.versionCode > a.versionCode -> b
        else -> a
    }

    fun dismissUpdateBanner() {
        val code = _ui.value.availableUpdate?.versionCode ?: return
        _ui.update { it.copy(dismissedUpdateCode = code) }
    }

    fun checkForUpdatesManual() {
        viewModelScope.launch {
            showToast("正在检查电脑端与 GitHub 云端更新…")
            val stRes = api.getStatus()
            val localApk = stRes.data?.apk?.takeIf { it.available && it.versionCode > BuildConfig.VERSION_CODE }
            val cloudRes = api.checkCloudRelease()
            val cloudApk = cloudRes.data?.takeIf { it.available && it.versionCode > BuildConfig.VERSION_CODE }
            lastCloudCheckMs = System.currentTimeMillis()
            val best = pickNewerUpdate(localApk, cloudApk)
            if (best != null) {
                _ui.update { it.copy(availableUpdate = best, dismissedUpdateCode = 0) }
                val srcLabel = if (best.source == "github") "云端 GitHub" else "电脑端"
                showToast("发现${srcLabel}新版本 v${best.version}，点击「一键更新」即可升级")
            } else if (!stRes.ok && !cloudRes.ok) {
                showToast("检查更新失败：${cloudRes.message.ifBlank { stRes.message }}")
            } else {
                _ui.update { it.copy(availableUpdate = null) }
                showToast("已是最新版本 v${BuildConfig.VERSION_NAME}")
            }
        }
    }

    fun startApkUpdate() {
        val apk = _ui.value.availableUpdate ?: _ui.value.status?.apk?.takeIf {
            it.available && it.versionCode > BuildConfig.VERSION_CODE
        }
        if (apk == null) {
            showToast("当前已是最新版本")
            return
        }
        if (_ui.value.updateDownloading) return
        _ui.update { it.copy(updateDownloading = true, updateProgress = 0) }
        viewModelScope.launch {
            val dir = File(getApplication<Application>().cacheDir, "updates")
            val target = File(dir, "freefall-pilot-${apk.versionCode}.apk")
            val res = api.downloadApk(
                targetFile = target,
                downloadPath = apk.downloadPath,
                expectedSha256 = apk.sha256,
                downloadUrls = apk.downloadUrls,
                onProgress = { pct ->
                    _ui.update { it.copy(updateProgress = pct) }
                },
            )
            if (res.ok && res.data != null) {
                _ui.update {
                    it.copy(
                        updateDownloading = false,
                        updateProgress = 100,
                        updateReadyApkPath = res.data.absolutePath,
                        updateInstallTick = it.updateInstallTick + 1,
                    )
                }
            } else {
                _ui.update { it.copy(updateDownloading = false, updateProgress = 0) }
                showToast(res.message.ifBlank { "更新包下载失败" })
            }
        }
    }

    fun retryPendingInstall() {
        val path = _ui.value.updateReadyApkPath ?: return
        if (!File(path).exists()) return
        _ui.update { it.copy(updateInstallTick = it.updateInstallTick + 1) }
    }

    fun emergencyStop() {
        if (_ui.value.stopPending) return
        releaseAllHeldControls()
        closeInputSocket()
        cancelVoiceRecording()
        clearStagedAttachment()
        _ui.update { it.copy(replyTargetTask = null, stopPending = true, activePanel = "none", trackpadDragging = false) }
        viewModelScope.launch {
            val r = api.emergencyStop()
            val receipt = r.data ?: StopReceipt(
                ok = false,
                localBlocked = false,
                stopStatus = "unconfirmed",
                via = "error",
                elapsedMs = 0,
                unconfirmedCount = 0,
            )
            _ui.update { it.copy(lastStopReceipt = receipt, stopPending = false) }
            showToast(r.message.ifBlank { "尚未确认急停生效，请检查连接和电脑状态" })
            refreshAll()
        }
    }

    // -- Native Hold-to-Talk Microphone (Upfront ASR Probe + Immutable Snapshot + Zero-Misroute Guard) --

    private fun freezeVoiceSnapshot(forcePcDirect: Boolean): VoiceRecordingSnapshot {
        val cur = _ui.value
        val sid = UUID.randomUUID().toString()
        val snap = VoiceRecordingSnapshot(
            voiceSessionId = sid,
            hostBaseUrl = cur.baseUrl,
            deviceName = cur.deviceName,
            pcDirect = forcePcDirect || cur.selectedTab == 1,
            targetAgent = cur.replyTargetTask?.agent ?: cur.selectedAgent,
            replyTargetTask = cur.replyTargetTask,
            requestedModel = cur.requestedModel,
            selectionVersion = cur.selectionVersion,
        )
        activeVoiceSessionId = sid
        activeVoiceSnapshot = snap
        activeVoicePcDirect = snap.pcDirect
        return snap
    }

    fun startVoiceRecording(forcePcDirect: Boolean = false): Boolean {
        val snap = freezeVoiceSnapshot(forcePcDirect)
        // Upfront ASR probe: if PC lacks offline ASR, launch Android system speech ONCE instead of forcing a retry!
        val asr = _ui.value.status?.asrCapabilities
        if (asr != null && !asr.pcAsrReady) {
            _ui.update {
                it.copy(
                    phoneVoiceFallbackTick = it.phoneVoiceFallbackTick + 1,
                    phoneVoiceFallbackPcDirect = snap.pcDirect,
                )
            }
            if (!store.phoneVoiceConsentGiven) {
                store.phoneVoiceConsentGiven = true
                showToast("电脑未装离线语音，已直接启用手机系统识别（可能联网）")
            }
            return false
        }
        val ok = recorder.start { amp ->
            _ui.update { it.copy(micAmplitude = amp) }
        }
        if (ok) {
            _ui.update { it.copy(isRecording = true, micAmplitude = 0.1f, voiceForcePcDirect = snap.pcDirect) }
            viewModelScope.launch { runCatching { api.resolveVoiceIntent("", applySwitch = false, voiceState = "listening") } }
        } else {
            showToast("麦克风初始化失败，请确认录音权限已授予")
        }
        return ok
    }

    fun stopVoiceRecordingAndTranscribe() {
        if (!_ui.value.isRecording) return
        val snap = activeVoiceSnapshot ?: freezeVoiceSnapshot(activeVoicePcDirect)
        val tRelease = System.nanoTime()
        // Immediate UI feedback: drop recording animation before IO stop/WAV wrap
        _ui.update { it.copy(isRecording = false, micAmplitude = 0f, isTranscribing = true) }
        voiceJob = viewModelScope.launch {
            val wav = recorder.stopAndBuildWavAsync()
            val stopMs = (System.nanoTime() - tRelease) / 1_000_000.0
            launch { runCatching { api.reportClientDiagnostics(mapOf("voice_stop_ms" to stopMs)) } }
            if (wav == null) {
                _ui.update { it.copy(isTranscribing = false, voiceForcePcDirect = false) }
                showToast("说话时间太短，请按住多说一会")
                return@launch
            }
            if (snap.pcDirect) {
                val res = api.transcribeAndExecuteWav(wav)
                if (!isActive) return@launch
                _ui.update { it.copy(isTranscribing = false, voiceForcePcDirect = false) }
                val decision = evaluateCurrentVoiceTarget(snap)
                val data = res.data
                if (res.ok && data != null) {
                    if (decision is VoiceDeliveryDecision.KeepInDraft) {
                        updateInput(data.transcript)
                        showToast(decision.reason)
                        return@launch
                    }
                    when {
                        data.confirmRequired -> {
                            showToast("「${data.transcript}」需在确认卡片中核对")
                            refreshAll()
                        }
                        data.executed -> {
                            showToast(data.execMessage.ifBlank { "已执行：${data.transcript}" })
                            if (!data.execOk) refreshAll()
                        }
                        else -> sendSystemCommand(data.transcript)
                    }
                } else if (res.confirmRequired) {
                    _ui.update {
                        it.copy(
                            phoneVoiceFallbackTick = it.phoneVoiceFallbackTick + 1,
                            phoneVoiceFallbackPcDirect = true,
                        )
                    }
                    showToast("电脑未装离线语音模型，已切至手机语音识别（可能联网）")
                } else {
                    showToast(res.message)
                }
                return@launch
            }

            val res = api.transcribeWav(wav)
            if (!isActive) return@launch
            val textMs = (System.nanoTime() - tRelease) / 1_000_000.0
            _ui.update { it.copy(isTranscribing = false, voiceForcePcDirect = false) }
            if (res.ok && !res.data.isNullOrBlank()) {
                launch { runCatching { api.reportClientDiagnostics(mapOf("voice_text_ms" to textMs)) } }
                handleRecognizedTranscript(res.data.trim(), snap)
            } else if (res.confirmRequired) {
                _ui.update {
                    it.copy(
                        phoneVoiceFallbackTick = it.phoneVoiceFallbackTick + 1,
                        phoneVoiceFallbackPcDirect = false,
                    )
                }
                showToast("电脑未装离线语音模型，已切至手机语音识别（可能联网）")
            } else {
                showToast(res.message)
            }
        }
    }

    private fun evaluateCurrentVoiceTarget(snap: VoiceRecordingSnapshot): VoiceDeliveryDecision {
        val cur = _ui.value
        return VoiceAndScreenLogic.evaluateVoiceCallbackTarget(
            snapshot = snap,
            activeVoiceSessionId = activeVoiceSessionId,
            currentHostBaseUrl = cur.baseUrl,
            currentAgent = cur.replyTargetTask?.agent ?: cur.selectedAgent,
            currentReplyTaskId = cur.replyTargetTask?.localId,
            currentTab = cur.selectedTab,
            currentSelectionVersion = cur.selectionVersion,
            estopLocked = cur.status?.estopLocked == true || cur.stopPending,
        )
    }

    private suspend fun handleRecognizedTranscript(transcript: String, snap: VoiceRecordingSnapshot) {
        val decision = evaluateCurrentVoiceTarget(snap)
        if (decision is VoiceDeliveryDecision.KeepInDraft) {
            updateInput(transcript)
            showToast(decision.reason)
            viewModelScope.launch { runCatching { api.reportClientDiagnostics(emptyMap(), mapOf("voice_draft_fallbacks" to 1)) } }
            return
        }
        // Deterministic voice intent routing (switch / one-shot / model / pc-cmd / stop / ambiguous)
        val resolved = api.resolveVoiceIntent(transcript, applySwitch = true, voiceState = "idle")
        if (resolved.ok && resolved.data != null) {
            val (intent, confirmedSel) = resolved.data
            when (intent.kind) {
                "stop_takeover" -> {
                    emergencyStop()
                    return
                }
                "pc_command" -> {
                    if (intent.payload.isNotBlank()) sendSystemCommand(intent.payload)
                    return
                }
                "switch_agent" -> {
                    if (confirmedSel != null) {
                        store.selectedAgent = confirmedSel.selectedAgent
                        _ui.update {
                            it.copy(
                                selectedAgent = confirmedSel.selectedAgent,
                                selectionVersion = confirmedSel.selectionVersion,
                                selectionConfirmed = true,
                                selectionLegacyUnconfirmed = false,
                                agentSwitchingTo = null,
                                requestedModel = confirmedSel.requestedModel,
                            )
                        }
                        showToast("已切换至 ${confirmedSel.shortName} · ${confirmedSel.modelLabel.ifBlank { "模型未回传" }}")
                    } else {
                        showToast(intent.switchError ?: "切换助手未成功，保留原选择")
                    }
                    return
                }
                "ambiguous" -> {
                    updateInput(intent.payload.ifBlank { transcript })
                    _ui.update {
                        it.copy(
                            ambiguousVoiceCandidates = intent.candidates,
                            pendingVoiceDraftPayload = intent.payload,
                        )
                    }
                    showToast("目标助手存在多个匹配，请点选候选助手")
                    return
                }
                "oneshot_delegate" -> {
                    val target = intent.targetAgent
                    if (!target.isNullOrBlank() && intent.payload.isNotBlank()) {
                        if (_ui.value.voiceAutoSend) {
                            showToast("本次交给 ${intent.targetName ?: target}（默认助手不变）")
                            submitInput(overrideText = intent.payload, overrideAgent = target)
                        } else {
                            updateInput(transcript)
                            showToast("识别为单次交给 ${intent.targetName ?: target}，核对后点发送")
                        }
                        return
                    }
                }
                "model_request" -> {
                    if (!intent.requestedModel.isNullOrBlank() && intent.payload.isNotBlank()) {
                        if (_ui.value.voiceAutoSend) {
                            submitInput(overrideText = intent.payload, overrideRequestedModel = intent.requestedModel)
                        } else {
                            updateInput(transcript)
                            showToast("要求使用模型 ${intent.requestedModel}，核对后点发送")
                        }
                        return
                    }
                }
            }
        }
        // Normal utterance: respect voiceAutoSend and strictly use frozen snapshot target!
        if (_ui.value.voiceAutoSend) {
            submitInput(overrideText = transcript, overrideAgent = snap.targetAgent)
        } else {
            updateInput(transcript)
            showToast("已识别到输入框，核对后点发送")
        }
    }

    fun triggerPhoneVoiceInput(forcePcDirect: Boolean = false) {
        val snap = freezeVoiceSnapshot(forcePcDirect)
        _ui.update {
            it.copy(
                phoneVoiceFallbackTick = it.phoneVoiceFallbackTick + 1,
                phoneVoiceFallbackPcDirect = snap.pcDirect,
            )
        }
    }

    fun onPhoneSpeechRecognized(text: String?) {
        val cleaned = text?.trim().orEmpty()
        if (cleaned.isBlank()) return
        val snap = activeVoiceSnapshot ?: freezeVoiceSnapshot(_ui.value.phoneVoiceFallbackPcDirect)
        val decision = evaluateCurrentVoiceTarget(snap)
        if (decision is VoiceDeliveryDecision.KeepInDraft) {
            updateInput(cleaned)
            showToast(decision.reason)
            return
        }
        if (snap.pcDirect) {
            sendSystemCommand(cleaned)
        } else {
            viewModelScope.launch { handleRecognizedTranscript(cleaned, snap) }
        }
    }

    fun cancelVoiceRecording() {
        activeVoiceSessionId = ""
        activeVoiceSnapshot = null
        voiceJob?.cancel()
        recorder.cancel()
        activeVoicePcDirect = false
        _ui.update { it.copy(isRecording = false, isTranscribing = false, voiceForcePcDirect = false, micAmplitude = 0f) }
    }
}
