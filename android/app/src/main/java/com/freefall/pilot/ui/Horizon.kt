package com.freefall.pilot.ui

import androidx.compose.animation.core.*
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.*
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.*
import androidx.compose.ui.graphics.drawscope.*
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlin.math.min

@Composable
internal fun PilotWordmark() {
    val color = MaterialTheme.colorScheme.onBackground
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        Canvas(Modifier.size(33.dp)) {
            scale(size.width / 36f, pivot = Offset.Zero) {
                drawPath(Path().apply {
                    moveTo(1f, 25f)
                    cubicTo(10f, 20f, 14f, 8f, 23f, 2f)
                    cubicTo(20f, 9f, 18f, 16f, 20f, 22f)
                    quadraticTo(9f, 22f, 1f, 25f)
                }, color)
                drawPath(Path().apply {
                    moveTo(25f, 6f)
                    quadraticTo(25f, 16f, 34f, 24f)
                    lineTo(23f, 22f)
                    quadraticTo(21f, 15f, 25f, 6f)
                }, Color(0xFF4288EF))
                drawPath(Path().apply {
                    moveTo(1f, 28f)
                    cubicTo(12f, 22f, 23f, 27f, 35f, 26f)
                    cubicTo(23f, 36f, 14f, 28f, 1f, 28f)
                }, color)
            }
        }
        Text("掌舵", color = color, fontWeight = FontWeight.Bold, fontSize = 22.sp, letterSpacing = 1.sp)
    }
}

private fun DrawScope.polygon(brush: Brush, vararg xy: Float) {
    drawPath(Path().apply {
        moveTo(xy[0], xy[1])
        for (i in 2 until xy.size step 2) lineTo(xy[i], xy[i + 1])
        close()
    }, brush)
}

