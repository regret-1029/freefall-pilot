# Demo Media Assets

Drop short, crisp screen recordings here (converted to looping GIFs or MP4s) to showcase **Freefall Pilot** on the GitHub README:

| Target File | Suggested Recording (8–12 sec each) | What to Highlight |
|---|---|---|
| `demo-cockpit.gif` | Phone paired to Windows PC, switching between Codex & Antigravity, zooming live viewport, and tapping to control | One-hand mobile cockpit + live window-scoped screen + virtual cursor |
| `demo-approval.gif` | High-risk action triggering a confirmation card + PIN entry on phone | Step-up `409` confirmation & real-time Freefall `confirm.request` approval |
| `demo-estop.gif` | Task running on PC → tap red E-Stop (or lock-screen notification Stop) → immediate halt + explicit Resume | Sub-second local input lock, honest `confirmed` vs `partial` receipt, safe `dry-run` resume |

### Recommended ffmpeg conversion (crisp & small for GitHub)

```powershell
# Convert a phone screen recording MP4 into a 480px-wide, 12fps GitHub-friendly GIF
ffmpeg -i raw-clip.mp4 -vf "fps=12,scale=480:-1:flags=lanczos,split[s0][s1];[s0]palettegen=max_colors=128[p];[s1][p]paletteuse=dither=bayer" -loop 0 docs/media/demo-cockpit.gif
```
