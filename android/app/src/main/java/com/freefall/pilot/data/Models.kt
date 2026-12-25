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

data class AgentCapabilities(
    val canLaunch: Boolean = false,
    val canSend: Boolean = false,
    val canReadReply: Boolean = false,
    val canSelectModel: Boolean = false,
    val canAttachScreenshot: Boolean = false,
    val canResume: Boolean = false,
    val canStopConfirm: Boolean = false,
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
    val enabled: Boolean = true,
    val installed: Boolean = false,
    val status: String = "ready", // ready | installed_needs_setup | window_relay_ready | installed_launch_only | offline | not_installed | disabled
    val capabilities: AgentCapabilities = AgentCapabilities(),
    val modelName: String? = null,
    val modelSource: String = "app_managed_unknown", // runtime_reported | configured_unconfirmed | app_managed_unknown
    val modelLabel: String = "",
    val aliases: List<String> = emptyList(),
    val lastProbedAt: String = "",
    val custom: Boolean = false,
)

data class OrcaRole(
    val id: String,
    val label: String,
    val description: String,
    val agentId: String,
    val agentName: String,
    val available: Boolean,
    val explicit: Boolean = false,
)

data class SessionSelection(
    val selectedAgent: String = "",
    val shortName: String = "",
    val selectionVersion: Int = 0,
    val requestedModel: String? = null,
    val modelName: String? = null,
    val modelSource: String = "app_managed_unknown",
    val modelLabel: String = "",
    val targetAvailable: Boolean = false,
    val confirmed: Boolean = false,
)

data class AsrCapabilities(
    val pcOfflineAsr: Boolean = false,
    val launcherAsr: Boolean = false,
    val pcAsrReady: Boolean = false,
    val preferredMode: String = "phone_system", // pc_offline | phone_system | text_only
    val label: String = "手机系统识别（可能联网）",
    val hint: String = "",
)

data class IslandStatus(
    val enabled: Boolean = false,
    val followLume: Boolean = true,
    val visible: Boolean = false,
    val phase: String = "idle",
    val title: String = "",
    val subtitle: String = "",
    val lumeDetected: Boolean = false,
    val anchorMode: String = "standalone_top",
    val captureExcluded: Boolean = false,
    val fallbackToTray: Boolean = false,
)

data class VoiceCandidate(
    val id: String,
    val name: String,
)

data class VoiceIntentResolution(
    val kind: String = "normal", // normal | switch_agent | oneshot_delegate | model_request | pc_command | stop_takeover | ambiguous
    val payload: String = "",
    val targetAgent: String? = null,
    val targetName: String? = null,
    val requestedModel: String? = null,
    val changesDefault: Boolean = false,
    val createsTask: Boolean = true,
    val candidates: List<VoiceCandidate> = emptyList(),
    val switchError: String? = null,
)

/** Immutable target snapshot captured the instant the user presses the microphone button. */
data class VoiceRecordingSnapshot(
    val voiceSessionId: String,
    val hostBaseUrl: String,
    val deviceName: String,
    val pcDirect: Boolean,
    val targetAgent: String,
    val replyTargetTask: TaskItem?,
    val requestedModel: String?,
    val selectionVersion: Int,
)

data class MetricSummary(
    val name: String,
    val count: Int = 0,
    val attempts: Int = 0,
    val errors: Int = 0,
    val timeouts: Int = 0,
    val p50Ms: Double? = null,
    val p95Ms: Double? = null,
    val maxMs: Double? = null,
)

data class DiagnosticsSummary(
    val uptimeS: Int = 0,
    val activeQuality: String = "auto",
    val privacyNotice: String = "",
    val metrics: List<MetricSummary> = emptyList(),
    val frameP50Kb: Double? = null,
    val frameP95Kb: Double? = null,
    val streamStalls: Int = 0,
    val streamReconnects: Int = 0,
    val availableAiCount: Int = 0,
    val hasLocalBrain: Boolean = false,
    val asrLabel: String = "",
)

data class ScreenFramePacket(
    val bitmap: Bitmap,
    val seq: Int,
    val qualityGen: Int,
    val tier: String,
    val isSettleCrisp: Boolean = false,
    val encodeMs: Int = 0,
    val captureMs: Int = 0,
    val decodeMs: Int = 0,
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
    val provider: String = "",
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
    val streamQuality: String = "auto",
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
    val lanCandidates: List<String> = emptyList(),
    val vpnCandidates: List<String> = emptyList(),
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
    val roles: List<OrcaRole> = emptyList(),
    val sessionSelection: SessionSelection? = null,
    val asrCapabilities: AsrCapabilities? = null,
    val island: IslandStatus? = null,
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
