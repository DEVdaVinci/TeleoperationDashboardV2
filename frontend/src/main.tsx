import {useEffect, useRef, useState} from "react"
import {createRoot} from "react-dom/client"
import "bootstrap/dist/css/bootstrap.min.css"
import "./station.css"
import {Link, type Message} from "./link"
import type {Sample,RecordingState} from "./types"
import Inspection from "./Inspection"
import Sessions from "./Sessions"

const text = (reason:string) => reason.replaceAll("_"," ")
const ms = (value?:number) => value == null ? "—" : Math.round(value)+" ms"
const size = (bytes:number) => (bytes/1048576).toFixed(1)+" MB"

function Metrics({sample,ack}:{sample:Sample|null;ack?:number}) {
  const stats=sample?.stats, timing=sample?.timing
  const metrics = [
    ["Decoded",stats?.decoded_frames ?? "—"],["Input",stats ? stats.decode_fps.toFixed(1)+" fps":"—"],
    ["Skipped",stats?.dropped_waiting_frames ?? "—"],["Pose",ms(timing?.pose_ms)],
    ["Simulation + JPEG",ms(timing?.sim_ms)],["Frame age",ms(timing?.age_ms)],["Command RTT",ms(ack)]
  ]
  return <div className="measurements">
    {metrics.map(([name,value])=><div key={name}><span>{name}</span><strong>{value}</strong></div>)}
  </div>
}

