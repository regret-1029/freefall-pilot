package com.freefall.pilot.data

import android.content.Context
import android.content.SharedPreferences
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/** Check whether a host belongs to 100.64.0.0/10 CGNAT mesh VPN range (Tailscale/EasyTier/PGY) or *.ts.net. */
fun isCgnatMeshHost(host: String): Boolean {
    val h = host.trim().lowercase()
    if (h.endsWith(".ts.net")) return true
    val parts = h.split(".")
    if (parts.size != 4) return false
    val octets = parts.map { it.toIntOrNull() ?: return false }
    if (octets.any { it !in 0..255 }) return false
    return octets[0] == 100 && octets[1] in 64..127
}

/** Check whether a host is a private LAN or encrypted mesh VPN address where HTTP on port 8790 is safe/standard. */
fun isPrivateOrMeshHost(host: String): Boolean {
    val h = host.trim().lowercase()
    if (h == "localhost" || h.endsWith(".local") || isCgnatMeshHost(h)) return true
    val parts = h.split(".")
    if (parts.size != 4) return false
    val octets = parts.map { it.toIntOrNull() ?: return false }
    if (octets.any { it !in 0..255 }) return false
    return when {
        octets[0] == 10 -> true
        octets[0] == 127 -> true
        octets[0] == 192 && octets[1] == 168 -> true
        octets[0] == 172 && octets[1] in 16..31 -> true
        else -> false
    }
}

/** Check whether a host belongs to 172.16.0.0/12 private range (commonly used by PGY / OrayBoxVpnEnt). */
fun isRfc1918ClassBHost(host: String): Boolean {
    val parts = host.trim().split(".")
    if (parts.size != 4) return false
    val octets = parts.map { it.toIntOrNull() ?: return false }
    if (octets.any { it !in 0..255 }) return false
    return octets[0] == 172 && octets[1] in 16..31
}

fun isCgnatMeshUrl(url: String): Boolean {
    val host = runCatching { java.net.URI(url.trim()).host }.getOrNull().orEmpty()
    return host.isNotBlank() && isCgnatMeshHost(host)
}

/** Minimal credential & failover URL contract so PilotApi is cleanly JVM unit-testable. */
interface PilotCredentialsStore {
    var baseUrl: String
    var lanUrl: String
    var remoteUrl: String
    var extraCandidateUrls: List<String>
        get() = emptyList()
        set(_) {}
    var deviceToken: String
    var stopToken: String
    var deviceName: String
    fun alternateUrl(): String?
    fun allCandidateUrls(): List<String> =
        (listOf(baseUrl, lanUrl, remoteUrl) + extraCandidateUrls)
            .map { it.trim().trimEnd('/') }
            .filter { it.isNotBlank() }
            .distinct()
}

/**
 * Persistent settings + hardware-backed Android Keystore (AES-256-GCM) storage
 * for sensitive device & stop-only tokens. Supports dual LAN / Remote HTTPS failover URLs.
 */
class PilotStore(context: Context) : PilotCredentialsStore {
    private val prefs: SharedPreferences =
        context.applicationContext.getSharedPreferences("freefall_pilot_prefs", Context.MODE_PRIVATE)

    override var baseUrl: String
        get() = prefs.getString("base_url", "") ?: ""
        set(value) {
            val clean = value.trim().trimEnd('/')
            prefs.edit().putString("base_url", clean).apply()
            if (clean.startsWith("https://") || isCgnatMeshUrl(clean)) {
                if (remoteUrl.isBlank()) remoteUrl = clean
            } else if (clean.startsWith("http://")) {
                if (lanUrl.isBlank() && clean != remoteUrl) lanUrl = clean
            }
        }

    override var lanUrl: String
        get() = prefs.getString("lan_url", "") ?: ""
        set(value) = prefs.edit().putString("lan_url", value.trim().trimEnd('/')).apply()

    override var remoteUrl: String
        get() = prefs.getString("remote_url", "") ?: ""
        set(value) = prefs.edit().putString("remote_url", value.trim().trimEnd('/')).apply()

    override var extraCandidateUrls: List<String>
        get() = (prefs.getString("extra_candidate_urls", "") ?: "")
            .split("\n")
            .map { it.trim().trimEnd('/') }
            .filter { it.isNotBlank() }
            .distinct()
        set(value) {
            val cleaned = value.map { it.trim().trimEnd('/') }.filter { it.isNotBlank() }.distinct().take(10)
            prefs.edit().putString("extra_candidate_urls", cleaned.joinToString("\n")).apply()
        }

    override var deviceToken: String
        get() = readSecret("device_token_enc", legacyKey = "device_token")
        set(value) = writeSecret("device_token_enc", "device_token", value)

    override var stopToken: String
        get() = readSecret("stop_token_enc", legacyKey = "stop_token")
        set(value) = writeSecret("stop_token_enc", "stop_token", value)

    override var deviceName: String
        get() = prefs.getString("device_name", "Windows-PC") ?: "Windows-PC"
        set(value) = prefs.edit().putString("device_name", value).apply()

