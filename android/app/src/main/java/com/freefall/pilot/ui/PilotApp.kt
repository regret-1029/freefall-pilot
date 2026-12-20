package com.freefall.pilot.ui

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.provider.Settings
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.animateDpAsState
import androidx.compose.foundation.*
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.rounded.*
import androidx.compose.material.icons.rounded.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import com.freefall.pilot.data.AgentInfo
import com.freefall.pilot.data.ConfirmItem
import com.freefall.pilot.data.DesktopWindow
import com.freefall.pilot.data.TaskItem
import com.freefall.pilot.data.WakeApp
import com.journeyapps.barcodescanner.ScanContract
import com.journeyapps.barcodescanner.ScanOptions

private data class BrandVisual(
    val icon: ImageVector,
    val color: Color,
    val fallbackName: String,
    val fallbackDesc: String,
    val recommended: Boolean = false,
)

private fun agentVisual(id: String): BrandVisual = when (id.lowercase()) {
    "codex", "chatgpt" -> BrandVisual(
        icon = Icons.Rounded.AutoAwesome,
        color = PilotColors.BrandGpt,
        fallbackName = "GPT",
        fallbackDesc = "聪明全能 · 可看电脑截图，写代码、查文件、多轮追问",
        recommended = true,
    )
    "antigravity" -> BrandVisual(
        icon = Icons.Rounded.RocketLaunch,
        color = PilotColors.BrandAntigravity,
        fallbackName = "Antigravity",
        fallbackDesc = "超级助手 · 直接在你电脑桌面打开软件、网页与处理任务",
        recommended = true,
    )
    "dsh", "deepseek" -> BrandVisual(
        icon = Icons.Rounded.Psychology,
        color = PilotColors.BrandDeepSeek,
        fallbackName = "DeepSeek",
        fallbackDesc = "深度思考 · 自动核对窗口后安全发送，绝不误发微信",
    )
    "workbuddy" -> BrandVisual(
        icon = Icons.Rounded.Workspaces,
        color = PilotColors.BrandWorkBuddy,
        fallbackName = "WorkBuddy",
        fallbackDesc = "办公搭子 · 自动核对窗口后安全发送",
    )
    "doubao" -> BrandVisual(
        icon = Icons.Rounded.Forum,
        color = PilotColors.BrandDoubao,
        fallbackName = "豆包",
        fallbackDesc = "日常助手 · 轻松问答写作，自动核对窗口安全发送",
    )
    "freefall" -> BrandVisual(
        icon = Icons.Rounded.TouchApp,
        color = PilotColors.BrandFreefall,
        fallbackName = "Freefall 控屏",
        fallbackDesc = "看屏点鼠标 · 危险操作先在手机问你（本地 4B 较慢）",
    )
    "ccswitch" -> BrandVisual(
        icon = Icons.Rounded.Bolt,
        color = PilotColors.BrandProxy,
        fallbackName = "云端代理",
        fallbackDesc = "给模型加速",
    )
    "ollama" -> BrandVisual(
        icon = Icons.Rounded.Memory,
        color = PilotColors.BrandLocal,
        fallbackName = "本地模型",
        fallbackDesc = "本机离线小模型",
    )
    else -> BrandVisual(
        icon = Icons.Rounded.SmartToy,
        color = PilotColors.Azure,
        fallbackName = id,
        fallbackDesc = "AI 助手",
    )
}

private fun friendlyModeLabel(mode: String): String = when (mode.lowercase()) {
    "workspace-write" -> "安全模式"
    "danger-full-access" -> "完全控制"
    "read-only" -> "只读模式"
    "dry-run" -> "仅演练"
    "guide" -> "只指路"
    "drive" -> "会动鼠标"
    "window_relay_send" -> "核验窗口发送"
    "window_relay_copy" -> "仅复制"
    "conversation_api", "agy_cli" -> "原生直连"
    else -> mode
}

private fun formatElapsed(sec: Long): String {
    val s = sec.coerceAtLeast(0L)
    val m = s / 60
    val rem = s % 60
    return "$m:${rem.toString().padStart(2, '0')}"
}

@Composable
fun PilotAppRoot(vm: PilotViewModel) {
    val state by vm.ui.collectAsState()
    val context = LocalContext.current

    val notifPermLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) {}
    LaunchedEffect(state.isPaired) {
        if (state.isPaired && Build.VERSION.SDK_INT >= 33) {
            if (ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED
            ) {
                notifPermLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
            }
        }
    }

    PilotTheme(darkTheme = state.darkTheme) {
        Box(
            modifier = Modifier
                .fillMaxSize()
                .background(MaterialTheme.colorScheme.background)
                .statusBarsPadding()
                .navigationBarsPadding(),
        ) {
            if (!state.isPaired) {
                PairingScreen(vm, state)
            } else {
                SharkodeCockpitScreen(vm, state)
            }

            // Floating sleek toast pill
            AnimatedVisibility(
                visible = state.toastMessage != null,
                modifier = Modifier
                    .align(Alignment.TopCenter)
                    .padding(top = 10.dp, start = 16.dp, end = 16.dp),
            ) {
                Surface(
                    color = PilotColors.LiveCard,
                    contentColor = Color.White,
                    shape = RoundedCornerShape(999.dp),
                    shadowElevation = 10.dp,
                    border = BorderStroke(1.dp, Color.White.copy(alpha = 0.14f)),
                ) {
                    Row(
                        modifier = Modifier.padding(horizontal = 15.dp, vertical = 9.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(7.dp),
                    ) {
                        Icon(Icons.Rounded.Info, contentDescription = null, tint = PilotColors.EmeraldGlow, modifier = Modifier.size(15.dp))
                        Text(state.toastMessage.orEmpty(), fontSize = 12.sp, fontWeight = FontWeight.Medium)
                    }
                }
            }
        }
    }
}

