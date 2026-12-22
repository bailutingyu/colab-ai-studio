#!/usr/bin/env node
/**
 * MiniMax H3 Tela 轻量网关与内置控制台（纯 Node.js >= 20，零第三方依赖）。
 *
 * 既可独立部署在带 NVIDIA 显卡的 Linux/WSL/Windows 机器上（如 systemd 服务），
 * 也内置在 DeepSeek Harness 插件 dsh-tela-h3 中用于本机自动拉起。
 *
 * 核心能力：
 *   - 自动探测本地 tela 二进制与模型目录（~/.tela/models -> ~/ComfyUI/models）
 *   - 一键从官方 GitHub Releases 下载安装 tela 二进制（Linux / Windows）
 *   - 一键断点续传下载 HuggingFace 权重（支持自定义镜像 HF_ENDPOINT）
 *   - 统一异步渲染接口：文生图 / 文生视频 / 图生视频 / Ref2VA 锁人物 / 多窗口长片
 *   - 可选热常驻 tela serve 加速连拍，支持 POST /api/free 一键释放显存
 *   - 跨机器媒体上传、画廊索引、Range 流式播放与内置暗/亮双色网页控制台
 */

import http from 'node:http'
import { spawn, execFile } from 'node:child_process'
import { randomBytes } from 'node:crypto'
import {
  createReadStream, createWriteStream, existsSync, mkdirSync,
  readFileSync, readdirSync, statSync, symlinkSync, unlinkSync, writeFileSync,
} from 'node:fs'
import { chmod, mkdir, rename, rm, stat } from 'node:fs/promises'
import { homedir, platform, arch } from 'node:os'
import { basename, dirname, extname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const __dirname = dirname(fileURLToPath(import.meta.url))
const DATA_DIR = resolve(process.env.TELA_WEBUI_HOME || __dirname)
const CONFIG_PATH = join(DATA_DIR, 'config.json')
const RUNNING_PATH = join(DATA_DIR, '.running.json')
const OUTPUTS_DIR = join(DATA_DIR, 'outputs')
const UPLOADS_DIR = join(DATA_DIR, 'uploads')
const GALLERY_INDEX = join(OUTPUTS_DIR, 'index.json')
const VERSION_PATH = join(__dirname, 'version.json')

mkdirSync(OUTPUTS_DIR, { recursive: true })
mkdirSync(UPLOADS_DIR, { recursive: true })

// ── 工具与配置 ──────────────────────────────────────────────────────────────

function readJsonSafe(p, fallback) {
  try {
    return JSON.parse(readFileSync(p, 'utf8'))
  } catch {
    return fallback
  }
}

const MANIFEST = readJsonSafe(VERSION_PATH, {
  tela_version: 'v0.4.21',
  repo: 'sfumato-ai/tela',
  assets: {},
  models: [],
})

function loadConfig() {
  const saved = readJsonSafe(CONFIG_PATH, {})
  return {
    port: Number(process.env.TELA_WEBUI_PORT || saved.port || 8920),
    bind: String(process.env.TELA_WEBUI_BIND || saved.bind || '127.0.0.1'),
    allow_from: Array.isArray(saved.allow_from) ? saved.allow_from : [],
    models_dir: String(saved.models_dir || ''),
    tela_bin: String(saved.tela_bin || ''),
    comfyui_url: String(saved.comfyui_url || ''),
    hf_endpoint: String(saved.hf_endpoint || process.env.HF_ENDPOINT || ''),
  }
}

let CONFIG = loadConfig()

function saveConfig(patch) {
  const allowed = ['models_dir', 'tela_bin', 'comfyui_url', 'hf_endpoint']
  const cur = readJsonSafe(CONFIG_PATH, {})
  for (const k of allowed) {
    if (patch[k] !== undefined) cur[k] = String(patch[k] || '').trim()
  }
  if (cur.port === undefined) cur.port = CONFIG.port
  if (cur.bind === undefined) cur.bind = CONFIG.bind
  writeFileSync(CONFIG_PATH, JSON.stringify(cur, null, 2) + '\n', 'utf8')
  CONFIG = { ...CONFIG, ...Object.fromEntries(allowed.filter(k => patch[k] !== undefined).map(k => [k, cur[k]])) }
  return CONFIG
}

function expandHome(p) {
  if (!p) return ''
  if (p === '~') return homedir()
  if (p.startsWith('~/') || p.startsWith('~\\')) return join(homedir(), p.slice(2))
  return p
}

function isWindows() {
  return platform() === 'win32'
}

function findTelaBin() {
  const exe = isWindows() ? 'tela.exe' : 'tela'
  const candidates = [
    CONFIG.tela_bin ? expandHome(CONFIG.tela_bin) : '',
    join(__dirname, 'runtime', 'bin', exe),
    join(DATA_DIR, 'runtime', 'bin', exe),
    join(homedir(), '.tela', 'runtime', 'bin', exe),
    join(homedir(), '.local', 'bin', exe),
  ].filter(Boolean)
  for (const c of candidates) {
    if (existsSync(c)) return c
  }
  return ''
}

function resolveModelsDir() {
  const explicit = CONFIG.models_dir ? expandHome(CONFIG.models_dir)
    : (process.env.TELA_MODELS ? expandHome(process.env.TELA_MODELS) : '')
  if (explicit) return explicit
  const telaDef = join(homedir(), '.tela', 'models')
  if (existsSync(telaDef)) return telaDef
  const comfyDef = join(homedir(), 'ComfyUI', 'models')
  if (existsSync(comfyDef)) return comfyDef
  return telaDef
}

function ensureModelsDir() {
  const dir = resolveModelsDir()
  const telaDef = join(homedir(), '.tela', 'models')
  const comfyDef = join(homedir(), 'ComfyUI', 'models')
  // 若还没建 ~/.tela/models 且机器上已有 ~/ComfyUI/models，自动建软链共用
  if (dir === comfyDef && !existsSync(telaDef)) {
    try {
      mkdirSync(dirname(telaDef), { recursive: true })
      symlinkSync(comfyDef, telaDef, isWindows() ? 'junction' : 'dir')
    } catch { /* ignore */ }
  }
  for (const sub of ['diffusion_models', 'text_encoders', 'vae', 'loras']) {
    mkdirSync(join(dir, sub), { recursive: true })
  }
  return dir
}

function execText(bin, args, { env = process.env, timeout = 20_000 } = {}) {
  return new Promise((resolveP, rejectP) => {
    execFile(bin, args, { env, timeout, maxBuffer: 4 * 1024 * 1024 }, (err, stdout, stderr) => {
      if (err) {
        err.stdout = stdout
        err.stderr = stderr
        return rejectP(err)
      }
      resolveP({ stdout: String(stdout || ''), stderr: String(stderr || '') })
    })
  })
}

function telaEnv(binPath) {
  const env = { ...process.env }
  env.TELA_MODELS = resolveModelsDir()
  const binDir = dirname(binPath)
  const libDir = resolve(binDir, '..', 'lib')
  const sep = isWindows() ? ';' : ':'
  env.PATH = `${binDir}${sep}${env.PATH || ''}`
  if (!isWindows() && existsSync(libDir)) {
    env.LD_LIBRARY_PATH = env.LD_LIBRARY_PATH ? `${libDir}:${env.LD_LIBRARY_PATH}` : libDir
  }
  return env
}

// ── Doctor 与模型清单 ───────────────────────────────────────────────────────

let doctorCache = { ts: 0, data: null }

function scanInstalledModels(modelsDir) {
  const byFolder = {}
  for (const f of ['diffusion_models', 'text_encoders', 'vae', 'loras']) {
    const p = join(modelsDir, f)
    try {
      byFolder[f] = readdirSync(p).filter(n => !n.startsWith('.') && !n.endsWith('.part'))
    } catch {
      byFolder[f] = []
    }
  }
  const catalog = (MANIFEST.models || []).map(m => {
    const files = byFolder[m.folder] || []
    const installed = files.includes(m.filename)
    return { ...m, installed }
  })
  return { byFolder, catalog }
}

async function getDoctor(force = false) {
  const now = Date.now()
  if (!force && doctorCache.data && now - doctorCache.ts < 8000) return doctorCache.data

  const bin = findTelaBin()
  const modelsDir = resolveModelsDir()
  const { byFolder, catalog } = scanInstalledModels(modelsDir)

  const info = {
    platform: platform(),
    arch: arch(),
    supported_os: (platform() === 'linux' || platform() === 'win32') && arch() === 'x64',
    tela_installed: Boolean(bin),
    tela_bin: bin || null,
    tela_version: null,
    manifest_version: MANIFEST.tela_version,
    models_dir: modelsDir,
    doctor: null,
    doctor_ok: false,
    gpu: null,
    models: catalog,
    installed_files: byFolder,
    error: null,
  }

  if (bin) {
    try {
      const v = await execText(bin, ['--version'], { env: telaEnv(bin), timeout: 10_000 })
      info.tela_version = (v.stdout || v.stderr).trim()
    } catch (e) {
      info.error = `读取 tela 版本失败：${e.message}`
    }
    try {
      const d = await execText(bin, ['doctor', '--json', '--models', modelsDir], { env: telaEnv(bin), timeout: 25_000 })
      const parsed = JSON.parse(d.stdout)
      info.doctor = parsed
      info.doctor_ok = Boolean(parsed.ok)
      info.gpu = parsed.gpu || null
    } catch (e) {
      // tela doctor 在缺模型时退出码为 1，但 stdout 依然输出完整 JSON
      const raw = String(e.stdout || '').trim()
      if (raw.startsWith('{')) {
        try {
          const parsed = JSON.parse(raw)
          info.doctor = parsed
          info.doctor_ok = Boolean(parsed.ok)
          info.gpu = parsed.gpu || null
        } catch {
          info.error = `解析 tela doctor 输出失败：${e.message}`
        }
      } else {
        info.error = `运行 tela doctor 失败：${(e.stderr || e.message || '').trim().slice(0, 400)}`
      }
    }
  } else if (!info.supported_os) {
    info.error = `当前系统为 ${platform()}/${arch()}（Tela 仅支持带 RTX 30/40/50 显卡的 Linux/Windows x64）。请在显卡机器上部署后远程连接。`
  }

  doctorCache = { ts: now, data: info }
  return info
}

// ── 异步安装（Tela 二进制 & 模型权重）───────────────────────────────────────

const installState = {
  running: false,
  kind: '',        // 'binary' | 'model'
  target: '',
  title: '',
  done_bytes: 0,
  total_bytes: 0,
  speed_mbps: 0,
  stage: '',
  error: '',
  finished_at: 0,
}

async function streamDownload(url, destPath, { resume = true } = {}) {
  const partPath = `${destPath}.part`
  let existing = 0
  if (resume && existsSync(partPath)) {
    try { existing = statSync(partPath).size } catch { existing = 0 }
  }
  const headers = { 'User-Agent': 'dsh-tela-h3/0.1' }
  if (existing > 0) headers.Range = `bytes=${existing}-`

  const res = await fetch(url, { headers, redirect: 'follow' })
  if (res.status === 416 && existing > 0) {
    await rename(partPath, destPath)
    return
  }
  if (!res.ok && res.status !== 206) {
    throw new Error(`下载失败 HTTP ${res.status} (${url})`)
  }
  const append = res.status === 206 && existing > 0
  const cl = Number(res.headers.get('content-length') || 0)
  installState.total_bytes = append ? existing + cl : cl
  installState.done_bytes = append ? existing : 0

  mkdirSync(dirname(destPath), { recursive: true })
  const ws = createWriteStream(partPath, { flags: append ? 'a' : 'w' })
  const reader = res.body.getReader()
  const t0 = Date.now()
  let sessionBytes = 0

  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) break
      if (!ws.write(value)) {
        await new Promise(r => ws.once('drain', r))
      }
      sessionBytes += value.byteLength
      installState.done_bytes += value.byteLength
      const dt = Math.max(0.1, (Date.now() - t0) / 1000)
      installState.speed_mbps = Math.round((sessionBytes / 1048576 / dt) * 10) / 10
    }
    await new Promise((r, rej) => ws.end(err => (err ? rej(err) : r())))
  } catch (e) {
    ws.destroy()
    throw e
  }
  await rename(partPath, destPath)
}

