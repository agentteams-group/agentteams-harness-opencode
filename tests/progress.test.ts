import { expect, test } from "bun:test"
import { progressPacket } from "../src/plugin"

test("shell progress keeps the largest recent suffix of complete UTF-8 paths", () => {
  const paths = Array.from({ length: 32 }, (_, i) => "文".repeat(66) + "/" + "中".repeat(39) + i)
  const row = { name: "shell", paths, id: "call", status: "succeeded" }
  const packet = progressPacket(row)!
  expect(Buffer.byteLength(packet)).toBeLessThanOrEqual(8192)
  const count = JSON.parse(packet).paths.length
  expect(count).toBeGreaterThan(0)
  expect(count).toBeLessThan(32)
  expect(JSON.parse(packet)).toEqual({ ...row, paths: paths.slice(-count) })
  expect(Buffer.byteLength(JSON.stringify({ ...row, paths: paths.slice(-count - 1) }))).toBeGreaterThan(8192)
})

test("small rows are unchanged and oversized single paths are never split", () => {
  const row = { name: "shell", paths: ["a", "b"] }
  expect(progressPacket(row)).toBe(JSON.stringify(row))
  expect(progressPacket({ ...row, paths: ["文".repeat(3000)] })).toBeUndefined()
  expect(progressPacket({ name: "write", path: "文".repeat(3000) })).toBeUndefined()
})