@Composable
private fun PairingScreen(vm: PilotViewModel, state: PilotUiState) {
    var manualUrl by remember { mutableStateOf(state.baseUrl.ifBlank { "" }) }
    var manualCode by remember { mutableStateOf("") }

    val qrLauncher = rememberLauncherForActivityResult(ScanContract()) { result ->
        val contents = result.contents
        if (!contents.isNullOrBlank()) vm.pairFromQr(contents)
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(24.dp),
        verticalArrangement = Arrangement.Center,
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Surface(
            color = PilotColors.Pill,
            shape = CircleShape,
            modifier = Modifier.size(74.dp),
            shadowElevation = 8.dp,
        ) {
            Box(contentAlignment = Alignment.Center) {
                Icon(Icons.Rounded.Explore, contentDescription = null, tint = PilotColors.EmeraldGlow, modifier = Modifier.size(38.dp))
            }
        }
        Spacer(Modifier.height(16.dp))
        Text("掌舵 · 手机遥控电脑 AI", fontSize = 24.sp, fontWeight = FontWeight.Bold)
        Spacer(Modifier.height(6.dp))
        Text(
            "在电脑浏览器打开配对页面，扫一下二维码，即可实时看电脑画面、用虚拟触控板和语音指挥 AI",
            fontSize = 13.sp,
            textAlign = TextAlign.Center,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            lineHeight = 19.sp,
        )
        Spacer(Modifier.height(22.dp))

        Button(
            onClick = {
                val opts = ScanOptions().apply {
                    setDesiredBarcodeFormats(ScanOptions.QR_CODE)
                    setPrompt("对准电脑配对页面上的二维码")
                    setBeepEnabled(true)
                    setOrientationLocked(true)
                }
                qrLauncher.launch(opts)
            },
            modifier = Modifier.fillMaxWidth().height(54.dp),
            shape = RoundedCornerShape(999.dp),
            colors = ButtonDefaults.buttonColors(containerColor = PilotColors.Pill, contentColor = Color.White),
        ) {
            Icon(Icons.Rounded.QrCodeScanner, contentDescription = null, modifier = Modifier.size(22.dp))
            Spacer(Modifier.width(10.dp))
            Text("扫一扫连接电脑", fontWeight = FontWeight.Bold, fontSize = 16.sp)
        }

        Spacer(Modifier.height(22.dp))
        Surface(
            color = MaterialTheme.colorScheme.surface,
            shape = RoundedCornerShape(18.dp),
            border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline),
            modifier = Modifier.fillMaxWidth(),
        ) {
            Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Text("或手动输入配对", fontWeight = FontWeight.SemiBold, fontSize = 14.sp)
                OutlinedTextField(
                    value = manualUrl,
                    onValueChange = { manualUrl = it },
                    label = { Text("电脑地址（如 http://192.168.0.103:8790）") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                OutlinedTextField(
                    value = manualCode,
                    onValueChange = { manualCode = it },
                    label = { Text("配对码") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                if (!state.pairingError.isNullOrBlank()) {
                    Text(state.pairingError, color = PilotColors.Danger, fontSize = 12.sp)
                }
                Button(
                    onClick = { vm.pairManual(manualUrl, manualCode) },
                    enabled = !state.pairingBusy,
                    modifier = Modifier.fillMaxWidth().height(46.dp),
                    shape = RoundedCornerShape(12.dp),
                ) {
                    Text(if (state.pairingBusy) "正在连接电脑…" else "连接电脑", fontWeight = FontWeight.Bold)
                }
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun SharkodeCockpitScreen(vm: PilotViewModel, state: PilotUiState) {
    val context = LocalContext.current
    val haptic = LocalHapticFeedback.current

    var showSettings by remember { mutableStateOf(false) }
    var showAgentSheet by remember { mutableStateOf(false) }
    var showWindowSheet by remember { mutableStateOf(false) }
    var showAppsSheet by remember { mutableStateOf(false) }
    var showHistorySheet by remember { mutableStateOf(false) }

    val micPermLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) { granted ->
        if (granted) vm.showToast("已开启麦克风，按住底部黑按钮即可说话")
        else vm.showToast("未开启麦克风权限，无法使用语音")
    }

    // Native file/photo picker -> uploads directly to PC & pastes into active window (CF_HDROP)
    val filePickerLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.OpenDocument(),
    ) { uri ->
        if (uri != null) {
            vm.uploadUriToPc(context, uri, autoPaste = true)
        }
    }

    val confirms = state.status?.pendingConfirms.orEmpty()
    val liveTasks = state.tasks.filter {
        it.source == "pilot" && (
            it.state == "active" || it.state == "queued" ||
                (it.outcome == "needs_input" && it.answer.isNullOrBlank()) ||
                it.state == "stale_unknown"
            )
    }

    // ZERO-SCROLL SINGLE-VIEWPORT SHARKODE COCKPIT
    Column(
        modifier = Modifier
            .fillMaxSize()
            .padding(horizontal = 12.dp)
            .padding(top = 6.dp, bottom = 8.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        // 1. Sleek Single-Row Sharkode Header (Brand + 4 Icons + Red E-Stop)
        SharkodeHeaderBar(
            deviceName = state.deviceName,
            connected = state.status?.brain?.connected == true,
            darkTheme = state.darkTheme,
            taskCount = state.tasks.size,
            hasActiveTask = liveTasks.isNotEmpty(),
            onOpenHistory = { showHistorySheet = true },
            onOpenApps = { showAppsSheet = true },
            onToggleTheme = vm::toggleTheme,
            onOpenSettings = { showSettings = true },
            onEstop = {
                haptic.performHapticFeedback(HapticFeedbackType.LongPress)
                vm.emergencyStop()
            },
        )

        // 2. Signature Sharkode Dual-Capsule Row (Left: AI Brain | Right: Screen / Specific Window)
        SharkodeDualCapsuleBar(
            state = state,
            onOpenAgentSheet = { showAgentSheet = true },
            onOpenWindowSheet = {
                vm.refreshWindows()
                showWindowSheet = true
            },
        )

        // 3. Pending Confirmation Card (Highest Priority — Glowing Amber)
        confirms.firstOrNull()?.let { c ->
            ConfirmGlowCard(
                item = c,
                nowSec = state.nowSec,
                pinRequired = state.status?.pinConfigured == true,
                onResolve = { approved, pin -> vm.resolveConfirm(c.confirmId, approved, pin) },
            )
        }

        // 4. Dynamic-Island-Style Floating Live Activity Pill (Timer 0:14 + Needs-Input + Watch status)
        if (confirms.isEmpty()) {
            val activeTask = liveTasks.firstOrNull()
            val watching = state.status?.brain?.watchActive == true
            val latestDone = state.tasks.firstOrNull()
            when {
                activeTask != null -> {
                    DynamicIslandTaskPill(
                        task = activeTask,
                        elapsedSec = state.activeSinceSec?.let { state.nowSec - it } ?: 0L,
                        onOpenHistory = { showHistorySheet = true },
                        onAnswer = { ans -> vm.answerNeedsInput(activeTask.localId, ans) },
                    )
                }
                watching -> {
                    Surface(
                        color = PilotColors.LiveCard,
                        shape = RoundedCornerShape(999.dp),
                        border = BorderStroke(1.dp, PilotColors.EmeraldGlow.copy(alpha = 0.65f)),
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Row(
                            modifier = Modifier.padding(horizontal = 13.dp, vertical = 8.dp),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            Icon(Icons.Rounded.Visibility, contentDescription = null, tint = PilotColors.EmeraldGlow, modifier = Modifier.size(16.dp))
                            Text(
                                "正在关注「${state.status?.brain?.viewportTitle ?: "画面"}」· 输出完成后自动提醒",
                                color = Color.White,
                                fontSize = 12.sp,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                                modifier = Modifier.weight(1f),
                            )
                            Text(
                                "取消",
                                color = PilotColors.EmeraldGlow,
                                fontSize = 12.sp,
                                fontWeight = FontWeight.Bold,
                                modifier = Modifier.clickable { vm.toggleWatchWindow() },
                            )
                        }
                    }
                }
                latestDone != null && !latestDone.reply.isNullOrBlank() -> {
                    // Compact clickable latest-reply strip (Sharkode "本轮回复已完成" preview)
                    val vis = agentVisual(latestDone.agent)
                    Surface(
                        onClick = { showHistorySheet = true },
                        color = MaterialTheme.colorScheme.surface,
                        shape = RoundedCornerShape(14.dp),
                        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline),
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Row(
                            modifier = Modifier.padding(horizontal = 11.dp, vertical = 7.dp),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            Icon(vis.icon, contentDescription = null, tint = vis.color, modifier = Modifier.size(15.dp))
                            Text(
                                latestDone.reply,
                                fontSize = 12.sp,
                                color = MaterialTheme.colorScheme.onSurface,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                                modifier = Modifier.weight(1f),
                            )
                            Icon(Icons.Rounded.ChevronRight, contentDescription = null, tint = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.size(16.dp))
                        }
                    }
                }
            }
        }

        // 5. HERO LIVE PC SCREEN VIEWPORT (Takes all remaining height via weight(1f)!)
        HeroScreenViewport(
            vm = vm,
            state = state,
            modifier = Modifier
                .fillMaxWidth()
                .weight(1f),
        )

        // 6. Sharkode Action Toolbar (Trackpad | Direct Tap | Phone IME | Send Photo/File | PC Remote)
        SharkodeActionToolbar(
            state = state,
            onToggleTrackpad = { vm.setActivePanel("trackpad") },
            onToggleDirectTouch = vm::toggleTouchControl,
            onToggleKeyboard = { vm.setActivePanel("keyboard") },
            onPickFile = { filePickerLauncher.launch(arrayOf("*/*")) },
            onToggleRemote = { vm.setActivePanel("remote") },
        )

        // 7. Contextual Interactive Thumb Drawer (Trackpad / Direct Chinese IME Keyboard / Quick Remote)
        AnimatedVisibility(visible = state.activePanel != "none") {
            when (state.activePanel) {
                "trackpad" -> VirtualTrackpadDrawer(
                    dragging = state.trackpadDragging,
                    onMove = vm::trackpadMove,
                    onLeftClick = { vm.trackpadClick(right = false, doubleClick = false) },
                    onDoubleClick = { vm.trackpadClick(right = false, doubleClick = true) },
                    onRightClick = { vm.trackpadClick(right = true, doubleClick = false) },
                    onToggleDrag = vm::toggleTrackpadDrag,
                    onScroll = vm::sendScroll,
                )
                "keyboard" -> PhoneImeKeyboardDrawer(
                    text = state.imeText,
                    onTextChange = vm::updateImeText,
                    onSendText = { vm.sendImeTextToPc(pressEnter = false) },
                    onSendAndEnter = { vm.sendImeTextToPc(pressEnter = true) },
                    onQuickKey = vm::sendQuickKeys,
                )
                "remote" -> SystemQuickCommandsGrid(onCommand = vm::sendSystemCommand)
            }
        }

        // 8. Signature Sharkode Bottom Composer + Ink-Black Hold-to-Talk Capsule
        SharkodeBottomComposer(
            state = state,
            compactMode = state.activePanel != "none",
            onInputChange = vm::updateInput,
            onSend = { vm.submitInput() },
            onCancelReply = { vm.setReplyTarget(null) },
            onToggleVoiceAutoSend = vm::toggleVoiceAutoSend,
            onStartRecord = {
                if (ContextCompat.checkSelfPermission(context, Manifest.permission.RECORD_AUDIO)
                    != PackageManager.PERMISSION_GRANTED
                ) {
                    micPermLauncher.launch(Manifest.permission.RECORD_AUDIO)
                    false
                } else {
                    haptic.performHapticFeedback(HapticFeedbackType.LongPress)
                    vm.startVoiceRecording()
                }
            },
            onStopRecord = { vm.stopVoiceRecordingAndTranscribe() },
            onCancelRecord = { vm.cancelVoiceRecording() },
        )
    }

    // -- Bottom Sheet 1: AI Picker & Per-AI Options --------------------------
    if (showAgentSheet) {
        AgentPickerSheet(
            vm = vm,
            state = state,
            onDismiss = { showAgentSheet = false },
        )
    }

    // -- Bottom Sheet 2: Screen / Specific Window Picker ---------------------
    if (showWindowSheet) {
        WindowPickerSheet(
            windows = state.windows,
            currentHwnd = state.status?.brain?.viewportHwnd,
            onRefresh = vm::refreshWindows,
            onSelect = { hwnd, title ->
                vm.selectViewport(hwnd, title)
                showWindowSheet = false
            },
            onDismiss = { showWindowSheet = false },
        )
    }

    // -- Bottom Sheet 3: One-Tap PC Desktop Software Launcher ----------------
    if (showAppsSheet) {
        DesktopAppsSheet(
            wakeApps = state.status?.wakeApps.orEmpty(),
            onWake = { appId ->
                vm.wakeApp(appId)
                showAppsSheet = false
            },
            onDismiss = { showAppsSheet = false },
        )
    }

    // -- Bottom Sheet 4: Full Conversation & Task History --------------------
    if (showHistorySheet) {
        TaskHistorySheet(
            tasks = state.tasks,
            onFollowUp = { localId ->
                vm.setReplyTarget(localId)
                showHistorySheet = false
            },
            onDismiss = { showHistorySheet = false },
        )
    }

    // -- Dialog: Settings ----------------------------------------------------
    if (showSettings) {
        SettingsDialog(
            state = state,
            onDismiss = { showSettings = false },
            onToggleVoiceAutoSend = vm::toggleVoiceAutoSend,
            onSaveUrls = { lan, remote -> vm.updateBackupUrls(lan, remote) },
            onOpenBatterySettings = {
                runCatching {
                    val intent = Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS).apply {
                        data = Uri.parse("package:${context.packageName}")
                    }
                    context.startActivity(intent)
                }.onFailure {
                    runCatching { context.startActivity(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS)) }
                }
            },
            onUnpair = {
                showSettings = false
                vm.unpair()
            },
        )
    }
}

@Composable
private fun SharkodeHeaderBar(
    deviceName: String,
    connected: Boolean,
    darkTheme: Boolean,
    taskCount: Int,
    hasActiveTask: Boolean,
    onOpenHistory: () -> Unit,
    onOpenApps: () -> Unit,
    onToggleTheme: () -> Unit,
    onOpenSettings: () -> Unit,
    onEstop: () -> Unit,
) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.SpaceBetween,
    ) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(7.dp),
            modifier = Modifier.weight(1f),
        ) {
            Surface(color = PilotColors.Pill, shape = RoundedCornerShape(10.dp), modifier = Modifier.size(32.dp)) {
                Box(contentAlignment = Alignment.Center) {
                    Icon(Icons.Rounded.Explore, contentDescription = null, tint = PilotColors.EmeraldGlow, modifier = Modifier.size(19.dp))
                }
            }
            Column {
                Text("掌舵", fontSize = 17.sp, fontWeight = FontWeight.Bold, lineHeight = 19.sp)
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    Box(
                        modifier = Modifier
                            .size(6.dp)
                            .clip(CircleShape)
                            .background(if (connected) PilotColors.Emerald else PilotColors.Danger),
                    )
                    Text(
                        if (connected) deviceName else "连接中…",
                        fontSize = 11.sp,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
            }
        }
        Row(horizontalArrangement = Arrangement.spacedBy(5.dp), verticalAlignment = Alignment.CenterVertically) {
            HeaderIconBtn(
                icon = Icons.Rounded.History,
                badgeDot = hasActiveTask || taskCount > 0,
                badgeColor = if (hasActiveTask) PilotColors.Emerald else PilotColors.Azure,
                onClick = onOpenHistory,
            )
            HeaderIconBtn(icon = Icons.Rounded.Apps, onClick = onOpenApps)
            HeaderIconBtn(icon = if (darkTheme) Icons.Rounded.LightMode else Icons.Rounded.DarkMode, onClick = onToggleTheme)
            HeaderIconBtn(icon = Icons.Rounded.Settings, onClick = onOpenSettings)
            Button(
                onClick = onEstop,
                shape = RoundedCornerShape(999.dp),
                contentPadding = PaddingValues(horizontal = 10.dp, vertical = 0.dp),
                modifier = Modifier.height(34.dp),
                colors = ButtonDefaults.buttonColors(containerColor = PilotColors.Danger, contentColor = Color.White),
            ) {
                Icon(Icons.Rounded.StopCircle, contentDescription = null, modifier = Modifier.size(15.dp))
                Spacer(Modifier.width(3.dp))
                Text("急停", fontWeight = FontWeight.Bold, fontSize = 12.sp)
            }
        }
    }
}

