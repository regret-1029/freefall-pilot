package com.freefall.pilot.ui

import androidx.compose.foundation.*
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.*
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlin.math.max
import kotlin.math.min

@Composable
internal fun RemoteDisplay(
    vm: PilotViewModel,
    state: PilotUiState,
    touchEnabled: Boolean,
    modifier: Modifier = Modifier,
    immersive: Boolean = false,
    fillScreen: Boolean = false,
    onWindows: () -> Unit,
    onSettings: () -> Unit = {},
) {
    val brain = state.status?.brain
    val paused = brain?.viewportStatus == "paused_unavailable"
    val frame = state.screenBitmap
    val shape = if (immersive) RectangleShape else RoundedCornerShape(14.dp)
    var zoom by remember(brain?.viewportHwnd) { mutableFloatStateOf(1f) }
    var pan by remember(brain?.viewportHwnd) { mutableStateOf(Offset.Zero) }
    BoxWithConstraints(modifier.clip(shape).background(Color(0xFF0A0F18)), contentAlignment = Alignment.Center) {
        if (paused || frame == null) {
            Box(Modifier.fillMaxSize().background(Brush.radialGradient(
                listOf(Color(0xFF223753), Color(0xFF0A0F18)))))
            val small = maxHeight < 150.dp
            Column(Modifier.padding(horizontal = 16.dp).verticalScroll(rememberScrollState()),
                horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(6.dp)) {
                if (!small) Icon(
                    when {
                        paused -> Icons.Outlined.PauseCircle
                        state.connectionError != null -> Icons.Outlined.CloudOff
                        else -> Icons.Outlined.DesktopWindows
                    },
                    null,
                    Modifier.size(32.dp),
                    tint = if (state.connectionError != null && !paused) Color(0xFFFCA5A5) else Color(0xFFB6D3F9),
                )
                Text(
                    when {
                        paused -> "当前窗口暂停采集"
                        state.reconnecting -> "正在连接电脑…"
                        state.connectionError != null -> "暂时连不上电脑"
                        else -> "正在等待电脑画面"
                    },
                    color = Color.White,
                    style = MaterialTheme.typography.titleMedium,
                )
                if (!small) {
                    val detailText = when {
                        paused -> brain?.viewportError ?: "请恢复窗口，或手动切换查看范围"
                        !state.connectionError.isNullOrBlank() -> state.connectionError
                        else -> "正在同步电脑画面，支持 Wi-Fi / 组网自动切换"
                    }
                    Text(
                        detailText,
                        color = if (state.connectionError != null && !paused) Color(0xFFFECACA) else Color(0xFFB9C8DC),
                        textAlign = TextAlign.Center,
                        style = MaterialTheme.typography.bodySmall,
                    )
                    if (!paused && state.baseUrl.isNotBlank()) {
                        val altHint = listOf(state.lanUrl, state.remoteUrl)
                            .filter { it.isNotBlank() && it != state.baseUrl }
                            .firstOrNull()
                            ?.removePrefix("http://")
                            ?.removePrefix("https://")
                        val curLabel = state.baseUrl.removePrefix("http://").removePrefix("https://")
                        val addrLine = if (altHint != null) "当前：$curLabel · 备用：$altHint" else "当前：$curLabel"
                        Text(
                            addrLine,
                            color = Color(0xFF7FA3CA),
                            textAlign = TextAlign.Center,
                            fontSize = 11.sp,
                        )
                    }
                }
                Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    TextButton(onClick = { vm.reconnectNow() }) {
                        Text(if (state.connectionError != null) "重试/切链路" else "刷新画面", color = Color(0xFFAACFFF))
                    }
                    if (state.connectionError != null && !paused) {
                        TextButton(onClick = onSettings) { Text("检查地址", color = Color(0xFFAACFFF)) }
                    } else {
                        TextButton(onClick = onWindows) { Text("切换窗口", color = Color(0xFFAACFFF)) }
                    }
                }
            }
        } else {
            val width = constraints.maxWidth.toFloat()
            val height = constraints.maxHeight.toFloat()
            val center = Offset(width / 2f, height / 2f)
            val scale = if (fillScreen) max(width / frame.width, height / frame.height)
            else min(width / frame.width, height / frame.height)
            val drawWidth = frame.width * scale
            val drawHeight = frame.height * scale
            fun bounded(offset: Offset, level: Float): Offset {
                val x = ((drawWidth * level - width) / 2f).coerceAtLeast(0f)
                val y = ((drawHeight * level - height) / 2f).coerceAtLeast(0f)
                return Offset(offset.x.coerceIn(-x, x), offset.y.coerceIn(-y, y))
            }
            fun point(at: Offset, action: (Float, Float) -> Unit) {
                if (!touchEnabled || state.streamInterrupted || state.awaitingFirstFrame) return
                val pos = (at - center - bounded(pan, zoom)) / zoom
                val x = .5f + pos.x / drawWidth
                val y = .5f + pos.y / drawHeight
                if (x in 0f..1f && y in 0f..1f) action(x, y)
            }
            Box(Modifier.fillMaxSize()
                .pointerInput(drawWidth, drawHeight, center, brain?.viewportHwnd) {
                    detectTransformGestures { pivot, drag, change, _ ->
                        val next = (zoom * change).coerceIn(1f, 6f)
                        val offset = pivot - center
                        pan = bounded((bounded(pan, zoom) - offset) * (next / zoom) + offset + drag, next)
                        zoom = next
                    }
                }
                .pointerInput(drawWidth, drawHeight, center, touchEnabled, state.streamInterrupted, brain?.viewportHwnd, fillScreen) {
                    detectTapGestures(
                        onTap = { point(it) { x, y -> vm.sendScreenTap(x, y) } },
                        onDoubleTap = { point(it, vm::sendScreenDoubleTap) },
                        onLongPress = { point(it) { x, y -> vm.sendScreenTap(x, y, true) } },
                    )
                }) {
                Image(
                    frame.asImageBitmap(),
                    "电脑画面，可双指缩放",
                    contentScale = if (fillScreen) ContentScale.Crop else ContentScale.Fit,
                    filterQuality = FilterQuality.High,
                    modifier = Modifier.fillMaxSize().graphicsLayer {
                        scaleX = zoom
                        scaleY = zoom
                        val offset = bounded(pan, zoom)
                        translationX = offset.x
                        translationY = offset.y
                    },
                )
            }
            if (state.streamInterrupted || state.awaitingFirstFrame) {
                Box(Modifier.fillMaxSize().background(Color.Black.copy(.56f)), contentAlignment = Alignment.Center) {
                    Text(
                        if (state.streamInterrupted) "正在重连，已暂停点按" else "正在同步最新画面，暂缓点按…",
                        color = Color.White,
                        fontSize = 14.sp,
                    )
                }
            } else {
                if (state.screenStaleSeconds >= 2) {
                    Surface(
                        color = Color(0xCC92400E),
                        shape = RoundedCornerShape(10.dp),
                        modifier = Modifier.align(Alignment.TopCenter).padding(top = 8.dp),
                    ) {
                        Text(
                            "画面已停留 ${state.screenStaleSeconds} 秒 · 请确认画面更新后再点按",
                            color = Color.White,
                            fontSize = 11.sp,
                            modifier = Modifier.padding(horizontal = 10.dp, vertical = 4.dp),
                        )
                    }
                }
                if (zoom > 1.01f) {
                    TextButton(
                        onClick = { zoom = 1f; pan = Offset.Zero },
                        colors = ButtonDefaults.textButtonColors(containerColor = Color.Black.copy(.68f)),
                        modifier = Modifier.align(Alignment.BottomEnd).padding(if (immersive) 14.dp else 6.dp),
                    ) {
                        Text("还原 ${"%.1f".format(zoom)}x", fontSize = 13.sp, color = Color.White)
                    }
                }
            }
        }
    }
}
