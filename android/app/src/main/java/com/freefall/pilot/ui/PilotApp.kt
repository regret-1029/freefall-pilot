package com.freefall.pilot.ui

import android.Manifest
import android.content.Context
import android.content.ContextWrapper
import android.content.Intent
import android.content.pm.ActivityInfo
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.net.Uri
import android.os.Build
import android.provider.Settings
import android.speech.RecognizerIntent
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.*
import androidx.compose.material.icons.rounded.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import com.freefall.pilot.data.ApkUpdateInfo
import java.io.File

private tailrec fun Context.findActivity(): ComponentActivity? = when (this) {
    is ComponentActivity -> this
    is ContextWrapper -> baseContext.findActivity()
    else -> null
}

private fun qualityShortLabel(q: String, bmp: Bitmap? = null, activeTier: String = "", settle: Boolean = false): String = when (q) {
    "auto" -> when {
        settle -> "自动·高清"
        activeTier == "turbo" -> "自动·极速"
        activeTier == "hd" -> "自动·1080p"
        else -> "自动流畅"
    }
    "native", "ultra" -> when {
        bmp != null && bmp.width >= 3200 -> "4K原画"
        bmp != null && bmp.height >= 1000 -> "原画${bmp.height}p"
        else -> "原画4K"
    }
    "turbo" -> "极速5G"
    "smooth" -> "流畅"
    else -> "1080p"
}

@Composable
fun PilotAppRoot(vm: PilotViewModel) {
    val state by vm.ui.collectAsState()
    val context = LocalContext.current
    val notifications = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {}
    val speechLauncher = rememberLauncherForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
        val spoken = result.data?.getStringArrayListExtra(RecognizerIntent.EXTRA_RESULTS)?.firstOrNull()
        vm.onPhoneSpeechRecognized(spoken)
    }
    val unknownSourcesLauncher = rememberLauncherForActivityResult(ActivityResultContracts.StartActivityForResult()) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O || context.packageManager.canRequestPackageInstalls()) {
            vm.retryPendingInstall()
        } else {
            vm.showToast("尚未开启「允许安装此来源应用」，可再次点更新开启")
        }
    }
    LaunchedEffect(state.isPaired) {
        if (state.isPaired && Build.VERSION.SDK_INT >= 33 &&
            ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) notifications.launch(Manifest.permission.POST_NOTIFICATIONS)
    }
    LaunchedEffect(state.updateInstallTick) {
        if (state.updateInstallTick <= 0) return@LaunchedEffect
        val path = state.updateReadyApkPath ?: return@LaunchedEffect
        val apkFile = File(path)
        if (!apkFile.exists()) {
            vm.showToast("安装包缓存已失效，请重新点更新")
            return@LaunchedEffect
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && !context.packageManager.canRequestPackageInstalls()) {
            vm.showToast("请先开启「允许安装此来源应用」，返回后将自动弹出更新")
            val permIntent = Intent(
                Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                Uri.parse("package:${context.packageName}"),
            )
            runCatching { unknownSourcesLauncher.launch(permIntent) }.onFailure {
                vm.showToast("无法打开安装权限设置，请在系统设置中允许掌舵安装应用")
            }
            return@LaunchedEffect
        }
        runCatching {
            val uri = FileProvider.getUriForFile(context, "${context.packageName}.fileprovider", apkFile)
            val installIntent = Intent(Intent.ACTION_VIEW).apply {
                setDataAndType(uri, "application/vnd.android.package-archive")
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
            }
            context.startActivity(installIntent)
        }.onFailure {
            vm.showToast("拉起系统安装界面失败：${it.message}")
        }
    }
    LaunchedEffect(state.phoneVoiceFallbackTick) {
        if (state.phoneVoiceFallbackTick <= 0) return@LaunchedEffect
        val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
            putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            putExtra(RecognizerIntent.EXTRA_LANGUAGE, "zh-CN")
            putExtra(
                RecognizerIntent.EXTRA_PROMPT,
                if (state.phoneVoiceFallbackPcDirect) "请说出电脑指令（如 打开抖音 / 调大音量）…" else "请说出要发给 AI 的内容…",
            )
        }
        runCatching { speechLauncher.launch(intent) }.onFailure {
            vm.showToast("手机未安装系统语音识别服务，请直接打字或在电脑端安装 SenseVoice")
        }
    }

    PilotTheme(state.darkTheme) {
        Surface(Modifier.fillMaxSize(), color = if (state.fullscreen) Color.Black else MaterialTheme.colorScheme.background) {
            val rootMod = if (state.fullscreen) Modifier.fillMaxSize() else Modifier.fillMaxSize().windowInsetsPadding(WindowInsets.safeDrawing)
            Box(rootMod) {
                if (state.isPaired) Cockpit(vm, state) else PairingScreen(vm, state)
                state.toastMessage?.let { message ->
                    Surface(Modifier.align(Alignment.TopCenter).padding(horizontal = 20.dp, vertical = if (state.fullscreen) 56.dp else 58.dp)
                        .semantics { liveRegion = LiveRegionMode.Polite },
                        shape = RoundedCornerShape(18.dp), color = MaterialTheme.colorScheme.inverseSurface,
                        shadowElevation = 4.dp) {
                        Text(message, Modifier.padding(horizontal = 16.dp, vertical = 10.dp),
                            style = MaterialTheme.typography.bodyMedium, maxLines = 4, overflow = TextOverflow.Ellipsis)
                    }
                }
            }
        }
    }
}

