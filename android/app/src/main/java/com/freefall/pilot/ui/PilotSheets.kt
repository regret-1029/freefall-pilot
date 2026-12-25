package com.freefall.pilot.ui

import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.rounded.*
import androidx.compose.material.icons.rounded.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.freefall.pilot.BuildConfig
import com.freefall.pilot.data.AgentInfo
import com.freefall.pilot.data.DesktopWindow
import com.freefall.pilot.data.TaskItem
import com.freefall.pilot.data.WakeApp
import com.freefall.pilot.data.isPrivateOrMeshHost
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter

private val groupShape = RoundedCornerShape(18.dp)

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun PilotSheet(
    title: String,
    onDismiss: () -> Unit,
    headerAction: @Composable () -> Unit = {},
    content: LazyListScope.() -> Unit,
) {
    val colors = MaterialTheme.colorScheme
    ModalBottomSheet(
        onDismissRequest = onDismiss,
        sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
        shape = RoundedCornerShape(topStart = 28.dp, topEnd = 28.dp),
        containerColor = colors.background,
        contentColor = colors.onBackground,
        tonalElevation = 0.dp,
        dragHandle = {
            Box(Modifier.padding(top = 10.dp, bottom = 6.dp).size(36.dp, 4.dp)
                .background(colors.onSurfaceVariant.copy(alpha = 0.32f), CircleShape))
        },
    ) {
        Row(
            Modifier.fillMaxWidth().padding(start = 22.dp, end = 10.dp, bottom = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                title, Modifier.weight(1f).semantics { heading() },
                fontSize = 23.sp, lineHeight = 30.sp, fontWeight = FontWeight.Bold,
            )
            headerAction()
            IconButton(onClick = onDismiss) {
                Box(
                    Modifier.size(32.dp).background(colors.surfaceVariant, CircleShape),
                    contentAlignment = Alignment.Center,
                ) {
                    Icon(Icons.Rounded.Close, "关闭", Modifier.size(19.dp), tint = colors.onSurface)
                }
            }
        }
        LazyColumn(
            modifier = Modifier.fillMaxWidth().weight(1f, fill = false).imePadding(),
            contentPadding = PaddingValues(start = 16.dp, end = 16.dp, top = 4.dp, bottom = 24.dp),
            content = content,
        )
    }
}

@Composable
private fun SectionLabel(text: String) {
    Text(
        text, Modifier.padding(start = 6.dp, end = 6.dp, top = 18.dp, bottom = 8.dp).semantics { heading() },
        fontSize = 13.sp, lineHeight = 19.sp, fontWeight = FontWeight.Medium,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
    )
}

@Composable
private fun Hint(text: String, modifier: Modifier = Modifier, color: Color = MaterialTheme.colorScheme.onSurfaceVariant) {
    Text(text, modifier, fontSize = 13.sp, lineHeight = 19.sp, color = color)
}

