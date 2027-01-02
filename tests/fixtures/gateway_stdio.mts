/** 只编译，不启动子进程。 */
import { spawn } from "node:child_process"
import { connectProcess } from "../../plugins/frontend-gateway/stdio.mjs"
import type { Status } from "../../plugins/frontend-gateway/client.mjs"

export async function inspect(python: string): Promise<Status> {
  const child = spawn(python, ["cli.py", "serve", "--stdio"], { stdio: ["pipe", "pipe", "inherit"] })
  try {
    const client = await connectProcess(child, ["question"])
    await client.handshake()
    const { session_id } = await client.open()
    return await client.status(session_id)
  } finally {
    child.stdin.end()
  }
}
