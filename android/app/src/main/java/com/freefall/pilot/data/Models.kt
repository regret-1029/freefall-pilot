package com.freefall.pilot.data

import android.graphics.Bitmap

data class WakeApp(
    val appId: String,
    val name: String,
    val shortLabel: String,
    val installed: Boolean,
    val running: Boolean,
)

data class DesktopWindow(
    val hwnd: Long,
    val title: String,
    val process: String,
    val minimized: Boolean = false,
    val foreground: Boolean = false,
)

data class AgentInfo(
    val id: String,
    val name: String,
    val shortName: String,
    val roleDesc: String = "",
    val transport: String,
    val available: Boolean,
    val running: Boolean = false,
    val sandbox: String = "workspace-write",
    val mode: String = "dry-run",
    val detail: String = "",
)

data class ConfirmItem(
    val confirmId: String,
    val kind: String, // freefall | command | mode | codex_sandbox
    val localTaskId: Int? = null,
    val summary: String,
    val status: String,
    val expiresAt: Double,
    val countdownS: Int,
)

data class TaskItem(
    val localId: Int,
    val agent: String,
    val sessionId: String?,
    val source: String,
    val parentLocalId: Int?,
    val text: String,
    val mode: String,
    val state: String,
    val outcome: String?,
    val question: String?,
    val reply: String?,
    val notes: List<String>,
    val answer: String?,
    val staleReason: String?,
    val createdTs: String = "",
)

data class BrainStatus(
    val connected: Boolean,
    val mode: String,
    val driveConsent: Boolean,
    val provider: String,
    val label: String,
    val frameSeq: Int,
    val viewportHwnd: Long? = null,
    val viewportTitle: String = "整块电脑屏幕",
    val viewportScope: String = "full_screen",
    val viewportStatus: String = "ok",
    val viewportError: String? = null,
    val streamQuality: String = "native",
    val watchActive: Boolean = false,
)

data class ApkUpdateInfo(
    val available: Boolean = false,
    val version: String = "",
    val versionCode: Int = 0,
    val sizeMb: Double = 0.0,
    val sha256: String = "",
    val buildLabel: String = "",
    val downloadPath: String = "/app.apk",
    val downloadUrls: List<String> = emptyList(),
    val source: String = "pc", // pc | github
)

data class NetworkEndpoints(
    val lanUrl: String = "",
    val remoteUrl: String = "",
    val vpnUrl: String = "",
    val vpnProvider: String = "",
)

data class PilotStatus(
    val deviceName: String,
    val pinConfigured: Boolean,
    val estopLocked: Boolean = false,
    val publicTunnelMode: Boolean,
    val highRiskBlocked: Boolean,
    val brain: BrainStatus,
    val agents: List<AgentInfo>,
    val wakeApps: List<WakeApp>,
    val pendingConfirms: List<ConfirmItem>,
    val apk: ApkUpdateInfo? = null,
    val network: NetworkEndpoints? = null,
)

data class StagedAttachment(
    val token: String,
    val seq: Int,
    val scopeLabel: String,
    val bitmap: Bitmap?,
)

data class StopReceipt(
    val ok: Boolean,
    val localBlocked: Boolean,
    val stopStatus: String, // confirmed | partial | unconfirmed
    val via: String,
    val elapsedMs: Int,
    val unconfirmedCount: Int,
)