private enum class Sheet { Agents, Windows, Apps, History, Settings, Diagnostics }

@Composable
private fun Cockpit(vm: PilotViewModel, state: PilotUiState) {
    val context = LocalContext.current
    val haptics = LocalHapticFeedback.current
    val focus = LocalFocusManager.current
    var sheet by remember { mutableStateOf<Sheet?>(null) }
    var expanded by rememberSaveable { mutableStateOf(false) }
    var typing by rememberSaveable { mutableStateOf(state.inputText.isNotEmpty()) }
    val panel = state.activePanel != "none"
    val approval = state.status?.pendingConfirms?.firstOrNull()
    val question = state.tasks.firstOrNull { it.source == "pilot" && it.outcome == "needs_input" &&
        it.answer.isNullOrBlank() && it.state != "stopped" }
    var deferAnswer by rememberSaveable(question?.localId) { mutableStateOf(false) }
    val stop = state.stopPending || state.status?.estopLocked == true || state.lastStopReceipt?.let {
        it.localBlocked || it.stopStatus != "confirmed"
    } == true
    val priority = stop || approval != null || (question != null && !deferAnswer)
    val isImmersiveFullscreen = expanded && !priority

    DisposableEffect(isImmersiveFullscreen) {
        val activity = context.findActivity()
        vm.setFullscreen(isImmersiveFullscreen)
        if (isImmersiveFullscreen && activity != null) {
            activity.requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE
            if (Build.VERSION.SDK_INT >= 28) {
                activity.window.attributes = activity.window.attributes.also {
                    it.layoutInDisplayCutoutMode = WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES
                }
            }
            WindowInsetsControllerCompat(activity.window, activity.window.decorView).apply {
                systemBarsBehavior = WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
                hide(WindowInsetsCompat.Type.systemBars())
            }
        }
        onDispose {
            vm.setFullscreen(false)
            if (activity != null) {
                activity.requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED
                WindowInsetsControllerCompat(activity.window, activity.window.decorView)
                    .show(WindowInsetsCompat.Type.systemBars())
            }
        }
    }

    fun clearTools() {
        focus.clearFocus(force = true)
        vm.setActivePanel("none")
    }
    fun open(next: Sheet) {
        focus.clearFocus()
        if (next == Sheet.Windows) vm.refreshWindows()
        if (next == Sheet.Diagnostics) vm.loadDiagnostics()
        sheet = next
    }
    fun emergency() {
        haptics.performHapticFeedback(HapticFeedbackType.LongPress)
        vm.emergencyStop()
    }
    LaunchedEffect(priority, stop, approval?.confirmId) {
        if (priority) {
            expanded = false
            clearTools()
            if (stop || approval != null) sheet = null
        }
    }
    LaunchedEffect(state.inputText.isEmpty(), state.replyTargetId) {
        if (state.inputText.isNotEmpty() || state.replyTargetId != null) typing = true
        else if (state.submitting) typing = false
    }
    BackHandler(expanded || panel || typing) {
        when {
            expanded -> expanded = false
            panel -> clearTools()
            else -> { focus.clearFocus(); typing = false }
        }
    }
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri != null && !vm.ui.value.stopPending && vm.ui.value.status?.estopLocked != true)
            vm.uploadUriToPc(context, uri, autoPaste = true)
    }
    val desk: @Composable (Modifier, Boolean) -> Unit = { modifier, compact ->
        Column(modifier) {
            if (!compact) {
                DeviceBar(vm, state, onWindows = { open(Sheet.Windows) }, onExpand = {
                    focus.clearFocus()
                    expanded = true
                })
            }
            RemoteDisplay(
                vm,
                state,
                touchEnabled = !stop && state.touchControlEnabled,
                modifier = Modifier.fillMaxWidth().weight(1f),
                onWindows = { open(Sheet.Windows) },
                onSettings = { open(Sheet.Settings) },
            )
        }
    }
    val controls: @Composable (Modifier) -> Unit = { modifier ->
        BoxWithConstraints(modifier) {
            val height = maxHeight
            val compact = height < 230.dp
            Column(Modifier.fillMaxSize()) {
                val withAttachment = state.stagedAttachment != null && !panel
                if (!priority && (height >= (if (withAttachment) 270.dp else 196.dp) || panel)) {
                    ToolRow(vm, state, compact = compact, onApps = { open(Sheet.Apps) },
                        onFile = { picker.launch(arrayOf("*/*")) })
                }
                when {
                    stop -> StopNotice(vm, state, onHistory = { open(Sheet.History) })
                    approval != null -> ApprovalPanel(vm, state, approval)
                    question != null && !deferAnswer -> AnswerPanel(vm, state, question) { deferAnswer = true }
                    panel -> ControlDeck(vm, state, Modifier.fillMaxSize().padding(top = 6.dp))
                    else -> {
                        if (question != null) {
                            Box(Modifier.fillMaxWidth().weight(1f), contentAlignment = Alignment.Center) {
                                TextButton(onClick = { deferAnswer = false }) {
                                    Text("回复任务 #${question.localId} 的提问", color = MaterialTheme.colorScheme.secondary)
                                }
                            }
                        } else {
                            ActivitySpace(vm, state, Modifier.weight(1f).fillMaxWidth(), onHistory = { open(Sheet.History) })
                        }
                        MessageDock(vm, state, typing, compact, onTyping = {
                            if (!it) focus.clearFocus()
                            typing = it
                        }, onAgents = { open(Sheet.Agents) })
                    }
                }
            }
        }
    }

    BoxWithConstraints(Modifier.fillMaxSize()) {
        val horizontal = maxWidth >= 680.dp && maxHeight >= 265.dp
        val showHeader = maxHeight >= 155.dp
        val edge = if (maxWidth < 355.dp) 12.dp else 16.dp
        if (isImmersiveFullscreen) {
            LandscapeFullscreenCockpit(
                vm = vm,
                state = state,
                onExit = { expanded = false },
                onWindows = { open(Sheet.Windows) },
                onStop = ::emergency,
            )
        } else {
            Column(Modifier.fillMaxSize().padding(horizontal = edge).padding(bottom = if (maxHeight < 470.dp) 4.dp else 12.dp)) {
                if (showHeader) {
                    Header(onHistory = { open(Sheet.History) }, onSettings = { open(Sheet.Settings) }, onStop = ::emergency)
                }
                val upd = state.availableUpdate
                if (upd != null && (state.updateDownloading || upd.versionCode != state.dismissedUpdateCode)) {
                    OtaUpdateBanner(
                        update = upd,
                        downloading = state.updateDownloading,
                        progress = state.updateProgress,
                        onUpdate = vm::startApkUpdate,
                        onDismiss = vm::dismissUpdateBanner,
                    )
                }
                BoxWithConstraints(Modifier.weight(1f).fillMaxWidth()) {
                    if (horizontal) {
                        Row(Modifier.fillMaxSize(), horizontalArrangement = Arrangement.spacedBy(18.dp)) {
                            desk(Modifier.weight(1.5f).fillMaxHeight(), false)
                            controls(Modifier.weight(1f).fillMaxHeight())
                        }
                    } else {
                        val mini = maxHeight < 360.dp
                        val reserved = when {
                            priority -> 292.dp
                            panel -> 194.dp
                            state.stagedAttachment != null -> 220.dp
                            else -> 170.dp
                        }
                        val bitmap = state.screenBitmap
                        val aspect = if (bitmap != null) bitmap.width.toFloat() / bitmap.height.coerceAtLeast(1) else 1.6f
                        val frame = (maxWidth / aspect).coerceIn(132.dp, maxHeight.coerceAtLeast(264.dp) * .5f)
                        val displayHeight = minOf(frame + (if (mini) 0.dp else 48.dp), maxHeight - reserved)
                        Column(Modifier.fillMaxSize()) {
                            if (displayHeight >= 66.dp) {
                                desk(Modifier.fillMaxWidth().height(displayHeight), mini)
                                Spacer(Modifier.height(if (priority) 12.dp else 6.dp))
                            }
                            controls(Modifier.fillMaxWidth().weight(1f))
                        }
                    }
                }
            }
        }
    }
    val close = { sheet = null }
    when (sheet) {
        Sheet.Agents -> AgentPickerSheet(vm, state, close)
        Sheet.Windows -> WindowPickerSheet(state.windows, state.status?.brain?.viewportHwnd, vm::refreshWindows,
            onSelect = { hwnd, title -> vm.selectViewport(hwnd, title); close() }, onDismiss = close)
        Sheet.Apps -> DesktopAppsSheet(state.status?.wakeApps.orEmpty(), { vm.wakeApp(it); close() }, close)
        Sheet.History -> TaskHistorySheet(
            state.tasks,
            onFollowUp = {
                clearTools()
                vm.setReplyTarget(it)
                typing = true
                close()
            },
            onAcknowledge = { vm.acknowledgeStaleTask(it.localId) },
            onDismiss = close,
        )
        Sheet.Settings -> SettingsDialog(
            state = state, onDismiss = close, onToggleTheme = vm::toggleTheme,
            onToggleVoiceAutoSend = vm::toggleVoiceAutoSend, onSaveUrls = vm::updateBackupUrls,
            onOpenBatterySettings = {
                runCatching {
                    context.startActivity(Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                        Uri.parse("package:${context.packageName}")))
                }.onFailure { runCatching { context.startActivity(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS)) } }
            },
            onOpenDiagnostics = { open(Sheet.Diagnostics) },
            onToggleIsland = vm::toggleDesktopIsland,
            onToggleFollowLume = vm::toggleIslandFollowLume,
            onCheckUpdate = vm::checkForUpdatesManual,
            onStartUpdate = { close(); vm.startApkUpdate() },
            onUnpair = { close(); vm.unpair() },
        )
        Sheet.Diagnostics -> DiagnosticsSheet(
            state = state,
            onRefresh = vm::loadDiagnostics,
            onDismiss = close,
        )
        null -> Unit
    }
}

