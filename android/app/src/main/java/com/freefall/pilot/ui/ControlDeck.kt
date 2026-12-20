package com.freefall.pilot.ui

import androidx.compose.foundation.*
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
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
import androidx.compose.ui.input.pointer.pointerInput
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
                    onDispose { if (vm.ui.value.trackpadDragging) vm.toggleTrackpadDrag() }
                }
                Column(Modifier.fillMaxSize(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Row(Modifier.weight(1f), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Box(Modifier.weight(1f).fillMaxHeight().clip(RoundedCornerShape(20.dp))
                            .background(if (dragging) cs.secondaryContainer else cs.surfaceVariant)
                            .pointerInput(vm) {
                                detectDragGestures { event, delta ->
                                    event.consume()
                                    vm.trackpadMove(delta.x, delta.y)
                                }
                            }
                            .pointerInput(vm) {
                                detectTapGestures(onTap = { vm.trackpadClick() },
                                    onDoubleTap = { vm.trackpadClick(doubleClick = true) },
                                    onLongPress = { vm.trackpadClick(right = true) })
                            }, contentAlignment = Alignment.Center) {
                            Column(horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(7.dp)) {
                                Icon(Icons.Rounded.Mouse, null, tint = cs.onSurfaceVariant)
                                Text(if (dragging) "拖拽中，滑动以移动" else "轻点左键  ·  长按右键", color = cs.onSurfaceVariant,
                                    style = MaterialTheme.typography.bodyMedium)
                            }
                        }
                        Column(Modifier.width(50.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                            for (up in listOf(true, false)) {
                                Surface(onClick = { vm.sendScroll(if (up) 4 else -4) },
                                    modifier = Modifier.fillMaxWidth().weight(1f), shape = RoundedCornerShape(16.dp)) {
                                    Box(contentAlignment = Alignment.Center) {
                                        Icon(if (up) Icons.Rounded.KeyboardArrowUp else Icons.Rounded.KeyboardArrowDown,
                                            if (up) "向上滚动" else "向下滚动")
                                    }
                                }
                            }
                        }
                    }
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        listOf("左键", if (dragging) "松开拖拽" else "开始拖拽", "右键").forEachIndexed { index, title ->
                            Surface(onClick = {
                                if (index == 1) vm.toggleTrackpadDrag() else vm.trackpadClick(right = index == 2)
                            }, shape = RoundedCornerShape(15.dp), modifier = Modifier.weight(1f).height(50.dp),
                                color = if (index == 1 && dragging) cs.primary else cs.surface) {
                                Box(contentAlignment = Alignment.Center) { Text(title, style = MaterialTheme.typography.titleSmall) }
                            }
                        }
                    }
                }
            }
            "keyboard" -> BoxWithConstraints(Modifier.fillMaxSize()) {
                ComputerKeyboard(vm, state.imeText, compact = maxHeight < 258.dp)
            }
            "remote" -> Column(Modifier.verticalScroll(rememberScrollState())) {
                SystemQuickCommandsGrid(vm::sendSystemCommand)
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
