package com.freefall.pilot.ui

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.text.style.LineBreak
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.freefall.pilot.data.ConfirmItem
import com.freefall.pilot.data.TaskItem

@Composable
internal fun ActivitySpace(vm: PilotViewModel, state: PilotUiState, modifier: Modifier, onHistory: () -> Unit) {
    val cs = MaterialTheme.colorScheme
    val active = state.tasks.firstOrNull { it.source == "pilot" && it.state in listOf("active", "queued", "stale_unknown") }
    val task = state.replyTargetTask ?: active ?: state.tasks.firstOrNull()
    val watch = state.status?.brain?.watchActive == true
    BoxWithConstraints(modifier, contentAlignment = Alignment.Center) {
        val height = maxHeight
        if (height < 60.dp) return@BoxWithConstraints
        if (height < 125.dp && task != null && !watch) {
            Surface(onClick = onHistory, modifier = Modifier.fillMaxWidth(), shape = RoundedCornerShape(16.dp)) {
                Row(Modifier.padding(horizontal = 13.dp, vertical = 12.dp),
                    verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    AgentBadge(task.agent, size = 22.dp)
                    Text(task.reply?.takeIf { it.isNotBlank() } ?: task.text, modifier = Modifier.weight(1f),
                        style = MaterialTheme.typography.bodyMedium, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    Icon(Icons.Outlined.ChevronRight, "查看记录", Modifier.size(18.dp))
                }
            }
            return@BoxWithConstraints
        }
        if (task == null && !watch) {
            if (height >= 90.dp) Horizon(Modifier.fillMaxWidth().heightIn(max = 225.dp).fillMaxHeight())
            return@BoxWithConstraints
        }
        Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).padding(vertical = 6.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp)) {
            if (watch) {
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Icon(Icons.Outlined.NotificationsActive, null, Modifier.size(18.dp), tint = cs.secondary)
                    Spacer(Modifier.width(8.dp))
                    Text("画面稳定时提醒我", Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium)
                    TextButton(onClick = vm::toggleWatchWindow) { Text("取消关注", color = cs.secondary) }
                }
            }
            if (task != null) {
                val running = task.state == "active" || task.state == "queued"
                val uncertain = task.state == "stale_unknown" || task.outcome == "sent_unconfirmed"
                val title = when {
                    task.state == "queued" -> "等待执行"
                    running -> "正在处理"
                    uncertain -> "结果待核实"
                    task.state == "failed" || task.outcome == "error" -> "执行失败"
                    task.state == "stopped" -> "已停止"
                    task.outcome == "acknowledged" -> "已人工核查"
                    task.outcome == "copied" -> "已复制到电脑"
                    task.outcome == "previewed" -> "演练预览"
                    !task.reply.isNullOrBlank() -> "最新回复"
                    else -> "最近任务"
                }
                val message = if (running) task.text else task.reply?.takeIf { it.isNotBlank() } ?: task.text
                val conversation = height >= 230.dp && !watch && !running && !task.reply.isNullOrBlank() && task.text.isNotBlank()
                if (conversation) {
                    Surface(modifier = Modifier.align(Alignment.End).fillMaxWidth(.86f),
                        color = cs.secondaryContainer, shape = RoundedCornerShape(18.dp, 18.dp, 5.dp, 18.dp)) {
                        Text(task.text, Modifier.padding(horizontal = 16.dp, vertical = 12.dp),
                            style = MaterialTheme.typography.bodyMedium.copy(lineBreak = LineBreak.Paragraph),
                            maxLines = 2, overflow = TextOverflow.Ellipsis)
                    }
                    Spacer(Modifier.height(2.dp))
                }
                Surface(onClick = onHistory, modifier = Modifier.fillMaxWidth(), shape = RoundedCornerShape(20.dp),
                    color = cs.surface) {
                    Column(Modifier.padding(horizontal = 17.dp, vertical = 15.dp), verticalArrangement = Arrangement.spacedBy(9.dp)) {
                        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            AgentBadge(task.agent, size = 24.dp)
                            Row(Modifier.weight(1f), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                Text(agentVisual(task.agent).fallbackName, style = MaterialTheme.typography.titleSmall, maxLines = 1,
                                    overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f, fill = false))
                                Text(title, color = if (uncertain) cs.error else cs.onSurfaceVariant, fontSize = 13.sp)
                            }
                            if (running) {
                                val seconds = (state.nowSec - (state.activeSinceSec ?: state.nowSec)).coerceAtLeast(0)
                                Text("${seconds / 60}:${(seconds % 60).toString().padStart(2, '0')}",
                                    color = cs.secondary, fontSize = 13.sp)
                            }
                            Icon(Icons.Outlined.ChevronRight, "查看记录", Modifier.size(18.dp), tint = cs.onSurfaceVariant)
                        }
                        Text(message, style = MaterialTheme.typography.bodyLarge.copy(lineBreak = LineBreak.Paragraph),
                            overflow = TextOverflow.Ellipsis,
                            maxLines = when { conversation && height < 300.dp -> 3; height > 200.dp -> 5; height > 134.dp -> 3; else -> 2 })
                        if (running && task.notes.isNotEmpty()) {
                            Text(task.notes.last(), color = cs.onSurfaceVariant, maxLines = 2, overflow = TextOverflow.Ellipsis,
                                style = MaterialTheme.typography.bodyMedium)
                        }
                        if (running) LinearProgressIndicator(Modifier.fillMaxWidth().height(3.dp),
                            color = cs.secondary, trackColor = cs.secondaryContainer)
                        if (task.state == "stale_unknown") {
                            TextButton(
                                onClick = { vm.acknowledgeStaleTask(task.localId) },
                                contentPadding = PaddingValues(horizontal = 4.dp, vertical = 0.dp),
                            ) { Text("我已在电脑核查", color = cs.secondary) }
                        }
                    }
                }
            }
        }
    }
}

