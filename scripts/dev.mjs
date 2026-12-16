import { execFile, execFileSync, spawn } from 'node:child_process'
import { existsSync } from 'node:fs'
import net from 'node:net'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { setTimeout as delay } from 'node:timers/promises'
import readline from 'node:readline'

const projectRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const workspaceRoot = path.dirname(projectRoot)
const backendRoot = path.join(projectRoot, 'backend')
const frontendRoot = path.join(projectRoot, 'frontend')
const pythonCandidates = [
  process.env.LEGALSMART_PYTHON,
  path.join(projectRoot, '.venv', 'Scripts', 'python.exe'),
  path.join(projectRoot, '.venv', 'bin', 'python'),
  path.join(backendRoot, '.venv', 'Scripts', 'python.exe'),
  path.join(backendRoot, '.venv', 'bin', 'python'),
  path.join(workspaceRoot, '.venv', 'Scripts', 'python.exe'),
]
const backendPython = pythonCandidates.find((candidate) => candidate && existsSync(candidate))
  || (process.platform === 'win32' ? 'py' : 'python3')
const backendPythonArgs = backendPython === 'py' ? ['-3'] : []
const platformVenvBin = process.platform === 'win32' ? 'Scripts' : 'bin'
const platformExecutable = process.platform === 'win32' ? 'libretranslate.exe' : 'libretranslate'
const configuredLibreTranslateExe = process.env.LEGALSMART_LIBRETRANSLATE_EXECUTABLE
const libreTranslateCandidates = [
  configuredLibreTranslateExe,
  path.join(projectRoot, '.venv', platformVenvBin, platformExecutable),
  path.join(backendRoot, '.venv', platformVenvBin, platformExecutable),
  path.join(workspaceRoot, '..', 'LibreTranslate', '.venv', platformVenvBin, platformExecutable),
]
const libreTranslateExe = configuredLibreTranslateExe
  || libreTranslateCandidates.find((candidate) => candidate && existsSync(candidate))
const argosConfigHome = path.join(workspaceRoot, '.runtime', 'argos-config')
const host = '127.0.0.1'
function configuredPort(name, fallback) {
  const value = Number(process.env[name])
  return Number.isInteger(value) && value > 0 && value < 65536 ? value : fallback
}

const ports = {
  backend: configuredPort('LEGALSMART_BACKEND_PORT', 8000),
  libretranslate: configuredPort('LEGALSMART_LIBRETRANSLATE_PORT', 5000),
  frontend: configuredPort('LEGALSMART_FRONTEND_PORT', 5173),
}
const frontendOrigins = new Set(
  (process.env.FRONTEND_ORIGINS || 'http://localhost:5173,http://127.0.0.1:5173')
    .split(',').map((origin) => origin.trim()).filter(Boolean),
)
frontendOrigins.add(`http://localhost:${ports.frontend}`)
frontendOrigins.add(`http://127.0.0.1:${ports.frontend}`)

let stopping = false
let stopPromise
let resolveStopped
const stopped = new Promise((resolve) => {
  resolveStopped = resolve
})
const children = new Map()
const reused = new Set()
const keepAlive = setInterval(() => {}, 60_000)

const serviceSpecs = [
  {
    name: 'FastAPI',
    key: 'backend',
    port: ports.backend,
    url: `http://${host}:${ports.backend}/api/health`,
    ready: isBackendReady,
    command: backendPython,
    args: [...backendPythonArgs, '-u', '-m', 'uvicorn', 'backend.main:app', '--reload', '--reload-dir', 'backend', '--host', host, '--port', String(ports.backend)],
    env: {
      ...process.env,
      FRONTEND_ORIGINS: [...frontendOrigins].join(','),
      PUBLIC_APP_URL: process.env.PUBLIC_APP_URL || process.env.FRONTEND_URL || `http://localhost:${ports.frontend}`,
    },
    cwd: projectRoot,
    timeout: 120_000,
  },
  {
    name: 'LibreTranslate',
    key: 'libretranslate',
    port: ports.libretranslate,
    url: `http://${host}:${ports.libretranslate}/languages`,
    ready: isLibreTranslateReady,
    command: libreTranslateExe,
    args: ['--host', host, '--port', String(ports.libretranslate), '--load-only', 'en,hi'],
    env: {
      ...process.env,
      LT_DISABLE_FILES_TRANSLATION: 'false',
      XDG_CONFIG_HOME: argosConfigHome,
    },
    cwd: projectRoot,
    timeout: 240_000,
  },
  {
    name: 'Vite',
    key: 'frontend',
    port: ports.frontend,
    url: `http://${host}:${ports.frontend}/`,
    ready: isFrontendReady,
    command: process.execPath,
    args: [path.join(frontendRoot, 'node_modules', 'vite', 'bin', 'vite.js'), '--host', host, '--port', String(ports.frontend), '--strictPort'],
    env: {
      ...process.env,
      LEGALSMART_API_TARGET: `http://${host}:${ports.backend}`,
    },
    cwd: frontendRoot,
    timeout: 30_000,
  },
]

