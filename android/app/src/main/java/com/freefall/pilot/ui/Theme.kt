package com.freefall.pilot.ui

import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.*
import androidx.compose.material3.*
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.lerp
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

private val Day = lightColorScheme(
    background = Color(0xFFF7F8FA), onBackground = Color(0xFF151B25),
    surface = Color.White, onSurface = Color(0xFF151B25),
    surfaceVariant = Color(0xFFEBEFF4), onSurfaceVariant = Color(0xFF5B687A),
    primary = Color(0xFF111721), onPrimary = Color.White,
    primaryContainer = Color(0xFFE2EAF6), onPrimaryContainer = Color(0xFF17273D),
    secondary = Color(0xFF145BC4), onSecondary = Color.White,
    secondaryContainer = Color(0xFFE4EEFF), onSecondaryContainer = Color(0xFF113F90),
    tertiary = Color(0xFF00765E), tertiaryContainer = Color(0xFFD7F6EA),
    error = Color(0xFFBC303B), errorContainer = Color(0xFFFFE8EA),
    onErrorContainer = Color(0xFF82212D),
    outline = Color(0xFF9FAABA), outlineVariant = Color(0xFFDDE2E9),
    surfaceTint = Color.Transparent,
)

private val Night = darkColorScheme(
    background = Color(0xFF0E1117), onBackground = Color(0xFFEDF1F7),
    surface = Color(0xFF1A1F28), onSurface = Color(0xFFEDF1F7),
    surfaceVariant = Color(0xFF242C38), onSurfaceVariant = Color(0xFFA7B2C2),
    primary = Color(0xFFF1F5FC), onPrimary = Color(0xFF111721),
    primaryContainer = Color(0xFF293954), onPrimaryContainer = Color(0xFFDCE8FF),
    secondary = Color(0xFF8CB8FF), onSecondary = Color(0xFF062654),
    secondaryContainer = Color(0xFF192F52), onSecondaryContainer = Color(0xFFBBD7FF),
    tertiary = Color(0xFF6FDEC0), tertiaryContainer = Color(0xFF14382F),
    error = Color(0xFFFF9297), errorContainer = Color(0xFF421F28),
    onErrorContainer = Color(0xFFFFC5C9),
    outline = Color(0xFF758295), outlineVariant = Color(0xFF323A47),
    surfaceTint = Color.Transparent,
)

private val PilotType = Typography(
    headlineSmall = TextStyle(fontSize = 24.sp, lineHeight = 32.sp, fontWeight = FontWeight.Bold),
    titleLarge = TextStyle(fontSize = 21.sp, lineHeight = 29.sp, fontWeight = FontWeight.Bold),
    titleMedium = TextStyle(fontSize = 16.sp, lineHeight = 23.sp, fontWeight = FontWeight.SemiBold),
    titleSmall = TextStyle(fontSize = 14.sp, lineHeight = 21.sp, fontWeight = FontWeight.SemiBold),
    bodyLarge = TextStyle(fontSize = 16.sp, lineHeight = 24.sp),
    bodyMedium = TextStyle(fontSize = 14.sp, lineHeight = 21.sp),
    bodySmall = TextStyle(fontSize = 12.sp, lineHeight = 18.sp),
    labelLarge = TextStyle(fontSize = 15.sp, lineHeight = 21.sp, fontWeight = FontWeight.Medium),
    labelMedium = TextStyle(fontSize = 13.sp, lineHeight = 18.sp, fontWeight = FontWeight.Medium),
    labelSmall = TextStyle(fontSize = 11.sp, lineHeight = 16.sp, fontWeight = FontWeight.Medium),
)

@Composable
fun PilotTheme(darkTheme: Boolean = isSystemInDarkTheme(), content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = if (darkTheme) Night else Day,
        typography = PilotType,
        shapes = Shapes(
            small = RoundedCornerShape(12.dp), medium = RoundedCornerShape(16.dp),
            large = RoundedCornerShape(22.dp), extraLarge = RoundedCornerShape(28.dp),
        ),
        content = content,
    )
}

internal data class BrandVisual(
    val icon: ImageVector,
    val color: Color,
    val fallbackName: String,
    val fallbackDesc: String,
    val recommended: Boolean = false,
)

internal fun agentVisual(id: String): BrandVisual = with(Icons.Rounded) {
    when (id.lowercase()) {
        "codex", "chatgpt" -> BrandVisual(Terminal, Color(0xFF147963), "Codex", "看图、写代码、处理工作区文件", true)
        "antigravity" -> BrandVisual(ChangeHistory, Color(0xFF5851CD), "Antigravity", "在电脑上处理开发任务", true)
        "gemini" -> BrandVisual(AutoAwesome, Color(0xFF1A73E8), "Gemini", "转发到 Gemini 桌面端窗口", true)
        "dsh", "deepseek" -> BrandVisual(Waves, Color(0xFF285DCD), "DeepSeek", "转发到电脑上的对话窗口")
        "workbuddy" -> BrandVisual(Workspaces, Color(0xFFAA531B), "WorkBuddy", "转发到办公助手窗口")
        "doubao" -> BrandVisual(Forum, Color(0xFFB63F77), "豆包", "转发到豆包窗口")
        "freefall" -> BrandVisual(TouchApp, Color(0xFF0974A9), "Freefall", "根据当前画面操作鼠标和键盘")
        "ccswitch" -> BrandVisual(Bolt, Color(0xFF7749B9), "云端代理", "模型代理服务")
        "ollama" -> BrandVisual(Memory, Color(0xFF54627A), "本地模型", "电脑上的离线模型")
        else -> BrandVisual(AutoAwesome, Color(0xFF225CC4), id, "AI 助手")
    }
}

@Composable
internal fun AgentBadge(id: String, modifier: Modifier = Modifier, size: Dp = 36.dp) {
    val agent = agentVisual(id)
    val tint = lerp(agent.color, MaterialTheme.colorScheme.onSurface, .14f)
    Surface(modifier.size(size), shape = RoundedCornerShape(30), color = tint) {
        Box(contentAlignment = Alignment.Center) {
            Icon(agent.icon, null, Modifier.size(size * .68f), tint = Color.White)
        }
    }
}

internal fun friendlyModeLabel(mode: String): String = when (mode.lowercase()) {
    "workspace-write" -> "工作区可写"
    "danger-full-access" -> "完全控制"
    "read-only" -> "只读"
    "dry-run" -> "仅演练"
    "guide" -> "操作指引"
    "drive" -> "允许操作电脑"
    "window_relay_send" -> "核对窗口并发送"
    "window_relay_copy" -> "仅复制"
    "conversation_api", "agy_cli" -> "直接连接"
    else -> mode
}
