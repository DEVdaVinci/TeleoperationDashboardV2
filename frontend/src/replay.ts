export type Frame = {ms: number; frame: number}

export function clock(ms: number) {
  const minutes = String(Math.floor(ms / 60000)).padStart(2, "0")
  return minutes + ":" + ((ms % 60000) / 1000).toFixed(3).padStart(6, "0")
}

// Decode time is on a local monotonic clock. Preserve gaps in the original
// stream while allowing slow loads to catch up without skipping frames.
export function nextDelay(epoch: number, index: Frame[], position: number, now: number) {
  if (position >= index.length - 1) return null
  return Math.max(0, epoch + index[position + 1].ms - now)
}

export async function read<T>(url: string, signal: AbortSignal): Promise<T> {
  const response = await fetch(url, {signal, cache: "no-store"})
  if (response.status === 410) throw Error("This saved frame is missing or incomplete.")
  if (!response.ok) throw Error("Unable to load the recording (" + response.status + ").")
  return response.json()
}