    private fun hostPrefPrefix(): String {
        val raw = deviceName.ifBlank { baseUrl }.trim().lowercase()
        val safe = raw.replace(Regex("[^a-z0-9_.-]+"), "_").take(40).ifBlank { "default" }
        return "host_${safe}_"
    }

    var selectedAgent: String
        get() = prefs.getString(hostPrefPrefix() + "selected_agent", null)
            ?: prefs.getString("selected_agent", "codex")
            ?: "codex"
        set(value) = prefs.edit().putString(hostPrefPrefix() + "selected_agent", value).apply()

    var streamQuality: String
        get() = prefs.getString(hostPrefPrefix() + "stream_quality", "auto") ?: "auto"
        set(value) = prefs.edit().putString(hostPrefPrefix() + "stream_quality", value).apply()

    var phoneVoiceConsentGiven: Boolean
        get() = prefs.getBoolean("phone_voice_consent", false)
        set(value) = prefs.edit().putBoolean("phone_voice_consent", value).apply()

    // B2: Screenshots are NEVER sticky/default-on; every attachment requires explicit per-message preview.
    var attachScreenshot: Boolean
        get() = false
        set(_) {
            prefs.edit().remove("attach_screenshot").apply()
        }

    var voiceAutoSend: Boolean
        get() = prefs.getBoolean("voice_auto_send", false)
        set(value) = prefs.edit().putBoolean("voice_auto_send", value).apply()

    var autoSendRelay: Boolean
        get() = prefs.getBoolean("auto_send_relay", true)
        set(value) = prefs.edit().putBoolean("auto_send_relay", value).apply()

    var guideDismissed: Boolean
        get() = prefs.getBoolean("guide_dismissed", false)
        set(value) = prefs.edit().putBoolean("guide_dismissed", value).apply()

    var darkTheme: Boolean
        get() = prefs.getBoolean("dark_theme", false)
        set(value) = prefs.edit().putBoolean("dark_theme", value).apply()

    val isPaired: Boolean
        get() = baseUrl.isNotBlank() && deviceToken.isNotBlank()

    /** Return alternate URL (LAN <-> Remote/VPN) for automatic failover when switching WiFi/5G. */
    override fun alternateUrl(): String? {
        val cur = baseUrl
        return allCandidateUrls().firstOrNull { it != cur }
    }

    fun clearPairing() {
        prefs.edit()
            .remove("device_token")
            .remove("device_token_enc")
            .remove("stop_token")
            .remove("stop_token_enc")
            .apply()
    }

    // -- Android Keystore AES/GCM helpers -----------------------------------

    private fun getOrCreateKey(): SecretKey {
        val ks = KeyStore.getInstance(ANDROID_KEYSTORE).apply { load(null) }
        (ks.getKey(KEY_ALIAS, null) as? SecretKey)?.let { return it }
        val gen = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, ANDROID_KEYSTORE)
        gen.init(
            KeyGenParameterSpec.Builder(
                KEY_ALIAS,
                KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT,
            )
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .build(),
        )
        return gen.generateKey()
    }

    private fun writeSecret(encKey: String, legacyKey: String, plaintext: String) {
        if (plaintext.isEmpty()) {
            prefs.edit().remove(encKey).remove(legacyKey).apply()
            return
        }
        val cipher = Cipher.getInstance(TRANSFORMATION)
        cipher.init(Cipher.ENCRYPT_MODE, getOrCreateKey())
        val iv = cipher.iv
        val ct = cipher.doFinal(plaintext.toByteArray(Charsets.UTF_8))
        val packed = ByteArray(1 + iv.size + ct.size)
        packed[0] = iv.size.toByte()
        System.arraycopy(iv, 0, packed, 1, iv.size)
        System.arraycopy(ct, 0, packed, 1 + iv.size, ct.size)
        val encoded = Base64.encodeToString(packed, Base64.NO_WRAP)
        prefs.edit().putString(encKey, encoded).remove(legacyKey).apply()
    }

    private fun readSecret(encKey: String, legacyKey: String): String {
        val encoded = prefs.getString(encKey, null)
        if (!encoded.isNullOrBlank()) {
            return runCatching {
                val packed = Base64.decode(encoded, Base64.NO_WRAP)
                val ivLen = packed[0].toInt() and 0xFF
                val iv = packed.copyOfRange(1, 1 + ivLen)
                val ct = packed.copyOfRange(1 + ivLen, packed.size)
                val cipher = Cipher.getInstance(TRANSFORMATION)
                cipher.init(Cipher.DECRYPT_MODE, getOrCreateKey(), GCMParameterSpec(128, iv))
                String(cipher.doFinal(ct), Charsets.UTF_8)
            }.getOrDefault("")
        }
        // One-time migration from older plaintext SharedPreferences
        val legacy = prefs.getString(legacyKey, null)
        if (!legacy.isNullOrBlank()) {
            runCatching { writeSecret(encKey, legacyKey, legacy) }
            return legacy
        }
        return ""
    }

    companion object {
        private const val ANDROID_KEYSTORE = "AndroidKeyStore"
        private const val KEY_ALIAS = "freefall_pilot_aes_key_v1"
        private const val TRANSFORMATION = "AES/GCM/NoPadding"
    }
}
