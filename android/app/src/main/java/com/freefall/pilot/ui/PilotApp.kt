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
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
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
        fallbackDesc = "超级助手 · 直接调用电脑工具、读写文件、处理复杂任务",
        recommended = true,
    )
    "dsh", "deepseek" -> BrandVisual(
        icon = Icons.Rounded.Psychology,
        color = PilotColors.BrandDeepSeek,
        fallbackName = "DeepSeek",
        fallbackDesc = "深度思考 · 自动打开并核对窗口后安全发送",
    )
    "workbuddy" -> BrandVisual(
        icon = Icons.Rounded.Workspaces,
        color = PilotColors.BrandWorkBuddy,
        fallbackName = "WorkBuddy",
        fallbackDesc = "办公搭子 · 自动打开并核对窗口后安全发送",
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
        fallbackDesc = "看屏点鼠标 · 直接帮你点电脑，危险操作先在手机问你",
    )
    "ccswitch" -> BrandVisual(
        icon = Icons.Rounded.Bolt,
        color = PilotColors.BrandProxy,
        fallbackName = "云端代理",
        fallbackDesc = "打开云端代理给本地模型提速",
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

private fun friendlyTransportTag(ag: AgentInfo): String = when {
    ag.id == "codex" -> if (ag.available) "直接对话 · 速度快" else "电脑未装 Codex"
    ag.id == "antigravity" && (ag.transport == "conversation_api" || ag.transport == "agy_cli") -> "原生直连 · 反应快"
    ag.id == "freefall" -> if (ag.available) "看屏控鼠标 · 本地较慢" else "等待连接电脑"
    ag.transport == "window_relay" -> "防误发核验 · 自动切窗口"
    else -> ag.detail.ifBlank { "已就绪" }
}

@Composable
fun PilotAppRoot(vm: PilotViewModel) {
    val state by vm.ui.collectAsState()
    val context = LocalContext.current

    // Request POST_NOTIFICATIONS on Android 13+ once paired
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
                CockpitScreen(vm, state)
            }

            // Floating dark toast banner
            AnimatedVisibility(
                visible = state.toastMessage != null,
                modifier = Modifier
                    .align(Alignment.TopCenter)
                    .padding(top = 12.dp, start = 16.dp, end = 16.dp),
            ) {
                Surface(
                    color = PilotColors.LiveCard,
                    contentColor = Color.White,
                    shape = RoundedCornerShape(16.dp),
                    shadowElevation = 10.dp,
                    border = BorderStroke(1.dp, Color.White.copy(alpha = 0.12f)),
                ) {
                    Row(
                        modifier = Modifier.padding(horizontal = 16.dp, vertical = 10.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Icon(
                            Icons.Rounded.Info,
                            contentDescription = null,
                            tint = PilotColors.EmeraldGlow,
                            modifier = Modifier.size(16.dp),
                        )
                        Text(
                            text = state.toastMessage.orEmpty(),
                            fontSize = 13.sp,
                            fontWeight = FontWeight.Medium,
                        )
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
        if (!contents.isNullOrBlank()) {
            vm.pairFromQr(contents)
        }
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
                Icon(
                    Icons.Rounded.Explore,
                    contentDescription = null,
                    tint = PilotColors.EmeraldGlow,
                    modifier = Modifier.size(38.dp),
                )
            }
        }
        Spacer(Modifier.height(16.dp))
        Text("掌舵 · 手机遥控电脑 AI", fontSize = 24.sp, fontWeight = FontWeight.Bold)
        Spacer(Modifier.height(6.dp))
        Text(
            "在电脑浏览器打开配对页面，用下方按钮扫一下二维码，就能在手机上说话指挥电脑里的 AI 干活",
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
                Text("扫不了码？手动输入连接", fontWeight = FontWeight.SemiBold, fontSize = 14.sp)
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
private fun CockpitScreen(vm: PilotViewModel, state: PilotUiState) {
    val context = LocalContext.current
    val haptic = LocalHapticFeedback.current
    var showSettings by remember { mutableStateOf(false) }
    var showAgentSheet by remember { mutableStateOf(false) }

    val micPermLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) { granted ->
        if (granted) vm.showToast("已打开麦克风权限，现在长按底部黑按钮即可说话")
        else vm.showToast("未打开麦克风权限，暂时无法语音输入")
    }

    Scaffold(
        containerColor = MaterialTheme.colorScheme.background,
        bottomBar = {
            BottomVoiceComposer(
                state = state,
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
        },
    ) { innerPadding ->
        LazyColumn(
            modifier = Modifier
                .fillMaxSize()
                .padding(innerPadding)
                .padding(horizontal = 14.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
            contentPadding = PaddingValues(top = 8.dp, bottom = 14.dp),
        ) {
            // 1. Clean Top Header Bar (Brand + PC Connection Pill + Icon Controls + Red E-Stop)
            item {
                TopHeaderBar(
                    deviceName = state.deviceName,
                    connected = state.status?.brain?.connected == true,
                    highRiskBlocked = state.status?.highRiskBlocked == true,
                    darkTheme = state.darkTheme,
                    onToggleTheme = vm::toggleTheme,
                    onRefresh = vm::refreshAll,
                    onOpenSettings = { showSettings = true },
                    onEstop = {
                        haptic.performHapticFeedback(HapticFeedbackType.LongPress)
                        vm.emergencyStop()
                    },
                )
            }

            // 2. Friendly 3-step beginner quick guide (dismissible, reopenable in Settings)
            if (!state.guideDismissed) {
                item {
                    BeginnerGuideCard(onDismiss = vm::dismissGuide)
                }
            }

            // 3. One-tap PC desktop software launcher bar with colored icons
            val wakeApps = state.status?.wakeApps.orEmpty()
            if (wakeApps.isNotEmpty()) {
                item {
                    WakeBarSection(wakeApps = wakeApps, onWake = vm::wakeApp)
                }
            }

            // 4. Prominent Full-Width Current AI Selector Card (tap to open rich bottom sheet)
            item {
                CurrentAgentCard(
                    state = state,
                    onOpenPicker = { showAgentSheet = true },
                )
            }

            // 5. Context options for selected AI (100% plain Chinese, zero dev jargon)
            item {
                AgentOptionsCard(vm = vm, state = state, onPickFaster = { showAgentSheet = true })
            }

            // 6. Pending Approvals (Glowing dark amber card)
            val confirms = state.status?.pendingConfirms.orEmpty()
            items(confirms, key = { "cfm_${it.confirmId}" }) { c ->
                ConfirmGlowCard(
                    item = c,
                    nowSec = state.nowSec,
                    pinRequired = state.status?.pinConfigured == true,
                    onResolve = { approved, pin -> vm.resolveConfirm(c.confirmId, approved, pin) },
                )
            }

            // 7. Active / Needs-Input live cards
            val liveTasks = state.tasks.filter {
                it.source == "pilot" && (
                    it.state == "active" || it.state == "queued" ||
                        (it.outcome == "needs_input" && it.answer.isNullOrBlank()) ||
                        it.state == "stale_unknown"
                    )
            }.take(3)
            items(liveTasks, key = { "live_${it.localId}" }) { t ->
                LiveTaskCard(task = t, onAnswer = { ans -> vm.answerNeedsInput(t.localId, ans) })
            }

            // 8. Live PC Screen + Touch Control + Quick Keyboard
            item {
                ScreenViewportCard(vm = vm, state = state)
            }

            // 9. Mode Tabs: AI Assistant vs Quick PC Remote
            item {
                ModeTabsRow(
                    selectedTab = state.selectedTab,
                    onSelect = vm::setTab,
                )
            }

            if (state.selectedTab == 1) {
                item {
                    SystemQuickCommandsGrid(onCommand = vm::sendSystemCommand)
                }
            }

            // 10. Clean Task & Chat History
            item {
                Row(
                    modifier = Modifier.fillMaxWidth().padding(top = 4.dp),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        Icon(
                            Icons.Rounded.Forum,
                            contentDescription = null,
                            tint = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.size(15.dp),
                        )
                        Text(
                            "最近的对话与任务",
                            fontSize = 13.sp,
                            fontWeight = FontWeight.Bold,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                    Text(
                        "共 ${state.tasks.size} 条",
                        fontSize = 12.sp,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }

            if (state.tasks.isEmpty()) {
                item {
                    Surface(
                        color = MaterialTheme.colorScheme.surface,
                        shape = RoundedCornerShape(16.dp),
                        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline),
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Column(
                            modifier = Modifier.padding(18.dp),
                            horizontalAlignment = Alignment.CenterHorizontally,
                            verticalArrangement = Arrangement.spacedBy(6.dp),
                        ) {
                            Icon(
                                Icons.Rounded.Mic,
                                contentDescription = null,
                                tint = PilotColors.Emerald,
                                modifier = Modifier.size(28.dp),
                            )
                            Text("还没有任务记录", fontSize = 14.sp, fontWeight = FontWeight.SemiBold)
                            Text(
                                "按住最底部黑色「按住说话」按钮，说出想让电脑干的事即可开始",
                                fontSize = 12.sp,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                textAlign = TextAlign.Center,
                            )
                        }
                    }
                }
            } else {
                items(state.tasks, key = { "task_${it.localId}" }) { t ->
                    TaskHistoryCard(task = t, onFollowUp = { vm.setReplyTarget(t.localId) })
                }
            }
        }
    }

    // Bottom sheet AI Picker — big, clear, beginner-friendly
    if (showAgentSheet) {
        val agents = state.status?.agents.orEmpty()
        ModalBottomSheet(
            onDismissRequest = { showAgentSheet = false },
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
                Text("选择谁来帮你干活", fontSize = 18.sp, fontWeight = FontWeight.Bold)
                Text(
                    "日常提问、写文档、改代码优先选前两个（反应最快）；选 DeepSeek / WorkBuddy / 豆包会自动核对窗口，绝不误发到微信。",
                    fontSize = 12.sp,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    lineHeight = 18.sp,
                )
                Spacer(Modifier.height(2.dp))
                agents.forEach { ag ->
                    val vis = agentVisual(ag.id)
                    val selected = ag.id == state.selectedAgent
                    Surface(
                        onClick = {
                            vm.selectAgent(ag.id)
                            showAgentSheet = false
                        },
                        shape = RoundedCornerShape(16.dp),
                        color = if (selected) vis.color.copy(alpha = 0.10f) else MaterialTheme.colorScheme.background,
                        border = BorderStroke(
                            width = if (selected) 1.5.dp else 1.dp,
                            color = if (selected) vis.color else MaterialTheme.colorScheme.outline,
                        ),
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Row(
                            modifier = Modifier.padding(12.dp),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(12.dp),
                        ) {
                            Box(
                                modifier = Modifier
                                    .size(42.dp)
                                    .clip(CircleShape)
                                    .background(vis.color.copy(alpha = 0.15f)),
                                contentAlignment = Alignment.Center,
                            ) {
                                Icon(vis.icon, contentDescription = null, tint = vis.color, modifier = Modifier.size(22.dp))
                            }
                            Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                                Row(
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                                ) {
                                    Text(ag.name, fontSize = 14.sp, fontWeight = FontWeight.Bold)
                                    if (vis.recommended) {
                                        Surface(
                                            color = PilotColors.Emerald.copy(alpha = 0.16f),
                                            shape = RoundedCornerShape(6.dp),
                                        ) {
                                            Text(
                                                "推荐",
                                                color = PilotColors.Emerald,
                                                fontSize = 10.sp,
                                                fontWeight = FontWeight.Bold,
                                                modifier = Modifier.padding(horizontal = 6.dp, vertical = 1.dp),
                                            )
                                        }
                                    }
                                }
                                Text(
                                    ag.roleDesc.ifBlank { vis.fallbackDesc },
                                    fontSize = 12.sp,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    lineHeight = 16.sp,
                                )
                                Text(
                                    friendlyTransportTag(ag),
                                    fontSize = 11.sp,
                                    color = if (ag.id == "freefall") PilotColors.Amber else vis.color,
                                    fontWeight = FontWeight.Medium,
                                )
                            }
                            if (selected) {
                                Icon(
                                    Icons.Rounded.CheckCircle,
                                    contentDescription = "已选中",
                                    tint = vis.color,
                                    modifier = Modifier.size(22.dp),
                                )
                            }
                        }
                    }
                }
            }
        }
    }

    if (showSettings) {
        SettingsDialog(
            state = state,
            onDismiss = { showSettings = false },
            onToggleVoiceAutoSend = vm::toggleVoiceAutoSend,
            onShowGuideAgain = {
                showSettings = false
                vm.showGuideAgain()
            },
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
private fun TopHeaderBar(
    deviceName: String,
    connected: Boolean,
    highRiskBlocked: Boolean,
    darkTheme: Boolean,
    onToggleTheme: () -> Unit,
    onRefresh: () -> Unit,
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
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            modifier = Modifier.weight(1f),
        ) {
            Surface(
                color = PilotColors.Pill,
                shape = RoundedCornerShape(10.dp),
                modifier = Modifier.size(34.dp),
            ) {
                Box(contentAlignment = Alignment.Center) {
                    Icon(
                        Icons.Rounded.Explore,
                        contentDescription = null,
                        tint = PilotColors.EmeraldGlow,
                        modifier = Modifier.size(20.dp),
                    )
                }
            }
            Column {
                Text("掌舵", fontSize = 18.sp, fontWeight = FontWeight.Bold, lineHeight = 20.sp)
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    Box(
                        modifier = Modifier
                            .size(7.dp)
                            .clip(CircleShape)
                            .background(if (connected) PilotColors.Emerald else PilotColors.Danger),
                    )
                    Text(
                        text = if (connected) {
                            "已连 $deviceName" + if (highRiskBlocked) " · 公网" else ""
                        } else {
                            "电脑连接中…"
                        },
                        fontSize = 11.sp,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
            }
        }
        Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
            SmallIconChip(if (darkTheme) Icons.Rounded.LightMode else Icons.Rounded.DarkMode, onToggleTheme)
            SmallIconChip(Icons.Rounded.Refresh, onRefresh)
            SmallIconChip(Icons.Rounded.Settings, onOpenSettings)
            Button(
                onClick = onEstop,
                shape = RoundedCornerShape(999.dp),
                contentPadding = PaddingValues(horizontal = 12.dp, vertical = 0.dp),
                modifier = Modifier.height(36.dp),
                colors = ButtonDefaults.buttonColors(containerColor = PilotColors.Danger, contentColor = Color.White),
            ) {
                Icon(Icons.Rounded.StopCircle, contentDescription = null, modifier = Modifier.size(16.dp))
                Spacer(Modifier.width(4.dp))
                Text("急停", fontWeight = FontWeight.Bold, fontSize = 13.sp)
            }
        }
    }
}

@Composable
private fun SmallIconChip(icon: ImageVector, onClick: () -> Unit) {
    Surface(
        onClick = onClick,
        shape = RoundedCornerShape(11.dp),
        color = MaterialTheme.colorScheme.surface,
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline),
        modifier = Modifier.size(36.dp),
    ) {
        Box(contentAlignment = Alignment.Center) {
            Icon(icon, contentDescription = null, modifier = Modifier.size(18.dp))
        }
    }
}

@Composable
private fun BeginnerGuideCard(onDismiss: () -> Unit) {
    Surface(
        color = PilotColors.Emerald.copy(alpha = 0.08f),
        shape = RoundedCornerShape(16.dp),
        border = BorderStroke(1.dp, PilotColors.Emerald.copy(alpha = 0.35f)),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(modifier = Modifier.padding(13.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    Icon(Icons.Rounded.HelpOutline, contentDescription = null, tint = PilotColors.Emerald, modifier = Modifier.size(17.dp))
                    Text("3 步快速上手", fontSize = 13.sp, fontWeight = FontWeight.Bold, color = PilotColors.Emerald)
                }
                TextButton(
                    onClick = onDismiss,
                    contentPadding = PaddingValues(horizontal = 8.dp, vertical = 0.dp),
                    modifier = Modifier.height(26.dp),
                ) {
                    Text("我知道了", fontSize = 12.sp, fontWeight = FontWeight.SemiBold)
                }
            }
            Text("① 先选 AI 助手：日常优先选 GPT 或 Antigravity（速度最快）", fontSize = 12.sp, lineHeight = 17.sp)
            Text("② 按住底部黑色按钮说话，松手转文字或直接发给 AI", fontSize = 12.sp, lineHeight = 17.sp)
            Text("③ 点「点屏控鼠标」可手点电脑；右上角红「急停」随时刹停", fontSize = 12.sp, lineHeight = 17.sp)
        }
    }
}

@Composable
private fun WakeBarSection(wakeApps: List<WakeApp>, onWake: (String) -> Unit) {
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(5.dp)) {
                Icon(
                    Icons.Rounded.Apps,
                    contentDescription = null,
                    tint = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.size(14.dp),
                )
                Text(
                    "一键打开电脑软件",
                    fontSize = 12.sp,
                    fontWeight = FontWeight.SemiBold,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                Box(modifier = Modifier.size(6.dp).clip(CircleShape).background(PilotColors.Emerald))
                Text("绿点 = 已打开", fontSize = 11.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
        LazyRow(horizontalArrangement = Arrangement.spacedBy(7.dp)) {
            items(wakeApps, key = { it.appId }) { app ->
                val vis = agentVisual(app.appId)
                Surface(
                    onClick = { onWake(app.appId) },
                    shape = RoundedCornerShape(999.dp),
                    color = if (app.running) vis.color.copy(alpha = 0.10f) else MaterialTheme.colorScheme.surface,
                    border = BorderStroke(
                        1.dp,
                        if (app.running) PilotColors.Emerald.copy(alpha = 0.65f) else MaterialTheme.colorScheme.outline,
                    ),
                ) {
                    Row(
                        modifier = Modifier.padding(horizontal = 11.dp, vertical = 7.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        Icon(
                            vis.icon,
                            contentDescription = null,
                            tint = vis.color,
                            modifier = Modifier.size(15.dp),
                        )
                        Text(app.shortLabel, fontSize = 12.sp, fontWeight = FontWeight.SemiBold)
                        Box(
                            modifier = Modifier
                                .size(6.dp)
                                .clip(CircleShape)
                                .background(
                                    if (app.running) PilotColors.Emerald
                                    else MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.30f),
                                ),
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun CurrentAgentCard(state: PilotUiState, onOpenPicker: () -> Unit) {
    val agents = state.status?.agents.orEmpty()
    val current: AgentInfo? = agents.find { it.id == state.selectedAgent }
    val vis = agentVisual(state.selectedAgent)

    Surface(
        onClick = onOpenPicker,
        shape = RoundedCornerShape(18.dp),
        color = MaterialTheme.colorScheme.surface,
        border = BorderStroke(1.2.dp, vis.color.copy(alpha = 0.45f)),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Row(
            modifier = Modifier.padding(horizontal = 13.dp, vertical = 12.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Box(
                modifier = Modifier
                    .size(42.dp)
                    .clip(CircleShape)
                    .background(vis.color.copy(alpha = 0.15f)),
                contentAlignment = Alignment.Center,
            ) {
                Icon(vis.icon, contentDescription = null, tint = vis.color, modifier = Modifier.size(23.dp))
            }
            Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text(
                        current?.name ?: vis.fallbackName,
                        fontSize = 15.sp,
                        fontWeight = FontWeight.Bold,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
                Text(
                    current?.roleDesc?.ifBlank { vis.fallbackDesc } ?: vis.fallbackDesc,
                    fontSize = 12.sp,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            Surface(
                color = vis.color.copy(alpha = 0.12f),
                shape = RoundedCornerShape(999.dp),
            ) {
                Row(
                    modifier = Modifier.padding(horizontal = 10.dp, vertical = 6.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(3.dp),
                ) {
                    Icon(Icons.Rounded.SwapHoriz, contentDescription = null, tint = vis.color, modifier = Modifier.size(15.dp))
                    Text("切换", color = vis.color, fontSize = 12.sp, fontWeight = FontWeight.Bold)
                }
            }
        }
    }
}

@Composable
private fun AgentOptionsCard(vm: PilotViewModel, state: PilotUiState, onPickFaster: () -> Unit) {
    if (state.selectedTab != 0) return
    val ag = state.status?.agents?.find { it.id == state.selectedAgent } ?: return
    val brainMode = state.status?.brain?.mode ?: "dry-run"

    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        LazyRow(horizontalArrangement = Arrangement.spacedBy(7.dp), verticalAlignment = Alignment.CenterVertically) {
            when (ag.id) {
                "codex" -> {
                    item {
                        IconOptionPill(
                            icon = Icons.Rounded.PhotoCamera,
                            label = if (state.attachScreenshot) "发消息带电脑截图" else "仅发文字（不截图）",
                            active = state.attachScreenshot,
                            onClick = vm::toggleAttachScreenshot,
                        )
                    }
                    item {
                        val full = ag.sandbox == "danger-full-access"
                        IconOptionPill(
                            icon = if (full) Icons.Rounded.Warning else Icons.Rounded.Shield,
                            label = if (full) "完全控制电脑" else "安全模式",
                            active = full,
                            accent = if (full) PilotColors.Amber else null,
                            onClick = { vm.switchCodexSandbox(if (full) "workspace-write" else "danger-full-access") },
                        )
                    }
                }
                "freefall" -> {
                    listOf(
                        Triple("dry-run", "仅演练（不动鼠标）", Icons.Rounded.Visibility),
                        Triple("guide", "只指路", Icons.Rounded.NearMe),
                        Triple("drive", "会动鼠标打字", Icons.Rounded.Mouse),
                    ).forEach { (m, lbl, ic) ->
                        item {
                            IconOptionPill(
                                icon = ic,
                                label = lbl,
                                active = brainMode == m,
                                accent = if (m == "drive" && brainMode == m) PilotColors.Amber else null,
                                onClick = { vm.switchFreefallMode(m) },
                            )
                        }
                    }
                }
                else -> {
                    if (ag.transport == "window_relay") {
                        item {
                            IconOptionPill(
                                icon = if (state.autoSendRelay) Icons.Rounded.VerifiedUser else Icons.Rounded.ContentCopy,
                                label = if (state.autoSendRelay) "防误发：核对窗口后自动发" else "仅复制到剪贴板",
                                active = state.autoSendRelay,
                                accent = if (state.autoSendRelay) PilotColors.EmeraldGlow else null,
                                onClick = vm::toggleAutoSendRelay,
                            )
                        }
                    } else {
                        item {
                            Surface(
                                color = PilotColors.BrandAntigravity.copy(alpha = 0.10f),
                                shape = RoundedCornerShape(10.dp),
                            ) {
                                Row(
                                    modifier = Modifier.padding(horizontal = 10.dp, vertical = 6.dp),
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.spacedBy(5.dp),
                                ) {
                                    Icon(
                                        Icons.Rounded.Bolt,
                                        contentDescription = null,
                                        tint = PilotColors.BrandAntigravity,
                                        modifier = Modifier.size(14.dp),
                                    )
                                    Text(
                                        "已原生直连电脑 Antigravity · 可直接下达复杂任务",
                                        fontSize = 12.sp,
                                        color = PilotColors.BrandAntigravity,
                                        fontWeight = FontWeight.Medium,
                                    )
                                }
                            }
                        }
                    }
                }
            }
        }

        // Honest, clear helper hint for Freefall slow local 4B model
        if (ag.id == "freefall") {
            Surface(
                color = PilotColors.Amber.copy(alpha = 0.10f),
                shape = RoundedCornerShape(12.dp),
                border = BorderStroke(1.dp, PilotColors.Amber.copy(alpha = 0.35f)),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Row(
                    modifier = Modifier.padding(horizontal = 11.dp, vertical = 8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Icon(Icons.Rounded.Info, contentDescription = null, tint = PilotColors.Amber, modifier = Modifier.size(18.dp))
                    Text(
                        "本地 4B 小模型看图思考较慢；日常干活建议切到 GPT 或 Antigravity（速度更快），或点上方「云端代理」。",
                        fontSize = 11.sp,
                        lineHeight = 16.sp,
                        modifier = Modifier.weight(1f),
                    )
                    TextButton(
                        onClick = onPickFaster,
                        contentPadding = PaddingValues(horizontal = 6.dp, vertical = 0.dp),
                    ) {
                        Text("去切换", fontSize = 11.sp, fontWeight = FontWeight.Bold)
                    }
                }
            }
        } else if (ag.transport == "window_relay") {
            Text(
                "安全保护：发消息前会核实电脑最前面是不是「${ag.shortName}」，如果当前在微信或其他窗口会自动拦截，绝不误发。",
                fontSize = 11.sp,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                lineHeight = 16.sp,
            )
        }
    }
}

@Composable
private fun IconOptionPill(
    icon: ImageVector,
    label: String,
    active: Boolean,
    accent: Color? = null,
    onClick: () -> Unit,
) {
    val bg = when {
        accent != null -> accent
        active -> MaterialTheme.colorScheme.primary
        else -> MaterialTheme.colorScheme.surface
    }
    val fg = when {
        accent != null -> Color(0xFF0A1F14)
        active -> MaterialTheme.colorScheme.onPrimary
        else -> MaterialTheme.colorScheme.onSurface
    }
    Surface(
        onClick = onClick,
        shape = RoundedCornerShape(11.dp),
        color = bg,
        border = if (active || accent != null) null else BorderStroke(1.dp, MaterialTheme.colorScheme.outline),
    ) {
        Row(
            modifier = Modifier.padding(horizontal = 10.dp, vertical = 7.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(5.dp),
        ) {
            Icon(icon, contentDescription = null, tint = fg, modifier = Modifier.size(15.dp))
            Text(label, fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = fg)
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
        "freefall" -> "需要你确认 · 电脑即将点击操作"
        "command" -> "安全提醒 · 高风险电脑操作"
        "mode" -> "确认开启「会动鼠标打字」"
        "codex_sandbox" -> "确认开启 GPT 完全控制电脑"
        else -> "需要你确认"
    }

    Surface(
        color = PilotColors.LiveCard,
        shape = RoundedCornerShape(20.dp),
        border = BorderStroke(1.5.dp, PilotColors.Amber.copy(alpha = 0.7f)),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(9.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    Icon(Icons.Rounded.Warning, contentDescription = null, tint = PilotColors.Amber, modifier = Modifier.size(18.dp))
                    Text(title, color = PilotColors.Amber, fontWeight = FontWeight.Bold, fontSize = 13.sp)
                }
                Text("剩余 ${remain}秒", color = Color(0xFF94A3B8), fontFamily = FontFamily.Monospace, fontSize = 12.sp)
            }
            Text(item.summary, color = Color(0xFFE2E8F0), fontSize = 14.sp, lineHeight = 20.sp)
            if (pinRequired) {
                OutlinedTextField(
                    value = pin,
                    onValueChange = { pin = it },
                    placeholder = { Text("输入安全密码（点拒绝不需要输）", color = Color(0xFF94A3B8), fontSize = 13.sp) },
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
                    modifier = Modifier.weight(1f).height(44.dp),
                    shape = RoundedCornerShape(12.dp),
                    colors = ButtonDefaults.buttonColors(containerColor = PilotColors.Emerald, contentColor = Color(0xFF052E1C)),
                ) {
                    Icon(Icons.Rounded.Check, contentDescription = null, modifier = Modifier.size(18.dp))
                    Spacer(Modifier.width(4.dp))
                    Text("同意执行", fontWeight = FontWeight.Bold)
                }
                OutlinedButton(
                    onClick = { onResolve(false, null) },
                    modifier = Modifier.weight(1f).height(44.dp),
                    shape = RoundedCornerShape(12.dp),
                    border = BorderStroke(1.dp, PilotColors.Danger.copy(alpha = 0.7f)),
                    colors = ButtonDefaults.outlinedButtonColors(contentColor = Color(0xFFFCA5A5)),
                ) {
                    Icon(Icons.Rounded.Close, contentDescription = null, modifier = Modifier.size(18.dp))
                    Spacer(Modifier.width(4.dp))
                    Text("拒绝", fontWeight = FontWeight.Bold)
                }
            }
        }
    }
}

@Composable
private fun LiveTaskCard(task: TaskItem, onAnswer: (String) -> Unit) {
    var answerText by remember(task.localId) { mutableStateOf("") }
    val vis = agentVisual(task.agent)
    val isNeeds = task.outcome == "needs_input"
    val isStale = task.state == "stale_unknown"
    val borderColor = when {
        isNeeds -> PilotColors.Amber
        isStale -> PilotColors.Danger
        else -> PilotColors.EmeraldGlow
    }
    val badgeText = when {
        isNeeds -> "${vis.fallbackName} · 等你回答问题"
        isStale -> "${vis.fallbackName} · 状态待确认（请看画面）"
        else -> "${vis.fallbackName} · 正在干活…"
    }

    Surface(
        color = PilotColors.LiveCard,
        shape = RoundedCornerShape(20.dp),
        border = BorderStroke(1.2.dp, borderColor.copy(alpha = 0.65f)),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(7.dp)) {
                    Icon(vis.icon, contentDescription = null, tint = borderColor, modifier = Modifier.size(17.dp))
                    Text(badgeText, color = borderColor, fontWeight = FontWeight.Bold, fontSize = 13.sp)
                }
                if (!isNeeds && !isStale) {
                    CircularProgressIndicator(
                        modifier = Modifier.size(15.dp),
                        strokeWidth = 2.dp,
                        color = PilotColors.EmeraldGlow,
                    )
                }
            }
            Text(
                if (isNeeds) (task.question ?: task.text) else task.text,
                color = Color(0xFFE2E8F0),
                fontSize = 14.sp,
                lineHeight = 20.sp,
            )
            if (isNeeds) {
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                    OutlinedTextField(
                        value = answerText,
                        onValueChange = { answerText = it },
                        placeholder = { Text("输入回复让 AI 继续…", color = Color(0xFF94A3B8), fontSize = 13.sp) },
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
                        shape = RoundedCornerShape(12.dp),
                        colors = ButtonDefaults.buttonColors(containerColor = PilotColors.Azure),
                    ) { Text("回复") }
                }
            }
        }
    }
}

@Composable
private fun ScreenViewportCard(vm: PilotViewModel, state: PilotUiState) {
    Surface(
        color = MaterialTheme.colorScheme.surface,
        shape = RoundedCornerShape(20.dp),
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column {
            val bmp = state.screenBitmap
            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .height(if (state.zoomed) 320.dp else 210.dp)
                    .background(Color(0xFF0A0D14))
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
                    Column(horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        Icon(
                            Icons.Rounded.DesktopWindows,
                            contentDescription = null,
                            tint = Color(0xFF64748B),
                            modifier = Modifier.size(30.dp),
                        )
                        Text("正在获取电脑画面…", color = Color(0xFF94A3B8), fontSize = 13.sp)
                    }
                }

                // Clean plain-Chinese status badge (zero cryptic #1000 jargon!)
                Surface(
                    color = Color.Black.copy(alpha = 0.68f),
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
                                .size(7.dp)
                                .clip(CircleShape)
                                .background(if (state.streaming) PilotColors.EmeraldGlow else Color(0xFF94A3B8)),
                        )
                        Text(
                            buildString {
                                append(if (state.streaming) "电脑实时画面" else "画面已暂停")
                                if (state.touchControlEnabled) append(" · 轻点控鼠标")
                            },
                            color = Color.White,
                            fontSize = 11.sp,
                            fontWeight = FontWeight.Medium,
                        )
                    }
                }
            }

            // Friendly touch helper banner when touch control is ON
            if (state.touchControlEnabled) {
                Surface(
                    color = PilotColors.Emerald.copy(alpha = 0.10f),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text(
                        "已开启点屏控鼠标：点一下画面 = 鼠标左键 · 长按画面 = 鼠标右键",
                        modifier = Modifier.padding(horizontal = 12.dp, vertical = 6.dp),
                        fontSize = 11.sp,
                        color = PilotColors.Emerald,
                        fontWeight = FontWeight.Medium,
                    )
                }
            }

            // Screen toolbar with clear icons
            LazyRow(
                modifier = Modifier.fillMaxWidth().padding(horizontal = 10.dp, vertical = 9.dp),
                horizontalArrangement = Arrangement.spacedBy(7.dp),
            ) {
                item {
                    IconOptionPill(
                        icon = if (state.streaming) Icons.Rounded.Pause else Icons.Rounded.PlayArrow,
                        label = if (state.streaming) "实时画面" else "继续播放",
                        active = state.streaming,
                        onClick = vm::toggleStreaming,
                    )
                }
                item {
                    IconOptionPill(
                        icon = Icons.Rounded.TouchApp,
                        label = if (state.touchControlEnabled) "控鼠标 · 开" else "点屏控鼠标",
                        active = state.touchControlEnabled,
                        accent = if (state.touchControlEnabled) PilotColors.EmeraldGlow else null,
                        onClick = vm::toggleTouchControl,
                    )
                }
                item {
                    IconOptionPill(
                        icon = Icons.Rounded.Refresh,
                        label = "刷新",
                        active = false,
                        onClick = vm::refreshSnapshot,
                    )
                }
                item {
                    IconOptionPill(
                        icon = if (state.zoomed) Icons.Rounded.ZoomOut else Icons.Rounded.ZoomIn,
                        label = if (state.zoomed) "缩小" else "放大",
                        active = state.zoomed,
                        onClick = vm::toggleZoom,
                    )
                }
            }

            // Friendly quick keyboard bar when touch control is ON
            if (state.touchControlEnabled) {
                HorizontalDivider(color = MaterialTheme.colorScheme.outline)
                LazyRow(
                    modifier = Modifier.fillMaxWidth().padding(horizontal = 10.dp, vertical = 8.dp),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    val keys = listOf(
                        Triple("回车", Icons.Rounded.KeyboardReturn, listOf("return")),
                        Triple("返回 Esc", Icons.Rounded.Close, listOf("escape")),
                        Triple("切窗口", Icons.Rounded.SwapHoriz, listOf("alt", "tab")),
                        Triple("复制", Icons.Rounded.ContentCopy, listOf("ctrl", "c")),
                        Triple("粘贴", Icons.Rounded.ContentCopy, listOf("ctrl", "v")),
                        Triple("删除", Icons.Rounded.Backspace, listOf("backspace")),
                        Triple("开始菜单", Icons.Rounded.Apps, listOf("win")),
                    )
                    items(keys) { (label, icon, combo) ->
                        IconOptionPill(icon = icon, label = label, active = false, onClick = { vm.sendQuickKeys(combo) })
                    }
                    item {
                        IconOptionPill(icon = Icons.Rounded.ArrowUpward, label = "上滑", active = false, onClick = { vm.sendScroll(3) })
                    }
                    item {
                        IconOptionPill(icon = Icons.Rounded.ArrowDownward, label = "下滑", active = false, onClick = { vm.sendScroll(-3) })
                    }
                }
            }
        }
    }
}

@Composable
private fun ModeTabsRow(selectedTab: Int, onSelect: (Int) -> Unit) {
    Surface(
        color = MaterialTheme.colorScheme.surface,
        shape = RoundedCornerShape(14.dp),
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Row(modifier = Modifier.padding(4.dp), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
            listOf(
                Triple(0, "AI 助手干活", Icons.Rounded.SmartToy),
                Triple(1, "遥控电脑按钮", Icons.Rounded.Tune),
            ).forEach { (idx, label, icon) ->
                val active = selectedTab == idx
                Surface(
                    onClick = { onSelect(idx) },
                    shape = RoundedCornerShape(10.dp),
                    color = if (active) MaterialTheme.colorScheme.primary else Color.Transparent,
                    modifier = Modifier.weight(1f),
                ) {
                    Row(
                        modifier = Modifier.padding(vertical = 9.dp),
                        horizontalArrangement = Arrangement.Center,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        val fg = if (active) MaterialTheme.colorScheme.onPrimary else MaterialTheme.colorScheme.onSurfaceVariant
                        Icon(icon, contentDescription = null, tint = fg, modifier = Modifier.size(16.dp))
                        Spacer(Modifier.width(6.dp))
                        Text(label, fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = fg)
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
        QuickRemoteItem("音量加", "音量 +", Icons.Rounded.VolumeUp),
        QuickRemoteItem("音量减", "音量 -", Icons.Rounded.VolumeDown),
        QuickRemoteItem("静音", "静音", Icons.Rounded.VolumeOff),
        QuickRemoteItem("播放暂停", "播放/暂停", Icons.Rounded.PlayCircle),
    )
    val row2 = listOf(
        QuickRemoteItem("下一首", "下一首", Icons.Rounded.SkipNext),
        QuickRemoteItem("截屏", "电脑截屏", Icons.Rounded.CameraAlt),
        QuickRemoteItem("锁屏", "锁屏", Icons.Rounded.Lock, danger = true),
        QuickRemoteItem("关机", "关机", Icons.Rounded.PowerSettingsNew, danger = true),
    )
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        listOf(row1, row2).forEach { row ->
            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                row.forEach { item ->
                    Surface(
                        onClick = { onCommand(item.cmd) },
                        shape = RoundedCornerShape(14.dp),
                        color = if (item.danger) PilotColors.Danger.copy(alpha = 0.06f) else MaterialTheme.colorScheme.surface,
                        border = BorderStroke(
                            1.dp,
                            if (item.danger) PilotColors.Danger.copy(alpha = 0.45f) else MaterialTheme.colorScheme.outline,
                        ),
                        modifier = Modifier.weight(1f),
                    ) {
                        Column(
                            modifier = Modifier.padding(vertical = 11.dp, horizontal = 4.dp),
                            horizontalAlignment = Alignment.CenterHorizontally,
                            verticalArrangement = Arrangement.spacedBy(4.dp),
                        ) {
                            Icon(
                                item.icon,
                                contentDescription = null,
                                tint = if (item.danger) PilotColors.Danger else MaterialTheme.colorScheme.onSurface,
                                modifier = Modifier.size(21.dp),
                            )
                            Text(
                                item.label,
                                fontSize = 11.sp,
                                fontWeight = FontWeight.SemiBold,
                                color = if (item.danger) PilotColors.Danger else MaterialTheme.colorScheme.onSurface,
                                maxLines = 1,
                            )
                            if (item.danger) {
                                Text("需确认", fontSize = 9.sp, color = PilotColors.Danger.copy(alpha = 0.8f))
                            }
                        }
                    }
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
        "needs_input" -> "需你回答"
        "stopped" -> "已停止"
        "active" -> "处理中"
        "queued" -> "排队中"
        "stale_unknown" -> "待确认"
        "failed", "error" -> if (task.reply?.contains("防误发已拦截") == true) "已拦截防误发" else "未完成"
        else -> badgeKey
    }
    val canFollowUp = task.source == "pilot" && !task.sessionId.isNullOrBlank() &&
        task.agent == "codex" && task.state == "done"

    Surface(
        color = MaterialTheme.colorScheme.surface,
        shape = RoundedCornerShape(16.dp),
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(modifier = Modifier.padding(13.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(7.dp)) {
                    Box(
                        modifier = Modifier
                            .size(24.dp)
                            .clip(CircleShape)
                            .background(vis.color.copy(alpha = 0.14f)),
                        contentAlignment = Alignment.Center,
                    ) {
                        Icon(vis.icon, contentDescription = null, tint = vis.color, modifier = Modifier.size(14.dp))
                    }
                    Text(
                        vis.fallbackName + " · " + friendlyModeLabel(task.mode),
                        fontSize = 12.sp,
                        fontWeight = FontWeight.SemiBold,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                Surface(
                    color = badgeColor.copy(alpha = 0.14f),
                    shape = RoundedCornerShape(999.dp),
                ) {
                    Text(
                        badgeLabel,
                        fontSize = 11.sp,
                        fontWeight = FontWeight.Bold,
                        color = badgeColor,
                        modifier = Modifier.padding(horizontal = 8.dp, vertical = 2.dp),
                    )
                }
            }

            Text(task.text, fontSize = 14.sp, fontWeight = FontWeight.Medium, lineHeight = 20.sp)

            if (!task.reply.isNullOrBlank()) {
                Surface(
                    color = MaterialTheme.colorScheme.background,
                    shape = RoundedCornerShape(12.dp),
                    border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text(task.reply, modifier = Modifier.padding(10.dp), fontSize = 13.sp, lineHeight = 19.sp)
                }
            }

            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                if (task.notes.isNotEmpty()) {
                    TextButton(
                        onClick = { showNotes = !showNotes },
                        contentPadding = PaddingValues(horizontal = 4.dp, vertical = 0.dp),
                        modifier = Modifier.height(28.dp),
                    ) {
                        Icon(
                            if (showNotes) Icons.Rounded.ExpandLess else Icons.Rounded.ExpandMore,
                            contentDescription = null,
                            modifier = Modifier.size(15.dp),
                        )
                        Text(if (showNotes) "收起明细" else "查看执行明细", fontSize = 11.sp)
                    }
                } else {
                    Spacer(Modifier.width(1.dp))
                }
                if (canFollowUp) {
                    TextButton(
                        onClick = onFollowUp,
                        contentPadding = PaddingValues(horizontal = 10.dp, vertical = 0.dp),
                        modifier = Modifier.height(30.dp),
                    ) {
                        Icon(Icons.Rounded.Reply, contentDescription = null, modifier = Modifier.size(15.dp))
                        Spacer(Modifier.width(4.dp))
                        Text("继续追问", fontSize = 12.sp, fontWeight = FontWeight.Bold)
                    }
                }
            }

            if (showNotes && task.notes.isNotEmpty()) {
                Text(
                    task.notes.takeLast(4).joinToString("\n"),
                    fontSize = 11.sp,
                    fontFamily = FontFamily.Monospace,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
    }
}

@Composable
private fun BottomVoiceComposer(
    state: PilotUiState,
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

    Surface(
        color = MaterialTheme.colorScheme.background,
        tonalElevation = 4.dp,
        shadowElevation = 12.dp,
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 12.dp, vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            // 1. Helpful top micro-bar: shows who receives the message + 1-tap voice mode switch
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(5.dp)) {
                    Icon(
                        if (state.selectedTab == 1) Icons.Rounded.Tune else vis.icon,
                        contentDescription = null,
                        tint = if (state.selectedTab == 1) MaterialTheme.colorScheme.onSurfaceVariant else vis.color,
                        modifier = Modifier.size(14.dp),
                    )
                    Text(
                        when {
                            state.selectedTab == 1 -> "发送系统遥控命令"
                            state.replyTargetId != null -> "正在追问上一轮对话"
                            else -> "发给：$targetLabel"
                        },
                        fontSize = 11.sp,
                        fontWeight = FontWeight.SemiBold,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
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
                        modifier = Modifier.padding(horizontal = 9.dp, vertical = 4.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(4.dp),
                    ) {
                        Icon(
                            if (state.voiceAutoSend) Icons.Rounded.FlashOn else Icons.Rounded.Edit,
                            contentDescription = null,
                            tint = if (state.voiceAutoSend) PilotColors.Emerald else MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.size(12.dp),
                        )
                        Text(
                            if (state.voiceAutoSend) "语音：松手直接发" else "语音：先核对文字",
                            fontSize = 11.sp,
                            fontWeight = FontWeight.SemiBold,
                            color = if (state.voiceAutoSend) PilotColors.Emerald else MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
            }

            // 2. Text input row with clean round icon send button
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedTextField(
                    value = state.inputText,
                    onValueChange = onInputChange,
                    placeholder = {
                        val hint = when {
                            state.selectedTab == 1 -> "输入遥控命令（如：音量加、截屏）…"
                            state.replyTargetId != null -> "输入想继续追问的话…"
                            else -> "打字告诉 $targetLabel 要做什么…"
                        }
                        Text(hint, fontSize = 13.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    },
                    singleLine = true,
                    shape = RoundedCornerShape(999.dp),
                    modifier = Modifier.weight(1f),
                    trailingIcon = if (state.replyTargetId != null) {
                        {
                            IconButton(onClick = onCancelReply) {
                                Icon(Icons.Rounded.Close, contentDescription = "取消追问", modifier = Modifier.size(18.dp))
                            }
                        }
                    } else null,
                )
                FilledIconButton(
                    onClick = onSend,
                    enabled = state.inputText.isNotBlank(),
                    modifier = Modifier.size(48.dp),
                    colors = IconButtonDefaults.filledIconButtonColors(
                        containerColor = PilotColors.Pill,
                        contentColor = Color.White,
                    ),
                ) {
                    Icon(Icons.Rounded.ArrowUpward, contentDescription = "发送", modifier = Modifier.size(22.dp))
                }
            }

            // 3. Signature Tactile Ink-Black Capsule: Hold to Talk with Live Animated Waveform
            val pillBg = when {
                state.isRecording -> PilotColors.Danger
                state.isTranscribing -> PilotColors.Azure
                else -> PilotColors.Pill
            }
            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .height(52.dp)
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
                            Text(
                                "正在听你说话… 松手完成",
                                color = Color.White,
                                fontWeight = FontWeight.Bold,
                                fontSize = 15.sp,
                            )
                        }
                        state.isTranscribing -> {
                            CircularProgressIndicator(
                                modifier = Modifier.size(18.dp),
                                strokeWidth = 2.2.dp,
                                color = Color.White,
                            )
                            Text(
                                "正在把语音转成文字…",
                                color = Color.White,
                                fontWeight = FontWeight.Bold,
                                fontSize = 14.sp,
                            )
                        }
                        else -> {
                            Icon(Icons.Rounded.Mic, contentDescription = null, tint = Color.White, modifier = Modifier.size(21.dp))
                            Text(
                                if (state.voiceAutoSend) "按住说话 · 松手直接发给 $targetLabel"
                                else "按住说话 · 说完先转文字核对",
                                color = Color.White,
                                fontWeight = FontWeight.Bold,
                                fontSize = 14.sp,
                            )
                        }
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
        modifier = Modifier.height(24.dp),
    ) {
        weights.forEach { w ->
            val target = (6f + (amplitude.coerceIn(0.08f, 1f) * 18f * w)).dp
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
private fun SettingsDialog(
    state: PilotUiState,
    onDismiss: () -> Unit,
    onToggleVoiceAutoSend: () -> Unit,
    onShowGuideAgain: () -> Unit,
    onSaveUrls: (String, String) -> Unit,
    onOpenBatterySettings: () -> Unit,
    onUnpair: () -> Unit,
) {
    var lan by remember(state.lanUrl) { mutableStateOf(state.lanUrl) }
    var remote by remember(state.remoteUrl) { mutableStateOf(state.remoteUrl) }

    AlertDialog(
        onDismissRequest = onDismiss,
        title = {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Icon(Icons.Rounded.Settings, contentDescription = null, modifier = Modifier.size(20.dp))
                Text("设置 · 掌舵 v0.3.0", fontSize = 17.sp, fontWeight = FontWeight.Bold)
            }
        },
        text = {
            Column(
                modifier = Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                Text("当前电脑地址：${state.baseUrl}", fontSize = 12.sp, fontFamily = FontFamily.Monospace)
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(5.dp)) {
                    Icon(Icons.Rounded.VerifiedUser, contentDescription = null, tint = PilotColors.Emerald, modifier = Modifier.size(15.dp))
                    Text("设备密钥已硬件加密保护", fontSize = 11.sp, color = PilotColors.Emerald)
                }

                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Column(modifier = Modifier.weight(1f)) {
                        Text("说完松手直接发送", fontSize = 14.sp, fontWeight = FontWeight.Medium)
                        Text("关闭时先转文字到输入框核对，更防误操作", fontSize = 11.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                    Switch(checked = state.voiceAutoSend, onCheckedChange = { onToggleVoiceAutoSend() })
                }

                OutlinedButton(onClick = onShowGuideAgain, modifier = Modifier.fillMaxWidth()) {
                    Icon(Icons.Rounded.HelpOutline, contentDescription = null, modifier = Modifier.size(16.dp))
                    Spacer(Modifier.width(6.dp))
                    Text("重新显示 3 步新手引导")
                }

                HorizontalDivider()
                Text("备用网络地址（在家/出门自动切换）", fontSize = 12.sp, fontWeight = FontWeight.SemiBold)
                OutlinedTextField(
                    value = lan,
                    onValueChange = { lan = it },
                    label = { Text("家里 Wi-Fi 地址（优先）") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                OutlinedTextField(
                    value = remote,
                    onValueChange = { remote = it },
                    label = { Text("出门远程地址（选填）") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                Button(
                    onClick = { onSaveUrls(lan, remote) },
                    modifier = Modifier.fillMaxWidth(),
                    shape = RoundedCornerShape(10.dp),
                ) { Text("保存备用地址") }

                OutlinedButton(onClick = onOpenBatterySettings, modifier = Modifier.fillMaxWidth()) {
                    Text("允许后台运行（一加 / ColorOS 防断连）")
                }
                OutlinedButton(
                    onClick = onUnpair,
                    modifier = Modifier.fillMaxWidth(),
                    colors = ButtonDefaults.outlinedButtonColors(contentColor = PilotColors.Danger),
                ) {
                    Text("断开电脑并重新扫码")
                }
            }
        },
        confirmButton = {
            TextButton(onClick = onDismiss) { Text("完成", fontWeight = FontWeight.Bold) }
        },
    )
}
