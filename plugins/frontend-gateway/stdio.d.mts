import type { ChildProcess, ChildProcessWithoutNullStreams } from "node:child_process"
import type { Feature, Sessions } from "./client.mjs"

/** stdin 和 stdout 必须使用管道，stderr 可单独配置。 */
export function connectProcess(
  child: ChildProcess & Pick<ChildProcessWithoutNullStreams, "stdin" | "stdout">,
  features?: readonly Feature[],
): Promise<Sessions>
