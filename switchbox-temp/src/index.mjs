import fs from 'node:fs/promises'
import http from 'node:http'
import path from 'node:path'
import process from 'node:process'

import noble from '@stoprocent/noble'

const HCI_COMMAND_PKT = 0x01
const OGF_LE_CTL = 0x08
const OCF_LE_SET_EXTENDED_SCAN_PARAMETERS = 0x0041
const OCF_LE_SET_SCAN_PARAMETERS = 0x000b
const LE_SET_EXTENDED_SCAN_PARAMETERS_CMD = (OGF_LE_CTL << 10) | OCF_LE_SET_EXTENDED_SCAN_PARAMETERS
const LE_SET_SCAN_PARAMETERS_CMD = (OGF_LE_CTL << 10) | OCF_LE_SET_SCAN_PARAMETERS

// Load .env file if it exists
async function loadEnvFile() {
  try {
    const content = await fs.readFile('.env', 'utf8')
    const lines = content.split('\n')
    for (const line of lines) {
      const trimmed = line.trim()
      if (!trimmed || trimmed.startsWith('#')) {
        continue
      }
      const [key, value] = trimmed.split('=')
      if (key && value && !process.env[key.toUpperCase()]) {
        process.env[key.toUpperCase()] = value
      }
    }
  } catch {
    // .env file not found, which is fine
  }
}

await loadEnvFile()

function cleanAddress(address) {
  return String(address || '').toLowerCase().replace(/:/g, '')
}

function parseSwitchBotData(data) {
  if (!Buffer.isBuffer(data) || data.length < 5) {
    return null
  }

  try {
    const temp = data[3] & 0x7F
    const tempDecimal = data[2] & 0x0F
    const humidity = data[4] & 0x7F
    return {
      temperature: temp + tempDecimal * 0.1,
      humidity
    }
  } catch {
    return null
  }
}

function readBoolean(name, fallback) {
  const raw = process.env[name]
  if (raw === undefined) {
    return fallback
  }

  return ['1', 'true', 'yes', 'on'].includes(String(raw).toLowerCase())
}

function readNumber(name, fallback) {
  const raw = process.env[name]
  if (raw === undefined || raw === '') {
    return fallback
  }

  const value = Number(raw)
  if (!Number.isFinite(value)) {
    throw new Error(`${name} must be a valid number`)
  }

  return value
}

const config = {
  deviceId: process.env.SWITCHBOT_DEVICE_ID || process.env.MAC_ADDRESS || '',
  pollIntervalMs: readNumber('POLL_INTERVAL_MS', 30000),
  scanIntervalMs: readNumber('SCAN_INTERVAL_MS', 3000),
  port: readNumber('PORT', 9783),
  bindAddress: process.env.BIND_ADDRESS || '127.0.0.1',
  statePath: process.env.STATE_PATH || '',
  scanTimeoutMs: readNumber('SCAN_TIMEOUT_MS', 2500),
  passiveScan: readBoolean('PASSIVE_SCAN', true),
  logFilePath: process.env.LOG_FILE_PATH === undefined
    ? '/var/log/switchbox-temp.log'
    : process.env.LOG_FILE_PATH,
  logRotateSizeBytes: readNumber('LOG_ROTATE_SIZE_BYTES', 4 * 1024 * 1024),
  historyLimit: readNumber('HISTORY_LIMIT', 240),
  historyQueryLimit: readNumber('HISTORY_QUERY_LIMIT', 5000),
  databasePath: process.env.DATABASE_PATH === undefined
    ? path.join('data', 'switchbox-temp.sqlite')
    : process.env.DATABASE_PATH
}

const maxScanTimeoutMs = Math.max(500, config.scanIntervalMs - 200)
if (config.scanTimeoutMs > maxScanTimeoutMs) {
  config.scanTimeoutMs = maxScanTimeoutMs
  debugLog('scan_timeout_clamped', {
    scanTimeoutMs: config.scanTimeoutMs,
    scanIntervalMs: config.scanIntervalMs
  })
}

let logFileEnabled = Boolean(config.logFilePath)
let currentLogFilePath = ''
let currentLogFileSize = 0