function startInstallBinary(customUrl) {
  if (installState.running) throw new Error(`已有安装/下载任务正在进行：${installState.title}`)
  const key = `${platform()}-${arch()}`
  const asset = (MANIFEST.assets || {})[key]
  if (!asset && !customUrl) {
    throw new Error(`当前平台 ${key} 无官方 Tela 预编译包（仅支持 linux-x64 / win32-x64）`)
  }
  const url = customUrl || asset.url
  const filename = asset?.filename || basename(new URL(url).pathname)
  const runtimeDir = join(homedir(), '.tela', 'runtime')
  const archivePath = join(homedir(), '.tela', filename)

  Object.assign(installState, {
    running: true, kind: 'binary', target: MANIFEST.tela_version,
    title: `安装 Tela ${MANIFEST.tela_version}`,
    done_bytes: 0, total_bytes: 0, speed_mbps: 0, stage: '下载官方预编译包', error: '',
  })

  ;(async () => {
    try {
      await streamDownload(url, archivePath, { resume: true })
      installState.stage = '正在解压'
      await mkdir(runtimeDir, { recursive: true })
      if (filename.endsWith('.tar.gz')) {
        await execText('tar', ['-xzf', archivePath, '-C', runtimeDir], { timeout: 180_000 })
        const bin = join(runtimeDir, 'bin', 'tela')
        if (existsSync(bin)) await chmod(bin, 0o755)
      } else if (filename.endsWith('.zip')) {
        if (isWindows()) {
          await execText('powershell', [
            '-NoProfile', '-Command',
            `Expand-Archive -Force -Path '${archivePath}' -DestinationPath '${runtimeDir}'`,
          ], { timeout: 180_000 })
        } else {
          await execText('unzip', ['-o', archivePath, '-d', runtimeDir], { timeout: 180_000 })
        }
      }
      await rm(archivePath, { force: true }).catch(() => {})
      doctorCache.ts = 0
      installState.stage = '安装完成'
      installState.finished_at = Date.now()
    } catch (e) {
      installState.error = String(e?.message || e)
      installState.stage = '安装失败'
    } finally {
      installState.running = false
    }
  })()

  return { ...installState }
}

