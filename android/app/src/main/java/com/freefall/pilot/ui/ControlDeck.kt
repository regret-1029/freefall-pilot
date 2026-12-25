package com.freefall.pilot.ui

import androidx.compose.foundation.*
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.gestures.waitForUpOrCancellation
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.pager.HorizontalPager
import androidx.compose.foundation.pager.rememberPagerState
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
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

@Composable
internal fun ControlDeck(vm: PilotViewModel, state: PilotUiState, modifier: Modifier = Modifier) {
    val cs = MaterialTheme.colorScheme
    val dragging = state.trackpadDragging
    Box(modifier) {
        if (state.status?.highRiskBlocked == true && state.activePanel != "remote") {
            Text("当前连接不允许远程输入", Modifier.align(Alignment.Center), color = cs.onSurfaceVariant)
            return@Box
        }
        when (state.activePanel) {
            "trackpad" -> {
                DisposableEffect(vm) {
                    onDispose {
                        vm.releaseAllHeldControls()
                        if (vm.ui.value.trackpadDragging) vm.toggleTrackpadDrag()
                    }
                }
                Column(Modifier.fillMaxSize(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    // Top compact switcher: [触控板 | WASD]  <->  [精细/标准/快速] or [鼠标/WASD键/方向键]
                    Row(
                        Modifier.fillMaxWidth().height(34.dp),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Row(
                            Modifier.clip(RoundedCornerShape(12.dp)).background(cs.surfaceVariant).padding(2.dp),
                            horizontalArrangement = Arrangement.spacedBy(2.dp),
                        ) {
                            DeckChip("触控板", state.trackpadSubMode == "pad") { vm.setTrackpadSubMode("pad") }
                            DeckChip("WASD", state.trackpadSubMode == "wasd") { vm.setTrackpadSubMode("wasd") }
                        }
                        if (state.trackpadSubMode == "pad") {
                            Row(horizontalArrangement = Arrangement.spacedBy(4.dp), verticalAlignment = Alignment.CenterVertically) {
                                Surface(
                                    onClick = { vm.toggleTrackpadGameRawMode() },
                                    shape = RoundedCornerShape(10.dp),
                                    color = if (state.trackpadGameRawMode) cs.primary else cs.surfaceVariant,
                                ) {
                                    Text(
                                        "3D视角",
                                        modifier = Modifier.padding(horizontal = 8.dp, vertical = 5.dp),
                                        fontSize = 11.sp,
                                        fontWeight = if (state.trackpadGameRawMode) FontWeight.Bold else FontWeight.Medium,
                                        color = if (state.trackpadGameRawMode) cs.onPrimary else cs.onSurfaceVariant,
                                        maxLines = 1,
                                    )
                                }
                                Row(
                                    Modifier.clip(RoundedCornerShape(12.dp)).background(cs.surfaceVariant).padding(2.dp),
                                    horizontalArrangement = Arrangement.spacedBy(2.dp),
                                ) {
                                    DeckChip("精细", state.trackpadSensitivity == 0) { vm.setTrackpadSensitivity(0) }
                                    DeckChip("标准", state.trackpadSensitivity == 1) { vm.setTrackpadSensitivity(1) }
                                    DeckChip("快速", state.trackpadSensitivity == 2) { vm.setTrackpadSensitivity(2) }
                                }
                            }
                        } else {
                            Row(
                                Modifier.clip(RoundedCornerShape(12.dp)).background(cs.surfaceVariant).padding(2.dp),
                                horizontalArrangement = Arrangement.spacedBy(2.dp),
                            ) {
                                DeckChip("鼠标", state.wasdMode == "mouse") { vm.setWasdMode("mouse") }
                                DeckChip("WASD键", state.wasdMode == "wasd") { vm.setWasdMode("wasd") }
                                DeckChip("方向键", state.wasdMode == "arrows") { vm.setWasdMode("arrows") }
                            }
                        }
                    }

                    if (state.trackpadSubMode == "pad") {
                        PrecisionTrackpadBody(vm, state, dragging, Modifier.weight(1f))
                    } else {
                        WasdControllerBody(vm, state, dragging, Modifier.weight(1f))
                    }
                }
            }
            "keyboard" -> BoxWithConstraints(Modifier.fillMaxSize()) {
                ComputerKeyboard(vm, state.imeText, compact = maxHeight < 258.dp)
            }
            "remote" -> Column(
                Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                VoiceHoldButton(
                    vm = vm,
                    state = state,
                    forcePcDirect = true,
                    compact = false,
                    modifier = Modifier.fillMaxWidth().height(52.dp),
                )
                Row(
                    Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    listOf("打开浏览器", "打开抖音", "向下滚动", "返回桌面", "复制", "粘贴").forEach { phrase ->
                        SuggestionChip(
                            onClick = { vm.sendSystemCommand(phrase) },
                            label = { Text(phrase, fontSize = 12.sp) },
                        )
                    }
                }
                SystemQuickCommandsGrid(vm::sendSystemCommand)
            }
        }
    }
}

@Composable
private fun DeckChip(label: String, selected: Boolean, onClick: () -> Unit) {
    val cs = MaterialTheme.colorScheme
    Surface(
        onClick = onClick,
        shape = RoundedCornerShape(10.dp),
        color = if (selected) cs.surface else cs.surfaceVariant,
        tonalElevation = if (selected) 1.dp else 0.dp,
    ) {
        Text(
            label,
            modifier = Modifier.padding(horizontal = 10.dp, vertical = 5.dp),
            fontSize = 12.sp,
            fontWeight = if (selected) FontWeight.Bold else FontWeight.Medium,
            color = if (selected) cs.primary else cs.onSurfaceVariant,
            maxLines = 1,
        )
    }
}

@Composable
private fun PrecisionTrackpadBody(
    vm: PilotViewModel,
    state: PilotUiState,
    dragging: Boolean,
    modifier: Modifier = Modifier,
) {
    val cs = MaterialTheme.colorScheme
    val sensHint = when (state.trackpadSensitivity) {
        0 -> "精细微调"
        2 -> "快速滑动"
        else -> "标准加速"
    }
    Column(modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(Modifier.weight(1f), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Box(
                Modifier.weight(1f).fillMaxHeight().clip(RoundedCornerShape(20.dp))
                    .background(if (dragging) cs.secondaryContainer else cs.surfaceVariant)
                    .pointerInput(vm) {
                        detectDragGestures(
                            onDragEnd = { vm.resetTrackpadAccum() },
                            onDragCancel = { vm.resetTrackpadAccum() },
                        ) { event, delta ->
                            event.consume()
                            vm.trackpadMove(delta.x, delta.y)
                        }
                    }
                    .pointerInput(vm) {
                        detectTapGestures(
                            onTap = { vm.trackpadClick() },
                            onDoubleTap = { vm.trackpadClick(doubleClick = true) },
                            onLongPress = { vm.trackpadClick(right = true) },
                        )
                    },
                contentAlignment = Alignment.Center,
            ) {
                Column(horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Icon(Icons.Rounded.Mouse, null, tint = cs.onSurfaceVariant)
                    Text(
                        if (dragging) "拖拽中，滑动以移动" else "轻点左键  ·  长按右键",
                        color = cs.onSurfaceVariant,
                        style = MaterialTheme.typography.bodyMedium,
                    )
                    Text(
                        "${if (state.trackpadGameRawMode) "3D游戏原始鼠标" else sensHint} · ${if (state.inputWsConnected) "极速直连" else "重连中"}",
                        color = cs.onSurfaceVariant.copy(alpha = 0.72f),
                        fontSize = 11.sp,
                    )
                }
            }
            Column(Modifier.width(50.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                for (up in listOf(true, false)) {
                    Surface(
                        onClick = { vm.sendScroll(if (up) 4 else -4) },
                        modifier = Modifier.fillMaxWidth().weight(1f),
                        shape = RoundedCornerShape(16.dp),
                    ) {
                        Box(contentAlignment = Alignment.Center) {
                            Icon(
                                if (up) Icons.Rounded.KeyboardArrowUp else Icons.Rounded.KeyboardArrowDown,
                                if (up) "向上滚动" else "向下滚动",
                            )
                        }
                    }
                }
            }
        }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
            listOf("左键", if (dragging) "松开拖拽" else "拖拽", "右键").forEachIndexed { index, title ->
                Surface(
                    onClick = {
                        if (index == 1) vm.toggleTrackpadDrag() else vm.trackpadClick(right = index == 2)
                    },
                    shape = RoundedCornerShape(15.dp),
                    modifier = Modifier.weight(1f).height(46.dp),
                    color = if (index == 1 && dragging) cs.primary else cs.surface,
                ) {
                    Box(contentAlignment = Alignment.Center) {
                        Text(
                            title,
                            style = MaterialTheme.typography.titleSmall,
                            color = if (index == 1 && dragging) cs.onPrimary else cs.onSurface,
                        )
                    }
                }
            }
            VoiceHoldButton(
                vm = vm,
                state = state,
                forcePcDirect = true,
                compact = true,
                modifier = Modifier.height(46.dp),
            )
        }
    }
}

@Composable
private fun WasdControllerBody(
    vm: PilotViewModel,
    state: PilotUiState,
    dragging: Boolean,
    modifier: Modifier = Modifier,
) {
    val cs = MaterialTheme.colorScheme
    val haptics = LocalHapticFeedback.current
    val isMouse = state.wasdMode == "mouse"
    val isArrows = state.wasdMode == "arrows"

    Column(modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(Modifier.weight(1f), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            // Left/Main: Ergonomic 3x3 WASD Cross D-Pad with instant down/up response
            Column(
                Modifier.weight(1f).fillMaxHeight().clip(RoundedCornerShape(20.dp))
                    .background(cs.surfaceVariant.copy(alpha = 0.7f)).padding(10.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                // Row 1: [ _ ] [ W ] [ _ ]
                Row(Modifier.weight(1f).fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Spacer(Modifier.weight(1f))
                    WasdHoldKey(
                        label = if (isArrows) "↑" else "W",
                        sub = if (isMouse) "上移" else if (isArrows) "Up" else "↑",
                        modifier = Modifier.weight(1f).fillMaxHeight(),
                        onDown = { haptics.performHapticFeedback(HapticFeedbackType.TextHandleMove); vm.onWasdPress("w") },
                        onUp = { vm.onWasdRelease("w") },
                    )
                    Spacer(Modifier.weight(1f))
                }
                // Row 2: [ A ] [ Center Action ] [ D ]
                Row(Modifier.weight(1f).fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    WasdHoldKey(
                        label = if (isArrows) "←" else "A",
                        sub = if (isMouse) "左移" else if (isArrows) "Left" else "←",
                        modifier = Modifier.weight(1f).fillMaxHeight(),
                        onDown = { haptics.performHapticFeedback(HapticFeedbackType.TextHandleMove); vm.onWasdPress("a") },
                        onUp = { vm.onWasdRelease("a") },
                    )
                    // Center Action Button (Left click in mouse mode; Space in WASD mode; Enter in arrows mode)
                    Box(
                        Modifier.weight(1f).fillMaxHeight().clip(RoundedCornerShape(16.dp))
                            .background(cs.primaryContainer)
                            .pointerInput(vm, state.wasdMode) {
                                detectTapGestures(
                                    onTap = {
                                        haptics.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                                        when (state.wasdMode) {
                                            "mouse" -> vm.trackpadClick()
                                            "arrows" -> vm.sendQuickKeys(listOf("return"))
                                            else -> vm.sendQuickKeys(listOf("space"))
                                        }
                                    },
                                    onDoubleTap = {
                                        if (state.wasdMode == "mouse") vm.trackpadClick(doubleClick = true)
                                    },
                                    onLongPress = {
                                        if (state.wasdMode == "mouse") {
                                            haptics.performHapticFeedback(HapticFeedbackType.LongPress)
                                            vm.trackpadClick(right = true)
                                        }
                                    },
                                )
                            },
                        contentAlignment = Alignment.Center,
                    ) {
                        Column(horizontalAlignment = Alignment.CenterHorizontally) {
                            Text(
                                when (state.wasdMode) {
                                    "mouse" -> "点击"
                                    "arrows" -> "回车"
                                    else -> "空格"
                                },
                                fontSize = 14.sp,
                                fontWeight = FontWeight.Bold,
                                color = cs.onPrimaryContainer,
                            )
                            if (isMouse) {
                                Text("长按右键", fontSize = 10.sp, color = cs.onPrimaryContainer.copy(alpha = 0.72f))
                            }
                        }
                    }
                    WasdHoldKey(
                        label = if (isArrows) "→" else "D",
                        sub = if (isMouse) "右移" else if (isArrows) "Right" else "→",
                        modifier = Modifier.weight(1f).fillMaxHeight(),
                        onDown = { haptics.performHapticFeedback(HapticFeedbackType.TextHandleMove); vm.onWasdPress("d") },
                        onUp = { vm.onWasdRelease("d") },
                    )
                }
                // Row 3: [ _ ] [ S ] [ _ ]
                Row(Modifier.weight(1f).fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Spacer(Modifier.weight(1f))
                    WasdHoldKey(
                        label = if (isArrows) "↓" else "S",
                        sub = if (isMouse) "下移" else if (isArrows) "Down" else "↓",
                        modifier = Modifier.weight(1f).fillMaxHeight(),
                        onDown = { haptics.performHapticFeedback(HapticFeedbackType.TextHandleMove); vm.onWasdPress("s") },
                        onUp = { vm.onWasdRelease("s") },
                    )
                    Spacer(Modifier.weight(1f))
                }
            }

            // Right compact column: Pixel Step selector (Mouse mode) or Shift/Space/Esc (Keyboard/Arrows mode)
            Column(Modifier.width(66.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                if (isMouse) {
                    listOf(0 to "极细\n2px", 1 to "精准\n8px", 2 to "快速\n24px").forEach { (lvl, label) ->
                        val active = state.wasdStepLevel == lvl
                        Surface(
                            onClick = { vm.setWasdStepLevel(lvl) },
                            modifier = Modifier.fillMaxWidth().weight(1f),
                            shape = RoundedCornerShape(15.dp),
                            color = if (active) cs.primary else cs.surface,
                        ) {
                            Box(contentAlignment = Alignment.Center) {
                                Text(
                                    label,
                                    fontSize = 12.sp,
                                    lineHeight = 14.sp,
                                    fontWeight = if (active) FontWeight.Bold else FontWeight.Medium,
                                    color = if (active) cs.onPrimary else cs.onSurface,
                                )
                            }
                        }
                    }
                } else {
                    WasdHoldKey(
                        label = "Shift",
                        sub = "按住",
                        modifier = Modifier.fillMaxWidth().weight(1f),
                        onDown = { vm.onKeyHoldPress("shift") },
                        onUp = { vm.onKeyHoldRelease("shift") },
                    )
                    Surface(
                        onClick = { vm.sendQuickKeys(listOf("space")) },
                        modifier = Modifier.fillMaxWidth().weight(1f),
                        shape = RoundedCornerShape(15.dp),
                        color = cs.surface,
                    ) {
                        Box(contentAlignment = Alignment.Center) {
                            Text("空格", fontSize = 12.sp, fontWeight = FontWeight.SemiBold)
                        }
                    }
                    Surface(
                        onClick = { vm.sendQuickKeys(listOf("escape")) },
                        modifier = Modifier.fillMaxWidth().weight(1f),
                        shape = RoundedCornerShape(15.dp),
                        color = cs.surface,
                    ) {
                        Box(contentAlignment = Alignment.Center) {
                            Text("Esc", fontSize = 12.sp, fontWeight = FontWeight.SemiBold)
                        }
                    }
                }
            }
        }

        // Bottom action row
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
            if (isMouse) {
                listOf("左键", if (dragging) "松开拖拽" else "拖拽", "右键").forEachIndexed { index, title ->
                    Surface(
                        onClick = {
                            if (index == 1) vm.toggleTrackpadDrag() else vm.trackpadClick(right = index == 2)
                        },
                        shape = RoundedCornerShape(15.dp),
                        modifier = Modifier.weight(1f).height(46.dp),
                        color = if (index == 1 && dragging) cs.primary else cs.surface,
                    ) {
                        Box(contentAlignment = Alignment.Center) {
                            Text(
                                title,
                                style = MaterialTheme.typography.titleSmall,
                                color = if (index == 1 && dragging) cs.onPrimary else cs.onSurface,
                            )
                        }
                    }
                }
            } else {
                listOf("左键", "回车", "右键").forEachIndexed { index, title ->
                    Surface(
                        onClick = {
                            when (index) {
                                0 -> vm.trackpadClick(right = false)
                                1 -> vm.sendQuickKeys(listOf("return"))
                                else -> vm.trackpadClick(right = true)
                            }
                        },
                        shape = RoundedCornerShape(15.dp),
                        modifier = Modifier.weight(1f).height(46.dp),
                        color = cs.surface,
                    ) {
                        Box(contentAlignment = Alignment.Center) {
                            Text(title, style = MaterialTheme.typography.titleSmall)
                        }
                    }
                }
            }
            VoiceHoldButton(
                vm = vm,
                state = state,
                forcePcDirect = true,
                compact = true,
                modifier = Modifier.height(46.dp),
            )
        }
    }
}

@Composable
internal fun WasdHoldKey(
    label: String,
    sub: String,
    modifier: Modifier = Modifier,
    onDown: () -> Unit,
    onUp: () -> Unit,
) {
    val cs = MaterialTheme.colorScheme
    var pressed by remember { mutableStateOf(false) }
    val curDown by rememberUpdatedState(onDown)
    val curUp by rememberUpdatedState(onUp)
    Box(
        modifier
            .clip(RoundedCornerShape(16.dp))
            .background(if (pressed) cs.primary else cs.surface)
            .pointerInput(Unit) {
                awaitEachGesture {
                    awaitFirstDown(requireUnconsumed = false)
                    pressed = true
                    curDown()
                    try {
                        waitForUpOrCancellation()
                    } finally {
                        pressed = false
                        curUp()
                    }
                }
            },
        contentAlignment = Alignment.Center,
    ) {
        Column(horizontalAlignment = Alignment.CenterHorizontally) {
            Text(
                label,
                fontSize = 18.sp,
                fontWeight = FontWeight.Bold,
                color = if (pressed) cs.onPrimary else cs.onSurface,
            )
            if (sub.isNotEmpty()) {
                Text(
                    sub,
                    fontSize = 10.sp,
                    color = if (pressed) cs.onPrimary.copy(alpha = 0.85f) else cs.onSurfaceVariant,
                )
            }
        }
    }
}

@Composable
private fun ComputerKeyboard(vm: PilotViewModel, text: String, compact: Boolean) {
    val requester = remember { FocusRequester() }
    LaunchedEffect(Unit) { requester.requestFocus() }
    val cs = MaterialTheme.colorScheme
    Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            OutlinedTextField(text, vm::updateImeText, Modifier.weight(1f).focusRequester(requester),
                placeholder = { Text("输入到电脑", maxLines = 1, style = MaterialTheme.typography.bodyMedium) },
                maxLines = 3, shape = RoundedCornerShape(14.dp))
            Button(onClick = { vm.sendImeTextToPc() }, enabled = text.isNotEmpty(),
                shape = RoundedCornerShape(14.dp), contentPadding = PaddingValues(horizontal = 10.dp)) { Text("输入") }
            FilledTonalButton(onClick = { vm.sendImeTextToPc(true) }, enabled = text.isNotEmpty(),
                shape = RoundedCornerShape(14.dp), contentPadding = PaddingValues(horizontal = 10.dp)) {
                Text("并回车", fontSize = 14.sp)
            }
        }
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
        val rows = keys.chunked(5)
        @Composable
        fun KeyRow(index: Int) {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                for ((label, combo) in rows[index]) {
                    Surface(onClick = { vm.sendQuickKeys(combo) }, shape = RoundedCornerShape(12.dp),
                        modifier = Modifier.weight(1f).height(48.dp), color = cs.surface) {
                        Box(contentAlignment = Alignment.Center) {
                            Text(label, style = MaterialTheme.typography.labelMedium, maxLines = 1)
                        }
                    }
                }
            }
        }
        if (compact) {
            val pager = rememberPagerState { rows.size }
            HorizontalPager(pager, pageSpacing = 10.dp) { KeyRow(it) }
            Row(Modifier.align(Alignment.CenterHorizontally), horizontalArrangement = Arrangement.spacedBy(5.dp)) {
                repeat(rows.size) { index ->
                    val selected = index == pager.currentPage
                    Box(Modifier.size(if (selected) 14.dp else 5.dp, 5.dp)
                        .background(if (selected) cs.secondary else cs.outlineVariant, CircleShape))
                }
            }
        } else {
            rows.indices.forEach { KeyRow(it) }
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
        QuickRemoteItem("播放暂停", "播放暂停", Icons.Rounded.PlayCircle),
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
                        color = if (item.danger) MaterialTheme.colorScheme.error.copy(alpha = 0.07f) else MaterialTheme.colorScheme.surface,
                        modifier = Modifier.weight(1f),
                    ) {
                        Column(
                            modifier = Modifier.padding(vertical = 15.dp, horizontal = 2.dp),
                            horizontalAlignment = Alignment.CenterHorizontally,
                            verticalArrangement = Arrangement.spacedBy(2.dp),
                        ) {
                            Icon(
                                item.icon,
                                contentDescription = null,
                                tint = if (item.danger) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurface,
                                modifier = Modifier.size(22.dp),
                            )
                            Text(
                                item.label,
                                fontSize = 12.sp,
                                fontWeight = FontWeight.SemiBold,
                                color = if (item.danger) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurface,
                                maxLines = 1,
                            )
                        }
                    }
                }
            }
        }
    }
}