function logFileStartTime() {
  return nowIso().replace(/[:.-]/g, '').slice(0, 15)
}

function buildLogFilePath() {
  const dir = path.dirname(config.logFilePath)
  const ext = path.extname(config.logFilePath)
  const base = path.basename(config.logFilePath, ext)
  return path.join(dir, `${base}-${logFileStartTime()}${ext}`)
}

async function rotateLogFile() {
  if (!config.logFilePath) {
    logFileEnabled = false
    return
  }

  currentLogFilePath = buildLogFilePath()
  currentLogFileSize = 0

  try {
    await fs.mkdir(path.dirname(currentLogFilePath), { recursive: true })
    await fs.writeFile(currentLogFilePath, '', { flag: 'a', encoding: 'utf8' })
  } catch (error) {
    logFileEnabled = false
    process.stderr.write(
      JSON.stringify({
        time: nowIso(),
        event: 'log_file_rotation_failed',
        error: error instanceof Error ? error.message : String(error),
        path: currentLogFilePath
      }) + '\n'
    )
  }
}

async function setupLogFile() {
  if (!config.logFilePath) {
    logFileEnabled = false
    return
  }

  try {
    await fs.mkdir(path.dirname(config.logFilePath), { recursive: true })
    await rotateLogFile()
  } catch (error) {
    logFileEnabled = false
    process.stderr.write(
      JSON.stringify({
        time: nowIso(),
        event: 'log_file_setup_failed',
        error: error instanceof Error ? error.message : String(error),
        path: config.logFilePath
      }) + '\n'
    )
  }
}

async function appendLogLine(line) {
  if (!logFileEnabled || !currentLogFilePath) {
    return
  }

  const lineLength = Buffer.byteLength(`${line}\n`, 'utf8')
  if (currentLogFileSize + lineLength >= config.logRotateSizeBytes) {
    await rotateLogFile()
  }

  try {
    await fs.appendFile(currentLogFilePath, `${line}\n`, 'utf8')
    currentLogFileSize += lineLength
  } catch (error) {
    logFileEnabled = false
    process.stderr.write(
      JSON.stringify({
        time: nowIso(),
        event: 'log_file_write_failed',
        error: error instanceof Error ? error.message : String(error),
        path: currentLogFilePath
      }) + '\n'
    )
  }
}

if (!config.deviceId) {
  throw new Error('Set SWITCHBOT_DEVICE_ID or MAC_ADDRESS')
}

// Normalize device ID (remove colons if present)
const targetAddress = cleanAddress(config.deviceId)

function configurePassiveScan() {
  if (!config.passiveScan) {
    return false
  }

  const hci = noble._bindings?._gap?._hci
  if (!hci || typeof hci.setScanParameters !== 'function') {
    log('passive_scan_not_supported', { passiveScan: config.passiveScan })
    return false
  }

  hci.setScanParameters = function (interval = 0x0012, window = 0x0012) {
    const cmd = Buffer.alloc(this._isExtended ? 17 : 11)

    // header
    cmd.writeUInt8(HCI_COMMAND_PKT, 0)
    cmd.writeUInt16LE(
      this._isExtended ? LE_SET_EXTENDED_SCAN_PARAMETERS_CMD : LE_SET_SCAN_PARAMETERS_CMD,
      1
    )

    if (this._isExtended) {
      cmd.writeUInt8(0x00, 4) // own address type: 0 -> public, 1 -> random
      cmd.writeUInt8(0x00, 5) // filter: 0 -> all event types
      cmd.writeUInt8(0x05, 6) // phy: LE 1M + LE CODED
      cmd.writeUInt8(0x00, 7) // type: 0 -> passive, 1 -> active
      cmd.writeUInt16LE(interval, 8)
      cmd.writeUInt16LE(window, 10)
      cmd.writeUInt8(0x00, 12) // type: 0 -> passive, 1 -> active
      cmd.writeUInt16LE(interval, 13)
      cmd.writeUInt16LE(window, 15)
    } else {
      cmd.writeUInt8(0x00, 4) // type: 0 -> passive, 1 -> active
      cmd.writeUInt16LE(interval, 5)
      cmd.writeUInt16LE(window, 7)
      cmd.writeUInt8(0x00, 9) // own address type: 0 -> public, 1 -> random
      cmd.writeUInt8(0x00, 10) // filter: 0 -> all event types
    }

    this._socket.write(cmd)
  }

  log('passive_scan_enabled', { passiveScan: config.passiveScan })
  return true
}