@Composable
private fun HeaderIconBtn(
    icon: ImageVector,
    badgeDot: Boolean = false,
    badgeColor: Color = PilotColors.Emerald,
    onClick: () -> Unit,
) {
    Surface(
        onClick = onClick,
        shape = RoundedCornerShape(10.dp),
        color = MaterialTheme.colorScheme.surface,
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline),
        modifier = Modifier.size(34.dp),
    ) {
        Box(contentAlignment = Alignment.Center) {
            Icon(icon, contentDescription = null, modifier = Modifier.size(18.dp))
            if (badgeDot) {
                Box(
                    modifier = Modifier
                        .align(Alignment.TopEnd)
                        .padding(5.dp)
                        .size(6.dp)
                        .clip(CircleShape)
                        .background(badgeColor),
                )
            }
        }
    }
}

@Composable
private fun SharkodeDualCapsuleBar(
    state: PilotUiState,
    onOpenAgentSheet: () -> Unit,
    onOpenWindowSheet: () -> Unit,
) {
    val vis = agentVisual(state.selectedAgent)
    val currentAgent = state.status?.agents?.find { it.id == state.selectedAgent }
    val viewportTitle = state.status?.brain?.viewportTitle ?: "整块电脑屏幕"
    val lockedWindow = state.status?.brain?.viewportHwnd != null

    Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        // Left Capsule: AI Assistant Selector
        Surface(
            onClick = onOpenAgentSheet,
            shape = RoundedCornerShape(999.dp),
            color = MaterialTheme.colorScheme.surface,
            border = BorderStroke(1.dp, vis.color.copy(alpha = 0.5f)),
            modifier = Modifier.weight(1f),
        ) {
            Row(
                modifier = Modifier.padding(horizontal = 11.dp, vertical = 8.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Icon(vis.icon, contentDescription = null, tint = vis.color, modifier = Modifier.size(16.dp))
                Text(
                    currentAgent?.shortName ?: vis.fallbackName,
                    fontSize = 13.sp,
                    fontWeight = FontWeight.Bold,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
                Icon(Icons.Rounded.ExpandMore, contentDescription = null, modifier = Modifier.size(16.dp))
            }
        }

        // Right Capsule: Full Screen vs Specific Window Switcher (Sharkode signature!)
        Surface(
            onClick = onOpenWindowSheet,
            shape = RoundedCornerShape(999.dp),
            color = if (lockedWindow) PilotColors.Azure.copy(alpha = 0.10f) else MaterialTheme.colorScheme.surface,
            border = BorderStroke(
                1.dp,
                if (lockedWindow) PilotColors.Azure.copy(alpha = 0.55f) else MaterialTheme.colorScheme.outline,
            ),
            modifier = Modifier.weight(1.1f),
        ) {
            Row(
                modifier = Modifier.padding(horizontal = 11.dp, vertical = 8.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Icon(
                    if (lockedWindow) Icons.Rounded.FilterNone else Icons.Rounded.DesktopWindows,
                    contentDescription = null,
                    tint = if (lockedWindow) PilotColors.Azure else MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.size(15.dp),
                )
                Text(
                    viewportTitle,
                    fontSize = 12.sp,
                    fontWeight = FontWeight.SemiBold,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
                Icon(Icons.Rounded.ExpandMore, contentDescription = null, modifier = Modifier.size(16.dp))
            }
        }
    }
}

@Composable
private fun DynamicIslandTaskPill(
    task: TaskItem,
    elapsedSec: Long,
    onOpenHistory: () -> Unit,
    onAnswer: (String) -> Unit,
) {
    var answerText by remember(task.localId) { mutableStateOf("") }
    val vis = agentVisual(task.agent)
    val isNeeds = task.outcome == "needs_input"
    val isStale = task.state == "stale_unknown"
    val glow = when {
        isNeeds -> PilotColors.Amber
        isStale -> PilotColors.Danger
        else -> PilotColors.EmeraldGlow
    }

    Surface(
        onClick = { if (!isNeeds) onOpenHistory() },
        color = PilotColors.LiveCard,
        shape = RoundedCornerShape(20.dp),
        border = BorderStroke(1.2.dp, glow.copy(alpha = 0.7f)),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(modifier = Modifier.padding(horizontal = 13.dp, vertical = 9.dp), verticalArrangement = Arrangement.spacedBy(7.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Icon(vis.icon, contentDescription = null, tint = glow, modifier = Modifier.size(16.dp))
                Text(
                    when {
                        isNeeds -> "${vis.fallbackName} · 需要你回答"
                        isStale -> "${vis.fallbackName} · 状态待确认"
                        else -> "${vis.fallbackName} · 执行中"
                    },
                    color = glow,
                    fontWeight = FontWeight.Bold,
                    fontSize = 12.sp,
                )
                Text(
                    if (isNeeds) (task.question ?: task.text) else task.text,
                    color = Color(0xFFE2E8F0),
                    fontSize = 12.sp,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
                if (!isNeeds && !isStale) {
                    Text(
                        formatElapsed(elapsedSec),
                        color = glow,
                        fontFamily = FontFamily.Monospace,
                        fontWeight = FontWeight.Bold,
                        fontSize = 12.sp,
                    )
                }
            }
            if (isNeeds) {
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
                    OutlinedTextField(
                        value = answerText,
                        onValueChange = { answerText = it },
                        placeholder = { Text("输入回答让 AI 继续…", color = Color(0xFF94A3B8), fontSize = 12.sp) },
                        singleLine = true,
                        colors = OutlinedTextFieldDefaults.colors(
                            focusedTextColor = Color.White,
                            unfocusedTextColor = Color.White,
                            focusedBorderColor = PilotColors.Azure,
                            unfocusedBorderColor = Color(0xFF334155),
                        ),
                        modifier = Modifier.weight(1f),
                    )
                    Button(
                        onClick = { onAnswer(answerText); answerText = "" },
                        shape = RoundedCornerShape(10.dp),
                        colors = ButtonDefaults.buttonColors(containerColor = PilotColors.Azure),
                    ) { Text("回答", fontSize = 12.sp) }
                }
            }
        }
    }
}

@Composable
private fun HeroScreenViewport(
    vm: PilotViewModel,
    state: PilotUiState,
    modifier: Modifier = Modifier,
) {
    val bmp = state.screenBitmap
    val watching = state.status?.brain?.watchActive == true

    Surface(
        color = Color(0xFF0A0D14),
        shape = RoundedCornerShape(20.dp),
        border = BorderStroke(
            width = if (state.touchControlEnabled) 1.5.dp else 1.dp,
            color = if (state.touchControlEnabled) PilotColors.Emerald.copy(alpha = 0.55f) else MaterialTheme.colorScheme.outline,
        ),
        shadowElevation = 4.dp,
        modifier = modifier,
    ) {
        Box(
            modifier = Modifier
                .fillMaxSize()
                .pointerInput(state.touchControlEnabled, state.zoomed, bmp?.width, bmp?.height) {
                    if (state.touchControlEnabled && bmp != null && bmp.width > 0 && bmp.height > 0) {
                        fun mapTapToNormalized(x: Float, y: Float): Pair<Float, Float>? {
                            val boxW = size.width.toFloat().coerceAtLeast(1f)
                            val boxH = size.height.toFloat().coerceAtLeast(1f)
                            val imgW = bmp.width.toFloat()
                            val imgH = bmp.height.toFloat()
                            val scale = if (state.zoomed) {
                                maxOf(boxW / imgW, boxH / imgH)
                            } else {
                                minOf(boxW / imgW, boxH / imgH)
                            }
                            val dispW = imgW * scale
                            val dispH = imgH * scale
                            val offX = (boxW - dispW) / 2f
                            val offY = (boxH - dispH) / 2f
                            val nx = (x - offX) / dispW
                            val ny = (y - offY) / dispH
                            if (nx < 0f || nx > 1f || ny < 0f || ny > 1f) return null
                            return nx to ny
                        }
                        detectTapGestures(
                            onTap = { offset ->
                                mapTapToNormalized(offset.x, offset.y)?.let { (nx, ny) ->
                                    vm.sendScreenTap(nx, ny, rightClick = false)
                                }
                            },
                            onDoubleTap = { offset ->
                                mapTapToNormalized(offset.x, offset.y)?.let { (nx, ny) ->
                                    vm.sendScreenTap(nx, ny, rightClick = false)
                                    vm.trackpadClick(doubleClick = true)
                                }
                            },
                            onLongPress = { offset ->
                                mapTapToNormalized(offset.x, offset.y)?.let { (nx, ny) ->
                                    vm.sendScreenTap(nx, ny, rightClick = true)
                                }
                            },
                        )
                    }
                },
            contentAlignment = Alignment.Center,
        ) {
            if (bmp != null) {
                Image(
                    bitmap = bmp.asImageBitmap(),
                    contentDescription = "电脑实时画面",
                    contentScale = if (state.zoomed) ContentScale.Crop else ContentScale.Fit,
                    modifier = Modifier.fillMaxSize(),
                )
            } else {
                Column(horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    CircularProgressIndicator(
                        modifier = Modifier.size(24.dp),
                        strokeWidth = 2.5.dp,
                        color = PilotColors.EmeraldGlow,
                    )
                    Text("正在连接电脑画面…", color = Color(0xFF94A3B8), fontSize = 13.sp)
                }
            }

            // Top-left live pill
            Surface(
                color = Color.Black.copy(alpha = 0.65f),
                shape = RoundedCornerShape(999.dp),
                modifier = Modifier.align(Alignment.TopStart).padding(10.dp),
            ) {
                Row(
                    modifier = Modifier.padding(horizontal = 9.dp, vertical = 4.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(5.dp),
                ) {
                    Box(
                        modifier = Modifier
                            .size(6.dp)
                            .clip(CircleShape)
                            .background(if (state.streaming) PilotColors.EmeraldGlow else Color(0xFF94A3B8)),
                    )
                    Text(
                        if (state.touchControlEnabled) "实时 · 可直接点屏" else "实时预览",
                        color = Color.White,
                        fontSize = 10.sp,
                        fontWeight = FontWeight.Medium,
                    )
                }
            }

            // Top-right Sharkode floating mini controls (Watch Window | Zoom | Refresh)
            Row(
                modifier = Modifier.align(Alignment.TopEnd).padding(8.dp),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                OverlayMiniBtn(
                    icon = Icons.Rounded.Visibility,
                    active = watching,
                    activeColor = PilotColors.Emerald,
                    onClick = vm::toggleWatchWindow,
                )
                OverlayMiniBtn(
                    icon = if (state.zoomed) Icons.Rounded.ZoomOut else Icons.Rounded.ZoomIn,
                    active = state.zoomed,
                    activeColor = PilotColors.Azure,
                    onClick = vm::toggleZoom,
                )
                OverlayMiniBtn(
                    icon = Icons.Rounded.Refresh,
                    active = false,
                    onClick = vm::refreshSnapshot,
                )
            }
        }
    }
}

@Composable
private fun OverlayMiniBtn(
    icon: ImageVector,
    active: Boolean,
    activeColor: Color = PilotColors.Emerald,
    onClick: () -> Unit,
) {
    Surface(
        onClick = onClick,
        shape = CircleShape,
        color = if (active) activeColor else Color.Black.copy(alpha = 0.62f),
        modifier = Modifier.size(32.dp),
    ) {
        Box(contentAlignment = Alignment.Center) {
            Icon(icon, contentDescription = null, tint = Color.White, modifier = Modifier.size(16.dp))
        }
    }
}

@Composable
private fun SharkodeActionToolbar(
    state: PilotUiState,
    onToggleTrackpad: () -> Unit,
    onToggleDirectTouch: () -> Unit,
    onToggleKeyboard: () -> Unit,
    onPickFile: () -> Unit,
    onToggleRemote: () -> Unit,
) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        ToolBarBtn(
            icon = Icons.Rounded.Mouse,
            label = "触控板",
            active = state.activePanel == "trackpad",
            modifier = Modifier.weight(1f),
            onClick = onToggleTrackpad,
        )
        ToolBarBtn(
            icon = Icons.Rounded.TouchApp,
            label = if (state.touchControlEnabled) "点屏开" else "点屏",
            active = state.touchControlEnabled,
            accentColor = PilotColors.Emerald,
            modifier = Modifier.weight(1f),
            onClick = onToggleDirectTouch,
        )
        ToolBarBtn(
            icon = Icons.Rounded.Keyboard,
            label = "输入法",
            active = state.activePanel == "keyboard",
            modifier = Modifier.weight(1f),
            onClick = onToggleKeyboard,
        )
        ToolBarBtn(
            icon = Icons.Rounded.AttachFile,
            label = if (state.uploadingFile) "传输中" else "传文件",
            active = state.uploadingFile,
            accentColor = PilotColors.Azure,
            modifier = Modifier.weight(1f),
            onClick = onPickFile,
        )
        ToolBarBtn(
            icon = Icons.Rounded.Tune,
            label = "遥控",
            active = state.activePanel == "remote",
            modifier = Modifier.weight(1f),
            onClick = onToggleRemote,
        )
    }
}

@Composable
private fun ToolBarBtn(
    icon: ImageVector,
    label: String,
    active: Boolean,
    accentColor: Color = PilotColors.Pill,
    modifier: Modifier = Modifier,
    onClick: () -> Unit,
) {
    val bg = if (active) accentColor else MaterialTheme.colorScheme.surface
    val fg = if (active) Color.White else MaterialTheme.colorScheme.onSurface
    Surface(
        onClick = onClick,
        shape = RoundedCornerShape(12.dp),
        color = bg,
        border = if (active) null else BorderStroke(1.dp, MaterialTheme.colorScheme.outline),
        modifier = modifier,
    ) {
        Column(
            modifier = Modifier.padding(vertical = 7.dp, horizontal = 2.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(2.dp),
        ) {
            Icon(icon, contentDescription = null, tint = fg, modifier = Modifier.size(17.dp))
            Text(label, fontSize = 10.sp, fontWeight = FontWeight.SemiBold, color = fg, maxLines = 1)
        }
    }
}

/** Sharkode-style laptop virtual trackpad with smooth relative swipe, drag toggle & scroll strip */
@Composable
private fun VirtualTrackpadDrawer(
    dragging: Boolean,
    onMove: (Float, Float) -> Unit,
    onLeftClick: () -> Unit,
    onDoubleClick: () -> Unit,
    onRightClick: () -> Unit,
    onToggleDrag: () -> Unit,
    onScroll: (Int) -> Unit,
) {
    Surface(
        color = MaterialTheme.colorScheme.surface,
        shape = RoundedCornerShape(18.dp),
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(modifier = Modifier.padding(8.dp), verticalArrangement = Arrangement.spacedBy(7.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth().height(132.dp),
                horizontalArrangement = Arrangement.spacedBy(7.dp),
            ) {
                // Main relative swipe pad
                Box(
                    modifier = Modifier
                        .weight(1f)
                        .fillMaxHeight()
                        .clip(RoundedCornerShape(14.dp))
                        .background(MaterialTheme.colorScheme.surfaceVariant)
                        .border(
                            1.dp,
                            if (dragging) PilotColors.Emerald else MaterialTheme.colorScheme.outline,
                            RoundedCornerShape(14.dp),
                        )
                        .pointerInput(Unit) {
                            detectDragGestures { change, dragAmount ->
                                change.consume()
                                onMove(dragAmount.x, dragAmount.y)
                            }
                        }
                        .pointerInput(Unit) {
                            detectTapGestures(
                                onTap = { onLeftClick() },
                                onDoubleTap = { onDoubleClick() },
                                onLongPress = { onRightClick() },
                            )
                        },
                    contentAlignment = Alignment.Center,
                ) {
                    Column(horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(3.dp)) {
                        Icon(
                            Icons.Rounded.Mouse,
                            contentDescription = null,
                            tint = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.55f),
                            modifier = Modifier.size(22.dp),
                        )
                        Text(
                            if (dragging) "正在拖住左键移动… 滑动拖拽窗口/文本" else "单指滑动移鼠标 · 轻点左键 · 长按右键",
                            fontSize = 11.sp,
                            color = if (dragging) PilotColors.Emerald else MaterialTheme.colorScheme.onSurfaceVariant,
                            fontWeight = FontWeight.Medium,
                        )
                    }
                }

                // Right-side vertical scroll strip
                Column(
                    modifier = Modifier.width(46.dp).fillMaxHeight(),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    Surface(
                        onClick = { onScroll(4) },
                        shape = RoundedCornerShape(12.dp),
                        color = MaterialTheme.colorScheme.surfaceVariant,
                        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline),
                        modifier = Modifier.fillMaxWidth().weight(1f),
                    ) {
                        Box(contentAlignment = Alignment.Center) {
                            Icon(Icons.Rounded.ArrowUpward, contentDescription = "上滚", modifier = Modifier.size(18.dp))
                        }
                    }
                    Surface(
                        onClick = { onScroll(-4) },
                        shape = RoundedCornerShape(12.dp),
                        color = MaterialTheme.colorScheme.surfaceVariant,
                        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline),
                        modifier = Modifier.fillMaxWidth().weight(1f),
                    ) {
                        Box(contentAlignment = Alignment.Center) {
                            Icon(Icons.Rounded.ArrowDownward, contentDescription = "下滚", modifier = Modifier.size(18.dp))
                        }
                    }
                }
            }

            // Bottom tactile mouse buttons (Left | Drag Hold | Right)
            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                OutlinedButton(
                    onClick = onLeftClick,
                    shape = RoundedCornerShape(11.dp),
                    contentPadding = PaddingValues(vertical = 6.dp),
                    modifier = Modifier.weight(1f).height(36.dp),
                ) { Text("左键", fontSize = 12.sp, fontWeight = FontWeight.SemiBold) }

                Button(
                    onClick = onToggleDrag,
                    shape = RoundedCornerShape(11.dp),
                    contentPadding = PaddingValues(vertical = 6.dp),
                    colors = ButtonDefaults.buttonColors(
                        containerColor = if (dragging) PilotColors.Emerald else MaterialTheme.colorScheme.surfaceVariant,
                        contentColor = if (dragging) Color.White else MaterialTheme.colorScheme.onSurface,
                    ),
                    modifier = Modifier.weight(1f).height(36.dp),
                ) { Text(if (dragging) "松开拖拽" else "按住拖拽", fontSize = 12.sp, fontWeight = FontWeight.SemiBold) }

                OutlinedButton(
                    onClick = onRightClick,
                    shape = RoundedCornerShape(11.dp),
                    contentPadding = PaddingValues(vertical = 6.dp),
                    modifier = Modifier.weight(1f).height(36.dp),
                ) { Text("右键", fontSize = 12.sp, fontWeight = FontWeight.SemiBold) }
            }
        }
    }
}

