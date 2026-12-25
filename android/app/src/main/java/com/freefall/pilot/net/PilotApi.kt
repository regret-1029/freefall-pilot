package com.freefall.pilot.net

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.os.Build
import com.freefall.pilot.BuildConfig
import com.freefall.pilot.data.*
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.cancelChildren
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.*
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.sse.EventSource
import okhttp3.sse.EventSourceListener
import okhttp3.sse.EventSources
import okio.ByteString
import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedInputStream
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.FileOutputStream
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.URI
import java.net.URLDecoder
import java.net.URLEncoder
import java.security.MessageDigest
import java.util.UUID
import java.util.concurrent.TimeUnit
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

data class VoiceCommandResult(
    val transcript: String,
    val executed: Boolean,
    val execOk: Boolean,
    val execMessage: String,
    val confirmRequired: Boolean = false,
    val asrUnavailable: Boolean = false,
    val elapsedMs: Int = 0,
)

data class ApiResult<T>(
    val ok: Boolean,
    val code: Int,
    val data: T? = null,
    val message: String = "",
    val confirmRequired: Boolean = false,
)

class PilotApi(
    private val store: PilotCredentialsStore,
    private val client: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(8, TimeUnit.SECONDS)
        .readTimeout(25, TimeUnit.SECONDS)
        .writeTimeout(20, TimeUnit.SECONDS)
        .build(),
) {
    private val jsonMedia = "application/json; charset=utf-8".toMediaType()
    private val wavMedia = "audio/wav".toMediaType()

    private val streamClient: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(5, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.SECONDS)
        .pingInterval(15, TimeUnit.SECONDS)
        .build()

    /** Fast endpoint probe client so dead LAN/VPN IPs fail in ~2.5s instead of blocking 8-16s. */
    private val probeClient: OkHttpClient = client.newBuilder()
        .connectTimeout(2500, TimeUnit.MILLISECONDS)
        .readTimeout(3500, TimeUnit.MILLISECONDS)
        .writeTimeout(2500, TimeUnit.MILLISECONDS)
        .build()

    private fun reqBuilder(path: String, baseUrlOverride: String? = null): Request.Builder {
        val base = (baseUrlOverride ?: store.baseUrl).trimEnd('/')
        return Request.Builder()
            .url("$base$path")
            .header("X-Pilot-Token", store.deviceToken)
    }

    /** Translate raw socket/timeout exceptions into actionable Chinese network diagnostics. */
    fun friendlyNetworkError(targetBaseUrl: String, err: Throwable): String {
        val raw = (err.message ?: err.javaClass.simpleName).trim()
        val low = raw.lowercase()
        val cleanTarget = targetBaseUrl.trim().trimEnd('/')
        val targetHost = runCatching { URI(cleanTarget).host }.getOrNull().orEmpty()
        val isStoredVpn = cleanTarget.isNotBlank() &&
            cleanTarget == store.remoteUrl &&
            store.remoteUrl != store.lanUrl &&
            !cleanTarget.startsWith("https://")
        val targetIsMesh = targetHost.isNotBlank() && (isCgnatMeshHost(targetHost) || isStoredVpn || isRfc1918ClassBHost(targetHost))
        val targetIsLan = targetHost.isNotBlank() && isPrivateOrMeshHost(targetHost) && !targetIsMesh
        val fromCellularCgnat = Regex("""from\s+/100\.\d{1,3}\.""").containsMatchIn(low)

        return when {
            low.contains("econnrefused") || low.contains("connection refused") ->
                "电脑拒绝连接（8790 端口未启动）：请确认电脑上的掌舵程序正在运行"
            (low.contains("failed to connect") || low.contains("timed out") || low.contains("timeout")) && targetIsLan && fromCellularCgnat ->
                "检测到手机正使用 4G/5G 流量，无法直连电脑内网（$targetHost）：请先连上与电脑同一个 Wi-Fi；若想用 5G 远程连，请在电脑和手机同时开启 Tailscale / 蒲公英 异地组网"
            (low.contains("failed to connect") || low.contains("timed out") || low.contains("timeout")) && targetIsMesh ->
                "连接组网/蒲公英地址（$targetHost）超时：请确认①手机与电脑的蒲公英/Tailscale 已同时开启，②若在家可切回与电脑同一 Wi-Fi，③电脑防火墙已放行 8790 端口且未让代理 TUN 劫持组网路由"
            (low.contains("failed to connect") || low.contains("timed out") || low.contains("timeout")) && targetIsLan ->
                "连接电脑内网（$targetHost）超时：请确认①手机与电脑连在同一个 Wi-Fi，②电脑 Windows 防火墙已放行 8790 端口，③电脑未开启代理软件 TUN 模式或校园网 AP 隔离"
            low.contains("unable to resolve host") || low.contains("unknownhost") ->
                "无法解析电脑地址（$targetHost）：请检查手机网络或远程地址是否正确"
            low.contains("ssl") || low.contains("handshake") ->
                "HTTPS 安全连接失败：若使用 Tailscale/蒲公英 IP，请改用 http://地址:8790"
            else -> "连接失败：$raw"
        }
    }

    /** Parse scanned QR link like `http://192.168.1.10:8790/?invite=xxxx` */
    fun parsePairQr(raw: String): Pair<String, String>? {
        val trimmed = raw.trim()
        val uri = runCatching { URI(trimmed) }.getOrNull() ?: return null
        val scheme = uri.scheme?.lowercase() ?: return null
        if (scheme != "http" && scheme != "https") return null
        val host = uri.host ?: return null
        val portPart = if (uri.port != -1) ":${uri.port}" else ""
        val query = uri.rawQuery ?: return null
        val invite = query.split("&")
            .mapNotNull { kv ->
                val idx = kv.indexOf('=')
                if (idx <= 0) null
                else URLDecoder.decode(kv.substring(0, idx), "UTF-8") to URLDecoder.decode(kv.substring(idx + 1), "UTF-8")
            }
            .firstOrNull { it.first == "invite" }
            ?.second
            ?.trim()
            .orEmpty()
        if (invite.isBlank()) return null
        return "$scheme://$host$portPart" to invite
    }

    suspend fun pair(baseUrl: String, invite: String): ApiResult<String> = withContext(Dispatchers.IO) {
        val cleanBase = baseUrl.trim().trimEnd('/')
        val hostLower = runCatching { URI(cleanBase).host?.lowercase().orEmpty() }.getOrDefault("")
        // Allow localhost only when running unit tests against non-8790 MockWebServer; guide real users off 127.0.0.1:8790
        val portNum = runCatching { URI(cleanBase).port }.getOrDefault(-1)
        if ((hostLower == "127.0.0.1" || hostLower == "localhost") && portNum == 8790) {
            return@withContext ApiResult(
                false,
                0,
                message = "127.0.0.1:8790 仅供电脑浏览器打开配对页，手机无法连接；请扫描二维码或填写电脑的局域网/组网地址（如 http://192.168.x.x:8790）",
            )
        }
        val deviceLabel = listOfNotNull(Build.MANUFACTURER, Build.MODEL)
            .joinToString(" ")
            .trim()
            .ifBlank { "Android" }
        val body = JSONObject()
            .put("invite", invite.trim())
            .put("device_name", deviceLabel)
            .put("client", "android")
        val req = Request.Builder()
            .url("$cleanBase/api/v1/pair")
            .post(body.toString().toRequestBody(jsonMedia))
            .build()
        runCatching {
            client.newCall(req).execute().use { resp ->
                val text = resp.body?.string().orEmpty()
                val obj = runCatching { JSONObject(text) }.getOrNull()
                if (!resp.isSuccessful || obj == null || !obj.optBoolean("ok")) {
                    val detail = obj?.optString("detail").orEmpty().ifBlank { "配对失败 (HTTP ${resp.code})" }
                    return@withContext ApiResult(false, resp.code, message = detail)
                }
                val token = obj.optString("token")
                val stopToken = obj.optString("stop_token")
                val pcName = obj.optString("device_name", "Windows-PC")
                if (token.isBlank()) {
                    return@withContext ApiResult(false, resp.code, message = "服务端未返回 Android 设备令牌，请升级 PC 端 pilot")
                }
                val netObj = obj.optJSONObject("network")
                val netInfo = parseNetworkEndpoints(netObj)
                if (netInfo != null) {
                    applyAuthoritativeEndpoints(netInfo, connectedUrl = cleanBase)
                } else {
                    if (cleanBase.startsWith("https://") || isCgnatMeshUrl(cleanBase)) {
                        store.remoteUrl = cleanBase
                    } else {
                        store.lanUrl = cleanBase
                    }
                }
                store.baseUrl = cleanBase
                store.deviceToken = token
                store.stopToken = stopToken
                store.deviceName = pcName
                ApiResult(true, resp.code, data = pcName, message = "已配对 $pcName")
            }
        }.getOrElse { ApiResult(false, 0, message = friendlyNetworkError(cleanBase, it)) }
    }

    private fun parseNetworkEndpoints(netObj: JSONObject?): NetworkEndpoints? {
        if (netObj == null) return null
        fun arrToList(arr: JSONArray?): List<String> =
            if (arr == null) emptyList()
            else (0 until arr.length()).mapNotNull { i ->
                arr.optString(i, "").trim().trimEnd('/').takeIf { it.isNotBlank() }
            }.distinct()
        return NetworkEndpoints(
            lanUrl = netObj.optString("lan_url", "").trim().trimEnd('/'),
            remoteUrl = netObj.optString("remote_url", "").trim().trimEnd('/'),
            vpnUrl = netObj.optString("vpn_url", "").trim().trimEnd('/'),
            vpnProvider = netObj.optString("vpn_provider", ""),
            lanCandidates = arrToList(netObj.optJSONArray("lan_candidates")),
            vpnCandidates = arrToList(netObj.optJSONArray("vpn_candidates")),
        )
    }

    /**
     * Authoritatively sync PC-advertised LAN + VPN/Remote endpoints into store.
     * Fixes PGY (172.16.x.x) poisoning lanUrl and keeps DHCP/VPN IP changes fresh automatically.
     */
    private fun applyAuthoritativeEndpoints(net: NetworkEndpoints, connectedUrl: String = "") {
        val srvLan = net.lanUrl
        val srvRemote = net.remoteUrl
        val srvVpn = net.vpnUrl
        val knownVpnSet = (listOf(srvVpn, srvRemote) + net.vpnCandidates).filter { it.isNotBlank() }.toSet()

        if (srvLan.isNotBlank() && srvLan !in knownVpnSet) {
            // Always refresh lanUrl to heal DHCP IP changes and repair any previous VPN-in-lanUrl mixup
            if (store.lanUrl != srvLan) {
                store.lanUrl = srvLan
            }
        } else if (connectedUrl.isNotBlank() &&
            !connectedUrl.startsWith("https://") &&
            !isCgnatMeshUrl(connectedUrl) &&
            connectedUrl !in knownVpnSet &&
            store.lanUrl.isBlank()
        ) {
            store.lanUrl = connectedUrl
        }

        if (srvRemote.isNotBlank()) {
            val curRemote = store.remoteUrl
            val preserveManualHttps = curRemote.startsWith("https://") && !srvRemote.startsWith("https://")
            if (!preserveManualHttps && curRemote != srvRemote) {
                store.remoteUrl = srvRemote
            }
        } else if (connectedUrl.isNotBlank() && (connectedUrl.startsWith("https://") || isCgnatMeshUrl(connectedUrl))) {
            if (store.remoteUrl.isBlank()) store.remoteUrl = connectedUrl
        }

        // If lanUrl was previously poisoned with the VPN IP and server gave no LAN IP, clear the duplicate
        if (store.lanUrl.isNotBlank() && store.lanUrl == store.remoteUrl && store.lanUrl in knownVpnSet && srvLan.isBlank()) {
            store.lanUrl = ""
        }

        val extras = (net.lanCandidates + net.vpnCandidates)
            .map { it.trim().trimEnd('/') }
            .filter { it.isNotBlank() && it != store.lanUrl && it != store.remoteUrl }
            .distinct()
        store.extraCandidateUrls = extras
    }

    private fun isLanPreferredUrl(url: String): Boolean {
        val clean = url.trim().trimEnd('/')
        if (clean.isBlank() || clean.startsWith("https://") || isCgnatMeshUrl(clean)) return false
        if (clean == store.lanUrl && clean != store.remoteUrl) return true
        if (clean == store.remoteUrl) return false
        val host = runCatching { URI(clean).host }.getOrNull().orEmpty()
        return host.isNotBlank() && !isRfc1918ClassBHost(host) && isPrivateOrMeshHost(host)
    }

    suspend fun getStatus(forceProbeAll: Boolean = false): ApiResult<PilotStatus> {
        val current = store.baseUrl.trim().trimEnd('/')
        val candidates = store.allCandidateUrls()
        if (!forceProbeAll && current.isNotBlank()) {
            val first = fetchStatusOnce(current, httpClient = probeClient)
            if (first.ok || first.code != 0) return first
            val others = candidates.filter { it != current }
            if (others.isNotEmpty()) {
                val raced = raceStatusCandidates(others)
                if (raced != null) return raced
            }
            val healed = tryLanDiscoveryFailover()
            return healed ?: first
        }
        if (candidates.isEmpty()) {
            return ApiResult(false, 0, message = "尚未配置电脑地址，请重新扫码配对")
        }
        val raced = raceStatusCandidates(candidates)
        if (raced != null && (raced.ok || raced.code != 0)) return raced
        val healed = tryLanDiscoveryFailover()
        if (healed != null) return healed
        return raced ?: ApiResult(false, 0, message = "连接电脑失败，请检查电脑服务与网络")
    }

    /**
     * Probe all candidate URLs concurrently with a 220ms head start for LAN addresses so:
     * - Home Wi-Fi always wins over PGY/Tailscale VPN in ~15-50ms;
     * - Away on 5G + VPN switches to VPN in ~250-350ms instead of waiting 8-16s for dead LAN timeout!
     */
    private suspend fun raceStatusCandidates(candidates: List<String>): ApiResult<PilotStatus>? {
        val unique = candidates.map { it.trim().trimEnd('/') }.filter { it.isNotBlank() }.distinct()
        if (unique.isEmpty()) return null
        if (unique.size == 1) {
            val only = unique.first()
            val res = fetchStatusOnce(only, httpClient = probeClient)
            if (res.ok && store.baseUrl != only) store.baseUrl = only
            return res
        }
        val hasLan = unique.any { isLanPreferredUrl(it) }
        return coroutineScope {
            val results = Channel<Pair<String, ApiResult<PilotStatus>>>(unique.size)
            val jobs = unique.map { url ->
                val delayMs = if (hasLan && !isLanPreferredUrl(url)) 220L else 0L
                launch(Dispatchers.IO) {
                    if (delayMs > 0L) delay(delayMs)
                    val res = fetchStatusOnce(url, httpClient = probeClient)
                    results.trySend(url to res)
                }
            }
            var bestFailure: ApiResult<PilotStatus>? = null
            var winner: ApiResult<PilotStatus>? = null
            try {
                for (i in unique.indices) {
                    val (url, res) = results.receive()
                    if (res.ok) {
                        if (store.baseUrl != url) store.baseUrl = url
                        winner = res
                        break
                    }
                    if (res.code == 401) {
                        winner = res
                        break
                    }
                    if (bestFailure == null || (bestFailure!!.code == 0 && res.code != 0)) {
                        bestFailure = res
                    }
                }
            } finally {
                jobs.forEach { it.cancel() }
                results.close()
            }
            winner ?: bestFailure
        }
    }

    /**
     * Zero-leak HMAC-authenticated UDP LAN discovery (port 8791) for healing PC DHCP IP changes.
     * Never sends `deviceToken` or `sha256(deviceToken)` on the wire; verifies server HMAC proof first!
     */
    private suspend fun tryLanDiscoveryFailover(): ApiResult<PilotStatus>? {
        val token = store.deviceToken
        if (token.isBlank()) return null
        val curHost = runCatching { URI(store.baseUrl).host?.lowercase().orEmpty() }.getOrDefault("")
        // Skip real UDP broadcast during localhost MockWebServer unit tests
        if (curHost == "127.0.0.1" || curHost == "localhost") return null
        val httpPort = runCatching { URI(store.lanUrl.ifBlank { store.baseUrl }).port }.getOrDefault(-1).let {
            if (it in 1..65534) it else 8790
        }
        val discoveredUrls = discoverVerifiedLanUrls(token, httpPort = httpPort)
        if (discoveredUrls.isEmpty()) return null
        val fresh = discoveredUrls.filter { it !in store.allCandidateUrls() }.ifEmpty { discoveredUrls }
        return raceStatusCandidates(fresh)
    }

    internal suspend fun discoverVerifiedLanUrls(
        deviceToken: String,
        httpPort: Int = 8790,
        udpPort: Int = httpPort + 1,
        broadcastAddress: String = "255.255.255.255",
        timeoutMs: Int = 900,
    ): List<String> = withContext(Dispatchers.IO) {
        val tokenHash = sha256Hex(deviceToken)
        val nonce = UUID.randomUUID().toString().replace("-", "").take(20)
        val reqBytes = JSONObject()
            .put("op", "discover")
            .put("nonce", nonce)
            .toString()
            .toByteArray(Charsets.UTF_8)
        val verified = linkedSetOf<String>()
        runCatching {
            DatagramSocket().use { sock ->
                sock.broadcast = true
                sock.soTimeout = timeoutMs.coerceIn(200, 2000)
                val target = InetAddress.getByName(broadcastAddress)
                sock.send(DatagramPacket(reqBytes, reqBytes.size, target, udpPort))
                val deadline = System.nanoTime() + timeoutMs * 1_000_000L
                val buf = ByteArray(2048)
                while (System.nanoTime() < deadline) {
                    val remMs = ((deadline - System.nanoTime()) / 1_000_000L).toInt().coerceAtLeast(50)
                    sock.soTimeout = remMs
                    val pkt = DatagramPacket(buf, buf.size)
                    try {
                        sock.receive(pkt)
                    } catch (_: Exception) {
                        break
                    }
                    val txt = String(pkt.data, pkt.offset, pkt.length, Charsets.UTF_8)
                    val obj = runCatching { JSONObject(txt) }.getOrNull() ?: continue
                    if (!obj.optBoolean("ok") || obj.optString("op") != "discover_reply") continue
                    if (obj.optString("nonce") != nonce) continue
                    val srvPort = obj.optInt("port", httpPort)
                    val expectedProof = computeDiscoveryProof(tokenHash, nonce, srvPort)
                    val proofsArr = obj.optJSONArray("proofs") ?: continue
                    var matched = false
                    for (i in 0 until proofsArr.length()) {
                        if (proofsArr.optString(i) == expectedProof) {
                            matched = true
                            break
                        }
                    }
                    if (!matched) continue
                    val senderIp = pkt.address?.hostAddress.orEmpty()
                    if (senderIp.isNotBlank() && senderIp != "0.0.0.0") {
                        verified.add("http://$senderIp:$srvPort")
                    }
                    val srvLan = obj.optString("lan_url", "").trim().trimEnd('/')
                    if (srvLan.isNotBlank()) verified.add(srvLan)
                    val cands = obj.optJSONArray("lan_candidates")
                    if (cands != null) {
                        for (i in 0 until cands.length()) {
                            val u = cands.optString(i, "").trim().trimEnd('/')
                            if (u.isNotBlank()) verified.add(u)
                        }
                    }
                    break
                }
            }
        }
        verified.toList()
    }

    private fun sha256Hex(raw: String): String {
        val digest = MessageDigest.getInstance("SHA-256").digest(raw.toByteArray(Charsets.UTF_8))
        return digest.joinToString("") { "%02x".format(it) }
    }

    internal fun computeDiscoveryProof(tokenHash: String, nonce: String, port: Int): String {
        val mac = Mac.getInstance("HmacSHA256")
        mac.init(SecretKeySpec(tokenHash.toByteArray(Charsets.UTF_8), "HmacSHA256"))
        val raw = mac.doFinal("ffp-discover:$nonce:$port".toByteArray(Charsets.UTF_8))
        return raw.joinToString("") { "%02x".format(it) }.take(32)
    }

    /** Probe active & backup URLs concurrently and seamlessly switch to the fastest reachable one. */
    suspend fun probeAndFailover(forceProbeAll: Boolean = true): Boolean {
        val res = getStatus(forceProbeAll = forceProbeAll)
        return res.ok
    }

    private suspend fun fetchStatusOnce(
        targetBaseUrl: String = store.baseUrl,
        httpClient: OkHttpClient = client,
    ): ApiResult<PilotStatus> = withContext(Dispatchers.IO) {
        val cleanBase = targetBaseUrl.trim().trimEnd('/')
        if (cleanBase.isBlank()) {
            return@withContext ApiResult(false, 0, message = "未配置电脑地址")
        }
        runCatching {
            httpClient.newCall(reqBuilder("/api/v1/status", baseUrlOverride = cleanBase).get().build()).execute().use { resp ->
                val text = resp.body?.string().orEmpty()
                val obj = runCatching { JSONObject(text) }.getOrNull()
                if (!resp.isSuccessful || obj == null) {
                    return@withContext ApiResult(false, resp.code, message = obj?.optString("detail") ?: "HTTP ${resp.code}")
                }
                val b = obj.optJSONObject("brain") ?: JSONObject()
                val vpHwnd = if (b.isNull("viewport_hwnd")) null else b.optLong("viewport_hwnd", 0L).takeIf { it > 0L }
                val brain = BrainStatus(
                    connected = b.optBoolean("connected"),
                    mode = b.optString("mode", "dry-run"),
                    driveConsent = b.optBoolean("drive_consent"),
                    provider = b.optString("provider", ""),
                    label = b.optString("label", ""),
                    frameSeq = b.optInt("frame_seq", 0),
                    viewportHwnd = vpHwnd,
                    viewportTitle = b.optString("viewport_title", "整块电脑屏幕").ifBlank { "整块电脑屏幕" },
                    viewportScope = b.optString("viewport_scope", "full_screen"),
                    viewportStatus = b.optString("viewport_status", "ok"),
                    viewportError = b.optString("viewport_error").takeIf { it.isNotBlank() && it != "null" },
                    streamQuality = b.optString("stream_quality", "native").ifBlank { "native" },
                    watchActive = b.optBoolean("watch_active", false),
                )
                val agents = parseAgents(obj.optJSONArray("agents"))
                val roles = parseRoles(obj.optJSONArray("roles"))
                val sessionSel = obj.optJSONObject("session_selection")?.let { parseSelection(it) }
                val asrCap = obj.optJSONObject("asr_capabilities")?.let { parseAsrCapabilities(it) }
                val islandSt = obj.optJSONObject("island")?.let { parseIslandStatus(it) }
                val wakeApps = parseWakeApps(obj.optJSONArray("wake_apps"))
                val confirms = parseConfirms(obj.optJSONArray("pending_confirms"))
                val apkObj = obj.optJSONObject("apk")
                val apkInfo = if (apkObj != null) {
                    ApkUpdateInfo(
                        available = apkObj.optBoolean("available", false),
                        version = apkObj.optString("version", ""),
                        versionCode = apkObj.optInt("version_code", 0),
                        sizeMb = apkObj.optDouble("size_mb", 0.0),
                        sha256 = apkObj.optString("sha256", ""),
                        buildLabel = apkObj.optString("build_label", ""),
                        downloadPath = apkObj.optString("download_path", "/app.apk").ifBlank { "/app.apk" },
                    )
                } else null
                val networkInfo = parseNetworkEndpoints(obj.optJSONObject("network"))
                if (networkInfo != null) {
                    applyAuthoritativeEndpoints(networkInfo, connectedUrl = cleanBase)
                }
                val pcName = obj.optString("device_name", store.deviceName)
                store.deviceName = pcName
                ApiResult(
                    true,
                    resp.code,
                    PilotStatus(
                        deviceName = pcName,
                        pinConfigured = obj.optBoolean("pin_configured"),
                        estopLocked = obj.optBoolean("estop_locked", false),
                        publicTunnelMode = obj.optBoolean("public_tunnel_mode"),
                        highRiskBlocked = obj.optBoolean("high_risk_blocked"),
                        brain = brain,
                        agents = agents,
                        wakeApps = wakeApps,
                        pendingConfirms = confirms,
                        apk = apkInfo,
                        network = networkInfo,
                        roles = roles,
                        sessionSelection = sessionSel,
                        asrCapabilities = asrCap,
                        island = islandSt,
                    ),
                )
            }
        }.getOrElse { ApiResult(false, 0, message = friendlyNetworkError(cleanBase, it)) }
    }

    suspend fun getTasks(limit: Int = 40): ApiResult<List<TaskItem>> = withContext(Dispatchers.IO) {
        runCatching {
            client.newCall(reqBuilder("/api/v1/tasks?limit=$limit").get().build()).execute().use { resp ->
                val obj = runCatching { JSONObject(resp.body?.string().orEmpty()) }.getOrNull()
                if (!resp.isSuccessful || obj == null) {
                    return@withContext ApiResult(false, resp.code, message = "HTTP ${resp.code}")
                }
                ApiResult(true, resp.code, parseTasks(obj.optJSONArray("tasks")))
            }
        }.getOrElse { ApiResult(false, 0, message = it.message ?: "error") }
    }

    suspend fun wakeApp(appId: String): ApiResult<String> = postJson("/api/v1/wake/$appId", JSONObject()) { obj ->
        val act = obj.optString("action")
        val name = obj.optString("name", appId)
        if (act == "focused") "已置顶 $name" else "正在唤醒 $name"
    }

    suspend fun stagePreviewFrame(): ApiResult<StagedAttachment> = withContext(Dispatchers.IO) {
        val staged = postJson("/api/v1/attachments/frame", JSONObject()) { obj ->
            Triple(
                obj.optString("frame_token"),
                obj.optInt("frame_seq", 0),
                obj.optString("scope_label", "当前画面"),
            )
        }
        if (!staged.ok || staged.data == null) {
            return@withContext ApiResult(false, staged.code, message = staged.message.ifBlank { "无法预览当前画面" })
        }
        val (token, seq, scopeLabel) = staged.data
        val bmp = runCatching {
            client.newCall(reqBuilder("/api/v1/attachments/frame/$token.jpg").get().build()).execute().use { resp ->
                if (!resp.isSuccessful) null
                else resp.body?.bytes()?.let { BitmapFactory.decodeByteArray(it, 0, it.size) }
            }
        }.getOrNull()
        ApiResult(true, staged.code, StagedAttachment(token, seq, scopeLabel, bmp), message = "已固定预览帧 #$seq")
    }

    suspend fun submitTask(
        agent: String,
        text: String,
        stagedAttachment: StagedAttachment?,
        autoSend: Boolean,
        requestId: String?,
        requestedModel: String? = null,
        role: String? = null,
    ): ApiResult<TaskItem> {
        val body = JSONObject()
            .put("agent", agent)
            .put("text", text)
            .put("attach_screenshot", stagedAttachment != null)
            .put("auto_send", autoSend)
        if (!requestedModel.isNullOrBlank()) body.put("requested_model", requestedModel)
        if (!role.isNullOrBlank()) body.put("role", role)
        if (stagedAttachment != null) {
            body.put("attachment_frame_token", stagedAttachment.token)
            body.put("attachment_frame_seq", stagedAttachment.seq)
        }
        if (!requestId.isNullOrBlank()) {
            body.put("request_id", requestId)
        }
        return postJson("/api/v1/tasks", body) { obj ->
            parseTaskObject(obj.optJSONObject("task") ?: JSONObject())
        }
    }

    suspend fun selectAgent(agent: String, requestedModel: String? = null): ApiResult<SessionSelection> {
        val body = JSONObject().put("agent", agent)
        if (!requestedModel.isNullOrBlank()) body.put("requested_model", requestedModel)
        return postJson("/api/v1/session/select-agent", body) { obj ->
            parseSelection(obj.optJSONObject("selection") ?: JSONObject())
        }
    }

    suspend fun probeTools(): ApiResult<List<AgentInfo>> =
        postJson("/api/v1/tools/probe", JSONObject()) { obj ->
            parseAgents(obj.optJSONArray("tools"))
        }

    suspend fun updateToolEnabled(toolId: String, enabled: Boolean): ApiResult<List<AgentInfo>> =
        postJson("/api/v1/tools/$toolId/config", JSONObject().put("enabled", enabled)) { obj ->
            parseAgents(obj.optJSONArray("tools"))
        }

    suspend fun updateRoles(roles: Map<String, String>, serializeSameWorkdir: Boolean? = null): ApiResult<List<OrcaRole>> {
        val rObj = JSONObject()
        roles.forEach { (k, v) -> rObj.put(k, v) }
        val body = JSONObject().put("roles", rObj)
        if (serializeSameWorkdir != null) body.put("serialize_same_workdir", serializeSameWorkdir)
        return postJson("/api/v1/roles", body) { obj ->
            parseRoles(obj.optJSONArray("roles"))
        }
    }

    suspend fun resolveVoiceIntent(
        text: String,
        applySwitch: Boolean = false,
        voiceState: String? = null,
    ): ApiResult<Pair<VoiceIntentResolution, SessionSelection?>> {
        val body = JSONObject()
            .put("text", text)
            .put("apply_switch", applySwitch)
        if (!voiceState.isNullOrBlank()) body.put("voice_state", voiceState)
        return postJson("/api/v1/voice/resolve", body) { obj ->
            val intentObj = obj.optJSONObject("intent") ?: JSONObject()
            val candsArr = intentObj.optJSONArray("candidates")
            val cands = if (candsArr != null) {
                (0 until candsArr.length()).mapNotNull { i ->
                    val c = candsArr.optJSONObject(i) ?: return@mapNotNull null
                    VoiceCandidate(c.optString("id"), c.optString("name"))
                }
            } else emptyList()
            val intent = VoiceIntentResolution(
                kind = intentObj.optString("kind", "normal"),
                payload = intentObj.optString("payload", text),
                targetAgent = intentObj.optString("target_agent").takeIf { it.isNotBlank() && it != "null" },
                targetName = intentObj.optString("target_name").takeIf { it.isNotBlank() && it != "null" },
                requestedModel = intentObj.optString("requested_model").takeIf { it.isNotBlank() && it != "null" },
                changesDefault = intentObj.optBoolean("changes_default", false),
                createsTask = intentObj.optBoolean("creates_task", true),
                candidates = cands,
                switchError = intentObj.optString("switch_error").takeIf { it.isNotBlank() && it != "null" },
            )
            val sel = obj.optJSONObject("selection")?.let { parseSelection(it) }
            intent to sel
        }
    }

    suspend fun getDiagnostics(): ApiResult<DiagnosticsSummary> = withContext(Dispatchers.IO) {
        runCatching {
            client.newCall(reqBuilder("/api/v1/diagnostics").get().build()).execute().use { resp ->
                val obj = runCatching { JSONObject(resp.body?.string().orEmpty()) }.getOrNull()
                if (!resp.isSuccessful || obj == null) {
                    return@withContext ApiResult(false, resp.code, message = "HTTP ${resp.code}")
                }
                val tel = obj.optJSONObject("telemetry") ?: JSONObject()
                val hc = obj.optJSONObject("host_capabilities") ?: JSONObject()
                val metricsObj = tel.optJSONObject("metrics") ?: JSONObject()
                val list = mutableListOf<MetricSummary>()
                val keys = metricsObj.keys()
                while (keys.hasNext()) {
                    val k = keys.next()
                    val m = metricsObj.optJSONObject(k) ?: continue
                    list.add(
                        MetricSummary(
                            name = k,
                            count = m.optInt("count"),
                            attempts = m.optInt("attempts"),
                            errors = m.optInt("errors"),
                            timeouts = m.optInt("timeouts"),
                            p50Ms = if (m.isNull("p50_ms")) null else m.optDouble("p50_ms"),
                            p95Ms = if (m.isNull("p95_ms")) null else m.optDouble("p95_ms"),
                            maxMs = if (m.isNull("max_ms")) null else m.optDouble("max_ms"),
                        ),
                    )
                }
                val fs = tel.optJSONObject("frame_size") ?: JSONObject()
                val cnt = tel.optJSONObject("counters") ?: JSONObject()
                val asrObj = hc.optJSONObject("asr") ?: JSONObject()
                ApiResult(
                    true,
                    resp.code,
                    DiagnosticsSummary(
                        uptimeS = tel.optInt("uptime_s"),
                        activeQuality = tel.optString("active_quality", "auto"),
                        privacyNotice = tel.optString("privacy_notice", ""),
                        metrics = list,
                        frameP50Kb = if (fs.isNull("p50_kb")) null else fs.optDouble("p50_kb"),
                        frameP95Kb = if (fs.isNull("p95_kb")) null else fs.optDouble("p95_kb"),
                        streamStalls = cnt.optInt("stream_stalls"),
                        streamReconnects = cnt.optInt("stream_reconnects"),
                        availableAiCount = hc.optInt("available_ai_count"),
                        hasLocalBrain = hc.optBoolean("has_local_llm_brain"),
                        asrLabel = asrObj.optString("label", ""),
                    ),
                )
            }
        }.getOrElse { ApiResult(false, 0, message = it.message ?: "error") }
    }

    suspend fun reportClientDiagnostics(
        metrics: Map<String, Double>,
        counters: Map<String, Int> = emptyMap(),
    ): ApiResult<Boolean> {
        val mObj = JSONObject()
        metrics.forEach { (k, v) -> mObj.put(k, v) }
        val cObj = JSONObject()
        counters.forEach { (k, v) -> cObj.put(k, v) }
        val body = JSONObject().put("metrics", mObj).put("counters", cObj)
        return postJson("/api/v1/diagnostics/client", body) { true }
    }

    suspend fun updateIslandConfig(enabled: Boolean? = null, followLume: Boolean? = null): ApiResult<IslandStatus> {
        val body = JSONObject()
        if (enabled != null) body.put("enabled", enabled)
        if (followLume != null) body.put("follow_lume", followLume)
        return postJson("/api/v1/island/config", body) { obj ->
            parseIslandStatus(obj.optJSONObject("island") ?: JSONObject())
        }
    }

    suspend fun replyTask(
        localId: Int,
        answer: String,
        stagedAttachment: StagedAttachment?,
        requestId: String?,
    ): ApiResult<TaskItem> {
        val body = JSONObject()
            .put("answer", answer)
            .put("attach_screenshot", stagedAttachment != null)
        if (stagedAttachment != null) {
            body.put("attachment_frame_token", stagedAttachment.token)
            body.put("attachment_frame_seq", stagedAttachment.seq)
        }
        if (!requestId.isNullOrBlank()) {
            body.put("request_id", requestId)
        }
        return postJson("/api/v1/tasks/$localId/reply", body) { obj ->
            parseTaskObject(obj.optJSONObject("task") ?: JSONObject())
        }
    }

    suspend fun resumeControl(): ApiResult<Boolean> =
        postJson("/api/v1/resume", JSONObject()) { true }

    suspend fun acknowledgeTask(localId: Int, resolution: String = "verified"): ApiResult<TaskItem> =
        postJson("/api/v1/tasks/$localId/acknowledge", JSONObject().put("resolution", resolution)) { obj ->
            parseTaskObject(obj.optJSONObject("task") ?: JSONObject())
        }

    suspend fun submitCommand(text: String): ApiResult<String> {
        val body = JSONObject().put("text", text)
        return postJson("/api/v1/commands", body) { obj ->
            obj.optJSONObject("result")?.optString("message").orEmpty().ifBlank { "命令已执行" }
        }
    }

    suspend fun resolveConfirm(confirmId: String, approved: Boolean, pin: String?): ApiResult<String> {
        val body = JSONObject().put("approved", approved)
        if (!pin.isNullOrBlank()) body.put("pin", pin)
        return postJson("/api/v1/confirm/$confirmId", body) {
            if (approved) "已批准执行" else "已拒绝"
        }
    }

    suspend fun switchFreefallMode(mode: String): ApiResult<String> =
        postJson("/api/v1/mode", JSONObject().put("mode", mode)) {
            when (mode) {
                "dry-run" -> "已切换为「仅演练（不动鼠标）」"
                "guide" -> "已切换为「只指路」模式"
                "drive" -> "已开启「会动鼠标打字」模式"
                else -> "模式已切换"
            }
        }

    suspend fun switchCodexSandbox(sandbox: String): ApiResult<String> =
        postJson("/api/v1/codex/sandbox", JSONObject().put("sandbox", sandbox)) {
            when (sandbox) {
                "read-only" -> "GPT 已切至只读模式（仅查不改）"
                "danger-full-access" -> "已开启 GPT 完全控制电脑模式"
                else -> "GPT 已切回工作区安全模式"
            }
        }

    suspend fun sendTouchInput(
        action: String,
        nx: Float? = null,
        ny: Float? = null,
        dx: Int = 0,
        dy: Int = 0,
        keys: List<String> = emptyList(),
        key: String = "",
        text: String = "",
        button: String = "left",
    ): ApiResult<Boolean> {
        val body = JSONObject().put("action", action)
        if (nx != null) body.put("nx", nx.toDouble())
        if (ny != null) body.put("ny", ny.toDouble())
        if (dx != 0) body.put("dx", dx)
        if (dy != 0) body.put("dy", dy)
        if (keys.isNotEmpty()) body.put("keys", JSONArray(keys))
        if (key.isNotEmpty()) body.put("key", key)
        if (text.isNotEmpty()) body.put("text", text)
        if (button != "left") body.put("button", button)
        return postJson("/api/v1/input", body) { true }
    }

    /**
     * Opens a persistent low-latency WebSocket (`/api/v1/input/ws`) for 60Hz trackpad & WASD input.
     * Returns null if unpaired. Caller closes socket on background / E-Stop / unpair.
     */
    fun openInputWebSocket(
        onOpen: () -> Unit = {},
        onLocked: () -> Unit = {},
        onClosed: () -> Unit = {},
    ): WebSocket? {
        val base = store.baseUrl.trimEnd('/')
        if (base.isBlank() || store.deviceToken.isBlank()) return null
        val wsUrl = when {
            base.startsWith("https://") -> "wss://" + base.removePrefix("https://") + "/api/v1/input/ws"
            base.startsWith("http://") -> "ws://" + base.removePrefix("http://") + "/api/v1/input/ws"
            else -> return null
        }
        val req = Request.Builder()
            .url(wsUrl)
            .header("X-Pilot-Token", store.deviceToken)
            .build()
        return streamClient.newWebSocket(
            req,
            object : WebSocketListener() {
                override fun onOpen(webSocket: WebSocket, response: Response) {
                    onOpen()
                }

                override fun onMessage(webSocket: WebSocket, text: String) {
                    val obj = runCatching { JSONObject(text) }.getOrNull()
                    if (obj?.optBoolean("locked") == true) onLocked()
                }

                override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                    webSocket.close(1000, null)
                    onClosed()
                }

                override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                    onClosed()
                }

                override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                    onClosed()
                }
            },
        )
    }

    suspend fun getWindows(): ApiResult<List<DesktopWindow>> = withContext(Dispatchers.IO) {
        runCatching {
            client.newCall(reqBuilder("/api/v1/windows").get().build()).execute().use { resp ->
                val obj = runCatching { JSONObject(resp.body?.string().orEmpty()) }.getOrNull()
                if (!resp.isSuccessful || obj == null) {
                    return@withContext ApiResult(false, resp.code, message = "HTTP ${resp.code}")
                }
                val arr = obj.optJSONArray("windows")
                val list = if (arr != null) {
                    (0 until arr.length()).map { i ->
                        val o = arr.getJSONObject(i)
                        DesktopWindow(
                            hwnd = o.optLong("hwnd"),
                            title = o.optString("title"),
                            process = o.optString("process"),
                            minimized = o.optBoolean("minimized"),
                            foreground = o.optBoolean("foreground"),
                        )
                    }
                } else {
                    emptyList()
                }
                ApiResult(true, resp.code, list)
            }
        }.getOrElse { ApiResult(false, 0, message = it.message ?: "获取窗口失败") }
    }

    suspend fun setViewport(
        hwnd: Long?,
        title: String? = null,
        includeHwnd: Boolean = true,
        watch: Boolean? = null,
        quality: String? = null,
    ): ApiResult<String> {
        val body = JSONObject()
        if (includeHwnd) {
            if (hwnd == null) body.put("hwnd", JSONObject.NULL) else body.put("hwnd", hwnd)
            if (!title.isNullOrBlank()) body.put("title", title)
            body.put("focus", true)
        }
        if (watch != null) body.put("watch", watch)
        if (!quality.isNullOrBlank()) body.put("quality", quality)
        return postJson("/api/v1/viewport", body) { obj ->
            obj.optString("title", "整块电脑屏幕")
        }
    }

    suspend fun uploadFile(
        filename: String,
        bytes: ByteArray,
        autoPaste: Boolean = true,
    ): ApiResult<String> = withContext(Dispatchers.IO) {
        runCatching {
            val encodedName = URLEncoder.encode(filename, "UTF-8")
            val req = reqBuilder("/api/v1/upload")
                .header("X-Filename", encodedName)
                .header("X-Auto-Paste", if (autoPaste) "true" else "false")
                .post(bytes.toRequestBody("application/octet-stream".toMediaType()))
                .build()
            client.newCall(req).execute().use { resp ->
                val text = resp.body?.string().orEmpty()
                val obj = runCatching { JSONObject(text) }.getOrNull()
                if (!resp.isSuccessful || obj == null) {
                    return@withContext ApiResult(false, resp.code, message = obj?.optString("detail") ?: "上传失败 (${resp.code})")
                }
                ApiResult(true, resp.code, data = obj.optString("message", "已传到电脑"), message = obj.optString("message", "已传到电脑"))
            }
        }.getOrElse { ApiResult(false, 0, message = "上传失败：${it.message}") }
    }

    suspend fun emergencyStop(): ApiResult<StopReceipt> {
        val primary = store.baseUrl.trimEnd('/')
        if (primary.isBlank()) return ApiResult(false, 0, message = "未配对")
        val first = executeEmergencyStopOnce(primary)
        if (first.code != 0) return first
        // Network unreachable on primary URL (e.g. switched from home Wi-Fi to 5G):
        // automatically fail over to alternate URL so lock-screen E-Stop still reaches PC!
        val alt = store.alternateUrl()?.trimEnd('/') ?: return first
        val second = executeEmergencyStopOnce(alt)
        if (second.code != 0) {
            store.baseUrl = alt
            return second
        }
        return first
    }

    private suspend fun executeEmergencyStopOnce(base: String): ApiResult<StopReceipt> = withContext(Dispatchers.IO) {
        val builder = Request.Builder()
            .url("$base/api/v1/stop")
            .post("{}".toRequestBody(jsonMedia))
        if (store.stopToken.isNotBlank()) {
            builder.header("X-Stop-Token", store.stopToken)
        } else {
            builder.header("X-Pilot-Token", store.deviceToken)
        }
        runCatching {
            client.newCall(builder.build()).execute().use { resp ->
                val obj = runCatching { JSONObject(resp.body?.string().orEmpty()) }.getOrNull()
                if (obj == null || (!resp.isSuccessful && !obj.has("stop_status"))) {
                    return@withContext ApiResult(
                        false,
                        resp.code,
                        message = obj?.optString("detail").orEmpty().ifBlank { "尚未确认急停生效，请检查连接和电脑状态" },
                    )
                }
                val via = obj.optString("via", "ok")
                val ms = obj.optInt("elapsed_ms", 0)
                val localBlocked = obj.optBoolean("local_blocked", true)
                val stopStatus = obj.optString("stop_status", if (obj.optBoolean("ok")) "confirmed" else "partial")
                val tasksArr = obj.optJSONArray("tasks")
                var unconfirmedCount = 0
                if (tasksArr != null) {
                    for (i in 0 until tasksArr.length()) {
                        val st = tasksArr.optJSONObject(i)?.optString("status").orEmpty()
                        if (st == "stale_unknown" || st == "unconfirmed_external") unconfirmedCount++
                    }
                }
                val receipt = StopReceipt(
                    ok = obj.optBoolean("ok", stopStatus == "confirmed"),
                    localBlocked = localBlocked,
                    stopStatus = stopStatus,
                    via = via,
                    elapsedMs = ms,
                    unconfirmedCount = unconfirmedCount,
                )
                val msg = when (stopStatus) {
                    "confirmed" -> "已确认急停生效（${ms}ms），点击「恢复控制」可重新操作"
                    "partial" -> "本机已停止输入，但仍有外部任务需核查（请点右上历史查看）"
                    else -> "尚未确认急停生效，请检查连接和电脑状态"
                }
                ApiResult(receipt.ok, resp.code, data = receipt, message = msg)
            }
        }.getOrElse {
            ApiResult(false, 0, message = "急停请求超时或失败，请检查连接和电脑状态：${it.message}")
        }
    }

    /** Single-round-trip voice command: uploads WAV -> warm SenseVoice -> executes on PC in ONE request (<0.4s!). */
    suspend fun transcribeAndExecuteWav(wavBytes: ByteArray): ApiResult<VoiceCommandResult> = withContext(Dispatchers.IO) {
        runCatching {
            val req = reqBuilder("/api/v1/transcribe?execute=1")
                .post(wavBytes.toRequestBody(wavMedia))
                .build()
            client.newCall(req).execute().use { resp ->
                val text = resp.body?.string().orEmpty()
                val obj = runCatching { JSONObject(text) }.getOrNull()
                if (!resp.isSuccessful || obj == null) {
                    return@withContext ApiResult(false, resp.code, message = obj?.optString("detail") ?: "语音指令 HTTP ${resp.code}")
                }
                val ok = obj.optBoolean("ok")
                val transcript = obj.optString("text", "").trim()
                val msg = obj.optString("message", "")
                val unavailable = obj.optBoolean("asr_unavailable", false)
                val confirmReq = obj.optBoolean("confirm_required", false)
                val executed = obj.optBoolean("executed", false)
                val execOk = obj.optBoolean("exec_ok", false)
                val execMsg = obj.optString("exec_message", "").ifBlank { msg }
                val elapsed = obj.optInt("elapsed_ms", 0)
                if (ok && transcript.isNotBlank()) {
                    ApiResult(
                        ok = true,
                        code = resp.code,
                        data = VoiceCommandResult(
                            transcript = transcript,
                            executed = executed,
                            execOk = execOk,
                            execMessage = execMsg,
                            confirmRequired = confirmReq,
                            asrUnavailable = false,
                            elapsedMs = elapsed,
                        ),
                        message = execMsg,
                        confirmRequired = confirmReq,
                    )
                } else {
                    ApiResult(
                        ok = false,
                        code = resp.code,
                        data = VoiceCommandResult(
                            transcript = transcript,
                            executed = false,
                            execOk = false,
                            execMessage = msg.ifBlank { "未听清，请重试" },
                            asrUnavailable = unavailable,
                            elapsedMs = elapsed,
                        ),
                        message = msg.ifBlank { "未听清，请重试" },
                        confirmRequired = unavailable,
                    )
                }
            }
        }.getOrElse { ApiResult(false, 0, message = friendlyNetworkError(store.baseUrl, it)) }
    }

    suspend fun transcribeWav(wavBytes: ByteArray): ApiResult<String> = withContext(Dispatchers.IO) {
        runCatching {
            val req = reqBuilder("/api/v1/transcribe")
                .post(wavBytes.toRequestBody(wavMedia))
                .build()
            client.newCall(req).execute().use { resp ->
                val text = resp.body?.string().orEmpty()
                val obj = runCatching { JSONObject(text) }.getOrNull()
                if (!resp.isSuccessful || obj == null) {
                    return@withContext ApiResult(false, resp.code, message = obj?.optString("detail") ?: "转写 HTTP ${resp.code}")
                }
                val ok = obj.optBoolean("ok")
                val transcript = obj.optString("text", "")
                val msg = obj.optString("message", "")
                val unavailable = obj.optBoolean("asr_unavailable", false)
                if (ok && transcript.isNotBlank()) {
                    ApiResult(true, resp.code, data = transcript, message = "识别成功")
                } else {
                    ApiResult(
                        false,
                        resp.code,
                        message = msg.ifBlank { "未听清，请重试" },
                        confirmRequired = unavailable,
                    )
                }
            }
        }.getOrElse { ApiResult(false, 0, message = "语音上传失败：${it.message}") }
    }

    /** Check GitHub Releases `latest.json` directly with automatic China mirror failover (zero API rate-limit). */
    suspend fun checkCloudRelease(
        repo: String = BuildConfig.UPDATE_REPO,
        manifestUrls: List<String>? = null,
    ): ApiResult<ApkUpdateInfo> = withContext(Dispatchers.IO) {
        val cleanRepo = repo.trim().trim('/')
        if (cleanRepo.isBlank() || !cleanRepo.contains('/')) {
            return@withContext ApiResult(false, 0, message = "未配置云端更新仓库")
        }
        val mirrors = listOf("", "https://gh-proxy.com/", "https://ghfast.top/", "https://mirror.ghproxy.com/")
        val rawManifestUrl = "https://github.com/$cleanRepo/releases/latest/download/latest.json"
        val targets = manifestUrls ?: mirrors.map { p ->
            if (p.isEmpty()) rawManifestUrl else "${p.trimEnd('/')}/$rawManifestUrl"
        }
        val probeClient = client.newBuilder()
            .connectTimeout(4, TimeUnit.SECONDS)
            .readTimeout(6, TimeUnit.SECONDS)
            .build()
        var lastErr = "暂未获取到云端发布"
        for ((idx, url) in targets.withIndex()) {
            val attempt = runCatching {
                val req = Request.Builder()
                    .url(url)
                    .header("User-Agent", "freefall-pilot-android/${BuildConfig.VERSION_NAME}")
                    .get()
                    .build()
                probeClient.newCall(req).execute().use { resp ->
                    if (!resp.isSuccessful) {
                        lastErr = "HTTP ${resp.code}"
                        return@use null
                    }
                    val obj = runCatching { JSONObject(resp.body?.string().orEmpty()) }.getOrNull() ?: return@use null
                    val ver = obj.optString("version", "").trim().removePrefix("v").removePrefix("V")
                    val code = obj.optInt("version_code", 0)
                    val apkObj = obj.optJSONObject("apk") ?: return@use null
                    val apkName = apkObj.optString("name", "freefall-pilot.apk").ifBlank { "freefall-pilot.apk" }
                    val sha = apkObj.optString("sha256", "").trim().lowercase()
                    val sizeBytes = apkObj.optLong("size_bytes", 0L)
                    val sizeMb = apkObj.optDouble("size_mb", sizeBytes / (1024.0 * 1024.0))
                    if (ver.isBlank() || code <= 0 || sha.length != 64) return@use null
                    val dlUrls = if (manifestUrls != null) {
                        val basePrefix = url.substringBeforeLast('/')
                        listOf("$basePrefix/$apkName")
                    } else {
                        val rawApkUrl = "https://github.com/$cleanRepo/releases/latest/download/$apkName"
                        val orderedMirrors = buildList {
                            if (idx in mirrors.indices) add(mirrors[idx])
                            mirrors.forEach { m -> if (m !in this) add(m) }
                        }
                        orderedMirrors.map { p -> if (p.isEmpty()) rawApkUrl else "${p.trimEnd('/')}/$rawApkUrl" }
                    }
                    ApkUpdateInfo(
                        available = true,
                        version = ver,
                        versionCode = code,
                        sizeMb = sizeMb,
                        sha256 = sha,
                        buildLabel = "GitHub Release v$ver",
                        downloadPath = "/app.apk",
                        downloadUrls = dlUrls,
                        source = "github",
                    )
                }
            }.onFailure { lastErr = it.message ?: it.javaClass.simpleName }.getOrNull()
            if (attempt != null) {
                return@withContext ApiResult(true, 200, data = attempt, message = "云端版本 v${attempt.version}")
            }
        }
        ApiResult(false, 0, message = "检查云端更新失败：$lastErr")
    }

    suspend fun downloadApk(
        targetFile: File,
        downloadPath: String = "/app.apk",
        expectedSha256: String? = null,
        downloadUrls: List<String> = emptyList(),
        onProgress: (Int) -> Unit = {},
    ): ApiResult<File> = withContext(Dispatchers.IO) {
        val cleanPath = if (downloadPath.startsWith("/")) downloadPath else "/$downloadPath"
        val dlClient = client.newBuilder()
            .connectTimeout(8, TimeUnit.SECONDS)
            .readTimeout(120, TimeUnit.SECONDS)
            .build()
        val tmpFile = File(targetFile.parentFile, "${targetFile.name}.tmp")
        val exp = expectedSha256?.trim()?.lowercase().orEmpty()
        val isCloud = downloadUrls.isNotEmpty()
        if (isCloud && exp.length != 64) {
            return@withContext ApiResult(false, 0, message = "云端更新缺少 SHA-256 校验值，已拒绝下载")
        }
        val requests = if (isCloud) {
            downloadUrls.map { u ->
                Request.Builder().url(u).header("User-Agent", "freefall-pilot-android/${BuildConfig.VERSION_NAME}").get().build()
            }
        } else {
            listOf(reqBuilder(cleanPath).get().build())
        }

        var lastCode = 0
        var lastMsg = "下载安装包失败"
        targetFile.parentFile?.mkdirs()

        for (req in requests) {
            val okAttempt = runCatching {
                if (tmpFile.exists()) tmpFile.delete()
                dlClient.newCall(req).execute().use { resp ->
                    lastCode = resp.code
                    if (!resp.isSuccessful) {
                        lastMsg = "下载安装包失败 (HTTP ${resp.code})"
                        return@use false
                    }
                    val body = resp.body ?: run {
                        lastMsg = "安装包响应为空"
                        return@use false
                    }
                    val total = body.contentLength()
                    val digest = MessageDigest.getInstance("SHA-256")
                    val buf = ByteArray(32 * 1024)
                    var copied = 0L
                    var lastPct = -1
                    body.byteStream().use { input ->
                        FileOutputStream(tmpFile).use { output ->
                            while (true) {
                                val n = input.read(buf)
                                if (n < 0) break
                                if (n == 0) continue
                                output.write(buf, 0, n)
                                digest.update(buf, 0, n)
                                copied += n
                                if (total > 0) {
                                    val pct = ((copied * 100L) / total).toInt().coerceIn(0, 100)
                                    if (pct != lastPct) {
                                        lastPct = pct
                                        onProgress(pct)
                                    }
                                }
                            }
                            output.flush()
                        }
                    }
                    val actualSha = digest.digest().joinToString("") { "%02x".format(it) }
                    if (exp.isNotBlank() && actualSha != exp) {
                        tmpFile.delete()
                        lastMsg = "安装包 SHA-256 校验失败，已取消安装，请重试"
                        return@use false
                    }
                    if (targetFile.exists()) targetFile.delete()
                    if (!tmpFile.renameTo(targetFile)) {
                        tmpFile.copyTo(targetFile, overwrite = true)
                        tmpFile.delete()
                    }
                    onProgress(100)
                    true
                }
            }.getOrElse {
                runCatching { tmpFile.delete() }
                lastMsg = "下载更新失败：${it.message}"
                false
            }
            if (okAttempt) {
                return@withContext ApiResult(true, lastCode, data = targetFile, message = "新版本已下载完成")
            }
        }
        ApiResult(false, lastCode, message = lastMsg)
    }

    suspend fun fetchSnapshot(): Bitmap? = withContext(Dispatchers.IO) {
        runCatching {
            client.newCall(reqBuilder("/api/v1/screen.jpg?t=${System.currentTimeMillis()}").get().build())
                .execute().use { resp ->
                    if (!resp.isSuccessful) return@withContext null
                    val bytes = resp.body?.bytes() ?: return@withContext null
                    BitmapFactory.decodeByteArray(bytes, 0, bytes.size)
                }
        }.getOrNull()
    }

    /**
     * Zero-bufferbloat 1-frame-in-flight binary WebSocket screen streamer (`proto=2` FFP2 + backward-compat `proto=1`).
     * Supports in-band quality switching via `onSocketReady` without tearing down the WebSocket!
     */
    suspend fun streamScreenWs(
        quality: String = "auto",
        isRemote: Boolean = false,
        expectedQualityGenProvider: () -> Int = { 1 },
        onSocketReady: (WebSocket?) -> Unit = {},
        onStall: (seq: Int, tier: String) -> Unit = { _, _ -> },
        onFramePacket: (ScreenFramePacket) -> Unit,
    ): Boolean = withContext(Dispatchers.IO) {
        val base = store.baseUrl.trimEnd('/')
        if (base.isBlank()) return@withContext false
        val wsBase = when {
            base.startsWith("https://") -> "wss://" + base.removePrefix("https://")
            base.startsWith("http://") -> "ws://" + base.removePrefix("http://")
            else -> return@withContext false
        }
        val q = VoiceAndScreenLogic.normalizeQuality(quality)
        val remoteFlag = if (isRemote) "1" else "0"
        val req = Request.Builder()
            .url("$wsBase/api/v1/screen/ws?quality=$q&proto=2&remote=$remoteFlag")
            .header("X-Pilot-Token", store.deviceToken)
            .build()

        val latestFrames = Channel<ByteArray>(Channel.CONFLATED)
        val closed = CompletableDeferred<Boolean>()
        var didOpen = false

        val ws = streamClient.newWebSocket(
            req,
            object : WebSocketListener() {
                override fun onOpen(webSocket: WebSocket, response: Response) {
                    didOpen = true
                    onSocketReady(webSocket)
                }

                override fun onMessage(webSocket: WebSocket, text: String) {
                    val obj = runCatching { JSONObject(text) }.getOrNull() ?: return
                    if (obj.optString("type") == "stall") {
                        onStall(obj.optInt("seq"), obj.optString("tier", ""))
                    }
                }

                override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
                    // Instant 1-byte ACK before decode so server immediately prepares the newest frame
                    webSocket.send("a")
                    latestFrames.trySend(bytes.toByteArray())
                }

                override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                    onSocketReady(null)
                    closed.complete(didOpen)
                }

                override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                    onSocketReady(null)
                    closed.complete(didOpen)
                }
            },
        )

        try {
            coroutineScope {
                val decoderJob = launch(Dispatchers.Default) {
                    val fastOpts = BitmapFactory.Options().apply {
                        inPreferredConfig = Bitmap.Config.RGB_565
                    }
                    val crispOpts = BitmapFactory.Options().apply {
                        inPreferredConfig = Bitmap.Config.ARGB_8888
                    }
                    for (raw in latestFrames) {
                        if (!isActive) break
                        val parsed = VoiceAndScreenLogic.parseFfp2Packet(raw)
                        val expGen = expectedQualityGenProvider()
                        if (!VoiceAndScreenLogic.shouldAcceptFrame(parsed, expGen)) {
                            continue
                        }
                        val useFast = parsed.tier == "turbo" && !parsed.isSettleCrisp
                        val t0 = System.nanoTime()
                        val bmp = BitmapFactory.decodeByteArray(
                            parsed.jpegBytes,
                            0,
                            parsed.jpegBytes.size,
                            if (useFast) fastOpts else crispOpts,
                        )
                        val decodeMs = ((System.nanoTime() - t0) / 1_000_000L).toInt().coerceAtLeast(0)
                        if (bmp != null) {
                            onFramePacket(
                                ScreenFramePacket(
                                    bitmap = bmp,
                                    seq = parsed.seq,
                                    qualityGen = parsed.qualityGen,
                                    tier = parsed.tier,
                                    isSettleCrisp = parsed.isSettleCrisp,
                                    encodeMs = parsed.encodeMs,
                                    captureMs = parsed.captureMs,
                                    decodeMs = decodeMs,
                                ),
                            )
                        }
                    }
                }
                try {
                    closed.await()
                } finally {
                    latestFrames.close()
                    decoderJob.cancel()
                }
            }
        } finally {
            onSocketReady(null)
            latestFrames.close()
            runCatching { ws.close(1000, "stopped") }
            runCatching { ws.cancel() }
        }
        didOpen
    }

    /**
     * Low-latency, crisp MJPEG streamer (fallback for older servers):
     * 1) Reads exact `Content-Length` frames directly off the socket (zero byte-by-byte scanning)
     * 2) Feeds a `Channel.CONFLATED` buffer so stale frames are dropped instantly instead of building lag
     * 3) Decodes using true 32-bit `ARGB_8888` so desktop Chinese/UI text renders razor-sharp
     */
    suspend fun streamMjpeg(quality: String = "native", onFrame: (Bitmap) -> Unit) = withContext(Dispatchers.IO) {
        val q = quality.ifBlank { "native" }
        val req = reqBuilder("/api/v1/screen.mjpeg?quality=$q&t=${System.currentTimeMillis()}").get().build()
        val call = streamClient.newCall(req)
        val latestFrames = Channel<ByteArray>(Channel.CONFLATED)
        try {
            call.execute().use { resp ->
                if (!resp.isSuccessful) return@withContext
                val input = BufferedInputStream(resp.body?.byteStream() ?: return@withContext, 64 * 1024)
                coroutineScope {
                    val decoderJob = launch(Dispatchers.Default) {
                        val opts = BitmapFactory.Options().apply {
                            inPreferredConfig = Bitmap.Config.ARGB_8888
                        }
                        for (jpeg in latestFrames) {
                            if (!isActive) break
                            val bmp = BitmapFactory.decodeByteArray(jpeg, 0, jpeg.size, opts)
                            if (bmp != null) onFrame(bmp)
                        }
                    }
                    try {
                        while (currentCoroutineContext().isActive) {
                            val jpeg = readNextMjpegFrame(input) ?: break
                            latestFrames.trySend(jpeg)
                        }
                    } finally {
                        latestFrames.close()
                        decoderJob.cancel()
                    }
                }
            }
        } catch (_: Exception) {
            // Cancelled or disconnected cleanly
        } finally {
            latestFrames.close()
            call.cancel()
        }
    }

    private fun readNextMjpegFrame(input: BufferedInputStream): ByteArray? {
        // Parse multipart headers looking for Content-Length; fallback to SOI/EOI scan if missing
        var contentLength = -1
        var sawHeaders = false
        while (true) {
            val line = readAsciiLine(input) ?: return null
            if (line.isEmpty()) {
                if (sawHeaders) break
                continue
            }
            sawHeaders = true
            if (line.startsWith("content-length:", ignoreCase = true)) {
                contentLength = line.substringAfter(":").trim().toIntOrNull() ?: -1
            }
        }
        if (contentLength in 1..(8 * 1024 * 1024)) {
            val data = ByteArray(contentLength)
            var offset = 0
            while (offset < contentLength) {
                val n = input.read(data, offset, contentLength - offset)
                if (n <= 0) return null
                offset += n
            }
            return data
        }
        // Fallback SOI (0xFF 0xD8) .. EOI (0xFF 0xD9) scanner
        val frameOut = ByteArrayOutputStream(64 * 1024)
        var inJpeg = false
        var prev = -1
        while (true) {
            val b = input.read()
            if (b < 0) return null
            if (!inJpeg) {
                if (prev == 0xFF && b == 0xD8) {
                    frameOut.reset()
                    frameOut.write(0xFF)
                    frameOut.write(0xD8)
                    inJpeg = true
                }
            } else {
                frameOut.write(b)
                if (prev == 0xFF && b == 0xD9) {
                    return frameOut.toByteArray()
                }
                if (frameOut.size() > 4 * 1024 * 1024) return null
            }
            prev = b
        }
    }

    private fun readAsciiLine(input: BufferedInputStream): String? {
        val sb = StringBuilder(64)
        var gotAny = false
        while (true) {
            val b = input.read()
            if (b < 0) return if (gotAny) sb.toString() else null
            gotAny = true
            if (b == '\n'.code) break
            if (b != '\r'.code && sb.length < 256) sb.append(b.toChar())
        }
        return sb.toString()
    }

    fun openSse(
        lastEventId: String?,
        onOpen: () -> Unit = {},
        onEvent: (type: String, id: String?, json: JSONObject?) -> Unit,
        onClosed: () -> Unit,
    ): EventSource {
        val b = reqBuilder("/api/v1/events").header("Accept", "text/event-stream")
        if (!lastEventId.isNullOrBlank()) b.header("Last-Event-ID", lastEventId)
        return EventSources.createFactory(streamClient).newEventSource(
            b.build(),
            object : EventSourceListener() {
                override fun onOpen(eventSource: EventSource, response: Response) {
                    onOpen()
                }

                override fun onEvent(eventSource: EventSource, id: String?, type: String?, data: String) {
                    val obj = runCatching { JSONObject(data) }.getOrNull()
                    onEvent(type ?: obj?.optString("type").orEmpty(), id, obj)
                }

                override fun onFailure(eventSource: EventSource, t: Throwable?, response: Response?) {
                    onClosed()
                }

                override fun onClosed(eventSource: EventSource) {
                    onClosed()
                }
            },
        )
    }

    private suspend fun <T> postJson(
        path: String,
        body: JSONObject,
        parse: (JSONObject) -> T,
    ): ApiResult<T> = withContext(Dispatchers.IO) {
        runCatching {
            val req = reqBuilder(path).post(body.toString().toRequestBody(jsonMedia)).build()
            client.newCall(req).execute().use { resp ->
                val text = resp.body?.string().orEmpty()
                val obj = runCatching { JSONObject(text) }.getOrNull()
                if (resp.code == 409 && obj?.optBoolean("confirm_required") == true) {
                    return@withContext ApiResult(
                        ok = false,
                        code = 409,
                        confirmRequired = true,
                        message = obj.optString("summary", "请在上方确认卡片二次确认"),
                    )
                }
                if (!resp.isSuccessful || obj == null) {
                    val msg = obj?.optString("detail").orEmpty()
                        .ifBlank { obj?.optString("message").orEmpty() }
                        .ifBlank { "HTTP ${resp.code}" }
                    return@withContext ApiResult(false, resp.code, message = msg)
                }
                ApiResult(true, resp.code, data = parse(obj), message = obj.optString("message", ""))
            }
        }.getOrElse { ApiResult(false, 0, message = "请求失败：${it.message}") }
    }

    private fun parseWakeApps(arr: JSONArray?): List<WakeApp> {
        if (arr == null) return emptyList()
        return (0 until arr.length()).map { i ->
            val o = arr.getJSONObject(i)
            WakeApp(
                appId = o.optString("app_id"),
                name = o.optString("name"),
                shortLabel = o.optString("short_label"),
                installed = o.optBoolean("installed"),
                running = o.optBoolean("running"),
            )
        }
    }

    private fun parseAgents(arr: JSONArray?): List<AgentInfo> {
        if (arr == null) return emptyList()
        return (0 until arr.length()).map { i ->
            val o = arr.getJSONObject(i)
            val capObj = o.optJSONObject("capabilities")
            val caps = if (capObj != null) {
                AgentCapabilities(
                    canLaunch = capObj.optBoolean("can_launch"),
                    canSend = capObj.optBoolean("can_send"),
                    canReadReply = capObj.optBoolean("can_read_reply"),
                    canSelectModel = capObj.optBoolean("can_select_model"),
                    canAttachScreenshot = capObj.optBoolean("can_attach_screenshot"),
                    canResume = capObj.optBoolean("can_resume"),
                    canStopConfirm = capObj.optBoolean("can_stop_confirm"),
                )
            } else {
                AgentCapabilities(
                    canLaunch = o.optBoolean("available"),
                    canSend = o.optBoolean("available"),
                    canReadReply = o.optString("transport") != "window_relay",
                    canAttachScreenshot = o.optBoolean("supports_screenshot"),
                    canResume = o.optBoolean("supports_resume"),
                )
            }
            val alArr = o.optJSONArray("aliases")
            val aliases = if (alArr != null) (0 until alArr.length()).map { alArr.optString(it) } else emptyList()
            AgentInfo(
                id = o.optString("id"),
                name = o.optString("name"),
                shortName = o.optString("short_name", o.optString("id")),
                roleDesc = o.optString("role_desc", ""),
                transport = o.optString("transport"),
                available = o.optBoolean("available"),
                running = o.optBoolean("running"),
                sandbox = o.optString("sandbox", "workspace-write"),
                mode = o.optString("mode", "dry-run"),
                detail = o.optString("detail", ""),
                enabled = o.optBoolean("enabled", true),
                installed = o.optBoolean("installed", o.optBoolean("available")),
                status = o.optString("status", if (o.optBoolean("available")) "ready" else "not_installed"),
                capabilities = caps,
                modelName = o.optString("model_name").takeIf { it.isNotBlank() && it != "null" },
                modelSource = o.optString("model_source", "app_managed_unknown"),
                modelLabel = o.optString("model_label", ""),
                aliases = aliases,
                lastProbedAt = o.optString("last_probed_at", ""),
                custom = o.optBoolean("custom", false),
            )
        }
    }

    private fun parseRoles(arr: JSONArray?): List<OrcaRole> {
        if (arr == null) return emptyList()
        return (0 until arr.length()).map { i ->
            val o = arr.getJSONObject(i)
            OrcaRole(
                id = o.optString("id"),
                label = o.optString("label"),
                description = o.optString("description"),
                agentId = o.optString("agent_id"),
                agentName = o.optString("agent_name", "未分配"),
                available = o.optBoolean("available"),
                explicit = o.optBoolean("explicit"),
            )
        }
    }

    private fun parseSelection(o: JSONObject): SessionSelection = SessionSelection(
        selectedAgent = o.optString("selected_agent"),
        shortName = o.optString("short_name"),
        selectionVersion = o.optInt("selection_version", 0),
        requestedModel = o.optString("requested_model").takeIf { it.isNotBlank() && it != "null" },
        modelName = o.optString("model_name").takeIf { it.isNotBlank() && it != "null" },
        modelSource = o.optString("model_source", "app_managed_unknown"),
        modelLabel = o.optString("model_label", ""),
        targetAvailable = o.optBoolean("target_available", false),
        confirmed = o.optBoolean("confirmed", false),
    )

    private fun parseAsrCapabilities(o: JSONObject): AsrCapabilities = AsrCapabilities(
        pcOfflineAsr = o.optBoolean("pc_offline_asr"),
        launcherAsr = o.optBoolean("launcher_asr"),
        pcAsrReady = o.optBoolean("pc_asr_ready"),
        preferredMode = o.optString("preferred_mode", "phone_system"),
        label = o.optString("label", "手机系统识别（可能联网）"),
        hint = o.optString("hint", ""),
    )

    private fun parseIslandStatus(o: JSONObject): IslandStatus = IslandStatus(
        enabled = o.optBoolean("enabled"),
        followLume = o.optBoolean("follow_lume", true),
        visible = o.optBoolean("visible"),
        phase = o.optString("phase", "idle"),
        title = o.optString("title"),
        subtitle = o.optString("subtitle"),
        lumeDetected = o.optBoolean("lume_detected"),
        anchorMode = o.optString("anchor_mode", "standalone_top"),
        captureExcluded = o.optBoolean("capture_excluded"),
        fallbackToTray = o.optBoolean("fallback_to_tray"),
    )

    private fun parseConfirms(arr: JSONArray?): List<ConfirmItem> {
        if (arr == null) return emptyList()
        return (0 until arr.length()).map { i ->
            val o = arr.getJSONObject(i)
            ConfirmItem(
                confirmId = o.optString("confirm_id"),
                kind = o.optString("kind"),
                localTaskId = if (o.isNull("local_task_id")) null else o.optInt("local_task_id"),
                summary = o.optString("summary"),
                status = o.optString("status"),
                expiresAt = o.optDouble("expires_at"),
                countdownS = o.optInt("countdown_s", 60),
            )
        }
    }

    private fun parseTaskObject(o: JSONObject): TaskItem {
        val notesArr = o.optJSONArray("notes")
        val notes = if (notesArr != null) (0 until notesArr.length()).map { notesArr.optString(it) } else emptyList()
        return TaskItem(
            localId = o.optInt("local_id"),
            agent = o.optString("agent", "freefall"),
            sessionId = o.optString("session_id").takeIf { it.isNotBlank() && it != "null" },
            source = o.optString("source", "pilot"),
            parentLocalId = if (o.isNull("parent_local_id")) null else o.optInt("parent_local_id"),
            text = o.optString("text"),
            mode = o.optString("mode"),
            state = o.optString("state"),
            outcome = o.optString("outcome").takeIf { it.isNotBlank() && it != "null" },
            question = o.optString("question").takeIf { it.isNotBlank() && it != "null" },
            reply = o.optString("reply").takeIf { it.isNotBlank() && it != "null" },
            notes = notes,
            answer = o.optString("answer").takeIf { it.isNotBlank() && it != "null" },
            staleReason = o.optString("stale_reason").takeIf { it.isNotBlank() && it != "null" },
            createdTs = o.optString("created_ts", ""),
            provider = o.optString("provider", ""),
        )
    }

    private fun parseTasks(arr: JSONArray?): List<TaskItem> {
        if (arr == null) return emptyList()
        return (0 until arr.length()).map { i -> parseTaskObject(arr.getJSONObject(i)) }
    }
}
