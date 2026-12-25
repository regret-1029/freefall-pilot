package com.freefall.pilot.ui

import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.journeyapps.barcodescanner.ScanContract
import com.journeyapps.barcodescanner.ScanOptions

@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun PairingScreen(vm: PilotViewModel, state: PilotUiState) {
    var manual by remember { mutableStateOf(false) }
    var url by remember { mutableStateOf(state.baseUrl) }
    var code by remember { mutableStateOf("") }
    val camera = rememberLauncherForActivityResult(ScanContract()) { result ->
        result.contents?.takeIf { it.isNotBlank() }?.let(vm::pairFromQr)
    }
    val cs = MaterialTheme.colorScheme
    val busy = state.pairingBusy
    val error = state.pairingError
    BoxWithConstraints(Modifier.fillMaxSize().background(Brush.verticalGradient(
        listOf(cs.secondaryContainer.copy(.55f), cs.background, cs.background),
    )), contentAlignment = Alignment.Center) {
        val height = maxHeight
        val small = height < 690.dp
        Column(
            Modifier.widthIn(max = 480.dp).fillMaxHeight().verticalScroll(rememberScrollState())
                .heightIn(min = height).padding(horizontal = 24.dp, vertical = 12.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                PilotWordmark()
                Spacer(Modifier.weight(1f))
                IconButton(onClick = vm::toggleTheme) {
                    Icon(if (state.darkTheme) Icons.Outlined.LightMode else Icons.Outlined.DarkMode,
                        "切换外观", Modifier.size(22.dp))
                }
            }
            Spacer(Modifier.weight(.7f))
            Horizon(Modifier.fillMaxWidth().height(if (small) 160.dp else 218.dp))
            Text("连接你的电脑", fontSize = if (small) 27.sp else 30.sp, lineHeight = 40.sp,
                letterSpacing = 1.sp, fontWeight = FontWeight.Bold)
            Spacer(Modifier.height(12.dp))
            Text("在电脑浏览器打开下方地址（127.0.0.1 仅限本机电脑打开）\n然后用手机扫描网页上的配对二维码", color = cs.onSurfaceVariant,
                style = MaterialTheme.typography.bodyLarge, textAlign = TextAlign.Center)
            Spacer(Modifier.height(16.dp))
            Surface(color = cs.surfaceVariant, shape = CircleShape) {
                Row(Modifier.padding(horizontal = 14.dp, vertical = 9.dp),
                    verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Icon(Icons.Outlined.Computer, null, Modifier.size(17.dp), tint = cs.onSurfaceVariant)
                    Text("http://127.0.0.1:8790/pair", fontFamily = FontFamily.Monospace, fontSize = 13.sp)
                }
            }
            Spacer(Modifier.weight(1.35f))
            if (!error.isNullOrBlank() && !manual) {
                Text(error, color = cs.error, style = MaterialTheme.typography.bodyMedium, textAlign = TextAlign.Center)
            }
            Spacer(Modifier.height(20.dp))
            Button(onClick = {
                camera.launch(ScanOptions().apply {
                    setDesiredBarcodeFormats(ScanOptions.QR_CODE)
                    setPrompt("对准电脑上的配对二维码")
                    setOrientationLocked(true)
                })
            }, enabled = !busy, modifier = Modifier.fillMaxWidth().heightIn(min = 58.dp)) {
                if (busy) CircularProgressIndicator(Modifier.size(20.dp), strokeWidth = 2.dp)
                else Icon(Icons.Outlined.QrCodeScanner, null, Modifier.size(22.dp))
                Spacer(Modifier.width(10.dp))
                Text(if (busy) "正在配对…" else "扫码连接", style = MaterialTheme.typography.titleMedium)
            }
            Spacer(Modifier.height(6.dp))
            TextButton(onClick = { manual = true }, enabled = !busy, modifier = Modifier.heightIn(min = 50.dp)) {
                Text("手动输入配对码", color = cs.onSurfaceVariant, fontSize = 15.sp)
                Icon(Icons.Outlined.ChevronRight, null, Modifier.size(18.dp), tint = cs.onSurfaceVariant)
            }
        }
    }

    if (manual) {
        ModalBottomSheet(onDismissRequest = { manual = false }, containerColor = cs.surface,
            sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)) {
            Column(Modifier.fillMaxWidth().imePadding().verticalScroll(rememberScrollState()).padding(horizontal = 22.dp),
                verticalArrangement = Arrangement.spacedBy(14.dp)) {
                Text("手动配对", style = MaterialTheme.typography.headlineSmall)
                Text("请填写电脑配对页显示的局域网/组网地址（不要填 127.0.0.1）和一次性配对码。", color = cs.onSurfaceVariant)
                OutlinedTextField(value = url, onValueChange = { url = it }, label = { Text("电脑地址") },
                    placeholder = { Text("http://192.168.1.10:8790") }, shape = RoundedCornerShape(16.dp),
                    singleLine = true, modifier = Modifier.fillMaxWidth(),
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri, imeAction = ImeAction.Next))
                OutlinedTextField(value = code, onValueChange = { code = it }, label = { Text("一次性配对码") },
                    singleLine = true, modifier = Modifier.fillMaxWidth(), shape = RoundedCornerShape(16.dp),
                    visualTransformation = PasswordVisualTransformation(),
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password, imeAction = ImeAction.Done),
                    keyboardActions = KeyboardActions(onDone = { if (!busy) vm.pairManual(url.trim(), code.trim()) }))
                if (!error.isNullOrBlank()) Text(error, color = cs.error)
                Button(onClick = { vm.pairManual(url.trim(), code.trim()) }, enabled = !busy && url.isNotBlank() && code.isNotBlank(),
                    modifier = Modifier.fillMaxWidth().heightIn(min = 54.dp)) {
                    Text(if (busy) "正在配对…" else "连接电脑")
                }
                Spacer(Modifier.height(16.dp))
            }
        }
    }
}