function startDownloadModel(modelId, hfEndpointOverride) {
  if (installState.running) throw new Error(`已有安装/下载任务正在进行：${installState.title}`)
  const item = (MANIFEST.models || []).find(m => m.id === modelId)
  if (!item) throw new Error(`未知模型 ID：${modelId}`)

  const modelsDir = ensureModelsDir()
  const destPath = join(modelsDir, item.folder, item.filename)
  if (existsSync(destPath)) {
    return { already_installed: true, path: destPath, model: item }
  }
  const base = (hfEndpointOverride || CONFIG.hf_endpoint || 'https://huggingface.co').replace(/\/+$/, '')
  const url = `${base}/${item.repo}/resolve/main/${item.repo_path}`

  Object.assign(installState, {
    running: true, kind: 'model', target: item.id, title: item.title,
    done_bytes: 0, total_bytes: Math.round(item.gb * 1073741824), speed_mbps: 0,
    stage: '下载权重中（支持断点续传）', error: '',
  })

  ;(async () => {
    try {
      await streamDownload(url, destPath, { resume: true })
      doctorCache.ts = 0
      installState.stage = '下载完成'
      installState.finished_at = Date.now()
    } catch (e) {
      installState.error = String(e?.message || e)
      installState.stage = '下载失败'
    } finally {
      installState.running = false
    }
  })()

  return { ...installState, url, dest: destPath }
}

// ── 热常驻 tela serve 管理 ──────────────────────────────────────────────────

const serveProc = {
  child: null,
  port: 18765,
  signature: '',
  ready: false,
}

async function stopServe() {
  if (!serveProc.child) return
  const c = serveProc.child
  serveProc.child = null
  serveProc.signature = ''
  serveProc.ready = false
  try {
    await fetch(`http://127.0.0.1:${serveProc.port}/free`, {
      method: 'POST', signal: AbortSignal.timeout(8000),
    }).catch(() => {})
  } catch { /* ignore */ }
  try { c.kill('SIGTERM') } catch { /* ignore */ }
  await new Promise(r => setTimeout(r, 800))
}

async function freeAllVram() {
  const result = { tela_serve: 'not_running', comfyui: 'not_configured' }
  if (serveProc.child) {
    try {
      const r = await fetch(`http://127.0.0.1:${serveProc.port}/free`, {
        method: 'POST', headers: { 'content-type': 'application/json' }, body: '{}',
        signal: AbortSignal.timeout(15_000),
      })
      result.tela_serve = r.ok ? 'freed' : `http_${r.status}`
    } catch (e) {
      result.tela_serve = `error: ${e.message}`
    }
    await stopServe()
  }
  if (CONFIG.comfyui_url) {
    try {
      const r = await fetch(`${CONFIG.comfyui_url.replace(/\/+$/, '')}/free`, {
        method: 'POST', headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ unload_models: true, free_memory: true }),
        signal: AbortSignal.timeout(10_000),
      })
      result.comfyui = r.ok ? 'freed' : `http_${r.status}`
    } catch {
      result.comfyui = 'unreachable'
    }
  }
  doctorCache.ts = 0
  return result
}

// ── 渲染调度（支持文生图 / T2V / I2V / Ref2VA / 多窗口长片）──────────────────

const ASPECT_SIZES = {
  hd: {
    '9:16': [736, 1312], '16:9': [1312, 736], '1:1': [1024, 1024],
    '3:4': [864, 1152], '4:3': [1152, 864],
  },
  sd: {
    '9:16': [480, 832], '16:9': [832, 480], '1:1': [640, 640],
    '3:4': [544, 736], '4:3': [736, 544],
  },
  image: {
    '9:16': [1024, 1792], '16:9': [1792, 1024], '1:1': [1024, 1024],
    '3:4': [1152, 1536], '4:3': [1536, 1152],
  },
}

const PIKA_KNOTS = '1.0,0.972973,0.923077,0.8,0.571429,0.333333,0.0'
const TURBO8_KNOTS = '1.0,0.976744,0.947368,0.909091,0.857143,0.782609,0.666667,0.461538,0.0'
const EULER25_KNOTS = '1.0,0.986,0.972,0.957,0.940,0.923,0.905,0.885,0.864,0.842,0.818,0.792,0.765,0.735,0.702,0.667,0.628,0.585,0.538,0.486,0.429,0.364,0.290,0.207,0.111,0.0'

function framesForSeconds(sec) {
  const s = Math.max(1, Math.min(60, Number(sec) || 5))
  const raw = Math.round(s * 24)
  const k = Math.max(0, Math.round((raw - 5) / 17))
  return 17 * k + 5
}

function align32(n) {
  return Math.max(256, Math.round(Number(n) / 32) * 32)
}

function pickCheckpoint(mode, installedDits, preferredQuant) {
  const list = installedDits || []
  const want = mode === 'image' ? 'image' : (mode === 'r2v' ? 'ref2va' : 'fl2va')
  const matches = list.filter(f => f.toLowerCase().includes(want))
  if (!matches.length) {
    throw new Error(`缺少 ${want.toUpperCase()} 主模型，请先在自检面板一键下载对应权重`)
  }
  const order = preferredQuant === 'int8'
    ? [f => f.includes('pruned_int8'), f => f.includes('int8'), f => f.includes('int4')]
    : [f => f.includes('nvfp4'), f => f.includes('int4'), f => f.includes('pruned_int8'), f => f.includes('int8')]
  for (const pred of order) {
    const hit = matches.find(pred)
    if (hit) return hit
  }
  return matches[0]
}

function pickFastLora(mode, installedLoras) {
  const list = installedLoras || []
  if (mode === 'image') return null
  if (mode === 'r2v') {
    const pika = list.find(f => f.toLowerCase().includes('pika_h3_flex_ref2va'))
    if (pika) return { file: pika, kind: 'pika' }
    const t8 = list.find(f => f.toLowerCase().includes('ref2v') && f.toLowerCase().includes('8step'))
    if (t8) return { file: t8, kind: 'turbo8' }
    return null
  }
  const pika = list.find(f => f.toLowerCase().includes('pika_h3_flex_fl2va'))
  if (pika) return { file: pika, kind: 'pika' }
  const t8 = list.find(f => f.toLowerCase().includes('fl2v') && f.toLowerCase().includes('8step'))
  if (t8) return { file: t8, kind: 'turbo8' }
  return null
}