/** A calm horizon. Only the small boat layer moves; desktop frames never need to be redrawn for it. */
@Composable
internal fun Horizon(modifier: Modifier = Modifier) {
    val night = MaterialTheme.colorScheme.background.luminance() < .3f
    val blue = if (night) Color(0xFF88B9FF) else Color(0xFF2363B3)
    val ink = if (night) Color(0xFFCADFFB) else Color(0xFF183661)
    val paper = MaterialTheme.colorScheme.background
    val breeze = rememberInfiniteTransition(label = "sail")
    val tide = breeze.animateFloat(
        -1f, 1f, infiniteRepeatable(tween(3200, easing = FastOutSlowInEasing), RepeatMode.Reverse),
        label = "tide",
    )

    Box(modifier, contentAlignment = Alignment.Center) {
        Canvas(Modifier.fillMaxSize()) {
            val unit = min(size.width / 400f, size.height / 226f)
            if (unit <= 0f) return@Canvas
            translate(center.x - 200 * unit, center.y - 113 * unit) {
                scale(unit, pivot = Offset.Zero) {
                    drawCircle(Brush.radialGradient(
                        listOf(blue.copy(.14f), blue.copy(0f)), Offset(199f, 133f), 111f,
                    ), 111f, Offset(199f, 133f))
                    drawCircle(Brush.verticalGradient(
                        listOf(Color(0xFFFFB481).copy(.86f), Color(0xFFFFD8AE).copy(.25f)), 66f, 122f,
                    ), 27f, Offset(249f, 95f))
                    for (i in 0..2) {
                        val shift = i * 8f
                        val hill = Path().apply {
                            moveTo(0f, 124f)
                            quadraticTo(35f, 117f + shift, 60f, 108f + shift)
                            cubicTo(98f, 89f + shift, 76f, 102f + shift, 122f, 110f + shift)
                            cubicTo(143f, 113f + shift, 174f, 130f, 227f, 128f)
                            cubicTo(260f, 121f, 278f + shift, 88f + shift, 308f + shift, 99f + shift)
                            quadraticTo(360f, 113f + shift, 400f, 125f)
                            lineTo(400f, 132f + i * 3)
                            lineTo(0f, 132f + i * 3)
                            close()
                        }
                        drawPath(hill, Brush.horizontalGradient(
                            listOf(blue.copy(0f), blue.copy(.10f), blue.copy(.16f), blue.copy(.11f), blue.copy(0f)), 14f, 386f,
                        ))
                    }
                    drawOval(Brush.radialGradient(
                        listOf(blue.copy(.19f), blue.copy(0f)), Offset(201f, 133f), 133f,
                    ), Offset(68f, 138f), androidx.compose.ui.geometry.Size(266f, 3f))
                    // Interrupted lines leave narrow highlights between the swells.
                    for (i in 0..44) {
                        val y = 141f + (i * 17 % 57)
                        val x = 200f + (i * 83 % 259 - 130) * (1f - (y - 140f) / 110f)
                        val length = 3f + i * 37 % 27
                        drawLine(blue.copy((205f - y) * .0039f), Offset(x - length, y), Offset(x + length, y),
                            strokeWidth = if (i % 6 == 0) 1.8f else 1f, cap = StrokeCap.Round)
                    }
                    for (i in 0..11) {
                        val y = 152f + i * 4.6f
                        val x = 196f + (i * 17 % 14 - 7)
                        val w = (13 - i) * 1.6f
                        drawLine(blue.copy(.45f - i * .035f), Offset(x - w, y), Offset(x + w, y), 2.8f, StrokeCap.Round)
                    }
                    for ((x, y, s) in listOf(Triple(112f, 76f, .86f), Triple(134f, 59f, 1f), Triple(260f, 44f, .67f))) {
                        translate(x, y) {
                            scale(s, pivot = Offset.Zero) {
                                drawPath(Path().apply {
                                    moveTo(-10f, -3f)
                                    quadraticTo(-3f, -3f, 0f, 2f)
                                    quadraticTo(2f, -5f, 11f, -7f)
                                }, ink.copy(.7f), style = Stroke(1.6f, cap = StrokeCap.Round))
                            }
                        }
                    }
                }
            }
        }
        // The boat has its own small layer so the background stays fixed.
        Canvas(Modifier.fillMaxSize().graphicsLayer {
            translationY = tide.value * size.height * .007f
            rotationZ = tide.value * 1.3f
        }) {
            val unit = min(size.width / 400f, size.height / 226f)
            if (unit <= 0f) return@Canvas
            translate(center.x - 200 * unit, center.y - 113 * unit) {
                scale(unit, pivot = Offset.Zero) {
                    val bright = Color(0xFF5C9EFF)
                    val shadow = Color(0xFF1A4797)
                    val navy = if (night) Color(0xFF6999EB) else Color(0xFF102E58)
                    drawLine(navy, Offset(208f, 27f), Offset(195f, 141f), 1.65f)
                    drawPath(Path().apply {
                        moveTo(208f, 28f)
                        quadraticTo(202f, 24f, 191f, 30f)
                        quadraticTo(197f, 31f, 207f, 35f)
                    }, Color(0xFFFA7556))
                    drawPath(Path().apply {
                        moveTo(203f, 40f)
                        cubicTo(185f, 58f, 157f, 92f, 148f, 131f)
                        quadraticTo(170f, 122f, 192f, 127f)
                        close()
                    }, Brush.linearGradient(listOf(Color(0xFF99CCFF), bright, shadow),
                        Offset(157f, 51f), Offset(187f, 128f)))
                    drawPath(Path().apply {
                        moveTo(203f, 40f)
                        quadraticTo(167f, 95f, 170f, 125f)
                        lineTo(192f, 127f)
                        close()
                    }, Brush.linearGradient(listOf(Color.White.copy(.15f), Color(0xFF123E91).copy(.66f)),
                        Offset(193f, 51f), Offset(190f, 130f)))
                    drawPath(Path().apply {
                        moveTo(211f, 51f)
                        quadraticTo(217f, 96f, 246f, 129f)
                        quadraticTo(227f, 121f, 201f, 127f)
                        close()
                    }, Brush.linearGradient(listOf(Color.White, Color(0xFFE1F1FF), Color(0xFF88BBF9)),
                        Offset(208f, 60f), Offset(229f, 123f)))
                    polygon(SolidColor(Color(0xFFB4D4FF)), 211f, 56f, 213f, 124f, 201f, 127f)
                    polygon(SolidColor(navy), 174f, 138f, 179f, 131f, 210f, 131f, 217f, 138f)
                    polygon(SolidColor(paper), 184f, 133f, 207f, 133f, 210f, 136f, 181f, 136f)
                    polygon(SolidColor(navy), 145f, 137f, 254f, 133f, 233f, 148f, 163f, 148f)
                    polygon(SolidColor(bright), 153f, 140f, 247f, 137f, 243f, 140f, 158f, 143f)
                    drawLine(paper, Offset(153f, 149f), Offset(248f, 149f), 2f)
                }
            }
        }
    }
}
