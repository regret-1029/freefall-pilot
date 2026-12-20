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
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.PasswordVisualTransformation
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
                    shape = RoundedCornerShape(14.dp),
                    shadowElevation = 8.dp,
                ) {
                    Text(
                        text = state.toastMessage.orEmpty(),
                        modifier = Modifier.padding(horizontal = 16.dp, vertical = 10.dp),
                        fontSize = 13.sp,
                        fontWeight = FontWeight.Medium,
                    )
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
            .padding(22.dp),
        verticalArrangement = Arrangement.Center,
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Surface(
            color = PilotColors.Pill,
            shape = CircleShape,
            modifier = Modifier.size(64.dp),
        ) {
            Box(contentAlignment = Alignment.Center) {
                Icon(Icons.Rounded.Explore, contentDescription = null, tint = PilotColors.EmeraldGlow, modifier = Modifier.size(34.dp))
            }
        }
        Spacer(Modifier.height(14.dp))
        Text("掌舵 · Freefall Pilot", fontSize = 24.sp, fontWeight = FontWeight.Bold)
        Spacer(Modifier.height(6.dp))
        Text(
            "扫描电脑 http://127.0.0.1:8790/pair 上的二维码即可完成配对（支持局域网原生麦克风语音 + 锁屏实况卡片）",
            fontSize = 13.sp,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Spacer(Modifier.height(22.dp))

        Button(
            onClick = {
                val opts = ScanOptions().apply {
                    setDesiredBarcodeFormats(ScanOptions.QR_CODE)
                    setPrompt("对准电脑 /pair 页面的配对二维码")
                    setBeepEnabled(true)
                    setOrientationLocked(true)
                }
                qrLauncher.launch(opts)
            },
            modifier = Modifier.fillMaxWidth().height(52.dp),
            shape = RoundedCornerShape(999.dp),
            colors = ButtonDefaults.buttonColors(containerColor = PilotColors.Pill, contentColor = Color.White),
        ) {
            Icon(Icons.Rounded.QrCodeScanner, contentDescription = null)
            Spacer(Modifier.width(8.dp))
            Text("扫描电脑配对二维码", fontWeight = FontWeight.Bold, fontSize = 15.sp)
        }

        Spacer(Modifier.height(20.dp))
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
                    label = { Text("电脑地址（如 http://192.168.x.x:8790 或 https://...）") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                OutlinedTextField(
                    value = manualCode,
                    onValueChange = { manualCode = it },
                    label = { Text("一次性配对码") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                if (!state.pairingError.isNullOrBlank()) {
                    Text(state.pairingError, color = PilotColors.Danger, fontSize = 12.sp)
                }
                Button(
                    onClick = { vm.pairManual(manualUrl, manualCode) },
                    enabled = !state.pairingBusy,
                    modifier = Modifier.fillMaxWidth(),
                    shape = RoundedCornerShape(12.dp),
                ) {
                    Text(if (state.pairingBusy) "正在配对…" else "连接电脑")
                }
            }
        }
    }
}

@Composable
private fun CockpitScreen(vm: PilotViewModel, state: PilotUiState) {
    val context = LocalContext.current
    val haptic = LocalHapticFeedback.current
    var showSettings by remember { mutableStateOf(false) }

    val micPermLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) { granted ->
        if (granted) vm.showToast("已获得麦克风权限，按住下方黑胶囊开始说话")
        else vm.showToast("未授予麦克风权限，无法使用语音")
    }

    Scaffold(
        containerColor = MaterialTheme.colorScheme.background,
        bottomBar = {
            BottomVoiceComposer(
                state = state,
                onInputChange = vm::updateInput,
                onSend = { vm.submitInput() },
                onCancelReply = { vm.setReplyTarget(null) },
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
            // 1. Top bar
            item {
                TopHeaderBar(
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

            // 2. Cold-boot one-tap AI wake bar
            val wakeApps = state.status?.wakeApps.orEmpty()
            if (wakeApps.isNotEmpty()) {
                item {
                    WakeBarRow(wakeApps = wakeApps, onWake = vm::wakeApp)
                }
            }

            // 3. Dual selector row: Brain dropdown + Device pill
            item {
                DualSelectorRow(
                    state = state,
                    onSelectAgent = vm::selectAgent,
                )
            }

            // 4. Context options for selected agent
            item {
                AgentOptionsRow(vm = vm, state = state)
            }

            // 5. Pending confirmations (Dark glowing amber cards)
            val confirms = state.status?.pendingConfirms.orEmpty()
            items(confirms, key = { "cfm_${it.confirmId}" }) { c ->
                ConfirmGlowCard(
                    item = c,
                    nowSec = state.nowSec,
                    pinRequired = state.status?.pinConfigured == true,
                    onResolve = { approved, pin -> vm.resolveConfirm(c.confirmId, approved, pin) },
                )
            }

            // 6. Active / Needs-Input / Stale live cards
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

            // 7. Live screen viewport + optional direct touch & quick keys
            item {
                ScreenViewportCard(vm = vm, state = state)
            }

            // 8. Tabs: AI Takeover vs System Commands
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

            // 9. Task Ledger header & list
            item {
                Row(
                    modifier = Modifier.fillMaxWidth().padding(top = 4.dp),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(
                        "任务与对话记录",
                        fontSize = 13.sp,
                        fontWeight = FontWeight.Bold,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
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
                        shape = RoundedCornerShape(14.dp),
                        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline),
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Text(
                            "暂无任务。按住底部「按住说话」或输入指令即可操控电脑。",
                            modifier = Modifier.padding(14.dp),
                            fontSize = 13.sp,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
            } else {
                items(state.tasks, key = { "task_${it.localId}" }) { t ->
                    TaskHistoryCard(task = t, onFollowUp = { vm.setReplyTarget(t.localId) })
                }
            }
        }
    }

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
private fun TopHeaderBar(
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
        Row(verticalAlignment = Alignment.Bottom, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            Text("掌舵", fontSize = 21.sp, fontWeight = FontWeight.Bold)
            Text("Pilot", fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.padding(bottom = 2.dp))
        }
        Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
            SmallIconChip(if (darkTheme) Icons.Rounded.LightMode else Icons.Rounded.DarkMode, onToggleTheme)
            SmallIconChip(Icons.Rounded.Refresh, onRefresh)
            SmallIconChip(Icons.Rounded.Settings, onOpenSettings)
            Button(
                onClick = onEstop,
                shape = RoundedCornerShape(999.dp),
                contentPadding = PaddingValues(horizontal = 14.dp, vertical = 0.dp),
                modifier = Modifier.height(36.dp),
                colors = ButtonDefaults.buttonColors(containerColor = PilotColors.Danger, contentColor = Color.White),
            ) {
                Text("急停", fontWeight = FontWeight.Bold, fontSize = 13.sp)
            }
        }
    }
}

@Composable
private fun SmallIconChip(icon: androidx.compose.ui.graphics.vector.ImageVector, onClick: () -> Unit) {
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
private fun WakeBarRow(wakeApps: List<WakeApp>, onWake: (String) -> Unit) {
    LazyRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        items(wakeApps, key = { it.appId }) { app ->
            Surface(
                onClick = { onWake(app.appId) },
                shape = RoundedCornerShape(999.dp),
                color = MaterialTheme.colorScheme.surface,
                border = BorderStroke(
                    1.dp,
                    if (app.running) PilotColors.Emerald.copy(alpha = 0.55f) else MaterialTheme.colorScheme.outline,
                ),
            ) {
                Row(
                    modifier = Modifier.padding(horizontal = 11.dp, vertical = 6.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(5.dp),
                ) {
                    Box(
                        modifier = Modifier
                            .size(7.dp)
                            .clip(CircleShape)
                            .background(if (app.running) PilotColors.Emerald else MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.4f)),
                    )
                    Text(app.shortLabel, fontSize = 12.sp, fontWeight = FontWeight.SemiBold)
                }
            }
        }
    }
}

@Composable
private fun DualSelectorRow(state: PilotUiState, onSelectAgent: (String) -> Unit) {
    var expanded by remember { mutableStateOf(false) }
    val agents = state.status?.agents.orEmpty()
    val current: AgentInfo? = agents.find { it.id == state.selectedAgent }
    val connected = state.status?.brain?.connected == true

    Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        Box(modifier = Modifier.weight(1f)) {
            Surface(
                onClick = { expanded = true },
                shape = RoundedCornerShape(14.dp),
                color = MaterialTheme.colorScheme.surface,
                border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Row(
                    modifier = Modifier.padding(horizontal = 11.dp, vertical = 10.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    Box(
                        modifier = Modifier.size(8.dp).clip(CircleShape)
                            .background(if (current?.available == true) PilotColors.Emerald else PilotColors.Amber),
                    )
                    Text(
                        current?.shortName ?: state.selectedAgent,
                        fontSize = 13.sp,
                        fontWeight = FontWeight.SemiBold,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f),
                    )
                    Icon(Icons.Rounded.KeyboardArrowDown, contentDescription = null, modifier = Modifier.size(16.dp))
                }
            }
            DropdownMenu(expanded = expanded, onDismissRequest = { expanded = false }) {
                agents.forEach { ag ->
                    DropdownMenuItem(
                        text = {
                            Column {
                                Text(ag.name, fontWeight = FontWeight.SemiBold, fontSize = 13.sp)
                                Text(
                                    "${ag.transport} · ${if (ag.available) "可用" else "未就绪"}",
                                    fontSize = 11.sp,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            }
                        },
                        onClick = {
                            expanded = false
                            onSelectAgent(ag.id)
                        },
                    )
                }
            }
        }

        Surface(
            shape = RoundedCornerShape(14.dp),
            color = MaterialTheme.colorScheme.surface,
            border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline),
            modifier = Modifier.weight(0.85f),
        ) {
            Row(
                modifier = Modifier.padding(horizontal = 11.dp, vertical = 10.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Box(
                    modifier = Modifier.size(8.dp).clip(CircleShape)
                        .background(if (connected) PilotColors.Emerald else PilotColors.Danger),
                )
                Text(
                    state.deviceName + if (state.status?.highRiskBlocked == true) " · 公网" else "",
                    fontSize = 13.sp,
                    fontWeight = FontWeight.SemiBold,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
        }
    }
}

@Composable
private fun AgentOptionsRow(vm: PilotViewModel, state: PilotUiState) {
    if (state.selectedTab != 0) return
    val ag = state.status?.agents?.find { it.id == state.selectedAgent } ?: return
    val brainMode = state.status?.brain?.mode ?: "dry-run"

    LazyRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
        when (ag.id) {
            "codex" -> {
                item {
                    OptionPill(
                        label = if (state.attachScreenshot) "✓ 附带屏幕截图" else "不附带截图",
                        active = state.attachScreenshot,
                        onClick = vm::toggleAttachScreenshot,
                    )
                }
                item {
                    val full = ag.sandbox == "danger-full-access"
                    OptionPill(
                        label = if (full) "⚠ 全权限操控" else "安全沙箱",
                        active = full,
                        accent = if (full) PilotColors.Amber else null,
                        onClick = { vm.switchCodexSandbox(if (full) "workspace-write" else "danger-full-access") },
                    )
                }
            }
            "freefall" -> {
                listOf("dry-run" to "Dry-Run 预览", "guide" to "Guide 引导", "drive" to "Drive 实操").forEach { (m, lbl) ->
                    item {
                        OptionPill(
                            label = lbl,
                            active = brainMode == m,
                            accent = if (m == "drive" && brainMode == m) PilotColors.Amber else null,
                            onClick = { vm.switchFreefallMode(m) },
                        )
                    }
                }
            }
            else -> {
                item {
                    Text(
                        "原生通道：${ag.transport}",
                        fontSize = 12.sp,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
        }
    }
}

@Composable
private fun OptionPill(label: String, active: Boolean, accent: Color? = null, onClick: () -> Unit) {
    val bg = when {
        accent != null -> accent
        active -> MaterialTheme.colorScheme.primary
        else -> MaterialTheme.colorScheme.surface
    }
    val fg = when {
        accent != null -> Color(0xFF111111)
        active -> MaterialTheme.colorScheme.onPrimary
        else -> MaterialTheme.colorScheme.onSurface
    }
    Surface(
        onClick = onClick,
        shape = RoundedCornerShape(10.dp),
        color = bg,
        border = if (active) null else BorderStroke(1.dp, MaterialTheme.colorScheme.outline),
    ) {
        Text(label, modifier = Modifier.padding(horizontal = 10.dp, vertical = 6.dp), fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = fg)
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
        "freefall" -> "Freefall · 需要你审批操作"
        "command" -> "系统命令 · 高风险二次确认"
        "mode" -> "开启 Drive 实操模式"
        "codex_sandbox" -> "开启 GPT/Codex 全权限"
        else -> "需要你确认"
    }

    Surface(
        color = PilotColors.LiveCard,
        shape = RoundedCornerShape(20.dp),
        border = BorderStroke(1.5.dp, PilotColors.Amber.copy(alpha = 0.65f)),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                Text(title, color = PilotColors.Amber, fontWeight = FontWeight.Bold, fontSize = 13.sp)
                Text("剩余 ${remain}s", color = Color(0xFF94A3B8), fontFamily = FontFamily.Monospace, fontSize = 12.sp)
            }
            Text(item.summary, color = Color(0xFFE2E8F0), fontSize = 14.sp)
            if (pinRequired) {
                OutlinedTextField(
                    value = pin,
                    onValueChange = { pin = it },
                    placeholder = { Text("输入确认 PIN（拒绝无需 PIN）", color = Color(0xFF94A3B8), fontSize = 13.sp) },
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
                    modifier = Modifier.weight(1f),
                    shape = RoundedCornerShape(12.dp),
                    colors = ButtonDefaults.buttonColors(containerColor = PilotColors.Emerald, contentColor = Color(0xFF052E1C)),
                ) { Text("批准执行", fontWeight = FontWeight.Bold) }
                OutlinedButton(
                    onClick = { onResolve(false, null) },
                    modifier = Modifier.weight(1f),
                    shape = RoundedCornerShape(12.dp),
                    border = BorderStroke(1.dp, PilotColors.Danger.copy(alpha = 0.6f)),
                    colors = ButtonDefaults.outlinedButtonColors(contentColor = Color(0xFFFCA5A5)),
                ) { Text("拒绝", fontWeight = FontWeight.Bold) }
            }
        }
    }
}

@Composable
private fun LiveTaskCard(task: TaskItem, onAnswer: (String) -> Unit) {
    var answerText by remember(task.localId) { mutableStateOf("") }
    val isNeeds = task.outcome == "needs_input"
    val isStale = task.state == "stale_unknown"
    val borderColor = when {
        isNeeds -> PilotColors.Amber
        isStale -> PilotColors.Danger
        else -> PilotColors.EmeraldGlow
    }
    val badgeText = when {
        isNeeds -> "${task.agent} · 需要你回答"
        isStale -> "状态未知 · 禁止自动重提"
        else -> "${task.agent} · 执行中 (${task.mode})"
    }

    Surface(
        color = PilotColors.LiveCard,
        shape = RoundedCornerShape(20.dp),
        border = BorderStroke(1.dp, borderColor.copy(alpha = 0.55f)),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                Text(badgeText, color = borderColor, fontWeight = FontWeight.Bold, fontSize = 13.sp)
                Text("#${task.localId}", color = Color(0xFF94A3B8), fontFamily = FontFamily.Monospace, fontSize = 12.sp)
            }
            Text(if (isNeeds) (task.question ?: task.text) else task.text, color = Color(0xFFE2E8F0), fontSize = 14.sp)
            if (isNeeds) {
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                    OutlinedTextField(
                        value = answerText,
                        onValueChange = { answerText = it },
                        placeholder = { Text("补充信息后继续…", color = Color(0xFF94A3B8), fontSize = 13.sp) },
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
                    ) { Text("回答") }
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
                        contentDescription = "PC 实时画面",
                        contentScale = if (state.zoomed) ContentScale.Crop else ContentScale.Fit,
                        modifier = Modifier.fillMaxSize(),
                    )
                } else {
                    Text("等待 PC 画面…", color = Color(0xFF94A3B8), fontSize = 13.sp)
                }

                Surface(
                    color = Color.Black.copy(alpha = 0.68f),
                    shape = RoundedCornerShape(8.dp),
                    modifier = Modifier.align(Alignment.TopStart).padding(8.dp),
                ) {
                    val seq = state.status?.brain?.frameSeq ?: 0
                    val touchNote = if (state.touchControlEnabled) " · 触控开" else ""
                    Text(
                        "${state.selectedAgent} · #$seq$touchNote",
                        color = Color.White,
                        fontSize = 11.sp,
                        modifier = Modifier.padding(horizontal = 8.dp, vertical = 4.dp),
                    )
                }
            }

            // Screen toolbar
            LazyRow(
                modifier = Modifier.fillMaxWidth().padding(horizontal = 10.dp, vertical = 8.dp),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                item {
                    OptionPill(
                        label = if (state.streaming) "实时流 · 开" else "实时流 · 关",
                        active = state.streaming,
                        onClick = vm::toggleStreaming,
                    )
                }
                item {
                    OptionPill(
                        label = if (state.touchControlEnabled) "✓ 触控点击" else "触控点击",
                        active = state.touchControlEnabled,
                        accent = if (state.touchControlEnabled) PilotColors.EmeraldGlow else null,
                        onClick = vm::toggleTouchControl,
                    )
                }
                item { OptionPill(label = "刷新单帧", active = false, onClick = vm::refreshSnapshot) }
                item { OptionPill(label = if (state.zoomed) "还原" else "放大", active = state.zoomed, onClick = vm::toggleZoom) }
            }

            // Quick keyboard strip when touch control is enabled
            if (state.touchControlEnabled) {
                HorizontalDivider(color = MaterialTheme.colorScheme.outline)
                LazyRow(
                    modifier = Modifier.fillMaxWidth().padding(horizontal = 10.dp, vertical = 7.dp),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    val keys = listOf(
                        "Esc" to listOf("escape"),
                        "Enter" to listOf("return"),
                        "Tab" to listOf("tab"),
                        "Win" to listOf("win"),
                        "Alt+Tab" to listOf("alt", "tab"),
                        "Ctrl+C" to listOf("ctrl", "c"),
                        "Ctrl+V" to listOf("ctrl", "v"),
                        "退格" to listOf("backspace"),
                    )
                    items(keys) { (label, combo) ->
                        OptionPill(label = label, active = false, onClick = { vm.sendQuickKeys(combo) })
                    }
                    item { OptionPill(label = "上滚", active = false, onClick = { vm.sendScroll(3) }) }
                    item { OptionPill(label = "下滚", active = false, onClick = { vm.sendScroll(-3) }) }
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
            listOf(0 to "智能体接管", 1 to "系统遥控命令").forEach { (idx, label) ->
                val active = selectedTab == idx
                Surface(
                    onClick = { onSelect(idx) },
                    shape = RoundedCornerShape(10.dp),
                    color = if (active) MaterialTheme.colorScheme.primary else Color.Transparent,
                    modifier = Modifier.weight(1f),
                ) {
                    Box(modifier = Modifier.padding(vertical = 8.dp), contentAlignment = Alignment.Center) {
                        Text(
                            label,
                            fontSize = 13.sp,
                            fontWeight = FontWeight.SemiBold,
                            color = if (active) MaterialTheme.colorScheme.onPrimary else MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun SystemQuickCommandsGrid(onCommand: (String) -> Unit) {
    val cmds = listOf("音量加", "音量减", "静音", "播放暂停", "下一首", "截屏", "锁屏", "关机")
    LazyRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        items(cmds) { c ->
            val warn = c == "锁屏" || c == "关机"
            Surface(
                onClick = { onCommand(c) },
                shape = RoundedCornerShape(10.dp),
                color = MaterialTheme.colorScheme.surface,
                border = BorderStroke(1.dp, if (warn) PilotColors.Danger.copy(alpha = 0.5f) else MaterialTheme.colorScheme.outline),
            ) {
                Text(
                    if (warn) "$c (确认)" else c,
                    modifier = Modifier.padding(horizontal = 11.dp, vertical = 7.dp),
                    fontSize = 12.sp,
                    fontWeight = FontWeight.SemiBold,
                    color = if (warn) PilotColors.Danger else MaterialTheme.colorScheme.onSurface,
                )
            }
        }
    }
}

@Composable
private fun TaskHistoryCard(task: TaskItem, onFollowUp: () -> Unit) {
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
        "stale_unknown" -> "状态未知"
        "failed", "error" -> "失败"
        else -> badgeKey
    }
    val canFollowUp = task.source == "pilot" && !task.sessionId.isNullOrBlank() &&
        (task.agent == "codex" || task.agent == "claude") && task.state == "done"

    Surface(
        color = MaterialTheme.colorScheme.surface,
        shape = RoundedCornerShape(14.dp),
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(modifier = Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                Text(
                    "#${task.localId} · ${task.agent} · ${task.mode}" + (task.parentLocalId?.let { " · 续自 #$it" } ?: ""),
                    fontSize = 11.sp,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                Text(badgeLabel, fontSize = 11.sp, fontWeight = FontWeight.Bold, color = badgeColor)
            }
            Text(task.text, fontSize = 14.sp, fontWeight = FontWeight.Medium)
            if (!task.reply.isNullOrBlank()) {
                Surface(
                    color = MaterialTheme.colorScheme.background,
                    shape = RoundedCornerShape(10.dp),
                    border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text(task.reply, modifier = Modifier.padding(10.dp), fontSize = 13.sp)
                }
            }
            if (task.notes.isNotEmpty()) {
                Text(
                    task.notes.takeLast(3).joinToString("\n"),
                    fontSize = 11.sp,
                    fontFamily = FontFamily.Monospace,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            if (canFollowUp) {
                Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
                    TextButton(onClick = onFollowUp, contentPadding = PaddingValues(horizontal = 10.dp, vertical = 2.dp)) {
                        Text("继续追问此对话", fontSize = 12.sp, fontWeight = FontWeight.SemiBold)
                    }
                }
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
    onStartRecord: () -> Boolean,
    onStopRecord: () -> Unit,
    onCancelRecord: () -> Unit,
) {
    Surface(
        color = MaterialTheme.colorScheme.background,
        tonalElevation = 4.dp,
        shadowElevation = 10.dp,
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 12.dp, vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            // Text composer row
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                OutlinedTextField(
                    value = state.inputText,
                    onValueChange = onInputChange,
                    placeholder = {
                        val hint = when {
                            state.selectedTab == 1 -> "输入系统命令…"
                            state.replyTargetId != null -> "追问任务 #${state.replyTargetId}…"
                            else -> "给 ${state.selectedAgent} 下达指令…"
                        }
                        Text(hint, fontSize = 13.sp)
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
                Button(
                    onClick = onSend,
                    shape = RoundedCornerShape(999.dp),
                    modifier = Modifier.height(48.dp),
                    colors = ButtonDefaults.buttonColors(containerColor = PilotColors.Pill, contentColor = Color.White),
                ) {
                    Text("发送", fontWeight = FontWeight.Bold)
                }
            }

            // Signature Ink-Black Capsule: Hold to Talk (Native Android AudioRecord -> PC SenseVoice!)
            val pillBg = when {
                state.isRecording -> PilotColors.Danger
                state.isTranscribing -> PilotColors.Azure
                else -> PilotColors.Pill
            }
            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .height(48.dp)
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
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Icon(
                        if (state.isRecording) Icons.Rounded.GraphicEq else Icons.Rounded.Mic,
                        contentDescription = null,
                        tint = Color.White,
                        modifier = Modifier.size(20.dp),
                    )
                    Text(
                        when {
                            state.isRecording -> "正在录音… 松开识别（音量 ${(state.micAmplitude * 100).toInt()}%）"
                            state.isTranscribing -> "SenseVoice 离线识别中…"
                            state.voiceAutoSend -> "按住说话 · 松手直发"
                            else -> "按住说话 · 局域网离线识别"
                        },
                        color = Color.White,
                        fontWeight = FontWeight.Bold,
                        fontSize = 14.sp,
                    )
                }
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
        title = { Text("驾驶舱设置 · v0.2.1") },
        text = {
            Column(
                modifier = Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                Text("当前连接：${state.baseUrl}", fontSize = 12.sp, fontFamily = FontFamily.Monospace)
                Text("令牌已使用 Android Keystore AES-256-GCM 硬件加密存储", fontSize = 11.sp, color = PilotColors.Emerald)
                OutlinedTextField(
                    value = lan,
                    onValueChange = { lan = it },
                    label = { Text("局域网地址 (优先)") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                OutlinedTextField(
                    value = remote,
                    onValueChange = { remote = it },
                    label = { Text("远程 HTTPS 地址 (Tailscale / 固定域名容灾)") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                Button(
                    onClick = { onSaveUrls(lan, remote) },
                    modifier = Modifier.fillMaxWidth(),
                    shape = RoundedCornerShape(10.dp),
                ) { Text("保存双地址容灾") }

                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Column(modifier = Modifier.weight(1f)) {
                        Text("语音松手直接发送", fontSize = 14.sp, fontWeight = FontWeight.Medium)
                        Text("关闭时先填入输入框核对，更安全", fontSize = 11.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                    Switch(checked = state.voiceAutoSend, onCheckedChange = { onToggleVoiceAutoSend() })
                }
                OutlinedButton(onClick = onOpenBatterySettings, modifier = Modifier.fillMaxWidth()) {
                    Text("一加 / ColorOS 后台保活白名单")
                }
                OutlinedButton(
                    onClick = onUnpair,
                    modifier = Modifier.fillMaxWidth(),
                    colors = ButtonDefaults.outlinedButtonColors(contentColor = PilotColors.Danger),
                ) {
                    Text("断开并重新扫码配对")
                }
            }
        },
        confirmButton = {
            TextButton(onClick = onDismiss) { Text("完成") }
        },
    )
}
