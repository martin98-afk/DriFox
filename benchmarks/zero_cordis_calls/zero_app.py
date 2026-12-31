"""注入三个计价服务。规则可用 Python 函数或内嵌 JavaScript 提供。"""

from drifox_zero import Context, direct

DEPS = ["service.root:subtotal", "service.root:member", "service.root:freight"]
OUTPUT = "service.root:checkout"


def checkout(subtotal, member, freight):
    def bill(n):
        return freight(member(subtotal(n), n), n)

    return bill


def mount(rules):
    root = Context()

    def provide(i):
        index = 1 if i == 3 else i
        remove = root.provide(DEPS[index], direct(rules[i], arity=1 if i == 0 else 2))
        assert remove is not None
        return remove

    def activate(sub):
        sub.provide(OUTPUT, direct(checkout(*(sub[key] for key in DEPS))))

    root.inject(DEPS, activate)
    provide(0)
    provide(2)
    remove = provide(1)
    return root, remove, provide
