"""HTTP 服务：网页在浏览器里，所有对 ComfyUI 的调用都由这里中转。

中转而不是让网页直连 ComfyUI，是因为 ComfyUI 默认不开跨域；走中转对方就不用
改 ComfyUI 的启动参数，填个地址即可。
"""
from __future__ import annotations

import ipaddress
import json
import mimetypes
import os
import re
import shutil
import subprocess
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import assets as amod
import comfy_api
import deps
import director as dirmod
import downloader as dlmod
import llm
import recavsr as rcv
import regen
import canvas as cvmod
import runner
import upscale as upmod
import workflow as wfmod

BASE = Path(__file__).resolve().parent
WEB = BASE / "web"
CONFIG_PATH = BASE / "config.json"
OUTPUT_DIR = BASE / "outputs"
UPLOAD_DIR = BASE / "uploads"
DEFAULT_PROJECT = "默认项目"


def _local_input(name: str) -> Path | None:
    """ComfyUI input/ 里的文件名 → 本地 uploads/ 里的原件（提交前补传用，见 comfy_api.INPUT_RESOLVER）。"""
    name = Path(name).name
    src = UPLOAD_DIR / name
    return src if src.is_file() else None


comfy_api.INPUT_RESOLVER = _local_input


DEFAULT_CONFIG = {
    "comfyui_url": "http://127.0.0.1:8188",
    "port": 8899,
    # 监听地址。127.0.0.1＝只有本机；跑在 WSL 上给别的机器用时设 0.0.0.0，
    # 并把那几台的 IP 写进 allow_from（空列表＝不限来源）。
    "bind": "127.0.0.1",
    "allow_from": [],
    "project": DEFAULT_PROJECT,
    "last_params": {},
}

LOOPBACK = ("127.0.0.1", "localhost", "::1")


def _private_ip(h: str) -> bool:
    """字面 IP 且落在私有/回环/链路本地网段才算数。
    只认 IP、不认域名是有意的：DNS rebinding 正是「把恶意域名解析到 192.168.x.x」，
    那种请求的 Host 头带的是域名，到这里就被拒了。"""
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local

CTYPES = {".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime",
          ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
          ".webp": "image/webp", ".wav": "audio/wav", ".mp3": "audio/mpeg",
          ".m4a": "audio/mp4", ".json": "application/json; charset=utf-8",
          ".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
          ".js": "text/javascript; charset=utf-8"}


# ---------- 配置 ----------


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            cfg.update(json.loads(CONFIG_PATH.read_text("utf-8")))
        except (ValueError, OSError):
            pass
    return cfg


def public_config(cfg: dict) -> dict:
    """对外返回的配置视图：脱敏 llm.api_key（如 Harness 桥接令牌），避免明文外泄。"""
    out = dict(cfg)
    if isinstance(out.get("llm"), dict):
        llm_cfg = dict(out["llm"])
        key = llm_cfg.pop("api_key", "")
        llm_cfg["has_key"] = bool(key)
        out["llm"] = llm_cfg
    return out


def save_config(cfg: dict, *keys: str) -> None:
    """把配置写回磁盘。keys 给出这次真正改了哪几项，只写这几项。

    为什么不整份覆盖：同一个目录可能同时跑着两个实例（你自己开一个、脚本又起
    一个），而它们共用这一份 config.json。整份覆盖会把另一个进程刚改的设置冲掉，
    且冲掉的是它内存里的**旧值**——实测踩过：另一个实例切了下项目，就把这边设好的
    comfyui_url 悄悄改回了默认值，任务跑到一半连不上。
    所以写盘前先重读磁盘上的最新版，只把本次改动盖上去。
    不传 keys 就退回整份合并（仍保留磁盘上本进程不认识的键）。
    """
    disk = {}
    if CONFIG_PATH.exists():
        try:
            got = json.loads(CONFIG_PATH.read_text("utf-8"))
            if isinstance(got, dict):
                disk = got
        except (ValueError, OSError):
            pass
    if keys:
        for k in keys:
            disk[k] = cfg.get(k)
    else:
        disk.update(cfg)
    tmp = CONFIG_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(disk, ensure_ascii=False, indent=2), "utf-8")
    tmp.replace(CONFIG_PATH)
    cfg.update(disk)          # 让内存跟上磁盘，别再拿着过期值继续跑


RUNNING_PATH = BASE / ".running.json"


def note_instance(port: int) -> None:
    """记下本实例，并在同目录已有另一个实例时提醒一句。

    不拦着多开（换个端口开第二个有时候确实有用），但两边共用 config.json、
    outputs/ 和 uploads/，切项目、改 ComfyUI 地址都会互相影响，先说清楚。
    """
    try:
        got = json.loads(RUNNING_PATH.read_text("utf-8"))
        pid, other = int(got.get("pid") or 0), int(got.get("port") or 0)
    except (ValueError, OSError, TypeError, AttributeError):
        pid, other = 0, 0
    if pid and pid != os.getpid() and other != port:
        try:
            os.kill(pid, 0)          # 只探活，不真发信号
        except OSError:
            pid = 0                  # 进程早没了，是上次没清干净的残留
        if pid:
            print(f"⚠ 同目录已经跑着另一个实例（pid={pid}，端口 {other}）。\n"
                  f"  两边共用 config.json / outputs / uploads，"
                  f"切项目和改 ComfyUI 地址会互相影响。")
    try:
        RUNNING_PATH.write_text(
            json.dumps({"pid": os.getpid(), "port": port}), "utf-8")
    except OSError:
        pass


# ---------- 项目 ----------
# 一个项目 = outputs/ 下的一个文件夹，装它自己的视频和 index.json。
# 换项目只是换文件夹，互不干扰，删项目也只影响那一个文件夹。


def safe_project(name: str) -> str:
    """项目名要能直接当文件夹名：挡掉路径分隔符和 Windows 非法字符。"""
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "", str(name or "")).strip(" .")
    return name[:60] or DEFAULT_PROJECT


def project_dir(cfg: dict) -> Path:
    return OUTPUT_DIR / safe_project(cfg.get("project") or DEFAULT_PROJECT)


def req_project(cfg: dict, body: dict | None = None,
                query: dict | None = None) -> Path:
    """这次请求要操作哪个项目。

    「在看哪个项目」是**每个浏览器自己的事**，不该写进服务端配置——写进去就
    变成全局状态，一个人点一下"看看别的项目"，正在跑的后台任务就会把产物记到
    别人名下（实测踩过）。所以前端每次请求都自己带上 project，服务端只认这个。

    没带 project 的请求退回 config 里的全局值：老版本前端、直接 curl 调接口、
    以及 CLI 场景还能照常用。
    """
    name = ""
    if body:
        name = str(body.get("project") or "")
    if not name and query:
        name = str((query.get("project") or [""])[0])
    return OUTPUT_DIR / safe_project(name) if name.strip() else project_dir(cfg)


def list_projects(cfg: dict) -> dict:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    items = []
    for d in sorted(OUTPUT_DIR.iterdir(), key=lambda p: p.name):
        if not d.is_dir():
            continue
        idx = load_index_at(d)
        items.append({"name": d.name, "count": len(idx),
                      "latest": idx[0]["at"] if idx else ""})
    cur = safe_project(cfg.get("project") or DEFAULT_PROJECT)
    if cur not in [x["name"] for x in items]:
        items.append({"name": cur, "count": 0, "latest": ""})
    return {"items": items, "current": cur}


def load_index_at(d: Path) -> list[dict]:
    p = d / "index.json"
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text("utf-8"))
    except (ValueError, OSError):
        return []
    return [x for x in data if isinstance(x, dict)
            and (d / str(x.get("file", ""))).exists()]


def load_index(cfg: dict) -> list[dict]:
    return load_index_at(project_dir(cfg))


def gallery_items(cfg: dict, proj: Path | None = None) -> list[dict]:
    """画廊列表：给缺 slot 的条目从分镜表回填。

    接力要靠 latent 槽位，而槽位是出片时才分配的。导演页出的片子在
    director.json 的 clips[].slot 里记着，早期的画廊索引却没抄过去 ——
    这里按文件名补上，那些片子就还能被接续（只要 ComfyUI 那边的
    latent 还在；被清理过的话生成时会报错，那时再换一条接）。
    """
    proj = proj or project_dir(cfg)
    items = load_index_at(proj)
    if all(x.get("slot") for x in items):
        return items
    try:
        clips = dirmod.load_plan(proj).get("clips") or []
    except Exception:  # noqa: BLE001  读不到方案就算了，不影响看片
        return items
    by_file = {str(c.get("file") or ""): int(c.get("slot") or 0)
               for c in clips if c.get("file") and c.get("slot")}
    for x in items:
        if not x.get("slot"):
            x["slot"] = by_file.get(str(x.get("file") or ""), 0)
    return items


def save_index_at(d: Path, items: list[dict]) -> None:
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / "index.tmp"
    tmp.write_text(json.dumps(items[:2000], ensure_ascii=False, indent=1), "utf-8")
    tmp.replace(d / "index.json")


def save_index(cfg: dict, items: list[dict]) -> None:
    save_index_at(project_dir(cfg), items)


def migrate_flat_outputs() -> None:
    """老版本把产物直接堆在 outputs/ 根下，搬进「默认项目」文件夹。"""
    old = OUTPUT_DIR / "index.json"
    if not old.exists():
        return
    dest = OUTPUT_DIR / DEFAULT_PROJECT
    dest.mkdir(parents=True, exist_ok=True)
    for p in list(OUTPUT_DIR.iterdir()):
        if p.is_file():
            p.replace(dest / p.name)
    print(f"已把旧产物迁移到 outputs/{DEFAULT_PROJECT}/")


# ---------- 任务 ----------


