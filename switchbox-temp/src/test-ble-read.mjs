import process from 'node:process'
import noble from '@stoprocent/noble'

const targetAddress = (process.env.TARGET_ADDRESS || '').toLowerCase().replace(/:/g, '')
const hubAddress = (process.env.HUB_ADDRESS || '').toLowerCase().replace(/:/g, '')
const scanDurationMs = Number(process.env.SCAN_DURATION_MS || 15000)
const oneShot = ['1', 'true', 'yes', 'on'].includes((process.env.ONE_SHOT || '').toLowerCase())
const debug = ['1', 'true', 'yes', 'on'].includes((process.env.DEBUG || '').toLowerCase())

function toHex(value) {
  if (!Buffer.isBuffer(value)) {
    return null
  }
  return value.toString('hex')
}

function cleanAddress(address) {
  return String(address || '').toLowerCase().replace(/:/g, '')
}

function isTargetAddress(address) {
  if (!targetAddress) {
    return true
  }
  return cleanAddress(address) === targetAddress
}

function parseSwitchBotData(data, isHub) {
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

async function waitForPoweredOn() {
  console.log('initial noble.state =', noble.state)

  if (noble.state === 'poweredOn') {
    return
  }

  const attempts = 3
  const attemptTimeoutMs = 10000

  for (let attempt = 1; attempt <= attempts; attempt += 1) {
    console.log(`waiting for BLE adapter poweredOn (attempt ${attempt}/${attempts})`)

    const state = await new Promise((resolve) => {
      const timeout = setTimeout(() => {
        noble.removeListener('stateChange', onStateChange)
        resolve(noble.state)
      }, attemptTimeoutMs)

      function onStateChange(state) {
        clearTimeout(timeout)
        noble.removeListener('stateChange', onStateChange)
        resolve(state)
      }

      noble.on('stateChange', onStateChange)
    })

    console.log('noble.stateChange ->', state)

    if (state === 'poweredOn') {
      return
    }

    if (attempt < attempts) {
      console.log(`BLE adapter not ready yet, current state=${state}, retrying...`)
    }
  }

  throw new Error(`BLE adapter not ready, current state=${noble.state}`)
}

async function main() {
  await waitForPoweredOn()

  const seen = new Map()
  let matched = false

  noble.on('discover', (peripheral) => {
    const address = cleanAddress(peripheral.address || peripheral.id)
    if (!isTargetAddress(address)) {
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
    const isHub = Boolean(hubAddress && address === hubAddress)
    const reading = parseSwitchBotData(payload, isHub)

    if (!reading) {
      if (debug) {
        console.log(JSON.stringify({
          level: 'debug',
          message: 'failed to parse SwitchBot payload',
          address: peripheral.address || peripheral.id,
          companyId,
          isHub,
          manufacturerDataHex: manufacturerData.toString('hex'),
          payloadHex: payload.toString('hex')
        }, null, 2))
      }
      return
    }

    if (debug && (reading.temperature > 60 || reading.temperature < -40 || reading.humidity > 100)) {
      console.warn(JSON.stringify({
        level: 'warn',
        message: 'out-of-range SwitchBot reading',
        address: peripheral.address || peripheral.id,
        companyId,
        isHub,
        temperature: reading.temperature,
        humidity: reading.humidity,
        manufacturerDataHex: manufacturerData.toString('hex'),
        payloadHex: payload.toString('hex')
      }, null, 2))
    }

    const record = {
      address: peripheral.address || peripheral.id,
      isHub,
      companyId,
      temperature: reading.temperature,
      humidity: reading.humidity,
      rssi: peripheral.rssi ?? null,
      scannedAt: new Date().toISOString()
    }

    seen.set(address, record)
    matched = true
    console.log(JSON.stringify(record, null, 2))

    if (oneShot) {
      noble.stopScanningAsync().catch(() => {})
    }
  })

  await noble.startScanningAsync([], true)
  console.log(`Scanning${targetAddress ? ` for ${targetAddress}` : ''} for ${scanDurationMs} ms...`)

  await new Promise((resolve) => setTimeout(resolve, scanDurationMs))
  await noble.stopScanningAsync()

  if (!matched) {
    console.log('No matching SwitchBot BLE readings were received.')
  }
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
