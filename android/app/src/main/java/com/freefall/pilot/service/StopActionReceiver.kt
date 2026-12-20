package com.freefall.pilot.service

import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import androidx.core.app.NotificationCompat
import com.freefall.pilot.MainActivity
import com.freefall.pilot.R
import com.freefall.pilot.data.PilotStore
import com.freefall.pilot.net.PilotApi
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch

/**
 * Handles one-tap Emergency Stop directly from the lock-screen / notification shade
 * using the low-privilege stop-only token (X-Stop-Token), and posts visible confirmation
 * or failure feedback so a failed/partial E-Stop is NEVER silent.
 */
class StopActionReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent?) {
        if (intent?.action != ACTION_ESTOP) return
        val pending = goAsync()
        val appCtx = context.applicationContext
        CoroutineScope(Dispatchers.IO).launch {
            try {
                val store = PilotStore(appCtx)
                val api = PilotApi(store)
                val res = api.emergencyStop()
                val receipt = res.data
                val (title, body) = when {
                    receipt != null && receipt.stopStatus == "confirmed" ->
                        "急停已确认生效" to "本机输入与任务已停止（${receipt.elapsedMs}ms），如需继续请打开 App 恢复控制"
                    receipt != null && receipt.stopStatus == "partial" ->
                        "本机已停止，仍有外部任务需核查" to "本机输入已锁定，但仍有 ${receipt.unconfirmedCount.coerceAtLeast(1)} 项外部执行未确认停止，请点开查看"
                    else ->
                        "急停未确认送达！" to (res.message.ifBlank { "请求超时或网络异常，请立即检查连接和电脑状态" })
                }
                postReceiptNotification(appCtx, title, body)
            } finally {
                pending.finish()
            }
        }
    }

    private fun postReceiptNotification(ctx: Context, title: String, body: String) {
        val openIntent = PendingIntent.getActivity(
            ctx, 21, Intent(ctx, MainActivity::class.java),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val notif = NotificationCompat.Builder(ctx, PilotForegroundService.CHANNEL_ALERTS)
            .setSmallIcon(R.drawable.ic_stat_pilot)
            .setContentTitle(title)
            .setContentText(body)
            .setStyle(NotificationCompat.BigTextStyle().bigText(body))
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setAutoCancel(true)
            .setContentIntent(openIntent)
            .build()
        runCatching {
            ctx.getSystemService(NotificationManager::class.java).notify(STOP_RECEIPT_NOTIF_ID, notif)
        }
    }

    companion object {
        const val ACTION_ESTOP = "com.freefall.pilot.ACTION_ESTOP"
        private const val STOP_RECEIPT_NOTIF_ID = 1003
    }
}