await setupLogFile()
await configurePassiveScan()

async function waitForBleReady(maxAttempts = 3) {
  debugLog('ble_state_check', { state: noble.state })

  if (noble.state === 'poweredOn') {
    return
  }

  for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {
    debugLog('ble_waiting_for_power', { attempt, maxAttempts })

    const state = await new Promise((resolve) => {
      const timeout = setTimeout(() => {
        noble.removeListener('stateChange', onStateChange)
        resolve(noble.state)
      }, 5000)

      function onStateChange(newState) {
        clearTimeout(timeout)
        noble.removeListener('stateChange', onStateChange)
        resolve(newState)
      }

      noble.on('stateChange', onStateChange)
    })

    debugLog('ble_state_changed', { state })

    if (state === 'poweredOn') {
      return
    }

    if (attempt < maxAttempts) {
      await new Promise(r => setTimeout(r, 1000))
    }
  }

  throw new Error(`BLE adapter not ready, current state=${noble.state}`)
}

async function scanForDevice() {
  try {
    await waitForBleReady()
  } catch (error) {
    debugLog('ble_ready_check_failed', { error: error instanceof Error ? error.message : String(error) })
    throw error
  }

  let discoveredReading = null

  const scanPromise = new Promise((resolve) => {
    const timeout = setTimeout(() => {
      noble.removeListener('discover', onDiscover)
      debugLog('ble_scan_timeout', { targetAddress })
      resolve(discoveredReading)
    }, config.scanTimeoutMs)

    function onDiscover(peripheral) {
      const address = cleanAddress(peripheral.address || peripheral.id)

      if (address !== targetAddress) {
        return
      }

      const manufacturerData = peripheral.advertisement?.manufacturerData
      if (!Buffer.isBuffer(manufacturerData) || manufacturerData.length < 6) {
        return
      }

      const companyId = manufacturerData.slice(0, 2).toString('hex')
      if (companyId !== '0969' && companyId !== '6909') {
        return
      }

      const payload = manufacturerData.slice(8)
      const reading = parseSwitchBotData(payload)

      if (!reading) {
        debugLog('ble_parse_failed', {
          address: peripheral.address || peripheral.id,
          companyId,
          manufacturerDataHex: manufacturerData.toString('hex')
        })
        return
      }

      discoveredReading = {
        address,
        temperature: reading.temperature,
        humidity: reading.humidity,
        rssi: peripheral.rssi ?? null,
        discoveredAt: new Date().toISOString()
      }

      debugLog('ble_device_found', discoveredReading)
      clearTimeout(timeout)
      noble.removeListener('discover', onDiscover)
      resolve(discoveredReading)
    }

    noble.on('discover', onDiscover)
  })

  try {
    await noble.startScanningAsync([], true)
    debugLog('ble_scan_started', { targetAddress })
    return await scanPromise
  } finally {
    try {
      await noble.stopScanningAsync()
    } catch {}
  }
}

const state = {
  status: 'starting',
  target: {
    deviceId: targetAddress
  },
  device: null,
  lastDiscoveryAt: null,
  lastSuccessAt: null,
  lastFailureAt: null,
  lastError: null,
  reading: null,
  history: [],
  scanStats: {
    scansInWindow: 0,
    successfulScans: 0,
    failedScans: 0
  }
}

let database = null
let insertReadingStatement = null
let insertGapStatement = null

// Accumulator for readings during the 30-second window
const readingAccumulator = {
  readings: [],
  startedAt: null
}

let pollTimer = null
let scanTimer = null
let stopping = false
let scanInFlight = false

function nowIso() {
  return new Date().toISOString()
}

function log(event, extra = {}) {
  const payload = {
    time: nowIso(),
    event,
    ...extra
  }

  const line = JSON.stringify(payload)
  console.log(line)
  void appendLogLine(line)
}

