package com.freefall.pilot.ui

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.provider.Settings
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

@Composable
fun PilotAppRoot(vm: PilotViewModel) {
    val state by vm.ui.collectAsState()
    val context = LocalContext.current
    val notifications = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {}
    LaunchedEffect(state.isPaired) {
        if (state.isPaired && Build.VERSION.SDK_INT >= 33 &&
            ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) notifications.launch(Manifest.permission.POST_NOTIFICATIONS)
    }

    PilotTheme(state.darkTheme) {
        Surface(Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.background) {
            Box(Modifier.windowInsetsPadding(WindowInsets.safeDrawing)) {
                if (state.isPaired) Cockpit(vm, state) else PairingScreen(vm, state)
                state.toastMessage?.let { message ->
                    Surface(Modifier.align(Alignment.TopCenter).padding(horizontal = 20.dp, vertical = 58.dp)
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

private enum class Sheet { Agents, Windows, Apps, History, Settings }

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

    fun clearTools() {
        focus.clearFocus(force = true)
        vm.setActivePanel("none")
    }
    fun open(next: Sheet) {
        focus.clearFocus()
        if (next == Sheet.Windows) vm.refreshWindows()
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
            RemoteDisplay(vm, state, touchEnabled = !stop && state.touchControlEnabled,
                modifier = Modifier.fillMaxWidth().weight(1f), onWindows = { open(Sheet.Windows) })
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
        if (expanded && !priority) {
            Column(Modifier.fillMaxSize().padding(horizontal = 6.dp)) {
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    IconButton(onClick = { expanded = false }) { Icon(Icons.Outlined.FullscreenExit, "退出全屏") }
                    Text(state.deviceName, Modifier.weight(1f), style = MaterialTheme.typography.titleSmall,
                        maxLines = 1, overflow = TextOverflow.Ellipsis)
                    IconButton(onClick = vm::toggleTouchControl) {
                        Icon(Icons.Outlined.TouchApp, if (state.touchControlEnabled) "关闭点按" else "开启点按",
                            tint = if (state.touchControlEnabled) MaterialTheme.colorScheme.secondary else MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                    StopButton(::emergency)
                }
                RemoteDisplay(vm, state, state.touchControlEnabled, Modifier.fillMaxWidth().weight(1f),
                    onWindows = { open(Sheet.Windows) })
            }
        } else {
            Column(Modifier.fillMaxSize().padding(horizontal = edge).padding(bottom = if (maxHeight < 470.dp) 4.dp else 12.dp)) {
                if (showHeader) {
                    Header(onHistory = { open(Sheet.History) }, onSettings = { open(Sheet.Settings) }, onStop = ::emergency)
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
            onUnpair = { close(); vm.unpair() },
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
        Row(Modifier.height(48.dp).clip(RoundedCornerShape(12.dp)).clickable(
            role = Role.Button, onClickLabel = "刷新画面") { vm.refreshSnapshot(); vm.refreshAll() }
            .padding(horizontal = 4.dp), verticalAlignment = Alignment.CenterVertically) {
            Box(Modifier.size(7.dp).background(if (live) cs.tertiary else cs.outline, CircleShape))
            Spacer(Modifier.width(6.dp))
            Text(when { paused -> "暂停"; live -> "实时"; state.streamInterrupted -> "重连中"; else -> "等待" },
                style = MaterialTheme.typography.labelMedium, color = cs.onSurfaceVariant)
        }
        IconButton(onClick = vm::toggleWatchWindow) {
            Icon(if (watch) Icons.Rounded.NotificationsActive else Icons.Outlined.NotificationsNone,
                if (watch) "取消画面稳定提醒" else "画面稳定时提醒我", Modifier.size(21.dp),
                tint = if (watch) cs.secondary else cs.onSurface)
        }
        IconButton(onClick = onExpand) { Icon(Icons.Outlined.Fullscreen, "全屏查看", Modifier.size(25.dp)) }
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