function resolveUploadedFile(name) {
  if (!name) return ''
  const raw = String(name).trim()
  if (existsSync(raw)) return raw
  const safe = basename(raw)
  const inUp = join(UPLOADS_DIR, safe)
  if (existsSync(inUp)) return inUp
  const inOut = join(OUTPUTS_DIR, safe)
  if (existsSync(inOut)) return inOut
  throw new Error(`找不到媒体文件：${name}`)
}

function loadGallery() {
  return readJsonSafe(GALLERY_INDEX, [])
}

function addGalleryItem(item) {
  const list = loadGallery()
  list.unshift(item)
  writeFileSync(GALLERY_INDEX, JSON.stringify(list.slice(0, 300), null, 2) + '\n', 'utf8')
}

const job = {
  id: '',
  running: false,
  mode: '',
  stage: '空闲',
  progress: 0,
  started_at: 0,
  finished_at: 0,
  elapsed_s: 0,
  params: null,
  result: null,
  error: '',
  logs: [],
  child: null,
}

function pushLog(line) {
  const clean = String(line || '').replace(/\x1b\[[0-9;]*[A-Za-z]/g, '').trim()
  if (!clean) return
  job.logs.push(clean)
  if (job.logs.length > 80) job.logs.shift()
  if (/ready in /i.test(clean)) { job.stage = '模型就绪'; job.progress = Math.max(job.progress, 15) }
  else if (/text_encoder/i.test(clean)) { job.stage = '编码提示词'; job.progress = Math.max(job.progress, 28) }
  else if (/dit_stream|sample|step\s+\d+/i.test(clean)) {
    job.stage = 'DiT 采样中'
    const m = /step\s+(\d+)\s*\/\s*(\d+)/i.exec(clean)
    if (m) {
      const cur = Number(m[1]), tot = Math.max(1, Number(m[2]))
      job.progress = Math.min(88, 30 + Math.round((cur / tot) * 58))
    } else {
      job.progress = Math.max(job.progress, 50)
    }
  } else if (/decode (video_vae|image_vae)/i.test(clean)) {
    job.stage = 'VAE 解码封装'; job.progress = Math.max(job.progress, 92)
  }
}

function jobSnapshot() {
  return {
    id: job.id,
    running: job.running,
    mode: job.mode,
    stage: job.stage,
    progress: job.progress,
    started_at: job.started_at,
    finished_at: job.finished_at,
    elapsed_s: job.running ? Math.round((Date.now() - job.started_at) / 100) / 10 : job.elapsed_s,
    params: job.params,
    result: job.result,
    error: job.error,
    logs: job.logs.slice(-25),
  }
}

async function startGenerate(body) {
  if (job.running) throw new Error('已有渲染任务正在运行，请等待完成或先取消')
  const bin = findTelaBin()
  if (!bin) throw new Error('尚未安装 Tela 二进制，请先一键安装 Tela')

  const doc = await getDoctor(true)
  if (!doc.gpu || !doc.gpu.ok) {
    throw new Error(doc.error || '未检测到受支持的 NVIDIA 显卡（需要 RTX 30/40/50 系列及 CUDA 12.8+ 驱动）')
  }
  if (doc.doctor && doc.doctor.models && !(doc.doctor.models.text_encoder || (Array.isArray(doc.doctor.models.text_encoders) && doc.doctor.models.text_encoders.length > 0))) {
    throw new Error('缺少文本编码器 qwen3vl_32b_minimax_h3_int8_convrot.safetensors，请先一键下载')
  }

  const prompt = String(body.prompt || '').trim()
  if (!prompt) throw new Error('prompt 不能为空')

  const refImages = Array.isArray(body.ref_images) ? body.ref_images.filter(Boolean) : []
  const refVideos = Array.isArray(body.ref_videos) ? body.ref_videos.filter(Boolean) : []
  const refAudios = Array.isArray(body.ref_audios) ? body.ref_audios.filter(Boolean) : []
  const firstFrame = body.first_frame ? String(body.first_frame).trim() : ''
  const lastFrame = body.last_frame ? String(body.last_frame).trim() : ''
  const guideAudio = body.guide_audio ? String(body.guide_audio).trim() : ''

  let mode = String(body.mode || '').toLowerCase()
  if (!['image', 't2v', 'i2v', 'r2v'].includes(mode)) {
    if (refImages.length || refVideos.length || refAudios.length) mode = 'r2v'
    else if (firstFrame || lastFrame) mode = 'i2v'
    else mode = 't2v'
  }

  const quality = body.quality === 'sd' ? 'sd' : 'hd'
  const aspect = ASPECT_SIZES[mode === 'image' ? 'image' : quality][body.aspect] ? body.aspect : '9:16'
  const [defW, defH] = ASPECT_SIZES[mode === 'image' ? 'image' : quality][aspect]
  const width = body.width ? align32(body.width) : defW
  const height = body.height ? align32(body.height) : defH
  const frames = mode === 'image' ? 1 : (body.frames ? Number(body.frames) : framesForSeconds(body.seconds || 5))
  const seed = Number.isInteger(Number(body.seed)) && body.seed !== undefined && body.seed !== ''
    ? Number(body.seed) : Math.floor(Math.random() * 2_000_000_000)
  const fast = body.fast !== false
  const spark = body.spark !== false
  const quantPref = String(body.quant || 'auto').toLowerCase()

  const installedDits = doc.installed_files.diffusion_models || []
  const installedLoras = doc.installed_files.loras || []
  const checkpoint = body.checkpoint && installedDits.includes(body.checkpoint)
    ? body.checkpoint : pickCheckpoint(mode, installedDits, quantPref)

  const isInt4 = checkpoint.toLowerCase().includes('int4')
  const isNvfp4 = checkpoint.toLowerCase().includes('nvfp4')
  const ditQuant = quantPref !== 'auto' ? quantPref : (isNvfp4 ? 'nvfp4' : (isInt4 ? 'w4a8' : 'int8'))

  const loraInfo = fast ? pickFastLora(mode, installedLoras) : null
  const ext = mode === 'image' ? 'png' : 'mp4'
  const stamp = new Date().toISOString().replace(/[-:T]/g, '').slice(0, 14)
  const outName = `tela_${mode}_${stamp}_${randomBytes(2).toString('hex')}.${ext}`
  const outPath = join(OUTPUTS_DIR, outName)
  const promptFile = join(UPLOADS_DIR, `_prompt_${stamp}_${randomBytes(2).toString('hex')}.txt`)
  writeFileSync(promptFile, prompt, 'utf8')

  const args = [
    'render',
    '--models', resolveModelsDir(),
    '--checkpoint', checkpoint,
    '--quant', `dit=${ditQuant}`,
    '--preview', 'off',
    '--size', `${width}x${height}`,
    '--seed', String(seed),
    '--prompt', `@${promptFile}`,
    '-o', outPath,
  ]

  if (mode === 'image') {
    args.push('--image-vae', 'auto', '--lora', 'none')
    if (spark && width * height >= 4_000_000) args.push('--spark', 'on')
    for (const r of refImages) args.push('--ref', resolveUploadedFile(r))
  } else {
    args.push('--quant', 'vae-video-dec=int8', '--frames', String(frames))
    if (spark) args.push('--spark', 'on')

    if (loraInfo) {
      const modeTag = isInt4 ? ':branch' : ':branch'
      args.push('--lora', 'none', '--lora', `${loraInfo.file}:1.0${modeTag}`)
      if (loraInfo.kind === 'pika') {
        args.push('--sampler', 'lcm', '--cfg', '1.0', '--knots', PIKA_KNOTS)
      } else {
        args.push('--sampler', 'euler', '--cfg', '1.0', '--shift', '6/3', '--knots', TURBO8_KNOTS)
      }
    } else {
      args.push('--lora', 'none', '--sampler', 'euler', '--cfg', '1.0', '--shift', '6/3', '--knots', EULER25_KNOTS)
      if (body.teacache) args.push('--step-cache', 'tea', '--step-cache-thresh', '0.30')
    }

    if (mode === 'i2v') {
      if (firstFrame) args.push('--first-frame', resolveUploadedFile(firstFrame))
      if (lastFrame) args.push('--last-frame', resolveUploadedFile(lastFrame))
    } else if (mode === 'r2v') {
      for (const r of refImages) args.push('--ref', `${resolveUploadedFile(r)}:0.92mp`)
      for (const r of refVideos) args.push('--ref', resolveUploadedFile(r))
      for (const r of refAudios) args.push('--ref', resolveUploadedFile(r))
    }

    if (guideAudio) {
      args.push('--audio', resolveUploadedFile(guideAudio))
    } else if (body.audio && ['generate', 'forced', 'none'].includes(body.audio)) {
      args.push('--audio', body.audio)
    } else {
      args.push('--audio', 'generate')
    }

    if (Number(body.window_frames) > 0) {
      args.push('--window-frames', String(Number(body.window_frames)))
      if (Number(body.window_overlap) > 0) args.push('--window-overlap', String(Number(body.window_overlap)))
      args.push('--window-blend', String(body.window_blend || 'auto'))
    }
  }

  // 若配置了 ComfyUI 且未显式关闭，先请 ComfyUI 释放显存防 OOM
  if (body.free_comfy !== false && CONFIG.comfyui_url) {
    await fetch(`${CONFIG.comfyui_url.replace(/\/+$/, '')}/free`, {
      method: 'POST', headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ unload_models: true, free_memory: true }),
      signal: AbortSignal.timeout(5000),
    }).catch(() => {})
  }
  await stopServe()

  const jobId = `tela_${Date.now()}_${randomBytes(3).toString('hex')}`
  Object.assign(job, {
    id: jobId, running: true, mode, stage: '启动 Tela 引擎', progress: 5,
    started_at: Date.now(), finished_at: 0, elapsed_s: 0,
    params: {
      mode, prompt: prompt.slice(0, 500), checkpoint, dit_quant: ditQuant,
      lora: loraInfo?.file || null, width, height, frames, seed, spark, fast,
    },
    result: null, error: '', logs: [], child: null,
  })

  const child = spawn(bin, args, { env: telaEnv(bin), stdio: ['ignore', 'pipe', 'pipe'] })
  job.child = child

  const onChunk = chunk => {
    for (const line of String(chunk).split(/\r?\n/)) pushLog(line)
  }
  child.stdout.on('data', onChunk)
  child.stderr.on('data', onChunk)

  child.on('close', code => {
    job.child = null
    job.running = false
    job.finished_at = Date.now()
    job.elapsed_s = Math.round((job.finished_at - job.started_at) / 100) / 10
    rm(promptFile, { force: true }).catch(() => {})

    if (code === 0 && existsSync(outPath)) {
      const sz = statSync(outPath).size
      const item = {
        id: jobId,
        file: outName,
        kind: mode === 'image' ? 'image' : 'video',
        mime: mode === 'image' ? 'image/png' : 'video/mp4',
        url: `/api/file/${encodeURIComponent(outName)}`,
        bytes: sz,
        width, height, frames, seed, mode,
        checkpoint, dit_quant: ditQuant, lora: loraInfo?.file || null,
        elapsed_s: job.elapsed_s,
        prompt: prompt.slice(0, 500),
        created_at: new Date().toISOString(),
      }
      job.stage = '完成'
      job.progress = 100
      job.result = item
      addGalleryItem(item)
    } else if (!job.error) {
      const tail = job.logs.slice(-6).join('\n')
      job.stage = '失败'
      job.error = `Tela 退出码 ${code}${tail ? `：\n${tail}` : ''}`
    }
  })

  child.on('error', err => {
    job.child = null
    job.running = false
    job.stage = '失败'
    job.error = `无法启动 Tela：${err.message}`
    rm(promptFile, { force: true }).catch(() => {})
  })

  return jobSnapshot()
}

