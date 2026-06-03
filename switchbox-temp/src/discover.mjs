import process from 'node:process'
import noble from '@stoprocent/noble'

const scanDurationMs = Number(process.env.SCAN_DURATION_MS || 15000)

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

  const devices = new Map()

  noble.on('discover', (peripheral) => {
    const address = cleanAddress(peripheral.address || peripheral.id)

    if (devices.has(address)) {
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
      return
    }

    devices.set(address, {
      address: peripheral.address || peripheral.id,
      cleanAddress: address,
      companyId,
      temperature: reading.temperature,
      humidity: reading.humidity,
      rssi: peripheral.rssi ?? null,
      discoveredAt: new Date().toISOString()
    })
  })

  await noble.startScanningAsync([], true)
  console.log(`Scanning for SwitchBot devices for ${scanDurationMs} ms...`)

  await new Promise((resolve) => setTimeout(resolve, scanDurationMs))
  await noble.stopScanningAsync()

  const deviceList = Array.from(devices.values())
  console.log(JSON.stringify({
    discoveredAt: new Date().toISOString(),
    count: deviceList.length,
    devices: deviceList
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
