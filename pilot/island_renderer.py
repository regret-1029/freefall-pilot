"""100% original MIT obsidian liquid-glass Dynamic Island renderer (Pillow 2x SSAA + spring physics).

Produces premultiplied BGRA frames for native Windows `UpdateLayeredWindow` (`ULW_ALPHA`):
- True per-pixel 8-bit alpha translucency (soft floating drop shadow + specular liquid-glass rim).
- 2x supersampled anti-aliased pill geometry & per-AI glowing vector emblems.
- Smooth second-order spring physics for organic expand / collapse morphing.
- 60fps micro-animations: 7-bar reactive voice waveform, liquid shimmer progress bar,
  orbital spinner arc, breathing approval/estop aura, and checkmark pulse.
- Backdrop LRU cache so steady-state animation frames render in ~1-3ms.
"""

from __future__ import annotations

import math
import os
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

from PIL import Image, ImageDraw, ImageFilter, ImageFont

# Brand accent RGB palette aligned 1:1 with Android Theme.kt `agentVisual()`
TOOL_ACCENTS: dict[str, tuple[int, int, int]] = {
    "codex": (20, 148, 118),       # Mobile Codex emerald-teal (#147963 lifted for dark obsidian)
    "gpt": (20, 148, 118),
    "gemini": (66, 136, 239),      # Mobile Gemini / PilotWordmark sapphire blue (#1A73E8/#4288EF)
    "antigravity": (118, 110, 235),# Mobile Antigravity indigo (#5851CD lifted)
    "dsh": (76, 130, 236),         # Mobile DeepSeek ocean blue (#285DCD lifted)
    "deepseek": (76, 130, 236),
    "doubao": (222, 92, 152),      # Mobile Doubao rose-magenta (#B63F77 lifted)
    "豆包": (222, 92, 152),
    "workbuddy": (218, 128, 54),   # Mobile WorkBuddy terracotta amber (#AA531B lifted)
    "freefall": (34, 152, 212),    # Mobile Freefall ocean cyan (#0974A9 lifted)
}

PHASE_ACCENTS: dict[str, tuple[int, int, int]] = {
    "listening": (56, 189, 248),
    "switching": (96, 165, 250),
    "running": (52, 211, 153),
    "confirm": (245, 158, 11),
    "estop": (239, 68, 68),
    "failed": (239, 68, 68),
    "done": (16, 185, 129),
    "ready": (56, 189, 248),
    "idle": (100, 116, 139),
}


def resolve_accent_rgb(phase: str, tool_name: str = "") -> tuple[int, int, int]:
    """Choose crisp semantic accent color: safety states override tool colors."""
    p = (phase or "idle").lower()
    if p in ("estop", "failed", "confirm"):
        return PHASE_ACCENTS[p]
    key = (tool_name or "").strip().lower()
    for token, rgb in TOOL_ACCENTS.items():
        if token in key:
            return rgb
    return PHASE_ACCENTS.get(p, (56, 189, 248))


def resolve_tool_kind(phase: str, tool_name: str = "") -> str:
    """Return vector emblem kind for the left badge."""
    p = (phase or "idle").lower()
    if p == "estop":
        return "estop"
    if p == "failed":
        return "failed"
    if p == "confirm":
        return "confirm"
    if p == "listening":
        return "mic"
    if p == "done":
        return "check"
    key = (tool_name or "").strip().lower()
    if "gemini" in key:
        return "gemini"
    if "codex" in key or "gpt" in key:
        return "codex"
    if "antigravity" in key or "agy" in key:
        return "orbit"
    if "deepseek" in key or "dsh" in key:
        return "deepseek"
    if "doubao" in key or "豆包" in key:
        return "spark"
    if "workbuddy" in key:
        return "briefcase"
    return "sail"