function App(){
  const [side,setSide]=useState("Right")
  const [source,setSource]=useState("webcam")
  const [file,setFile]=useState<File>()
  const [phase,setPhase]=useState("Offline")
  const [state,setState]=useState("HOLD")
  const [notice,setNotice]=useState("")
  const [sample,setSample]=useState<Sample|null>(null)
  const [archive,setArchive]=useState(false)
  const [summary,setSummary]=useState<RecordingState>()
  const [rtt,setRtt]=useState<number>()
  const [frozen,freeze]=useState<Sample|null>(null)
  const [stale,setStale]=useState(false)
  const link=useRef<Link|null>(null)
  const video=useRef<HTMLVideoElement>(null)
  const timeout=useRef<number>(0)
  const online=phase!=="Offline"
  const saved=archive || !!frozen
  const current=frozen ?? sample
  const locked=state==="STOPPED"
  const armed=state==="ARMED"
  const tracking=!!sample?.stable && !stale
  const calibrated=!!sample?.neutral && !locked
  const recording=!!summary?.recording

  useEffect(()=>{
    fetch("/api/health/").catch(()=>setNotice("Station unavailable"))
    return ()=>link.current?.close()
  },[])

  function disconnect(reason=""){
    link.current?.close()
    link.current=null
    clearTimeout(timeout.current)
    setState("HOLD")
    setPhase("Offline")
    setNotice(reason)
    setSummary(undefined)
    setSample(null)
    freeze(null)
    setStale(false)
    setRtt(undefined)
  }

  function status(data:Message,ms?:number){
    if(data.type==="ready") setPhase("Negotiating")
    if(data.state) setState(data.state)
    if(data.recording) setSummary(data.recording)
    if(ms!==undefined) setRtt(ms)
    if(data.type==="ack") setNotice(data.ok ? "" : text(data.reason))
    if(data.type==="state") setNotice(text(data.reason))
  }

  function frame(row:Sample){
    if(row.stable) setNotice(last=>["tracking lost","lease expired","operator timeout"].includes(last)?"":last)
    setPhase("Connected")
    setSample(row)
    setState(row.state)
    setSummary(row.recording)
    clearTimeout(timeout.current)
    setStale(false)
    timeout.current=window.setTimeout(()=>setStale(true),850)
  }

  function connect(){
    if(!video.current || link.current || (source==="clip"&&!file)) return
    setNotice("")
    setPhase("Starting")
    const connection = link.current = new Link(status,frame,disconnect)
    void connection.connect(side,source==="webcam"?"webcam":file!,video.current)
  }

  function command(action:string){
    link.current?.command(action)
    setNotice("")
    if(["arm","reset","stop"].includes(action))freeze(null)
  }

  async function inspect(){
    if(frozen) return freeze(null)
    if(!sample) return
    // Hold before inspecting. Copy the two local object URLs before they rotate.
    command("hold")
    const asData = (url:string)=>new Promise<string>((resolve,reject)=>{
      const reader=new FileReader()
      reader.onload=()=>resolve(String(reader.result))
      reader.onerror=reject
      fetch(url).then(r=>r.blob()).then(blob=>reader.readAsDataURL(blob)).catch(reject)
    })
    try {
      const [camera,robotImage]=await Promise.all([asData(sample.camera),asData(sample.robotImage)])
      if(link.current) freeze({...sample,camera,robotImage})
    } catch {setNotice("Frame expired. Try again.")}
  }

  const guide = !online ? "Choose your hand and connect a video source." :
    locked ? "Stop latched. Reset, then set a new neutral." :
    stale ? "No fresh video. Check the camera." :
    !sample ? "Waiting for decoded video…" :
    !tracking ? "Keep the selected shoulder, elbow and hand in view." :
    !calibrated ? "Hold your palm steady and set neutral." :
    armed ? "Move gently. Pinch thumb and index to close." :
    "Return to neutral, then arm to resume."

  return <div className="station">
    <header className="bar">
      <div className="shell">
        <div className="brand"><i aria-hidden="true"/><b>Relay</b><span>Teleoperation</span></div>
        <nav aria-label="Station">
          <button aria-current={!archive} onClick={()=>{if(archive){setSample(null);setArchive(false)}}}>Live station</button>
          <button aria-current={archive} disabled={online} title={online?"Disconnect to review saved sessions":""}
            onClick={()=>setArchive(true)}>Sessions</button>
        </nav>
        <div className="network"><i className={online?"dot on":"dot"}/>{archive?"Playback":phase}</div>
      </div>
    </header>
    <main className="shell">
      <video ref={video} muted playsInline hidden/>
      {archive && <Sessions onSample={setSample} onBack={()=>{setSample(null);setArchive(false)}}/>}
      {(!archive || sample) && <>
        <div className="heading">
          <h1>SO-101 <span>/</span> {archive?"Replay":"Operator console"}</h1>
          <div className="identity">{current && <span>Session {current.session.slice(0,8)} · Stream {current.stream.slice(0,6)}</span>}
            <span data-testid="frame">Frame {current?.frame??"—"}</span></div>
        </div>
        <div className="workspace">
          <section className="panel simulation">
            <div className="cap"><h2>Robot view</h2><span>MuJoCo · CPU</span>
              <b data-testid="state" className={"flag "+(archive?"":state)}>{archive?current?.state:state}</b>
            </div>
            <div className="stage">
              <img alt="SO-101 simulated tool and joints" src={current?.robotImage||"/api/home/"}/>
              <span className="stage-label">{archive?"REPLAY":frozen?"FROZEN":current?"SIMULATION":"HOME POSE"}</span>
              <div className="axis"><span>+Z ↑</span><span>+Y ←</span></div>
            </div>
            <div className="under">
              <span><i className="dot on"/>Measured</span><span><i className="dot amber"/>Requested</span>
              <b>{current?current.robot.position_error_mm.toFixed(1)+" mm error":"—"}</b>
              {!archive && <button className="minor" disabled={!sample||locked} onClick={inspect}>
                {frozen?"Return to live":"Inspect frame"}</button>}
            </div>
          </section>
          <div className="column">
            <section className="panel input">
              <div className="cap"><h2>Camera</h2>
                <span>{(current?.source??source)==="webcam"?"Webcam":"Test · local clip"}</span>
                <b className={"track "+(current?.observation.tracked?"ok":"")}>
                  {current?.observation.tracked?current.side+" tracked":current?"Searching":"Off"}
                </b>
              </div>
              <div className="feed">{current?<img alt="Mirrored operator" src={current.camera}/>:
                <div className="standby"><svg width="38" height="38" viewBox="0 0 36 36" stroke="currentColor" fill="none" strokeWidth="1.7"><rect x="4" y="9" width="20" height="18" rx="4"/><path d="M24 15l8-4v14l-8-4"/></svg>
                  {online?"Waiting for video":"Camera off"}</div>}
                {current && <span className="stage-label">MIRRORED · {current.observation.hands} HANDS</span>}
              </div>
              {!archive && <div className="settings">
                <div className="btn-group" aria-label="Operator hand">
                  {["Left","Right"].map(s=><button className={"btn "+(s===side?"chosen":"")} key={s}
                    disabled={online} aria-pressed={s===side} onClick={()=>setSide(s)}>{s}</button>)}
                </div>
                <select aria-label="Source" disabled={online} value={source} onChange={e=>setSource(e.target.value)}>
                  <option value="webcam">Webcam</option><option value="clip">Local clip</option>
                </select>
                {source==="clip" && <input type="file" accept="video/*" aria-label="Clip" disabled={online}
                   onChange={e=>setFile(e.target.files?.[0])}/>}
                <button className={online?"":"primary"} disabled={!online&&source==="clip"&&!file}
                  onClick={()=>online?disconnect():connect()}>{online?"Disconnect":"Connect"}</button>
              </div>}
            </section>
            <section className="panel session-info">
              <div className="cap"><h2>{archive?"Saved frame":"Session"}</h2>
                {summary?.recording && <span className="rec">● REC</span>}
                <span>{current?.side??side} · Approx. depth</span>
              </div>
              <div className="session-inner">
                <div className="roles">{["Operator","Camera","Vision","Simulator"].map((r,i)=>
                  <span key={r}><i className={"dot "+(archive||(!stale&&(i===0?online:sample))?"on":"")}/>{r}</span>)}</div>
                <div>{current?.robot.reason ? text(current.robot.reason) : current?.state??"Idle"} · Neutral {current?.calibration||"—"}</div>
                {!archive && <div className="record-bar">
                  <button onClick={()=>command(recording?"finish":"record")} disabled={!sample}>
                    {recording?"Finish":"Record"}</button>
                  <span>{summary?.reason?text(summary.reason):summary?.id?
                    summary.state+" · "+summary.frames+" frames · "+size(summary.size_bytes)+" / "+size(summary.limit_bytes):
                    "Record saves both views and data locally"}</span>
                </div>}
              </div>
            </section>
          </div>
        </div>
        {!archive && <section className="panel commands">
          <div className="guidance" role="status">{notice||guide}</div>
          <div className="buttons">
            <button onClick={()=>command("neutral")} disabled={!tracking||locked||armed||!!frozen}>Set neutral</button>
            <button className="primary" onClick={()=>command("arm")} disabled={!tracking||!calibrated||armed||!!frozen}>Arm</button>
            <button onClick={()=>command("hold")} disabled={!sample||locked}>Hold</button>
            <button className="danger" onClick={()=>command("stop")} disabled={!online}>Stop</button>
            <button onClick={()=>command("reset")} disabled={!locked}>Reset</button>
          </div>
        </section>}
        <Metrics sample={current} ack={rtt}/>
        <div className="heading"><h2>Frame inspection</h2><div className="identity">
          {current?"#"+current.frame+" · "+current.decoded_ms+" ms · command "+current.seq:"No samples"}</div></div>
        <Inspection sample={current}/>
      </>}
    </main>
  </div>
}

createRoot(document.getElementById("root")!).render(<App/>)
