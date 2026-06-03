import process from 'node:process'

import noble from '@stoprocent/noble'

const targetAddress = (process.env.TARGET_ADDRESS || '').toLowerCase()
const durationMs = Number(process.env.SCAN_DURATION_MS || 15000)
const scanIntervalRaw = process.env.SCAN_INTERVAL_HEX || process.env.SCAN_INTERVAL
const scanWindowRaw = process.env.SCAN_WINDOW_HEX || process.env.SCAN_WINDOW
const maxEventsPerDevice = Number(process.env.MAX_EVENTS_PER_DEVICE || 100)

function toHex(value) {
  if (!value) {
    return null
  }

  if (Buffer.isBuffer(value)) {
    return value.toString('hex')
  }

  return String(value)
}

function parseScanUnit(value, fallback, label) {
  if (value === undefined || value === null || value === '') {
    return fallback
  }

  const normalized = String(value).trim().toLowerCase()
  const parsed = normalized.startsWith('0x')
    ? Number.parseInt(normalized, 16)
    : Number.parseInt(normalized, 10)

  if (!Number.isInteger(parsed) || parsed < 0x0004 || parsed > 0x4000) {
    throw new Error(`${label} must be an integer between 0x0004 and 0x4000`)
  }

  return parsed
}

function scanUnitsToMs(value) {
  return Number((value * 0.625).toFixed(3))
}

function formatHex16(value) {
  return `0x${value.toString(16).padStart(4, '0')}`
}

function normalizePeripheral(peripheral) {
  const advertisement = peripheral.advertisement || {}

  return {
    id: peripheral.id || null,
    address: peripheral.address || null,
    addressType: peripheral.addressType || null,
    connectable: peripheral.connectable ?? null,
    rssi: peripheral.rssi ?? null,
    localName: advertisement.localName || null,
    serviceUuids: advertisement.serviceUuids || [],
    serviceData: Array.isArray(advertisement.serviceData)
      ? advertisement.serviceData.map((item) => ({
          uuid: item.uuid || null,
          dataHex: toHex(item.data)
        }))
      : [],
    manufacturerDataHex: toHex(advertisement.manufacturerData),
    txPowerLevel: advertisement.txPowerLevel ?? null
  }
}

const seen = new Map()
const eventStats = new Map()
const configuredScanInterval = parseScanUnit(scanIntervalRaw, 0x0012, 'SCAN_INTERVAL')
const configuredScanWindow = parseScanUnit(scanWindowRaw, configuredScanInterval, 'SCAN_WINDOW')

if (configuredScanWindow > configuredScanInterval) {
  throw new Error('SCAN_WINDOW must be less than or equal to SCAN_INTERVAL')
}

function matchesTarget(peripheral) {
  if (!targetAddress) {
    return true
  }

  return (peripheral.address || '').toLowerCase() === targetAddress
}

async function waitForPoweredOn() {
  if (noble.state === 'poweredOn') {
    return
  }

  await new Promise((resolve, reject) => {
    const timeout = setTimeout(() => {
      reject(new Error(`BLE adapter not ready, current state=${noble.state}`))
    }, 10000)

    noble.once('stateChange', (state) => {
      clearTimeout(timeout)
      if (state === 'poweredOn') {
        resolve()
        return
      }

      reject(new Error(`BLE adapter not ready, current state=${state}`))
    })
  })
}

async function main() {
  await waitForPoweredOn()

  noble.on('discover', (peripheral) => {
    if (!matchesTarget(peripheral)) {
      return
    }

    const normalized = normalizePeripheral(peripheral)
    const key = normalized.address || normalized.id || `${seen.size}`
    seen.set(key, normalized)

    const now = Date.now()
    const entry = eventStats.get(key) || {
      firstSeenAtMs: now,
      lastSeenAtMs: null,
      eventCount: 0,
      intervalsMs: []
    }

    if (entry.lastSeenAtMs !== null) {
      const gapMs = now - entry.lastSeenAtMs
      if (entry.intervalsMs.length < maxEventsPerDevice) {
        entry.intervalsMs.push(gapMs)
      }
    }

    entry.eventCount += 1
    entry.lastSeenAtMs = now
    eventStats.set(key, entry)
  })

  const hci = noble?._bindings?._hci || noble?._hci || noble?._bindings?.hci || null
  if (hci && typeof hci.setScanParameters === 'function') {
    hci.setScanParameters(configuredScanInterval, configuredScanWindow)
  } else {
    console.warn(
      'BLE library does not expose hci.setScanParameters(); scanning will use adapter defaults.'
    )
  }

  await noble.startScanningAsync([], true)
  await new Promise((resolve) => setTimeout(resolve, durationMs))
  await noble.stopScanningAsync()

  const summaries = [...seen.entries()].map(([key, device]) => {
    const stats = eventStats.get(key) || {
      firstSeenAtMs: null,
      lastSeenAtMs: null,
      eventCount: 0,
      intervalsMs: []
    }
    const intervals = stats.intervalsMs
    const avgIntervalMs = intervals.length
      ? Number((intervals.reduce((sum, value) => sum + value, 0) / intervals.length).toFixed(2))
      : null

    return {
      ...device,
      eventCount: stats.eventCount,
      firstSeenAt: stats.firstSeenAtMs ? new Date(stats.firstSeenAtMs).toISOString() : null,
      lastSeenAt: stats.lastSeenAtMs ? new Date(stats.lastSeenAtMs).toISOString() : null,
      minObservedIntervalMs: intervals.length ? Math.min(...intervals) : null,
      avgObservedIntervalMs: avgIntervalMs,
      maxObservedIntervalMs: intervals.length ? Math.max(...intervals) : null,
      observedIntervalsMs: intervals
    }
  })

  console.log(JSON.stringify({
    scannedAt: new Date().toISOString(),
    durationMs,
    count: seen.size,
    scanParameters: {
      interval: {
        hex: formatHex16(configuredScanInterval),
        value: configuredScanInterval,
        milliseconds: scanUnitsToMs(configuredScanInterval)
      },
      window: {
        hex: formatHex16(configuredScanWindow),
        value: configuredScanWindow,
        milliseconds: scanUnitsToMs(configuredScanWindow)
      }
    },
    devices: summaries
  }, null, 2))
}

main()
  .catch((error) => {
    console.error(error instanceof Error ? error.message : String(error))
    process.exitCode = 1
  })
  .finally(async () => {
    try {
      await noble.stopScanningAsync()
    } catch {}
  })
