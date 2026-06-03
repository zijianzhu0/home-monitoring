import fs from 'node:fs/promises'
import path from 'node:path'
import { spawnSync } from 'node:child_process'
import process from 'node:process'
import { fileURLToPath } from 'node:url'

const __filename = fileURLToPath(import.meta.url)
const __dirname = path.dirname(__filename)
const rootDir = path.resolve(__dirname)
const sampleServicePath = path.join(rootDir, 'systemd', 'switchbox-temp.service')
const defaultBinDir = '/usr/local/bin'
const defaultServiceName = 'switchbox-temp.service'

function parseArgs(argv) {
  const args = { command: null, options: {}, flags: {} }
  const positional = []

  for (let i = 2; i < argv.length; i += 1) {
    const token = argv[i]
    if (token.startsWith('--')) {
      const [name, value] = token.split('=', 2)
      if (value !== undefined) {
        args.options[name] = value
      } else if (name === '--no-start' || name === '--dry-run') {
        args.flags[name] = true
      } else {
        const next = argv[i + 1]
        if (next && !next.startsWith('-')) {
          args.options[name] = next
          i += 1
        } else {
          args.flags[name] = true
        }
      }
    } else if (!args.command) {
      args.command = token
    } else {
      positional.push(token)
    }
  }

  args.positional = positional
  return args
}

function formatDuration(ms) {
  if (ms < 1000) {
    return `${ms}ms`
  }
  return `${(ms / 1000).toFixed(1)}s`
}

function findOption(args, key, fallback) {
  if (Object.prototype.hasOwnProperty.call(args.options, key)) {
    return args.options[key]
  }
  return fallback
}

function hasFlag(args, key) {
  return Boolean(args.flags[key])
}

function requireRoot() {
  if (process.platform !== 'win32' && process.getuid && process.getuid() !== 0) {
    throw new Error('This command requires root privileges. Run with sudo.')
  }
}

async function pathExists(filePath) {
  try {
    await fs.access(filePath)
    return true
  } catch {
    return false
  }
}

function runCommand(command, args = []) {
  console.log(`> ${command} ${args.join(' ')}`)
  const result = spawnSync(command, args, { stdio: 'inherit' })
  if (result.error) {
    throw result.error
  }
  if (result.status !== 0) {
    throw new Error(`Command failed: ${command} ${args.join(' ')}`)
  }
}

async function writeServiceUnit(installDir, serviceName, dryRun) {
  if (!(await pathExists(sampleServicePath))) {
    throw new Error(`Sample service unit not found at ${sampleServicePath}`)
  }

  const targetPath = path.join('/etc/systemd/system', serviceName)
  const workingDirectory = installDir
  const execStart = `/usr/bin/env node ${path.join(installDir, 'src', 'index.mjs')}`

  let content = await fs.readFile(sampleServicePath, 'utf8')
  content = content
    .replace(/^WorkingDirectory=.*$/m, `WorkingDirectory=${workingDirectory}`)
    .replace(/^ExecStart=.*$/m, `ExecStart=${execStart}`)

  if (dryRun) {
    console.log(`[dry-run] would write service unit to ${targetPath}`)
    return targetPath
  }

  await fs.writeFile(targetPath, content, { mode: 0o644 })
  console.log(`Wrote service unit to ${targetPath}`)
  return targetPath
}

async function createScriptLinks(installDir, binDir, dryRun) {
  const scripts = [
    ['switchbox-temp', path.join(installDir, 'src', 'index.mjs')],
    ['switchbox-temp-discover', path.join(installDir, 'src', 'discover.mjs')],
    ['switchbox-temp-raw-scan', path.join(installDir, 'src', 'raw-scan.mjs')],
    ['switchbox-temp-test-ble-read', path.join(installDir, 'src', 'test-ble-read.mjs')]
  ]

  if (dryRun) {
    console.log(`[dry-run] would create symlinks in ${binDir}`)
  } else {
    await fs.mkdir(binDir, { recursive: true })
  }

  for (const [name, target] of scripts) {
    const linkPath = path.join(binDir, name)
    const linkValue = `/usr/bin/env node ${target}`

    if (dryRun) {
      console.log(`[dry-run] ${linkPath} -> ${linkValue}`)
      continue
    }

    try {
      const existing = await fs.readlink(linkPath).catch(() => null)
      if (existing === linkValue) {
        console.log(`Link already exists: ${linkPath}`)
        continue
      }
    } catch {
      // no-op
    }

    await fs.writeFile(linkPath, `#!/usr/bin/env bash\nexec ${linkValue} "$@"\n`, { mode: 0o755 })
    console.log(`Created wrapper script: ${linkPath}`)
  }
}

