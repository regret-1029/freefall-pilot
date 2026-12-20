package com.freefall.pilot.ui

import android.app.Application
import android.graphics.Bitmap
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.freefall.pilot.audio.VoiceRecorder
import com.freefall.pilot.data.PilotStatus
import com.freefall.pilot.data.PilotStore
import com.freefall.pilot.data.TaskItem
import com.freefall.pilot.net.PilotApi
import com.freefall.pilot.service.PilotEventRelay
import com.freefall.pilot.service.PilotForegroundService
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

data class PilotUiState(
    val isPaired: Boolean = false,
    val baseUrl: String = "",
    val lanUrl: String = "",
    val remoteUrl: String = "",
    val deviceName: String = "Windows-PC",
    val darkTheme: Boolean = false,
    val selectedTab: Int = 0, // 0 = AI Takeover, 1 = System Commands
    val selectedAgent: String = "codex",
    val attachScreenshot: Boolean = true,
    val voiceAutoSend: Boolean = false,
    val autoSendRelay: Boolean = true,
    val guideDismissed: Boolean = false,
    val touchControlEnabled: Boolean = false,
    val streaming: Boolean = true,
    val zoomed: Boolean = false,
    val status: PilotStatus? = null,
    val tasks: List<TaskItem> = emptyList(),
    val screenBitmap: Bitmap? = null,
    val inputText: String = "",
    val replyTargetId: Int? = null,
    val isRecording: Boolean = false,
    val isTranscribing: Boolean = false,
    val micAmplitude: Float = 0f,
    val toastMessage: String? = null,
    val pairingBusy: Boolean = false,
    val pairingError: String? = null,
    val nowSec: Long = System.currentTimeMillis() / 1000,
)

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
            attachScreenshot = store.attachScreenshot,
            voiceAutoSend = store.voiceAutoSend,
            autoSendRelay = store.autoSendRelay,
            guideDismissed = store.guideDismissed,
        ),
    )
    val ui: StateFlow<PilotUiState> = _ui.asStateFlow()

    private var inForeground = false
    private var mjpegJob: Job? = null
    private var refreshDebounceJob: Job? = null

    init {
        // Tick countdown timers only while in foreground with active confirms
        viewModelScope.launch {
            while (isActive) {
                delay(1000)
                if (inForeground && _ui.value.status?.pendingConfirms?.isNotEmpty() == true) {
                    _ui.update { it.copy(nowSec = System.currentTimeMillis() / 1000) }
                }
            }
        }
        // Subscribe to single SSE relay owned by PilotForegroundService (zero duplicate sockets)
        viewModelScope.launch {
            PilotEventRelay.events.collect {
                if (inForeground && store.isPaired) {
                    scheduleDebouncedRefresh()
                }
            }
        }
        if (store.isPaired) {
            runCatching { PilotForegroundService.start(getApplication()) }
        }
    }

    override fun onCleared() {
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
            refreshAll()
            if (_ui.value.streaming) startMjpegLoop() else refreshSnapshot()
        } else {
            mjpegJob?.cancel()
            mjpegJob = null
            if (_ui.value.isRecording) cancelVoiceRecording()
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
        _ui.update { it.copy(selectedTab = tab, replyTargetId = if (tab == 1) null else it.replyTargetId) }
    }

    fun selectAgent(agentId: String) {
        store.selectedAgent = agentId
        _ui.update { it.copy(selectedAgent = agentId, replyTargetId = null) }
    }

    fun toggleAttachScreenshot() {
        val next = !_ui.value.attachScreenshot
        store.attachScreenshot = next
        _ui.update { it.copy(attachScreenshot = next) }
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
        showToast(if (next) "已开启：核对窗口后自动粘贴发送（绝不误发微信）" else "已切换：仅复制到电脑剪贴板，不自动回车")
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
        showToast("已保存双地址容灾配置")
    }

    fun toggleTouchControl() {
        if (_ui.value.status?.highRiskBlocked == true && !_ui.value.touchControlEnabled) {
            showToast("公网穿透模式下已禁用直接触控注入")
            return
        }
        val next = !_ui.value.touchControlEnabled
        _ui.update { it.copy(touchControlEnabled = next) }
        showToast(if (next) "已开启精确触控：点画面=左键，长按=右键" else "已关闭触控点击")
    }

    fun toggleZoom() {
        _ui.update { it.copy(zoomed = !it.zoomed) }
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

    fun refreshSnapshot() {
        viewModelScope.launch {
            val bmp = api.fetchSnapshot()
            if (bmp != null) _ui.update { it.copy(screenBitmap = bmp) }
        }
    }

    fun updateInput(text: String) {
        _ui.update { it.copy(inputText = text) }
    }

    fun setReplyTarget(localId: Int?) {
        _ui.update { it.copy(replyTargetId = localId, selectedTab = 0) }
        if (localId != null) showToast("接下来发送的内容将续聊任务 #$localId")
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
                        pairingBusy = false,
                        pairingError = null,
                    )
                }
                showToast(res.message)
                runCatching { PilotForegroundService.start(getApplication()) }
                if (inForeground) {
                    refreshAll()
                    if (_ui.value.streaming) startMjpegLoop()
                }
            } else {
                _ui.update { it.copy(pairingBusy = false, pairingError = res.message) }
            }
        }
    }

    fun unpair() {
        mjpegJob?.cancel()
        mjpegJob = null
        PilotForegroundService.stop(getApplication())
        store.clearPairing()
        _ui.update {
            it.copy(
                isPaired = false,
                status = null,
                tasks = emptyList(),
                screenBitmap = null,
                replyTargetId = null,
            )
        }
    }

    // -- Live Data ----------------------------------------------------------

    fun refreshAll() {
        if (!store.isPaired) return
        viewModelScope.launch {
            val stRes = api.getStatus()
            if (stRes.code == 401) {
                showToast("设备会话已被吊销或过期，请重新扫码配对")
                unpair()
                return@launch
            }
            val tkRes = api.getTasks(40)
            _ui.update {
                val st = stRes.data ?: it.status
                // Ensure selectedAgent stays valid after trimming agents
                val validIds = st?.agents?.map { a -> a.id }.orEmpty()
                val agent = if (validIds.isNotEmpty() && it.selectedAgent !in validIds) validIds.first() else it.selectedAgent
                it.copy(
                    baseUrl = store.baseUrl,
                    selectedAgent = agent,
                    status = st,
                    deviceName = st?.deviceName ?: it.deviceName,
                    tasks = tkRes.data ?: it.tasks,
                    touchControlEnabled = if (st?.highRiskBlocked == true) false else it.touchControlEnabled,
                    nowSec = System.currentTimeMillis() / 1000,
                )
            }
        }
    }

    private fun startMjpegLoop() {
        mjpegJob?.cancel()
        mjpegJob = viewModelScope.launch {
            while (isActive && inForeground && store.isPaired && _ui.value.streaming) {
                api.streamMjpeg { bmp ->
                    if (inForeground) {
                        _ui.update { it.copy(screenBitmap = bmp) }
                    }
                }
                if (inForeground) delay(1500)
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

    fun submitInput(overrideText: String? = null) {
        val text = (overrideText ?: _ui.value.inputText).trim()
        if (text.isBlank()) return
        if (overrideText == null) _ui.update { it.copy(inputText = "") }

        viewModelScope.launch {
            val cur = _ui.value
            if (cur.selectedTab == 1) {
                sendSystemCommand(text)
                return@launch
            }
            val replyId = cur.replyTargetId
            if (replyId != null) {
                _ui.update { it.copy(replyTargetId = null) }
                val r = api.replyTask(replyId, text, cur.attachScreenshot)
                showToast(if (r.ok) "已续聊任务 #${r.data}" else r.message)
                refreshAll()
                return@launch
            }
            val r = api.submitTask(
                agent = cur.selectedAgent,
                text = text,
                attachScreenshot = cur.selectedAgent == "codex" && cur.attachScreenshot,
                autoSend = cur.autoSendRelay,
            )
            val label = cur.status?.agents?.find { it.id == cur.selectedAgent }?.shortName ?: cur.selectedAgent
            showToast(if (r.ok) "已发给 $label 处理" else r.message)
            refreshAll()
        }
    }

    fun answerNeedsInput(localId: Int, answer: String) {
        val cleaned = answer.trim()
        if (cleaned.isBlank()) return
        viewModelScope.launch {
            val r = api.replyTask(localId, cleaned, _ui.value.attachScreenshot)
            showToast(if (r.ok) "已作为新任务 #${r.data} 继续" else r.message)
            refreshAll()
        }
    }

    fun sendSystemCommand(text: String) {
        viewModelScope.launch {
            val r = api.submitCommand(text)
            when {
                r.confirmRequired -> showToast("高风险命令：请在上方确认卡片二次确认")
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
                r.confirmRequired -> showToast("开启「会动鼠标打字」请在上方橙色卡片点击批准")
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
                r.confirmRequired -> showToast("开启「完全控制电脑」请在上方橙色卡片点击批准")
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
            if (!r.ok && r.code == 403) showToast(r.message)
        }
    }

    fun sendQuickKeys(keys: List<String>) {
        viewModelScope.launch {
            val r = api.sendTouchInput("press", keys = keys)
            if (!r.ok && r.code == 403) showToast(r.message)
        }
    }

    fun sendScroll(dy: Int) {
        viewModelScope.launch {
            val r = api.sendTouchInput("scroll", dy = dy)
            if (!r.ok && r.code == 403) showToast(r.message)
        }
    }

    fun emergencyStop() {
        _ui.update { it.copy(replyTargetId = null) }
        viewModelScope.launch {
            val r = api.emergencyStop()
            showToast(r.message)
            refreshAll()
        }
    }

    // -- Native Hold-to-Talk Microphone (Works over LAN HTTP!) --------------

    fun startVoiceRecording(): Boolean {
        val ok = recorder.start { amp ->
            _ui.update { it.copy(micAmplitude = amp) }
        }
        if (ok) {
            _ui.update { it.copy(isRecording = true, micAmplitude = 0.1f) }
        } else {
            showToast("麦克风初始化失败，请确认录音权限已授予")
        }
        return ok
    }

    fun stopVoiceRecordingAndTranscribe() {
        if (!_ui.value.isRecording) return
        _ui.update { it.copy(isRecording = false, micAmplitude = 0f, isTranscribing = true) }
        viewModelScope.launch {
            val wav = recorder.stopAndBuildWav()
            if (wav == null) {
                _ui.update { it.copy(isTranscribing = false) }
                showToast("说话时间太短，请按住多说一会")
                return@launch
            }
            val res = api.transcribeWav(wav)
            _ui.update { it.copy(isTranscribing = false) }
            if (res.ok && !res.data.isNullOrBlank()) {
                val transcript = res.data
                if (_ui.value.voiceAutoSend) {
                    showToast("已识别并发送：$transcript")
                    submitInput(overrideText = transcript)
                } else {
                    _ui.update { it.copy(inputText = transcript) }
                    showToast("已识别到输入框，核对后点发送")
                }
            } else {
                showToast(res.message)
            }
        }
    }

    fun cancelVoiceRecording() {
        recorder.cancel()
        _ui.update { it.copy(isRecording = false, micAmplitude = 0f) }
    }
}