@Composable
private fun Header(onHistory: () -> Unit, onSettings: () -> Unit, onStop: () -> Unit) {
    Row(Modifier.fillMaxWidth().height(58.dp), verticalAlignment = Alignment.CenterVertically) {
        PilotWordmark()
        Spacer(Modifier.weight(1f))
        IconButton(onClick = onHistory) { Icon(Icons.Outlined.History, "任务记录") }
        IconButton(onClick = onSettings) { Icon(Icons.Outlined.Settings, "设置", Modifier.size(22.dp)) }
        Spacer(Modifier.width(6.dp))
        StopButton(onStop)
    }
}

@Composable
private fun OtaUpdateBanner(
    update: ApkUpdateInfo,
    downloading: Boolean,
    progress: Int,
    onUpdate: () -> Unit,
    onDismiss: () -> Unit,
) {
    val cs = MaterialTheme.colorScheme
    Surface(
        shape = RoundedCornerShape(14.dp),
        color = cs.secondaryContainer,
        modifier = Modifier.fillMaxWidth().padding(bottom = 6.dp),
    ) {
        Column(Modifier.padding(horizontal = 12.dp, vertical = 8.dp), verticalArrangement = Arrangement.spacedBy(5.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Icon(Icons.Rounded.SystemUpdate, null, Modifier.size(20.dp), tint = cs.secondary)
                Column(Modifier.weight(1f)) {
                    Text(
                        if (downloading) "正在下载新版本 v${update.version}（$progress%）"
                        else "发现新版本 v${update.version}",
                        style = MaterialTheme.typography.titleSmall,
                        color = cs.onSecondaryContainer,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    Text(
                        if (downloading) "下载完成后自动校验并弹出系统更新"
                        else "${String.format("%.1f", update.sizeMb)} MB · 一键覆盖更新（保留配对）",
                        style = MaterialTheme.typography.bodySmall,
                        color = cs.onSecondaryContainer.copy(alpha = 0.78f),
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
                if (!downloading) {
                    Button(
                        onClick = onUpdate,
                        shape = CircleShape,
                        contentPadding = PaddingValues(horizontal = 12.dp, vertical = 4.dp),
                        modifier = Modifier.height(34.dp),
                    ) {
                        Text("一键更新", fontSize = 12.sp, fontWeight = FontWeight.Bold)
                    }
                    IconButton(onClick = onDismiss, modifier = Modifier.size(28.dp)) {
                        Icon(Icons.Rounded.Close, "稍后提醒", Modifier.size(16.dp), tint = cs.onSecondaryContainer)
                    }
                }
            }
            if (downloading) {
                LinearProgressIndicator(
                    progress = { (progress / 100f).coerceIn(0f, 1f) },
                    modifier = Modifier.fillMaxWidth().height(4.dp).clip(CircleShape),
                    color = cs.secondary,
                )
            }
        }
    }
}

@Composable
private fun StopButton(onStop: () -> Unit) {
    val cs = MaterialTheme.colorScheme
    Box(Modifier.height(48.dp).clip(CircleShape).clickable(role = Role.Button, onClick = onStop),
        contentAlignment = Alignment.Center) {
        Row(Modifier.background(cs.errorContainer, CircleShape).padding(horizontal = 13.dp, vertical = 8.dp),
            verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(5.dp)) {
            Box(Modifier.size(10.dp).background(cs.error, RoundedCornerShape(2.dp)))
            Text("急停", color = cs.error, style = MaterialTheme.typography.titleSmall)
        }
    }
}

@Composable
private fun DeviceBar(vm: PilotViewModel, state: PilotUiState, onWindows: () -> Unit, onExpand: () -> Unit) {
    val cs = MaterialTheme.colorScheme
    val brain = state.status?.brain
    val watch = brain?.watchActive == true
    val paused = brain?.viewportStatus == "paused_unavailable"
    val label = if (brain?.viewportHwnd != null) "区域 · ${brain.viewportTitle}" else state.deviceName
    Row(Modifier.fillMaxWidth().height(48.dp), verticalAlignment = Alignment.CenterVertically) {
        Row(Modifier.weight(1f).fillMaxHeight().clip(RoundedCornerShape(12.dp)).clickable(
            role = Role.Button, onClickLabel = "更换查看范围", onClick = onWindows),
            verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(7.dp)) {
            Icon(if (brain?.viewportHwnd != null) Icons.Outlined.FilterNone else Icons.Outlined.Computer, null, Modifier.size(19.dp))
            Text(label, style = MaterialTheme.typography.titleSmall, maxLines = 1, overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f, fill = false))
            Icon(Icons.Rounded.ExpandMore, null, Modifier.size(17.dp))
        }
        val live = !paused && !state.streamInterrupted && state.screenBitmap != null
        val offline = !live && !paused && state.connectionError != null && !state.reconnecting
        Row(Modifier.height(48.dp).clip(RoundedCornerShape(12.dp)).clickable(
            role = Role.Button, onClickLabel = "刷新并切换链路") { vm.reconnectNow() }
            .padding(horizontal = 4.dp), verticalAlignment = Alignment.CenterVertically) {
            Box(Modifier.size(7.dp).background(
                when {
                    live -> cs.tertiary
                    offline -> cs.error
                    else -> cs.outline
                },
                CircleShape,
            ))
            Spacer(Modifier.width(6.dp))
            Text(
                when {
                    paused -> "暂停"
                    live && state.usingRemoteLink -> "远程"
                    live -> "实时"
                    state.reconnecting || state.streamInterrupted -> "重连中"
                    offline -> "未连接"
                    else -> "等待"
                },
                style = MaterialTheme.typography.labelMedium,
                color = when {
                    live && state.usingRemoteLink -> cs.secondary
                    offline -> cs.error
                    else -> cs.onSurfaceVariant
                },
            )
        }
        Surface(
            onClick = vm::cycleStreamQuality,
            shape = RoundedCornerShape(10.dp),
            color = cs.surfaceVariant,
            modifier = Modifier.padding(horizontal = 3.dp),
        ) {
            Text(
                qualityShortLabel(state.streamQuality, state.screenBitmap, state.activeFrameTier, state.lastFrameIsSettle),
                modifier = Modifier.padding(horizontal = 7.dp, vertical = 4.dp),
                fontSize = 11.sp,
                fontWeight = FontWeight.Bold,
                color = if (state.streamQuality == "native" || state.streamQuality == "ultra") cs.secondary else cs.onSurfaceVariant,
            )
        }
        IconButton(onClick = vm::toggleWatchWindow, modifier = Modifier.size(40.dp)) {
            Icon(if (watch) Icons.Rounded.NotificationsActive else Icons.Outlined.NotificationsNone,
                if (watch) "取消画面稳定提醒" else "画面稳定时提醒我", Modifier.size(20.dp),
                tint = if (watch) cs.secondary else cs.onSurface)
        }
        IconButton(onClick = onExpand, modifier = Modifier.size(40.dp)) {
            Icon(Icons.Outlined.Fullscreen, "横屏全屏查看", Modifier.size(24.dp))
        }
    }
}

@Composable
private fun LandscapeFullscreenCockpit(
    vm: PilotViewModel,
    state: PilotUiState,
    onExit: () -> Unit,
    onWindows: () -> Unit,
    onStop: () -> Unit,
) {
    val haptics = LocalHapticFeedback.current
    var hudVisible by rememberSaveable { mutableStateOf(true) }
    var fsWasdVisible by rememberSaveable { mutableStateOf(false) }

    DisposableEffect(fsWasdVisible) {
        onDispose { if (!fsWasdVisible) vm.releaseAllHeldControls() }
    }

    Box(Modifier.fillMaxSize().background(Color.Black)) {
        RemoteDisplay(
            vm = vm,
            state = state,
            touchEnabled = state.touchControlEnabled,
            modifier = Modifier.fillMaxSize(),
            onWindows = onWindows,
            immersive = true,
            fillScreen = state.fullscreenFill,
        )

        if (hudVisible) {
            Row(
                Modifier
                    .align(Alignment.TopCenter)
                    .displayCutoutPadding()
                    .padding(top = 8.dp, start = 12.dp, end = 12.dp)
                    .horizontalScroll(rememberScrollState())
                    .clip(CircleShape)
                    .background(Color(0xC2111827))
                    .padding(horizontal = 8.dp, vertical = 4.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                FsHudButton("退出", Icons.Outlined.FullscreenExit, active = false, onClick = onExit)
                FsHudButton(
                    if (state.fullscreenFill) "铺满" else "完整",
                    Icons.Outlined.AspectRatio,
                    active = state.fullscreenFill,
                    onClick = vm::toggleFullscreenFill,
                )
                FsHudButton(
                    qualityShortLabel(state.streamQuality, state.screenBitmap, state.activeFrameTier, state.lastFrameIsSettle),
                    Icons.Outlined.HighQuality,
                    active = state.streamQuality == "native" || state.streamQuality == "ultra",
                    onClick = vm::cycleStreamQuality,
                )
                FsHudButton(
                    if (state.touchControlEnabled) "点按" else "仅看",
                    Icons.Outlined.TouchApp,
                    active = state.touchControlEnabled,
                    onClick = vm::toggleTouchControl,
                )
                FsHudButton(
                    "WASD",
                    Icons.Outlined.SportsEsports,
                    active = fsWasdVisible,
                    onClick = { fsWasdVisible = !fsWasdVisible },
                )
                VoiceHoldButton(
                    vm = vm,
                    state = state,
                    forcePcDirect = true,
                    compact = true,
                    modifier = Modifier.height(32.dp),
                )
                FsHudButton("隐藏", Icons.Outlined.VisibilityOff, active = false) { hudVisible = false }
                Surface(
                    onClick = onStop,
                    shape = CircleShape,
                    color = Color(0xFFD92D20),
                ) {
                    Text(
                        "急停",
                        modifier = Modifier.padding(horizontal = 10.dp, vertical = 6.dp),
                        color = Color.White,
                        fontSize = 12.sp,
                        fontWeight = FontWeight.Bold,
                    )
                }
            }
        } else {
            Row(
                Modifier
                    .align(Alignment.TopEnd)
                    .displayCutoutPadding()
                    .padding(top = 8.dp, end = 12.dp)
                    .clip(CircleShape)
                    .background(Color(0xA6111827))
                    .padding(horizontal = 6.dp, vertical = 4.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                FsHudButton("工具栏", Icons.Outlined.Tune, active = false) { hudVisible = true }
                Surface(onClick = onStop, shape = CircleShape, color = Color(0xFFD92D20)) {
                    Text(
                        "急停",
                        modifier = Modifier.padding(horizontal = 9.dp, vertical = 5.dp),
                        color = Color.White,
                        fontSize = 11.sp,
                        fontWeight = FontWeight.Bold,
                    )
                }
            }
        }

        if (fsWasdVisible) {
            val isMouse = state.wasdMode == "mouse"
            val isArrows = state.wasdMode == "arrows"
            // Bottom-left translucent WASD cross
            Column(
                Modifier
                    .align(Alignment.BottomStart)
                    .displayCutoutPadding()
                    .padding(start = 14.dp, bottom = 14.dp)
                    .width(162.dp)
                    .clip(RoundedCornerShape(18.dp))
                    .background(Color(0x8A111827))
                    .padding(6.dp),
                verticalArrangement = Arrangement.spacedBy(5.dp),
            ) {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    listOf("mouse" to "鼠标", "wasd" to "WASD", "arrows" to "方向").forEach { (m, t) ->
                        val sel = state.wasdMode == m
                        Surface(
                            onClick = { vm.setWasdMode(m) },
                            shape = RoundedCornerShape(8.dp),
                            color = if (sel) Color(0xFF2563EB) else Color(0x44FFFFFF),
                            modifier = Modifier.weight(1f),
                        ) {
                            Box(Modifier.padding(vertical = 3.dp), contentAlignment = Alignment.Center) {
                                Text(t, color = Color.White, fontSize = 10.sp, fontWeight = FontWeight.Bold)
                            }
                        }
                    }
                }
                Row(Modifier.fillMaxWidth().height(42.dp), horizontalArrangement = Arrangement.spacedBy(5.dp)) {
                    Spacer(Modifier.weight(1f))
                    WasdHoldKey(
                        label = if (isArrows) "↑" else "W",
                        sub = "",
                        modifier = Modifier.weight(1f).fillMaxHeight(),
                        onDown = { haptics.performHapticFeedback(HapticFeedbackType.TextHandleMove); vm.onWasdPress("w") },
                        onUp = { vm.onWasdRelease("w") },
                    )
                    Spacer(Modifier.weight(1f))
                }
                Row(Modifier.fillMaxWidth().height(42.dp), horizontalArrangement = Arrangement.spacedBy(5.dp)) {
                    WasdHoldKey(
                        label = if (isArrows) "←" else "A",
                        sub = "",
                        modifier = Modifier.weight(1f).fillMaxHeight(),
                        onDown = { haptics.performHapticFeedback(HapticFeedbackType.TextHandleMove); vm.onWasdPress("a") },
                        onUp = { vm.onWasdRelease("a") },
                    )
                    WasdHoldKey(
                        label = if (isArrows) "↓" else "S",
                        sub = "",
                        modifier = Modifier.weight(1f).fillMaxHeight(),
                        onDown = { haptics.performHapticFeedback(HapticFeedbackType.TextHandleMove); vm.onWasdPress("s") },
                        onUp = { vm.onWasdRelease("s") },
                    )
                    WasdHoldKey(
                        label = if (isArrows) "→" else "D",
                        sub = "",
                        modifier = Modifier.weight(1f).fillMaxHeight(),
                        onDown = { haptics.performHapticFeedback(HapticFeedbackType.TextHandleMove); vm.onWasdPress("d") },
                        onUp = { vm.onWasdRelease("d") },
                    )
                }
            }
            // Bottom-right translucent mouse clicks & scroll
            Column(
                Modifier
                    .align(Alignment.BottomEnd)
                    .displayCutoutPadding()
                    .padding(end = 14.dp, bottom = 14.dp)
                    .clip(RoundedCornerShape(18.dp))
                    .background(Color(0x8A111827))
                    .padding(6.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    FsActionChip("滚轮↑") { vm.sendScroll(4) }
                    FsActionChip("滚轮↓") { vm.sendScroll(-4) }
                }
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    FsActionChip(if (isMouse) "左键" else "空格") {
                        if (isMouse) vm.trackpadClick(right = false) else vm.sendQuickKeys(listOf("space"))
                    }
                    FsActionChip(if (isMouse) "右键" else "回车") {
                        if (isMouse) vm.trackpadClick(right = true) else vm.sendQuickKeys(listOf("return"))
                    }
                }
            }
        }
    }
}

@Composable
private fun FsHudButton(label: String, icon: ImageVector, active: Boolean, onClick: () -> Unit) {
    Surface(
        onClick = onClick,
        shape = CircleShape,
        color = if (active) Color(0xFF2563EB) else Color(0x2BFFFFFF),
    ) {
        Row(
            Modifier.padding(horizontal = 9.dp, vertical = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            Icon(icon, null, Modifier.size(15.dp), tint = Color.White)
            Text(label, color = Color.White, fontSize = 12.sp, fontWeight = FontWeight.SemiBold, maxLines = 1)
        }
    }
}

@Composable
private fun FsActionChip(label: String, onClick: () -> Unit) {
    Surface(
        onClick = onClick,
        shape = RoundedCornerShape(12.dp),
        color = Color(0x40FFFFFF),
    ) {
        Text(
            label,
            modifier = Modifier.padding(horizontal = 13.dp, vertical = 10.dp),
            color = Color.White,
            fontSize = 12.sp,
            fontWeight = FontWeight.Bold,
        )
    }
}

@Composable
private fun ToolRow(vm: PilotViewModel, state: PilotUiState, compact: Boolean, onApps: () -> Unit, onFile: () -> Unit) {
    val focus = LocalFocusManager.current
    val cs = MaterialTheme.colorScheme
    Row(Modifier.fillMaxWidth().height(if (compact) 48.dp else 62.dp),
        verticalAlignment = Alignment.CenterVertically) {
        @Composable
        fun RowScope.tool(label: String, icon: ImageVector, active: Boolean = false, click: () -> Unit) {
            val tint = if (active) cs.secondary else cs.onSurfaceVariant
            Column(Modifier.weight(1f).fillMaxHeight().clip(RoundedCornerShape(14.dp))
                .semantics { selected = active; contentDescription = label }
                .clickable(role = Role.Button) { focus.clearFocus(); click() },
                horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.Center) {
                Icon(icon, null, Modifier.size(22.dp), tint = tint)
                if (!compact) {
                    Spacer(Modifier.height(4.dp))
                    Text(label, fontSize = 12.sp, lineHeight = 17.sp, color = tint, maxLines = 1,
                        fontWeight = if (active) FontWeight.Bold else FontWeight.Medium,
                        modifier = Modifier.clearAndSetSemantics {})
                }
            }
        }
        tool("触控板", Icons.Outlined.Mouse, state.activePanel == "trackpad") { vm.setActivePanel("trackpad") }
        tool(if (state.touchControlEnabled) "点按" else "仅看", Icons.Outlined.TouchApp,
            state.touchControlEnabled, vm::toggleTouchControl)
        tool("键盘", Icons.Outlined.Keyboard, state.activePanel == "keyboard") { vm.setActivePanel("keyboard") }
        tool(if (state.uploadingFile) "上传中" else "传文件", Icons.Outlined.AttachFile, state.uploadingFile) {
            if (!state.uploadingFile) onFile()
        }
        tool("应用", Icons.Outlined.Apps, click = onApps)
        tool("遥控", Icons.Outlined.Tune, state.activePanel == "remote") { vm.setActivePanel("remote") }
    }
}
