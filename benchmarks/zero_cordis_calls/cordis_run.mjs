import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { resolve } from 'node:path'
import { pathToFileURL } from 'node:url'
import { DEPS, OUTPUT, checkout, mount } from './cordis_app.mjs'

const external = createRequire(resolve(process.argv[2], 'package.json'))
const { Context } = await import(pathToFileURL(external.resolve('cordis')).href)
const version = external('cordis/package.json').version
assert.equal(version, '4.0.0-rc.16')
const rules = Function(
  readFileSync(new URL('./rules.js', import.meta.url), 'utf8') + '\nreturn [subtotal,member,freight,promo]',
)()
let { root, remove, provide, consumer } = await mount(Context, rules)
const fn = root.get(OUTPUT)
const target = checkout(...rules)
assert.equal(fn(30), target(30))
console.log('ready')
function sample(func, offset) {
  let total = 0
  const start = performance.now()
  for (let n = offset; n < offset + 10000; ++n) total += func(n)
  return [(performance.now() - start) * 1e6, total]
}
const data = { version, checksum: Array.from({ length: 256 }, (_, i) => fn(i)), swap_us: [], sums: [] }
try {
  const cases = {
    direct: target,
    bound: fn,
    lookup: (i) => root.get(OUTPUT)(i),
    leaf_direct: rules[0],
    leaf_bound: root.get(DEPS[0]),
  }
  for (const key in cases) data[key] = []
  for (let trial = 0; trial < 36; trial++) {
    const sums = {}
    for (const key of trial % 2 ? Object.keys(cases) : Object.keys(cases).reverse()) {
      const [elapsed, checksum] = sample(cases[key], trial * 7919)
      sums[key] = checksum
      if (trial >= 5) data[key].push(elapsed / 10000)
    }
    assert.equal(sums.direct, sums.bound)
    assert.equal(sums.direct, sums.lookup)
    assert.equal(sums.leaf_direct, sums.leaf_bound)
    data.sums.push(sums.bound)
  }
  for (let i = 0; i < 110; ++i) {
    const idx = i % 2 ? 1 : 3
    const expected = checkout(rules[0], rules[idx], rules[2])(30)
    const start = performance.now()
    await remove()
    assert.equal(root.get(OUTPUT), undefined)
    remove = provide(idx)
    await consumer
    const result = root.get(OUTPUT)(30)
    const elapsed = performance.now() - start
    assert.equal(result, expected)
    if (i >= 10) data.swap_us.push(elapsed * 1000)
    if (i === 0) {
      try {
        fn(30)
        data.saved_callable = true
      } catch {
        data.saved_callable = false
      }
      data.promo = Array.from({ length: 256 }, (_, n) => root.get(OUTPUT)(n))
    }
  }
} finally {
  await root.fiber.dispose()
}
console.log(JSON.stringify(data))