@Composable
internal fun StopNotice(vm: PilotViewModel, state: PilotUiState, onHistory: () -> Unit) {
    val cs = MaterialTheme.colorScheme
    val receipt = state.lastStopReceipt
    val locked = state.status?.estopLocked == true || receipt?.localBlocked == true
    Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).background(cs.errorContainer,
        RoundedCornerShape(22.dp)).padding(18.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Icon(Icons.Outlined.StopCircle, null, tint = cs.error)
            Text(when {
                state.stopPending -> "正在请求急停…"
                locked -> "电脑控制已锁定"
                else -> "急停尚未确认"
            }, style = MaterialTheme.typography.titleMedium, color = cs.onErrorContainer)
        }
        if (!state.stopPending) {
            Text(when {
                receipt?.stopStatus == "partial" -> "仍有外部任务未确认停止，请在电脑上核实。"
                !locked || receipt?.stopStatus == "unconfirmed" -> "请检查网络，并在电脑上核实任务状态。"
                else -> "已暂停本机控制。已转交给其他应用的任务可能仍在运行。"
            }, color = cs.onErrorContainer, style = MaterialTheme.typography.bodyMedium)
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(onClick = if (locked) vm::resumeControl else vm::emergencyStop) {
                    Text(if (locked) "恢复控制" else "重试急停")
                }
                TextButton(onClick = onHistory) { Text("任务记录") }
            }
        }
    }
}

@Composable
internal fun ApprovalPanel(vm: PilotViewModel, state: PilotUiState, item: ConfirmItem) {
    val cs = MaterialTheme.colorScheme
    val needPin = state.status?.pinConfigured == true
    val remain = (item.expiresAt.toLong() - state.nowSec).coerceAtLeast(0L)
    var pin by remember(item.confirmId) { mutableStateOf("") }
    val title = when (item.kind) {
        "freefall" -> "电脑操作待确认"
        "command" -> "高风险操作"
        "mode" -> "允许鼠标和键盘操作？"
        "codex_sandbox" -> "允许完全控制电脑？"
        else -> "需要你确认"
    }
    Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).background(cs.surface, RoundedCornerShape(20.dp))
        .padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Icon(Icons.Outlined.WarningAmber, null, tint = Color(0xFFDA8811))
            Spacer(Modifier.width(9.dp))
            Text(title, Modifier.weight(1f), style = MaterialTheme.typography.titleMedium)
            Text(if (remain > 0L) "剩余 $remain 秒" else "已超时", color = cs.onSurfaceVariant, fontSize = 13.sp)
        }
        if (item.localTaskId != null || item.kind == "freefall") {
            Text(item.localTaskId?.let { "关联任务 #$it" } ?: "未关联任务，请核对操作来源",
                color = cs.onSurfaceVariant, style = MaterialTheme.typography.bodySmall)
        }
        Text(item.summary, style = MaterialTheme.typography.bodyLarge)
        if (needPin) {
            OutlinedTextField(value = pin, onValueChange = { pin = it }, modifier = Modifier.fillMaxWidth(),
                placeholder = { Text("安全密码，拒绝时无需填写", fontSize = 14.sp) }, singleLine = true,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
                visualTransformation = PasswordVisualTransformation(), shape = RoundedCornerShape(14.dp))
        }
        Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            OutlinedButton(onClick = { pin = ""; vm.resolveConfirm(item.confirmId, false, null) },
                modifier = Modifier.weight(1f)) { Text("拒绝") }
            Button(onClick = { vm.resolveConfirm(item.confirmId, true, pin.ifBlank { null }); pin = "" },
                enabled = remain > 0 && (!needPin || pin.isNotBlank()), modifier = Modifier.weight(1f)) { Text("同意执行") }
        }
    }
}

@Composable
internal fun AnswerPanel(vm: PilotViewModel, state: PilotUiState, task: TaskItem, onDefer: () -> Unit) {
    val draft = state.answerDrafts[task.localId].orEmpty()
    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Text("任务 #${task.localId} 等你补充", fontWeight = FontWeight.SemiBold)
        Text(task.question ?: task.text)
        OutlinedTextField(draft, { vm.updateAnswerDraft(task.localId, it) }, modifier = Modifier.fillMaxWidth(),
            placeholder = { Text("输入回答") }, shape = RoundedCornerShape(14.dp), maxLines = 5)
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            TextButton(onClick = onDefer) { Text("稍后回答") }
            Button(onClick = { vm.answerNeedsInput(task.localId) }, enabled = draft.isNotBlank()) { Text("提交回答") }
        }
    }
}