process.once('SIGINT', () => {
  console.log('\nCtrl+C received; stopping services started by this command...')
  void stopAll(0)
})
process.once('SIGTERM', () => {
  void stopAll(0)
})

function printLine(name, stream, line) {
  const output = stream === 'stderr' ? process.stderr : process.stdout
  output.write(`[${name}] ${line}\n`)
}

function startChild(spec) {
  console.log(`Starting ${spec.name} on port ${spec.port}...`)
  const child = spawn(spec.command, spec.args, {
    cwd: spec.cwd,
    env: spec.env,
    stdio: ['ignore', 'pipe', 'pipe'],
    windowsHide: true,
  })
  const item = { ...spec, child, exit: null }
  item.closed = new Promise((resolve) => {
    child.once('close', (code, signal) => {
      item.exit = { code, signal }
      resolve(item.exit)
    })
  })
  for (const [stream, source] of [['stdout', child.stdout], ['stderr', child.stderr]]) {
    const lines = readline.createInterface({ input: source })
    lines.on('line', (line) => printLine(spec.name, stream, line))
  }
  child.once('error', (error) => {
    console.error(`[${spec.name}] Could not start: ${error.message}`)
    if (!stopping) void stopAll(1)
  })
  child.once('exit', (code, signal) => {
    if (!stopping) {
      console.error(`[${spec.name}] exited unexpectedly (code ${code ?? 'n/a'}, signal ${signal ?? 'n/a'}).`)
      void stopAll(1)
    }
  })
  children.set(spec.key, item)
  return item
}

async function stopAll(exitCode) {
  if (stopPromise) return stopPromise
  stopping = true
  process.exitCode = exitCode
  stopPromise = (async () => {
    const active = [...children.values()].filter((item) => item.exit === null && item.child.pid)
    for (const item of active) {
      try {
        item.child.kill('SIGINT')
      } catch {
        // A child may already have exited while shutdown was beginning.
      }
    }

    if (active.length) {
      await Promise.race([
        Promise.all(active.map((item) => item.closed)),
        delay(7_000),
      ])
    }

    const remaining = active.filter((item) => item.exit === null)
    if (process.platform === 'win32') {
      await Promise.all(remaining.map((item) => new Promise((resolve) => {
        execFile('taskkill.exe', ['/PID', String(item.child.pid), '/T', '/F'], {
          windowsHide: true,
          timeout: 5_000,
        }, () => resolve())
      })))
    } else {
      for (const item of remaining) item.child.kill('SIGKILL')
    }

    if (remaining.length) {
      await Promise.race([
        Promise.all(remaining.map((item) => item.closed)),
        delay(3_000),
      ])
    }
    clearInterval(keepAlive)
    resolveStopped()
  })()
  return stopPromise
}

async function isPortOpen(port) {
  return new Promise((resolve) => {
    const socket = net.createConnection({ host, port })
    const finish = (open) => {
      socket.destroy()
      resolve(open)
    }
    socket.setTimeout(1_000, () => finish(false))
    socket.once('connect', () => finish(true))
    socket.once('error', () => finish(false))
  })
}

function portOwner(port) {
  if (process.platform !== 'win32') return ''
  try {
    const lines = execFileSync('netstat.exe', ['-ano', '-p', 'tcp'], {
      encoding: 'utf8',
      windowsHide: true,
      timeout: 3_000,
    }).split(/\r?\n/)
    const pids = new Set()
    for (const line of lines) {
      const columns = line.trim().split(/\s+/)
      if (columns[0] === 'TCP' && columns[3] === 'LISTENING' && columns[1]?.endsWith(`:${port}`)) {
        pids.add(columns[4])
      }
    }
    return [...pids].map((pid) => {
      let processName = ''
      try {
        processName = execFileSync('tasklist.exe', ['/FI', `PID eq ${pid}`, '/FO', 'CSV', '/NH'], {
          encoding: 'utf8',
          windowsHide: true,
          timeout: 3_000,
        }).trim().match(/^"([^"]+)"/)?.[1] ?? ''
      } catch {
        // The listener may exit between the port check and the process lookup.
      }
      return processName ? `PID ${pid} (${processName})` : `PID ${pid}`
    }).join(', ')
  } catch {
    return ''
  }
}

async function getJson(url) {
  try {
    const response = await fetch(url, { signal: AbortSignal.timeout(2_000) })
    if (!response.ok) return null
    return await response.json()
  } catch {
    return null
  }
}