/** Sharkode-style Direct Phone IME -> PC Keyboard + Complete Shortcuts */
@Composable
private fun PhoneImeKeyboardDrawer(
    text: String,
    onTextChange: (String) -> Unit,
    onSendText: () -> Unit,
    onSendAndEnter: () -> Unit,
    onQuickKey: (List<String>) -> Unit,
) {
    Surface(
        color = MaterialTheme.colorScheme.surface,
        shape = RoundedCornerShape(18.dp),
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(modifier = Modifier.padding(10.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                OutlinedTextField(
                    value = text,
                    onValueChange = onTextChange,
                    placeholder = { Text("手机输入法直接打字到电脑光标处…", fontSize = 12.sp) },
                    singleLine = true,
                    shape = RoundedCornerShape(12.dp),
                    modifier = Modifier.weight(1f),
                )
                Button(
                    onClick = onSendText,
                    enabled = text.isNotEmpty(),
                    shape = RoundedCornerShape(12.dp),
                    contentPadding = PaddingValues(horizontal = 10.dp),
                    modifier = Modifier.height(48.dp),
                ) { Text("输入", fontSize = 12.sp) }
                Button(
                    onClick = onSendAndEnter,
                    enabled = text.isNotEmpty(),
                    shape = RoundedCornerShape(12.dp),
                    colors = ButtonDefaults.buttonColors(containerColor = PilotColors.Emerald, contentColor = Color.White),
                    contentPadding = PaddingValues(horizontal = 10.dp),
                    modifier = Modifier.height(48.dp),
                ) { Text("并回车", fontSize = 12.sp, fontWeight = FontWeight.Bold) }
            }

            LazyRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                val keys = listOf(
                    "回车" to listOf("return"),
                    "退格" to listOf("backspace"),
                    "Esc" to listOf("escape"),
                    "切窗口" to listOf("alt", "tab"),
                    "复制" to listOf("ctrl", "c"),
                    "粘贴" to listOf("ctrl", "v"),
                    "撤销" to listOf("ctrl", "z"),
                    "全选" to listOf("ctrl", "a"),
                    "开始键" to listOf("win"),
                    "↑" to listOf("up"),
                    "↓" to listOf("down"),
                    "←" to listOf("left"),
                    "→" to listOf("right"),
                )
                items(keys) { (lbl, combo) ->
                    Surface(
                        onClick = { onQuickKey(combo) },
                        shape = RoundedCornerShape(9.dp),
                        color = MaterialTheme.colorScheme.surfaceVariant,
                        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline),
                    ) {
                        Text(
                            lbl,
                            modifier = Modifier.padding(horizontal = 10.dp, vertical = 6.dp),
                            fontSize = 12.sp,
                            fontWeight = FontWeight.SemiBold,
                        )
                    }
                }
            }
        }
    }
}