@dataclass
class SpringValue:
    """Second-order damped spring for Apple/Lume-like smooth morphing with subtle overshoot."""

    value: float
    velocity: float = 0.0
    stiffness: float = 260.0
    damping: float = 24.0

    def step(self, target: float, dt: float) -> float:
        clamped_dt = min(max(dt, 0.001), 0.05)
        # Sub-step for unconditional stability on frame hiccups
        sub = 2
        h = clamped_dt / sub
        for _ in range(sub):
            force = (target - self.value) * self.stiffness
            accel = force - self.velocity * self.damping
            self.velocity += accel * h
            self.value += self.velocity * h
        if abs(target - self.value) < 0.08 and abs(self.velocity) < 0.35:
            self.value = target
            self.velocity = 0.0
        return self.value


def _find_font_path(bold: bool) -> str | None:
    windir = os.environ.get("WINDIR", r"C:\Windows")
    fonts_dir = os.path.join(windir, "Fonts")
    candidates = (
        ("msyhbd.ttc", "segoeuib.ttf", "simhei.ttf", "msyh.ttc")
        if bold
        else ("msyh.ttc", "segoeui.ttf", "simhei.ttf", "msyhbd.ttc")
    )
    for name in candidates:
        p = os.path.join(fonts_dir, name)
        if os.path.exists(p):
            return p
    return None