async function isBackendReady() {
  const [payload, schema] = await Promise.all([
    getJson(`http://${host}:${ports.backend}/api/health`),
    getJson(`http://${host}:${ports.backend}/openapi.json`),
  ])
  const paths = new Set(Object.keys(schema?.paths || {}))
  return payload?.status === 'ok'
    && paths.has('/api/cases/reports/{period}')
    && paths.has('/api/translator/pdf')
    && paths.has('/api/dictionary/english/{word}')
}

async function isLibreTranslateReady() {
  const languages = await getJson(`http://${host}:${ports.libretranslate}/languages`)
  if (!Array.isArray(languages)) return false
  const english = languages.find((language) => language.code === 'en')
  const hindi = languages.find((language) => language.code === 'hi')
  return Boolean(english?.targets?.includes('hi') && hindi?.targets?.includes('en'))
}

async function isFrontendReady() {
  try {
    const response = await fetch(`http://${host}:${ports.frontend}/`, {
      signal: AbortSignal.timeout(2_000),
    })
    if (!response.ok) return false
    const html = await response.text()
    return /<title>Sign in\s*\|\s*LegalSmart<\/title>/i.test(html) && /id="root"/i.test(html)
  } catch {
    return false
  }
}

async function waitForReady(spec) {
  const deadline = Date.now() + spec.timeout
  while (Date.now() < deadline) {
    if (stopping) throw new Error('Startup was interrupted.')
    const child = children.get(spec.key)
    if (child?.exit) {
      throw new Error(`${spec.name} stopped before becoming ready (code ${child.exit.code ?? 'n/a'}).`)
    }
    if (await spec.ready()) return
    await delay(750)
  }
  throw new Error(`${spec.name} did not become ready within ${Math.round(spec.timeout / 1_000)} seconds at ${spec.url}.`)
}

async function run() {
  const requiredPaths = [
    ...(existsSync(backendPython) ? [['FastAPI Python environment', backendPython]] : []),
    ...(configuredLibreTranslateExe ? [['LibreTranslate executable', configuredLibreTranslateExe]] : []),
    ['local Vite executable', path.join(frontendRoot, 'node_modules', 'vite', 'bin', 'vite.js')],
  ]
  const missing = requiredPaths.filter(([, filePath]) => !existsSync(filePath))
  if (missing.length) {
    throw new Error(`Required local files are missing:\n${missing.map(([label, filePath]) => `  ${label}: ${filePath}`).join('\n')}`)
  }

  const conflicts = []
  for (const spec of serviceSpecs) {
    const portOpen = await isPortOpen(spec.port)
    if (!portOpen) continue
    if (spec.key === 'libretranslate' && !libreTranslateExe) {
      if (await spec.ready()) {
        reused.add(spec.key)
        console.log(`${spec.name} is already ready on port ${spec.port}; reusing it.`)
      }
      continue
    }
    if (await spec.ready()) {
      reused.add(spec.key)
      console.log(`${spec.name} is already ready on port ${spec.port}; reusing it.`)
    } else {
      const owner = portOwner(spec.port)
      conflicts.push(`  ${spec.name}: port ${spec.port} is occupied${owner ? ` by ${owner}` : ''}, but ${spec.url} is not the restored LegalSmart service version.`)
    }
  }
  if (conflicts.length) {
    throw new Error(`Cannot start LegalSmart because of port conflict(s):\n${conflicts.join('\n')}\nStop the listed process or set LEGALSMART_BACKEND_PORT and LEGALSMART_FRONTEND_PORT to free ports, then run npm run dev again.`)
  }

  const backend = serviceSpecs.find((spec) => spec.key === 'backend')
  const libreTranslate = serviceSpecs.find((spec) => spec.key === 'libretranslate')
  const frontend = serviceSpecs.find((spec) => spec.key === 'frontend')

  const apiServices = [backend, ...(libreTranslateExe ? [libreTranslate] : [])]
  for (const spec of apiServices) {
    if (!reused.has(spec.key)) startChild(spec)
  }
  await Promise.all(apiServices.filter((spec) => !reused.has(spec.key)).map(waitForReady))

  if (!reused.has(frontend.key)) {
    startChild(frontend)
    await waitForReady(frontend)
  }

  console.log(`\nLegalSmart is ready at ${frontend.url}`)
  console.log(`FastAPI: ${backend.url}`)
  console.log(libreTranslateExe || reused.has(libreTranslate.key)
    ? `LibreTranslate: ${libreTranslate.url}`
    : 'LibreTranslate: not configured (translation features need a running service)')
  console.log('Press Ctrl+C to stop the services started by this command.')
  await stopped
}

try {
  await run()
} catch (error) {
  if (!stopping) {
    console.error(`\n${error.message}`)
    await stopAll(1)
  }
}