private data class QuickRemoteItem(
    val cmd: String,
    val label: String,
    val icon: ImageVector,
    val danger: Boolean = false,
)

@Composable
private fun SystemQuickCommandsGrid(onCommand: (String) -> Unit) {
    val row1 = listOf(
        QuickRemoteItem("音量加", "音量 +", Icons.AutoMirrored.Rounded.VolumeUp),
        QuickRemoteItem("音量减", "音量 -", Icons.AutoMirrored.Rounded.VolumeDown),
        QuickRemoteItem("静音", "静音", Icons.AutoMirrored.Rounded.VolumeOff),
        QuickRemoteItem("播放暂停", "播放/暂停", Icons.Rounded.PlayCircle),
    )
    val row2 = listOf(
        QuickRemoteItem("下一首", "下一首", Icons.Rounded.SkipNext),
        QuickRemoteItem("截屏", "电脑截屏", Icons.Rounded.CameraAlt),
        QuickRemoteItem("锁屏", "锁屏", Icons.Rounded.Lock, danger = true),
        QuickRemoteItem("关机", "关机", Icons.Rounded.PowerSettingsNew, danger = true),
    )
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        listOf(row1, row2).forEach { row ->
            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                row.forEach { item ->
                    Surface(
                        onClick = { onCommand(item.cmd) },
                        shape = RoundedCornerShape(13.dp),
                        color = if (item.danger) PilotColors.Danger.copy(alpha = 0.07f) else MaterialTheme.colorScheme.surface,
                        border = BorderStroke(
                            1.dp,
                            if (item.danger) PilotColors.Danger.copy(alpha = 0.45f) else MaterialTheme.colorScheme.outline,
                        ),
                        modifier = Modifier.weight(1f),
                    ) {
                        Column(
                            modifier = Modifier.padding(vertical = 8.dp, horizontal = 2.dp),
                            horizontalAlignment = Alignment.CenterHorizontally,
                            verticalArrangement = Arrangement.spacedBy(2.dp),
                        ) {
                            Icon(
                                item.icon,
                                contentDescription = null,
                                tint = if (item.danger) PilotColors.Danger else MaterialTheme.colorScheme.onSurface,
                                modifier = Modifier.size(19.dp),
                            )
                            Text(
                                item.label,
                                fontSize = 10.sp,
                                fontWeight = FontWeight.SemiBold,
                                color = if (item.danger) PilotColors.Danger else MaterialTheme.colorScheme.onSurface,
                                maxLines = 1,
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun SharkodeBottomComposer(
    state: PilotUiState,
    compactMode: Boolean,
    onInputChange: (String) -> Unit,
    onSend: () -> Unit,
    onCancelReply: () -> Unit,
    onToggleVoiceAutoSend: () -> Unit,
    onStartRecord: () -> Boolean,
    onStopRecord: () -> Unit,
    onCancelRecord: () -> Unit,
) {
    val vis = agentVisual(state.selectedAgent)
    val targetLabel = state.status?.agents?.find { it.id == state.selectedAgent }?.shortName ?: vis.fallbackName

    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        if (!compactMode) {
            // Micro status + 1-tap voice mode switch
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(5.dp)) {
                    Icon(vis.icon, contentDescription = null, tint = vis.color, modifier = Modifier.size(13.dp))
                    Text(
                        if (state.replyTargetId != null) "追问对话 #${state.replyTargetId}" else "发给：$targetLabel（打开网页/软件自动极速直达）",
                        fontSize = 11.sp,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
                Surface(
                    onClick = onToggleVoiceAutoSend,
                    shape = RoundedCornerShape(999.dp),
                    color = if (state.voiceAutoSend) PilotColors.Emerald.copy(alpha = 0.14f) else MaterialTheme.colorScheme.surface,
                    border = BorderStroke(
                        1.dp,
                        if (state.voiceAutoSend) PilotColors.Emerald.copy(alpha = 0.55f) else MaterialTheme.colorScheme.outline,
                    ),
                ) {
                    Row(
                        modifier = Modifier.padding(horizontal = 8.dp, vertical = 3.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(3.dp),
                    ) {
                        Icon(
                            if (state.voiceAutoSend) Icons.Rounded.FlashOn else Icons.Rounded.Edit,
                            contentDescription = null,
                            tint = if (state.voiceAutoSend) PilotColors.Emerald else MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.size(11.dp),
                        )
                        Text(
                            if (state.voiceAutoSend) "松手直发" else "先核对文字",
                            fontSize = 10.sp,
                            fontWeight = FontWeight.SemiBold,
                            color = if (state.voiceAutoSend) PilotColors.Emerald else MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
            }

            // Text input row
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(7.dp)) {
                OutlinedTextField(
                    value = state.inputText,
                    onValueChange = onInputChange,
                    placeholder = {
                        Text(
                            if (state.replyTargetId != null) "继续追问…" else "打字指挥 $targetLabel 或输入「打开抖音」…",
                            fontSize = 13.sp,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    },
                    singleLine = true,
                    shape = RoundedCornerShape(999.dp),
                    modifier = Modifier.weight(1f),
                    trailingIcon = if (state.replyTargetId != null) {
                        {
                            IconButton(onClick = onCancelReply) {
                                Icon(Icons.Rounded.Close, contentDescription = "取消", modifier = Modifier.size(18.dp))
                            }
                        }
                    } else null,
                )
                FilledIconButton(
                    onClick = onSend,
                    enabled = state.inputText.isNotBlank(),
                    modifier = Modifier.size(46.dp),
                    colors = IconButtonDefaults.filledIconButtonColors(
                        containerColor = PilotColors.Pill,
                        contentColor = Color.White,
                    ),
                ) {
                    Icon(Icons.Rounded.ArrowUpward, contentDescription = "发送", modifier = Modifier.size(21.dp))
                }
            }
        }

        // Signature Sharkode Ink-Black Capsule: Hold to Talk with White Live Waveform!
        val pillBg = when {
            state.isRecording -> PilotColors.Danger
            state.isTranscribing -> PilotColors.Azure
            else -> PilotColors.Pill
        }
        Box(
            modifier = Modifier
                .fillMaxWidth()
                .height(50.dp)
                .clip(RoundedCornerShape(999.dp))
                .background(pillBg)
                .pointerInput(Unit) {
                    detectTapGestures(
                        onPress = {
                            if (onStartRecord()) {
                                val released = tryAwaitRelease()
                                if (released) onStopRecord() else onCancelRecord()
                            }
                        },
                    )
                },
            contentAlignment = Alignment.Center,
        ) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                when {
                    state.isRecording -> {
                        LiveWaveformBars(amplitude = state.micAmplitude)
                        Text("正在听你说话… 松手完成", color = Color.White, fontWeight = FontWeight.Bold, fontSize = 15.sp)
                    }
                    state.isTranscribing -> {
                        CircularProgressIndicator(modifier = Modifier.size(18.dp), strokeWidth = 2.2.dp, color = Color.White)
                        Text("正在识别语音…", color = Color.White, fontWeight = FontWeight.Bold, fontSize = 14.sp)
                    }
                    else -> {
                        Icon(Icons.Rounded.Mic, contentDescription = null, tint = Color.White, modifier = Modifier.size(20.dp))
                        Text(
                            if (state.voiceAutoSend) "按住说话 · 松手直发给 $targetLabel" else "按住说话",
                            color = Color.White,
                            fontWeight = FontWeight.Bold,
                            fontSize = 15.sp,
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun LiveWaveformBars(amplitude: Float) {
    val weights = listOf(0.45f, 0.78f, 1.0f, 0.85f, 0.65f)
    Row(
        horizontalArrangement = Arrangement.spacedBy(3.dp),
        verticalAlignment = Alignment.CenterVertically,
        modifier = Modifier.height(22.dp),
    ) {
        weights.forEach { w ->
            val target = (6f + (amplitude.coerceIn(0.08f, 1f) * 16f * w)).dp
            val h by animateDpAsState(targetValue = target, label = "wave")
            Box(
                modifier = Modifier
                    .width(3.5.dp)
                    .height(h)
                    .clip(RoundedCornerShape(999.dp))
                    .background(Color.White),
            )
        }
    }
}

@Composable
private fun ConfirmGlowCard(
    item: ConfirmItem,
    nowSec: Long,
    pinRequired: Boolean,
    onResolve: (Boolean, String?) -> Unit,
) {
    var pin by remember(item.confirmId) { mutableStateOf("") }
    val remain = (item.expiresAt.toLong() - nowSec).coerceAtLeast(0L)
    val title = when (item.kind) {
        "freefall" -> "需要你确认 · 电脑即将操作"
        "command" -> "安全提醒 · 高风险电脑操作"
        "mode" -> "确认开启「会动鼠标打字」"
        "codex_sandbox" -> "确认开启 GPT 完全控制电脑"
        else -> "需要你确认"
    }

    Surface(
        color = PilotColors.LiveCard,
        shape = RoundedCornerShape(18.dp),
        border = BorderStroke(1.5.dp, PilotColors.Amber.copy(alpha = 0.75f)),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(modifier = Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                Text(title, color = PilotColors.Amber, fontWeight = FontWeight.Bold, fontSize = 13.sp)
                Text("剩余 ${remain}秒", color = Color(0xFF94A3B8), fontFamily = FontFamily.Monospace, fontSize = 12.sp)
            }
            Text(item.summary, color = Color(0xFFE2E8F0), fontSize = 13.sp, lineHeight = 18.sp)
            if (pinRequired) {
                OutlinedTextField(
                    value = pin,
                    onValueChange = { pin = it },
                    placeholder = { Text("输入安全密码（拒绝不需要）", color = Color(0xFF94A3B8), fontSize = 12.sp) },
                    visualTransformation = PasswordVisualTransformation(),
                    singleLine = true,
                    colors = OutlinedTextFieldDefaults.colors(
                        focusedTextColor = Color.White,
                        unfocusedTextColor = Color.White,
                        focusedBorderColor = PilotColors.Amber,
                        unfocusedBorderColor = Color(0xFF334155),
                    ),
                    modifier = Modifier.fillMaxWidth(),
                )
            }
            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(
                    onClick = { onResolve(true, pin.ifBlank { null }) },
                    modifier = Modifier.weight(1f).height(40.dp),
                    shape = RoundedCornerShape(11.dp),
                    colors = ButtonDefaults.buttonColors(containerColor = PilotColors.Emerald, contentColor = Color(0xFF052E1C)),
                ) { Text("同意执行", fontWeight = FontWeight.Bold, fontSize = 13.sp) }
                OutlinedButton(
                    onClick = { onResolve(false, null) },
                    modifier = Modifier.weight(1f).height(40.dp),
                    shape = RoundedCornerShape(11.dp),
                    border = BorderStroke(1.dp, PilotColors.Danger.copy(alpha = 0.7f)),
                    colors = ButtonDefaults.outlinedButtonColors(contentColor = Color(0xFFFCA5A5)),
                ) { Text("拒绝", fontWeight = FontWeight.Bold, fontSize = 13.sp) }
            }
        }
    }
}

// -- Modal Bottom Sheets (Keep Main Cockpit Clean & Spacious Like Sharkode) --

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun AgentPickerSheet(vm: PilotViewModel, state: PilotUiState, onDismiss: () -> Unit) {
    val agents = state.status?.agents.orEmpty()
    val current = agents.find { it.id == state.selectedAgent }
    val brainMode = state.status?.brain?.mode ?: "dry-run"

    ModalBottomSheet(
        onDismissRequest = onDismiss,
        containerColor = MaterialTheme.colorScheme.surface,
        shape = RoundedCornerShape(topStart = 24.dp, topEnd = 24.dp),
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 16.dp)
                .padding(bottom = 28.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Text("选择帮你干活的 AI 助手", fontSize = 18.sp, fontWeight = FontWeight.Bold)
            Text(
                "像「打开网页版抖音」「打开微信」这类直接操作会 0.1 秒直接在你电脑真实浏览器/桌面打开；复杂任务交给选中的 AI 执行。",
                fontSize = 12.sp,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                lineHeight = 17.sp,
            )

            // Per-selected-AI quick options right at the top of the sheet
            if (current != null) {
                Surface(
                    color = MaterialTheme.colorScheme.background,
                    shape = RoundedCornerShape(14.dp),
                    border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Column(modifier = Modifier.padding(11.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text("当前助手设置（${current.shortName}）", fontSize = 12.sp, fontWeight = FontWeight.Bold)
                        LazyRow(horizontalArrangement = Arrangement.spacedBy(7.dp)) {
                            when (current.id) {
                                "codex" -> {
                                    item {
                                        FilterChip(
                                            selected = state.attachScreenshot,
                                            onClick = vm::toggleAttachScreenshot,
                                            label = { Text(if (state.attachScreenshot) "发消息带电脑截图" else "不带截图", fontSize = 12.sp) },
                                        )
                                    }
                                    item {
                                        val full = current.sandbox == "danger-full-access"
                                        FilterChip(
                                            selected = full,
                                            onClick = { vm.switchCodexSandbox(if (full) "workspace-write" else "danger-full-access") },
                                            label = { Text(if (full) "完全控制电脑" else "安全模式", fontSize = 12.sp) },
                                        )
                                    }
                                }
                                "freefall" -> {
                                    listOf("dry-run" to "仅演练", "guide" to "只指路", "drive" to "会动鼠标").forEach { (m, lbl) ->
                                        item {
                                            FilterChip(
                                                selected = brainMode == m,
                                                onClick = { vm.switchFreefallMode(m) },
                                                label = { Text(lbl, fontSize = 12.sp) },
                                            )
                                        }
                                    }
                                }
                                else -> {
                                    if (current.transport == "window_relay") {
                                        item {
                                            FilterChip(
                                                selected = state.autoSendRelay,
                                                onClick = vm::toggleAutoSendRelay,
                                                label = {
                                                    Text(
                                                        if (state.autoSendRelay) "防误发：核对窗口后自动发" else "仅复制到剪贴板",
                                                        fontSize = 12.sp,
                                                    )
                                                },
                                            )
                                        }
                                    } else {
                                        item {
                                            Text("已原生直连，且强制在真实 Windows 桌面/浏览器执行", fontSize = 12.sp, color = PilotColors.Emerald)
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }

            agents.forEach { ag ->
                val vis = agentVisual(ag.id)
                val selected = ag.id == state.selectedAgent
                Surface(
                    onClick = {
                        vm.selectAgent(ag.id)
                        onDismiss()
                    },
                    shape = RoundedCornerShape(16.dp),
                    color = if (selected) vis.color.copy(alpha = 0.10f) else MaterialTheme.colorScheme.background,
                    border = BorderStroke(if (selected) 1.5.dp else 1.dp, if (selected) vis.color else MaterialTheme.colorScheme.outline),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Row(
                        modifier = Modifier.padding(12.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(12.dp),
                    ) {
                        Box(
                            modifier = Modifier.size(40.dp).clip(CircleShape).background(vis.color.copy(alpha = 0.15f)),
                            contentAlignment = Alignment.Center,
                        ) {
                            Icon(vis.icon, contentDescription = null, tint = vis.color, modifier = Modifier.size(21.dp))
                        }
                        Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                Text(ag.name, fontSize = 14.sp, fontWeight = FontWeight.Bold)
                                if (vis.recommended) {
                                    Surface(color = PilotColors.Emerald.copy(alpha = 0.16f), shape = RoundedCornerShape(6.dp)) {
                                        Text("推荐", color = PilotColors.Emerald, fontSize = 10.sp, fontWeight = FontWeight.Bold, modifier = Modifier.padding(horizontal = 6.dp, vertical = 1.dp))
                                    }
                                }
                            }
                            Text(ag.roleDesc.ifBlank { vis.fallbackDesc }, fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                        if (selected) {
                            Icon(Icons.Rounded.CheckCircle, contentDescription = null, tint = vis.color, modifier = Modifier.size(22.dp))
                        }
                    }
                }
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun WindowPickerSheet(
    windows: List<DesktopWindow>,
    currentHwnd: Long?,
    onRefresh: () -> Unit,
    onSelect: (Long?, String?) -> Unit,
    onDismiss: () -> Unit,
) {
    ModalBottomSheet(
        onDismissRequest = onDismiss,
        containerColor = MaterialTheme.colorScheme.surface,
        shape = RoundedCornerShape(topStart = 24.dp, topEnd = 24.dp),
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 16.dp)
                .padding(bottom = 28.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text("选择手机查看的电脑画面", fontSize = 18.sp, fontWeight = FontWeight.Bold)
                TextButton(onClick = onRefresh) {
                    Icon(Icons.Rounded.Refresh, contentDescription = null, modifier = Modifier.size(16.dp))
                    Spacer(Modifier.width(4.dp))
                    Text("刷新列表")
                }
            }
            Text(
                "可以查看整块桌面，也可以像 Sharkode 一样单独锁定电脑里的某一个软件窗口。",
                fontSize = 12.sp,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )

            // Option 0: Full desktop
            Surface(
                onClick = { onSelect(null, "整块电脑屏幕") },
                shape = RoundedCornerShape(14.dp),
                color = if (currentHwnd == null) PilotColors.Emerald.copy(alpha = 0.12f) else MaterialTheme.colorScheme.background,
                border = BorderStroke(if (currentHwnd == null) 1.5.dp else 1.dp, if (currentHwnd == null) PilotColors.Emerald else MaterialTheme.colorScheme.outline),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Row(
                    modifier = Modifier.padding(13.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    Icon(Icons.Rounded.DesktopWindows, contentDescription = null, tint = PilotColors.Emerald, modifier = Modifier.size(22.dp))
                    Column(modifier = Modifier.weight(1f)) {
                        Text("整块电脑屏幕（默认）", fontSize = 14.sp, fontWeight = FontWeight.Bold)
                        Text("显示主显示器全部内容与实时鼠标指针", fontSize = 11.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                    if (currentHwnd == null) Icon(Icons.Rounded.CheckCircle, contentDescription = null, tint = PilotColors.Emerald)
                }
            }

            windows.forEach { w ->
                val selected = currentHwnd == w.hwnd
                Surface(
                    onClick = { onSelect(w.hwnd, w.title) },
                    shape = RoundedCornerShape(14.dp),
                    color = if (selected) PilotColors.Azure.copy(alpha = 0.12f) else MaterialTheme.colorScheme.background,
                    border = BorderStroke(if (selected) 1.5.dp else 1.dp, if (selected) PilotColors.Azure else MaterialTheme.colorScheme.outline),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Row(
                        modifier = Modifier.padding(12.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        Icon(
                            Icons.Rounded.FilterNone,
                            contentDescription = null,
                            tint = if (w.foreground) PilotColors.Azure else MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.size(19.dp),
                        )
                        Column(modifier = Modifier.weight(1f)) {
                            Text(w.title, fontSize = 13.sp, fontWeight = FontWeight.SemiBold, maxLines = 1, overflow = TextOverflow.Ellipsis)
                            Text(
                                buildString {
                                    append(w.process.removeSuffix(".exe"))
                                    if (w.foreground) append(" · 当前最前")
                                    if (w.minimized) append(" · 已最小化（点击将还原）")
                                },
                                fontSize = 11.sp,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                        if (selected) Icon(Icons.Rounded.CheckCircle, contentDescription = null, tint = PilotColors.Azure)
                    }
                }
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun DesktopAppsSheet(
    wakeApps: List<WakeApp>,
    onWake: (String) -> Unit,
    onDismiss: () -> Unit,
) {
    ModalBottomSheet(
        onDismissRequest = onDismiss,
        containerColor = MaterialTheme.colorScheme.surface,
        shape = RoundedCornerShape(topStart = 24.dp, topEnd = 24.dp),
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 16.dp)
                .padding(bottom = 28.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Text("一键打开 / 置顶电脑软件", fontSize = 18.sp, fontWeight = FontWeight.Bold)
            Text("绿点表示该软件已经在电脑上打开，点一下会直接切到最前面。", fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
            wakeApps.forEach { app ->
                val vis = agentVisual(app.appId)
                Surface(
                    onClick = { onWake(app.appId) },
                    shape = RoundedCornerShape(14.dp),
                    color = MaterialTheme.colorScheme.background,
                    border = BorderStroke(1.dp, if (app.running) PilotColors.Emerald.copy(alpha = 0.6f) else MaterialTheme.colorScheme.outline),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Row(
                        modifier = Modifier.padding(12.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(12.dp),
                    ) {
                        Box(
                            modifier = Modifier.size(38.dp).clip(CircleShape).background(vis.color.copy(alpha = 0.14f)),
                            contentAlignment = Alignment.Center,
                        ) {
                            Icon(vis.icon, contentDescription = null, tint = vis.color, modifier = Modifier.size(20.dp))
                        }
                        Column(modifier = Modifier.weight(1f)) {
                            Text(app.shortLabel, fontSize = 14.sp, fontWeight = FontWeight.Bold)
                            Text(app.name, fontSize = 11.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                        Surface(
                            color = if (app.running) PilotColors.Emerald.copy(alpha = 0.14f) else MaterialTheme.colorScheme.surfaceVariant,
                            shape = RoundedCornerShape(999.dp),
                        ) {
                            Text(
                                if (app.running) "● 已打开" else "点击启动",
                                fontSize = 11.sp,
                                fontWeight = FontWeight.SemiBold,
                                color = if (app.running) PilotColors.Emerald else MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.padding(horizontal = 9.dp, vertical = 4.dp),
                            )
                        }
                    }
                }
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun TaskHistorySheet(
    tasks: List<TaskItem>,
    onFollowUp: (Int) -> Unit,
    onDismiss: () -> Unit,
) {
    ModalBottomSheet(
        onDismissRequest = onDismiss,
        containerColor = MaterialTheme.colorScheme.surface,
        shape = RoundedCornerShape(topStart = 24.dp, topEnd = 24.dp),
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 16.dp)
                .padding(bottom = 28.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Text("任务与对话记录（共 ${tasks.size} 条）", fontSize = 18.sp, fontWeight = FontWeight.Bold)
            if (tasks.isEmpty()) {
                Text("还没有记录，回到主屏按住底部「按住说话」试试吧！", fontSize = 13.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
            } else {
                tasks.forEach { t ->
                    TaskHistoryCard(task = t, onFollowUp = { onFollowUp(t.localId) })
                }
            }
        }
    }
}

@Composable
private fun TaskHistoryCard(task: TaskItem, onFollowUp: () -> Unit) {
    var showNotes by remember(task.localId) { mutableStateOf(false) }
    val vis = agentVisual(task.agent)
    val badgeKey = task.outcome ?: task.state
    val badgeColor = when (badgeKey) {
        "completed" -> PilotColors.Emerald
        "needs_input", "stale_unknown" -> PilotColors.Amber
        "stopped", "failed", "error" -> PilotColors.Danger
        else -> PilotColors.Azure
    }
    val badgeLabel = when (badgeKey) {
        "completed" -> "已完成"
        "needs_input" -> "需回答"
        "stopped" -> "已停止"
        "active" -> "执行中"
        "queued" -> "排队中"
        "stale_unknown" -> "待确认"
        "failed", "error" -> if (task.reply?.contains("防误发已拦截") == true) "已拦截防误发" else "未完成"
        else -> badgeKey
    }
    val canFollowUp = task.source == "pilot" && !task.sessionId.isNullOrBlank() &&
        task.agent == "codex" && task.state == "done"

    Surface(
        color = MaterialTheme.colorScheme.background,
        shape = RoundedCornerShape(15.dp),
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(modifier = Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(7.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    Icon(vis.icon, contentDescription = null, tint = vis.color, modifier = Modifier.size(15.dp))
                    Text(
                        "${vis.fallbackName} · ${friendlyModeLabel(task.mode)}",
                        fontSize = 12.sp,
                        fontWeight = FontWeight.SemiBold,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                Surface(color = badgeColor.copy(alpha = 0.14f), shape = RoundedCornerShape(999.dp)) {
                    Text(badgeLabel, fontSize = 11.sp, fontWeight = FontWeight.Bold, color = badgeColor, modifier = Modifier.padding(horizontal = 8.dp, vertical = 2.dp))
                }
            }
            Text(task.text, fontSize = 14.sp, fontWeight = FontWeight.Medium)
            if (!task.reply.isNullOrBlank()) {
                Surface(
                    color = MaterialTheme.colorScheme.surface,
                    shape = RoundedCornerShape(10.dp),
                    border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text(task.reply, modifier = Modifier.padding(10.dp), fontSize = 13.sp, lineHeight = 18.sp)
                }
            }
            if (task.notes.isNotEmpty() || canFollowUp) {
                Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                    if (task.notes.isNotEmpty()) {
                        TextButton(onClick = { showNotes = !showNotes }, contentPadding = PaddingValues(horizontal = 4.dp)) {
                            Text(if (showNotes) "收起明细" else "查看明细", fontSize = 11.sp)
                        }
                    } else Spacer(Modifier.width(1.dp))
                    if (canFollowUp) {
                        TextButton(onClick = onFollowUp) {
                            Icon(Icons.AutoMirrored.Rounded.Reply, contentDescription = null, modifier = Modifier.size(15.dp))
                            Spacer(Modifier.width(4.dp))
                            Text("继续追问", fontSize = 12.sp, fontWeight = FontWeight.Bold)
                        }
                    }
                }
            }
            if (showNotes && task.notes.isNotEmpty()) {
                Text(task.notes.takeLast(4).joinToString("\n"), fontSize = 11.sp, fontFamily = FontFamily.Monospace, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
    }
}

@Composable
private fun SettingsDialog(
    state: PilotUiState,
    onDismiss: () -> Unit,
    onToggleVoiceAutoSend: () -> Unit,
    onSaveUrls: (String, String) -> Unit,
    onOpenBatterySettings: () -> Unit,
    onUnpair: () -> Unit,
) {
    var lan by remember(state.lanUrl) { mutableStateOf(state.lanUrl) }
    var remote by remember(state.remoteUrl) { mutableStateOf(state.remoteUrl) }

    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("设置 · 掌舵 v0.4.0", fontSize = 17.sp, fontWeight = FontWeight.Bold) },
        text = {
            Column(
                modifier = Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                Text("当前电脑：${state.baseUrl}", fontSize = 12.sp, fontFamily = FontFamily.Monospace)
                Text("设备密钥已采用 Android Keystore 硬件加密", fontSize = 11.sp, color = PilotColors.Emerald)

                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Column(modifier = Modifier.weight(1f)) {
                        Text("按住说话松手直发", fontSize = 14.sp, fontWeight = FontWeight.Medium)
                        Text("关闭时先转文字核对，更防误操作", fontSize = 11.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                    Switch(checked = state.voiceAutoSend, onCheckedChange = { onToggleVoiceAutoSend() })
                }

                HorizontalDivider()
                Text("双地址自动切换（家里 / 外出）", fontSize = 12.sp, fontWeight = FontWeight.SemiBold)
                OutlinedTextField(value = lan, onValueChange = { lan = it }, label = { Text("家里 Wi-Fi 地址") }, singleLine = true, modifier = Modifier.fillMaxWidth())
                OutlinedTextField(value = remote, onValueChange = { remote = it }, label = { Text("远程 HTTPS 地址（选填）") }, singleLine = true, modifier = Modifier.fillMaxWidth())
                Button(onClick = { onSaveUrls(lan, remote) }, modifier = Modifier.fillMaxWidth(), shape = RoundedCornerShape(10.dp)) { Text("保存地址") }

                OutlinedButton(onClick = onOpenBatterySettings, modifier = Modifier.fillMaxWidth()) {
                    Text("允许后台运行（一加 / ColorOS 保活）")
                }
                OutlinedButton(
                    onClick = onUnpair,
                    modifier = Modifier.fillMaxWidth(),
                    colors = ButtonDefaults.outlinedButtonColors(contentColor = PilotColors.Danger),
                ) { Text("断开并重新扫码") }
            }
        },
        confirmButton = { TextButton(onClick = onDismiss) { Text("完成", fontWeight = FontWeight.Bold) } },
    )
}