class Job(runner.ProgressMixin):
    """一次只跑一个生成任务，状态给前端轮询。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.reset()

    def reset(self):
        self.running = False
        self.stage = "空闲"
        self.step = 0
        self.max_step = 0
        self.node = ""
        self.started = 0.0
        self.error = ""
        self.logs: list[str] = []
        self.result: list[dict] = []
        self.prompt_id = ""
        self._stop = False
        self._client: comfy_api.ComfyClient | None = None

    def log(self, msg: str):
        with self.lock:
            self.logs.append(f"[{time.strftime('%H:%M:%S')}] {msg}")
            self.logs[:] = self.logs[-200:]
        print(msg, flush=True)

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "running": self.running, "stage": self.stage, "step": self.step,
                "max_step": self.max_step, "node": self.node, "error": self.error,
                "elapsed": round(time.monotonic() - self.started, 1) if self.started else 0,
                "logs": list(self.logs[-60:]), "result": list(self.result),
                "prompt_id": self.prompt_id,
            }

    def request_stop(self):
        self._stop = True
        if self._client:
            self._client.interrupt()
        self.log("已发送中断请求 …")

    # -- 执行 --

    def start(self, cfg: dict, params: dict, kind: str = "generate", on_done=None) -> None:
        """on_done(result, error)：任务结束（成功、失败、被中断）时在任务线程里回调一次。
        画布的出片队列靠它把产物挂回节点，不用去轮询 snapshot（轮询会被下一条任务的 reset 冲掉）。"""
        with self.lock:                  # 连点两下「开始生成」不该起两个任务
            if self.running:
                raise RuntimeError("已经有任务在跑了，等它结束或先点「中断」。")
            self.reset()
            self.running = True
            self.started = time.monotonic()
            self.stage = "准备"
        threading.Thread(target=self._run, args=(cfg, params, kind, on_done),
                         daemon=True).start()

    def _run(self, cfg: dict, params: dict, kind: str = "generate", on_done=None):
        try:
            if kind == "upscale":
                self._do_upscale(cfg, params)
            else:
                self._do_run(cfg, params)
            with self.lock:
                self.stage = "完成" if self.result else "结束（无产物）"
        except Exception as e:  # noqa: BLE001  任何失败都要让用户在页面上看到原因
            with self.lock:
                self.error = str(e)
                self.stage = "失败"
            self.log(f"❌ {e}")
            if not isinstance(e, (comfy_api.ComfyError, RuntimeError)):
                self.log(traceback.format_exc()[-1200:])
        finally:
            with self.lock:
                self.running = False
                self._client = None
                result, error = list(self.result), self.error
            if on_done:
                try:
                    on_done(result, error)
                except Exception:  # noqa: BLE001  回调出错不能拖垮任务线程
                    traceback.print_exc()

    def _do_run(self, cfg: dict, params: dict):
        p = wfmod.normalize(params)
        if not p["prompt"]:
            raise RuntimeError("提示词不能为空。")
        if p["mode"] == "i2v" and not (p.get("first_frame") or p.get("last_frame")):
            raise RuntimeError("图生视频至少要给一张首帧或尾帧。")
        if p["mode"] == "r2v" and not (p.get("ref_images") or p.get("ref_videos")
                                       or p.get("ref_audios")):
            raise RuntimeError("参考生视频至少要给一个参考素材（图 / 视频 / 音频）。")

        # 接力：每条单发也存一份 latent 到本项目的槽位，任何一条都能被后面接续。
        # dir 由服务端按当前项目填，前端只给 slot 和 ctx——别让页面去拼服务端路径。
        proj = req_project(cfg, params)      # 任务归属在这一刻定死，之后不再看全局
        proj.mkdir(parents=True, exist_ok=True)
        cdir = dirmod.chain_dir(proj)
        chain = p.get("chain") or None
        # 接力插件是可选件。装了才谈得上「接力」和「存槽位供以后接续」——
        # 存 latent 用的 MiniMaxH3MotionContextSaveLatent 也出自这个插件，
        # 无条件塞进工作流会让没装插件的机器直接 400，可选件变成必需件。
        pr = dirmod.plugin_ready(cfg)
        if chain:
            if not pr["ok"]:
                raise RuntimeError(pr["reason"])
            ctx = int(chain.get("ctx") or wfmod.CHAIN_CTX)
            if ctx not in wfmod.CHAIN_CTX_CHOICES:
                ctx = wfmod.CHAIN_CTX
            if not int(chain.get("slot") or 0):
                raise RuntimeError("接力要指明接哪一条 —— 去画廊点「接续」。")
            p["chain"] = {"dir": cdir, "slot": int(chain["slot"]), "ctx": ctx,
                          "audio_ctx": wfmod.CHAIN_CTX_AUDIO}
            p = wfmod.normalize(p)          # ctx 变了，交付帧数要按新 ctx 重算
            self.log(f"接力自槽位 {p['chain']['slot']}（钉 {ctx} 帧）"
                     f"｜实际交付 {p['seconds']:g}s")
        slot = 0                     # 没插件就不存槽位，这条以后不能被接续，但照常出片
        if pr["ok"]:
            plan = dirmod.load_plan(proj)
            slot = dirmod.alloc_slot(plan)
            dirmod.save_plan(proj, plan)
            p["save_slot"] = slot
            p["chain_prefix"] = f"{cdir}/clip"
        else:
            self.log("没装片段接力插件，这条不存 latent 槽位（以后接不了），出片照常")

        client = comfy_api.ComfyClient(cfg["comfyui_url"])
        self._client = client
        stats = client.get_json("/system_stats")
        dev = (stats.get("devices") or [{}])[0]
        self.log(f"已连接 ComfyUI {stats.get('system', {}).get('comfyui_version', '?')}"
                 f"｜{dev.get('name', '?')}｜空闲显存 {dev.get('vram_free', 0) / 1e9:.1f} GB")

        found = {s["key"]: [n for n in client.list_models(s["folder"]) if s["match"](n)]
                 for s in deps.MODEL_SLOTS}
        models = deps.pick_models(found, p["mode"], p.get("models") or {},
                                  turbo=p["turbo"], effect=p["effect_lora"])
        for note in deps.pop_fallbacks(models):
            self.log(note)
        self.log("模型：" + "｜".join(f"{k}={v}" for k, v in models.items()))
        if p["turbo"]:
            # 装的是 4step 还是 8step 档，服务端挑完才知道，步数按实际那一档来
            want = wfmod.turbo_steps_for(models["lora"])
            if want != p["steps"]:
                self.log(f"Turbo：按装的档位把步数从 {p['steps']} 调成 {want}")
                p["steps"] = want

        stamp = time.strftime("%Y%m%d_%H%M%S")
        wf = wfmod.build(p, models, prefix=f"MiniMaxH3/{stamp}")
        self.log(f"{wfmod.MODES[p['mode']]['label']}｜{p['width']}×{p['height']}"
                 f"｜{p['seconds']:g}s（{p['length']} 帧 @24fps）"
                 f"｜{p['steps']} 步｜seed={p['seed']}"
                 f"｜加速={'开' if p['sage'] else '关'}"
                 f"｜Turbo={'开' if p['turbo'] else '关'}"
                 + (f"｜效果 LoRA={models['effect_lora']} ×{p['effect_strength']:g}"
                    if models.get("effect_lora") else ""))

        # 先连 ws 再提交，避免漏掉开头的进度消息；连不上就降级轮询
        ws = None
        try:
            ws = client.ws()
        except Exception as e:  # noqa: BLE001
            self.log(f"实时进度不可用（{e}），改用轮询，功能不受影响。")

        with self.lock:
            self.stage = "排队中"
            self.max_step = p["steps"]
        self.prompt_id = client.submit(wf)
        self.log(f"已提交，prompt_id={self.prompt_id}")

        outputs = self.wait(client, ws, self.prompt_id)

        with self.lock:
            self.stage = "取回视频"
        items = comfy_api.collect_videos(outputs)
        if not items:
            raise RuntimeError(f"任务跑完了但没有视频产物：{json.dumps(outputs)[:500]}")
        entries = []
        for i, item in enumerate(items):
            ext = os.path.splitext(str(item.get("filename", "")))[1] or ".mp4"
            name = f"{stamp}{ext}" if len(items) == 1 else f"{stamp}_{i + 1}{ext}"
            client.download(item, str(proj / name))
            if p.get("strip_audio"):
                self.log("去掉音轨：" + ("完成" if strip_audio(proj / name)
                                        else "失败（本机没有 ffmpeg 或转封装出错），保留原片"))
            entries.append({
                "file": name, "prompt": p["prompt"], "mode": p["mode"],
                "mode_label": wfmod.MODES[p["mode"]]["label"],
                "size": f"{p['width']}×{p['height']}", "seconds": p["seconds"],
                "length": p["length"], "steps": p["steps"], "seed": p["seed"],
                "models": models, "sage": p["sage"], "quality": p.get("quality", ""),
                "turbo": p["turbo"],
                "sparse": bool(p.get("sparse")), "sparse_tau": p.get("sparse_tau") or 0,
                "effect_strength": p["effect_strength"] if models.get("effect_lora") else 0,
                # 预设：画廊「复用」时整套还原
                "preset": p.get("preset") or "", "preset_tier": p.get("preset_tier") or "",
                "preset_canvas": p.get("preset_canvas") or "",
                # 素材与画幅也记进索引，前端「复用」靠它把参考区整个还原
                # （本地预览走 uploads/ 里的同名副本，出片本身只认 ComfyUI 端文件名）
                **wfmod.asset_record(p),
                "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "secs": round(time.monotonic() - self.started, 1),
                # 存了槽位才能被后面的段接续；chained_from 只是给页面显示血缘
                "slot": slot if len(items) == 1 else 0,
                "chained_from": int((p.get("chain") or {}).get("slot") or 0),
                "chain_ctx": int((p.get("chain") or {}).get("ctx") or 0),
            })
            self.log(f"✅ 已保存 {proj.name}/{name}")
        # 索引写进**发起这次任务的项目**，不能用 cfg 的「当前项目」——
        # 出片要几分钟，中途在网页上切了项目的话条目会记到别人名下
        save_index_at(proj, entries + load_index_at(proj))
        with self.lock:
            self.result = entries

    def _do_upscale(self, cfg: dict, params: dict):
        """把画廊里的某条片子送去超分，产物作为新条目回插画廊。

        三个引擎：engine="recavsr" 走 ReCaVSR（快，见 recavsr.py）；默认 SeedVR2（忠实放大、字不糊）；
        engine="h3regen" 走 H3 重绘（实验，见 regen.py）。
        """
        proj = req_project(cfg, params)
        name = str(params.get("file") or "")
        src = (proj / name).resolve()
        if not name or not str(src).startswith(str(proj.resolve())) or not src.exists():
            raise RuntimeError("要超分的视频不在当前项目里。")
        src_item = next((x for x in load_index_at(proj) if x.get("file") == name), {})

        client = comfy_api.ComfyClient(cfg["comfyui_url"])
        self._client = client
        # ComfyUI 的 /interrupt 是异步的：上一个任务可能还占着显存没退干净。
        # 这时候提交，两份权重同时压在卡上就会全程 offload，慢几倍。等它退。
        for _ in range(30):
            if not client.busy():
                break
            with self.lock:
                self.stage = "等 ComfyUI 上一个任务退出"
            time.sleep(2)
        stats = client.get_json("/system_stats")
        dev = (stats.get("devices") or [{}])[0]
        self.log(f"已连接 ComfyUI｜{dev.get('name', '?')}"
                 f"｜空闲显存 {dev.get('vram_free', 0) / 1e9:.1f} GB")

        engine = str(params.get("engine") or "")
        regen_mode = engine == "h3regen"
        prepare = {"h3regen": self._prep_regen,
                   "recavsr": self._prep_recavsr}.get(engine, self._prep_seedvr2)
        build, steps = prepare(client, name, src_item, {**params, "_src_path": str(src)})

        # 先让 ComfyUI 卸掉常驻的大模型：H3 是 20GB+ 的家伙，跑完还占着显存的话
        # 超分这边会被挤到只能用极小的分块，甚至直接卡在 VAE 上。
        try:
            client.post_json("/free", {"unload_models": True, "free_memory": True})
            self.log("已请求 ComfyUI 释放显存")
        except Exception as e:  # noqa: BLE001
            self.log(f"释放显存失败（{e}），继续试，显存可能吃紧")

        with self.lock:
            self.stage = "上传源视频"
        up_name = client.upload(src.name, src.read_bytes())
        if regen_mode:
            client.upload(regen.SILENCE_FILE, regen.silence_wav())
        built = build(up_name, time.strftime("%Y%m%d_%H%M%S"))
        wf, out_tag, size, upscaled = built[:4]
        post = built[4] if len(built) > 4 else None     # 下载回来之后的本地后处理（如装回原音轨）

        ws = None
        try:
            ws = client.ws()
        except Exception as e:  # noqa: BLE001
            self.log(f"实时进度不可用（{e}），改用轮询，功能不受影响。")
        with self.lock:
            self.stage = "排队中"
            self.max_step = steps
        self.prompt_id = client.submit(wf)
        self.log(f"已提交，prompt_id={self.prompt_id}")

        outputs = self.wait(client, ws, self.prompt_id, timeout=14400)
        with self.lock:
            self.stage = "取回视频"
        items = comfy_api.collect_videos(outputs)
        if not items:
            raise RuntimeError(f"跑完了但没有视频产物：{json.dumps(outputs)[:500]}")

        entries = []
        for i, item in enumerate(items):
            ext = os.path.splitext(str(item.get("filename", "")))[1] or ".mp4"
            base = os.path.splitext(name)[0]
            out_name = f"{base}_{out_tag}{'' if i == 0 else f'_{i + 1}'}{ext}"
            client.download(item, str(proj / out_name))
            if post:
                post(proj / out_name)
            entries.append({
                **{k: src_item.get(k) for k in
                   ("prompt", "mode", "mode_label", "seconds", "length", "seed",
                    "steps", "quality") if src_item.get(k) is not None},
                "file": out_name,
                "size": size,
                "upscaled": {"from": name, **upscaled},
                "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "secs": round(time.monotonic() - self.started, 1),
            })
            self.log(f"✅ 已保存 {proj.name}/{out_name}")
        # 索引写进**发起这次任务的项目**，不能用 cfg 的「当前项目」——
        # 出片要几分钟，中途在网页上切了项目的话条目会记到别人名下
        save_index_at(proj, entries + load_index_at(proj))
        with self.lock:
            self.result = entries

    def _prep_seedvr2(self, client, name: str, src_item: dict, params: dict):
        """SeedVR2：挑模型、记日志，返回 (build(上传名, 时间戳), 步数)。"""
        res = upmod.RES_BY_KEY.get(str(params.get("resolution") or ""),
                                   upmod.RES_BY_KEY[upmod.DEFAULT_RESOLUTION])
        dit_slot = deps.SLOT_BY_KEY["seedvr2_dit"]
        vae_slot = deps.SLOT_BY_KEY["seedvr2_vae"]
        dits = [n for n in client.list_models(dit_slot["folder"]) if dit_slot["match"](n)]
        vaes = [n for n in client.list_models(vae_slot["folder"]) if vae_slot["match"](n)]
        if not dits or not vaes:
            raise RuntimeError(
                "缺超分模型。去「环境自检」页按提示下载 SeedVR2 的主模型和 VAE"
                "（注意要 Comfy-Org/seedvr2 那份，第三方 CLI 打包的版本 ComfyUI 认不出来）。")
        dit = str(params.get("model") or "")
        if dit not in dits:
            # 没指定就挑 7B 非 sharp 版：实测画质最自然，且只比 3B 慢约 15%
            dit = next((n for n in dits if "7b" in n.lower() and "sharp" not in n.lower()),
                       dits[0])

        frames = int(src_item.get("length") or 0)
        est = upmod.estimate_minutes(frames, res["short"], dit) if frames else 0
        tail = f"，再拉伸到 {res['stretch']}" if res["stretch"] else ""
        self.log(f"超分 {name} → 短边 {res['short']}{tail}｜{dit}"
                 + (f"｜预计 {est:.0f} 分钟（4090 基准）" if est else ""))
        final_short = res["stretch"] or res["short"]

        def build(up_name: str, stamp: str):
            wf = upmod.build(
                up_name, res["short"], dit_model=dit, vae_model=vaes[0],
                stretch_to=res["stretch"],
                seed=int(params.get("seed") or 42),
                color_correction=str(params.get("color") or upmod.DEFAULT_COLOR),
                chunking_mode=str(params.get("chunking") or upmod.DEFAULT_CHUNKING),
                frames_per_chunk=int(params.get("frames_per_chunk")
                                     or upmod.DEFAULT_FRAMES_PER_CHUNK),
                temporal_overlap=int(params.get("overlap") or upmod.DEFAULT_OVERLAP),
                tile_size=int(params.get("tile") or upmod.DEFAULT_TILE),
                tile_overlap=int(params.get("tile_overlap") or upmod.DEFAULT_TILE_OVERLAP),
                filename_prefix=f"MiniMaxH3-upscale/{stamp}")
            return (wf, f"up{final_short}p", f"短边 {final_short}",
                    {"short": res["short"], "stretch": res["stretch"], "model": dit,
                     "label": f"SeedVR2 {res['label']}"})
        return build, 1                  # SeedVR2 是单步扩散

    def _prep_recavsr(self, client, name: str, src_item: dict, params: dict):
        """ReCaVSR：查齐节点和三个文件、本机找切点，返回 (build(上传名, 时间戳), 步数)。"""
        res = rcv.RES_BY_KEY.get(str(params.get("resolution") or ""),
                                 rcv.RES_BY_KEY[rcv.DEFAULT_RESOLUTION])
        found = {}
        for key in ("recavsr_dit", "recavsr_decoder", "recavsr_prompt"):
            s = deps.SLOT_BY_KEY[key]
            found[key] = [n for n in client.list_models(s["folder"]) if s["match"](n)]
        missing = [deps.SLOT_BY_KEY[k]["title"] for k, v in found.items() if not v]
        try:
            has_node = bool(client.get_json(f"/object_info/{rcv.NODE}", timeout=10))
        except Exception:  # noqa: BLE001
            has_node = False
        if not has_node:
            missing.insert(0, f"ReCaVSR 节点（ComfyUI ≥ {rcv.MIN_COMFY}，"
                              f"git clone {rcv.NODE_REPO} 进 custom_nodes 后重启 ComfyUI）")
        if missing:
            raise RuntimeError("ReCaVSR 还缺：" + "；".join(missing) + "。去「环境自检」页按提示补齐。")
        want = str(params.get("model") or "")
        transformer = want if want in found["recavsr_dit"] else rcv.pick_transformer(found["recavsr_dit"])

        src = Path(params["_src_path"])           # _do_upscale 塞进来的本地源片（找切点、装回音轨要用）
        info = rcv.probe(src)
        w, h = (info.get("width"), info.get("height")) if info else rcv.parse_size(src_item.get("size"))
        if not (w and h):
            raise RuntimeError("拿不到源片分辨率（本机没装 ffprobe，画廊记录里也没有尺寸）。"
                               "装上 ffmpeg 再试，或改用 SeedVR2 引擎。")
        scale = rcv.scale_for(min(w, h), res["short"])
        out_w, out_h = round(w * scale), round(h * scale)
        fps = info.get("fps") or 24.0
        frames = info.get("frames") or int(round(float(src_item.get("seconds") or 5) * fps))

        # 切点：模型把整条当一个镜头，硬切后半秒会沾上一个镜头变糊，所以按镜头拆开各自超
        with self.lock:
            self.stage = "找切点"
        cuts = rcv.detect_cuts(src, fps) if rcv.have_ffmpeg() else []
        segments = rcv.plan_segments(cuts, frames) if frames else []
        if not rcv.have_ffmpeg():
            self.log("本机没有 ffmpeg：不按切点拆段（多镜头片的切点后会略软），音轨用节点自带的。")
        eta = rcv.estimate_seconds(frames, res["short"])
        self.log(f"ReCaVSR {name} → {out_w}×{out_h}（{scale:g} 倍）｜{transformer}"
                 + (f"｜按 {len(segments)} 个镜头分段（节点 u0…u{len(segments) - 1}）" if len(segments) > 1
                    else "｜单镜头整条超")
                 + f"｜预计约 {max(1, round(eta / 60))} 分钟（4090）")

        def post(path: Path):
            # 拆段时每段音频各自重编码，拼完会短一点、接缝错位几十毫秒：直接装回源片原音轨
            if rcv.restore_audio(path, src):
                self.log("已装回源片原音轨（不重编码）")

        def build(up_name: str, stamp: str):
            wf = rcv.build(up_name, transformer=transformer, scale=scale, segments=segments, fps=fps,
                           seed=int(params.get("seed") or 42),
                           filename_prefix=f"MiniMaxH3-upscale/{stamp}_recavsr")
            return (wf, f"rcv{res['short']}p", f"{out_w}×{out_h}",
                    {"short": res["short"], "stretch": 0, "engine": "recavsr",
                     "shots": max(1, len(segments)),
                     "model": f"ReCaVSR · {'int8' if 'int8' in transformer.lower() else 'bf16'}",
                     "label": f"ReCaVSR {res['label']}"},
                    post if rcv.have_ffmpeg() else None)
        return build, 1

    def _prep_regen(self, client, name: str, src_item: dict, params: dict):
        """H3 重绘（实验）：查齐模型和节点，返回 (build(上传名, 时间戳), 步数)。"""
        tier = regen.TIER_BY_KEY.get(str(params.get("tier") or ""), regen.TIER_BY_KEY[regen.DEFAULT_TIER])
        res = regen.RES_BY_KEY.get(str(params.get("resolution") or ""),
                                   regen.RES_BY_KEY[regen.DEFAULT_RESOLUTION])
        found = {}
        for key in ("unet_flf", "clip", "vae_video", "vae_audio",
                    "regen_lora", "regen_sharp", "regen_upscaler"):
            s = deps.SLOT_BY_KEY[key]
            found[key] = [n for n in client.list_models(s["folder"]) if s["match"](n)]
        missing = [deps.SLOT_BY_KEY[k]["title"] for k in
                   ("unet_flf", "clip", "vae_video", "vae_audio", "regen_lora", "regen_upscaler")
                   if not found[k]]
        try:
            has_node = bool(client.get_json(f"/object_info/{regen.UPSCALER_NODE}", timeout=10))
        except Exception:  # noqa: BLE001
            has_node = False
        if not has_node:
            missing.append(f"潜空间放大器节点（git clone {regen.UPSCALER_NODE_REPO} 进 custom_nodes 后重启 ComfyUI）")
        if missing:
            raise RuntimeError("H3 重绘还缺：" + "；".join(missing) + "。去「环境自检」页按提示补齐。")

        # 主模型优先剪枝档：曲线形式才挂得上 Sharp 分支，还比全参数档少载 13 GB。
        # 重绘是图生线（fl2va）的活，r2v 出的片子也用它——实测没问题
        unets = found["unet_flf"]
        unet = (next((n for n in unets if regen.is_curve_form(n) and "int8" in n.lower()), "")
                or next((n for n in unets if regen.is_curve_form(n)), "") or unets[0])
        sharp = found["regen_sharp"][0] if found["regen_sharp"] and regen.is_curve_form(unet) else ""
        try:
            sparse = bool(client.get_json("/object_info/BlockSparseAttention", timeout=10))
        except Exception:  # noqa: BLE001
            sparse = False
        self.log(f"H3 重绘 {name} → {res['label']}｜{tier['label']}｜{unet}"
                 + ("｜+Sharp" if sharp else "｜无 Sharp（主模型不是剪枝档或没装分支）")
                 + ("｜稀疏注意力" if sparse else "") + f"｜预计 {res['eta']}")

        def build(up_name: str, stamp: str):
            wf = regen.build(
                up_name, unet=unet, clip=found["clip"][0], vae_video=found["vae_video"][0],
                vae_audio=found["vae_audio"][0], lora=found["regen_lora"][0],
                upscaler=found["regen_upscaler"][0], silence_name=regen.SILENCE_FILE,
                prompt=str(src_item.get("prompt") or ""), tier=tier["key"], resolution=res["key"],
                sharp=sharp, sparse=sparse, seed=int(params.get("seed") or 42),
                filename_prefix=f"MiniMaxH3-upscale/{stamp}_regen")
            return (wf, f"regen{res['short']}p" + ("" if tier["key"] == "faithful" else "_redraw"),
                    f"短边 {res['short']}",
                    {"short": res["short"], "stretch": 0, "engine": "h3regen", "tier": tier["key"],
                     "model": f"H3 重绘 · {tier['label'].split('（')[0]}",
                     "label": f"H3 重绘 {res['label']}"})
        return build, tier["steps"]



def _vram(client) -> dict:
    """显存 / 系统内存的空闲量，单位 GB。取不到就返回空，不让它拖垮调用方。"""
    try:
        s = client.get_json("/system_stats", timeout=15)
    except Exception:  # noqa: BLE001
        return {}
    g = (s.get("devices") or [{}])[0]
    sysinfo = s.get("system") or {}
    G = 1 << 30
    return {"vram_free": round(g.get("vram_free", 0) / G, 1),
            "vram_total": round(g.get("vram_total", 0) / G, 1),
            "ram_free": round(sysinfo.get("ram_free", 0) / G, 1),
            "ram_total": round(sysinfo.get("ram_total", 0) / G, 1)}


def handle_export(cfg: dict, body: dict) -> dict:
    """把本项目的出片整批复制到用户指定的文件夹。

    这是本机工具，服务端和浏览器在同一台机器上，所以直接文件复制——
    比让浏览器一条条走 HTTP 下载快几个数量级（几十上百 MB 是瞬间的事），
    也不用去碰 File System Access API 那套只有部分浏览器支持的东西。
    """
    proj = req_project(cfg, body)
    raw = str(body.get("folder") or "").strip()
    if not raw:
        raise RuntimeError("没有选文件夹。")
    dest = Path(os.path.expanduser(raw)).resolve()
    if not dest.is_dir():
        raise RuntimeError(f"这个文件夹不存在：{dest}")
    if dest == proj.resolve():
        raise RuntimeError("目标就是项目自己的文件夹，不用导。")

    want = body.get("files")
    names = ([str(x) for x in want] if isinstance(want, list) and want
             else [x.get("file") for x in gallery_items(cfg, proj)])
    if not want and bool(body.get("with_stitched")):
        # 「全部」就该是全部：画廊之外的 mp4（拼好的成片、手工剪的版本）一并带走。
        # 画廊索引本身已经含了所有段文件（每次渲染都 append，新旧版都在）。
        known = set(names)
        names += [p.name for p in sorted(proj.glob("*.mp4")) if p.name not in known]

    copied, missing, seen = [], [], set()
    for n in names:
        if not n or n in seen:
            continue
        seen.add(n)
        src = proj / n
        # 只允许项目文件夹里的东西出去，挡住 ../ 这类
        if not src.is_file() or not str(src.resolve()).startswith(str(proj.resolve())):
            missing.append(n)
            continue
        out = dest / src.name
        if out.exists():                     # 重名不覆盖，顺延编号
            stem, suf, k = out.stem, out.suffix, 1
            while out.exists():
                out, k = dest / f"{stem}-{k}{suf}", k + 1
        shutil.copy2(src, out)
        copied.append(out.name)
    return {"folder": str(dest), "copied": copied, "missing": missing,
            "bytes": sum((dest / n).stat().st_size for n in copied)}


def handle_project(cfg: dict, body: dict, busy_project: str = "") -> dict:
    """新建 / 切换 / 重命名 / 删除项目。删除会连同该项目的视频一起删掉。

    busy_project 是此刻正在出片的项目名——删或改名它会把渲染循环正在写的
    目录抽掉，产物散落、状态错乱，所以直接拒绝。
    """
    action = str(body.get("action") or "switch")
    name = safe_project(body.get("name"))
    if action in ("delete", "rename") and busy_project and name == busy_project:
        raise RuntimeError(f"「{name}」正在出片，不能{'删除' if action == 'delete' else '改名'}"
                           f"——先去导演页停下来。")
    if action in ("create", "switch"):
        (OUTPUT_DIR / name).mkdir(parents=True, exist_ok=True)
        cfg["project"] = name
    elif action == "rename":
        new = safe_project(body.get("new_name"))
        src, dst = OUTPUT_DIR / name, OUTPUT_DIR / new
        if new != name:
            if dst.exists():
                raise RuntimeError(f"已经有叫「{new}」的项目了")
            if src.exists():
                src.rename(dst)
            else:
                dst.mkdir(parents=True, exist_ok=True)
            if safe_project(cfg.get("project")) == name:
                cfg["project"] = new
    elif action == "delete":
        target = (OUTPUT_DIR / name).resolve()
        if not str(target).startswith(str(OUTPUT_DIR.resolve())) or target == OUTPUT_DIR.resolve():
            raise RuntimeError("路径不合法")
        shutil.rmtree(target, ignore_errors=True)
        if safe_project(cfg.get("project")) == name:
            rest = [d.name for d in OUTPUT_DIR.iterdir() if d.is_dir()]
            cfg["project"] = rest[0] if rest else DEFAULT_PROJECT
        (OUTPUT_DIR / safe_project(cfg["project"])).mkdir(parents=True, exist_ok=True)
    else:
        raise RuntimeError(f"未知操作 {action}")
    save_config(cfg, "project")
    return list_projects(cfg)


# ---------- 素材上传 ----------


def prep_and_upload(cfg: dict, filename: str, blob: bytes, kind: str) -> dict:
    """存一份本地预览，必要时用 ffmpeg 规整，再传给 ComfyUI。

    落地与上传的细节都在 assets.py，导演页整包导入本地文件夹走的是同一套。
    若此刻 ComfyUI 还没启动，保留本地副本返回：导演页梳理素材/拆分镜/写提示词可照常跑，
    等真正提交出片时 ensure_uploaded / INPUT_RESOLVER 会自动补传到 ComfyUI。
    """
    local = amod.stage_bytes(UPLOAD_DIR, filename, blob)
    try:
        up = amod.push(cfg, local, kind)
    except Exception as e:  # noqa: BLE001
        up = {"comfy": local.name, "preview": f"/uploads/{local.name}",
              "local": local.name, "note": f"ComfyUI 暂未连接（{e}），已存工作台本地，出片时自动补传"}
    return {"name": up["comfy"], "preview": up["preview"],
            "local": up["local"], "note": up["note"]}


# ---------- 导演 ----------


def director_payload(cfg: dict, run: "dirmod.Run", proj: Path | None = None) -> dict:
    """导演页的全量状态：素材库、剧本、分镜表、体检结果、跑到哪了。"""
    proj = proj or project_dir(cfg)
    plan = dirmod.load_plan(proj)
    return {
        "plan": plan,
        "review": dirmod.review(plan, proj),
        "llm": llm.status(cfg),
        "providers": llm.PROVIDERS,
        "per_clip_max": amod.PER_CLIP_MAX,
        "max_shots": dirmod.MAX_SHOTS_PER_CLIP,
        "run": run.snapshot(),
        "project": proj.name,
        "has_ffmpeg": bool(shutil.which("ffmpeg")),
    }


def handle_director(cfg: dict, body: dict, run: "dirmod.Run", job: Job) -> dict:
    """导演页的所有写操作，按 action 分发。"""
    action = str(body.get("action") or "")
    proj = req_project(cfg, body)

    if action == "save":                      # 页面上改了剧本 / 素材说明 / 分镜表
        incoming = body.get("plan")
        if not isinstance(incoming, dict):
            raise RuntimeError("没有收到要保存的内容。")
        # 渲染循环开跑时 load_plan 一次、之后每段结束整份写回，期间外部写盘会被
        # 它的内存副本覆盖——不报错、不提示，改动凭空消失。宁可在这里拒绝。
        if run.running and run.project == proj.name:
            raise RuntimeError("「%s」正在出片，这时改方案会被出片进程覆盖掉。"
                               "用运行条上的「跑完这段就停」停下再改。" % proj.name)
        dirmod.save_plan(proj, {**dirmod.load_plan(proj), **incoming})
        out = director_payload(cfg, run, proj)
        dirmod.log_gates(proj, out["review"], "save")   # 体检结果记一笔，同状态不重复
        return out

    if action == "take":                      # 某段切到第几版（只改指针，不重渲染）
        if run.running:
            raise RuntimeError("正在出片，先停下再切版本。")
        idx, want = int(body.get("idx") or 0), int(body.get("take") or 0)
        plan = dirmod.load_plan(proj)
        hit = next((c for c in plan.get("clips") or [] if int(c.get("idx") or 0) == idx), None)
        if not hit:
            raise RuntimeError(f"没有第 {idx} 段。")
        if not (hit.get("takes") or []):
            raise RuntimeError(f"第 {idx} 段只有一版，没得切。")
        dirmod.apply_take(hit, want)
        dirmod.save_plan(proj, plan)
        return director_payload(cfg, run, proj)

    if action == "llm":                       # 换 provider / 填 key
        got = body.get("llm") or {}
        cfg["llm"] = {**(cfg.get("llm") or {}),
                      **{k: str(got.get(k) or "").strip()
                         for k in ("provider", "model", "base_url", "api_key")
                         if k in got}}
        llm._BRIDGE_CACHE.clear()
        save_config(cfg, "llm")
        return director_payload(cfg, run, proj)

    if action == "browse":                    # 网页端的文件夹选择器：列子目录
        return amod.browse_dir(str(body.get("path") or ""))

    if action == "scan":                      # 看一眼本地文件夹里有什么
        return amod.scan_folder(str(body.get("folder") or ""))

    if action == "import":                    # 把选中的本地文件收进素材库
        plan = dirmod.load_plan(proj)
        pool = plan.setdefault("pool", [])
        paths = [str(x) for x in (body.get("paths") or []) if x]
        if not paths:
            raise RuntimeError("没有选中任何文件。")
        added, failed = [], []
        for path in paths:
            try:
                added.append(amod.add(cfg, pool, UPLOAD_DIR, src=Path(path)))
            except Exception as e:  # noqa: BLE001  单个失败不该中断整批导入
                failed.append(f"{os.path.basename(path)}：{e}")
        if body.get("folder"):
            plan["assets_dir"] = str(body["folder"])
        dirmod.save_plan(proj, plan)
        out = director_payload(cfg, run, proj)
        out["imported"] = len(added)
        out["failed"] = failed
        return out

    if action == "asset_adopt":               # 网页里单个上传的，收进素材库
        plan = dirmod.load_plan(proj)
        pool = plan.setdefault("pool", [])
        local = os.path.basename(str(body.get("local") or ""))
        src = (UPLOAD_DIR / local).resolve()
        if not local or not str(src).startswith(str(UPLOAD_DIR.resolve())) \
                or not src.exists():
            raise RuntimeError("找不到刚上传的那个文件。")
        amod.add(cfg, pool, UPLOAD_DIR, src=src,
                 shown_name=str(body.get("name") or local))
        dirmod.save_plan(proj, plan)
        return director_payload(cfg, run, proj)

    if action == "asset_del":
        plan = dirmod.load_plan(proj)
        aid = str(body.get("id") or "")
        plan["pool"] = [a for a in plan.get("pool") or [] if a.get("id") != aid]
        for c in plan.get("clips") or []:     # 顺手把分镜里对它的引用摘掉
            c["use"] = [x for x in (c.get("use") or []) if x != aid]
        dirmod.save_plan(proj, plan)
        return director_payload(cfg, run, proj)

    if action == "cancel":
        # soft=True：当前段跑完再停，不浪费已经算了十几分钟的那一段
        run.request_stop(soft=bool(body.get("soft")))
        return director_payload(cfg, run, proj)

    if action == "plugin":
        return dirmod.plugin_ready(cfg)

    if action == "run":
        phase = str(body.get("phase") or "")
        if phase not in ("tidy", "plan", "prompt", "render", "stitch"):
            raise RuntimeError(f"不认识的阶段：{phase}")
        if job.running:
            raise RuntimeError("「生成」页正在跑任务，两边共用同一台显卡，等它跑完再来。")
        if phase in ("tidy", "plan", "prompt") and not llm.status(cfg)["ok"]:
            raise RuntimeError(llm.status(cfg)["reason"])
        opts = {k: body.get(k) for k in
                ("only", "overwrite", "redo_all", "keep_going")}
        if opts.get("only") is not None:
            opts["only"] = int(opts["only"])
        # 索引要写进**发起这次任务的那个项目**，不能用 cfg 里的「当前项目」——
        # 一跑就是几小时，中途在别处切了项目的话，条目会记到别人名下
        # （视频本身没事，proj 在任务启动时就捕获了）
        run.start(cfg, proj, phase, opts,
                  on_entry=lambda e, d=proj: save_index_at(d, [e] + load_index_at(d)))
        return director_payload(cfg, run, proj)

    raise RuntimeError(f"未知操作 {action}")


# ---------- 画布 ----------
# 画布的读写、排队、拼片都在 canvas.py；这里只做 HTTP 适配和几样要用到 server 全局状态的动作
# （上传目录、导演方案、分镜引擎）。网页、AI（h3.py 命令行）走同一组 action。

CANVAS_HTTP = {"bad_input": 400, "not_found": 404, "blocked": 409, "needs_confirmation": 409,
               "busy": 409, "pending": 409, "env": 500, "failed": 500}


def canvas_payload(cfg: dict, crun: "cvmod.CanvasRunner", proj: Path, view: str = "full",
                   since: int = -1) -> dict:
    with cvmod._LOCK:
        doc = cvmod.load(proj)
    doc = crun.reconcile(proj, doc)
    q = crun.snapshot(proj)
    base = {"project": proj.name, "rev": doc["rev"], "queue": q,
            "url": "/#canvas", "summary": cvmod.summary(doc), "workdir": str(BASE)}
    if view == "brief":                  # 给 AI 的精简视图：每个节点一行要点 + 体检
        rv = cvmod.review(doc)
        base["nodes"] = [cvmod.node_brief(doc, n, rv.get(n["id"])) for n in doc["nodes"]]
        base["next"] = canvas_next(doc, rv, q)
        return base
    if since >= 0 and since == doc["rev"]:
        return dict(base, changed=False)  # 网页轮询：没变就不回整张图
    base.update(changed=True, canvas=doc, review=cvmod.review(doc))
    return base


def canvas_next(doc: dict, rv: dict, q: dict) -> list[str]:
    nxt = []
    gens = [n for n in doc["nodes"] if cvmod.is_gen(n)]
    if not doc["nodes"]:
        nxt.append("画布是空的：h3 upload <素材> 建素材节点，再 h3 node create video --ref node:<id> --prompt … --run")
    blocked = [n for n in gens if rv.get(n["id"], {}).get("problems") and not n.get("outputs")]
    if blocked:
        nxt.append(f"{len(blocked)} 个视频节点还不能跑（看 nodes[].problems）：" + "、".join(n["title"] for n in blocked[:5]))
    ready = [n for n in gens if not n.get("outputs") and not rv.get(n["id"], {}).get("problems")
             and (n.get("run") or {}).get("state") not in ("queued", "running")]
    if ready:
        nxt.append("可以出片：h3 node run " + " ".join(f"--node-id {n['id']}" for n in ready[:8]))
    failed = [n for n in gens if (n.get("run") or {}).get("state") in ("failed", "interrupted")]
    if failed:
        nxt.append("失败的节点：" + "、".join(f"{n['title']}（{(n['run'].get('error') or '')[:40]}）" for n in failed[:4]))
    if q.get("busy"):
        nxt.append("队列在跑：h3 op wait <submit_id> 等结果")
    return nxt


def _ai_prompt(cfg: dict, proj: Path, doc: dict, nid: str, idea: str) -> str:
    """让内置分镜引擎给一个视频节点写六段式提示词。参考编号回写成 @[标题]，连线顺序改了也不会错位。"""
    c = cvmod.compile_node(doc, nid)
    node = cvmod.by_id(doc)[nid]
    mode = c["mode"]
    lines = []
    for it in c["inputs"]:
        src = cvmod.by_id(doc)[it["node"]]
        desc = (src.get("note") or src.get("text") or "").strip()[:600]
        tag = f"<{it['tag']}>" if it["tag"] else cvmod.ROLES.get(it["role"], it["role"])
        lines.append(f"{tag} = 「{src['title']}」" + (f"：{desc}" if desc else "")
                     + ("" if it["use"] else "（这条片子用不上）"))
    texts = [src.get("text", "").strip() for e, src in cvmod.inputs_of(doc, nid)
             if e["role"] == "text" and src.get("text", "").strip()]
    g = node["gen"]
    system = dirmod._prompt_system()
    if mode != "r2v":
        head = {"t2v": "你在为 MiniMax H3 的「文生视频」写提示词：没有参考图，画面、人物、声音全靠文字。",
                "i2v": "你在为 MiniMax H3 的「图生视频」写提示词：首帧 / 尾帧图已经给定画面，"
                       "提示词写接下来发生什么（动作、台词、声音、运镜），别重新描述首帧里已有的东西。"}[mode]
        system = head + "\n" + system.split("\n", 1)[1]
    user = (f"这一段的规格：时长 {g['seconds']:g} 秒，画幅 {g['aspect']}，玩法 {cvmod.MODE_CN[mode]}\n\n"
            f"这一段的素材（只有这些，引用时照抄编号）：\n" + ("\n".join(lines) or "（没有参考素材）") + "\n\n"
            + (("下面这些文本会自动拼在提示词开头，**不要重复**，与它们保持一致即可：\n"
                + "\n---\n".join(texts) + "\n\n") if texts else "")
            + (f"现有提示词（在它基础上改好）：\n{g['prompt']}\n\n" if g["prompt"].strip() else "")
            + f"这一段要拍的内容：\n{idea or node.get('note') or node['title']}")
    out = dirmod._unfence(llm.chat(cfg, system, user).strip())
    if not out:
        raise cvmod.CanvasError("分镜引擎返回了空内容，再试一次。", "failed")
    back = {}
    for it in c["inputs"]:
        if it["tag"]:
            back[f"<{it['tag']}>"] = f"@[{it['title']}]"
    return re.sub(r"<(Picture|Video|Audio) \d+>", lambda m: back.get(m.group(0), m.group(0)), out)


def handle_canvas(cfg: dict, body: dict, crun: "cvmod.CanvasRunner") -> dict:
    action = str(body.get("action") or "")
    proj = req_project(cfg, body)
    actor = str(body.get("actor") or "user")[:20]
    P = lambda **x: dict(canvas_payload(cfg, crun, proj), **x)  # noqa: E731

    if action == "patch":                     # 网页的增量保存
        with cvmod._LOCK:
            doc = cvmod.load(proj)
            # 这次保存之前别人（AI、另一个标签页、出片队列）改过 → 把整张图带回去让页面合并
            stale = int(body.get("base_rev") if body.get("base_rev") is not None else -1) != doc["rev"]
            got = cvmod.apply_patch(doc, body, actor)
            if body.get("note"):
                cvmod.note(doc, actor, str(body["note"])[:200], got["changed"])
            cvmod.save(proj, doc)
        out = {"rev": doc["rev"], "project": proj.name, "data": got, "review": cvmod.review(doc)}
        if stale:
            out["canvas"] = doc
        return out

    if action == "node_create":
        spec = body.get("node") or {}
        r = cvmod.mutate(proj, lambda d: cvmod.create_node(d, spec, actor), actor,
                         lambda d, n: (f"新建{cvmod.TYPE_CN.get(n['type'], '')}节点「{n['title']}」", [n["id"]]))
        data = {"node": r["data"]}
        if body.get("run"):
            data["ops"] = crun.enqueue(proj, [r["data"]["id"]], [body.get("submit_id")], actor)
        return P(data=data)

    if action == "node_edit":
        nid = str(body.get("node_id") or "")

        def fn(d):
            n = cvmod.edit_node(d, nid, body.get("patch") or {}, actor)
            for ref in body.get("refs") or []:
                cvmod.add_edge(d, ref.get("node"), nid, ref.get("role"))
            return n
        what = cvmod.describe_patch(body.get("patch") or {})
        if body.get("refs"):
            what = "、".join(x for x in (what, "连线") if x)
        r = cvmod.mutate(proj, fn, actor,
                         lambda d, n: (f"修改「{n['title']}」" + (f"：{what}" if what else ""), [n["id"]]))
        data = {"node": r["data"]}
        if body.get("run"):
            data["ops"] = crun.enqueue(proj, [nid], [body.get("submit_id")], actor)
        return P(data=data)

    if action == "node_delete":
        ids = [str(x) for x in body.get("node_ids") or []]
        doc = cvmod.load(proj)
        have = cvmod.by_id(doc)
        miss = [i for i in ids if i not in have]
        if miss:
            raise cvmod.CanvasError("没有这些节点：" + "、".join(miss), "not_found")
        risky = [{"id": i, "title": have[i]["title"], "outputs": len(have[i].get("outputs") or [])}
                 for i in ids if have[i].get("outputs")]
        if risky and not body.get("confirm"):
            raise cvmod.CanvasError(
                f"要删的节点里有 {len(risky)} 个带着成片（成片文件和画廊记录不会删，只是画布上不再显示）。"
                f"确认后带 confirm:true（命令行 --yes）再删。", "needs_confirmation", will_delete=risky)
        crun.cancel(proj, ids, actor)
        r = cvmod.mutate(proj, lambda d: cvmod.delete_nodes(d, ids), actor,
                         "删除节点：" + "、".join(have[i]["title"] for i in ids))
        return P(data={"deleted": r["data"]})

    if action == "edge_add":
        def said(d, e):
            nodes = cvmod.by_id(d)
            return (f"连线：{nodes[e['from']]['title']} → {nodes[e['to']]['title']}"
                    f"（{cvmod.ROLES.get(e['role'], e['role'])}）", [e["from"], e["to"]])
        r = cvmod.mutate(proj, lambda d: cvmod.add_edge(d, str(body.get("from") or ""), str(body.get("to") or ""),
                                                      body.get("role") or None, bool(body.get("audio"))),
                         actor, said)
        return P(data={"edge": r["data"]})

    if action == "edge_delete":
        ids = {str(x) for x in body.get("edge_ids") or []}

        def fn(d):
            before = len(d["edges"])
            d["edges"] = [e for e in d["edges"] if e["id"] not in ids
                          and not (e["from"] == body.get("from") and e["to"] == body.get("to"))]
            return before - len(d["edges"])
        r = cvmod.mutate(proj, fn, actor, "删除连线")
        return P(data={"removed": r["data"]})

    if action == "run":
        ids = [str(x) for x in body.get("node_ids") or []]
        if not ids:
            raise cvmod.CanvasError("没指定要跑哪几个节点。")
        doc = cvmod.load(proj)
        # 按依赖排：上游先跑
        order, seen = [], set()

        def visit(i):
            if i in seen:
                return
            seen.add(i)
            for e, src in cvmod.inputs_of(doc, i):
                if src["id"] in ids:
                    visit(src["id"])
            order.append(i)
        for i in ids:
            visit(i)
        sids = [str(x) for x in body.get("submit_ids") or []]
        smap = {ids[k]: sids[k] for k in range(min(len(ids), len(sids)))}
        ops = crun.enqueue(proj, order, [smap.get(i, "") for i in order], actor)
        return P(data={"ops": ops})

    if action == "cancel":
        return P(data=crun.cancel(proj, [str(x) for x in body.get("node_ids") or []] or None, actor))

    if action == "quote":
        doc = cvmod.load(proj)
        rv = cvmod.review(doc)
        items = [dict(id=i, title=cvmod.by_id(doc).get(i, {}).get("title"), **(rv.get(i) or {}))
                 for i in [str(x) for x in body.get("node_ids") or []]]
        total = sum(int(x.get("eta") or 0) for x in items)
        return P(data={"items": items, "total_eta_seconds": total,
                       "note": "本地显卡出片不花钱，花的是时间；预计值按 4090 实测换算，其他显卡会更慢"})

    if action == "pick":
        nid, idx = str(body.get("node_id") or ""), int(body.get("index") or 0)

        def fn(d):
            n = cvmod.by_id(d).get(nid)
            if not n or not n.get("outputs"):
                raise cvmod.CanvasError("这个节点没有可选的版本。", "not_found")
            n["pick"] = max(0, min(idx, len(n["outputs"]) - 1))
            return {"pick": n["pick"], "file": n["outputs"][n["pick"]]["file"]}
        return P(data=cvmod.mutate(proj, fn, actor, "切换选用版本")["data"])

    if action == "lastframe":                 # 视频 → 抽最后一帧建一个图片节点
        nid = str(body.get("node_id") or "")
        doc = cvmod.load(proj)
        n = cvmod.by_id(doc).get(nid)
        pk = cvmod.picked(n) if n else None
        if not pk:
            raise cvmod.CanvasError("这个节点还没有成片。", "not_found")
        fa = cvmod.frame_asset(cfg, proj, UPLOAD_DIR, pk["file"])
        spec = {"type": "image", "title": f"{n['title']} 尾帧", "file": fa,
                "x": n["x"] + n["w"] + 120, "y": n["y"] + n["h"] + 80}
        r = cvmod.mutate(proj, lambda d: cvmod.create_node(d, spec, actor), actor,
                         f"从「{n['title']}」抽尾帧")
        return P(data={"node": r["data"], "warn": fa.get("warn", "")})

    if action == "layout":                    # 排版：和网页「布局」下拉同一套算法
        kind = str(body.get("kind") or "smart")
        ids = [str(x) for x in body.get("node_ids") or []]
        scope = f"{len(ids)} 个节点" if ids else "整张画布"
        r = cvmod.mutate(proj, lambda d: cvmod.layout(d, ids or None, kind), actor,
                         lambda d, x: (f"排版（{cvmod.LAYOUTS.get(kind, kind)}，{scope}）", x["moved"][:40]))
        return P(data=r["data"])

    if action == "import_director":
        plan = dirmod.load_plan(proj)
        r = cvmod.mutate(proj, lambda d: cvmod.import_director(d, plan, actor), actor, "从导演页导入方案")
        return P(data=r["data"])

    if action == "ai_prompt":
        if not llm.status(cfg)["ok"]:
            raise cvmod.CanvasError(llm.status(cfg)["reason"], "env")
        nid = str(body.get("node_id") or "")
        doc = cvmod.load(proj)
        text = _ai_prompt(cfg, proj, doc, nid, str(body.get("idea") or ""))
        if body.get("apply", True):
            cvmod.mutate(proj, lambda d: cvmod.edit_node(d, nid, {"gen": {"prompt": text}}, actor),
                         actor, "AI 写了提示词")
        return P(data={"prompt": text})

    raise cvmod.CanvasError(f"未知操作 {action}")


# ---------- AI 协作：开工简报 + 命令契约 ----------

_BRIEF_CACHE: dict = {"at": 0.0, "caps": None, "url": ""}

AGENT_RULES = [
    "开工先 h3 briefing；画布操作手册在 skills/h3-canvas/SKILL.md（Harness 里是技能 h3-canvas）；不确定命令写法查 h3 schema '<命令>'，别猜参数",
    "一条片子＝一个视频节点 + 连进来的素材；提示词里用 @[素材标题] 引用，编号工作台自动换",
    "文生 / 图生短视频默认极速档（Pika 6 步 + 稀疏，高清 15 秒约 5 分钟），可直接交付；要大运镜电影感正片才关极速",
    "带参考视频的高清片只开稀疏、别开 SageAttention（必崩）",
    "画面文字必崩：不写招牌 / 字幕 / 屏幕文字；物体存在类负向词（不要文字、不要第三个人）有害，改写成正向约束",
    "台词写 <d>[Chinese] 台词</d>，说话人 (Sx) 全片按首次发声顺序编号复用；台词 > 6 字/秒会念不完",
    "全片底噪用同一句英文锚句逐段照抄（建一个文本节点连到每个视频节点最省事）",
    "提交后拿 submit_id 用 h3 op wait 等；超时（退出码 20）就接着 wait，别重新 run",
    "删有产物的节点会先要确认（退出码 10），把清单给用户看再带 --yes",
    "用户开着画布在看：跑之前先 h3 quote，把条数 / 时长 / 预计耗时告诉用户；重排整张图、删一批节点前先说一声；图乱了用 h3 canvas layout",
    "写提示词前读 skills/h3-prompt-writing/SKILL.md；导演式长片读 skills/h3-director/SKILL.md",
]


def _capabilities(cfg: dict) -> dict:
    """能力探测要问 ComfyUI 十几次，缓存 60 秒。"""
    now = time.monotonic()
    if _BRIEF_CACHE["caps"] is not None and now - _BRIEF_CACHE["at"] < 60 \
            and _BRIEF_CACHE["url"] == cfg["comfyui_url"]:
        return _BRIEF_CACHE["caps"]
    m = models_payload(cfg)
    loras = m["models"].get("lora_turbo_flf", []) + m["models"].get("lora_turbo_ref", [])
    caps = {
        "pika_6step": any(wfmod.is_pika(x) for x in loras),
        "turbo": bool(loras),
        "sparse_attention": bool(m["nodes"].get("BlockSparseAttention")),
        "guide_audio": bool(m["nodes"].get("MiniMaxH3AddGuide")),
        "chain_plugin": bool(dirmod.plugin_ready(cfg).get("ok")),
        "embeddings": [e for e in m.get("embeddings") or [] if "minimaxh3" in str(e)][:12],
        "main_models": {k: (v[0] if v else "") for k, v in m["models"].items() if k.startswith("unet")},
    }
    _BRIEF_CACHE.update(at=now, caps=caps, url=cfg["comfyui_url"])
    return caps


def briefing_payload(cfg: dict, job: "Job", run: "dirmod.Run", crun: "cvmod.CanvasRunner",
                     proj: Path, host: str) -> dict:
    comfy = {"url": cfg["comfyui_url"], "ok": False}
    caps = {}
    try:
        client = comfy_api.ComfyClient(cfg["comfyui_url"])
        st = client.get_json("/system_stats", timeout=4)
        dev = (st.get("devices") or [{}])[0]
        comfy.update(ok=True, version=st.get("system", {}).get("comfyui_version", ""),
                     gpu=dev.get("name", ""), vram_free_gb=round((dev.get("vram_free") or 0) / 1e9, 1),
                     vram_total_gb=round((dev.get("vram_total") or 0) / 1e9, 1))
        caps = _capabilities(cfg)
    except Exception as e:  # noqa: BLE001
        comfy["reason"] = str(e)[:200]
    js = job.snapshot()
    rs = run.snapshot()
    q = crun.snapshot()
    with cvmod._LOCK:
        doc = cvmod.load(proj)
    plan = dirmod.load_plan(proj)
    rev = dirmod.review(plan, proj) if plan.get("clips") else {"problems": [], "notes": []}
    st = llm.status(cfg)
    nxt = []
    if not comfy["ok"]:
        nxt.append("ComfyUI 连不上：先让用户启动 ComfyUI，或 POST /api/config {comfyui_url} 改地址；h3 env 看完整自检")
    if js.get("running") or rs.get("running"):
        nxt.append("显卡正被占用（见 busy），新提交会排队等")
    nxt += canvas_next(doc, cvmod.review(doc), q)
    if not doc["nodes"] and plan.get("clips"):
        nxt.append("导演页已有分镜：h3 canvas import-director 可以铺到画布上看")
    return {
        "service": {"url": f"http://{host}" if host else "", "canvas_page": f"http://{host}/#canvas" if host else "",
                    "project": proj.name, "schema": "GET /api/schema 或 h3 schema"},
        "comfyui": comfy,
        "busy": {"generate": {k: js.get(k) for k in ("running", "stage", "step", "max_step", "elapsed")},
                 "director": {"running": rs.get("running"), "phase": rs.get("phase"),
                              "project": rs.get("project")},
                 "canvas_queue": {"current": (q.get("current") or {}).get("title"),
                                  "queued": len(q.get("queue") or []), "waiting": q.get("waiting")}},
        "capabilities": caps,
        "project": {"name": proj.name, "projects": [x["name"] for x in list_projects(cfg)["items"]]},
        "canvas": cvmod.summary(doc),
        "director": {"clips": len(plan.get("clips") or []),
                     "done": sum(1 for c in plan.get("clips") or [] if c.get("status") == "done"),
                     "problems": len(rev.get("problems") or []), "stitched": plan.get("stitched") or ""},
        "llm": {"ok": st.get("ok"), "engine": llm.PROVIDERS.get(st.get("provider"), {}).get("label", st.get("provider")),
                "reason": st.get("reason", "")},
        "defaults": {"video_node": cvmod.DEFAULT_GEN,
                     "limits": {"seconds": [wfmod.MIN_SECONDS, wfmod.MAX_SECONDS],
                                "per_clip": {"images": wfmod.MAX_REF_IMAGES, "videos": wfmod.MAX_REF_VIDEOS,
                                             "audios": wfmod.MAX_REF_AUDIOS}}},
        "rules": AGENT_RULES,
        "next": nxt or ["画布就绪：h3 canvas show 看节点，或 h3 upload / h3 node create 开始"],
    }


def schema_payload() -> dict:
    import h3 as h3cli
    return {"schemaVersion": h3cli.SCHEMA_VERSION, "cli": h3cli.COMMANDS, "exit_codes": h3cli.EXIT_DOC,
            "roles": cvmod.ROLES, "src_roles": cvmod.SRC_ROLES, "node_types": cvmod.TYPE_CN,
            "modes": cvmod.MODE_CN, "video_defaults": cvmod.DEFAULT_GEN,
            "http": {
                "GET /api/briefing": "开工简报（同 h3 briefing）",
                "GET /api/canvas?project=&view=brief|full&since=<rev>": "画布；brief＝每节点要点 + 体检；since 没变时只回 changed:false",
                "GET /api/canvas/op?submit_id=": "一个提交的状态（queued/running/done/failed/canceled/interrupted）",
                "GET /api/canvas/queue": "全局画布队列：queue / current / live（采样进度）/ waiting / busy",
                "POST /api/canvas {action:node_create, node:{type,title,note,text,file,gen,refs:[{node,role}],x,y}, run?, submit_id?}": "建节点",
                "POST /api/canvas {action:node_edit, node_id, patch, refs?, run?}": "改节点 / 追加连线",
                "POST /api/canvas {action:node_delete, node_ids, confirm?}": "删节点；带产物要 confirm",
                "POST /api/canvas {action:edge_add, from, to, role?, audio?}": "连线",
                "POST /api/canvas {action:edge_delete, edge_ids | from+to}": "删连线",
                "POST /api/canvas {action:run, node_ids, submit_ids?}": "排队出片 / 拼片（幂等）",
                "POST /api/canvas {action:cancel, node_ids?}": "取消排队 / 中断",
                "POST /api/canvas {action:quote, node_ids}": "预计耗时 + 体检",
                "POST /api/canvas {action:pick, node_id, index}": "选用第几版",
                "POST /api/canvas {action:lastframe, node_id}": "抽尾帧成图片节点",
                "POST /api/canvas {action:import_director}": "导演方案铺到画布",
                "POST /api/canvas {action:layout, kind:smart|grid|row|col, node_ids?}": "排版（同网页「布局」）；不给 node_ids 排整张图",
                "POST /api/canvas {action:ai_prompt, node_id, idea?}": "内置引擎写提示词",
                "POST /api/canvas {action:patch, upsert_nodes, delete_nodes, upsert_edges, delete_edges}": "网页增量保存（AI 一般不用）",
                "POST /api/upload?filename=&kind=image|video|audio": "上传文件（请求体＝文件字节），返回 {name, preview, local}",
            },
            "errors": "HTTP 错误体 {error, code, ...}；code ∈ bad_input/not_found/blocked/needs_confirmation/busy/pending/env/failed"}


# ---------- HTTP ----------

# 浏览器提前掐断连接（关标签页、刷新、拖视频进度条、切走不看了）会把这几个错
# 抛进 handler。这是正常现象不是故障，但 socketserver 会整条 traceback 打出来
# 刷屏，看着像服务坏了。统一在下面收掉。
CONN_ERRORS = (ConnectionResetError, BrokenPipeError, ConnectionAbortedError)


def make_handler(state: dict, job: Job, dl: "dlmod.Download", run: "dirmod.Run",
                 crun: "cvmod.CanvasRunner"):
    # 启动时定死，之后网页里改配置也动不了这两项——它们是安全边界。
    _cfg0 = state["cfg"]
    lan_open = str(_cfg0.get("bind") or "127.0.0.1") not in LOOPBACK
    allow_from = [str(x) for x in (_cfg0.get("allow_from") or [])]
    # 公网入口（public_hosts）：前面有反向代理 + 带认证的网关时，请求经隧道转到本机，来源是 127.0.0.1，
    # allow_from 天然放行，真正的门在网关；这里只让 Host/Origin 校验认这些域名
    public_hosts = {str(x).lower() for x in (_cfg0.get("public_hosts") or [])}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "MiniMaxH3WebUI"

        def log_message(self, fmt, *args):
            pass  # 日志太吵，任务日志已经单独有了

        def handle_one_request(self):
            # 对端断连时 readline 会抛，父类不接 → socketserver 打整条 traceback
            try:
                super().handle_one_request()
            except CONN_ERRORS:
                self.close_connection = True

        # -- 工具 --

        def _allowed(self) -> bool:
            """按来源 IP 放行。回环永远可以；开给局域网后 allow_from 非空就只认名单。"""
            ip = self.client_address[0]
            if ip in ("127.0.0.1", "::1") or ip.startswith("::ffff:127."):
                return True
            if not allow_from:
                return True
            return ip in allow_from or ip.replace("::ffff:", "") in allow_from

        def _ok_host(self, h: str) -> bool:
            if h in LOOPBACK or h in public_hosts:
                return True
            return lan_open and _private_ip(h)

        def _guard(self) -> bool:
            """这个服务没有登录态，而浏览器里任何一个网页都能往它发请求——跨源读不到
            响应，但删成果、下任务这种副作用照样发生。所以带 Origin 的（＝网页发来的）
            只认可信来源，Host 也要过一遍以挡 DNS rebinding。CLI/脚本不带 Origin，放行。
            这道拦的是「你自己的浏览器被别的网页利用」——IP 白名单挡不住那种。"""
            o = self.headers.get("Origin")
            if o:
                try:
                    h = (urlparse(o).hostname or "").lower()
                except Exception:
                    return False
                if not self._ok_host(h):
                    return False
            host = (self.headers.get("Host") or "").lower()
            if host:
                host = host.rsplit(":", 1)[0].strip("[]")
                if host and not self._ok_host(host):
                    return False
            return True

        def _send(self, code, body: bytes, ctype="application/json; charset=utf-8",
                  extra: dict | None = None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj, ensure_ascii=False).encode())

        def _err(self, msg, code=400):
            self._json({"error": str(msg)}, code)

        def _cverr(self, e: "cvmod.CanvasError"):
            """画布错误带分类码：h3 命令行按它映射退出码，网页按它决定要不要弹确认。"""
            self._json({"error": str(e), "code": e.code, **e.extra},
                       CANVAS_HTTP.get(e.code, 400))

        def _body(self) -> bytes:
            n = int(self.headers.get("Content-Length") or 0)
            buf = b""
            while len(buf) < n:
                chunk = self.rfile.read(min(1 << 20, n - len(buf)))
                if not chunk:
                    break
                buf += chunk
            return buf

        def _body_json(self) -> dict:
            raw = self._body()
            return json.loads(raw.decode("utf-8")) if raw.strip() else {}

        def _file(self, path: Path, root: Path):
            path = path.resolve()
            if not str(path).startswith(str(root.resolve())) or not path.is_file():
                return self._err("文件不存在", 404)
            ctype = CTYPES.get(path.suffix.lower()) or \
                mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            size = path.stat().st_size
            rng = self.headers.get("Range", "")
            m = re.match(r"bytes=(\d*)-(\d*)", rng or "")
            if m and (m.group(1) or m.group(2)):  # 视频拖动进度条要靠这段
                start = int(m.group(1)) if m.group(1) else 0
                end = int(m.group(2)) if m.group(2) else size - 1
                end = min(end, size - 1)
                if start > end:
                    return self._send(416, b"", ctype)
                self.send_response(206)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(end - start + 1))
                self.end_headers()
                return self._pump(path, start, end - start + 1)
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(size))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return self._pump(path, 0, size)

        def _pump(self, path: Path, start: int, count: int):
            """分块发文件：一部成片几百 MB，一次性读进内存再写既费内存，
            也让「用户中途切走」正好撞在那一次大 write 上（断管报错的由来）。"""
            if self.command == "HEAD":
                return
            with open(path, "rb") as f:
                f.seek(start)
                left = count
                while left > 0:
                    buf = f.read(min(1 << 20, left))
                    if not buf:
                        break
                    self.wfile.write(buf)
                    left -= len(buf)

        # -- GET --

        def do_GET(self):
            if not self._allowed():
                return self._err("来源不在 allow_from 名单里", 403)
            if not self._guard():
                return self._err("跨源请求被拒绝", 403)
            u = urlparse(self.path)
            path, q = unquote(u.path), parse_qs(u.query)
            try:
                if path == "/" or path == "/index.html":
                    return self._file(WEB / "index.html", WEB)
                if path.startswith("/web/"):
                    return self._file(WEB / path[5:], WEB)
                if path.startswith("/outputs/"):
                    return self._file(OUTPUT_DIR / path[9:], OUTPUT_DIR)
                if path.startswith("/uploads/"):
                    return self._file(UPLOAD_DIR / path[9:], UPLOAD_DIR)

                if path == "/api/config":
                    return self._json(public_config(state["cfg"]))
                if path == "/api/meta":
                    return self._json(meta_payload())
                if path == "/api/env":
                    client = comfy_api.ComfyClient(state["cfg"]["comfyui_url"])
                    return self._json(deps.check(client))
                if path == "/api/models":
                    return self._json(models_payload(state["cfg"]))
                if path == "/api/job":
                    return self._json(job.snapshot())
                if path == "/api/download":
                    return self._json(dl.snapshot())
                if path == "/api/director":
                    return self._json(director_payload(
                        state["cfg"], run, req_project(state["cfg"], query=q)))
                if path == "/api/director/run":     # 轮询进度，别每次都算全量
                    return self._json(run.snapshot())
                if path == "/api/director/gates":   # 体检门的累计统计：哪条最常响
                    return self._json(dirmod.gate_stats(OUTPUT_DIR))
                if path == "/api/canvas":
                    since = (q.get("since") or ["-1"])[0]
                    return self._json(canvas_payload(
                        state["cfg"], crun, req_project(state["cfg"], query=q),
                        view=(q.get("view") or ["full"])[0],
                        since=int(since) if since.lstrip("-").isdigit() else -1))
                if path == "/api/canvas/queue":     # 全局画布队列（所有项目），探忙 / 显示进度用，不读画布文件
                    return self._json(crun.snapshot())
                if path == "/api/canvas/op":
                    sid = (q.get("submit_id") or [""])[0]
                    op = crun.op(sid)
                    if not op:
                        raise cvmod.CanvasError(f"没有这个提交：{sid}", "not_found")
                    return self._json(op)
                if path == "/api/briefing":
                    return self._json(briefing_payload(
                        state["cfg"], job, run, crun, req_project(state["cfg"], query=q),
                        self.headers.get("Host") or ""))
                if path == "/api/schema":
                    return self._json(schema_payload())
                if path == "/api/gallery":
                    cfg = state["cfg"]
                    projs = list_projects(cfg)
                    proj = req_project(cfg, query=q)
                    return self._json({"items": gallery_items(cfg, proj),
                                       "projects": projs["items"],
                                       "project": proj.name})
                return self._err("没有这个接口", 404)
            except cvmod.CanvasError as e:
                return self._cverr(e)
            except comfy_api.ComfyError as e:
                return self._err(e, 502)
            except CONN_ERRORS:   # 对端已经走了，错误响应也没人收，硬写就是二次报错
                self.close_connection = True
                return
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                return self._err(e, 500)

        # -- POST --

        def do_POST(self):
            if not self._allowed():
                return self._err("来源不在 allow_from 名单里", 403)
            if not self._guard():
                return self._err("跨源请求被拒绝", 403)
            u = urlparse(self.path)
            path, q = unquote(u.path), parse_qs(u.query)
            try:
                if path == "/api/config":
                    body = self._body_json()
                    cfg = state["cfg"]
                    url = str(body.get("comfyui_url") or "").strip().rstrip("/")
                    if url:
                        if not url.startswith(("http://", "https://")):
                            url = "http://" + url
                        cfg["comfyui_url"] = url
                    if isinstance(body.get("last_params"), dict):
                        cfg["last_params"] = body["last_params"]
                    save_config(cfg, "comfyui_url", "last_params")
                    return self._json(public_config(cfg))

                if path == "/api/workflow":
                    body = self._body_json()
                    return self._json(workflow_payload(state["cfg"], body))

                if path == "/api/upload":
                    fn = (q.get("filename") or ["file"])[0]
                    kind = (q.get("kind") or ["image"])[0]
                    blob = self._body()
                    if not blob:
                        return self._err("上传内容为空")
                    return self._json(prep_and_upload(state["cfg"], fn, blob, kind))

                if path == "/api/generate":
                    body = self._body_json()
                    cfg = state["cfg"]
                    if run.running:
                        return self._err("「导演」页正在跑批量任务，"
                                         "两边共用同一台显卡，先去那边停掉。")
                    cfg["last_params"] = {k: v for k, v in body.items()
                                          if k not in ("ref_images", "ref_videos",
                                                       "ref_audios", "first_frame",
                                                       "last_frame", "guide_audio")}
                    save_config(cfg, "last_params")
                    job.start(cfg, body)
                    return self._json({"ok": True})

                if path == "/api/upscale":
                    # 超分也吃这张卡。job.start 只认得 job 自己在不在跑，
                    # 不拦一道的话，导演批量出片时点超分会两个任务抢显存。
                    if run.running:
                        return self._err("「导演」页正在跑批量任务，"
                                         "超分同样要用这张显卡，先去那边停掉。")
                    job.start(state["cfg"], self._body_json(), kind="upscale")
                    return self._json({"ok": True})

                if path == "/api/download":
                    b = self._body_json()
                    slot = deps.SLOT_BY_KEY.get(str(b.get("slot") or ""))
                    if not slot:
                        return self._err("不认识这个模型槽位")
                    rel = str(b.get("file") or "")     # 形如 vae/xxx.safetensors
                    cand = next((c for c in slot["candidates"] if c["file"] == rel), None)
                    if not cand:
                        return self._err("这个档位不在清单里")
                    client = comfy_api.ComfyClient(state["cfg"]["comfyui_url"])
                    dirs = dlmod.model_dirs(client)
                    if not dirs.get(slot["folder"]):
                        # models/recavsr 这类目录是插件注册的：插件没装，ComfyUI 根本不报这个类别
                        return self._err(f"ComfyUI 还没有 models/{slot['folder']} 这个模型目录——"
                                         f"它由插件注册，先在「节点与插件」里装好对应插件、重启 ComfyUI 再下载。")
                    target = dlmod.pick_writable(dirs.get(slot["folder"], []))
                    # 候选档可以来自别的仓库（如 Kijai 的实验仓库），没写才回落到槽位的
                    repo = cand.get("repo") or slot.get("repo", deps.HF_REPO)
                    after = None
                    if cand.get("convert"):
                        # 上游格式 ComfyUI 认不出（重绘超分的 LoRA）：下完就地转换、删原始文件
                        conv, out_name = regen.CONVERTERS[cand["convert"]]

                        def after(path, conv=conv, out_name=out_name, target=target):
                            out = os.path.join(target, out_name)
                            conv(path, out, log=lambda m: print(f"[regen] {m}", flush=True))
                            os.remove(path)
                            return out
                    dl.start(dlmod.hf_url(repo, rel), target, rel.split("/")[-1], after=after)
                    return self._json({"ok": True, "dest": target})

                if path == "/api/download/cancel":
                    dl.request_stop()
                    return self._json({"ok": True})

                if path == "/api/cancel":
                    job.request_stop()
                    return self._json({"ok": True})

                if path == "/api/delete":
                    cfg = state["cfg"]
                    b = self._body_json()          # 请求体只能读一次，先取下来
                    name = str(b.get("file") or "")
                    proj = req_project(cfg, b)
                    target = (proj / name).resolve()
                    if not str(target).startswith(str(proj.resolve())):
                        return self._err("路径不合法")
                    target.unlink(missing_ok=True)
                    save_index_at(proj, [x for x in load_index_at(proj)
                                         if x.get("file") != name])
                    return self._json({"ok": True})

                if path == "/api/free":         # 让 ComfyUI 卸模型、放缓存，把卡腾出来
                    if run.running or job.snapshot().get("running"):
                        return self._err("有任务在跑，腾显存会把它打断——先停下再来。")
                    client = comfy_api.ComfyClient(state["cfg"]["comfyui_url"])
                    before = _vram(client)
                    client.post_json("/free", {"unload_models": True,
                                               "free_memory": True}, timeout=120)
                    time.sleep(3)               # 卸载和 GC 不是同步完成的
                    return self._json({"before": before, "after": _vram(client)})

                if path == "/api/export":       # 把出片结果整批复制到本机某个文件夹
                    return self._json(handle_export(state["cfg"], self._body_json()))

                if path == "/api/project":
                    return self._json(handle_project(
                        state["cfg"], self._body_json(),
                        busy_project=(run.project if run.running else "")))

                if path == "/api/director":
                    return self._json(handle_director(
                        state["cfg"], self._body_json(), run, job))

                if path == "/api/canvas":
                    return self._json(handle_canvas(state["cfg"], self._body_json(), crun))

                return self._err("没有这个接口", 404)
            except cvmod.CanvasError as e:
                return self._cverr(e)
            except comfy_api.ComfyError as e:
                return self._err(e, 502)
            except CONN_ERRORS:   # 对端已经走了，错误响应也没人收，硬写就是二次报错
                self.close_connection = True
                return
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                return self._err(e, 500)

    return Handler


def strip_audio(path: Path) -> bool:
    """原地去掉 mp4 的音轨（只转封装、不重编码画面）。没有 ffmpeg 或失败返回 False，原片不动。"""
    ff = shutil.which("ffmpeg")
    if not ff:
        return False
    tmp = path.with_name(path.stem + ".noaudio" + path.suffix)
    r = subprocess.run([ff, "-v", "error", "-y", "-i", str(path), "-map", "0:v", "-c", "copy",
                        # 成片元数据里嵌着整张工作流（TAG:prompt），自定义标签要这个开关才保得住
                        "-map_metadata", "0", "-movflags", "use_metadata_tags", str(tmp)],
                       capture_output=True)
    if r.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0:
        tmp.unlink(missing_ok=True)
        return False
    os.replace(tmp, path)
    return True


# ---------- 接口数据 ----------


def meta_payload() -> dict:
    """界面要用的静态规格：玩法、尺寸表、节点说明、参数上下限。"""
    return {
        "modes": wfmod.MODES, "sizes": wfmod.SIZES, "aspects": wfmod.ASPECTS,
        "fps": wfmod.FPS, "groups": wfmod.GROUPS,
        "limits": {"min_seconds": wfmod.MIN_SECONDS, "max_seconds": wfmod.MAX_SECONDS,
                   "default_seconds": wfmod.DEFAULT_SECONDS,
                   "default_steps": wfmod.DEFAULT_STEPS,
                   "turbo_steps": wfmod.TURBO_STEPS,
                   "turbo_strength": wfmod.TURBO_STRENGTH,
                   "max_ref_images": wfmod.MAX_REF_IMAGES,
                   "max_ref_videos": wfmod.MAX_REF_VIDEOS,
                   "max_ref_audios": wfmod.MAX_REF_AUDIOS},
        "node_info": wfmod.NODE_INFO,
        # 效果预设：前端按它渲染「360° 环绕」这类一键套用的卡片（参数在后端展开）
        "presets": {k: {"label": v["label"], "desc": v["desc"], "lora": v["lora"],
                        "unet": v["unet"], "base": v["base"], "tiers": v["tiers"],
                        "default_tier": v["default_tier"]}
                    for k, v in wfmod.PRESETS.items()},
        # 当前 ComfyUI 版本下跑不了的加速 LoRA：前端拿去在档位下拉旁边直接标出来
        "incompatible_loras": deps.incompatible_loras_now(),
        "slots": [{"key": s["key"], "title": s["title"], "folder": s["folder"],
                   "why": s["why"], "required_for": s["required_for"],
                   "repo": s.get("repo", deps.HF_REPO),
                   "candidates": [dict(c, url=deps.direct_url(
                       c["file"], c.get("repo") or s.get("repo", deps.HF_REPO)))
                       for c in s["candidates"]]}
                  for s in deps.MODEL_SLOTS],
        "upscale": {"resolutions": upmod.RESOLUTIONS,
                    "default": upmod.DEFAULT_RESOLUTION,
                    "colors": upmod.COLOR_METHODS,
                    "default_color": upmod.DEFAULT_COLOR,
                    "regen": {"tiers": regen.TIERS, "default_tier": regen.DEFAULT_TIER,
                              "resolutions": regen.RESOLUTIONS,
                              "default": regen.DEFAULT_RESOLUTION,
                              "node": regen.UPSCALER_NODE},
                    "recavsr": {"resolutions": rcv.RESOLUTIONS, "default": rcv.DEFAULT_RESOLUTION,
                                "node": rcv.NODE, "min_comfy": rcv.MIN_COMFY}},
        "hf_repo": deps.HF_REPO, "hf_url": deps.HF_URL, "kj_repo": deps.KJ_REPO,
        "mc_repo": deps.MC_REPO,
    }


def models_payload(cfg: dict) -> dict:
    """ComfyUI 上真实存在的 H3 模型，按槽位分组，供下拉框使用。"""
    client = comfy_api.ComfyClient(cfg["comfyui_url"])
    cache: dict[str, list[str]] = {}
    out = {}
    for s in deps.MODEL_SLOTS:
        if s["folder"] not in cache:
            cache[s["folder"]] = client.list_models(s["folder"])
        files = [n for n in cache[s["folder"]] if s["match"](n)]
        order = [c["file"].split("/")[-1] for c in s["candidates"]]
        files.sort(key=lambda n: (order.index(n.split("/")[-1])
                                  if n.split("/")[-1] in order else 99, n))
        out[s["key"]] = files
    # 可选节点装没装：前端靠它决定加速开关能不能勾。单节点查询很轻，不拉 2MB 全量表
    nodes = {}
    for ct in deps.NODE_OPT:
        try:
            nodes[ct] = bool(client.get_json(f"/object_info/{ct}", timeout=10))
        except Exception:  # noqa: BLE001  查不到就当没装，开关灰掉而已
            nodes[ct] = False
    try:
        embeddings = list(client.get_json("/embeddings", timeout=10) or [])
    except Exception:  # noqa: BLE001  旧版没这个接口，特效下拉灰掉而已
        embeddings = []
    return {"models": out, "nodes": nodes, "embeddings": embeddings}


def workflow_payload(cfg: dict, body: dict) -> dict:
    """按当前参数生成工作流 + 逐节点讲解 + 缺失标记（工作流查看页用）。"""
    p = wfmod.normalize(body)
    models = body.get("models") or {}
    warn, notes = "", []
    try:
        client = comfy_api.ComfyClient(cfg["comfyui_url"])
        client.get_json("/system_stats", timeout=10)   # 先确认活着，否则下面全是误导性报错
        found = {s["key"]: [n for n in client.list_models(s["folder"]) if s["match"](n)]
                 for s in deps.MODEL_SLOTS}
        models = deps.pick_models(found, p["mode"], models, turbo=p["turbo"],
                                  effect=p["effect_lora"])
        notes = deps.pop_fallbacks(models)
        installed = set(client.object_info().keys())
    except Exception as e:  # noqa: BLE001  没连上也要能看图，用占位名
        warn = str(e)
        installed = set()
        models = {"unet": models.get("unet") or "<未选择主模型>",
                  "clip": models.get("clip") or "<未选择文本编码器>",
                  "vae_video": models.get("vae_video") or "<未选择画面 VAE>",
                  "vae_audio": models.get("vae_audio") or "<未选择声音 VAE>",
                  "lora": models.get("lora") or "<未选择加速 LoRA>"}

    wf = wfmod.build(p, models, prefix="MiniMaxH3/预览")
    nodes = wfmod.explain(wf)
    for n in nodes:
        n["installed"] = (n["class_type"] in installed) if installed else None
    return {"workflow": wf, "nodes": nodes, "params": p, "models": models,
            "warn": warn or "\n".join(notes), "groups": wfmod.GROUPS,
            "classes": wfmod.used_classes(wf)}


# ---------- 启动 ----------


def serve(port: int | None = None, open_browser: bool = True) -> None:
    cfg = load_config()
    port = int(port or cfg.get("port") or 8899)
    cfg["port"] = port
    save_config(cfg, "port")
    OUTPUT_DIR.mkdir(exist_ok=True)
    UPLOAD_DIR.mkdir(exist_ok=True)
    migrate_flat_outputs()
    cfg["project"] = safe_project(cfg.get("project"))
    (OUTPUT_DIR / cfg["project"]).mkdir(parents=True, exist_ok=True)
    save_config(cfg, "project")

    state = {"cfg": cfg}
    job = Job()
    dl = dlmod.Download()
    run = dirmod.Run()
    crun = cvmod.CanvasRunner(job, run, state, OUTPUT_DIR, UPLOAD_DIR)
    handler = make_handler(state, job, dl, run, crun)
    bind = str(cfg.get("bind") or "127.0.0.1")
    httpd = None
    for p in range(port, port + 20):        # 端口被别的程序占了就顺延，别让人一头雾水
        try:
            httpd = ThreadingHTTPServer((bind, p), handler)
        except OSError:
            continue
        if p != port:
            print(f"端口 {port} 被占用，改用 {p}")
            port = p
            cfg["port"] = p
            save_config(cfg, "port")
        break
    if httpd is None:
        print(f"{port}–{port + 19} 都被占用了，用 --port 指定一个空闲端口。")
        return
    note_instance(port)
    url = f"http://127.0.0.1:{port}"          # 本机自己开，永远走回环
    print("=" * 58)
    print("  MiniMax H3 · ComfyUI 工作台")
    print(f"  网页地址：{url}")
    print(f"  当前 ComfyUI：{cfg['comfyui_url']}（可在网页右上角改）")
    if bind not in LOOPBACK:
        who = "仅限 " + "、".join(str(x) for x in (cfg.get("allow_from") or [])) \
            if cfg.get("allow_from") else "无白名单，本网段谁都能进"
        print(f"  监听 {bind}:{port}｜局域网用本机 IP 访问（{who}）")
    print("  按 Ctrl+C 退出")
    print("=" * 58, flush=True)
    if open_browser:
        threading.Timer(0.6, lambda: __import__("webbrowser").open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已退出。")
    finally:
        httpd.server_close()
        try:                       # 只删自己留下的那条，别动别的实例的
            if json.loads(RUNNING_PATH.read_text("utf-8")).get("pid") == os.getpid():
                RUNNING_PATH.unlink(missing_ok=True)
        except (ValueError, OSError, AttributeError):
            pass