function debugEnabled() {
  return readBoolean('POLL_DEBUG', false)
}

function debugLog(event, extra = {}) {
  if (!debugEnabled()) {
    return
  }

  log(event, extra)
}

async function setupDatabase() {
  if (!config.databasePath) {
    log('database_disabled')
    return
  }

  let DatabaseSync
  try {
    ;({ DatabaseSync } = await import('node:sqlite'))
  } catch (error) {
    log('database_unavailable', {
      path: config.databasePath,
      error: error instanceof Error ? error.message : String(error)
    })
    return
  }

  try {
    await fs.mkdir(path.dirname(config.databasePath), { recursive: true })
    database = new DatabaseSync(config.databasePath)
    database.exec(`
      CREATE TABLE IF NOT EXISTS readings (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        time TEXT NOT NULL,
        temperature_c REAL NOT NULL,
        humidity_pct REAL NOT NULL,
        rssi REAL,
        scans_in_window INTEGER NOT NULL
      );
      CREATE INDEX IF NOT EXISTS idx_readings_time ON readings(time);
      CREATE TABLE IF NOT EXISTS reading_gaps (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        time TEXT NOT NULL,
        error TEXT NOT NULL,
        scans_attempted INTEGER NOT NULL,
        successful_scans INTEGER NOT NULL,
        failed_scans INTEGER NOT NULL
      );
      CREATE INDEX IF NOT EXISTS idx_reading_gaps_time ON reading_gaps(time);
    `)

    insertReadingStatement = database.prepare(`
      INSERT INTO readings (time, temperature_c, humidity_pct, rssi, scans_in_window)
      VALUES (?, ?, ?, ?, ?)
    `)
    insertGapStatement = database.prepare(`
      INSERT INTO reading_gaps (time, error, scans_attempted, successful_scans, failed_scans)
      VALUES (?, ?, ?, ?, ?)
    `)

    state.history = readRecentHistory(config.historyLimit)

    log('database_ready', {
      path: config.databasePath,
      loadedHistoryPoints: state.history.length
    })
  } catch (error) {
    database = null
    insertReadingStatement = null
    insertGapStatement = null
    log('database_setup_failed', {
      path: config.databasePath,
      error: error instanceof Error ? error.message : String(error)
    })
  }
}

await setupDatabase()

function normalizeHistoryRow(row) {
  return {
    time: row.time,
    temperatureC: row.temperature_c,
    humidityPct: row.humidity_pct,
    rssi: row.rssi,
    scansInWindow: row.scans_in_window,
    status: 'ok'
  }
}

function normalizeGapRow(row) {
  return {
    time: row.time,
    temperatureC: null,
    humidityPct: null,
    rssi: null,
    scansInWindow: row.scans_attempted,
    status: 'missing',
    error: row.error,
    scanStats: {
      scansAttempted: row.scans_attempted,
      successfulScans: row.successful_scans,
      failedScans: row.failed_scans
    }
  }
}

function historySort(a, b) {
  return String(a.time).localeCompare(String(b.time))
}

function readRecentHistory(limit) {
  if (!database) {
    return []
  }

  const readingRows = database.prepare(`
    SELECT time, temperature_c, humidity_pct, rssi, scans_in_window
    FROM (
      SELECT time, temperature_c, humidity_pct, rssi, scans_in_window
      FROM readings
      ORDER BY time DESC
      LIMIT ?
    )
    ORDER BY time ASC
  `).all(limit).map(normalizeHistoryRow)

  const gapRows = database.prepare(`
    SELECT time, error, scans_attempted, successful_scans, failed_scans
    FROM (
      SELECT time, error, scans_attempted, successful_scans, failed_scans
      FROM reading_gaps
      ORDER BY time DESC
      LIMIT ?
    )
    ORDER BY time ASC
  `).all(limit).map(normalizeGapRow)

  return [...readingRows, ...gapRows].sort(historySort).slice(-limit)
}