@Composable
private fun EmptyRows(icon: ImageVector, title: String, detail: String) {
    Column(
        Modifier.fillMaxWidth().padding(horizontal = 18.dp, vertical = 36.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Icon(icon, null, Modifier.size(34.dp), tint = MaterialTheme.colorScheme.onSurfaceVariant)
        Text(title, Modifier.padding(top = 14.dp, bottom = 4.dp), fontSize = 17.sp, fontWeight = FontWeight.SemiBold)
        Hint(detail)
    }
}

@Composable
private fun Group(content: @Composable ColumnScope.() -> Unit) {
    Surface(shape = groupShape, color = MaterialTheme.colorScheme.surface, modifier = Modifier.fillMaxWidth()) {
        Column(content = content)
    }
}

@Composable
private fun Rule(inset: Int = 64) {
    HorizontalDivider(Modifier.padding(start = inset.dp), thickness = 0.5.dp, color = MaterialTheme.colorScheme.outlineVariant)
}

@Composable
private fun SheetRow(
    title: String,
    subtitle: String = "",
    modifier: Modifier = Modifier,
    selected: Boolean = false,
    leading: @Composable () -> Unit = {},
    trailing: @Composable () -> Unit = {},
) {
    val colors = MaterialTheme.colorScheme
    Row(
        Modifier.fillMaxWidth()
            .background(if (selected) colors.secondaryContainer else colors.surface)
            .then(modifier).heightIn(min = 58.dp).padding(horizontal = 15.dp, vertical = 12.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        leading()
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(3.dp)) {
            Text(
                title, color = colors.onSurface, fontSize = 16.sp, lineHeight = 21.sp,
                fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Medium,
                maxLines = 2, overflow = TextOverflow.Ellipsis,
            )
            if (subtitle.isNotBlank()) Hint(subtitle)
        }
        if (selected) Icon(Icons.Rounded.Check, null, Modifier.size(22.dp), tint = colors.secondary)
        else trailing()
    }
}

@Composable
private fun RowIcon(icon: ImageVector) {
    Box(
        Modifier.size(36.dp).background(MaterialTheme.colorScheme.surfaceVariant, RoundedCornerShape(11.dp)),
        contentAlignment = Alignment.Center,
    ) {
        Icon(icon, null, Modifier.size(20.dp), tint = MaterialTheme.colorScheme.primary)
    }
}

@Composable
private fun ToggleRow(icon: ImageVector, title: String, detail: String, checked: Boolean, onToggle: () -> Unit) {
    SheetRow(
        title, detail, Modifier.toggleable(checked, role = Role.Switch) { onToggle() },
        leading = { RowIcon(icon) },
        trailing = {
            Switch(
                checked, onCheckedChange = null,
                colors = SwitchDefaults.colors(
                    checkedTrackColor = MaterialTheme.colorScheme.secondary,
                    checkedThumbColor = MaterialTheme.colorScheme.onSecondary,
                    uncheckedTrackColor = MaterialTheme.colorScheme.surfaceVariant,
                    uncheckedBorderColor = Color.Transparent,
                    uncheckedThumbColor = MaterialTheme.colorScheme.onSurfaceVariant,
                ),
            )
        },
    )
}

@Composable
internal fun AgentPickerSheet(vm: PilotViewModel, state: PilotUiState, onDismiss: () -> Unit) {
    val agents = state.status?.agents.orEmpty()
    val roles = state.status?.roles.orEmpty()
    val current = agents.find { it.id == (state.replyTargetTask?.agent ?: state.selectedAgent) }
    var tab by rememberSaveable { mutableIntStateOf(0) } // 0 = AI 工具中心, 1 = 角色分工
    var editingRoleId by rememberSaveable { mutableStateOf<String?>(null) }
    val colors = MaterialTheme.colorScheme

    PilotSheet(
        title = "AI 工具中心",
        onDismiss = onDismiss,
        headerAction = {
            IconButton(onClick = vm::probeTools, enabled = !state.probingTools) {
                if (state.probingTools) CircularProgressIndicator(Modifier.size(18.dp), strokeWidth = 2.dp)
                else Icon(Icons.Rounded.Refresh, "重新检测本机工具", tint = colors.secondary)
            }
        },
    ) {
        item {
            Row(
                Modifier.fillMaxWidth().padding(bottom = 12.dp)
                    .background(colors.surfaceVariant, RoundedCornerShape(13.dp)).padding(3.dp),
            ) {
                listOf("本机工具" to 0, "角色分工 (Orca)" to 1).forEach { (lbl, idx) ->
                    val sel = tab == idx
                    Box(
                        Modifier.weight(1f).clip(RoundedCornerShape(10.dp))
                            .background(if (sel) colors.surface else Color.Transparent)
                            .clickable { tab = idx; editingRoleId = null }
                            .heightIn(min = 42.dp).padding(horizontal = 8.dp),
                        contentAlignment = Alignment.Center,
                    ) {
                        Text(
                            lbl,
                            fontSize = 14.sp,
                            fontWeight = if (sel) FontWeight.SemiBold else FontWeight.Normal,
                            color = if (sel) colors.secondary else colors.onSurfaceVariant,
                        )
                    }
                }
            }
        }
        if (tab == 0) {
            if (current != null) {
                item {
                    AgentOptions(current, state, vm, onDismiss)
                    SectionLabel("全部已发现与支持的 AI 工具")
                }
            }
            if (agents.isEmpty()) {
                item { EmptyRows(Icons.Rounded.SmartToy, "暂未获取工具列表", "请检查电脑连接后重试") }
            } else {
                val anyAvailable = agents.any { it.available }
                if (!anyAvailable) {
                    item {
                        Surface(
                            shape = groupShape,
                            color = colors.secondaryContainer,
                            modifier = Modifier.fillMaxWidth().padding(bottom = 12.dp),
                        ) {
                            Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                                Text("当前电脑未接入可用 AI 助手", style = MaterialTheme.typography.titleSmall)
                                Hint("无需安装大模型也可正常使用看屏、触控板、键盘与电脑快捷指令；在电脑安装或配置工作目录后点右上角刷新即可接入。")
                            }
                        }
                    }
                }
                item {
                    Group {
                        agents.forEachIndexed { index, agent ->
                            if (index > 0) Rule()
                            val selected = current?.id == agent.id
                            val visual = agentVisual(agent.id)
                            val statusBadge = when (agent.status) {
                                "ready" -> "直连就绪"
                                "window_relay_ready" -> "窗口投递"
                                "installed_needs_setup" -> "待配置"
                                "installed_launch_only" -> "仅打开"
                                "offline" -> "离线"
                                "disabled" -> "已停用"
                                else -> "未安装"
                            }
                            val capChips = buildList {
                                if (agent.capabilities.canReadReply) add("可回传")
                                if (agent.capabilities.canSelectModel) add("可选模型")
                                if (agent.capabilities.canAttachScreenshot) add("可看图")
                                if (agent.capabilities.canStopConfirm) add("可确认急停")
                                if (agent.transport == "window_relay") add("结果看电脑")
                                if (agent.transport == "launch_only") add("仅启动入口")
                            }.joinToString(" · ")
                            val modelPart = agent.modelLabel.ifBlank { "" }
                            val sub = listOf(statusBadge, modelPart, capChips, agent.detail)
                                .filter { it.isNotBlank() }
                                .distinct()
                                .joinToString("\n")
                            SheetRow(
                                agent.name.ifBlank { visual.fallbackName },
                                sub,
                                Modifier.selectable(selected, enabled = agent.available, role = Role.RadioButton) {
                                    if (state.replyTargetTask?.agent?.let { it != agent.id } == true) vm.setReplyTarget(null)
                                    vm.selectAgent(agent.id)
                                    onDismiss()
                                },
                                selected = selected,
                                leading = { AgentBadge(agent.id) },
                                trailing = {
                                    Switch(
                                        checked = agent.enabled,
                                        onCheckedChange = { vm.toggleToolEnabled(agent.id, it) },
                                        colors = SwitchDefaults.colors(
                                            checkedTrackColor = colors.secondary,
                                            checkedThumbColor = colors.onSecondary,
                                        ),
                                    )
                                },
                            )
                        }
                    }
                }
            }
        } else {
            item {
                Hint(
                    "按每台电脑独立保存角色分配。语音说「切到编程助手」或「让文案写一段…」时将优先匹配对应工具。",
                    Modifier.padding(start = 6.dp, end = 6.dp, bottom = 10.dp),
                )
            }
            if (roles.isEmpty()) {
                item { EmptyRows(Icons.Rounded.AutoAwesome, "暂未获取角色配置", "请升级电脑端至 v0.5.0 以上或点右上角刷新") }
            } else {
                item {
                    Group {
                        roles.forEachIndexed { index, role ->
                            if (index > 0) Rule()
                            val expanding = editingRoleId == role.id
                            Column {
                                SheetRow(
                                    title = "${role.label} → ${role.agentName}",
                                    subtitle = role.description + if (!role.available && role.agentId.isNotBlank()) "（当前不可用）" else "",
                                    modifier = Modifier.clickable {
                                        editingRoleId = if (expanding) null else role.id
                                    },
                                    leading = { RowIcon(Icons.Rounded.Tune) },
                                    trailing = {
                                        Icon(
                                            if (expanding) Icons.Rounded.ExpandLess else Icons.Rounded.ExpandMore,
                                            null,
                                            tint = colors.onSurfaceVariant,
                                        )
                                    },
                                )
                                if (expanding) {
                                    Row(
                                        Modifier.fillMaxWidth()
                                            .horizontalScroll(rememberScrollState())
                                            .padding(start = 16.dp, end = 16.dp, bottom = 12.dp),
                                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                                    ) {
                                        val choices = agents.filter { it.enabled && (it.available || it.installed) }
                                        if (choices.isEmpty()) {
                                            Hint("当前电脑暂无可分配的已安装助手")
                                        } else {
                                            choices.forEach { cand ->
                                                FilterChip(
                                                    selected = role.agentId == cand.id,
                                                    onClick = {
                                                        vm.updateRoleMapping(role.id, cand.id)
                                                        editingRoleId = null
                                                    },
                                                    label = { Text(cand.shortName, maxLines = 1) },
                                                )
                                            }
                                            if (role.explicit) {
                                                FilterChip(
                                                    selected = false,
                                                    onClick = {
                                                        vm.updateRoleMapping(role.id, "")
                                                        editingRoleId = null
                                                    },
                                                    label = { Text("恢复自动", maxLines = 1) },
                                                )
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun AgentOptions(agent: AgentInfo, state: PilotUiState, vm: PilotViewModel, onDismiss: () -> Unit) {
    val colors = MaterialTheme.colorScheme
    val isCodex = agent.id == "codex"
    if (!isCodex && agent.id != "freefall") {
        Group {
            if (agent.transport == "window_relay") {
                ToggleRow(
                    Icons.AutoMirrored.Rounded.Send, "核对窗口后自动发送",
                    if (state.autoSendRelay) "发送结果请在电脑上核实" else "仅复制到电脑剪贴板",
                    state.autoSendRelay, vm::toggleAutoSendRelay,
                )
            } else {
                SheetRow(agent.shortName, "直连电脑，指令可能直接操作桌面", leading = { AgentBadge(agent.id) })
            }
        }
        return
    }
    val mode = if (isCodex) agent.sandbox else state.status?.brain?.mode ?: agent.mode
    val modes = if (isCodex) {
        listOf("read-only" to "只读", "workspace-write" to "工作区", "danger-full-access" to "完全控制")
    } else {
        listOf("dry-run" to "演练", "guide" to "引导", "drive" to "实操")
    }
    val blocked = state.status?.highRiskBlocked == true
    Group {
        Text(
            "${agentVisual(agent.id).fallbackName} · ${if (isCodex) "文件权限" else "操作模式"}",
            Modifier.padding(start = 16.dp, end = 16.dp, top = 15.dp),
            fontSize = 15.sp, fontWeight = FontWeight.SemiBold,
        )
        Row(
            Modifier.padding(start = 12.dp, end = 12.dp, top = 12.dp).fillMaxWidth()
                .background(colors.surfaceVariant, RoundedCornerShape(13.dp)).padding(3.dp).selectableGroup(),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            modes.forEach { (value, label) ->
                val selected = mode == value
                val highRisk = value == "danger-full-access" || value == "drive"
                val enabled = !highRisk || !blocked
                Box(
                    Modifier.weight(1f).clip(RoundedCornerShape(10.dp))
                        .background(if (selected) colors.surface else Color.Transparent)
                        .selectable(selected, enabled, role = Role.RadioButton) {
                            if (!selected) {
                                if (isCodex) vm.switchCodexSandbox(value) else vm.switchFreefallMode(value)
                                if (highRisk) onDismiss()
                            }
                        }
                        .heightIn(min = 48.dp).padding(4.dp),
                    contentAlignment = Alignment.Center,
                ) {
                    Text(
                        label, fontSize = 14.sp, lineHeight = 19.sp, textAlign = TextAlign.Center,
                        fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Normal,
                        color = when {
                            highRisk && selected -> colors.error
                            selected -> colors.secondary
                            !enabled -> colors.onSurfaceVariant.copy(alpha = 0.55f)
                            else -> colors.onSurfaceVariant
                        },
                    )
                }
            }
        }
        val explanation = when (mode) {
            "read-only" -> "可读取项目文件，不能写入。"
            "workspace-write" -> "允许在指定工作区内修改文件。"
            "danger-full-access" -> "修改范围可超出工作区，请谨慎操作。"
            "dry-run" -> "仅生成预览，不操作电脑。"
            "guide" -> "查看操作步骤，由你在电脑上执行。"
            "drive" -> "允许助手操作电脑的鼠标和键盘。"
            else -> friendlyModeLabel(mode)
        }
        Hint(
            explanation + if (blocked) " 外网连接已限制高风险模式。" else "",
            Modifier.padding(horizontal = 16.dp, vertical = 12.dp),
        )
        if (isCodex) {
            Rule(16)
            val attachment = state.stagedAttachment
            SheetRow(
                when {
                    state.stagingFrame -> "正在读取画面…"
                    attachment != null -> "已附截图 #${attachment.seq}"
                    else -> "预览并附上截图"
                },
                attachment?.scopeLabel ?: "仅用于下一条消息",
                Modifier.clickable(enabled = !state.stagingFrame) {
                    if (attachment == null) vm.stagePreviewAttachment() else vm.clearStagedAttachment()
                },
                leading = {
                    val bitmap = attachment?.bitmap
                    if (bitmap != null) {
                        Image(
                            bitmap.asImageBitmap(), "已选画面", Modifier.size(48.dp, 36.dp)
                                .clip(RoundedCornerShape(8.dp)), contentScale = ContentScale.Fit,
                        )
                    } else RowIcon(Icons.Rounded.Image)
                },
                trailing = {
                    if (state.stagingFrame) CircularProgressIndicator(Modifier.size(18.dp), strokeWidth = 2.dp)
                    else if (attachment != null) Hint("移除", color = colors.error)
                    else Icon(Icons.Rounded.Add, null, tint = colors.secondary)
                },
            )
        }
    }
}

@Composable
internal fun WindowPickerSheet(
    windows: List<DesktopWindow>,
    currentHwnd: Long?,
    onRefresh: () -> Unit,
    onSelect: (Long?, String?) -> Unit,
    onDismiss: () -> Unit,
) {
    PilotSheet("查看范围", onDismiss, headerAction = {
        IconButton(onClick = onRefresh) {
            Icon(Icons.Rounded.Refresh, "刷新窗口", tint = MaterialTheme.colorScheme.secondary)
        }
    }) {
        item {
            Group {
                SheetRow(
                    "整个桌面", "主显示器和鼠标指针",
                    Modifier.selectable(currentHwnd == null, role = Role.RadioButton) { onSelect(null, "整块电脑屏幕") },
                    selected = currentHwnd == null,
                    leading = { RowIcon(Icons.Rounded.DesktopWindows) },
                )
            }
            SectionLabel("窗口区域")
            Hint("按窗口位置截取桌面，遮挡内容也会入画。窗口最小化或关闭后暂停采集。",
                Modifier.padding(start = 6.dp, end = 6.dp, bottom = 12.dp))
        }
        if (windows.isEmpty()) {
            item { EmptyRows(Icons.Rounded.FilterNone, "暂无窗口", "在电脑打开窗口后，点右上角刷新") }
        }
        itemsIndexed(windows, key = { _, window -> window.hwnd }) { index, window ->
            val top = if (index == 0) 18.dp else 0.dp
            val bottom = if (index == windows.lastIndex) 18.dp else 0.dp
            val selected = window.hwnd == currentHwnd
            val label = window.process.removeSuffix(".exe").ifBlank { "系统窗口" }
            val detail = when {
                window.minimized -> "$label · 已最小化，点按还原"
                window.foreground -> "$label · 当前前台"
                else -> label
            }
            Column(Modifier.clip(RoundedCornerShape(top, top, bottom, bottom)).background(MaterialTheme.colorScheme.surface)) {
                if (index > 0) Rule()
                SheetRow(
                    window.title.ifBlank { "未命名窗口" }, detail,
                    Modifier.selectable(selected, role = Role.RadioButton) { onSelect(window.hwnd, window.title) },
                    selected = selected,
                    leading = { RowIcon(if (window.foreground) Icons.Rounded.WebAsset else Icons.Rounded.FilterNone) },
                )
            }
        }
    }
}

@Composable
internal fun DesktopAppsSheet(
    wakeApps: List<WakeApp>,
    onWake: (String) -> Unit,
    onDismiss: () -> Unit,
) {
    PilotSheet("电脑应用", onDismiss) {
        if (wakeApps.isEmpty()) {
            item { EmptyRows(Icons.Rounded.Apps, "暂未获取应用", "请检查电脑连接后重试") }
        }
        listOf(true, false).forEach { running ->
            val group = wakeApps.filter { it.running == running }
            if (group.isNotEmpty()) {
                item {
                    SectionLabel(if (running) "正在运行" else "其他应用")
                    Group {
                        group.forEachIndexed { index, app ->
                            if (index > 0) Rule()
                            val name = app.shortLabel.ifBlank { app.name }
                            SheetRow(
                                name, when {
                                    !app.running && !app.installed -> "未检测到安装，点按重试"
                                    name != app.name -> app.name
                                    else -> ""
                                },
                                Modifier.clickable { onWake(app.appId) },
                                leading = { AgentBadge(app.appId) },
                                trailing = {
                                    Hint(if (running) "置顶" else "打开", color = MaterialTheme.colorScheme.secondary)
                                },
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
internal fun TaskHistorySheet(
    tasks: List<TaskItem>,
    onFollowUp: (TaskItem) -> Unit,
    onAcknowledge: (TaskItem) -> Unit = {},
    onDismiss: () -> Unit,
) {
    PilotSheet("任务记录", onDismiss) {
        if (tasks.isEmpty()) {
            item { EmptyRows(Icons.Rounded.History, "还没有任务", "发出第一条指令后，可以在这里查看回复") }
        } else {
            item {
                Hint("最近 ${tasks.size} 条", Modifier.padding(start = 6.dp, bottom = 10.dp))
            }
            items(tasks, key = { it.localId }) { task ->
                TaskHistoryCard(task, onFollowUp = { onFollowUp(task) }, onAcknowledge = { onAcknowledge(task) })
                Spacer(Modifier.height(10.dp))
            }
        }
    }
}

private val historyTime = DateTimeFormatter.ofPattern("M月d日 HH:mm")

@Composable
private fun historyStatus(task: TaskItem): Pair<String, Color> {
    val color = MaterialTheme.colorScheme
    return when {
        task.state == "stale_unknown" -> "状态未知，请核查" to color.error
        task.state == "stopped" || task.outcome == "stopped" -> "已停止" to color.onSurfaceVariant
        task.state == "failed" || task.outcome == "error" ->
            (if (task.reply?.contains("防误发") == true) "已拦截误发" else "执行失败") to color.error
        task.outcome == "acknowledged" -> "已人工核查" to color.tertiary
        task.outcome == "copied" -> "已复制，未发送" to color.secondary
        task.outcome == "sent_unconfirmed" -> "已尝试发送，待核实" to color.secondary
        task.outcome == "launch_requested" -> "已请求打开，待核实" to color.secondary
        task.outcome == "previewed" -> "已演练，未操作电脑" to color.secondary
        task.outcome == "needs_input" && !task.answer.isNullOrBlank() -> "已回答" to color.tertiary
        task.outcome == "needs_input" -> "等待回答" to color.secondary
        task.outcome == "completed" -> "已收到回复" to color.tertiary
        task.state == "active" -> "执行中" to color.secondary
        task.state == "queued" -> "排队中" to color.secondary
        task.state == "done" -> "已结束，待核实" to color.onSurfaceVariant
        else -> "待核实" to color.onSurfaceVariant
    }
}

@Composable
internal fun TaskHistoryCard(task: TaskItem, onFollowUp: () -> Unit, onAcknowledge: () -> Unit = {}) {
    var expanded by rememberSaveable(task.localId) { mutableStateOf(false) }
    val colors = MaterialTheme.colorScheme
    val (status, tint) = historyStatus(task)
    val canFollowUp = task.source == "pilot" && !task.sessionId.isNullOrBlank() &&
        task.agent == "codex" && task.state == "done"
    val canAck = task.state == "stale_unknown"
    val time = remember(task.createdTs) {
        runCatching {
            OffsetDateTime.parse(task.createdTs).atZoneSameInstant(ZoneId.systemDefault()).format(historyTime)
        }.getOrNull()
    }
    val preview = listOf(task.staleReason, task.question, task.reply, task.notes.lastOrNull())
        .firstOrNull { !it.isNullOrBlank() }
    val toggle = { expanded = !expanded }
    Group {
        Column(
            Modifier.fillMaxWidth()
                .clickable(onClickLabel = if (expanded) "收起详情" else "查看全文", onClick = toggle)
                .padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                AgentBadge(task.agent, size = 34.dp)
                Column(Modifier.weight(1f)) {
                    Text(
                        agentVisual(task.agent).fallbackName + "  #${task.localId}",
                        style = MaterialTheme.typography.titleSmall,
                    )
                    Hint(listOfNotNull(time, friendlyModeLabel(task.mode).ifBlank { null }).joinToString(" · "))
                }
                Icon(
                    if (expanded) Icons.Rounded.ExpandLess else Icons.Rounded.ExpandMore,
                    null, tint = colors.onSurfaceVariant, modifier = Modifier.size(21.dp),
                )
            }
            if (!expanded) {
                Text(
                    task.text, style = MaterialTheme.typography.bodyLarge,
                    fontWeight = FontWeight.Medium, maxLines = 2, overflow = TextOverflow.Ellipsis,
                )
                if (preview != null) {
                    Text(
                        preview, style = MaterialTheme.typography.bodyMedium, color = colors.onSurfaceVariant,
                        maxLines = 2, overflow = TextOverflow.Ellipsis,
                    )
                }
            }
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(status, style = MaterialTheme.typography.labelMedium, color = tint, modifier = Modifier.weight(1f))
                if (canAck) {
                    TextButton(
                        onClick = onAcknowledge,
                        contentPadding = PaddingValues(horizontal = 8.dp, vertical = 0.dp),
                    ) { Text("我已核查", color = colors.secondary, fontSize = 13.sp) }
                }
                if (!expanded) Hint("查看全文", color = colors.secondary)
            }
        }
        if (expanded) {
            Rule(16)
            SelectionContainer {
                Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(16.dp)) {
                    val origin = when {
                        task.source == "external" -> "电脑端任务"
                        task.parentLocalId != null -> "接续 #${task.parentLocalId}"
                        else -> "我的指令"
                    }
                    HistoryText(origin, task.text)
                    HistoryText("待核实原因", task.staleReason)
                    HistoryText("助手提问", task.question)
                    HistoryText("我的回答", task.answer)
                    HistoryText("回复", task.reply)
                    if (task.notes.isNotEmpty()) HistoryText("执行明细", task.notes.joinToString("\n"))
                }
            }
            Rule(16)
            Row(Modifier.fillMaxWidth().padding(horizontal = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                TextButton(onClick = toggle) { Text("收起", color = colors.onSurfaceVariant) }
                Spacer(Modifier.weight(1f))
                if (canAck) {
                    TextButton(onClick = onAcknowledge, colors = ButtonDefaults.textButtonColors(contentColor = colors.secondary)) {
                        Text("我已在电脑核查")
                    }
                }
                if (canFollowUp) {
                    TextButton(onClick = onFollowUp, colors = ButtonDefaults.textButtonColors(contentColor = colors.secondary)) {
                        Icon(Icons.AutoMirrored.Rounded.Reply, null, Modifier.size(18.dp))
                        Spacer(Modifier.width(6.dp))
                        Text("继续追问")
                    }
                }
            }
        }
    }
}

@Composable
private fun HistoryText(label: String, value: String?) {
    if (value.isNullOrBlank()) return
    Column(verticalArrangement = Arrangement.spacedBy(5.dp)) {
        Hint(label)
        Text(value, style = MaterialTheme.typography.bodyLarge)
    }
}

@Composable
internal fun DiagnosticsSheet(
    state: PilotUiState,
    onRefresh: () -> Unit,
    onDismiss: () -> Unit,
) {
    val d = state.diagnostics
    val colors = MaterialTheme.colorScheme
    PilotSheet(
        title = "延迟与连接诊断",
        onDismiss = onDismiss,
        headerAction = {
            IconButton(onClick = onRefresh, enabled = !state.diagnosticsLoading) {
                if (state.diagnosticsLoading) CircularProgressIndicator(Modifier.size(18.dp), strokeWidth = 2.dp)
                else Icon(Icons.Rounded.Refresh, "刷新诊断", tint = colors.secondary)
            }
        },
    ) {
        if (d == null) {
            item { EmptyRows(Icons.Rounded.Speed, "正在收集诊断数据", "点击右上角刷新查看本机实时耗时分布") }
        } else {
            item {
                Group {
                    SheetRow("当前画质档位", "${state.streamQuality}（实际帧档位：${state.activeFrameTier}）", leading = { RowIcon(Icons.Rounded.HighQuality) })
                    Rule()
                    SheetRow("帧体积（P50 / P95）", "${d.frameP50Kb?.let { "${it} KB" } ?: "-"} / ${d.frameP95Kb?.let { "${it} KB" } ?: "-"}", leading = { RowIcon(Icons.Rounded.DataUsage) })
                    Rule()
                    SheetRow("卡顿 / 重连次数", "停顿 ${d.streamStalls} 次 · 重连 ${d.streamReconnects} 次", leading = { RowIcon(Icons.Rounded.NetworkCheck) })
                    Rule()
                    SheetRow("语音识别能力", d.asrLabel.ifBlank { "未知" }, leading = { RowIcon(Icons.Rounded.Mic) })
                    Rule()
                    SheetRow("本机可用 AI 数量", "${d.availableAiCount} 个（本地视觉模型：${if (d.hasLocalBrain) "在线" else "未启用"}）", leading = { RowIcon(Icons.Rounded.SmartToy) })
                }
                SectionLabel("分段耗时（单调时钟 P50 / P95）")
            }
            if (d.metrics.isEmpty()) {
                item { Hint("暂无采样，操作画面、切换助手或说话后点右上角刷新即可查看。", Modifier.padding(6.dp)) }
            } else {
                item {
                    Group {
                        d.metrics.forEachIndexed { idx, m ->
                            if (idx > 0) Rule()
                            val label = when (m.name) {
                                "capture_ms" -> "电脑抓屏耗时"
                                "encode_ms" -> "JPEG 编码耗时"
                                "screen_rtt_ms" -> "画面往返 RTT"
                                "switch_confirm_ms" -> "助手切换确认"
                                "voice_stop_ms" -> "松手停录打包"
                                "voice_asr_ms" -> "服务端语音识别"
                                "voice_text_ms" -> "松手到出字总耗时"
                                else -> m.name
                            }
                            SheetRow(
                                label,
                                "样本 ${m.count}/${m.attempts} · 错误 ${m.errors} · 超时 ${m.timeouts}",
                                leading = { RowIcon(Icons.Rounded.Timer) },
                                trailing = {
                                    Text(
                                        "${m.p50Ms?.toInt() ?: "-"} / ${m.p95Ms?.toInt() ?: "-"}ms",
                                        fontSize = 13.sp,
                                        fontWeight = FontWeight.SemiBold,
                                        color = colors.secondary,
                                    )
                                },
                            )
                        }
                    }
                }
            }
            if (d.privacyNotice.isNotBlank()) {
                item { Hint(d.privacyNotice, Modifier.padding(top = 12.dp, start = 6.dp, end = 6.dp)) }
            }
        }
    }
}

@Composable
internal fun SettingsDialog(
    state: PilotUiState,
    onDismiss: () -> Unit,
    onToggleVoiceAutoSend: () -> Unit,
    onSaveUrls: (String, String) -> Unit,
    onOpenBatterySettings: () -> Unit,
    onOpenDiagnostics: () -> Unit,
    onToggleIsland: (Boolean) -> Unit,
    onToggleFollowLume: (Boolean) -> Unit,
    onCheckUpdate: () -> Unit,
    onStartUpdate: () -> Unit,
    onUnpair: () -> Unit,
    onToggleTheme: () -> Unit,
) {
    val colors = MaterialTheme.colorScheme
    var lan by rememberSaveable(state.lanUrl) { mutableStateOf(state.lanUrl) }
    var remote by rememberSaveable(state.remoteUrl) { mutableStateOf(state.remoteUrl) }
    var confirmUnpair by rememberSaveable { mutableStateOf(false) }
    var checkUrls by rememberSaveable { mutableStateOf(false) }
    val changed = state.lanUrl != lan.trim().trimEnd('/') || state.remoteUrl != remote.trim().trimEnd('/')
    val lanInvalid = checkUrls && !validAddress(lan, remote = false)
    val remoteInvalid = checkUrls && !validAddress(remote, remote = true)

    PilotSheet("设置", onDismiss) {
        item {
            Group {
                SheetRow(state.deviceName, state.baseUrl, leading = { RowIcon(Icons.Rounded.DesktopWindows) })
            }
            Hint("配对凭据由 Android Keystore 保护。", Modifier.padding(start = 6.dp, top = 8.dp))
        }
        item {
            SectionLabel("使用偏好")
            Group {
                ToggleRow(Icons.Rounded.DarkMode, "深色模式", "", state.darkTheme, onToggleTheme)
                Rule()
                ToggleRow(
                    Icons.Rounded.Mic, "松手即发送",
                    if (state.voiceAutoSend) "语音转成文字后直接发送" else "先核对文字，再手动发送",
                    state.voiceAutoSend, onToggleVoiceAutoSend,
                )
                Rule()
                SheetRow(
                    "后台运行", "打开系统电池设置", Modifier.clickable(onClick = onOpenBatterySettings),
                    leading = { RowIcon(Icons.Rounded.BatteryChargingFull) },
                    trailing = { Icon(Icons.AutoMirrored.Rounded.OpenInNew, null, Modifier.size(19.dp), tint = colors.onSurfaceVariant) },
                )
                Rule()
                SheetRow(
                    "延迟与连接诊断", "查看 P50 / P95 分段耗时、卡顿与本机能力", Modifier.clickable(onClick = onOpenDiagnostics),
                    leading = { RowIcon(Icons.Rounded.Speed) },
                    trailing = { Icon(Icons.Rounded.ChevronRight, null, Modifier.size(19.dp), tint = colors.onSurfaceVariant) },
                )
                val island = state.status?.island
                if (island != null) {
                    Rule()
                    ToggleRow(
                        Icons.Rounded.ViewCompact,
                        "电脑桌面状态条（灵动岛）",
                        if (island.lumeDetected) "已检测到 Lume，独立悬浮不抢焦点" else "无需 Lume 独立运行，不显示正文与隐私",
                        island.enabled,
                        { onToggleIsland(!island.enabled) },
                    )
                    if (island.enabled) {
                        Rule()
                        ToggleRow(
                            Icons.Rounded.Dock,
                            "跟随 Lume 位置",
                            if (island.lumeDetected) "当前贴合 Lume 下方显示" else "未检测到 Lume 时自动顶部居中",
                            island.followLume,
                            { onToggleFollowLume(!island.followLume) },
                        )
                    }
                }
                Rule()
                val upd = state.availableUpdate
                SheetRow(
                    title = if (upd != null) "更新到 v${upd.version}" else "检查应用更新",
                    subtitle = if (upd != null) "电脑端已就绪（${String.format("%.1f", upd.sizeMb)} MB），点击直接下载更新"
                    else "当前 v${BuildConfig.VERSION_NAME} (code ${BuildConfig.VERSION_CODE})",
                    modifier = Modifier.clickable(enabled = !state.updateDownloading) {
                        if (upd != null) onStartUpdate() else onCheckUpdate()
                    },
                    leading = { RowIcon(Icons.Rounded.SystemUpdate) },
                    trailing = {
                        if (state.updateDownloading) {
                            Text("${state.updateProgress}%", fontSize = 13.sp, color = colors.secondary, fontWeight = FontWeight.Bold)
                        } else if (upd != null) {
                            Text("立即更新", fontSize = 13.sp, color = colors.secondary, fontWeight = FontWeight.Bold)
                        } else {
                            Icon(Icons.Rounded.Refresh, null, Modifier.size(19.dp), tint = colors.onSurfaceVariant)
                        }
                    },
                )
            }
        }
        item {
            SectionLabel("备用连接")
            Group {
                AddressField(
                    "局域网地址", "http://192.168.1.10:8790", lan,
                    onChange = { lan = it }, invalid = lanInvalid, isRemote = false,
                )
                Rule(16)
                AddressField(
                    "远程/组网地址（选填）", "http://100.x.x.x:8790 或 https://...", remote,
                    onChange = { remote = it }, invalid = remoteInvalid, isRemote = true,
                )
                Rule(16)
                val focusManager = LocalFocusManager.current
                TextButton(
                    onClick = {
                        checkUrls = true
                        if (validAddress(lan, false) && validAddress(remote, true)) {
                            focusManager.clearFocus()
                            onSaveUrls(lan.trim(), remote.trim())
                            checkUrls = false
                        }
                    },
                    enabled = changed,
                    modifier = Modifier.fillMaxWidth().heightIn(min = 52.dp),
                    colors = ButtonDefaults.textButtonColors(contentColor = colors.secondary),
                ) {
                    Text(if (changed) "保存地址" else "地址已保存")
                }
            }
            Hint("在家自动走局域网 Wi-Fi，外出切 5G 时自动切换远程/组网地址。支持 Tailscale / 蒲公英 / EasyTier 等私网 http://IP:8790（电脑开启组网时会自动同步），公网域名需使用 https://。",
                Modifier.padding(horizontal = 6.dp, vertical = 10.dp))
        }
        item {
            Spacer(Modifier.height(12.dp))
            Surface(
                onClick = { confirmUnpair = true },
                shape = groupShape, color = colors.surface, contentColor = colors.error,
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text(
                    "取消配对", Modifier.padding(16.dp), textAlign = TextAlign.Center,
                    style = MaterialTheme.typography.labelLarge,
                )
            }
            Box(Modifier.fillMaxWidth().padding(top = 20.dp), contentAlignment = Alignment.Center) {
                Hint("掌舵  v${BuildConfig.VERSION_NAME}")
            }
        }
    }
    if (confirmUnpair) {
        AlertDialog(
            onDismissRequest = { confirmUnpair = false },
            containerColor = colors.surface,
            title = { Text("取消与 ${state.deviceName} 的配对？", style = MaterialTheme.typography.titleLarge) },
            text = { Text("这台手机将断开连接，下次使用需要重新扫码。电脑上正在运行的任务会继续。") },
            dismissButton = { TextButton(onClick = { confirmUnpair = false }) { Text("保留配对") } },
            confirmButton = {
                TextButton(onClick = {
                    confirmUnpair = false
                    onUnpair()
                }) { Text("取消配对", color = colors.error) }
            },
        )
    }
}

private fun validAddress(value: String, remote: Boolean): Boolean {
    if (value.isBlank()) return true
    val address = value.trim().toHttpUrlOrNull() ?: return false
    val schemeOk = if (!remote) true else (address.isHttps || isPrivateOrMeshHost(address.host))
    return schemeOk && address.username.isEmpty() && address.password.isEmpty() &&
        address.query == null && address.fragment == null
}

@Composable
private fun AddressField(
    label: String, placeholder: String, value: String, onChange: (String) -> Unit,
    invalid: Boolean, isRemote: Boolean,
) {
    val focus = LocalFocusManager.current
    TextField(
        value = value,
        onValueChange = onChange,
        label = { Text(label) },
        placeholder = { Text(placeholder, style = MaterialTheme.typography.bodyMedium) },
        singleLine = true,
        isError = invalid,
        keyboardOptions = KeyboardOptions(
            keyboardType = KeyboardType.Uri,
            imeAction = if (isRemote) ImeAction.Done else ImeAction.Next,
        ),
        keyboardActions = KeyboardActions(onDone = { focus.clearFocus() }),
        colors = TextFieldDefaults.colors(
            focusedContainerColor = Color.Transparent,
            unfocusedContainerColor = Color.Transparent,
            errorContainerColor = Color.Transparent,
            unfocusedIndicatorColor = Color.Transparent,
            focusedIndicatorColor = MaterialTheme.colorScheme.secondary,
            focusedLabelColor = MaterialTheme.colorScheme.secondary,
        ),
        modifier = Modifier.fillMaxWidth().padding(vertical = 4.dp),
    )
    if (invalid) {
        Hint(
            if (isRemote) "公网域名请用 https://，Tailscale/蒲公英等组网 IP 可填 http://100.x.x.x:8790"
            else "请输入完整的 HTTP 或 HTTPS 服务地址",
            Modifier.padding(start = 16.dp, end = 16.dp, bottom = 10.dp),
            color = MaterialTheme.colorScheme.error,
        )
    }
}