function cancelJob() {
  if (!job.running || !job.child) return { cancelled: false }
  job.error = '已被用户中断'
  job.stage = '已取消'
  try { job.child.kill('SIGTERM') } catch { /* ignore */ }
  return { cancelled: true }
}

// ── 魔数嗅探（支持无扩展名附件上传）────────────────────────────────────────

function sniffExt(buf, fallbackName = '') {
  if (buf.length >= 8 && buf[0] === 0x89 && buf[1] === 0x50 && buf[2] === 0x4e && buf[3] === 0x47) return { kind: 'image', ext: '.png' }
  if (buf.length >= 3 && buf[0] === 0xff && buf[1] === 0xd8 && buf[2] === 0xff) return { kind: 'image', ext: '.jpg' }
  if (buf.length >= 12 && buf.toString('ascii', 0, 4) === 'RIFF') {
    const tag = buf.toString('ascii', 8, 12)
    if (tag === 'WEBP') return { kind: 'image', ext: '.webp' }
    if (tag === 'WAVE') return { kind: 'audio', ext: '.wav' }
  }
  if (buf.length >= 4 && buf.toString('ascii', 0, 4) === 'fLaC') return { kind: 'audio', ext: '.flac' }
  if (buf.length >= 4 && buf.toString('ascii', 0, 4) === 'OggS') return { kind: 'audio', ext: '.ogg' }
  if (buf.length >= 3 && buf.toString('ascii', 0, 3) === 'ID3') return { kind: 'audio', ext: '.mp3' }
  if (buf.length >= 12 && buf.toString('ascii', 4, 8) === 'ftyp') {
    const brand = buf.toString('ascii', 8, 12)
    if (brand === 'M4A ' || brand === 'M4B ') return { kind: 'audio', ext: '.m4a' }
    return { kind: 'video', ext: '.mp4' }
  }
  const e = extname(fallbackName).toLowerCase()
  if (['.png', '.jpg', '.jpeg', '.webp'].includes(e)) return { kind: 'image', ext: e }
  if (['.wav', '.mp3', '.m4a', '.flac', '.ogg', '.aac'].includes(e)) return { kind: 'audio', ext: e }
  if (['.mp4', '.mov', '.webm', '.mkv'].includes(e)) return { kind: 'video', ext: e }
  return { kind: 'file', ext: e || '.bin' }
}

