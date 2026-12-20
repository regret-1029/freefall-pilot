package com.freefall.pilot.data

data class WakeApp(
    val appId: String,
    val name: String,
    val shortLabel: String,
    val installed: Boolean,
    val running: Boolean,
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
)

data class BrainStatus(
    val connected: Boolean,
    val mode: String,
    val driveConsent: Boolean,
    val provider: String,
    val label: String,
    val frameSeq: Int,
)

data class PilotStatus(
    val deviceName: String,
    val pinConfigured: Boolean,
    val publicTunnelMode: Boolean,
    val highRiskBlocked: Boolean,
    val brain: BrainStatus,
    val agents: List<AgentInfo>,
    val wakeApps: List<WakeApp>,
    val pendingConfirms: List<ConfirmItem>,
)
