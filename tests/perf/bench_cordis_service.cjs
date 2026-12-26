// 与 test_plugin_services.py 对照。参数为已经安装 @cordisjs/core 的项目根目录。
const assert = require("node:assert/strict");
const { resolve } = require("node:path");
const root = resolve(process.argv[2] || ".");
const { Context } = require(require.resolve("@cordisjs/core", { paths: [root] }));

async function measure(peers, consumers) {
    const ctx = new Context();
    const id = "service.backend:read";
    const seen = [];
    const timings = [];
    let unrelated = 0;
    try {
        for (let i = 0; i < peers; i++) {
            ctx.inject(["service.peer-" + i + ":read"], () => { unrelated++; });
        }
        for (let i = 0; i < consumers; i++) {
            ctx.inject([id], (scope) => {
                const version = scope.get(id)();
                seen.push(version);
                scope.effect(() => () => { seen.push(-version); });
            });
        }
        // 计时覆盖发布、绑定、调用、撤销及清理。断言和初始化均在计时区外。
        for (let version = 1; version <= 121; version++) {
            seen.length = 0;
            const start = performance.now();
            const remove = ctx.set(id, () => version);
            remove();
            timings.push(performance.now() - start);
            assert.deepEqual(seen, [...Array(consumers).fill(version), ...Array(consumers).fill(-version)]);
            assert.equal(unrelated, 0);
        }
        const samples = timings.slice(-100).sort((a, b) => a - b);
        const p50 = (samples[49] + samples[50]) / 2;
        const p95 = samples[94] * 0.95 + samples[95] * 0.05;
        console.log("service peers=" + peers + " consumers=" + consumers
            + " p50_ms=" + p50.toFixed(4) + " p95_ms=" + p95.toFixed(4));
    } finally {
        await ctx.stop();
    }
}

async function main() {
    for (const [peers, consumers] of [[0, 1], [1024, 1], [1024, 128]]) {
        await measure(peers, consumers);
    }
}

main().catch((error) => {
    console.error(error);
    process.exitCode = 1;
});
