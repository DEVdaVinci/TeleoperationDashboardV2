import test from "node:test"
import assert from "node:assert/strict"
import {clock, nextDelay, read} from "../src/replay.ts"

test("recorded timeline follows elapsed time across dropped frames and seeks", () => {
  const frames = [{ms: 0, frame: 1}, {ms: 158, frame: 7}, {ms: 1043, frame: 9}]
  assert.equal(nextDelay(1000, frames, 0, 1010), 148)
  assert.equal(nextDelay(1000, frames, 1, 1210), 833)
  assert.equal(nextDelay(1000, frames, 1, 2200), 0)
  assert.equal(nextDelay(1000, frames, 2, 2200), null)
  assert.equal(clock(61043), "01:01.043")
})

test("frame requests bypass cache, honor seek cancellation and explain missing tracks", async t => {
  const request = new AbortController()
  const data = {camera: "synthetic-a", robot: "synthetic-b", telemetry: {frame: 7}}
  t.mock.method(globalThis, "fetch", async (url: string, init: RequestInit) => {
    assert.equal(init.cache, "no-store")
    assert.equal(init.signal, request.signal)
    init.signal.throwIfAborted()
    return url.endsWith("/1/") ? Response.json(data) : new Response(null, {status: 410})
  })
  assert.deepEqual(await read("/api/recordings/demo/1/", request.signal), data)
  await assert.rejects(read("/api/recordings/demo/2/", request.signal), /incomplete/)
  request.abort()
  await assert.rejects(read("/api/recordings/demo/1/", request.signal), {name: "AbortError"})
})
