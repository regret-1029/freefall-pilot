package com.freefall.pilot.ui

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color

object PilotColors {
    val Paper = Color(0xFFF7F6F3)
    val SurfaceLight = Color(0xFFFFFFFF)
    val Ink = Color(0xFF111111)
    val MutedLight = Color(0xFF6B6A66)
    val LineLight = Color(0xFFE5E2DC)

    val BgDark = Color(0xFF0B1220)
    val CardDark = Color(0xFF141D31)
    val InkDark = Color(0xFFF1F5F9)
    val MutedDark = Color(0xFF94A3B8)
    val LineDark = Color(0xFF23304A)

    val Pill = Color(0xFF0B0B0C)
    val LiveCard = Color(0xFF0E1420)
    val Emerald = Color(0xFF10B981)
    val EmeraldGlow = Color(0xFF34D399)
    val Amber = Color(0xFFF59E0B)
    val Azure = Color(0xFF3B82F6)
    val Danger = Color(0xFFEF4444)

    // Distinct, intuitive accent colors for each AI assistant & desktop tool
    val BrandGpt = Color(0xFF10A37F)
    val BrandAntigravity = Color(0xFF6366F1)
    val BrandDeepSeek = Color(0xFF2563EB)
    val BrandWorkBuddy = Color(0xFFF97316)
    val BrandDoubao = Color(0xFFEC4899)
    val BrandFreefall = Color(0xFF0EA5E9)
    val BrandProxy = Color(0xFF8B5CF6)
    val BrandLocal = Color(0xFF64748B)
}

private val LightScheme = lightColorScheme(
    primary = PilotColors.Pill,
    onPrimary = Color.White,
    background = PilotColors.Paper,
    onBackground = PilotColors.Ink,
    surface = PilotColors.SurfaceLight,
    onSurface = PilotColors.Ink,
    surfaceVariant = Color(0xFFEFEDE7),
    onSurfaceVariant = PilotColors.MutedLight,
    outline = PilotColors.LineLight,
    error = PilotColors.Danger,
)

private val DarkScheme = darkColorScheme(
    primary = Color(0xFFF8FAFC),
    onPrimary = PilotColors.Pill,
    background = PilotColors.BgDark,
    onBackground = PilotColors.InkDark,
    surface = PilotColors.CardDark,
    onSurface = PilotColors.InkDark,
    surfaceVariant = Color(0xFF1C2740),
    onSurfaceVariant = PilotColors.MutedDark,
    outline = PilotColors.LineDark,
    error = PilotColors.Danger,
)

@Composable
fun PilotTheme(darkTheme: Boolean, content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = if (darkTheme) DarkScheme else LightScheme,
        content = content,
    )
}
