// 应用主体只依赖 Cordis 的 Context，三个规则服务中任意一个都可以被替换。
export const DEPS = ['service.root:subtotal', 'service.root:member', 'service.root:freight']
export const OUTPUT = 'service.root:checkout'

export function checkout(subtotal, member, freight) {
  return (n) => freight(member(subtotal(n), n), n)
}

export async function mount(Context, rules) {
  const root = new Context()
  function provide(i) {
    return root.provide(DEPS[i === 3 ? 1 : i], rules[i])
  }
  const consumer = root.inject(DEPS, (sub) => {
    sub.provide(OUTPUT, checkout(...DEPS.map((key) => sub.get(key))))
  })
  provide(0)
  provide(2)
  const remove = provide(1)
  await consumer
  return { root, remove, provide, consumer }
}
