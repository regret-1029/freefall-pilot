"""Remote viewport, live screen/MJPEG stream, manual touch/keyboard input, file upload, ASR, and SSE routes."""

from __future__ import annotations

import asyncio
import json
import struct
import sys
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse

from ..brain.viewport import TIER_CODES, TIER_PRESETS, normalize_quality
from ..desktop_actions import detect_instant_desktop_action, execute_builtin_voice_command, execute_instant_desktop_action
from ..game_actions import execute_input_macro, parse_fast_reflex_action
from ..security import classify_command
from ..stop_gate import ControlLockedError
from ..wake import set_clipboard_text as _default_set_clipboard_text
from ..win32_screen import foreground_uipi_blocked, get_cursor_pos
from ..win_input import (
    get_primary_display_geometry,
    list_visible_windows,
    set_clipboard_files as _default_set_clipboard_files,
)
from .schemas import TouchInputRequest, ViewportRequest
from .state import COOKIE_NAME, AuthContext, PilotAppState


def register_remote_routes(app: FastAPI, state: PilotAppState, auth: AuthContext) -> None:
    @app.get("/api/v1/windows")
    async def list_windows(request: Request) -> dict[str, Any]:
        auth.require_device_or_internal(request, allow_internal=True)
        wins = await asyncio.to_thread(list_visible_windows)
        return {
            "ok": True,
            "viewport_hwnd": state.brain.viewport_hwnd,
            "viewport_title": state.brain.viewport_title,
            "watch_active": state.brain.watch_active,
            "windows": wins,
        }

    @app.post("/api/v1/viewport")
    async def set_viewport(req: ViewportRequest, request: Request) -> dict[str, Any]:
        actor, ip = auth.require_device_or_internal(request)
        res: dict[str, Any] = {
            "hwnd": state.brain.viewport_hwnd,
            "title": state.brain.viewport_title,
            "watch_active": state.brain.watch_active,
        }
        if "hwnd" in req.model_fields_set:
            state.clear_staged_frames()
            allow_focus = bool(req.focus) and (not state.stop_gate.is_stopped)
            vp = await asyncio.to_thread(state.brain.set_viewport, req.hwnd, req.title, focus=allow_focus)
            res.update(vp)
            await state.brain.push_single_frame()
        if req.watch is not None:
            w = state.brain.set_watch(req.watch)
            res.update(w)
        if req.quality is not None:
            q = state.brain.set_stream_quality(req.quality)
            res["stream_quality"] = q
            await state.brain.push_single_frame()
        state.ledger.audit(actor=actor, action="viewport", target=str(res.get("title")), risk="low", outcome="ok", source_ip=ip)
        state.bus.publish("viewport.updated", **res)
        return {"ok": True, **res}

    @app.post("/api/v1/upload")
    async def upload_file_to_pc(request: Request) -> dict[str, Any]:
        actor, ip = auth.require_device_or_internal(request)
        try:
            gen = state.stop_gate.snapshot()
        except ControlLockedError as exc:
            raise HTTPException(status_code=423, detail=str(exc)) from exc
        auto_paste = request.headers.get("x-auto-paste", "true").strip().lower() in ("1", "true", "yes")
        if auto_paste and state.is_public_tunnel(request) and state.cfg.disable_high_risk_on_public_tunnel:
            auto_paste = False
        raw = await request.body()
        if not raw:
            raise HTTPException(status_code=400, detail="上传文件不能为空")
        if len(raw) > 30 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="单个文件不能超过 30MB")

        raw_name = urllib.parse.unquote(request.headers.get("x-filename", "upload.bin")).strip()
        safe_name = Path(raw_name).name.replace("..", "_")
        safe_name = "".join(ch if ch not in '<>:"/\\|?*\r\n' else "_" for ch in safe_name) or "upload.bin"

        srv_mod = sys.modules.get("pilot.server")
        path_cls = getattr(srv_mod, "Path", Path) if srv_mod else Path
        clip_files_fn = getattr(srv_mod, "set_clipboard_files", _default_set_clipboard_files) if srv_mod else _default_set_clipboard_files

        upload_dir = path_cls.home() / "Downloads" / "PilotUploads"
        upload_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%H%M%S")
        dest = upload_dir / f"{stamp}_{safe_name}"
        await asyncio.to_thread(dest.write_bytes, raw)

        copied = False
        pasted = False
        if state.stop_gate.is_valid(gen):
            copied = await asyncio.to_thread(clip_files_fn, [dest])
        if copied and auto_paste and state.stop_gate.is_valid(gen):
            await asyncio.sleep(0.08)
            ok_paste, _ = await asyncio.to_thread(
                state.stop_gate.run_if_valid, gen, state.executor.injector.press_combo, ["ctrl", "v"]
            )
            pasted = ok_paste

        state.power.touch()
        state.ledger.audit(
            actor=actor,
            action="upload_file",
            target=f"{safe_name} ({len(raw)}B)",
            risk="low",
            outcome="ok",
            source_ip=ip,
            detail={"path": str(dest), "copied": copied, "pasted": pasted},
        )
        msg = (
            f"已传到电脑并尝试粘贴：{safe_name}"
            if pasted
            else (
                f"急停已拦截自动粘贴，文件已保存到「下载/PilotUploads」：{safe_name}"
                if auto_paste and not state.stop_gate.is_valid(gen)
                else f"已保存到电脑「下载/PilotUploads」并复制：{safe_name}"
            )
        )
        return {"ok": True, "filename": safe_name, "path": str(dest), "copied": copied, "pasted": pasted, "message": msg}

    @app.post("/api/v1/input")
    async def manual_touch_input(req: TouchInputRequest, request: Request) -> dict[str, Any]:
        actor, ip = auth.require_device_or_internal(request)
        try:
            gen = state.stop_gate.snapshot()
        except ControlLockedError as exc:
            raise HTTPException(status_code=423, detail=str(exc)) from exc
        if state.is_public_tunnel(request) and state.cfg.disable_high_risk_on_public_tunnel:
            state.ledger.audit(actor=actor, action="manual_input_blocked", target=req.action, risk="high", outcome="blocked_public_tunnel", source_ip=ip)
            raise HTTPException(status_code=403, detail="公网穿透模式下默认禁用直接键鼠注入（防止绕过安全门）")
        act = req.action.strip().lower()
        inj = state.executor.injector
        frame = state.brain.latest_frame
        if frame is not None and frame.screen_width > 0 and frame.screen_height > 0:
            left, top, sw, sh = frame.screen_left, frame.screen_top, frame.screen_width, frame.screen_height
        else:
            left, top, sw, sh = get_primary_display_geometry()

        if act in ("click", "double", "right_click", "move") and state.brain.viewport_status == "paused_unavailable":
            raise HTTPException(status_code=409, detail=state.brain.viewport_error or "选定窗口已不可用，已暂停点屏")

        def _xy() -> tuple[float, float]:
            if req.nx is None or req.ny is None:
                raise HTTPException(status_code=400, detail="nx and ny required")
            nx = min(1.0, max(0.0, float(req.nx)))
            ny = min(1.0, max(0.0, float(req.ny)))
            return left + nx * max(1, sw - 1), top + ny * max(1, sh - 1)

        async def _commit(fn: Any, *args: Any) -> None:
            ok_run, _ = await asyncio.to_thread(state.stop_gate.run_if_valid, gen, fn, *args)
            if not ok_run:
                raise HTTPException(status_code=423, detail="操作已被急停拦截")

        async def _check_uipi(pt: tuple[float, float] | None = None) -> None:
            blocked, title = await asyncio.to_thread(foreground_uipi_blocked, pt)
            if blocked:
                raise HTTPException(
                    status_code=403,
                    detail=f"目标窗口「{title}」是管理员权限，Windows 拦截了普通权限点按；请点其他普通窗口/桌面，或以管理员身份运行掌舵",
                )

        if act == "click":
            x, y = _xy()
            await _check_uipi((x, y))
            await _commit(inj.click, x, y, "left", 1)
        elif act == "double":
            x, y = _xy()
            await _check_uipi((x, y))
            await _commit(inj.click, x, y, "left", 2)
        elif act == "right_click":
            x, y = _xy()
            await _check_uipi((x, y))
            await _commit(inj.click, x, y, "right", 1)
        elif act == "move":
            x, y = _xy()
            await _commit(inj.move, x, y)
        elif act == "move_rel":
            await _commit(inj.move_rel, int(req.dx), int(req.dy))
        elif act == "move_rel_raw":
            await _commit(inj.move_rel_raw, int(req.dx), int(req.dy))
        elif act == "click_here":
            cur = await asyncio.to_thread(get_cursor_pos)
            await _check_uipi(cur)
            btn = req.button if req.button in ("left", "right", "middle") else "left"
            await _commit(inj.click_here, btn, 1)
        elif act == "double_here":
            cur = await asyncio.to_thread(get_cursor_pos)
            await _check_uipi(cur)
            await _commit(inj.click_here, "left", 2)
        elif act == "right_click_here":
            cur = await asyncio.to_thread(get_cursor_pos)
            await _check_uipi(cur)
            await _commit(inj.click_here, "right", 1)
        elif act == "mouse_down_here":
            btn = req.button if req.button in ("left", "right", "middle") else "left"
            await _commit(inj.mouse_down_here, btn)
        elif act == "mouse_up_here":
            btn = req.button if req.button in ("left", "right", "middle") else "left"
            await _commit(inj.mouse_up_here, btn)
        elif act == "scroll_here":
            await _commit(inj.scroll_here, int(req.dx), int(req.dy))
        elif act == "scroll":
            x, y = _xy() if (req.nx is not None and req.ny is not None) else (left + sw / 2, top + sh / 2)
            await _commit(inj.scroll, x, y, int(req.dx), int(req.dy))
        elif act == "press":
            if not req.keys:
                raise HTTPException(status_code=400, detail="keys required")
            await _check_uipi(None)
            await _commit(inj.press_combo, [k.lower() for k in req.keys])
        elif act == "key_down":
            key_name = (req.key or (req.keys[0] if req.keys else "")).strip().lower()
            if not key_name:
                raise HTTPException(status_code=400, detail="key required")
            try:
                await _commit(inj.key_down, key_name)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        elif act == "key_up":
            key_name = (req.key or (req.keys[0] if req.keys else "")).strip().lower()
            if not key_name:
                raise HTTPException(status_code=400, detail="key required")
            await asyncio.to_thread(inj.key_up, key_name)
        elif act == "release_all":
            await asyncio.to_thread(inj.release_all)
        elif act == "type":
            if not req.text or len(req.text) > 500:
                raise HTTPException(status_code=400, detail="text must be 1..500 chars")
            for ch in req.text:
                await _commit(inj.type_unicode_char, ch)
        elif act == "paste_text":
            if not req.text or len(req.text) > 2000:
                raise HTTPException(status_code=400, detail="text must be 1..2000 chars")
            await _check_uipi(None)
            srv_mod = sys.modules.get("pilot.server")
            clip_text_fn = getattr(srv_mod, "set_clipboard_text", _default_set_clipboard_text) if srv_mod else _default_set_clipboard_text
            ok_cp = await asyncio.to_thread(clip_text_fn, req.text)
            if ok_cp:
                await asyncio.sleep(0.05)
                await _commit(inj.press_combo, ["ctrl", "v"])
            else:
                for ch in req.text[:500]:
                    await _commit(inj.type_unicode_char, ch)
        else:
            raise HTTPException(status_code=400, detail=f"unsupported input action: {act}")

        state.power.touch()
        state.brain.request_immediate_frame(from_input=True)
        if act not in ("move_rel", "key_down", "key_up"):
            state.ledger.audit(actor=actor, action="manual_input", target=act, risk="low", outcome="ok", source_ip=ip)
        return {"ok": True, "action": act}

    @app.websocket("/api/v1/input/ws")
    async def realtime_input_ws(ws: WebSocket) -> None:
        """Ultra-low-latency (<10ms LAN) WebSocket channel for trackpad, WASD, and scroll input.

        Every single action is atomically generation-fenced by `StopGate`. Disconnecting or
        tripping E-Stop immediately releases all held keys & mouse buttons (`release_all`).
        """
        raw_tok = ws.cookies.get(COOKIE_NAME) or ws.headers.get("x-pilot-token", "")
        dev = state.ledger.authenticate_device(raw_tok)
        if dev is None:
            await ws.close(code=4401)
            return
        is_pub = state.cfg.public_tunnel_mode
        if not is_pub and state.tunnel.active_public_url is not None:
            fwd_host = (ws.headers.get("x-forwarded-host") or ws.headers.get("host") or "").lower()
            if ws.headers.get("cf-connecting-ip") or ws.headers.get("cf-ray") or "trycloudflare.com" in fwd_host:
                is_pub = True
        if is_pub and state.cfg.disable_high_risk_on_public_tunnel:
            await ws.close(code=4403)
            return

        await ws.accept()
        inj = state.executor.injector
        try:
            while True:
                raw_text = await ws.receive_text()
                try:
                    msg = json.loads(raw_text)
                except Exception:
                    continue
                act = str(msg.get("a") or msg.get("action") or "").strip().lower()
                if not act:
                    continue
                if act == "release_all":
                    inj.release_all()
                    continue
                if act == "key_up":
                    k = str(msg.get("key") or "").strip().lower()
                    if k:
                        inj.key_up(k)
                    continue
                if act == "mouse_up_here":
                    btn = str(msg.get("button") or "left")
                    inj.mouse_up_here(btn if btn in ("left", "right", "middle") else "left")
                    continue

                try:
                    gen = state.stop_gate.snapshot()
                except ControlLockedError:
                    inj.release_all()
                    await ws.send_text('{"ok":false,"locked":true}')
                    continue

                ok_run = False
                if act == "move_rel":
                    dx = int(msg.get("dx") or 0)
                    dy = int(msg.get("dy") or 0)
                    if dx or dy:
                        ok_run, _ = state.stop_gate.run_if_valid(gen, inj.move_rel, dx, dy)
                elif act == "move_rel_raw":
                    dx = int(msg.get("dx") or 0)
                    dy = int(msg.get("dy") or 0)
                    if dx or dy:
                        ok_run, _ = state.stop_gate.run_if_valid(gen, inj.move_rel_raw, dx, dy)
                elif act == "click_here":
                    btn = str(msg.get("button") or "left")
                    btn = btn if btn in ("left", "right", "middle") else "left"
                    ok_run, _ = state.stop_gate.run_if_valid(gen, inj.click_here, btn, 1)
                elif act == "double_here":
                    ok_run, _ = state.stop_gate.run_if_valid(gen, inj.click_here, "left", 2)
                elif act == "right_click_here":
                    ok_run, _ = state.stop_gate.run_if_valid(gen, inj.click_here, "right", 1)
                elif act == "mouse_down_here":
                    btn = str(msg.get("button") or "left")
                    btn = btn if btn in ("left", "right", "middle") else "left"
                    ok_run, _ = state.stop_gate.run_if_valid(gen, inj.mouse_down_here, btn)
                elif act == "scroll_here":
                    dx = int(msg.get("dx") or 0)
                    dy = int(msg.get("dy") or 0)
                    if dx or dy:
                        ok_run, _ = state.stop_gate.run_if_valid(gen, inj.scroll_here, dx, dy)
                elif act == "key_down":
                    k = str(msg.get("key") or "").strip().lower()
                    if k:
                        try:
                            ok_run, _ = state.stop_gate.run_if_valid(gen, inj.key_down, k)
                        except ValueError:
                            ok_run = False
                elif act == "press":
                    keys = [str(k).strip().lower() for k in (msg.get("keys") or []) if str(k).strip()]
                    if keys:
                        try:
                            ok_run, _ = state.stop_gate.run_if_valid(gen, inj.press_combo, keys)
                        except ValueError:
                            ok_run = False

                if ok_run:
                    state.power.touch()
                    state.brain.request_immediate_frame(from_input=True)
        except WebSocketDisconnect:
            pass
        except Exception:
            pass
        finally:
            # Never leave held WASD keys or mouse buttons stuck if mobile Wi-Fi drops!
            inj.release_all()

    @app.post("/api/v1/transcribe")
    async def transcribe_only(request: Request, execute: int = 0) -> dict[str, Any]:
        t0 = time.perf_counter()
        actor, ip = auth.require_device_or_internal(request)
        wav = await request.body()
        if not wav:
            raise HTTPException(status_code=400, detail="Empty WAV audio")
        res = await state.launcher.transcribe_wav(wav)
        if not res.get("ok") and state.asr.available():
            msg = str(res.get("message") or "")
            if "不可达" in msg or "尚未升级" in msg or not res.get("text"):
                res = await state.asr.transcribe_wav(wav)
        elif not res.get("ok") and not state.asr.available():
            res = {
                "ok": False,
                "text": "",
                "asr_unavailable": True,
                "message": "电脑端未装离线语音模型，可改用手机自带语音输入",
            }
        transcript = str(res.get("text") or "").strip()
        executed_payload: dict[str, Any] = {}
        if execute and res.get("ok") and transcript:
            try:
                gen = state.stop_gate.snapshot()
            except ControlLockedError as exc:
                executed_payload = {"executed": False, "exec_ok": False, "exec_message": str(exc)}
            else:
                risk = classify_command(transcript)
                if risk.level == "denied":
                    executed_payload = {
                        "executed": False,
                        "exec_ok": False,
                        "exec_message": f"命令被安全黑名单拦截（{risk.rule}）",
                    }
                elif risk.level == "high":
                    if state.is_public_tunnel(request) and state.cfg.disable_high_risk_on_public_tunnel:
                        executed_payload = {
                            "executed": False,
                            "exec_ok": False,
                            "exec_message": "公网模式下已禁止高危语音命令，请改用内网或组网连接",
                        }
                    else:
                        cid = "cmd_" + uuid.uuid4().hex[:12]
                        rec = state.ledger.create_confirm(
                            cid,
                            kind="command",
                            summary=f"高风险系统命令（{risk.rule}）：{transcript}",
                            countdown_s=60,
                            detail={"text": transcript, "rule": risk.rule},
                            generation=gen,
                        )
                        state.bus.publish(
                            "confirm.required",
                            confirm_id=cid,
                            kind="command",
                            summary=rec["summary"],
                            countdown_s=60,
                            expires_at=rec["expires_at"],
                        )
                        executed_payload = {
                            "executed": False,
                            "confirm_required": True,
                            "confirm_id": cid,
                            "exec_message": "请在确认卡片中核对电脑操作",
                        }
                else:
                    cmd_res: dict[str, Any] | None = None
                    # 1) Sub-10ms game & PC input reflex layer (zero LLM lag!)
                    reflex = parse_fast_reflex_action(transcript)
                    if reflex is not None:
                        m_res = await asyncio.to_thread(
                            execute_input_macro,
                            reflex["steps"],
                            injector=state.executor.injector,
                            stop_gate=state.stop_gate,
                            generation=gen,
                        )
                        cmd_res = {
                            "ok": bool(m_res.get("ok")),
                            "message": str(m_res.get("summary") or reflex["label"]),
                        }
                    # 2) Sub-20ms instant desktop website/app open or built-in Windows control
                    if cmd_res is None:
                        d_plan = detect_instant_desktop_action(transcript, launcher_dir=Path(state.cfg.launcher_dir))
                        if d_plan is not None:
                            ok_open = await asyncio.to_thread(
                                execute_instant_desktop_action,
                                d_plan,
                                stop_gate=state.stop_gate,
                                generation=gen,
                            )
                            cmd_res = {"ok": ok_open, "message": str(d_plan.get("reply") or f"已打开 {d_plan.get('title', '')}")}
                    if cmd_res is None:
                        builtin = await asyncio.to_thread(
                            execute_builtin_voice_command,
                            transcript,
                            injector=state.executor.injector,
                            stop_gate=state.stop_gate,
                            generation=gen,
                            launcher_dir=Path(state.cfg.launcher_dir),
                            set_clipboard_fn=_default_set_clipboard_text,
                            allow_high_risk=False,
                        )
                        if builtin is not None:
                            cmd_res = builtin
                    # 3) Local launcher command fallback
                    if cmd_res is None:
                        lr = await state.launcher.execute_command(transcript, confirm=False)
                        if lr.get("ok"):
                            cmd_res = lr
                    # 4) Full J.A.R.V.I.S. autonomous PC/game/vision brain for ANY complex operation!
                    if cmd_res is None and not (state.is_public_tunnel(request) and state.cfg.disable_high_risk_on_public_tunnel):
                        tools = state.agents.list_agents(wake_apps=state._cached_wake_apps)
                        jres = await state.voice_hub.jarvis.process(transcript, tools=tools)
                        if jres.get("ok"):
                            cmd_res = {"ok": True, "message": str(jres.get("reply") or "已执行")[:120]}
                    if cmd_res is None:
                        cmd_res = {
                            "ok": False,
                            "message": f"已听清「{transcript[:30]}」，请重试或切到工作台执行",
                        }
                    state.power.touch()
                    state.brain.request_immediate_frame(from_input=True)
                    state.bus.publish("command.result", text=transcript, risk="low", result=cmd_res)
                    executed_payload = {
                        "executed": True,
                        "exec_ok": bool(cmd_res.get("ok")),
                        "exec_message": str(cmd_res.get("message") or "已执行"),
                    }
        elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
        state.telemetry.record_ms(
            "voice_asr_ms",
            float(elapsed_ms),
            error=not bool(res.get("ok")),
        )
        state.ledger.audit(
            actor=actor,
            action="voice_command" if execute else "transcribe",
            target=f"{len(wav)}B/{elapsed_ms}ms",
            outcome="ok" if res.get("ok") else "failed",
            source_ip=ip,
            detail={"text": transcript[:120], **executed_payload},
        )
        return {**res, **executed_payload, "elapsed_ms": elapsed_ms}

    @app.websocket("/api/v1/screen/ws")
    async def screen_ws(ws: WebSocket) -> None:
        """Per-session isolated, zero-bufferbloat 1-frame-in-flight binary JPEG WebSocket stream.

        - Supports `?proto=2` 16-byte binary header (`FFP2` + seq + quality_gen + tier + flags + encode_ms + capture_ms)
          and stays 100% backward-compatible with older clients (`proto=1` raw JPEG).
        - Per-viewer quality isolation: a second device never overwrites the first device's quality tier.
        - Adaptive `auto` mode: smooth `1280px` LAN / `1024px` remote while active, auto-delivers a crisp
          `1920px 4:4:4` settle frame after >=350ms idle, and fast-steps down on congestion/ACK stalls.
        - Strict ACK backpressure: never piles extra frames onto a stalled socket when ACK times out.
        """
        raw_tok = ws.cookies.get(COOKIE_NAME) or ws.headers.get("x-pilot-token", "") or ws.query_params.get("token", "")
        dev = state.ledger.authenticate_device(raw_tok)
        if dev is None:
            await ws.close(code=4401)
            return

        proto = int(ws.query_params.get("proto") or "1") if str(ws.query_params.get("proto") or "1").isdigit() else 1
        is_remote = str(ws.query_params.get("remote") or "0").strip().lower() in ("1", "true", "yes")
        q_init = normalize_quality(ws.query_params.get("quality") or "auto")
        viewer_id = "scrws-" + uuid.uuid4().hex[:8]
        await ws.accept()

        state.power.acquire(viewer_id)
        vinfo = state.brain.register_stream_viewer(viewer_id, q_init, is_remote=is_remote, quality_gen=1)
        last_seq = -1
        last_sent_tier = ""
        quality_gen = 1
        user_quality = vinfo["quality"]
        effective_tier = vinfo["effective_tier"]
        sent_settle_for_seq = -1
        fast_acks = 0
        consecutive_stalls = 0
        awaiting_ack = False
        sent_at = 0.0

        ack_event = asyncio.Event()
        quality_event = asyncio.Event()
        disconnected = asyncio.Event()

        def _parse_quality_msg(text: str) -> tuple[str, int] | None:
            if not text.startswith("q:"):
                return None
            parts = text[2:].strip().split(":")
            nq = normalize_quality(parts[0])
            ngen = int(parts[1]) if len(parts) > 1 and parts[1].strip().isdigit() else (quality_gen + 1)
            return nq, ngen

        async def _rx_loop() -> None:
            nonlocal user_quality, quality_gen, effective_tier, last_seq, sent_settle_for_seq, fast_acks
            try:
                while True:
                    msg_txt = await ws.receive_text()
                    q_upd = _parse_quality_msg(msg_txt)
                    if q_upd is not None:
                        user_quality, quality_gen = q_upd
                        effective_tier = state.brain.resolve_effective_tier(user_quality, is_remote=is_remote)
                        state.brain.update_stream_viewer(
                            viewer_id,
                            quality=user_quality,
                            effective_tier=effective_tier,
                            quality_gen=quality_gen,
                        )
                        last_seq = -1
                        sent_settle_for_seq = -1
                        fast_acks = 0
                        quality_event.set()
                        # A quality change also unblocks waiting so the new tier renders immediately
                        ack_event.set()
                    else:
                        ack_event.set()
            except Exception:
                disconnected.set()
                ack_event.set()
                quality_event.set()

        rx_task = asyncio.create_task(_rx_loop(), name=f"rx-{viewer_id}")
        try:
            while not disconnected.is_set():
                if state.brain.viewport_status != "ok":
                    await asyncio.sleep(0.25)
                    continue

                if awaiting_ack:
                    try:
                        await asyncio.wait_for(ack_event.wait(), timeout=2.0)
                    except TimeoutError:
                        # Strict backpressure: NEVER push another frame while previous frame is un-ACKed!
                        consecutive_stalls += 1
                        state.telemetry.inc("stream_stalls")
                        fast_acks = 0
                        if user_quality == "auto" and effective_tier != "turbo":
                            effective_tier = "turbo"
                            state.brain.update_stream_viewer(viewer_id, effective_tier=effective_tier)
                        if consecutive_stalls >= 2:
                            await ws.close(code=1013, reason="ack_timeout_stall")
                            break
                        await ws.send_text(json.dumps({"type": "stall", "seq": last_seq, "tier": effective_tier}))
                        continue

                    if disconnected.is_set():
                        break
                    rtt_ms = (time.monotonic() - sent_at) * 1000.0
                    state.telemetry.record_ms("screen_rtt_ms", rtt_ms)
                    ack_event.clear()
                    awaiting_ack = False
                    consecutive_stalls = 0
                    if user_quality == "auto" and not quality_event.is_set():
                        if rtt_ms > 420.0 and effective_tier != "turbo":
                            effective_tier = "turbo"
                            fast_acks = 0
                            state.brain.update_stream_viewer(viewer_id, effective_tier=effective_tier)
                        elif rtt_ms < 220.0:
                            fast_acks += 1
                            target_base = "turbo" if is_remote else "smooth"
                            if fast_acks >= 12 and effective_tier != target_base:
                                effective_tier = target_base
                                fast_acks = 0
                                state.brain.update_stream_viewer(viewer_id, effective_tier=effective_tier)
                        else:
                            fast_acks = 0

                quality_changed = quality_event.is_set()
                if quality_changed:
                    quality_event.clear()

                idle_s = state.brain.seconds_since_last_input()
                in_fast_motion = (
                    idle_s < 0.35
                    and user_quality in ("auto", "smooth", "hd")
                )
                want_settle = (
                    not in_fast_motion
                    and user_quality in ("auto", "hd")
                    and not is_remote
                    and effective_tier in ("smooth", "turbo", "hd")
                    and idle_s >= 0.38
                    and last_seq > 0
                    and sent_settle_for_seq != last_seq
                )
                desired_tier = "turbo" if in_fast_motion else ("hd" if want_settle else effective_tier)

                frame = state.brain.latest_frame
                if frame is None or (not quality_changed and frame.seq == last_seq and not want_settle and last_sent_tier == desired_tier):
                    frame = await state.brain.wait_next_frame(last_seq, timeout=0.25)
                    if frame is None and (want_settle or quality_event.is_set()):
                        frame = state.brain.latest_frame
                if frame is None:
                    continue
                if not quality_changed and frame.seq == last_seq and not want_settle and last_sent_tier == desired_tier:
                    continue

                send_tier = desired_tier
                snap_gen = quality_gen
                # Avoid sending a downscaled cached frame when viewer requests a higher tier without raw match
                frame = state.brain.latest_frame
                if frame is not None and (quality_changed or want_settle or last_seq < 0):
                    tier_rank = TIER_CODES.get(send_tier, 2)
                    frame_rank = TIER_CODES.get(frame.quality_tier, 2)
                    raw_matches = (
                        getattr(state.brain, "_latest_raw", None) is not None
                        and state.brain._latest_raw[0] == frame.seq
                        and state.brain._latest_raw[1] == state.brain.viewport_version
                    )
                    if tier_rank > frame_rank and not raw_matches:
                        fresh = await state.brain.push_single_frame(prefer_raw=True)
                        if fresh is not None:
                            frame = fresh
                if frame is None:
                    continue

                # Encode/fetch strictly at this viewer's requested tier (never send stale wrong-tier bytes!)
                tiered = await asyncio.to_thread(state.brain.get_frame_for_tier, frame, send_tier)
                # Torn-header race guard: if a newer quality change landed during encode, drop and re-encode!
                if snap_gen != quality_gen:
                    state.telemetry.inc("stale_quality_dropped")
                    continue
                last_seq = tiered.seq
                last_sent_tier = send_tier
                if want_settle:
                    sent_settle_for_seq = tiered.seq

                ack_event.clear()
                if proto >= 2:
                    t_code = TIER_CODES.get(send_tier, 2)
                    flags = 1 if want_settle else 0
                    hdr = struct.pack(
                        "!4sIHBBHH",
                        b"FFP2",
                        tiered.seq & 0xFFFFFFFF,
                        snap_gen & 0xFFFF,
                        t_code,
                        flags,
                        min(65535, int(round(tiered.encode_ms))),
                        min(65535, int(round(tiered.capture_ms))),
                    )
                    await ws.send_bytes(hdr + tiered.jpeg)
                else:
                    await ws.send_bytes(tiered.jpeg)
                sent_at = time.monotonic()
                awaiting_ack = True
        except WebSocketDisconnect:
            pass
        except Exception:
            pass
        finally:
            if not rx_task.done():
                rx_task.cancel()
            state.brain.unregister_stream_viewer(viewer_id)
            state.power.release(viewer_id)

    @app.get("/api/v1/screen.jpg")
    async def screen_jpg(request: Request) -> Response:
        auth.require_device_or_internal(request, allow_internal=True)
        state.power.touch()
        if state.brain.viewport_status != "ok":
            raise HTTPException(status_code=409, detail=state.brain.viewport_error or "选定窗口不可用，已暂停画面")
        frame = state.brain.latest_frame or await state.brain.push_single_frame()
        if frame is None:
            status_code = 409 if state.brain.viewport_status != "ok" else 503
            raise HTTPException(status_code=status_code, detail=state.brain.viewport_error or "No screen frame available")
        return Response(
            content=frame.jpeg,
            media_type="image/jpeg",
            headers={
                "Cache-Control": "no-store",
                "X-Frame-Seq": str(frame.seq),
                "X-Viewport-Scope": state.brain.viewport_scope,
            },
        )

    @app.get("/api/v1/screen.mjpeg")
    async def screen_mjpeg(request: Request, quality: str | None = None) -> StreamingResponse:
        auth.require_device_or_internal(request)
        if quality in ("turbo", "smooth", "hd", "ultra", "native"):
            state.brain.set_stream_quality(quality)
        lease_id = "mjpeg-" + uuid.uuid4().hex[:8]
        state.power.acquire(lease_id)
        state.brain.active_mjpeg_viewers += 1

        async def _gen():
            last_seq = -1
            try:
                while True:
                    if await request.is_disconnected():
                        break
                    frame = await state.brain.wait_next_frame(last_seq, timeout=0.5)
                    if frame is not None and frame.seq != last_seq:
                        last_seq = frame.seq
                        head = (
                            f"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: {len(frame.jpeg)}\r\nX-Frame-Seq: {frame.seq}\r\n\r\n"
                        ).encode("ascii")
                        yield head + frame.jpeg + b"\r\n"
            finally:
                state.brain.active_mjpeg_viewers = max(0, state.brain.active_mjpeg_viewers - 1)
                state.power.release(lease_id)

        return StreamingResponse(
            _gen(),
            media_type="multipart/x-mixed-replace; boundary=frame",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/v1/events")
    async def sse_events(request: Request) -> StreamingResponse:
        auth.require_device_or_internal(request)
        last_id_hdr = request.headers.get("last-event-id") or request.query_params.get("last_event_id")
        last_id = int(last_id_hdr) if last_id_hdr and last_id_hdr.isdigit() else None
        backlog, q = state.bus.subscribe(last_id)

        async def _stream():
            try:
                for evt in backlog:
                    yield f"id: {evt['seq']}\nevent: {evt['type']}\ndata: {json.dumps(evt, ensure_ascii=False)}\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        evt = await asyncio.wait_for(q.get(), timeout=15.0)
                        yield f"id: {evt['seq']}\nevent: {evt['type']}\ndata: {json.dumps(evt, ensure_ascii=False)}\n\n"
                    except TimeoutError:
                        yield ": keepalive\n\n"
            finally:
                state.bus.unsubscribe(q)

        return StreamingResponse(
            _stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
