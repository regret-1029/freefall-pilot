package com.freefall.pilot.net

import com.freefall.pilot.data.PilotCredentialsStore
import com.freefall.pilot.data.StagedAttachment
import kotlinx.coroutines.test.runTest
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.net.ServerSocket
import java.util.concurrent.TimeUnit

private class FakePilotStore : PilotCredentialsStore {
    override var baseUrl: String = ""
        set(value) {
            val clean = value.trim().trimEnd('/')
            field = clean
            if (clean.startsWith("https://") && remoteUrl.isBlank()) remoteUrl = clean
            if (clean.startsWith("http://") && lanUrl.isBlank()) lanUrl = clean
        }
    override var lanUrl: String = ""
        set(value) {
            field = value.trim().trimEnd('/')
        }
    override var remoteUrl: String = ""
        set(value) {
            field = value.trim().trimEnd('/')
        }
    override var extraCandidateUrls: List<String> = emptyList()
    override var deviceToken: String = ""
    override var stopToken: String = ""
    override var deviceName: String = "Windows-PC"

    override fun alternateUrl(): String? {
        val cur = baseUrl
        return listOf(lanUrl, remoteUrl).firstOrNull { it.isNotBlank() && it != cur }
    }
}

class PilotApiTest {
    private lateinit var server: MockWebServer
    private lateinit var store: FakePilotStore
    private lateinit var api: PilotApi

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
        store = FakePilotStore().apply {
            baseUrl = server.url("").toString().trimEnd('/')
            deviceToken = "dev-tok-123"
            stopToken = "stop-tok-999"
        }
        val fastClient = OkHttpClient.Builder()
            .connectTimeout(1, TimeUnit.SECONDS)
            .readTimeout(2, TimeUnit.SECONDS)
            .writeTimeout(2, TimeUnit.SECONDS)
            .build()
        api = PilotApi(store, client = fastClient)
    }

    @After
    fun tearDown() {
        server.shutdown()
    }

    private fun unusedLocalUrl(): String {
        val port = ServerSocket(0).use { it.localPort }
        return "http://127.0.0.1:$port"
    }

    // -- QR Pairing Parser --------------------------------------------------

    @Test
    fun parsePairQr_acceptsLanAndHttpsUrls() {
        val lan = api.parsePairQr("http://192.168.1.10:8790/?invite=abc_123")
        assertEquals("http://192.168.1.10:8790" to "abc_123", lan)

        val remote = api.parsePairQr("https://demo.trycloudflare.com/?foo=1&invite=xyz-789")
        assertEquals("https://demo.trycloudflare.com" to "xyz-789", remote)
    }

    @Test
    fun parsePairQr_rejectsMalformedOrMissingInvite() {
        assertNull(api.parsePairQr("http://192.168.1.10:8790/"))
        assertNull(api.parsePairQr("http://192.168.1.10:8790/?invite="))
        assertNull(api.parsePairQr("ftp://192.168.1.10/?invite=abc"))
        assertNull(api.parsePairQr("not a url"))
    }

    // -- Pairing Flow -------------------------------------------------------

    @Test
    fun pair_storesTokensAndDeviceName() = runTest {
        server.enqueue(
            MockResponse().setResponseCode(200).setBody(
                """
                {
                  "ok": true,
                  "token": "fresh-device-token",
                  "stop_token": "fresh-stop-token",
                  "device_name": "DEV-BOX"
                }
                """.trimIndent(),
            ),
        )
        val url = server.url("").toString().trimEnd('/')
        val res = api.pair(url, "inv-001")
        assertTrue(res.ok)
        assertEquals("DEV-BOX", res.data)
        assertEquals("fresh-device-token", store.deviceToken)
        assertEquals("fresh-stop-token", store.stopToken)
        assertEquals("DEV-BOX", store.deviceName)
        assertEquals(url, store.baseUrl)
        assertEquals(url, store.lanUrl)

        val req = server.takeRequest()
        assertEquals("/api/v1/pair", req.path)
        val reqJson = JSONObject(req.body.readUtf8())
        assertEquals("android", reqJson.getString("client"))
        assertEquals("inv-001", reqJson.getString("invite"))
    }

    // -- Status & Dual-URL Auto-Failover ------------------------------------

    @Test
    fun getStatus_autoFailsOverToAlternateUrlOnNetworkError() = runTest {
        val deadLan = unusedLocalUrl()
        val liveAlt = server.url("").toString().trimEnd('/')
        store.lanUrl = deadLan
        store.remoteUrl = liveAlt
        store.baseUrl = deadLan

        server.enqueue(
            MockResponse().setResponseCode(200).setBody(
                """
                {
                  "ok": true,
                  "device_name": "WORKSTATION",
                  "pin_configured": true,
                  "estop_locked": true,
                  "public_tunnel_mode": true,
                  "high_risk_blocked": true,
                  "brain": {
                    "connected": true,
                    "mode": "dry-run",
                    "drive_consent": false,
                    "provider": "ollama:qwen3-vl:4b",
                    "label": "Idle",
                    "frame_seq": 42,
                    "viewport_hwnd": 12345,
                    "viewport_title": "VS Code",
                    "viewport_scope": "desktop_region",
                    "viewport_status": "paused_unavailable",
                    "viewport_error": "窗口已最小化",
                    "watch_active": false
                  },
                  "agents": [],
                  "wake_apps": [],
                  "pending_confirms": []
                }
                """.trimIndent(),
            ),
        )

        val res = api.getStatus()
        assertTrue("Expected failover to succeed", res.ok)
        assertEquals(liveAlt, store.baseUrl)
        val status = res.data!!
        assertEquals("WORKSTATION", status.deviceName)
        assertTrue(status.pinConfigured)
        assertTrue(status.estopLocked)
        assertEquals("paused_unavailable", status.brain.viewportStatus)
        assertEquals("窗口已最小化", status.brain.viewportError)
        assertEquals(12345L, status.brain.viewportHwnd)
    }

    @Test
    fun getStatus_doesNotFailOverOnHttp401() = runTest {
        val livePrimary = server.url("").toString().trimEnd('/')
        store.lanUrl = livePrimary
        store.remoteUrl = "https://unused-remote.example.com"
        store.baseUrl = livePrimary

        server.enqueue(MockResponse().setResponseCode(401).setBody("""{"detail":"revoked"}"""))
        val res = api.getStatus()
        assertFalse(res.ok)
        assertEquals(401, res.code)
        assertEquals(livePrimary, store.baseUrl)
    }

    // -- Emergency Stop: Confirmed, Honest 503 Partial, and Dual-URL Failover

    @Test
    fun emergencyStop_confirmedReturnsOkAndUsesStopToken() = runTest {
        server.enqueue(
            MockResponse().setResponseCode(200).setBody(
                """
                {
                  "ok": true,
                  "local_blocked": true,
                  "stop_status": "confirmed",
                  "via": "ws_nack+control",
                  "elapsed_ms": 18,
                  "tasks": []
                }
                """.trimIndent(),
            ),
        )
        val res = api.emergencyStop()
        assertTrue(res.ok)
        assertEquals(200, res.code)
        assertEquals("confirmed", res.data?.stopStatus)
        assertEquals(0, res.data?.unconfirmedCount)

        val req = server.takeRequest()
        assertEquals("/api/v1/stop", req.path)
        assertEquals("stop-tok-999", req.getHeader("X-Stop-Token"))
        assertNull(req.getHeader("X-Pilot-Token"))
    }

    @Test
    fun emergencyStop_partial503ReportsHonestUnconfirmedTasks() = runTest {
        server.enqueue(
            MockResponse().setResponseCode(503).setBody(
                """
                {
                  "ok": false,
                  "local_blocked": true,
                  "stop_status": "partial",
                  "via": "local_only_unconfirmed",
                  "elapsed_ms": 210,
                  "tasks": [
                    {"local_id": 7, "agent": "antigravity", "status": "unconfirmed_external"},
                    {"local_id": 8, "agent": "freefall", "status": "stale_unknown"}
                  ]
                }
                """.trimIndent(),
            ),
        )
        val res = api.emergencyStop()
        assertFalse("Partial E-Stop must not claim ok=true", res.ok)
        assertEquals(503, res.code)
        val receipt = res.data
        assertNotNull(receipt)
        assertTrue(receipt!!.localBlocked)
        assertEquals("partial", receipt.stopStatus)
        assertEquals(2, receipt.unconfirmedCount)
    }

    @Test
    fun emergencyStop_failsOverToAlternateUrlWhenPrimaryUnreachable() = runTest {
        val deadLan = unusedLocalUrl()
        val liveRemote = server.url("").toString().trimEnd('/')
        store.lanUrl = deadLan
        store.remoteUrl = liveRemote
        store.baseUrl = deadLan

        server.enqueue(
            MockResponse().setResponseCode(200).setBody(
                """
                {
                  "ok": true,
                  "local_blocked": true,
                  "stop_status": "confirmed",
                  "via": "local_killswitch",
                  "elapsed_ms": 12,
                  "tasks": []
                }
                """.trimIndent(),
            ),
        )

        val res = api.emergencyStop()
        assertTrue("E-Stop must reach PC via alternate URL", res.ok)
        assertEquals("confirmed", res.data?.stopStatus)
        assertEquals(liveRemote, store.baseUrl)
    }

    // -- Task Submission, High-Risk 409 Confirmation, and Stale Acknowledge --

    @Test
    fun submitTask_defaultsToNoScreenshotAndSendsRequestId() = runTest {
        server.enqueue(
            MockResponse().setResponseCode(200).setBody(
                """
                {
                  "ok": true,
                  "task": {
                    "local_id": 12,
                    "agent": "codex",
                    "session_id": null,
                    "source": "pilot",
                    "parent_local_id": null,
                    "text": "check status",
                    "mode": "workspace-write",
                    "state": "active",
                    "outcome": null,
                    "question": null,
                    "reply": null,
                    "notes": [],
                    "answer": null,
                    "stale_reason": null
                  }
                }
                """.trimIndent(),
            ),
        )

        val res = api.submitTask("codex", "check status", stagedAttachment = null, autoSend = true, requestId = "req-42")
        assertTrue(res.ok)
        assertEquals(12, res.data?.localId)

        val req = server.takeRequest()
        val body = JSONObject(req.body.readUtf8())
        assertFalse(body.getBoolean("attach_screenshot"))
        assertFalse(body.has("attachment_frame_token"))
        assertEquals("req-42", body.getString("request_id"))
    }

    @Test
    fun submitTask_withStagedAttachmentSendsTokenAndSeq() = runTest {
        server.enqueue(
            MockResponse().setResponseCode(200).setBody(
                """
                {"ok": true, "task": {"local_id": 13, "agent": "codex", "source": "pilot", "text": "inspect", "mode": "workspace-write", "state": "active", "notes": []}}
                """.trimIndent(),
            ),
        )
        val staged = StagedAttachment(token = "frm_abc", seq = 99, scopeLabel = "整块电脑屏幕", bitmap = null)
        val res = api.submitTask("codex", "inspect", stagedAttachment = staged, autoSend = true, requestId = "req-99")
        assertTrue(res.ok)

        val body = JSONObject(server.takeRequest().body.readUtf8())
        assertTrue(body.getBoolean("attach_screenshot"))
        assertEquals("frm_abc", body.getString("attachment_frame_token"))
        assertEquals(99, body.getInt("attachment_frame_seq"))
    }

    @Test
    fun switchFreefallMode_handles409ConfirmRequired() = runTest {
        server.enqueue(
            MockResponse().setResponseCode(409).setBody(
                """
                {
                  "ok": false,
                  "confirm_required": true,
                  "confirm_id": "mode_123",
                  "summary": "切换 Freefall 至 Drive 实操模式"
                }
                """.trimIndent(),
            ),
        )
        val res = api.switchFreefallMode("drive")
        assertFalse(res.ok)
        assertEquals(409, res.code)
        assertTrue(res.confirmRequired)
        assertTrue(res.message.contains("Drive"))
    }

    @Test
    fun acknowledgeTask_marksStaleTaskVerified() = runTest {
        server.enqueue(
            MockResponse().setResponseCode(200).setBody(
                """
                {
                  "ok": true,
                  "task": {
                    "local_id": 5,
                    "agent": "antigravity",
                    "source": "pilot",
                    "text": "old task",
                    "mode": "原生直连",
                    "state": "done",
                    "outcome": "acknowledged",
                    "stale_reason": null,
                    "notes": ["已人工核查"]
                  }
                }
                """.trimIndent(),
            ),
        )
        val res = api.acknowledgeTask(5, resolution = "verified")
        assertTrue(res.ok)
        assertEquals("done", res.data?.state)
        assertEquals("acknowledged", res.data?.outcome)
        assertNull(res.data?.staleReason)

        val req = server.takeRequest()
        assertEquals("/api/v1/tasks/5/acknowledge", req.path)
        assertEquals("verified", JSONObject(req.body.readUtf8()).getString("resolution"))
    }

    @Test
    fun downloadApk_verifiesSha256AndRejectsTamperedPayload() = runTest {
        val payload = "PK\u0003\u0004FAKE_OTA_APK_BYTES".repeat(64).toByteArray()
        val sha = java.security.MessageDigest.getInstance("SHA-256")
            .digest(payload)
            .joinToString("") { "%02x".format(it) }
        val tmpDir = java.nio.file.Files.createTempDirectory("ffp_ota_test").toFile()
        try {
            // 1. Valid SHA-256 succeeds and writes exact file
            server.enqueue(MockResponse().setResponseCode(200).setBody(okio.Buffer().write(payload)))
            val okTarget = java.io.File(tmpDir, "ok.apk")
            var maxPct = 0
            val okRes = api.downloadApk(okTarget, "/app.apk", expectedSha256 = sha) { pct ->
                if (pct > maxPct) maxPct = pct
            }
            assertTrue(okRes.ok)
            assertEquals(100, maxPct)
            assertTrue(okTarget.exists())
            assertEquals(payload.size.toLong(), okTarget.length())

            // 2. Tampered SHA-256 fails and does not leave target file behind
            server.enqueue(MockResponse().setResponseCode(200).setBody(okio.Buffer().write(payload)))
            val badTarget = java.io.File(tmpDir, "bad.apk")
            val badRes = api.downloadApk(badTarget, "/app.apk", expectedSha256 = "0".repeat(64))
            assertFalse(badRes.ok)
            assertTrue(badRes.message.contains("SHA-256"))
            assertFalse(badTarget.exists())
        } finally {
            tmpDir.deleteRecursively()
        }
    }

    @Test
    fun meshHostHelpersAndFriendlyNetworkDiagnostics() = runTest {
        assertTrue(com.freefall.pilot.data.isCgnatMeshHost("100.88.1.5"))
        assertTrue(com.freefall.pilot.data.isCgnatMeshHost("my-pc.tail123.ts.net"))
        assertFalse(com.freefall.pilot.data.isCgnatMeshHost("100.207.114.46"))
        assertTrue(com.freefall.pilot.data.isPrivateOrMeshHost("100.88.1.5"))
        assertTrue(com.freefall.pilot.data.isPrivateOrMeshHost("192.168.1.20"))
        assertFalse(com.freefall.pilot.data.isPrivateOrMeshHost("example.com"))

        // Cellular carrier source (including China carrier 100.207.x) -> private LAN timeout produces clear Chinese Wi-Fi/Mesh guidance
        val msgCell = api.friendlyNetworkError(
            "http://10.11.225.178:8790",
            java.net.SocketTimeoutException("failed to connect to /10.11.225.178 (port 8790) from /100.207.114.46 (port 32992) after 8000ms"),
        )
        assertTrue(msgCell.contains("4G/5G") && msgCell.contains("Wi-Fi"))

        // Mesh VPN IP timeout explains checking Tailscale/PGY & port 8790
        val msgMesh = api.friendlyNetworkError(
            "http://100.88.1.5:8790",
            java.net.SocketTimeoutException("failed to connect to /100.88.1.5 (port 8790) after 8000ms"),
        )
        assertTrue(msgMesh.contains("Tailscale") && msgMesh.contains("8790"))

        // Pair response auto-syncs remote_url into store for automatic 5G failover
        server.enqueue(
            MockResponse().setResponseCode(200).setBody(
                """
                {
                  "ok": true,
                  "token": "tok-mesh",
                  "stop_token": "stop-mesh",
                  "device_name": "PC-Home",
                  "network": {
                    "lan_url": "http://192.168.1.25:8790",
                    "remote_url": "http://100.88.1.5:8790",
                    "vpn_url": "http://100.88.1.5:8790",
                    "vpn_provider": "tailscale"
                  }
                }
                """.trimIndent(),
            ),
        )
        store.lanUrl = ""
        store.remoteUrl = ""
        val pr = api.pair(server.url("").toString().trimEnd('/'), "inv-mesh")
        assertTrue(pr.ok)
        assertEquals("http://100.88.1.5:8790", store.remoteUrl)
    }

    @Test
    fun transcribeAndExecuteWav_executesInSingleRoundTrip() = runTest {
        server.enqueue(
            MockResponse().setResponseCode(200).setBody(
                """
                {
                  "ok": true,
                  "text": "调大音量",
                  "executed": true,
                  "exec_ok": true,
                  "exec_message": "已调大电脑音量",
                  "elapsed_ms": 148
                }
                """.trimIndent(),
            ),
        )
        val res = api.transcribeAndExecuteWav("RIFFTEST".toByteArray())
        assertTrue(res.ok)
        assertEquals("调大音量", res.data?.transcript)
        assertTrue(res.data?.executed == true)
        assertEquals("已调大电脑音量", res.data?.execMessage)
        assertEquals(148, res.data?.elapsedMs)
        val req = server.takeRequest()
        assertEquals("/api/v1/transcribe?execute=1", req.path)
    }

    @Test
    fun checkCloudRelease_andCloudMirrorDownloadVerifySha256() = runTest {
        val payload = "PK\u0003\u0004GITHUB_CLOUD_APK_BYTES".repeat(64).toByteArray()
        val sha = java.security.MessageDigest.getInstance("SHA-256")
            .digest(payload)
            .joinToString("") { "%02x".format(it) }

        // First mirror returns 502, second mirror returns valid latest.json
        server.enqueue(MockResponse().setResponseCode(502))
        server.enqueue(
            MockResponse().setResponseCode(200).setBody(
                """
                {
                  "version": "0.9.0",
                  "version_code": 99,
                  "apk": {
                    "name": "freefall-pilot.apk",
                    "size_bytes": ${payload.size},
                    "size_mb": 16.5,
                    "sha256": "$sha"
                  }
                }
                """.trimIndent(),
            ),
        )
        val base = server.url("").toString().trimEnd('/')
        val cloudRes = api.checkCloudRelease(
            repo = "regret-1029/freefall-pilot",
            manifestUrls = listOf("$base/m1/latest.json", "$base/m2/latest.json"),
        )
        assertTrue(cloudRes.ok)
        val info = cloudRes.data!!
        assertEquals("0.9.0", info.version)
        assertEquals(99, info.versionCode)
        assertEquals("github", info.source)
        assertEquals(listOf("$base/m2/freefall-pilot.apk"), info.downloadUrls)

        // Download from cloud URL enforces SHA-256
        server.enqueue(MockResponse().setResponseCode(200).setBody(okio.Buffer().write(payload)))
        val tmpDir = java.nio.file.Files.createTempDirectory("ffp_cloud_ota").toFile()
        try {
            val out = java.io.File(tmpDir, "cloud.apk")
            val dl = api.downloadApk(out, expectedSha256 = sha, downloadUrls = info.downloadUrls)
            assertTrue(dl.ok)
            assertEquals(payload.size.toLong(), out.length())
        } finally {
            tmpDir.deleteRecursively()
        }
    }

    @Test
    fun orcaSelectAgent_resolveVoiceIntent_andDiagnostics() = runTest {
        // 1. Server-confirmed agent selection
        server.enqueue(
            MockResponse().setResponseCode(200).setBody(
                """
                {
                  "ok": true,
                  "selection": {
                    "selected_agent": "codex",
                    "short_name": "Codex",
                    "selection_version": 4,
                    "model_name": "gpt-5.4",
                    "model_source": "runtime_reported",
                    "model_label": "本次使用 gpt-5.4",
                    "target_available": true,
                    "confirmed": true
                  }
                }
                """.trimIndent(),
            ),
        )
        val sel = api.selectAgent("codex")
        assertTrue(sel.ok)
        assertEquals(4, sel.data?.selectionVersion)
        assertEquals("本次使用 gpt-5.4", sel.data?.modelLabel)

        // 2. Older PC returns 404 -> caller detects code == 404 cleanly
        server.enqueue(MockResponse().setResponseCode(404).setBody("""{"detail":"Not Found"}"""))
        val legacy = api.selectAgent("codex")
        assertFalse(legacy.ok)
        assertEquals(404, legacy.code)

        // 3. Voice intent resolve (one-shot delegation)
        server.enqueue(
            MockResponse().setResponseCode(200).setBody(
                """
                {
                  "ok": true,
                  "intent": {
                    "kind": "oneshot_delegate",
                    "payload": "润色这段文字",
                    "target_agent": "doubao",
                    "target_name": "豆包",
                    "changes_default": false,
                    "creates_task": true
                  }
                }
                """.trimIndent(),
            ),
        )
        val vr = api.resolveVoiceIntent("让豆包帮我润色这段文字", applySwitch = true)
        assertTrue(vr.ok)
        assertEquals("oneshot_delegate", vr.data?.first?.kind)
        assertEquals("doubao", vr.data?.first?.targetAgent)
        assertEquals("润色这段文字", vr.data?.first?.payload)

        // 4. Privacy-safe diagnostics summary
        server.enqueue(
            MockResponse().setResponseCode(200).setBody(
                """
                {
                  "ok": true,
                  "telemetry": {
                    "uptime_s": 120,
                    "active_quality": "auto",
                    "privacy_notice": "仅记录耗时",
                    "frame_size": {"p50_kb": 62.5, "p95_kb": 110.0},
                    "counters": {"stream_stalls": 0, "stream_reconnects": 1},
                    "metrics": {
                      "capture_ms": {"count": 10, "attempts": 10, "errors": 0, "timeouts": 0, "p50_ms": 48.0, "p95_ms": 62.0}
                    }
                  },
                  "host_capabilities": {"available_ai_count": 2, "has_local_llm_brain": false, "asr": {"label": "本机离线识别"}}
                }
                """.trimIndent(),
            ),
        )
        val diag = api.getDiagnostics()
        assertTrue(diag.ok)
        assertEquals(62.5, diag.data?.frameP50Kb ?: 0.0, 0.01)
        assertEquals(1, diag.data?.streamReconnects)
        assertEquals(2, diag.data?.availableAiCount)
        assertEquals("本机离线识别", diag.data?.asrLabel)

        // 5. Typing 127.0.0.1:8790 into phone pairing immediately explains PC-only loopback rule
        val loopRes = api.pair("http://127.0.0.1:8790", "inv-loop")
        assertFalse(loopRes.ok)
        assertTrue(loopRes.message.contains("127.0.0.1") && loopRes.message.contains("电脑浏览器"))
    }

    @Test
    fun pairAndStatus_pgy172VpnDoesNotPoisonLanUrlAndRefreshesDhcpIp() = runTest {
        // Simulates pairing over PGY VPN (172.16.x.x) where PC advertises BOTH real LAN and PGY VPN
        server.enqueue(
            MockResponse().setResponseCode(200).setBody(
                """
                {
                  "ok": true,
                  "token": "pgy-tok-001",
                  "stop_token": "stop-001",
                  "device_name": "HOME-PC",
                  "network": {
                    "lan_url": "http://192.168.10.22:8790",
                    "vpn_url": "http://172.16.10.20:8790",
                    "remote_url": "http://172.16.10.20:8790",
                    "vpn_provider": "pgy",
                    "lan_candidates": ["http://192.168.10.22:8790", "http://192.168.10.23:8790"],
                    "vpn_candidates": ["http://172.16.10.20:8790"]
                  }
                }
                """.trimIndent(),
            ),
        )
        val url = server.url("").toString().trimEnd('/')
        val pairRes = api.pair(url, "inv-pgy")
        assertTrue(pairRes.ok)
        assertEquals("http://192.168.10.22:8790", store.lanUrl)
        assertEquals("http://172.16.10.20:8790", store.remoteUrl)
        assertTrue(store.extraCandidateUrls.contains("http://192.168.10.23:8790"))

        // Later, PC DHCP changes LAN IP to 192.168.10.55 -> status sync refreshes lanUrl automatically
        server.enqueue(
            MockResponse().setResponseCode(200).setBody(
                """
                {
                  "ok": true,
                  "device_name": "HOME-PC",
                  "pin_configured": false,
                  "public_tunnel_mode": false,
                  "high_risk_blocked": false,
                  "brain": {"connected": false, "mode": "dry-run", "drive_consent": false, "provider": "", "label": "", "frame_seq": 0},
                  "agents": [],
                  "wake_apps": [],
                  "pending_confirms": [],
                  "network": {
                    "lan_url": "http://192.168.10.55:8790",
                    "vpn_url": "http://172.16.10.21:8790",
                    "remote_url": "http://172.16.10.21:8790",
                    "vpn_provider": "pgy"
                  }
                }
                """.trimIndent(),
            ),
        )
        store.baseUrl = url
        val st = api.getStatus()
        assertTrue(st.ok)
        assertEquals("http://192.168.10.55:8790", store.lanUrl)
        assertEquals("http://172.16.10.21:8790", store.remoteUrl)
    }

    @Test
    fun getStatus_forceProbeAllPrefersLiveLanOverLiveVpnAndExplainsPgyTimeout() = runTest {
        val vpnServer = MockWebServer()
        vpnServer.start()
        try {
            val lanUrl = server.url("").toString().trimEnd('/')
            val vpnUrl = vpnServer.url("").toString().trimEnd('/')
            store.lanUrl = lanUrl
            store.remoteUrl = vpnUrl
            store.baseUrl = vpnUrl // Currently stuck on VPN while back home on Wi-Fi!

            val okBody = """
                {
                  "ok": true,
                  "device_name": "HOME-PC",
                  "pin_configured": false,
                  "public_tunnel_mode": false,
                  "high_risk_blocked": false,
                  "brain": {"connected": true, "mode": "dry-run", "drive_consent": false, "provider": "", "label": "", "frame_seq": 1},
                  "agents": [],
                  "wake_apps": [],
                  "pending_confirms": []
                }
            """.trimIndent()
            server.enqueue(MockResponse().setResponseCode(200).setBody(okBody))
            vpnServer.enqueue(MockResponse().setResponseCode(200).setBody(okBody))

            val res = api.getStatus(forceProbeAll = true)
            assertTrue(res.ok)
            assertEquals("Home Wi-Fi LAN should beat VPN head-start", lanUrl, store.baseUrl)

            // Verify PGY 172.16.x.x timeout produces actionable VPN hint
            val pgyErr = api.friendlyNetworkError("http://172.16.10.20:8790", java.net.SocketTimeoutException("failed to connect to /172.16.10.20 (port 8790)"))
            assertTrue("Expected PGY/VPN hint, got: $pgyErr", pgyErr.contains("蒲公英") || pgyErr.contains("组网"))
        } finally {
            vpnServer.shutdown()
        }
    }

    @Test
    fun discoverVerifiedLanUrls_verifiesHmacProofAndRejectsSpoofedReplies() = runTest {
        val token = "my-secret-android-token-999"
        val digest = java.security.MessageDigest.getInstance("SHA-256").digest(token.toByteArray(Charsets.UTF_8))
        val tokenHash = digest.joinToString("") { "%02x".format(it) }

        val sock = java.net.DatagramSocket(0, java.net.InetAddress.getByName("127.0.0.1"))
        val udpPort = sock.localPort
        val responderThread = Thread {
            try {
                sock.soTimeout = 2000
                val buf = ByteArray(1024)
                val pkt = java.net.DatagramPacket(buf, buf.size)
                sock.receive(pkt)
                val req = JSONObject(String(pkt.data, pkt.offset, pkt.length, Charsets.UTF_8))
                val nonce = req.getString("nonce")
                // First send a spoofed reply with wrong proof (must be ignored)
                val spoof = JSONObject()
                    .put("ok", true)
                    .put("op", "discover_reply")
                    .put("nonce", nonce)
                    .put("port", 8790)
                    .put("lan_url", "http://192.168.99.99:8790")
                    .put("proofs", org.json.JSONArray().put("00000000000000000000000000000000"))
                    .toString().toByteArray(Charsets.UTF_8)
                sock.send(java.net.DatagramPacket(spoof, spoof.size, pkt.address, pkt.port))
                // Then send the genuine HMAC-signed reply
                val realProof = api.computeDiscoveryProof(tokenHash, nonce, 8790)
                val legit = JSONObject()
                    .put("ok", true)
                    .put("op", "discover_reply")
                    .put("nonce", nonce)
                    .put("port", 8790)
                    .put("lan_url", "http://192.168.10.88:8790")
                    .put("proofs", org.json.JSONArray().put(realProof))
                    .toString().toByteArray(Charsets.UTF_8)
                sock.send(java.net.DatagramPacket(legit, legit.size, pkt.address, pkt.port))
            } catch (_: Exception) {
            } finally {
                sock.close()
            }
        }
        responderThread.start()
        val found = api.discoverVerifiedLanUrls(
            deviceToken = token,
            httpPort = 8790,
            udpPort = udpPort,
            broadcastAddress = "127.0.0.1",
            timeoutMs = 1500,
        )
        responderThread.join(2000)
        assertTrue("Expected verified LAN URL, got $found", found.contains("http://192.168.10.88:8790"))
        assertFalse("Spoofed URL must be rejected", found.contains("http://192.168.99.99:8790"))
    }
}