// ── 安全与 HTTP 辅助 ────────────────────────────────────────────────────────

function remoteAllowed(req) {
  if (!CONFIG.allow_from || !CONFIG.allow_from.length) return true
  const raw = String(req.socket.remoteAddress || '').replace(/^::ffff:/, '')
  if (raw === '127.0.0.1' || raw === '::1') return true
  return CONFIG.allow_from.includes(raw)
}

function sendJson(res, status, data) {
  const body = JSON.stringify(data)
  res.writeHead(status, {
    'content-type': 'application/json; charset=utf-8',
    'cache-control': 'no-store',
    'access-control-allow-origin': '*',
  })
  res.end(body)
}

async function readBody(req, maxBytes = 256 * 1024 * 1024) {
  const chunks = []
  let total = 0
  for await (const c of req) {
    total += c.length
    if (total > maxBytes) throw new Error('请求体超过大小限制')
    chunks.push(c)
  }
  return Buffer.concat(chunks)
}

async function readJsonBody(req) {
  const buf = await readBody(req, 4 * 1024 * 1024)
  if (!buf.length) return {}
  return JSON.parse(buf.toString('utf8'))
}

function serveMediaFile(req, res, filePath) {
  if (!existsSync(filePath)) return sendJson(res, 404, { error: '文件不存在' })
  const st = statSync(filePath)
  const ext = extname(filePath).toLowerCase()
  const mime = {
    '.mp4': 'video/mp4', '.webm': 'video/webm', '.png': 'image/png',
    '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.webp': 'image/webp',
    '.wav': 'audio/wav', '.mp3': 'audio/mpeg',
  }[ext] || 'application/octet-stream'

  const range = req.headers.range
  if (range && /^bytes=\d+-\d*$/.test(range)) {
    const [sStr, eStr] = range.replace('bytes=', '').split('-')
    const s = Number(sStr)
    const e = eStr ? Math.min(Number(eStr), st.size - 1) : st.size - 1
    if (s >= st.size || s > e) {
      res.writeHead(416, { 'content-range': `bytes */${st.size}` })
      return res.end()
    }
    res.writeHead(206, {
      'content-type': mime,
      'content-length': e - s + 1,
      'content-range': `bytes ${s}-${e}/${st.size}`,
      'accept-ranges': 'bytes',
      'access-control-allow-origin': '*',
    })
    return createReadStream(filePath, { start: s, end: e }).pipe(res)
  }

  res.writeHead(200, {
    'content-type': mime,
    'content-length': st.size,
    'accept-ranges': 'bytes',
    'access-control-allow-origin': '*',
  })
  return createReadStream(filePath).pipe(res)
}

// ── 内置轻量单页控制台 HTML ─────────────────────────────────────────────────