function readHistoryRange({ from, to, limit }) {
  if (!database) {
    return []
  }

  const filters = []
  const params = []

  if (from) {
    filters.push('time >= ?')
    params.push(from)
  }

  if (to) {
    filters.push('time <= ?')
    params.push(to)
  }

  const where = filters.length ? `WHERE ${filters.join(' AND ')}` : ''
  const readingRows = database.prepare(`
    SELECT time, temperature_c, humidity_pct, rssi, scans_in_window
    FROM (
      SELECT time, temperature_c, humidity_pct, rssi, scans_in_window
      FROM readings
      ${where}
      ORDER BY time DESC
      LIMIT ?
    )
    ORDER BY time ASC
  `).all(...params, limit).map(normalizeHistoryRow)

  const gapRows = database.prepare(`
    SELECT time, error, scans_attempted, successful_scans, failed_scans
    FROM (
      SELECT time, error, scans_attempted, successful_scans, failed_scans
      FROM reading_gaps
      ${where}
      ORDER BY time DESC
      LIMIT ?
    )
    ORDER BY time ASC
  `).all(...params, limit).map(normalizeGapRow)

  return [...readingRows, ...gapRows].sort(historySort).slice(-limit)
}

function readDateQueryParam(searchParams, name) {
  const raw = searchParams.get(name)
  if (!raw) {
    return null
  }

  const date = new Date(raw)
  if (Number.isNaN(date.getTime())) {
    throw new Error(`${name} must be a valid date`)
  }

  return date.toISOString()
}

function readLimitQueryParam(searchParams) {
  const raw = searchParams.get('limit')
  if (!raw) {
    return config.historyQueryLimit
  }

  const value = Number(raw)
  if (!Number.isInteger(value) || value < 1) {
    throw new Error('limit must be a positive integer')
  }

  return Math.min(value, config.historyQueryLimit)
}

function queryHistory(searchParams) {
  const from = readDateQueryParam(searchParams, 'from')
  const to = readDateQueryParam(searchParams, 'to')
  const limit = readLimitQueryParam(searchParams)

  if (from && to && from > to) {
    throw new Error('from must be before to')
  }

  if (database) {
    const readings = readHistoryRange({ from, to, limit })

    return {
      source: 'sqlite',
      from,
      to,
      limit,
      count: readings.length,
      readings
    }
  }

  const readings = state.history
    .filter((item) => (!from || item.time >= from) && (!to || item.time <= to))
    .slice(-limit)

  return {
    source: 'memory',
    from,
    to,
    limit,
    count: readings.length,
    readings
  }
}

async function persistState() {
  if (!config.statePath) {
    return
  }

  await fs.writeFile(config.statePath, `${JSON.stringify(state, null, 2)}\n`, 'utf8')
}

function calculateAverage(readings) {
  if (readings.length === 0) {
    return null
  }

  const sum = readings.reduce((acc, reading) => ({
    temperature: acc.temperature + reading.temperature,
    humidity: acc.humidity + reading.humidity,
    rssi: acc.rssi + (reading.rssi ?? 0)
  }), { temperature: 0, humidity: 0, rssi: 0 })

  const avg = {
    temperature: sum.temperature / readings.length,
    humidity: sum.humidity / readings.length,
    rssi: sum.rssi / readings.length
  }

  return avg
}

function appendHistoryPoint(reading, scannedCount) {
  const point = {
    time: nowIso(),
    temperatureC: reading.temperature,
    humidityPct: reading.humidity,
    rssi: reading.rssi,
    scansInWindow: scannedCount
  }

  state.history.push(point)

  if (state.history.length > config.historyLimit) {
    state.history.splice(0, state.history.length - config.historyLimit)
  }

  if (insertReadingStatement) {
    try {
      insertReadingStatement.run(
        point.time,
        point.temperatureC,
        point.humidityPct,
        point.rssi,
        point.scansInWindow
      )
    } catch (error) {
      log('database_insert_failed', {
        error: error instanceof Error ? error.message : String(error)
      })
    }
  }
}