class IslandRenderer:
    """High-DPI obsidian liquid-glass capsule renderer with cached shadows & 2x SSAA emblems."""

    def __init__(self) -> None:
        self._font_cache: dict[tuple[bool, int], ImageFont.FreeTypeFont | ImageFont.ImageFont] = {}
        self._backdrop_cache: OrderedDict[tuple[int, int, int, tuple[int, int, int]], Image.Image] = OrderedDict()
        self._bold_path = _find_font_path(True)
        self._reg_path = _find_font_path(False)

    def _font(self, size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        sz = max(9, int(round(size)))
        key = (bold, sz)
        cached = self._font_cache.get(key)
        if cached is not None:
            return cached
        path = self._bold_path if bold else self._reg_path
        font: ImageFont.FreeTypeFont | ImageFont.ImageFont
        if path:
            try:
                font = ImageFont.truetype(path, sz)
            except Exception:
                font = ImageFont.load_default()
        else:
            font = ImageFont.load_default()
        self._font_cache[key] = font
        return font

    def measure_target_size(
        self,
        *,
        phase: str,
        title: str,
        subtitle: str,
        scale: float = 1.0,
    ) -> tuple[int, int]:
        """Compute ideal physical pill (width, height) cleanly fitting text + badge + right widget."""
        s = max(0.85, min(2.5, float(scale)))
        f_title = self._font(round(13.5 * s), bold=True)
        f_sub = self._font(round(10.5 * s), bold=False)

        dummy = ImageDraw.Draw(Image.new("RGBA", (8, 8), (0, 0, 0, 0)))
        tb = dummy.textbbox((0, 0), title or "掌舵", font=f_title)
        tw = max(0, tb[2] - tb[0])
        sw = 0
        if subtitle:
            sb = dummy.textbbox((0, 0), subtitle, font=f_sub)
            sw = max(0, sb[2] - sb[0])

        text_w = max(tw, sw)
        left_w = round(42 * s)
        right_extra = round(
            {
                "listening": 58,
                "confirm": 56,
                "estop": 34,
                "switching": 32,
                "running": 28,
            }.get(phase, 22)
            * s
        )
        pad_x = round(18 * s)
        pill_w = max(round(196 * s), min(round(440 * s), left_w + text_w + right_extra + pad_x))
        base_h = 52 if subtitle else 42
        if phase == "confirm":
            base_h = max(base_h, 54)
        pill_h = round(base_h * s)
        # Snap to even integers so 2x supersampling and pill radii stay pixel-symmetric
        return (pill_w + (pill_w % 2)), (pill_h + (pill_h % 2))

    def _get_glass_backdrop(
        self,
        pill_w: int,
        pill_h: int,
        pad: int,
        accent: tuple[int, int, int],
    ) -> Image.Image:
        """Build (or fetch cached) 2x-supersampled obsidian liquid-glass capsule + soft ambient shadow."""
        # Bucket width to multiples of 4px while morphing to maximize cache reuse
        bw = max(40, (pill_w // 4) * 4)
        bh = max(24, (pill_h // 2) * 2)
        key = (bw, bh, pad, accent)
        hit = self._backdrop_cache.get(key)
        if hit is not None:
            self._backdrop_cache.move_to_end(key)
            return hit

        cw = bw + pad * 2
        ch = bh + pad * 2
        ss = 2
        scw, sch = cw * ss, ch * ss
        spad = pad * ss
        sbw, sbh = bw * ss, bh * ss
        srad = sbh // 2
        ar, ag, ab = accent

        # 1. Soft ambient floating drop shadow (offset downward slightly)
        shadow_layer = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        sd = ImageDraw.Draw(shadow_layer)
        sd.rounded_rectangle(
            (pad, pad + max(3, pad // 5), pad + bw - 1, pad + bh + max(2, pad // 5) - 1),
            radius=bh // 2,
            fill=(2, 6, 16, 138),
        )
        shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=max(4.0, pad * 0.42)))

        # Subtle colored aura under the left icon side
        aura = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        ad = ImageDraw.Draw(aura)
        aura_r = int(bh * 0.52)
        acx = pad + int(bh * 0.65)
        acy = pad + bh // 2
        ad.ellipse((acx - aura_r, acy - aura_r, acx + aura_r, acy + aura_r), fill=(ar, ag, ab, 46))
        aura = aura.filter(ImageFilter.GaussianBlur(radius=max(5.0, pad * 0.55)))
        shadow_layer = Image.alpha_composite(shadow_layer, aura)

        # 2. High-res 2x SSAA obsidian liquid-glass body
        hi = Image.new("RGBA", (scw, sch), (0, 0, 0, 0))
        mask = Image.new("L", (scw, sch), 0)
        md = ImageDraw.Draw(mask)
        md.rounded_rectangle(
            (spad, spad, spad + sbw - 1, spad + sbh - 1),
            radius=srad,
            fill=255,
        )

        # Vertical obsidian gradient with slight cool tint + top glass sheen
        grad = Image.new("RGBA", (1, sbh), (0, 0, 0, 0))
        for y in range(sbh):
            t = y / max(1, sbh - 1)
            # Obsidian deep navy-black: #0C1220 -> #070B14 -> #111A2B
            r = int(13 + 6 * (1 - t) + ar * 0.045 * (1 - t))
            g = int(17 + 7 * (1 - t) + ag * 0.045 * (1 - t))
            b = int(28 + 10 * (1 - t) + ab * 0.055 * (1 - t))
            alpha = int(242 - 12 * t)
            # Top specular liquid-glass highlight sheen (top 34%)
            if t < 0.34:
                sheen = ((0.34 - t) / 0.34) ** 1.7
                r = min(255, int(r + 36 * sheen))
                g = min(255, int(g + 40 * sheen))
                b = min(255, int(b + 50 * sheen))
            grad.putpixel((0, y), (r, g, b, alpha))
        grad_full = grad.resize((sbw, sbh), Image.Resampling.BILINEAR)
        body_layer = Image.new("RGBA", (scw, sch), (0, 0, 0, 0))
        body_layer.paste(grad_full, (spad, spad))

        # Soft internal accent radial wash behind left badge (clipped inside pill)
        wash = Image.new("RGBA", (scw, sch), (0, 0, 0, 0))
        wd = ImageDraw.Draw(wash)
        wr = int(sbh * 0.72)
        wcx = spad + int(sbh * 0.56)
        wcy = spad + sbh // 2
        wd.ellipse((wcx - wr, wcy - wr, wcx + wr, wcy + wr), fill=(ar, ag, ab, 44))
        wash = wash.filter(ImageFilter.GaussianBlur(radius=max(6.0, sbh * 0.24)))
        body_layer = Image.alpha_composite(body_layer, wash)

        hi.paste(body_layer, (0, 0), mask)

        # Crisp 1px dual-tone glass rim (outer subtle white-tinted accent + inner dark bevel)
        hd = ImageDraw.Draw(hi)
        rim_r = min(255, int(ar * 0.45 + 145))
        rim_g = min(255, int(ag * 0.45 + 150))
        rim_b = min(255, int(ab * 0.45 + 165))
        hd.rounded_rectangle(
            (spad, spad, spad + sbw - 1, spad + sbh - 1),
            radius=srad,
            outline=(rim_r, rim_g, rim_b, 92),
            width=2,
        )
        # Top inner specular edge highlight
        hd.rounded_rectangle(
            (spad + 2, spad + 2, spad + sbw - 3, spad + sbh - 3),
            radius=max(2, srad - 2),
            outline=(255, 255, 255, 28),
            width=1,
        )

        pill_img = hi.resize((cw, ch), Image.Resampling.LANCZOS)
        composed = Image.alpha_composite(shadow_layer, pill_img)

        self._backdrop_cache[key] = composed
        while len(self._backdrop_cache) > 36:
            self._backdrop_cache.popitem(last=False)
        return composed

    def _draw_emblem(
        self,
        canvas: Image.Image,
        *,
        cx: int,
        cy: int,
        radius: int,
        kind: str,
        accent: tuple[int, int, int],
        phase: str,
        t: float,
    ) -> None:
        """Draw crisp 2x-supersampled glowing circular badge + vector icon."""
        ss = 2
        box = (radius + 6) * 2
        hi = Image.new("RGBA", (box * ss, box * ss), (0, 0, 0, 0))
        d = ImageDraw.Draw(hi, "RGBA")
        hcx = hcy = (box * ss) // 2
        hr = radius * ss
        ar, ag, ab = accent

        # Soft badge pill circle background
        pulse = 0.5 + 0.5 * math.sin(t * 4.5)
        bg_alpha = int(52 + 24 * pulse) if phase in ("listening", "confirm", "estop", "running") else 48
        d.ellipse((hcx - hr, hcy - hr, hcx + hr, hcy + hr), fill=(ar, ag, ab, bg_alpha))
        d.ellipse((hcx - hr, hcy - hr, hcx + hr, hcy + hr), outline=(ar, ag, ab, 175), width=2)

        # Rotating orbital shimmer arc when running
        if phase == "running":
            start_deg = (t * 220.0) % 360.0
            d.arc(
                (hcx - hr - 2, hcy - hr - 2, hcx + hr + 2, hcy + hr + 2),
                start=start_deg,
                end=start_deg + 105.0,
                fill=(min(255, ar + 60), min(255, ag + 60), min(255, ab + 60), 235),
                width=3,
            )

        fg = (244, 248, 255, 248)
        ic = hr * 0.52

        if kind == "mic":
            # Crisp microphone glyph
            mw = ic * 0.48
            mh = ic * 0.72
            d.rounded_rectangle(
                (hcx - mw, hcy - mh, hcx + mw, hcy + mh * 0.35),
                radius=max(2, int(mw)),
                fill=fg,
            )
            d.arc(
                (hcx - ic * 0.72, hcy - ic * 0.25, hcx + ic * 0.72, hcy + ic * 0.78),
                start=0,
                end=180,
                fill=fg,
                width=max(2, int(hr * 0.14)),
            )
            d.line((hcx, hcy + ic * 0.75, hcx, hcy + ic * 1.05), fill=fg, width=max(2, int(hr * 0.14)))
        elif kind == "gemini":
            # 4-point Gemini star
            r_out = ic * 1.05
            r_in = ic * 0.30
            pts: list[tuple[float, float]] = []
            for i in range(8):
                ang = (i * math.pi / 4.0) - math.pi / 2.0
                rad = r_out if i % 2 == 0 else r_in
                pts.append((hcx + math.cos(ang) * rad, hcy + math.sin(ang) * rad))
            d.polygon(pts, fill=fg)
        elif kind == "codex":
            # Terminal prompt `>_`
            w = max(2, int(hr * 0.16))
            d.line(
                [(hcx - ic * 0.7, hcy - ic * 0.5), (hcx - ic * 0.08, hcy), (hcx - ic * 0.7, hcy + ic * 0.5)],
                fill=fg,
                width=w,
                joint="curve",
            )
            d.line([(hcx + ic * 0.08, hcy + ic * 0.5), (hcx + ic * 0.75, hcy + ic * 0.5)], fill=fg, width=w)
        elif kind == "estop":
            # Solid stop square
            s = ic * 0.68
            d.rounded_rectangle((hcx - s, hcy - s, hcx + s, hcy + s), radius=max(2, int(s * 0.25)), fill=fg)
        elif kind == "failed":
            # Crisp X
            s = ic * 0.65
            w = max(2, int(hr * 0.18))
            d.line((hcx - s, hcy - s, hcx + s, hcy + s), fill=fg, width=w)
            d.line((hcx + s, hcy - s, hcx - s, hcy + s), fill=fg, width=w)
        elif kind == "confirm":
            # Bold exclamation mark
            w = max(3, int(hr * 0.2))
            d.line((hcx, hcy - ic * 0.78, hcx, hcy + ic * 0.18), fill=fg, width=w)
            dot_r = max(2, int(hr * 0.14))
            d.ellipse((hcx - dot_r, hcy + ic * 0.55 - dot_r, hcx + dot_r, hcy + ic * 0.55 + dot_r), fill=fg)
        elif kind == "check":
            w = max(2, int(hr * 0.18))
            d.line(
                [(hcx - ic * 0.65, hcy + ic * 0.05), (hcx - ic * 0.15, hcy + ic * 0.55), (hcx + ic * 0.72, hcy - ic * 0.52)],
                fill=fg,
                width=w,
                joint="curve",
            )
        elif kind == "orbit":
            d.ellipse((hcx - ic * 0.85, hcy - ic * 0.42, hcx + ic * 0.85, hcy + ic * 0.42), outline=fg, width=max(2, int(hr * 0.12)))
            dr = max(2, int(ic * 0.34))
            d.ellipse((hcx - dr, hcy - dr, hcx + dr, hcy + dr), fill=fg)
        else:
            # Pilot crisp sailboat emblem
            d.polygon(
                [
                    (hcx + ic * 0.05, hcy - ic * 0.9),
                    (hcx + ic * 0.05, hcy + ic * 0.42),
                    (hcx - ic * 0.78, hcy + ic * 0.42),
                ],
                fill=fg,
            )
            d.polygon(
                [
                    (hcx + ic * 0.22, hcy - ic * 0.45),
                    (hcx + ic * 0.82, hcy + ic * 0.42),
                    (hcx + ic * 0.22, hcy + ic * 0.42),
                ],
                fill=(min(255, ar + 90), min(255, ag + 90), min(255, ab + 90), 255),
            )
            d.line((hcx - ic * 0.78, hcy + ic * 0.68, hcx + ic * 0.82, hcy + ic * 0.68), fill=fg, width=max(2, int(hr * 0.14)))

        badge_img = hi.resize((box, box), Image.Resampling.LANCZOS)
        canvas.alpha_composite(badge_img, (cx - box // 2, cy - box // 2))

    def render_frame(
        self,
        *,
        phase: str,
        title: str,
        subtitle: str,
        tool_name: str,
        pill_w: int,
        pill_h: int,
        scale: float,
        t: float,
        alpha_factor: float = 1.0,
    ) -> tuple[Image.Image, int]:
        """Render one complete RGBA frame (capsule + soft shadow + animations) and return (image, pad)."""
        s = max(0.85, min(2.5, float(scale)))
        pad = max(12, round(18 * s))
        bw = max(48, (int(round(pill_w)) // 4) * 4)
        bh = max(28, (int(round(pill_h)) // 2) * 2)
        accent = resolve_accent_rgb(phase, tool_name)
        ar, ag, ab = accent

        base = self._get_glass_backdrop(bw, bh, pad, accent).copy()
        # Draw translucent dynamic elements onto an overlay layer and Porter-Duff composite so
        # semi-transparent strokes/tracks never punch alpha holes into the obsidian glass body.
        overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
        d = ImageDraw.Draw(overlay)

        # 1. Breathing perimeter rim pulse for urgent / active phases
        if phase in ("confirm", "estop", "listening"):
            pulse = 0.5 + 0.5 * math.sin(t * (6.2 if phase == "estop" else 4.2))
            glow_a = int(65 + 115 * pulse)
            d.rounded_rectangle(
                (pad, pad, pad + bw - 1, pad + bh - 1),
                radius=bh // 2,
                outline=(ar, ag, ab, glow_a),
                width=max(1, round(1.5 * s)),
            )

        # 2. Bottom interior liquid-light shimmer progress bar when running
        if phase == "running" and bw > 80:
            bar_margin = max(14, bh // 2)
            bar_y = pad + bh - max(3, round(3.2 * s))
            bar_h = max(2, round(2.2 * s))
            track_l = pad + bar_margin
            track_r = pad + bw - bar_margin
            track_w = max(20, track_r - track_l)
            d.rounded_rectangle((track_l, bar_y, track_r, bar_y + bar_h), radius=bar_h, fill=(255, 255, 255, 26))
            seg_w = max(24, int(track_w * 0.34))
            # Smooth ping-pong cosine glide
            u = 0.5 - 0.5 * math.cos(t * 2.8)
            sx = track_l + int((track_w - seg_w) * u)
            d.rounded_rectangle(
                (sx, bar_y, sx + seg_w, bar_y + bar_h),
                radius=bar_h,
                fill=(min(255, ar + 45), min(255, ag + 45), min(255, ab + 45), 225),
            )

        # 3. Left glowing AI / phase vector badge
        badge_r = max(10, min(round(13.5 * s), (bh - round(12 * s)) // 2))
        badge_cx = pad + round(10 * s) + badge_r
        badge_cy = pad + bh // 2
        if bw >= round(80 * s):
            self._draw_emblem(
                base,
                cx=badge_cx,
                cy=badge_cy,
                radius=badge_r,
                kind=resolve_tool_kind(phase, tool_name),
                accent=accent,
                phase=phase,
                t=t,
            )

        # 4. Right live micro-widget (voice waveform / chevron / approval tag / pulsing status dot)
        right_reserved = round(14 * s)
        if phase == "listening" and bw >= round(150 * s):
            bars = 7
            bar_w = max(2, round(2.6 * s))
            gap = max(2, round(3.0 * s))
            total_w = bars * bar_w + (bars - 1) * gap
            start_x = pad + bw - round(16 * s) - total_w
            cy = pad + bh // 2
            max_bh = max(8, int(bh * 0.46))
            for i in range(bars):
                # Organic harmonic wave envelope (taller in center, fluid motion)
                env = 1.0 - abs(i - 3.0) * 0.16
                wave = 0.28 + 0.72 * (0.5 + 0.5 * math.sin(t * 9.5 + i * 0.92 + math.sin(t * 3.1 + i)))
                h = max(round(4 * s), int(max_bh * env * wave))
                bx = start_x + i * (bar_w + gap)
                # Gradient cyan -> emerald across bars
                frac = i / max(1, bars - 1)
                cr = int(56 + (52 - 56) * frac)
                cg = int(189 + (211 - 189) * frac)
                cb = int(248 + (153 - 248) * frac)
                d.rounded_rectangle(
                    (bx, cy - h // 2, bx + bar_w, cy + h // 2),
                    radius=max(1, bar_w // 2),
                    fill=(cr, cg, cb, 240),
                )
            right_reserved = total_w + round(24 * s)
        elif phase == "confirm" and bw >= round(180 * s):
            f_tag = self._font(round(10.0 * s), bold=True)
            tag_txt = "待批准"
            tb = d.textbbox((0, 0), tag_txt, font=f_tag)
            tw, th = tb[2] - tb[0], tb[3] - tb[1]
            pw_tag = tw + round(14 * s)
            ph_tag = th + round(8 * s)
            tx = pad + bw - round(12 * s) - pw_tag
            ty = pad + (bh - ph_tag) // 2
            d.rounded_rectangle((tx, ty, tx + pw_tag, ty + ph_tag), radius=ph_tag // 2, fill=(ar, ag, ab, 232))
            d.text((tx + (pw_tag - tw) // 2 - tb[0], ty + (ph_tag - th) // 2 - tb[1]), tag_txt, font=f_tag, fill=(15, 23, 42, 255))
            right_reserved = pw_tag + round(20 * s)
        elif phase == "switching" and bw >= round(140 * s):
            f_arr = self._font(round(13.0 * s), bold=True)
            shift = int(round(3.0 * s * math.sin(t * 8.0)))
            ax = pad + bw - round(22 * s) + shift
            ay = pad + bh // 2 - round(9 * s)
            d.text((ax, ay), "»", font=f_arr, fill=(ar, ag, ab, 220))
            right_reserved = round(28 * s)
        elif bw >= round(120 * s):
            # Subtle breathing status indicator dot on right edge
            pulse = 0.55 + 0.45 * math.sin(t * 3.8)
            dot_r = max(3, round(3.2 * s))
            dx = pad + bw - round(16 * s)
            dy = pad + bh // 2
            d.ellipse((dx - dot_r, dy - dot_r, dx + dot_r, dy + dot_r), fill=(ar, ag, ab, int(240 * pulse)))
            right_reserved = round(24 * s)

        # 5. Crisp HiDPI title & subtitle (auto-clipped cleanly inside available text slot)
        text_left = badge_cx + badge_r + round(10 * s)
        text_max_w = (pad + bw - right_reserved) - text_left
        if text_max_w >= round(36 * s):
            f_title = self._font(round(13.2 * s), bold=True)
            f_sub = self._font(round(10.2 * s), bold=False)

            def _fit(txt: str, font: Any) -> str:
                if not txt:
                    return ""
                bbox = d.textbbox((0, 0), txt, font=font)
                if (bbox[2] - bbox[0]) <= text_max_w:
                    return txt
                out = txt
                while len(out) > 1:
                    out = out[:-1]
                    b2 = d.textbbox((0, 0), out + "…", font=font)
                    if (b2[2] - b2[0]) <= text_max_w:
                        return out + "…"
                return ""

            t_str = _fit(title, f_title)
            s_str = _fit(subtitle, f_sub) if bh >= round(44 * s) else ""

            if t_str and s_str:
                tb = d.textbbox((0, 0), t_str, font=f_title)
                sb = d.textbbox((0, 0), s_str, font=f_sub)
                th = tb[3] - tb[1]
                sh = sb[3] - sb[1]
                gap_y = max(2, round(2.5 * s))
                top_y = pad + (bh - (th + sh + gap_y)) // 2 - tb[1] - (round(1.5 * s) if phase == "running" else 0)
                d.text((text_left, top_y), t_str, font=f_title, fill=(248, 250, 252, 252))
                sub_y = top_y + tb[1] + th + gap_y - sb[1]
                d.text((text_left, sub_y), s_str, font=f_sub, fill=(168, 184, 206, 224))
            elif t_str:
                tb = d.textbbox((0, 0), t_str, font=f_title)
                th = tb[3] - tb[1]
                ty = pad + (bh - th) // 2 - tb[1]
                d.text((text_left, ty), t_str, font=f_title, fill=(248, 250, 252, 252))

        base = Image.alpha_composite(base, overlay)

        # Apply smooth fade factor (e.g. during spring entrance/exit or fullscreen fade-out)
        af = max(0.0, min(1.0, float(alpha_factor)))
        if af < 0.995:
            r, g, b, a = base.split()
            a = a.point(lambda v: int(v * af))
            base = Image.merge("RGBA", (r, g, b, a))

        return base, pad


def rgba_to_premultiplied_bgra(img: Image.Image) -> bytes:
    """Convert RGBA Pillow image to Win32 UpdateLayeredWindow premultiplied BGRA bytes in C."""
    rgba = img if img.mode == "RGBA" else img.convert("RGBA")
    return rgba.convert("RGBa").tobytes("raw", "BGRa")