const INDEX_HTML = `<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>Tela H3 轻量工作台</title>
<style>
:root{--bg:#ffffff;--card:#f6f7f9;--bd:#e2e5ea;--fg:#17191d;--mut:#646a73;--pri:#1f6feb;--ok:#1a7f37;--warn:#b35900;--err:#cf222e}
[data-theme="dark"]{--bg:#121316;--card:#1b1d22;--bd:#2c3038;--fg:#eef0f3;--mut:#8b929e;--pri:#4d8dff;--ok:#3fb950;--warn:#d29922;--err:#f85149}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
.wrap{max-width:1040px;margin:0 auto;padding:16px 20px 40px}
.top{display:flex;align-items:center;gap:10px;flex-wrap:wrap;padding-bottom:12px;border-bottom:1px solid var(--bd);margin-bottom:16px}
.top h1{font-size:17px;margin:0;font-weight:600}
.pill{padding:2px 9px;border-radius:999px;font-size:12px;background:var(--card);border:1px solid var(--bd);color:var(--mut)}
.pill.ok{color:var(--ok);border-color:color-mix(in srgb,var(--ok) 40%,transparent)}
.pill.warn{color:var(--warn);border-color:color-mix(in srgb,var(--warn) 40%,transparent)}
.tabs{display:flex;gap:6px;margin-bottom:16px}
.tab{padding:6px 14px;border-radius:8px;border:1px solid var(--bd);background:transparent;color:var(--fg);cursor:pointer;font-size:13px}
.tab.on{background:var(--pri);border-color:var(--pri);color:#fff}
.card{background:var(--card);border:1px solid var(--bd);border-radius:10px;padding:14px 16px;margin-bottom:12px}
.row{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
.btn{padding:5px 12px;border-radius:7px;border:1px solid var(--bd);background:var(--bg);color:var(--fg);cursor:pointer;font-size:12px}
.btn.pri{background:var(--pri);border-color:var(--pri);color:#fff}
.btn:disabled{opacity:.45;cursor:default}
.mut{color:var(--mut);font-size:12px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:12px}
.item{background:var(--card);border:1px solid var(--bd);border-radius:10px;overflow:hidden;display:flex;flex-direction:column}
.item video,.item img{width:100%;aspect-ratio:9/12;object-fit:cover;background:#000;display:block}
.item .meta{padding:10px 12px;font-size:12px}
.bar{height:6px;border-radius:99px;background:var(--bd);overflow:hidden;margin-top:8px}
.bar>i{display:block;height:100%;background:var(--pri);transition:width .25s}
pre{background:var(--bg);border:1px solid var(--bd);border-radius:8px;padding:10px;font:12px/1.45 ui-monospace,SFMono-Regular,Menlo,monospace;max-height:240px;overflow:auto;white-space:pre-wrap;margin:8px 0 0}
input.inp{padding:6px 10px;border-radius:7px;border:1px solid var(--bd);background:var(--bg);color:var(--fg);font-size:13px;min-width:260px}
</style>
</head>
<body>
<div class="wrap">
  <div class="top">
    <h1>Tela · MiniMax H3</h1>
    <span id="pVer" class="pill">检查中…</span>
    <span id="pGpu" class="pill">GPU</span>
    <span style="flex:1"></span>
    <button class="btn" onclick="freeVram()">释放显存</button>
    <button class="btn" onclick="refreshAll(true)">刷新自检</button>
  </div>
  <div class="tabs">
    <button class="tab on" data-t="gallery" onclick="sw('gallery')">成片画廊</button>
    <button class="tab" data-t="setup" onclick="sw('setup')">环境与模型一键安装</button>
    <button class="tab" data-t="job" onclick="sw('job')">渲染状态</button>
  </div>
  <div id="v-gallery"></div>
  <div id="v-setup" style="display:none"></div>
  <div id="v-job" style="display:none"></div>
</div>
<script>
const qs = new URLSearchParams(location.search);
if (qs.get('theme') === 'dark') document.documentElement.dataset.theme = 'dark';
window.addEventListener('message', e => {
  if (e.data && e.data.type === 'dsh-theme') {
    document.documentElement.dataset.theme = e.data.theme === 'dark' ? 'dark' : 'light';
  }
});
if (qs.get('embed') === 'dsh' && window.parent !== window) {
  window.parent.postMessage({ type: 'dsh-theme-request' }, '*');
}

let curTab = 'gallery';
function sw(t){
  curTab = t;
  document.querySelectorAll('.tab').forEach(b => b.classList.toggle('on', b.dataset.t === t));
  ['gallery','setup','job'].forEach(k => document.getElementById('v-'+k).style.display = k===t?'':'none');
}
async function api(method, path, body){
  const r = await fetch(path, {
    method, headers: body ? {'content-type':'application/json'} : {},
    body: body ? JSON.stringify(body) : undefined
  });
  const d = await r.json().catch(()=>({}));
  if (!r.ok) throw new Error(d.error || ('HTTP '+r.status));
  return d;
}
function fmtBytes(n){ if(!n) return '0 MB'; return n > 1e9 ? (n/1e9).toFixed(2)+' GB' : (n/1e6).toFixed(1)+' MB'; }

function renderStatus(s){
  const pv = document.getElementById('pVer');
  pv.textContent = s.tela_installed ? (s.tela_version || s.manifest_version) : '未安装 Tela';
  pv.className = 'pill ' + (s.tela_installed ? 'ok' : 'warn');
  const pg = document.getElementById('pGpu');
  pg.textContent = s.gpu ? (s.gpu.name + ' · ' + Math.round((s.gpu.vram_free_mb||0)/1024*10)/10 + '/' + Math.round((s.gpu.vram_total_mb||0)/1024) + 'GB') : '未检测到显卡';
  pg.className = 'pill ' + (s.gpu && s.gpu.ok ? 'ok' : 'warn');

  const inst = s.install || {};
  let instHtml = '';
  if (inst.running || inst.error) {
    const pct = inst.total_bytes ? Math.min(100, Math.round(inst.done_bytes * 100 / inst.total_bytes)) : 0;
    instHtml = '<div class="card"><b>' + (inst.title || '安装任务') + '</b> · ' + (inst.stage||'') +
      (inst.speed_mbps ? ' · ' + inst.speed_mbps + ' MB/s' : '') +
      (inst.total_bytes ? ' (' + fmtBytes(inst.done_bytes) + ' / ' + fmtBytes(inst.total_bytes) + ')' : '') +
      (inst.error ? '<div style="color:var(--err);margin-top:6px">' + inst.error + '</div>' : '') +
      (inst.running ? '<div class="bar"><i style="width:'+pct+'%"></i></div>' : '') + '</div>';
  }

  let setup = instHtml;
  setup += '<div class="card"><div class="row"><div><b>1. Tela 推理引擎（零 Python 单二进制）</b><div class="mut">' +
    (s.tela_installed ? ('已就绪：' + s.tela_bin) : (s.error || '未安装，点击右侧一键下载官方预编译包（~600 MB）')) +
    '</div></div><button class="btn pri" ' + (inst.running || !s.supported_os ? 'disabled' : '') +
    ' onclick="installBin()">' + (s.tela_installed ? '重新下载/更新' : '一键安装 Tela') + '</button></div></div>';

  setup += '<div class="card"><div class="row"><div><b>2. 模型目录与镜像设置</b><div class="mut">当前目录：' + s.models_dir + '</div></div>' +
    '<div style="display:flex;gap:6px"><input id="hfInp" class="inp" placeholder="可选 HF 镜像，如 https://hf-mirror.com" value="' + (s.hf_endpoint||'') + '" />' +
    '<button class="btn" onclick="saveHf()">保存</button></div></div></div>';

  setup += '<div class="card"><b>3. 模型权重清单（INT4 推荐，16GB+ 显卡全驻留）</b><div style="margin-top:10px;display:flex;flex-direction:column;gap:8px">';
  for (const m of (s.models || [])) {
    setup += '<div class="row" style="padding:8px 0;border-top:1px solid var(--bd)"><div><b>' + m.title + '</b> ' +
      '<span class="pill ' + (m.installed ? 'ok' : (m.required ? 'warn' : '')) + '">' + (m.installed ? '已安装' : (m.required ? '必需 · 缺' : '可选')) + '</span> ' +
      '<span class="mut">' + m.gb + ' GB</span><div class="mut">' + m.note + '</div></div>' +
      (m.installed ? '' : '<button class="btn pri" ' + (inst.running ? 'disabled' : '') + ' onclick="dlModel(\\''+m.id+'\\')">下载</button>') +
      '</div>';
  }
  setup += '</div></div>';
  document.getElementById('v-setup').innerHTML = setup;

  const j = s.job || {};
  let jh = '<div class="card"><div class="row"><div><b>当前任务：' + (j.stage || '空闲') + '</b>' +
    (j.elapsed_s ? ' <span class="mut">(' + j.elapsed_s + ' s)</span>' : '') + '</div>' +
    (j.running ? '<button class="btn" onclick="cancelJob()">中断</button>' : '') + '</div>' +
    (j.running ? '<div class="bar"><i style="width:'+(j.progress||5)+'%"></i></div>' : '') +
    (j.error ? '<div style="color:var(--err);margin-top:8px;white-space:pre-wrap">' + j.error + '</div>' : '') +
    (j.logs && j.logs.length ? '<pre>' + j.logs.join('\\n').replace(/</g,'&lt;') + '</pre>' : '') + '</div>';
  document.getElementById('v-job').innerHTML = jh;
}

function renderGallery(items){
  const el = document.getElementById('v-gallery');
  if (!items.length) {
    el.innerHTML = '<div class="card mut">还没有生成记录。直接在 DeepSeek 对话里说「用 Tela H3 生成一条视频或图片」即可自动出片并展示在这里。</div>';
    return;
  }
  el.innerHTML = '<div class="grid">' + items.map(it => {
    const media = it.kind === 'image'
      ? '<a href="'+it.url+'" target="_blank"><img src="'+it.url+'" loading="lazy" /></a>'
      : '<video src="'+it.url+'" controls playsinline preload="metadata"></video>';
    return '<div class="item">' + media + '<div class="meta"><div><b>' + it.mode.toUpperCase() + '</b> · ' +
      it.width + '×' + it.height + ' · ' + it.elapsed_s + 's · ' + it.dit_quant + '</div>' +
      '<div class="mut" style="margin-top:4px">' + (it.prompt||'').slice(0,80).replace(/</g,'&lt;') + '</div></div></div>';
  }).join('') + '</div>';
}

async function refreshAll(force){
  try {
    const [st, gal] = await Promise.all([api('GET', '/api/status' + (force ? '?refresh=1' : '')), api('GET', '/api/gallery')]);
    renderStatus(st);
    renderGallery(gal.items || []);
    if (!st.tela_installed || !st.doctor_ok) {
      if (curTab === 'gallery' && !(gal.items||[]).length) sw('setup');
    }
  } catch (e) { console.error(e); }
}
async function installBin(){ try { await api('POST', '/api/install/binary', {}); refreshAll(); } catch(e){ alert(e.message); } }
async function dlModel(id){ try { await api('POST', '/api/install/model', { id }); refreshAll(); } catch(e){ alert(e.message); } }
async function saveHf(){ try { await api('POST', '/api/config', { hf_endpoint: document.getElementById('hfInp').value }); alert('已保存'); refreshAll(); } catch(e){ alert(e.message); } }
async function freeVram(){ try { const r = await api('POST', '/api/free', {}); alert('已释放：' + JSON.stringify(r)); refreshAll(true); } catch(e){ alert(e.message); } }
async function cancelJob(){ try { await api('POST', '/api/cancel', {}); refreshAll(); } catch(e){ alert(e.message); } }

refreshAll();
setInterval(() => refreshAll(false), 3000);
</script>
</body>
</html>`