async function removeScriptLinks(binDir, dryRun) {
  const names = [
    'switchbox-temp',
    'switchbox-temp-discover',
    'switchbox-temp-raw-scan',
    'switchbox-temp-test-ble-read'
  ]

  for (const name of names) {
    const linkPath = path.join(binDir, name)
    if (dryRun) {
      console.log(`[dry-run] would remove ${linkPath}`)
      continue
    }

    if (!(await pathExists(linkPath))) {
      continue
    }

    await fs.unlink(linkPath)
    console.log(`Removed wrapper script: ${linkPath}`)
  }
}

async function installService(args) {
  requireRoot()
  const installDir = path.resolve(findOption(args, '--install-dir', rootDir))
  const serviceName = findOption(args, '--service-name', defaultServiceName)
  const dryRun = hasFlag(args, '--dry-run')
  const noStart = hasFlag(args, '--no-start')

  await writeServiceUnit(installDir, serviceName, dryRun)
  runCommand('systemctl', ['daemon-reload'])
  runCommand('systemctl', ['enable', serviceName])

  if (!noStart) {
    runCommand('systemctl', ['restart', serviceName])
  }

  console.log(`Installed service ${serviceName} for ${installDir}`)
}

async function uninstallService(args) {
  requireRoot()
  const serviceName = findOption(args, '--service-name', defaultServiceName)
  const dryRun = hasFlag(args, '--dry-run')

  if (!dryRun) {
    runCommand('systemctl', ['stop', serviceName])
    runCommand('systemctl', ['disable', serviceName])
  } else {
    console.log(`[dry-run] would stop and disable ${serviceName}`)
  }

  const targetPath = path.join('/etc/systemd/system', serviceName)
  if (dryRun) {
    console.log(`[dry-run] would remove ${targetPath}`)
  } else if (await pathExists(targetPath)) {
    await fs.rm(targetPath)
    console.log(`Removed service unit ${targetPath}`)
  }

  if (!dryRun) {
    runCommand('systemctl', ['daemon-reload'])
  }

  console.log(`Uninstalled service ${serviceName}`)
}

async function installScripts(args) {
  const installDir = path.resolve(findOption(args, '--install-dir', rootDir))
  const binDir = path.resolve(findOption(args, '--bin-dir', defaultBinDir))
  const dryRun = hasFlag(args, '--dry-run')

  if (dryRun) {
    console.log('[dry-run] would install CLI wrapper scripts')
  }

  await createScriptLinks(installDir, binDir, dryRun)
  console.log(`Installed wrapper scripts into ${binDir}`)
}

async function uninstallScripts(args) {
  const binDir = path.resolve(findOption(args, '--bin-dir', defaultBinDir))
  const dryRun = hasFlag(args, '--dry-run')

  if (dryRun) {
    console.log('[dry-run] would uninstall CLI wrapper scripts')
  }

  await removeScriptLinks(binDir, dryRun)
  console.log(`Uninstalled wrapper scripts from ${binDir}`)
}

async function installAll(args) {
  await installScripts(args)
  await installService(args)
}

async function uninstallAll(args) {
  await uninstallService(args)
  await uninstallScripts(args)
}

async function main() {
  const args = parseArgs(process.argv)
  if (!args.command || args.command === 'help' || args.command === '--help' || args.command === '-h') {
    console.log(`Usage: node manage.mjs <command> [options]

Commands:
  install             Install wrapper scripts and systemd service
  uninstall           Uninstall systemd service and wrapper scripts
  install-service     Install only the systemd service
  uninstall-service   Uninstall only the systemd service
  install-scripts     Install only wrapper scripts
  uninstall-scripts   Uninstall only wrapper scripts

Options:
  --install-dir <dir>  Directory containing this repository (default: current repository root)
  --bin-dir <dir>      Directory for wrapper scripts (default: /usr/local/bin)
  --service-name <name>  Systemd unit name (default: switchbox-temp.service)
  --no-start           Do not start/restart service after install
  --dry-run            Show what would happen without making changes
`)
    return
  }

  switch (args.command) {
    case 'install':
      await installAll(args)
      break
    case 'uninstall':
      await uninstallAll(args)
      break
    case 'install-service':
      await installService(args)
      break
    case 'uninstall-service':
      await uninstallService(args)
      break
    case 'install-scripts':
      await installScripts(args)
      break
    case 'uninstall-scripts':
      await uninstallScripts(args)
      break
    default:
      throw new Error(`Unknown command: ${args.command}`)
  }
}

main().catch((error) => {
  console.error('Error:', error instanceof Error ? error.message : String(error))
  process.exitCode = 1
})
