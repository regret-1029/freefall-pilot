"""100% original MIT Apple-grade Dynamic Island renderer (60fps spring morphing, dual-pill split & interactive cards).

Produces premultiplied BGRA frames for native Windows `UpdateLayeredWindow` (`ULW_ALPHA`):
- Pure pitch-black Apple obsidian cutout monolith (`#030509` -> `#000000`) with whisper-thin specular bevel
  and soft floating ambient drop shadow.
- 4 seamless spring-morphed form factors:
  1. Resting mini-pill (`146x34`) with crisp Pilot sailboat mark & live dot.
  2. Compact active capsule (`268-336x44`) with glowing 2x-SSAA emblem, live timer / 7-bar Siri waveform.
  3. Authentic Apple dual-activity split circular bubble (detaches cleanly to the right when phone live-view
     or secondary alert runs concurrently, and merges smoothly on expand).
  4. Expanded interactive Live Activity card (`396x146`, 30px squircle radius) with real clickable hover-reactive
     Apple pill buttons (AI quick switcher, Approve/Reject, Open Console, Emergency Stop / Resume, Preview).
- Returns exact window-local `ButtonHitRect` and `pill_bounds` so Win32 `WM_NCHITTEST` & `WM_LBUTTONUP`
  deliver click-through shadow margins and zero-focus-stealing (`MA_NOACTIVATE`) interactions.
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
    "codex": (20, 168, 132),       # Codex emerald-teal
    "gpt": (20, 168, 132),
    "gemini": (66, 136, 239),      # Gemini / PilotWordmark sapphire blue
    "antigravity": (118, 110, 235),# Antigravity indigo
    "dsh": (76, 130, 236),         # DeepSeek ocean blue
    "deepseek": (76, 130, 236),
    "doubao": (222, 92, 152),      # Doubao rose-magenta
    "豆包": (222, 92, 152),
    "workbuddy": (218, 128, 54),   # WorkBuddy amber-terracotta
    "freefall": (34, 152, 212),    # Freefall ocean cyan
}

PHASE_ACCENTS: dict[str, tuple[int, int, int]] = {
    "listening": (66, 136, 239),
    "speaking": (20, 184, 144),
    "switching": (92, 158, 255),
    "running": (20, 184, 144),
    "confirm": (245, 158, 11),
    "estop": (239, 68, 68),
    "failed": (239, 68, 68),
    "done": (16, 185, 129),
    "ready": (66, 136, 239),
    "idle": (66, 136, 239),
}


@dataclass(frozen=True)
class ButtonHitRect:
    """Clickable button rectangle in rendered image (window-local) coordinates."""

    action: str
    label: str
    x1: int
    y1: int
    x2: int
    y2: int

    def contains(self, x: int, y: int) -> bool:
        return self.x1 <= x <= self.x2 and self.y1 <= y <= self.y2


@dataclass(frozen=True)
class RenderResult:
    """Rendered RGBA frame together with exact hit-test geometry for non-activating Win32 clicks."""

    image: Image.Image
    pad: int
    main_rect: tuple[int, int, int, int]       # (x1, y1, x2, y2) of main capsule in image coords
    split_rect: tuple[int, int, int, int] | None  # (x1, y1, x2, y2) of optional detached split bubble
    buttons: tuple[ButtonHitRect, ...]
    pad_top: int = 0                           # Top margin inside image (0 when flush top-bezel notch)


def resolve_accent_rgb(phase: str, tool_name: str = "") -> tuple[int, int, int]:
    """Choose crisp semantic accent color: safety states override tool colors."""
    p = (phase or "idle").lower()
    if p in ("estop", "failed", "confirm"):
        return PHASE_ACCENTS[p]
    key = (tool_name or "").strip().lower()
    for token, rgb in TOOL_ACCENTS.items():
        if token in key:
            return rgb
    return PHASE_ACCENTS.get(p, (66, 136, 239))


def resolve_tool_kind(phase: str, tool_name: str = "") -> str:
    """Return vector emblem kind for the left badge."""
    p = (phase or "idle").lower()
    if p == "estop":
        return "estop"
    if p == "failed":
        return "failed"
    if p == "confirm":
        return "confirm"
    if p in ("listening", "speaking"):
        return "mic"
    if p == "done":
        return "check"
    if p in ("idle", "ready"):
        return "sail"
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


def format_elapsed(seconds: float) -> str:
    s = max(0, int(seconds))
    m, sec = divmod(s, 60)
    return f"{m}:{sec:02d}"


@dataclass
class SpringValue:
    """Second-order damped spring matching iOS Dynamic Island organic elasticity."""

    value: float
    velocity: float = 0.0
    stiffness: float = 290.0
    damping: float = 24.0

    def step(self, target: float, dt: float) -> float:
        clamped_dt = min(max(dt, 0.001), 0.05)
        sub = 2
        h = clamped_dt / sub
        for _ in range(sub):
            force = (target - self.value) * self.stiffness
            accel = force - self.velocity * self.damping
            self.velocity += accel * h
            self.value += self.velocity * h
        if abs(target - self.value) < 0.06 and abs(self.velocity) < 0.30:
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
    """High-DPI Apple Dynamic Island obsidian monolith renderer with dual-pill & interactive cards."""

    def __init__(self) -> None:
        self._font_cache: dict[tuple[bool, int], ImageFont.FreeTypeFont | ImageFont.ImageFont] = {}
        self._backdrop_cache: OrderedDict[tuple[Any, ...], Image.Image] = OrderedDict()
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
        expanded: bool = False,
        quick_agents_count: int = 0,
        style: str = "notch",
    ) -> tuple[int, int]:
        """Compute ideal physical pill/notch (width, height) for resting, compact, or expanded card."""
        s = max(0.85, min(2.5, float(scale)))
        is_notch = (style or "notch").lower() == "notch"
        if expanded:
            w = round((404 if phase == "confirm" else 394) * s)
            has_mid_row = (phase in ("idle", "ready", "done", "switching") and quick_agents_count > 0) or phase in (
                "running",
                "listening",
                "speaking",
                "confirm",
                "estop",
            )
            h = round((146 if has_mid_row else 114) * s)
            return (w + (w % 2)), (h + (h % 2))

        if phase == "idle":
            # Slim bezel-integrated notch (fits cleanly inside Windows titlebar height) or compact pill
            w = round((134 if is_notch else 140) * s)
            h = round((30 if is_notch else 32) * s)
            return (w + (w % 2)), (h + (h % 2))

        f_title = self._font(round(13.0 * s), bold=True)
        f_sub = self._font(round(10.0 * s), bold=False)
        dummy = ImageDraw.Draw(Image.new("RGBA", (8, 8), (0, 0, 0, 0)))
        tb = dummy.textbbox((0, 0), title or "掌舵", font=f_title)
        tw = max(0, tb[2] - tb[0])
        sw = 0
        if subtitle:
            sb = dummy.textbbox((0, 0), subtitle, font=f_sub)
            sw = max(0, sb[2] - sb[0])

        text_w = max(tw, sw)
        left_w = round(40 * s)
        right_extra = round(
            {
                "listening": 60,
                "speaking": 60,
                "confirm": 64,
                "running": 54,
                "estop": 34,
                "switching": 30,
            }.get(phase, 22)
            * s
        )
        pad_x = round(18 * s)
        pill_w = max(round(204 * s), min(round(376 * s), left_w + text_w + right_extra + pad_x))
        base_h = (46 if subtitle else 38) if is_notch else (48 if subtitle else 40)
        if phase == "confirm":
            base_h = max(base_h, 48)
        pill_h = round(base_h * s)
        return (pill_w + (pill_w % 2)), (pill_h + (pill_h % 2))

    def _get_obsidian_backdrop(
        self,
        pill_w: int,
        pill_h: int,
        radius: int,
        pad_x: int,
        pad_top: int,
        pad_bot: int,
        accent: tuple[int, int, int],
        split_px: int,
        *,
        style: str = "notch",
        ear_r: int = 0,
        ambient_rgb: tuple[int, int, int] = (20, 24, 32),
    ) -> Image.Image:
        """Build (or fetch cached) seamless top-bezel Liquid Notch or floating Liquid Glass backdrop.

        Guarantees zero clipped shadow at all 4 canvas edges and blends organically into both
        dark and light desktops by subtly tinting smoked translucent glass toward ambient_rgb.
        """
        bw = max(48, (pill_w // 4) * 4)
        bh = max(26, (pill_h // 2) * 2)
        br = max(10, min(bh // 2 if style != "notch" else bh - 4, (radius // 2) * 2))
        sp_b = (split_px // 2) * 2
        is_notch = style == "notch"
        ear_b = max(0, min(pad_x - 10, (ear_r // 2) * 2)) if is_notch else 0
        # Bucket ambient RGB into 16-value steps for >98% cache hit rate
        amb_q = (
            max(0, min(255, (int(ambient_rgb[0]) // 16) * 16)),
            max(0, min(255, (int(ambient_rgb[1]) // 16) * 16)),
            max(0, min(255, (int(ambient_rgb[2]) // 16) * 16)),
        )
        key = (bw, bh, br, pad_x, pad_top, pad_bot, accent, sp_b, style, ear_b, amb_q)
        hit = self._backdrop_cache.get(key)
        if hit is not None:
            self._backdrop_cache.move_to_end(key)
            return hit

        bubble_d = (bh - 4 if is_notch else bh) if sp_b > 4 else 0
        bubble_off = (ear_b + sp_b) if (is_notch and bubble_d > 0) else sp_b
        extra_w = (bubble_off + bubble_d) if bubble_d > 0 else 0
        cw = bw + extra_w + pad_x * 2
        ch = bh + pad_top + pad_bot
        ss = 2
        scw, sch = cw * ss, ch * ss
        spad_x, spad_t = pad_x * ss, pad_top * ss
        sbw, sbh, srad = bw * ss, bh * ss, br * ss
        sear = ear_b * ss
        ar, ag, ab = accent
        amb_r, amb_g, amb_b = amb_q
        lum = (0.299 * amb_r + 0.587 * amb_g + 0.114 * amb_b) / 255.0

        # 1. Soft, airy dual-layer ambient shadow — guaranteed zero clipping at every canvas edge!
        shadow = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        blur_wide = max(4.5, min(pad_bot * 0.24, pad_x * 0.22))
        dy_wide = max(2, round(blur_wide * 0.45))
        # Subtle atmospheric shadow (lighter on dark screens so no dirty dark halo!)
        wide_alpha = int(34 + 34 * lum)
        tight_alpha = int(38 + 26 * lum)
        sh_wide = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        sdw = ImageDraw.Draw(sh_wide)
        if is_notch:
            # Start shadow slightly inside top bezel so zero shadow leaks above y=0
            sdw.rounded_rectangle(
                (pad_x + 1, max(0, pad_top - br), pad_x + bw - 2, pad_top + bh + dy_wide - 1),
                radius=br,
                fill=(4, 8, 16, wide_alpha),
            )
        else:
            sdw.rounded_rectangle(
                (pad_x, pad_top + dy_wide, pad_x + bw - 1, pad_top + bh + dy_wide - 1),
                radius=br,
                fill=(4, 8, 16, wide_alpha),
            )
        if bubble_d > 0:
            bx = pad_x + bw + bubble_off
            by = pad_top + (bh - bubble_d) // 2 + dy_wide
            sdw.ellipse((bx, by, bx + bubble_d - 1, by + bubble_d - 1), fill=(4, 8, 16, wide_alpha))
        sh_wide = sh_wide.filter(ImageFilter.GaussianBlur(radius=blur_wide))

        sh_tight = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        sdt = ImageDraw.Draw(sh_tight)
        if is_notch:
            sdt.rounded_rectangle(
                (pad_x, max(0, pad_top - br), pad_x + bw - 1, pad_top + bh),
                radius=br,
                fill=(0, 0, 0, tight_alpha),
            )
        else:
            sdt.rounded_rectangle(
                (pad_x, pad_top + 1, pad_x + bw - 1, pad_top + bh),
                radius=br,
                fill=(0, 0, 0, tight_alpha),
            )
        if bubble_d > 0:
            bx = pad_x + bw + bubble_off
            by = pad_top + (bh - bubble_d) // 2 + 1
            sdt.ellipse((bx, by, bx + bubble_d - 1, by + bubble_d - 1), fill=(0, 0, 0, tight_alpha))
        sh_tight = sh_tight.filter(ImageFilter.GaussianBlur(radius=max(2.0, blur_wide * 0.36)))
        shadow = Image.alpha_composite(sh_wide, sh_tight)

        # Guarantee strict 0 alpha on outermost 1px perimeter (except flush top notch body)
        if not is_notch:
            s_px = shadow.load()
            for x in range(cw):
                s_px[x, 0] = (0, 0, 0, 0)
                s_px[x, ch - 1] = (0, 0, 0, 0)
            for y in range(ch):
                s_px[0, y] = (0, 0, 0, 0)
                s_px[cw - 1, y] = (0, 0, 0, 0)
        else:
            s_px = shadow.load()
            for x in range(cw):
                s_px[x, ch - 1] = (0, 0, 0, 0)
            for y in range(ch):
                s_px[0, y] = (0, 0, 0, 0)
                s_px[cw - 1, y] = (0, 0, 0, 0)

        # 2. High-res 2x SSAA silhouette mask (seamless concave bezel ears in notch mode!)
        hi = Image.new("RGBA", (scw, sch), (0, 0, 0, 0))
        mask = Image.new("L", (scw, sch), 0)
        md = ImageDraw.Draw(mask)
        if is_notch:
            # Flat top edge at y=0, smooth rounded bottom corners
            md.rounded_rectangle((spad_x, -srad, spad_x + sbw - 1, spad_t + sbh - 1), radius=srad, fill=255)
            # Smooth inverse concave fillet ears blending seamlessly into the top monitor bezel (y=0)
            if sear >= 4:
                md.rectangle((spad_x - sear, 0, spad_x, sear), fill=255)
                md.rectangle((spad_x + sbw - 1, 0, spad_x + sbw - 1 + sear, sear), fill=255)
                md.ellipse((spad_x - 2 * sear, 0, spad_x, 2 * sear), fill=0)
                md.ellipse((spad_x + sbw - 1, 0, spad_x + sbw - 1 + 2 * sear, 2 * sear), fill=0)
        else:
            md.rounded_rectangle((spad_x, spad_t, spad_x + sbw - 1, spad_t + sbh - 1), radius=srad, fill=255)

        if bubble_d > 0:
            sbx = (pad_x + bw + bubble_off) * ss
            sby = (pad_top + (bh - bubble_d) // 2) * ss
            sbd = bubble_d * ss
            md.ellipse((sbx, sby, sbx + sbd - 1, sby + sbd - 1), fill=255)

        # 3. Adaptive smoked translucent glass fill (harmonizes with screen hue & luminance)
        # On dark screens: deep velvety obsidian tinted gently toward dark chrome (alpha ~234)
        # On light screens: refined translucent dark smoked glass tinted by background (alpha ~224)
        tint_w = 0.14 if lum < 0.4 else 0.11
        base_r = 9 + 11 * lum
        base_g = 11 + 13 * lum
        base_b = 16 + 17 * lum
        body_alpha = int(236 - 12 * lum)

        grad = Image.new("RGBA", (1, sbh), (0, 0, 0, 0))
        for y in range(sbh):
            t = y / max(1, sbh - 1)
            if is_notch:
                # Darkest right at the physical monitor bezel (y=0), subtle luminous depth toward bottom lip
                depth = t ** 1.35
                r = int(base_r * (0.62 + 0.52 * depth) + amb_r * tint_w * (0.35 + 0.65 * depth))
                g = int(base_g * (0.62 + 0.52 * depth) + amb_g * tint_w * (0.35 + 0.65 * depth))
                b = int(base_b * (0.65 + 0.50 * depth) + amb_b * tint_w * (0.35 + 0.65 * depth))
                a = int(min(248, body_alpha + (12 * (1.0 - t))))
            else:
                # Subtle refractive top glass sheen fading cleanly into smoked glass body
                sheen = ((0.30 - t) / 0.30) ** 1.8 if t < 0.30 else 0.0
                r = int(base_r + amb_r * tint_w + 14 * sheen)
                g = int(base_g + amb_g * tint_w + 16 * sheen)
                b = int(base_b + amb_b * tint_w + 20 * sheen)
                a = body_alpha
            grad.putpixel((0, y), (min(255, r), min(255, g), min(255, b), min(255, max(205, a))))

        body = Image.new("RGBA", (scw, sch), (0, 0, 0, 0))
        body_w = sbw + extra_w * ss + sear * 2
        body.paste(grad.resize((body_w, sbh), Image.Resampling.BILINEAR), (spad_x - sear, spad_t))

        # Subtle localized accent radial aura behind left emblem (soft & integrated)
        wash = Image.new("RGBA", (scw, sch), (0, 0, 0, 0))
        wd = ImageDraw.Draw(wash)
        wr = int(min(sbh, sbw) * 0.50)
        wcx = spad_x + int(min(sbh, round(72 * ss)) * 0.56)
        wcy = spad_t + min(sbh // 2, round(46 * ss))
        wd.ellipse((wcx - wr, wcy - wr, wcx + wr, wcy + wr), fill=(ar, ag, ab, 24))
        wash = wash.filter(ImageFilter.GaussianBlur(radius=max(6.0, wr * 0.45)))
        body = Image.alpha_composite(body, wash)

        hi.paste(body, (0, 0), mask)

        # 4. Feather-thin directional specular hairline (NO flat grey sticker border!)
        rim_ov = Image.new("RGBA", (scw, sch), (0, 0, 0, 0))
        hd = ImageDraw.Draw(rim_ov)
        if is_notch:
            # Subtle inner light-catch ONLY along bottom & lower walls; fades to 0 near top bezel (y=0)
            rim_peak = int(28 + 14 * lum)
            hd.rounded_rectangle(
                (spad_x, -srad, spad_x + sbw - 1, spad_t + sbh - 1),
                radius=srad,
                outline=(220, 232, 255, rim_peak),
                width=2,
            )
            # Fade top 45% of rim completely to 0 so it merges invisibly into monitor top edge
            fade = Image.new("L", (1, sch), 0)
            for y in range(sch):
                frac = (y - spad_t) / max(1, sbh - 1)
                if frac <= 0.35:
                    v = 0
                elif frac >= 1.0:
                    v = 255
                else:
                    v = int(255 * ((frac - 0.35) / 0.65) ** 1.5)
                fade.putpixel((0, y), v)
            fade_full = fade.resize((scw, sch), Image.Resampling.BILINEAR)
            rr, rg, rb, ra = rim_ov.split()
            # Multiply rim alpha by vertical fade mask
            ra = Image.eval(ra, lambda v: v)
            f_px = fade_full.load()
            a_px = ra.load()
            for y in range(min(sch, spad_t + sbh + 2)):
                fv = f_px[0, y]
                if fv == 0:
                    for x in range(spad_x, spad_x + sbw):
                        a_px[x, y] = 0
                elif fv < 255:
                    scale_f = fv / 255.0
                    for x in range(spad_x, spad_x + sbw):
                        if a_px[x, y]:
                            a_px[x, y] = int(a_px[x, y] * scale_f)
            rim_ov = Image.merge("RGBA", (rr, rg, rb, ra))
        else:
            rim_peak = int(24 + 14 * lum)
            hd.rounded_rectangle(
                (spad_x, spad_t, spad_x + sbw - 1, spad_t + sbh - 1),
                radius=srad,
                outline=(225, 236, 255, rim_peak),
                width=2,
            )

        if bubble_d > 0:
            sbx = (pad_x + bw + bubble_off) * ss
            sby = (pad_top + (bh - bubble_d) // 2) * ss
            sbd = bubble_d * ss
            hd.ellipse((sbx, sby, sbx + sbd - 1, sby + sbd - 1), outline=(225, 236, 255, int(24 + 12 * lum)), width=2)

        hi = Image.alpha_composite(hi, rim_ov)

        pill_img = hi.resize((cw, ch), Image.Resampling.LANCZOS)
        composed = Image.alpha_composite(shadow, pill_img)

        self._backdrop_cache[key] = composed
        while len(self._backdrop_cache) > 48:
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
        minimal_sail: bool = False,
    ) -> None:
        """Draw crisp 2x-supersampled glowing circular badge + vector icon (matching mobile PilotWordmark)."""
        ss = 2
        box = (radius + 6) * 2
        hi = Image.new("RGBA", (box * ss, box * ss), (0, 0, 0, 0))
        d = ImageDraw.Draw(hi)
        hcx = hcy = (box * ss) // 2
        hr = radius * ss
        ar, ag, ab = accent

        if not minimal_sail:
            pulse = 0.5 + 0.5 * math.sin(t * 4.5)
            bg_alpha = int(52 + 24 * pulse) if phase in ("listening", "confirm", "estop", "running") else 46
            d.ellipse((hcx - hr, hcy - hr, hcx + hr, hcy + hr), fill=(ar, ag, ab, bg_alpha))
            d.ellipse((hcx - hr, hcy - hr, hcx + hr, hcy + hr), outline=(ar, ag, ab, 185), width=2)
            if phase == "running":
                start_deg = (t * 240.0) % 360.0
                d.arc(
                    (hcx - hr - 2, hcy - hr - 2, hcx + hr + 2, hcy + hr + 2),
                    start=start_deg,
                    end=start_deg + 110.0,
                    fill=(min(255, ar + 70), min(255, ag + 70), min(255, ab + 70), 245),
                    width=3,
                )

        fg = (248, 250, 255, 252)
        ic = hr * (0.76 if minimal_sail else 0.54)

        if kind == "mic":
            mw = ic * 0.48
            mh = ic * 0.72
            d.rounded_rectangle((hcx - mw, hcy - mh, hcx + mw, hcy + mh * 0.35), radius=max(2, int(mw)), fill=fg)
            d.arc((hcx - ic * 0.72, hcy - ic * 0.25, hcx + ic * 0.72, hcy + ic * 0.78), start=0, end=180, fill=fg, width=max(2, int(hr * 0.14)))
            d.line((hcx, hcy + ic * 0.75, hcx, hcy + ic * 1.05), fill=fg, width=max(2, int(hr * 0.14)))
        elif kind == "gemini":
            r_out, r_in = ic * 1.06, ic * 0.30
            pts = [
                (
                    hcx + math.cos(i * math.pi / 4.0 - math.pi / 2.0) * (r_out if i % 2 == 0 else r_in),
                    hcy + math.sin(i * math.pi / 4.0 - math.pi / 2.0) * (r_out if i % 2 == 0 else r_in),
                )
                for i in range(8)
            ]
            d.polygon(pts, fill=fg)
        elif kind == "codex":
            w = max(2, int(hr * 0.16))
            d.line([(hcx - ic * 0.7, hcy - ic * 0.48), (hcx - ic * 0.08, hcy), (hcx - ic * 0.7, hcy + ic * 0.48)], fill=fg, width=w, joint="curve")
            d.line([(hcx + ic * 0.08, hcy + ic * 0.48), (hcx + ic * 0.74, hcy + ic * 0.48)], fill=fg, width=w)
        elif kind == "estop":
            s = ic * 0.66
            d.rounded_rectangle((hcx - s, hcy - s, hcx + s, hcy + s), radius=max(2, int(s * 0.25)), fill=fg)
        elif kind == "failed":
            s = ic * 0.62
            w = max(2, int(hr * 0.18))
            d.line((hcx - s, hcy - s, hcx + s, hcy + s), fill=fg, width=w)
            d.line((hcx + s, hcy - s, hcx - s, hcy + s), fill=fg, width=w)
        elif kind == "confirm":
            w = max(3, int(hr * 0.20))
            d.line((hcx, hcy - ic * 0.76, hcx, hcy + ic * 0.16), fill=fg, width=w)
            dot_r = max(2, int(hr * 0.14))
            d.ellipse((hcx - dot_r, hcy + ic * 0.56 - dot_r, hcx + dot_r, hcy + ic * 0.56 + dot_r), fill=fg)
        elif kind == "check":
            w = max(2, int(hr * 0.18))
            d.line([(hcx - ic * 0.64, hcy + ic * 0.06), (hcx - ic * 0.14, hcy + ic * 0.56), (hcx + ic * 0.72, hcy - ic * 0.50)], fill=fg, width=w, joint="curve")
        elif kind == "orbit":
            d.ellipse((hcx - ic * 0.85, hcy - ic * 0.42, hcx + ic * 0.85, hcy + ic * 0.42), outline=fg, width=max(2, int(hr * 0.12)))
            dr = max(2, int(ic * 0.34))
            d.ellipse((hcx - dr, hcy - dr, hcx + dr, hcy + dr), fill=fg)
        else:
            # PilotWordmark maritime sailboat (crisp white main sail + #4288EF sapphire jib sail!)
            d.polygon([(hcx + ic * 0.08, hcy - ic * 0.92), (hcx + ic * 0.02, hcy + ic * 0.44), (hcx - ic * 0.86, hcy + ic * 0.44), (hcx - ic * 0.38, hcy - ic * 0.18)], fill=fg)
            d.polygon([(hcx + ic * 0.22, hcy - ic * 0.56), (hcx + ic * 0.86, hcy + ic * 0.44), (hcx + ic * 0.16, hcy + ic * 0.42)], fill=(92, 158, 255, 255))
            d.polygon([(hcx - ic * 0.86, hcy + ic * 0.62), (hcx + ic * 0.88, hcy + ic * 0.58), (hcx + ic * 0.56, hcy + ic * 0.88), (hcx - ic * 0.54, hcy + ic * 0.88)], fill=fg)

        badge_img = hi.resize((box, box), Image.Resampling.LANCZOS)
        canvas.alpha_composite(badge_img, (cx - box // 2, cy - box // 2))

    def _fit_text(self, d: ImageDraw.ImageDraw, txt: str, font: Any, max_w: int) -> str:
        if not txt or max_w <= 12:
            return ""
        b = d.textbbox((0, 0), txt, font=font)
        if (b[2] - b[0]) <= max_w:
            return txt
        out = txt
        while len(out) > 1:
            out = out[:-1]
            b2 = d.textbbox((0, 0), out + "…", font=font)
            if (b2[2] - b2[0]) <= max_w:
                return out + "…"
        return ""

    def _draw_waveform(
        self,
        d: ImageDraw.ImageDraw,
        *,
        x: int,
        cy: int,
        bars: int,
        bar_w: int,
        gap: int,
        max_h: int,
        t: float,
        scale: float,
    ) -> int:
        total_w = bars * bar_w + (bars - 1) * gap
        mid = (bars - 1) / 2.0
        for i in range(bars):
            dist = abs(i - mid) / max(1.0, mid)
            env = 1.0 - 0.55 * (dist ** 1.4)
            wave = 0.24 + 0.76 * (0.5 + 0.5 * math.sin(t * 9.8 + i * 0.88 + math.sin(t * 3.2 + i * 0.6)))
            h = max(round(4 * scale), int(max_h * env * wave))
            bx = x + i * (bar_w + gap)
            frac = i / max(1, bars - 1)
            cr = int(92 + (111 - 92) * frac)
            cg = int(158 + (222 - 158) * frac)
            cb = int(255 + (192 - 255) * frac)
            d.rounded_rectangle((bx, cy - h // 2, bx + bar_w, cy + h // 2), radius=max(1, bar_w // 2), fill=(cr, cg, cb, 245))
        return total_w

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
        expand_ratio: float = 0.0,
        split_ratio: float = 0.0,
        secondary_kind: str = "",        # "" | "stream" | "confirm"
        elapsed_s: float = 0.0,
        confirm_countdown_s: int = 0,
        device_name: str = "Windows-PC",
        available_ai_count: int = 0,
        streaming_active: bool = False,
        quick_agents: list[tuple[str, str, bool]] | None = None,  # [(id, short_name, is_selected)]
        hovered_action: str | None = None,
        wake_active: bool = False,
        global_hotkey: str = "Alt+Space",
        style: str = "notch",            # "notch" (seamless top-bezel) | "pill" (floating liquid glass)
        ambient_rgb: tuple[int, int, int] = (20, 24, 32),
    ) -> RenderResult:
        """Render one complete seamless Liquid Notch / Dynamic Island RGBA frame + hit rects."""
        s = max(0.85, min(2.5, float(scale)))
        norm_style = "pill" if (style or "notch").lower() == "pill" else "notch"
        is_notch = norm_style == "notch"

        pad = max(28, round(30 * s))
        pad_top = 0 if is_notch else pad
        pad_bot = max(24, round(26 * s)) if is_notch else pad
        ear_r = round((10.0 + 3.0 * min(1.0, max(0.0, float(expand_ratio)))) * s) if is_notch else 0

        bw = max(56, (int(round(pill_w)) // 4) * 4)
        bh = max(28, (int(round(pill_h)) // 2) * 2)
        exp = max(0.0, min(1.0, float(expand_ratio)))
        spl = max(0.0, min(1.0, float(split_ratio))) if exp < 0.25 else 0.0
        accent = resolve_accent_rgb(phase, tool_name)
        ar, ag, ab = accent

        # Dynamic corner radius: smooth bottom corners in notch mode / full pill in floating mode
        if is_notch:
            compact_r = min(bh - 4, round(15.0 * s))
            exp_r = min(bh // 2, round(24.0 * s))
            target_rad = int(round(compact_r * (1.0 - exp) + exp_r * exp))
        else:
            target_rad = int(round((bh / 2.0) * (1.0 - exp) + min(bh / 2.0, 28.0 * s) * exp))
        split_gap = int(round(9.0 * s * spl)) if (spl > 0.08 and secondary_kind) else 0

        base = self._get_obsidian_backdrop(
            bw,
            bh,
            target_rad,
            pad,
            pad_top,
            pad_bot,
            accent,
            split_gap,
            style=norm_style,
            ear_r=ear_r,
            ambient_rgb=ambient_rgb,
        ).copy()
        overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
        d = ImageDraw.Draw(overlay)
        buttons: list[ButtonHitRect] = []

        main_rect = (pad, pad_top, pad + bw, pad_top + bh)
        split_rect: tuple[int, int, int, int] | None = None

        # Optional authentic Apple detached secondary circular bubble
        if split_gap > 4 and secondary_kind:
            bubble_d = bh - 4 if is_notch else bh
            bubble_off = (ear_r + split_gap) if is_notch else split_gap
            bx1 = pad + bw + bubble_off
            by1 = pad_top + (bh - bubble_d) // 2
            bx2 = bx1 + bubble_d
            by2 = by1 + bubble_d
            split_rect = (bx1, by1, bx2, by2)
            bcx = (bx1 + bx2) // 2
            bcy = (by1 + by2) // 2
            pulse = 0.5 + 0.5 * math.sin(t * 5.2)
            if secondary_kind == "confirm":
                d.ellipse((bx1 + 3, by1 + 3, bx2 - 3, by2 - 3), outline=(245, 158, 11, int(130 + 110 * pulse)), width=max(2, round(1.8 * s)))
                f_ex = self._font(round(14 * s), bold=True)
                tb = d.textbbox((0, 0), "!", font=f_ex)
                d.text((bcx - (tb[2] - tb[0]) // 2 - tb[0], bcy - (tb[3] - tb[1]) // 2 - tb[1]), "!", font=f_ex, fill=(251, 191, 36, 255))
            else:
                r_ring = max(6, round(8.5 * s))
                r_core = max(3, round(4.0 * s))
                d.ellipse((bcx - r_ring, bcy - r_ring, bcx + r_ring, bcy + r_ring), fill=(16, 185, 129, int(45 + 35 * pulse)), outline=(52, 211, 153, 185), width=max(1, round(1.3 * s)))
                d.ellipse((bcx - r_core, bcy - r_core, bcx + r_core, bcy + r_core), fill=(111, 222, 192, 255))

        # Breathing rim highlight on active urgent states (blends smoothly at top bezel in notch mode)
        if phase in ("confirm", "estop", "listening", "speaking"):
            pulse = 0.5 + 0.5 * math.sin(t * (6.2 if phase == "estop" else 4.2))
            rim_y1 = -target_rad if is_notch else pad_top
            d.rounded_rectangle(
                (pad, rim_y1, pad + bw - 1, pad_top + bh - 1),
                radius=target_rad,
                outline=(ar, ag, ab, int(68 + 115 * pulse)),
                width=max(1, round(1.5 * s)),
            )

        # ---- EXPANDED INTERACTIVE APPLE LIVE ACTIVITY CARD ----
        if exp >= 0.45 and bh >= round(96 * s):
            inner_a = int(255 * min(1.0, (exp - 0.45) / 0.40))
            lx = pad + round(18 * s)
            rx = pad + bw - round(18 * s)
            top_y = pad_top + round((13 if is_notch else 15) * s)

            # 1. Header: large glowing AI/Sailboat emblem + Title + Subtitle + Right live status
            badge_r = round(18.5 * s)
            self._draw_emblem(
                base,
                cx=lx + badge_r,
                cy=top_y + badge_r,
                radius=badge_r,
                kind=resolve_tool_kind(phase, tool_name),
                accent=accent,
                phase=phase,
                t=t,
                minimal_sail=(phase == "idle"),
            )

            f_hdr = self._font(round(14.5 * s), bold=True)
            f_sub = self._font(round(11.0 * s), bold=False)
            f_pill = self._font(round(10.5 * s), bold=True)

            # Right header status pill (elapsed timer / countdown / live view)
            right_tag = ""
            right_col = (ar, ag, ab)
            if phase == "running":
                right_tag = format_elapsed(elapsed_s)
            elif phase == "confirm" and confirm_countdown_s > 0:
                right_tag = f"{confirm_countdown_s}s"
                right_col = (245, 158, 11)
            elif phase == "speaking":
                right_tag = "播报中"
                right_col = (20, 184, 144)
            elif streaming_active:
                right_tag = "看屏中"
                right_col = (52, 211, 153)
            elif wake_active and phase == "idle":
                right_tag = "唤醒待命"
                right_col = (66, 136, 239)
            elif phase == "idle":
                right_tag = "在线"
                right_col = (52, 211, 153)

            right_w = 0
            if right_tag:
                tb = d.textbbox((0, 0), right_tag, font=f_pill)
                tw_r, th_r = tb[2] - tb[0], tb[3] - tb[1]
                pw_r = tw_r + round(16 * s)
                ph_r = th_r + round(10 * s)
                px_r = rx - pw_r
                py_r = top_y + round(5 * s)
                d.rounded_rectangle((px_r, py_r, px_r + pw_r, py_r + ph_r), radius=ph_r // 2, fill=(right_col[0], right_col[1], right_col[2], int(46 * inner_a / 255)))
                d.text((px_r + (pw_r - tw_r) // 2 - tb[0], py_r + (ph_r - th_r) // 2 - tb[1]), right_tag, font=f_pill, fill=(min(255, right_col[0] + 75), min(255, right_col[1] + 75), min(255, right_col[2] + 75), inner_a))
                right_w = pw_r + round(10 * s)

            tx = lx + badge_r * 2 + round(12 * s)
            max_tw = max(40, rx - right_w - tx)
            hdr_title = title if phase != "idle" else f"掌舵 · {device_name}"
            hdr_sub = subtitle if subtitle else (
                f"{available_ai_count} AI 就绪 · 按 {global_hotkey} 或点下方直接说话" if phase == "idle" else "手机与电脑实时同步"
            )
            t1 = self._fit_text(d, hdr_title, f_hdr, max_tw)
            t2 = self._fit_text(d, hdr_sub, f_sub, max_tw)
            tb1 = d.textbbox((0, 0), t1 or " ", font=f_hdr)
            d.text((tx, top_y + round(2 * s) - tb1[1]), t1, font=f_hdr, fill=(248, 250, 252, inner_a))
            if t2:
                tb2 = d.textbbox((0, 0), t2, font=f_sub)
                d.text((tx, top_y + round(22 * s) - tb2[1]), t2, font=f_sub, fill=(156, 172, 196, int(inner_a * 0.92)))

            # 2. Middle interactive/animated band
            mid_y = top_y + badge_r * 2 + round(11 * s)
            if phase in ("listening", "speaking"):
                bar_w = max(3, round(3.4 * s))
                gap = max(3, round(5.0 * s))
                bars = 17
                wf_w = bars * bar_w + (bars - 1) * gap
                self._draw_waveform(d, x=pad + (bw - wf_w) // 2, cy=mid_y + round(13 * s), bars=bars, bar_w=bar_w, gap=gap, max_h=round(24 * s), t=t, scale=s)
            elif phase == "running":
                bar_h = max(4, round(5.0 * s))
                by = mid_y + round(10 * s)
                d.rounded_rectangle((lx, by, rx, by + bar_h), radius=bar_h, fill=(255, 255, 255, int(30 * inner_a / 255)))
                seg_w = max(48, int((rx - lx) * 0.34))
                u = 0.5 - 0.5 * math.cos(t * 2.9)
                sx = lx + int(((rx - lx) - seg_w) * u)
                d.rounded_rectangle((sx, by, sx + seg_w, by + bar_h), radius=bar_h, fill=(min(255, ar + 45), min(255, ag + 45), min(255, ab + 45), inner_a))
            elif phase in ("idle", "ready", "done", "switching") and quick_agents:
                agents_show = quick_agents[:4]
                gap_p = round(7 * s)
                pill_h_q = round(26 * s)
                each_w = max(round(58 * s), ((rx - lx) - gap_p * (len(agents_show) - 1)) // len(agents_show))
                f_q = self._font(round(11.0 * s), bold=True)
                qx = lx
                for aid, aname, is_sel in agents_show:
                    act_id = f"select_agent:{aid}"
                    is_hov = hovered_action == act_id
                    if is_sel:
                        bg_c = (66, 136, 239, int((235 if is_hov else 210) * inner_a / 255))
                        fg_c = (255, 255, 255, inner_a)
                    else:
                        bg_c = (255, 255, 255, int((44 if is_hov else 22) * inner_a / 255))
                        fg_c = (226, 232, 240, inner_a)
                    d.rounded_rectangle((qx, mid_y, qx + each_w, mid_y + pill_h_q), radius=pill_h_q // 2, fill=bg_c)
                    lbl = self._fit_text(d, aname, f_q, each_w - round(12 * s))
                    lb = d.textbbox((0, 0), lbl or " ", font=f_q)
                    d.text((qx + (each_w - (lb[2] - lb[0])) // 2 - lb[0], mid_y + (pill_h_q - (lb[3] - lb[1])) // 2 - lb[1]), lbl, font=f_q, fill=fg_c)
                    buttons.append(ButtonHitRect(act_id, aname, qx, mid_y, qx + each_w, mid_y + pill_h_q))
                    qx += each_w + gap_p
            elif phase == "confirm":
                f_hint = self._font(round(11.5 * s), bold=False)
                msg = "点击下方绿色批准或红色拒绝（设 PIN 需在手机核对）"
                d.text((lx, mid_y + round(4 * s)), self._fit_text(d, msg, f_hint, rx - lx), font=f_hint, fill=(252, 211, 77, int(inner_a * 0.9)))
            elif phase == "estop":
                f_hint = self._font(round(11.5 * s), bold=False)
                msg = "已拦截远程键鼠与 AI 派发 · 核实后点击下方恢复控制"
                d.text((lx, mid_y + round(4 * s)), self._fit_text(d, msg, f_hint, rx - lx), font=f_hint, fill=(252, 165, 165, int(inner_a * 0.92)))

            # 3. Bottom interactive Apple action buttons row
            btn_h = round(34 * s)
            btn_y = pad_top + bh - round(14 * s) - btn_h
            gap_b = round(9 * s)
            f_btn = self._font(round(12.2 * s), bold=True)

            if phase == "confirm":
                specs = [
                    ("approve_confirm", "批准执行", (16, 185, 129), (255, 255, 255), 1.05),
                    ("reject_confirm", "拒绝操作", (239, 68, 68), (255, 255, 255), 1.0),
                    ("open_desktop", "主界面", (58, 68, 86), (241, 245, 249), 0.85),
                ]
            elif phase == "estop":
                specs = [
                    ("resume", "恢复控制", (16, 185, 129), (255, 255, 255), 1.2),
                    ("open_desktop", "打开控制台", (58, 68, 86), (241, 245, 249), 1.0),
                ]
            elif phase == "listening":
                specs = [
                    ("stop_voice", "说完发送", (16, 185, 129), (255, 255, 255), 1.25),
                    ("cancel_voice", "取消", (58, 68, 86), (226, 232, 240), 0.78),
                    ("estop", "■ 急停", (220, 48, 59), (255, 255, 255), 0.85),
                ]
            elif phase == "speaking":
                specs = [
                    ("toggle_voice", "打断说话", (36, 118, 236), (255, 255, 255), 1.15),
                    ("stop_tts", "停止播报", (58, 68, 86), (241, 245, 249), 1.0),
                    ("open_desktop", "控制台", (44, 54, 72), (226, 232, 240), 0.85),
                ]
            elif phase == "running":
                specs = [
                    ("open_desktop", "打开控制台", (58, 68, 86), (241, 245, 249), 1.15),
                    ("estop", "■ 立即急停", (220, 48, 59), (255, 255, 255), 1.0),
                ]
            else:
                specs = [
                    ("toggle_voice", "直接说话", (36, 118, 236), (255, 255, 255), 1.15),
                    ("open_desktop", "控制台", (58, 68, 86), (241, 245, 249), 0.95),
                    ("estop", "■ 急停", (188, 48, 59), (255, 232, 234), 0.82),
                ]

            total_w_btns = rx - lx - gap_b * (len(specs) - 1)
            weight_sum = sum(sp[4] for sp in specs)
            bx = lx
            for act_id, lbl, bg_rgb, fg_rgb, weight in specs:
                w_this = int(round(total_w_btns * (weight / weight_sum)))
                is_hov = hovered_action == act_id
                lift = 28 if is_hov else 0
                fill_c = (
                    min(255, bg_rgb[0] + lift),
                    min(255, bg_rgb[1] + lift),
                    min(255, bg_rgb[2] + lift),
                    int((242 if is_hov else 218) * inner_a / 255),
                )
                d.rounded_rectangle((bx, btn_y, bx + w_this, btn_y + btn_h), radius=btn_h // 2, fill=fill_c)
                lb = d.textbbox((0, 0), lbl, font=f_btn)
                d.text(
                    (bx + (w_this - (lb[2] - lb[0])) // 2 - lb[0], btn_y + (btn_h - (lb[3] - lb[1])) // 2 - lb[1]),
                    lbl,
                    font=f_btn,
                    fill=(fg_rgb[0], fg_rgb[1], fg_rgb[2], inner_a),
                )
                buttons.append(ButtonHitRect(act_id, lbl, bx, btn_y, bx + w_this, btn_y + btn_h))
                bx += w_this + gap_b

        # ---- COMPACT / RESTING APPLE NOTCH OR PILL ----
        elif exp < 0.55:
            comp_a = int(255 * max(0.0, 1.0 - exp / 0.48))
            cy_mid = pad_top + bh // 2 - (round(0.5 * s) if is_notch else 0)
            if phase == "idle":
                em_r = max(8, round(9.5 * s))
                em_cx = pad + round(13 * s) + em_r
                self._draw_emblem(base, cx=em_cx, cy=cy_mid, radius=em_r, kind="sail", accent=accent, phase="idle", t=t, minimal_sail=True)
                f_idle = self._font(round(11.6 * s), bold=True)
                tb = d.textbbox((0, 0), "掌舵", font=f_idle)
                tx = em_cx + em_r + round(7 * s)
                ty = cy_mid - (tb[3] - tb[1]) // 2 - tb[1]
                d.text((tx, ty), "掌舵", font=f_idle, fill=(241, 245, 249, int(comp_a * 0.92)))
                pulse = 0.65 + 0.35 * math.sin(t * 2.6)
                dr = max(3, round(3.2 * s))
                dx = pad + bw - round(15 * s)
                dot_rgb = (92, 178, 255) if wake_active else ((111, 222, 192) if streaming_active else (52, 211, 153))
                d.ellipse((dx - dr, cy_mid - dr, dx + dr, cy_mid + dr), fill=(dot_rgb[0], dot_rgb[1], dot_rgb[2], int(comp_a * pulse)))
            else:
                if phase == "running" and bw > 80:
                    bar_margin = max(16, bh // 2)
                    bar_y = pad_top + bh - max(3, round(3.2 * s))
                    bar_h = max(2, round(2.2 * s))
                    track_l, track_r = pad + bar_margin, pad + bw - bar_margin
                    track_w = max(20, track_r - track_l)
                    d.rounded_rectangle((track_l, bar_y, track_r, bar_y + bar_h), radius=bar_h, fill=(255, 255, 255, int(28 * comp_a / 255)))
                    seg_w = max(24, int(track_w * 0.34))
                    u = 0.5 - 0.5 * math.cos(t * 2.8)
                    sx = track_l + int((track_w - seg_w) * u)
                    d.rounded_rectangle((sx, bar_y, sx + seg_w, bar_y + bar_h), radius=bar_h, fill=(min(255, ar + 50), min(255, ag + 50), min(255, ab + 50), comp_a))

                badge_r = max(10, min(round(12.5 * s), (bh - round(10 * s)) // 2))
                badge_cx = pad + round(10 * s) + badge_r
                if bw >= round(80 * s):
                    self._draw_emblem(base, cx=badge_cx, cy=cy_mid, radius=badge_r, kind=resolve_tool_kind(phase, tool_name), accent=accent, phase=phase, t=t)

                right_reserved = round(14 * s)
                if phase in ("listening", "speaking") and bw >= round(150 * s):
                    bars = 7
                    bar_w = max(2, round(2.6 * s))
                    gap = max(2, round(3.0 * s))
                    wf_w = bars * bar_w + (bars - 1) * gap
                    self._draw_waveform(d, x=pad + bw - round(16 * s) - wf_w, cy=cy_mid, bars=bars, bar_w=bar_w, gap=gap, max_h=max(10, int(bh * 0.48)), t=t, scale=s)
                    right_reserved = wf_w + round(24 * s)
                elif phase == "running" and bw >= round(160 * s):
                    f_tm = self._font(round(11.5 * s), bold=True)
                    tm_txt = format_elapsed(elapsed_s)
                    tb = d.textbbox((0, 0), tm_txt, font=f_tm)
                    tw_t, th_t = tb[2] - tb[0], tb[3] - tb[1]
                    tx_t = pad + bw - round(15 * s) - tw_t
                    ty_t = cy_mid - th_t // 2 - tb[1]
                    d.text((tx_t, ty_t), tm_txt, font=f_tm, fill=(min(255, ar + 65), min(255, ag + 65), min(255, ab + 65), comp_a))
                    right_reserved = tw_t + round(24 * s)
                elif phase == "confirm" and bw >= round(180 * s):
                    f_tag = self._font(round(10.0 * s), bold=True)
                    tag_txt = f"{confirm_countdown_s}s" if confirm_countdown_s > 0 else "待批准"
                    tb = d.textbbox((0, 0), tag_txt, font=f_tag)
                    tw, th = tb[2] - tb[0], tb[3] - tb[1]
                    pw_tag, ph_tag = tw + round(14 * s), th + round(8 * s)
                    tx_tag = pad + bw - round(12 * s) - pw_tag
                    ty_tag = cy_mid - ph_tag // 2
                    d.rounded_rectangle((tx_tag, ty_tag, tx_tag + pw_tag, ty_tag + ph_tag), radius=ph_tag // 2, fill=(ar, ag, ab, int(235 * comp_a / 255)))
                    d.text((tx_tag + (pw_tag - tw) // 2 - tb[0], ty_tag + (ph_tag - th) // 2 - tb[1]), tag_txt, font=f_tag, fill=(15, 23, 42, comp_a))
                    right_reserved = pw_tag + round(20 * s)
                elif phase == "switching" and bw >= round(140 * s):
                    f_arr = self._font(round(13.0 * s), bold=True)
                    shift = int(round(3.0 * s * math.sin(t * 8.0)))
                    d.text((pad + bw - round(22 * s) + shift, cy_mid - round(9 * s)), "»", font=f_arr, fill=(ar, ag, ab, comp_a))
                    right_reserved = round(28 * s)
                elif bw >= round(120 * s):
                    pulse = 0.55 + 0.45 * math.sin(t * 3.8)
                    dot_r = max(3, round(3.2 * s))
                    dx = pad + bw - round(16 * s)
                    d.ellipse((dx - dot_r, cy_mid - dot_r, dx + dot_r, cy_mid + dot_r), fill=(ar, ag, ab, int(comp_a * pulse)))
                    right_reserved = round(24 * s)

                text_left = badge_cx + badge_r + round(10 * s)
                text_max_w = (pad + bw - right_reserved) - text_left
                if text_max_w >= round(36 * s):
                    f_title = self._font(round(12.8 * s), bold=True)
                    f_sub = self._font(round(10.0 * s), bold=False)
                    t_str = self._fit_text(d, title, f_title, text_max_w)
                    s_str = self._fit_text(d, subtitle, f_sub, text_max_w) if bh >= round(42 * s) else ""
                    if t_str and s_str:
                        tb = d.textbbox((0, 0), t_str, font=f_title)
                        sb = d.textbbox((0, 0), s_str, font=f_sub)
                        th, sh = tb[3] - tb[1], sb[3] - sb[1]
                        gap_y = max(2, round(2.0 * s))
                        top_ty = cy_mid - (th + sh + gap_y) // 2 - tb[1] - (round(1.2 * s) if phase == "running" else 0)
                        d.text((text_left, top_ty), t_str, font=f_title, fill=(248, 250, 252, comp_a))
                        d.text((text_left, top_ty + tb[1] + th + gap_y - sb[1]), s_str, font=f_sub, fill=(168, 184, 206, int(comp_a * 0.88)))
                    elif t_str:
                        tb = d.textbbox((0, 0), t_str, font=f_title)
                        th = tb[3] - tb[1]
                        d.text((text_left, cy_mid - th // 2 - tb[1]), t_str, font=f_title, fill=(248, 250, 252, comp_a))

        base = Image.alpha_composite(base, overlay)

        af = max(0.0, min(1.0, float(alpha_factor)))
        if af < 0.995:
            r, g, b, a = base.split()
            a = a.point(lambda v: int(v * af))
            base = Image.merge("RGBA", (r, g, b, a))

        return RenderResult(
            image=base,
            pad=pad,
            main_rect=main_rect,
            split_rect=split_rect,
            buttons=tuple(buttons),
            pad_top=pad_top,
        )


def rgba_to_premultiplied_bgra(img: Image.Image) -> bytes:
    """Convert RGBA Pillow image to Win32 UpdateLayeredWindow premultiplied BGRA bytes in C."""
    rgba = img if img.mode == "RGBA" else img.convert("RGBA")
    return rgba.convert("RGBa").tobytes("raw", "BGRa")