function appendMissingHistoryPoint(error) {
  const point = {
    time: nowIso(),
    temperatureC: null,
    humidityPct: null,
    rssi: null,
    scansInWindow: state.scanStats.scansInWindow,
    status: 'missing',
    error,
    scanStats: {
      scansAttempted: state.scanStats.scansInWindow,
      successfulScans: state.scanStats.successfulScans,
      failedScans: state.scanStats.failedScans
    }
  }

  state.history.push(point)

  if (state.history.length > config.historyLimit) {
    state.history.splice(0, state.history.length - config.historyLimit)
  }

  if (insertGapStatement) {
    try {
      insertGapStatement.run(
        point.time,
        point.error,
        point.scanStats.scansAttempted,
        point.scanStats.successfulScans,
        point.scanStats.failedScans
      )
    } catch (insertError) {
      log('database_gap_insert_failed', {
        error: insertError instanceof Error ? insertError.message : String(insertError)
      })
    }
  }
}

async function performScan() {
  if (scanInFlight || stopping) {
    return
  }

  scanInFlight = true
  state.scanStats.scansInWindow++

  try {
    const reading = await scanForDevice()

    if (reading) {
      readingAccumulator.readings.push(reading)
      state.device = {
        address: reading.address
      }
      state.lastDiscoveryAt = nowIso()
      state.scanStats.successfulScans++
      debugLog('scan_successful', {
        temperature: reading.temperature,
        humidity: reading.humidity,
        rssi: reading.rssi,
        accumulatedCount: readingAccumulator.readings.length
      })
    } else {
      state.lastFailureAt = nowIso()
      state.scanStats.failedScans++
      debugLog('scan_not_found', { reason: 'device_not_found' })
    }
  } catch (error) {
    state.lastFailureAt = nowIso()
    state.lastError = error instanceof Error ? error.message : String(error)
    state.scanStats.failedScans++
    debugLog('scan_error', { error: state.lastError })
  } finally {
    scanInFlight = false
  }
}

async function logAveragedReading() {
  if (stopping) {
    return
  }

  if (readingAccumulator.readings.length === 0) {
    state.status = 'error'
    state.lastFailureAt = nowIso()
    state.lastError = 'No successful scans in this window'
    appendMissingHistoryPoint(state.lastError)
    await persistState()
    log('log_window', {
      scansAttempted: state.scanStats.scansInWindow,
      successfulScans: state.scanStats.successfulScans,
      failedScans: state.scanStats.failedScans,
      error: state.lastError
    })
    // Reset stats
    state.scanStats.scansInWindow = 0
    state.scanStats.successfulScans = 0
    state.scanStats.failedScans = 0
    return
  }

  const average = calculateAverage(readingAccumulator.readings)

  state.status = 'ok'
  state.lastSuccessAt = nowIso()
  state.lastError = null
  state.reading = {
    temperatureC: average.temperature,
    humidityPct: average.humidity,
    rssi: average.rssi
  }
  appendHistoryPoint(average, readingAccumulator.readings.length)

  await persistState()

  log('sensor_reading', {
    device: state.device,
    temperatureC: average.temperature,
    humidityPct: average.humidity,
    rssi: average.rssi,
    scansInWindow: readingAccumulator.readings.length,
    windowStats: {
      scansAttempted: state.scanStats.scansInWindow,
      successfulScans: state.scanStats.successfulScans,
      failedScans: state.scanStats.failedScans
    }
  })

  // Reset accumulator for next window
  readingAccumulator.readings = []
  readingAccumulator.startedAt = null
  state.scanStats.scansInWindow = 0
  state.scanStats.successfulScans = 0
  state.scanStats.failedScans = 0
}

function metricsBody() {
  const lines = [
    '# HELP switchbox_up Whether the SwitchBot polling loop is healthy.',
    '# TYPE switchbox_up gauge',
    `switchbox_up ${state.status === 'ok' ? 1 : 0}`
  ]

  if (state.reading) {
    lines.push('# HELP switchbox_temperature_celsius Last reported temperature in Celsius.')
    lines.push('# TYPE switchbox_temperature_celsius gauge')
    lines.push(`switchbox_temperature_celsius ${state.reading.temperatureC ?? 'NaN'}`)
    lines.push('# HELP switchbox_humidity_percent Last reported humidity percentage.')
    lines.push('# TYPE switchbox_humidity_percent gauge')
    lines.push(`switchbox_humidity_percent ${state.reading.humidityPct ?? 'NaN'}`)
    if (state.reading.rssi !== null && state.reading.rssi !== undefined) {
      lines.push('# HELP switchbox_rssi_dbm Last reported RSSI in dBm.')
      lines.push('# TYPE switchbox_rssi_dbm gauge')
      lines.push(`switchbox_rssi_dbm ${state.reading.rssi}`)
    }
  }

  return `${lines.join('\n')}\n`
}

