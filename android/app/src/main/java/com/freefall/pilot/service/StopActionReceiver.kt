package com.freefall.pilot.service

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import com.freefall.pilot.data.PilotStore
import com.freefall.pilot.net.PilotApi
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch

/**
 * Handles one-tap Emergency Stop directly from the lock-screen / notification shade
 * using the low-privilege stop-only token (X-Stop-Token).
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
                api.emergencyStop()
            } finally {
                pending.finish()
            }
        }
    }

    companion object {
        const val ACTION_ESTOP = "com.freefall.pilot.ACTION_ESTOP"
    }
}
