package com.freefall.pilot.service

import android.app.*
import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.os.Build
import android.os.IBinder
import androidx.core.app.NotificationCompat
import com.freefall.pilot.BuildConfig
import com.freefall.pilot.MainActivity
import com.freefall.pilot.R
import com.freefall.pilot.data.PilotStore
import com.freefall.pilot.net.PilotApi
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.asSharedFlow
import okhttp3.sse.EventSource

/** Single in-process SSE event relay so ViewModel never opens a duplicate socket. */
object PilotEventRelay {
    private val _events = MutableSharedFlow<String>(extraBufferCapacity = 32)
    val events: SharedFlow<String> = _events.asSharedFlow()

    private val _reconnectRequests = MutableSharedFlow<Unit>(extraBufferCapacity = 4)
    val reconnectRequests: SharedFlow<Unit> = _reconnectRequests.asSharedFlow()

    fun emit(type: String) {
        _events.tryEmit(type)
    }

    fun requestSseReconnect() {
        _reconnectRequests.tryEmit(Unit)
    }
}

/**
 * Keeps ONE single SSE connection alive across the whole app and drives
 * Android 16 progress/ongoing notifications + high-priority approval alerts with one-tap E-Stop.
 */
class PilotForegroundService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private lateinit var store: PilotStore
    private lateinit var api: PilotApi
    private var sse: EventSource? = null
    private var lastEventId: String? = null
    private var reconnectJob: Job? = null

    override fun onCreate() {
        super.onCreate()
        store = PilotStore(this)
        api = PilotApi(store)
        ensureChannels()
        scope.launch {
            PilotEventRelay.reconnectRequests.collect {
                if (store.isPaired) {
                    reconnectJob?.cancel()
                    connectSse()
                }
            }
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (!store.isPaired) {
            stopSelf()
            return START_NOT_STICKY
        }
        startForeground(
            LIVE_NOTIF_ID,
            buildLiveNotification(
                title = "已连接 · ${store.deviceName}",
                text = "正在监听 PC 智能体状态与审批通知",
                progress = -1,
                accentColor = COLOR_EMERALD,
            ),
        )
        connectSse()
        return START_STICKY
    }

    override fun onDestroy() {
        reconnectJob?.cancel()
        sse?.cancel()
        scope.cancel()
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    private fun connectSse() {
        sse?.cancel()
        if (!store.isPaired) return
        sse = api.openSse(
            lastEventId = lastEventId,
            onOpen = {
                updateLive(
                    title = "已连接 · ${store.deviceName}",
                    text = "正在监听 PC 智能体状态与审批通知",
                    progress = -1,
                    accentColor = COLOR_EMERALD,
                )
                PilotEventRelay.emit("sse.connected")
            },
            onEvent = { type, id, obj ->
                if (!id.isNullOrBlank()) lastEventId = id
                PilotEventRelay.emit(type)
                val rawAgent = obj?.optString("agent").orEmpty().lowercase()
                val agent = when (rawAgent) {
                    "codex" -> "GPT"
                    "antigravity" -> "Antigravity"
                    "gemini" -> "Gemini"
                    "dsh" -> "DeepSeek"
                    "workbuddy" -> "WorkBuddy"
                    "doubao" -> "豆包"
                    "freefall", "" -> "Freefall"
                    else -> rawAgent
                }
                val text = obj?.optString("text").orEmpty()
                val summary = obj?.optString("summary").orEmpty()
                val reply = obj?.optString("reply").orEmpty()
                val question = obj?.optString("question").orEmpty()

                when (type) {
                    "task.created" -> updateLive(
                        title = "指令已送达 · ${store.deviceName}",
                        text = "$agent 正在接手：${text.take(80)}",
                        progress = 20,
                        accentColor = COLOR_AZURE,
                        useTimer = true,
                    )
                    "task.running" -> updateLive(
                        title = "$agent · 执行中",
                        text = text.ifBlank { "任务正在电脑上执行…" },
                        progress = 55,
                        accentColor = COLOR_EMERALD,
                        useTimer = true,
                    )
                    "confirm.required" -> {
                        val body = summary.ifBlank { "敏感操作需要你在手机批准" }
                        updateLive("$agent · 需要你审批操作", body, progress = 75, accentColor = COLOR_AMBER)
                        postUrgentAlert("$agent · 需要你审批操作", body)
                    }
                    "task.needs_input" -> {
                        val body = question.ifBlank { "点开任务补充信息后继续" }
                        updateLive("$agent · 需要你回答", body, progress = 75, accentColor = COLOR_AMBER)
                        postUrgentAlert("$agent · 需要你回答", body)
                    }
                    "task.completed" -> {
                        val body = reply.ifBlank { text }.ifBlank { "点开查看这轮回复" }
                        updateLive("已收到回复 · $agent", body.take(120), progress = 100, accentColor = COLOR_EMERALD)
                        postUrgentAlert("$agent · 已收到回复", body.take(120))
                    }
                    "task.relayed" -> {
                        val outcome = obj?.optString("outcome").orEmpty()
                        val title = when (outcome) {
                            "copied" -> "$agent · 已复制，尚未发送"
                            "launch_requested" -> "$agent · 已请求打开，请查看电脑"
                            else -> "$agent · 已尝试发送，等待核实"
                        }
                        val body = reply.ifBlank { text }.ifBlank { "请查看电脑画面核实" }
                        updateLive(title, body.take(120), progress = -1, accentColor = COLOR_AZURE)
                    }
                    "task.previewed" -> {
                        updateLive("$agent · 已演练（未操作电脑）", text.ifBlank { "仅生成操作预览，未改动电脑" }, progress = -1, accentColor = COLOR_AZURE)
                    }
                    "task.failed" -> {
                        val err = obj?.optString("error").orEmpty().ifBlank { reply }.ifBlank { "任务执行失败" }
                        updateLive("$agent · 执行失败", err.take(120), progress = -1, accentColor = COLOR_DANGER)
                        postUrgentAlert("$agent · 执行失败", err.take(120))
                    }
                    "window.ready" -> {
                        val winTitle = obj?.optString("title").orEmpty().ifBlank { "关注的画面" }
                        val body = obj?.optString("message").orEmpty().ifBlank { "画面暂时稳定，点开查看（不代表任务已完成）" }
                        updateLive("$winTitle · 画面暂时稳定", body, progress = -1, accentColor = COLOR_AZURE)
                        postUrgentAlert("$winTitle · 画面暂时稳定", body)
                    }
                    "stop.result" -> {
                        val status = obj?.optString("stop_status").orEmpty()
                        if (status == "confirmed") {
                            updateLive("急停已确认生效", "本机输入与任务已停止，需手动恢复控制", progress = -1, accentColor = COLOR_DANGER)
                        } else {
                            updateLive("本机已停止，仍有任务需核查", "请点开查看未能确认停止的外部任务", progress = -1, accentColor = COLOR_AMBER)
                            postUrgentAlert("急停部分确认 · 请核查电脑", "本机已拦截输入，仍有外部任务需要你核实")
                        }
                    }
                    "control.resumed" -> updateLive(
                        title = "已恢复控制 · ${store.deviceName}",
                        text = "当前为安全低权限模式",
                        progress = -1,
                        accentColor = COLOR_EMERALD,
                    )
                    "task.stopped" -> updateLive(
                        title = "任务已停止 · $agent",
                        text = reply.ifBlank { "任务已中止" }.take(120),
                        progress = -1,
                        accentColor = COLOR_DANGER,
                    )
                    "task.acknowledged" -> updateLive(
                        title = "已人工核查 · $agent",
                        text = "已记录电脑核查确认",
                        progress = -1,
                        accentColor = COLOR_EMERALD,
                    )
                    "freefall.down" -> updateLive(
                        title = "电脑连接中断 · ${store.deviceName}",
                        text = "正在等待重连…",
                        progress = -1,
                        accentColor = COLOR_DANGER,
                    )
                    "freefall.up" -> updateLive(
                        title = "已连接 · ${store.deviceName}",
                        text = "电脑在线，随时可语音指挥",
                        progress = -1,
                        accentColor = COLOR_EMERALD,
                    )
                    "apk.updated" -> {
                        val ver = obj?.optString("version").orEmpty()
                        val code = obj?.optInt("version_code", 0) ?: 0
                        if (code > BuildConfig.VERSION_CODE) {
                            val title = if (ver.isNotBlank()) "发现掌舵新版本 v$ver" else "发现掌舵新版本"
                            val body = "电脑端已准备好新安装包，点开即可一键下载并覆盖更新（保留当前配对）"
                            postUrgentAlert(title, body)
                        }
                    }
                }
            },
            onClosed = {
                updateLive("已断线 · 重连中…", "正在重新连接 ${store.deviceName}", -1, COLOR_DANGER)
                scheduleReconnect()
            },
        )
    }

    private fun scheduleReconnect() {
        reconnectJob?.cancel()
        reconnectJob = scope.launch {
            delay(2500)
            if (store.isPaired) {
                // Probe & auto-failover between LAN, PGY/Tailscale VPN, and Remote HTTPS before reopening SSE
                runCatching { api.probeAndFailover(forceProbeAll = true) }
                connectSse()
            }
        }
    }

    private fun updateLive(
        title: String,
        text: String,
        progress: Int,
        accentColor: Int,
        useTimer: Boolean = false,
    ) {
        val nm = getSystemService(NotificationManager::class.java)
        nm.notify(LIVE_NOTIF_ID, buildLiveNotification(title, text, progress, accentColor, useTimer))
    }

    private fun postUrgentAlert(title: String, text: String) {
        val openIntent = PendingIntent.getActivity(
            this, 10, Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val stopIntent = PendingIntent.getBroadcast(
            this, 11, Intent(this, StopActionReceiver::class.java).setAction(StopActionReceiver.ACTION_ESTOP),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val notif = NotificationCompat.Builder(this, CHANNEL_ALERTS)
            .setSmallIcon(R.drawable.ic_stat_pilot)
            .setContentTitle(title)
            .setContentText(text)
            .setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setCategory(NotificationCompat.CATEGORY_MESSAGE)
            .setAutoCancel(true)
            .setContentIntent(openIntent)
            .addAction(0, "急停", stopIntent)
            .build()
        getSystemService(NotificationManager::class.java).notify(ALERT_NOTIF_ID, notif)
    }

    private fun buildLiveNotification(
        title: String,
        text: String,
        progress: Int,
        accentColor: Int,
        useTimer: Boolean = false,
    ): Notification {
        val openIntent = PendingIntent.getActivity(
            this, 1, Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val stopIntent = PendingIntent.getBroadcast(
            this, 2, Intent(this, StopActionReceiver::class.java).setAction(StopActionReceiver.ACTION_ESTOP),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

        // Android 16 (API 36+) ProgressStyle + promoted ongoing + live chronometer timer (Sharkode style)
        if (Build.VERSION.SDK_INT >= 36) {
            val builder = Notification.Builder(this, CHANNEL_LIVE)
                .setSmallIcon(R.drawable.ic_stat_pilot)
                .setContentTitle(title)
                .setContentText(text)
                .setColor(accentColor)
                .setOngoing(true)
                .setOnlyAlertOnce(true)
                .setShowWhen(useTimer)
                .setUsesChronometer(useTimer)
                .setWhen(System.currentTimeMillis())
                .setContentIntent(openIntent)
                .addAction(Notification.Action.Builder(null, "急停", stopIntent).build())

            runCatching {
                val m = builder.javaClass.getMethod("setRequestPromotedOngoing", Boolean::class.javaPrimitiveType)
                m.invoke(builder, true)
            }
            if (progress in 0..100) {
                val style = Notification.ProgressStyle()
                    .setProgress(progress)
                    .setStyledByProgress(true)
                builder.setStyle(style)
            }
            return builder.build()
        }

        val compat = NotificationCompat.Builder(this, CHANNEL_LIVE)
            .setSmallIcon(R.drawable.ic_stat_pilot)
            .setContentTitle(title)
            .setContentText(text)
            .setColor(accentColor)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setShowWhen(useTimer)
            .setUsesChronometer(useTimer)
            .setWhen(System.currentTimeMillis())
            .setContentIntent(openIntent)
            .addAction(0, "急停", stopIntent)
        if (progress in 0..100) {
            compat.setProgress(100, progress, false)
        }
        return compat.build()
    }

    private fun ensureChannels() {
        val nm = getSystemService(NotificationManager::class.java)
        val liveCh = NotificationChannel(CHANNEL_LIVE, "任务进度与急停通知", NotificationManager.IMPORTANCE_LOW).apply {
            description = "后台维持单路 SSE 连接，持续显示任务进度与急停按钮"
            setShowBadge(false)
        }
        val alertCh = NotificationChannel(CHANNEL_ALERTS, "审批与回复提醒", NotificationManager.IMPORTANCE_HIGH).apply {
            description = "Freefall 敏感操作审批、提问与任务完成高优提醒"
            enableVibration(true)
        }
        nm.createNotificationChannel(liveCh)
        nm.createNotificationChannel(alertCh)
    }

    companion object {
        const val CHANNEL_LIVE = "pilot_live_status"
        const val CHANNEL_ALERTS = "pilot_urgent_alerts"
        const val LIVE_NOTIF_ID = 1001
        const val ALERT_NOTIF_ID = 1002
        val COLOR_EMERALD = Color.parseColor("#10B981")
        val COLOR_AZURE = Color.parseColor("#3B82F6")
        val COLOR_AMBER = Color.parseColor("#F59E0B")
        val COLOR_DANGER = Color.parseColor("#EF4444")

        fun start(context: Context) {
            val intent = Intent(context, PilotForegroundService::class.java)
            context.startForegroundService(intent)
        }

        fun stop(context: Context) {
            context.stopService(Intent(context, PilotForegroundService::class.java))
        }
    }
}