const dashboardPath = new URL('../public/dashboard.html', import.meta.url)
let cachedDashboard = null

async function dashboardBody() {
  if (cachedDashboard !== null) {
    return cachedDashboard
  }

  cachedDashboard = await fs.readFile(dashboardPath, 'utf8')
  return cachedDashboard
}

function createServer() {
  return http.createServer(async (req, res) => {
    if (!req.url) {
      res.writeHead(400)
      res.end('missing url\n')
      return
    }

    const requestUrl = new URL(req.url, `http://${req.headers.host || '127.0.0.1'}`)
    const { pathname } = requestUrl

    if (pathname === '/' || pathname === '/dashboard') {
      try {
        const body = await dashboardBody()
        res.writeHead(200, {
          'content-type': 'text/html; charset=utf-8',
          'cache-control': 'no-cache'
        })
        res.end(body)
      } catch (error) {
        res.writeHead(500, { 'content-type': 'text/plain; charset=utf-8' })
        res.end(`dashboard unavailable: ${error instanceof Error ? error.message : String(error)}\n`)
      }
      return
    }

    if (pathname === '/healthz') {
      const healthy = state.status === 'ok'
      res.writeHead(healthy ? 200 : 503, { 'content-type': 'application/json' })
      res.end(`${JSON.stringify({ status: state.status, lastSuccessAt: state.lastSuccessAt })}\n`)
      return
    }

    if (pathname === '/metrics') {
      res.writeHead(200, { 'content-type': 'text/plain; version=0.0.4' })
      res.end(metricsBody())
      return
    }

    if (pathname === '/state') {
      res.writeHead(200, { 'content-type': 'application/json' })
      res.end(`${JSON.stringify(state, null, 2)}\n`)
      return
    }

    if (pathname === '/history') {
      try {
        const body = queryHistory(requestUrl.searchParams)
        res.writeHead(200, {
          'content-type': 'application/json',
          'cache-control': 'no-store'
        })
        res.end(`${JSON.stringify(body, null, 2)}\n`)
      } catch (error) {
        res.writeHead(400, { 'content-type': 'application/json' })
        res.end(`${JSON.stringify({
          error: error instanceof Error ? error.message : String(error)
        })}\n`)
      }
      return
    }

    res.writeHead(404, { 'content-type': 'text/plain' })
    res.end('not found\n')
  })
}

async function shutdown(server, signal) {
  if (stopping) {
    return
  }

  stopping = true
  state.status = 'stopping'
  log('shutdown_started', { signal })

  if (scanTimer) {
    clearInterval(scanTimer)
  }

  if (pollTimer) {
    clearInterval(pollTimer)
  }

  try {
    await noble.stopScanningAsync()
  } catch {}

  try {
    database?.close()
  } catch {}

  server.close()
  log('shutdown_completed', { signal })
}

const server = createServer()

server.listen(config.port, config.bindAddress, () => {
  log('http_listening', {
    bindAddress: config.bindAddress,
    port: config.port,
    pollIntervalMs: config.pollIntervalMs,
    scanIntervalMs: config.scanIntervalMs,
    scanTimeoutMs: config.scanTimeoutMs,
    passiveScan: config.passiveScan,
    targetAddress
  })
})

// Start continuous scan loop (every 3 seconds)
scanTimer = setInterval(() => {
  void performScan()
}, config.scanIntervalMs)

// Start averaging/logging loop (every 30 seconds)
pollTimer = setInterval(() => {
  void logAveragedReading()
}, config.pollIntervalMs)

// Perform initial scan
void performScan()

for (const signal of ['SIGINT', 'SIGTERM']) {
  process.on(signal, () => {
    void shutdown(server, signal).finally(() => process.exit(0))
  })
}
