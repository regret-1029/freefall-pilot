package com.freefall.pilot

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.viewModels
import com.freefall.pilot.ui.PilotAppRoot
import com.freefall.pilot.ui.PilotViewModel

class MainActivity : ComponentActivity() {
    private val vm: PilotViewModel by viewModels()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        setContent {
            PilotAppRoot(vm)
        }
    }

    override fun onStart() {
        super.onStart()
        vm.onForegroundChanged(true)
    }

    override fun onStop() {
        vm.onForegroundChanged(false)
        super.onStop()
    }
}