// ── HTTP 路由 ───────────────────────────────────────────────────────────────

const server = http.createServer(async (req, res) => {
  if (req.method === 'OPTIONS') {
    res.writeHead(204, {
      'access-control-allow-origin': '*',
      'access-control-allow-methods': 'GET,POST,DELETE,OPTIONS',
      'access-control-allow-headers': 'content-type,x-filename',
    })
    return res.end()
  }
  if (!remoteAllowed(req)) return sendJson(res, 403, { error: '来源 IP 不在 allow_from 白名单中' })

  const u = new URL(req.url || '/', `http://${req.headers.host || '127.0.0.1'}`)
  const p = u.pathname

  try {
    if (req.method === 'GET' && p === '/') {
      res.writeHead(200, { 'content-type': 'text/html; charset=utf-8', 'cache-control': 'no-store' })
      return res.end(INDEX_HTML)
    }
    if (req.method === 'GET' && p === '/api/ping') {
      return sendJson(res, 200, { ok: true, service: 'tela-h3', version: MANIFEST.tela_version })
    }
    if (req.method === 'GET' && p === '/api/status') {
      const doc = await getDoctor(u.searchParams.get('refresh') === '1')
      return sendJson(res, 200, {
        ...doc,
        port: CONFIG.port,
        hf_endpoint: CONFIG.hf_endpoint,
        install: { ...installState },
        job: jobSnapshot(),
      })
    }
    if (req.method === 'GET' && p === '/api/config') {
      return sendJson(res, 200, {
        port: CONFIG.port, bind: CONFIG.bind,
        models_dir: resolveModelsDir(),
        tela_bin: findTelaBin(),
        comfyui_url: CONFIG.comfyui_url,
        hf_endpoint: CONFIG.hf_endpoint,
      })
    }
    if (req.method === 'POST' && p === '/api/config') {
      const body = await readJsonBody(req)
      const updated = saveConfig(body)
      doctorCache.ts = 0
      return sendJson(res, 200, { ok: true, config: updated })
    }
    if (req.method === 'POST' && p === '/api/install/binary') {
      const body = await readJsonBody(req)
      return sendJson(res, 200, startInstallBinary(body.url))
    }
    if (req.method === 'POST' && p === '/api/install/model') {
      const body = await readJsonBody(req)
      return sendJson(res, 200, startDownloadModel(body.id, body.hf_endpoint))
    }
    if (req.method === 'POST' && p === '/api/upload') {
      const buf = await readBody(req, 256 * 1024 * 1024)
      if (!buf.length) return sendJson(res, 400, { error: '空文件' })
      const hint = decodeURIComponent(String(req.headers['x-filename'] || u.searchParams.get('name') || 'file'))
      const { kind, ext } = sniffExt(buf, hint)
      const stem = basename(hint, extname(hint)).replace(/[^A-Za-z0-9_\u4e00-\u9fa5-]/g, '_').slice(0, 48) || 'media'
      const name = `${stem}_${Date.now().toString(36)}_${randomBytes(2).toString('hex')}${ext}`
      const dest = join(UPLOADS_DIR, name)
      writeFileSync(dest, buf)
      return sendJson(res, 200, { ok: true, name, kind, bytes: buf.length })
    }
    if (req.method === 'POST' && p === '/api/generate') {
      const body = await readJsonBody(req)
      return sendJson(res, 200, await startGenerate(body))
    }
    if (req.method === 'GET' && p === '/api/job') {
      return sendJson(res, 200, jobSnapshot())
    }
    if (req.method === 'POST' && p === '/api/cancel') {
      return sendJson(res, 200, cancelJob())
    }
    if (req.method === 'POST' && p === '/api/free') {
      return sendJson(res, 200, { ok: true, ...(await freeAllVram()) })
    }
    if (req.method === 'GET' && p === '/api/gallery') {
      return sendJson(res, 200, { items: loadGallery() })
    }
    if (req.method === 'GET' && p.startsWith('/api/file/')) {
      const fn = basename(decodeURIComponent(p.slice('/api/file/'.length)))
      return serveMediaFile(req, res, join(OUTPUTS_DIR, fn))
    }
    if (req.method === 'DELETE' && p.startsWith('/api/gallery/')) {
      const fn = basename(decodeURIComponent(p.slice('/api/gallery/'.length)))
      const list = loadGallery().filter(x => x.file !== fn)
      writeFileSync(GALLERY_INDEX, JSON.stringify(list, null, 2) + '\n', 'utf8')
      await rm(join(OUTPUTS_DIR, fn), { force: true }).catch(() => {})
      return sendJson(res, 200, { ok: true })
    }
    return sendJson(res, 404, { error: `未知接口：${req.method} ${p}` })
  } catch (e) {
    return sendJson(res, 400, { error: String(e?.message || e) })
  }
})

server.listen(CONFIG.port, CONFIG.bind, () => {
  try {
    writeFileSync(RUNNING_PATH, JSON.stringify({ pid: process.pid, port: CONFIG.port, bind: CONFIG.bind }), 'utf8')
  } catch { /* ignore */ }
  console.log(`[tela-webui] listening on http://${CONFIG.bind}:${CONFIG.port} (data=${DATA_DIR})`)
})

function shutdown() {
  stopServe().finally(() => {
    try { unlinkSync(RUNNING_PATH) } catch { /* ignore */ }
    server.close(() => process.exit(0))
  })
}
process.on('SIGINT', shutdown)
process.on('SIGTERM', shutdown)
