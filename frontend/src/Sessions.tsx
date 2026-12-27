import {clock, nextDelay, read, type Frame} from "./replay.ts"
import {useEffect, useRef, useState} from "react"
import type {Sample} from "./types"
import "./Sessions.css"

type Take = {
  id: string
  started_at: string
  state: string
  reason: string
  duration_ms: number
  frames: number
  dropped: number
  size_bytes: number
}

type Session = {
  id: string
  source: string
  side: string
  created_at: string
  recordings: Take[]
}

type Saved = {telemetry: Sample; camera: string; robot: string}
type Props = {onSample: (sample: Sample | null) => void; onBack: () => void}

type Event = {
  at_ms: number
  payload: {type: string; action?: string; seq?: number; ok?: boolean; state?: string; reason?: string}
}

function Events({session}: {session: string}) {
  const [events, setEvents] = useState<Event[]>([])
  const [status, setStatus] = useState("Loading events…")
  useEffect(() => {
    const request = new AbortController()
    read<{events: Event[]}>("/api/sessions/" + session + "/", request.signal).then(data => {
      if (request.signal.aborted) return
      setEvents(data.events)
      setStatus(data.events.length ? "" : "No saved events.")
    }).catch(e => { if (!request.signal.aborted) setStatus(e.message) })
    return () => request.abort()
  }, [session])
  return <details className="history-events">
    <summary>Session events ({events.length})</summary>
    <div>
      {status || events.map(({at_ms, payload}, i) => <div className="d-flex gap-3" key={i}>
        <span className="font-monospace history-state">{clock(at_ms)}</span>
        <span>{payload.action ?? payload.state ?? payload.type}
          {payload.seq !== undefined && " #" + payload.seq}
          {payload.ok === false && " · Rejected"}
          {payload.reason && " · " + payload.reason.replaceAll("_", " ")}
        </span>
      </div>)}
    </div>
  </details>
}

function Player({take, onSample, onList}: Pick<Props, "onSample"> & {take: Take; onList: () => void}) {
  const [index, setIndex] = useState<Frame[]>([])
  const [position, setPosition] = useState(0)
  const [playing, setPlaying] = useState(false)
  const [error, setError] = useState("")
  const notify = useRef(onSample)
  useEffect(() => { notify.current = onSample }, [onSample])

  const url = "/api/recordings/" + take.id + "/"
  const last = index.length - 1
  const current = index[position]
  useEffect(() => {
    const request = new AbortController()
    read<{index: Frame[]}>(url, request.signal)
      .then(data => { if (!request.signal.aborted) setIndex(data.index) })
      .catch(e => { if (!request.signal.aborted) setError(e.message) })
    return () => request.abort()
  }, [url])

  // The cursor can move faster than disk during scrubbing. Only present
  // measurements once both saved images for that same frame have arrived.
  const [shown, setShown] = useState(-1)
  const epoch = useRef(0)
  useEffect(() => {
    if (!current) return
    const request = new AbortController()
    read<Saved>(url + position + "/", request.signal).then(saved => {
      if (request.signal.aborted) return
      notify.current({...saved.telemetry, camera: saved.camera, robotImage: saved.robot})
      setShown(position)
    }).catch(e => {
      if (request.signal.aborted) return
      setError(e.message)
      notify.current(null)
      setShown(-1)
      setPlaying(false)
    })
    return () => request.abort()
  }, [url, position, current])

  useEffect(() => {
    if (!playing || position !== shown) return
    const delay = nextDelay(epoch.current, index, position, performance.now())
    if (delay === null) {
      setPlaying(false)
      return
    }
    const timer = setTimeout(() => setPosition(position + 1), delay)
    return () => clearTimeout(timer)
  }, [index, playing, position, shown])

  function toggle() {
    if (!playing) {
      const from = position === last ? 0 : position
      epoch.current = performance.now() - index[from].ms
      setPosition(from)
    }
    setPlaying(!playing)
  }

  function seek(value: number) {
    setPlaying(false)
    setError("")
    setPosition(value)
  }

  return <>
    <div className="d-flex align-items-center gap-3 flex-wrap">
      <button className="btn history-link" onClick={onList}>All sessions</button>
      <span>{new Date(take.started_at).toLocaleString()}</span>
      <span className="history-state">{take.state} · {take.frames} frames · {take.dropped} dropped</span>
    </div>
    {!current && !error && <div role="status">Loading recording…</div>}
    {current && <div className="history-controls">
      <button className="btn history-play" disabled={!!error || last < 1} onClick={toggle}>{playing ? "Pause" : "Play"}</button>
      <button className="btn history-link" disabled={!position} onClick={() => seek(position - 1)}>Previous</button>
      <button className="btn history-link" disabled={position === last} onClick={() => seek(position + 1)}>Next</button>
      <input type="range" aria-label="Saved frame" min="0" max={last} value={position}
        onChange={e => seek(e.currentTarget.valueAsNumber)} />
      {shown === position && <output className="font-monospace">{clock(current.ms)} / {clock(index[last].ms)} · #{current.frame}</output>}
    </div>}
    {error && <div className="history-warning" role="alert">{error}</div>}
  </>
}

export default function Sessions({onSample, onBack}: Props) {
  const [sessions, setSessions] = useState<Session[]>([])
  const [selected, setSelected] = useState<{session: string; take: Take} | null>(null)
  const [message, setMessage] = useState("Loading sessions…")

  useEffect(() => {
    const request = new AbortController()
    read<Session[]>("/api/sessions/", request.signal).then(rows => {
      if (request.signal.aborted) return
      setSessions(rows)
      setMessage(rows.length ? "" : "No sessions in this browser yet.")
    }).catch(e => { if (!request.signal.aborted) setMessage(e.message) })
    return () => request.abort()
  }, [])

  function select(next: typeof selected) {
    onSample(null)
    setSelected(next)
  }

  return <section className="saved-sessions" aria-label="Saved sessions">
    <div className="d-flex align-items-center justify-content-between gap-2">
      <h2>{selected ? "Session replay" : "Saved sessions"}</h2>
      <button className="btn history-link" onClick={onBack}>Back to live</button>
    </div>
    {selected ? <>
      <Player take={selected.take} onSample={onSample} onList={() => select(null)} />
      <Events session={selected.session} />
    </> :
      <div className="history-list">
        {message && <div role="status">{message}</div>}
        {sessions.map(session => <div className="history-row" key={session.id}>
          <div>
            <time>{new Date(session.created_at).toLocaleString()}</time>
            <div className="history-state">{session.side} · {session.source}</div>
          </div>
          <div className="flex-grow-1">
            {!session.recordings.length && <span className="history-state">No recording</span>}
            {session.recordings.map(take => <div key={take.id}
              className="d-flex align-items-center justify-content-between flex-wrap gap-2">
              <div>
                <span className={take.state === "complete" ? "history-complete" : "history-warning"}>
                  {take.state}{take.reason && " · " + take.reason.replaceAll("_", " ")}
                </span>
                <div className="history-state font-monospace">
                  {clock(take.duration_ms)} · {take.frames} frames · {(take.size_bytes / 1048576).toFixed(1)} MiB
                </div>
              </div>
              <button className="btn history-play" disabled={!take.frames || take.state === "recording"}
                onClick={() => select({session: session.id, take})}>Replay</button>
            </div>)}
          </div>
        </div>)}
      </div>}
  </section>
}
