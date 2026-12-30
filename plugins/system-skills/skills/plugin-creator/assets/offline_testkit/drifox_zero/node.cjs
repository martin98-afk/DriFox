// 单代 Zero JSONL 会话。宿主单独信任指定版本的纯函数，普通 stdio 授权不允许进程内执行。
'use strict'
const fs = require('node:fs')
const path = require('node:path')
const { createHash } = require('node:crypto')
const { createInterface } = require('node:readline')
const { stripTypeScriptTypes } = require('node:module')

async function compile(root, grant, route) {
  if (
    !grant ||
    grant.file !== route.file ||
    grant.sha256 !== route.sha256 ||
    (grant.outcome ?? false) !== route.outcome ||
    !Array.isArray(grant.chain) ||
    !Array.isArray(route.chain) ||
    grant.chain.length !== route.chain.length ||
    !grant.chain.every((id, i) => id === route.chain[i])
  )
    return
  const match = /^service\.([A-Za-z0-9][A-Za-z0-9_.-]*):([a-z][a-z0-9_]*)$/.exec(grant.chain.at(-1))
  if (!match || !/^[\w-]+\.(mjs|mts)$/.test(grant.file)) return
  const file = path.join(fs.realpathSync(root), match[1], 'services', grant.file)
  if (fs.realpathSync(file) !== file) return
  const stat = fs.lstatSync(file)
  if (!stat.isFile() || stat.nlink !== 1 || stat.size > 2 * 1024 * 1024) return
  const bytes = fs.readFileSync(file)
  if (createHash('sha256').update(bytes).digest('hex') !== grant.sha256) return
  // 从刚核对过的同一份字节加载。模块必须独立、同步、无状态且不访问宿主。
  const source = grant.file.endsWith('.mts') ? stripTypeScriptTypes(bytes.toString('utf8')) : bytes
  const mod = await import('data:text/javascript;base64,' + Buffer.from(source).toString('base64'))
  const invoke = mod[match[2]]
  if (typeof invoke !== 'function' || invoke.constructor.name !== 'Function') return
  if (!route.outcome) return invoke
  return (payload) => {
    try {
      return { success: true, value: invoke(payload) }
    } catch {
      return { success: false, error: 'ServiceError' }
    }
  }
}

function connect(child, { root, grants = {}, onErrorLine, onFallback } = {}) {
  let ended = false,
    revoked = false,
    handshake
  const queue = []
  const local = new Map()
  function revoke() {
    revoked = true
    local.clear()
  }
  function close(reason) {
    ended = true
    revoke()
    for (const entry of queue.splice(0)) entry.reject(reason)
  }
  async function bind(routes) {
    if (revoked || !Array.isArray(routes)) return
    for (const route of routes) {
      if (revoked || !Object.hasOwn(grants, route.operation)) continue
      try {
        const fn = await compile(root, grants[route.operation], route)
        if (fn && !revoked) local.set(route.operation, fn)
        else onFallback?.(route.operation)
      } catch (err) {
        onFallback?.(route.operation, err)
      }
    }
  }
  child.once('error', close)
  child.once('exit', revoke)
  child.once('close', () => close(Error('Zero 服务已退出')))
  child.stdin.on('error', close)
  createInterface({ input: child.stderr }).on('line', (line) => onErrorLine?.(line))
  createInterface({ input: child.stdout }).on('line', (line) => {
    let report
    try {
      report = JSON.parse(line)
    } catch (err) {
      close(err)
      return
    }
    if (report.zero === 'bindings') {
      handshake ??= bind(report.routes)
      return
    }
    if (report.zero === 'revoke') {
      revoke()
      return
    }
    const item = queue.shift()
    if (!item) return
    if (!report.ok) item.reject(Error(report.hint || report.stage + ' / ' + report.error))
    else if (handshake) {
      // 首个请求可在冷启动时先经 stdio 执行。向调用者返回之前完成本代授权核对。
      item.resolve(handshake.then(() => report.result))
    } else item.resolve(report.result)
  })
  function remote(args) {
    return new Promise((resolve, reject) => {
      const line = JSON.stringify(args)
      if (Buffer.byteLength(line) > 4194304) throw Error('Zero 消息超过 4 MiB')
      queue.push({ resolve, reject })
      child.stdin.write(line + '\n')
    })
  }
  return {
    call(operation, payload) {
      if (ended) return Promise.reject(Error('Zero 会话已关闭'))
      // 有未返回的远程调用时沿用队列顺序。已经执行的操作即使失败也不做第二次派发。
      if (arguments.length === 2 && !queue.length) {
        const fn = local.get(operation)
        if (fn) {
          try {
            return Promise.resolve(fn(payload))
          } catch (err) {
            return Promise.reject(err)
          }
        }
      }
      return remote(Array.from(arguments))
    },
    localRoutes: () => Array.from(local.keys()),
    revoke,
    end() {
      ended = true
      revoke()
      child.stdin.end()
    },
    cancel(reason = Error('Zero 会话已取消')) {
      if (ended) return
      close(reason)
      if (child.pid && child.exitCode === null && child.signalCode === null) child.kill()
    },
  }
}

module.exports = { connect }
