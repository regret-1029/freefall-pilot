package com.freefall.pilot.ui

import android.Manifest
import android.content.pm.PackageManager
import androidx.core.content.ContextCompat
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.animateColorAsState
import androidx.compose.foundation.*
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.*
import androidx.compose.material.icons.rounded.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.*
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.*
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

@Composable
internal fun MessageDock(vm: PilotViewModel, state: PilotUiState, typing: Boolean, compact: Boolean,
    onTyping: (Boolean) -> Unit, onAgents: () -> Unit) {
    val reply = state.replyTargetTask
    val target = reply?.agent ?: state.oneShotTargetAgent ?: state.selectedAgent
    val targetInfo = state.status?.agents?.find { it.id == target }
    val name = targetInfo?.shortName?.ifBlank { agentVisual(target).fallbackName } ?: agentVisual(target).fallbackName
    val switchingName = state.agentSwitchingTo?.let { sid ->
        state.status?.agents?.find { it.id == sid }?.shortName?.ifBlank { agentVisual(sid).fallbackName } ?: sid
    }
    val modelTag = when {
        switchingName != null -> "正在切换 → $switchingName…"
        state.selectionLegacyUnconfirmed -> "手机已选，旧版电脑未确认"
        state.requestedModel != null -> "要求模型 ${state.requestedModel}"
        targetInfo != null && !targetInfo.available -> "当前不可用"
        targetInfo?.modelLabel?.isNotBlank() == true -> targetInfo.modelLabel
        else -> "模型未回传"
    }
    val targetUnavailable = state.selectedTab == 0 && reply == null && targetInfo != null && !targetInfo.available
    val cs = MaterialTheme.colorScheme
    val staged = state.stagedAttachment
    val editing = typing || state.inputText.isNotEmpty()
    val busy = state.submitting || state.isTranscribing || state.isRecording || state.stagingFrame || state.agentSwitchingTo != null
    val canTypeWhileSwitching = !(state.submitting || state.isTranscribing || state.isRecording || state.stagingFrame)
    val selectable = !busy && reply == null
    val focus = remember { FocusRequester() }
    LaunchedEffect(typing) { if (typing) focus.requestFocus() }

    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(5.dp)) {
        if (staged?.bitmap != null) {
            var enlarged by remember(staged.token) { mutableStateOf(false) }
            Surface(color = cs.secondaryContainer, shape = RoundedCornerShape(16.dp)) {
                Column {
                    Row(Modifier.fillMaxWidth().heightIn(min = 56.dp),
                        verticalAlignment = Alignment.CenterVertically) {
                        Row(Modifier.weight(1f).clickable { enlarged = !enlarged }.padding(9.dp),
                            verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                            Image(staged.bitmap.asImageBitmap(), "查看待发送截图", Modifier.size(64.dp, 40.dp)
                                .clip(RoundedCornerShape(6.dp)).background(Color.Black), contentScale = ContentScale.Fit)
                            Column {
                                Text("仅本条附图 · #${staged.seq}", style = MaterialTheme.typography.titleSmall)
                                Text(staged.scopeLabel, maxLines = 1, overflow = TextOverflow.Ellipsis,
                                    color = cs.onSurfaceVariant, style = MaterialTheme.typography.bodySmall)
                            }
                        }
                        IconButton(onClick = vm::clearStagedAttachment, enabled = !busy) {
                            Icon(Icons.Outlined.Close, "移除截图", Modifier.size(20.dp))
                        }
                    }
                    if (enlarged) {
                        androidx.compose.ui.window.Dialog(onDismissRequest = { enlarged = false },
                            properties = androidx.compose.ui.window.DialogProperties(usePlatformDefaultWidth = false)) {
                            Column(Modifier.fillMaxSize().background(cs.background).safeDrawingPadding()) {
                                Row(Modifier.fillMaxWidth().padding(horizontal = 8.dp),
                                    verticalAlignment = Alignment.CenterVertically) {
                                    IconButton(onClick = { enlarged = false }) { Icon(Icons.Outlined.Close, "关闭截图") }
                                    Text("待发送截图", Modifier.weight(1f), color = cs.onBackground,
                                        style = MaterialTheme.typography.titleMedium)
                                    TextButton(onClick = { enlarged = false; vm.emergencyStop() }) { Text("急停", color = cs.error) }
                                }
                                Image(staged.bitmap.asImageBitmap(), "待发送完整截图",
                                    Modifier.fillMaxWidth().weight(1f).background(Color(0xFF101622)),
                                    contentScale = ContentScale.Fit)
                                Row(Modifier.fillMaxWidth().padding(12.dp), verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                    Column(Modifier.weight(1f)) {
                                        Text("仅本条发给 $name", color = cs.onBackground, style = MaterialTheme.typography.titleSmall)
                                        Text(staged.scopeLabel, color = cs.onSurfaceVariant, maxLines = 1,
                                            overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodySmall)
                                    }
                                    TextButton(onClick = vm::clearStagedAttachment, enabled = !busy) { Text("移除", color = cs.error) }
                                    Button(onClick = { enlarged = false }) { Text("返回") }
                                }
                            }
                        }
                    }
                }
            }
        }
        if (state.ambiguousVoiceCandidates.isNotEmpty()) {
            Surface(color = cs.secondaryContainer, shape = RoundedCornerShape(14.dp)) {
                Column(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Text("目标助手有多个匹配，请点选：", style = MaterialTheme.typography.labelMedium, modifier = Modifier.weight(1f))
                        IconButton(onClick = vm::clearAmbiguousVoiceCandidates, modifier = Modifier.size(24.dp)) {
                            Icon(Icons.Outlined.Close, "关闭候选", Modifier.size(16.dp))
                        }
                    }
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.horizontalScroll(rememberScrollState())) {
                        state.ambiguousVoiceCandidates.forEach { cand ->
                            AssistChip(
                                onClick = { vm.pickAmbiguousCandidate(cand.id) },
                                label = { Text(cand.name) },
                            )
                        }
                    }
                }
            }
        }
        val pcDirect = state.selectedTab == 1
        Row(Modifier.height(44.dp).fillMaxWidth(), verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            if (pcDirect) {
                Row(
                    Modifier.weight(1f).fillMaxHeight().padding(horizontal = 3.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(7.dp),
                ) {
                    Icon(Icons.Rounded.RecordVoiceOver, null, Modifier.size(21.dp), tint = cs.secondary)
                    Text(
                        "语音/文字控电脑",
                        style = MaterialTheme.typography.titleSmall,
                        color = cs.secondary,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
            } else {
                Row(Modifier.weight(1f).fillMaxHeight().clip(RoundedCornerShape(12.dp))
                    .clickable(enabled = selectable, role = Role.Button, onClickLabel = "切换助手", onClick = onAgents)
                    .padding(horizontal = 3.dp), verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(7.dp)) {
                    if (switchingName != null) {
                        CircularProgressIndicator(Modifier.size(18.dp), strokeWidth = 2.dp)
                    } else {
                        AgentBadge(target, size = 24.dp)
                    }
                    Column(Modifier.weight(1f, fill = false)) {
                        Text(
                            when {
                                switchingName != null -> "正在切换 → $switchingName"
                                reply != null -> "回复 #${reply.localId} · $name"
                                state.oneShotTargetAgent != null -> "本次交给 $name"
                                else -> name
                            },
                            style = MaterialTheme.typography.titleSmall,
                            color = if (targetUnavailable) cs.error else cs.onSurface,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                        Text(
                            modelTag,
                            fontSize = 11.sp,
                            lineHeight = 13.sp,
                            color = if (targetUnavailable) cs.error else cs.onSurfaceVariant,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                    if (reply == null) Icon(Icons.Rounded.ExpandMore, null, Modifier.size(17.dp), tint = cs.onSurfaceVariant)
                }
            }
            if (reply != null && !pcDirect) {
                IconButton(onClick = { vm.setReplyTarget(null) }, enabled = !busy) {
                    Icon(Icons.Rounded.Close, "结束续聊", Modifier.size(18.dp))
                }
            }
            if (!pcDirect && target == "codex" && staged == null) {
                IconButton(enabled = !busy && !state.streamInterrupted && state.screenBitmap != null &&
                    state.status?.brain?.viewportStatus != "paused_unavailable", onClick = vm::stagePreviewAttachment,
                    modifier = Modifier.size(36.dp)) {
                    if (state.stagingFrame) CircularProgressIndicator(Modifier.size(16.dp), strokeWidth = 2.dp)
                    else Icon(Icons.Outlined.AddPhotoAlternate, "附上本次电脑截图", Modifier.size(20.dp))
                }
            }
            if (!pcDirect && !editing) {
                IconButton(enabled = !busy, onClick = vm::toggleVoiceAutoSend, modifier = Modifier.size(36.dp)) {
                    Icon(
                        if (state.voiceAutoSend) Icons.Outlined.Bolt else Icons.Outlined.EditNote,
                        if (state.voiceAutoSend) "松手直发已开启" else "先转文字模式",
                        Modifier.size(19.dp),
                        tint = if (state.voiceAutoSend) cs.secondary else cs.onSurfaceVariant,
                    )
                }
            }
            // Clear 2-way toggle: Send to AI vs Direct Voice/Command Computer Control
            Row(
                Modifier.clip(RoundedCornerShape(12.dp)).background(cs.surfaceVariant).padding(2.dp),
                horizontalArrangement = Arrangement.spacedBy(2.dp),
            ) {
                DockModeChip("发给AI", !pcDirect, enabled = !busy) { vm.setTab(0) }
                DockModeChip("控电脑", pcDirect, enabled = !busy) { vm.setTab(1) }
            }
        }
        if (editing) {
            Row(Modifier.fillMaxWidth().background(cs.surface, RoundedCornerShape(25.dp))
                .border(1.dp, cs.outlineVariant, RoundedCornerShape(25.dp)).padding(5.dp),
                verticalAlignment = Alignment.CenterVertically) {
                if (state.inputText.isEmpty()) {
                    IconButton(onClick = { onTyping(false) }) { Icon(Icons.Outlined.MicNone, "切换到语音") }
                } else Spacer(Modifier.width(12.dp))
                BasicTextField(value = state.inputText, onValueChange = vm::updateInput,
                    modifier = Modifier.weight(1f).focusRequester(focus).padding(vertical = 7.dp),
                    readOnly = state.submitting, maxLines = if (compact) 2 else 4,
                    cursorBrush = SolidColor(cs.secondary),
                    textStyle = MaterialTheme.typography.bodyLarge.copy(color = cs.onSurface),
                    decorationBox = { inner ->
                        Box {
                            if (state.inputText.isEmpty()) Text(
                                when {
                                    pcDirect -> "说/输电脑指令（如 打开抖音 / 调大音量）"
                                    reply == null -> "发消息给 $name"
                                    else -> "继续追问 $name"
                                },
                                color = cs.onSurfaceVariant, maxLines = 1, overflow = TextOverflow.Ellipsis)
                            inner()
                        }
                    })
                FilledIconButton(
                    onClick = { vm.submitInput() },
                    enabled = state.inputText.isNotBlank() && !busy && !targetUnavailable,
                ) {
                    if (state.submitting) CircularProgressIndicator(Modifier.size(20.dp), strokeWidth = 2.dp)
                    else Icon(Icons.Rounded.ArrowUpward, if (pcDirect) "执行电脑指令" else "发送给 $name")
                }
            }
        } else {
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                Surface(onClick = { onTyping(true) }, enabled = canTypeWhileSwitching, shape = CircleShape, color = cs.surface,
                    border = BorderStroke(1.dp, cs.outlineVariant), modifier = Modifier.size(56.dp)) {
                    Box(contentAlignment = Alignment.Center) {
                        Icon(Icons.Outlined.Keyboard, if (pcDirect) "输入电脑指令" else "打字给 $name", Modifier.size(25.dp))
                    }
                }
                VoiceHoldButton(
                    vm = vm,
                    state = state,
                    forcePcDirect = pcDirect,
                    compact = false,
                    modifier = Modifier.weight(1f).height(56.dp),
                )
            }
        }
    }
}

@Composable
private fun DockModeChip(label: String, selected: Boolean, enabled: Boolean, onClick: () -> Unit) {
    val cs = MaterialTheme.colorScheme
    Surface(
        onClick = onClick,
        enabled = enabled,
        shape = RoundedCornerShape(10.dp),
        color = if (selected) cs.surface else cs.surfaceVariant,
        tonalElevation = if (selected) 1.dp else 0.dp,
    ) {
        Text(
            label,
            modifier = Modifier.padding(horizontal = 9.dp, vertical = 5.dp),
            fontSize = 12.sp,
            fontWeight = if (selected) FontWeight.Bold else FontWeight.Medium,
            color = if (selected) cs.secondary else cs.onSurfaceVariant,
            maxLines = 1,
        )
    }
}

@Composable
internal fun VoiceHoldButton(
    vm: PilotViewModel,
    state: PilotUiState,
    forcePcDirect: Boolean = false,
    compact: Boolean = false,
    modifier: Modifier = Modifier,
) {
    val context = LocalContext.current
    val haptics = LocalHapticFeedback.current
    var cancelling by remember { mutableStateOf(false) }
    val permission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {
        vm.showToast(if (it) "麦克风已开启，请重新按住说话" else "请先开启麦克风权限")
    }
    val cs = MaterialTheme.colorScheme
    val recording = state.isRecording
    val isPcVoice = forcePcDirect || state.selectedTab == 1
    val bg by animateColorAsState(when {
        recording && cancelling -> cs.error
        recording -> cs.secondary
        isPcVoice -> cs.secondary
        else -> cs.primary
    }, label = "recording")
    val fg = when {
        recording && cancelling -> cs.onError
        recording || isPcVoice -> cs.onSecondary
        else -> cs.onPrimary
    }
    val asrShort = when {
        state.status?.asrCapabilities?.pcAsrReady == true -> " · 离线识别"
        state.status?.asrCapabilities != null -> " · 手机识别"
        else -> ""
    }
    val label = if (compact) {
        when {
            state.isTranscribing -> "识别中"
            recording && cancelling -> "松手取消"
            recording -> "松手执行"
            else -> "语音控"
        }
    } else {
        when {
            state.isTranscribing -> "正在识别…"
            recording && cancelling -> "松手取消"
            recording && isPcVoice -> "松手执行电脑指令 · 上滑取消"
            recording -> if (state.voiceAutoSend) "松手发送 · 上滑取消" else "松手转文字 · 上滑取消"
            isPcVoice -> "按住说话 · 语音控电脑$asrShort"
            state.voiceAutoSend -> "按住说话 · 松手发送$asrShort"
            else -> "按住说话$asrShort"
        }
    }
    DisposableEffect(vm) {
        onDispose { if (vm.ui.value.isRecording) vm.cancelVoiceRecording() }
    }
    Box(modifier.clip(CircleShape).background(bg)
        .semantics(mergeDescendants = true) { role = Role.Button }
        .pointerInput(vm, forcePcDirect) {
            awaitEachGesture {
                val down = awaitFirstDown()
                down.consume()
                val current = vm.ui.value
                if (current.isTranscribing || current.submitting || current.stagingFrame) return@awaitEachGesture
                if (ContextCompat.checkSelfPermission(context, Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
                    permission.launch(Manifest.permission.RECORD_AUDIO)
                    return@awaitEachGesture
                }
                cancelling = false
                if (!vm.startVoiceRecording(forcePcDirect = forcePcDirect)) return@awaitEachGesture
                haptics.performHapticFeedback(HapticFeedbackType.LongPress)
                try {
                    while (true) {
                        val finger = awaitPointerEvent().changes.firstOrNull { it.id == down.id } ?: break
                        cancelling = finger.position.y < -16.dp.toPx()
                        if (finger.isConsumed) break
                        finger.consume()
                        if (!finger.pressed) {
                            if (!cancelling) vm.stopVoiceRecordingAndTranscribe()
                            break
                        }
                    }
                } finally {
                    if (vm.ui.value.isRecording) vm.cancelVoiceRecording()
                    cancelling = false
                }
            }
        }, contentAlignment = Alignment.Center) {
        Row(
            modifier = if (compact) Modifier.padding(horizontal = 10.dp) else Modifier.padding(horizontal = 16.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(if (compact) 5.dp else 10.dp),
        ) {
            if (state.isTranscribing) {
                CircularProgressIndicator(Modifier.size(if (compact) 14.dp else 19.dp), color = fg, strokeWidth = 2.dp)
            } else if (compact) {
                Icon(Icons.Rounded.Mic, null, Modifier.size(16.dp), tint = fg)
            } else {
                Canvas(Modifier.size(24.dp)) {
                    for (i in 0..6) {
                        val x = size.width * (i + 1) / 8f
                        val h = size.height * listOf(.16f, .40f, .72f, .98f, .60f, .35f, .14f)[i] *
                            (if (recording) .4f + state.micAmplitude else .85f)
                        drawLine(fg, Offset(x, center.y - h / 2), Offset(x, center.y + h / 2), 1.9.dp.toPx(), StrokeCap.Round)
                    }
                }
            }
            Text(
                label,
                color = fg,
                fontSize = when {
                    compact -> 12.sp
                    recording -> 14.sp
                    else -> 16.sp
                },
                fontWeight = FontWeight.SemiBold,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }
    }
}
