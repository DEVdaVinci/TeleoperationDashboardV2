import {useEffect, useRef, useState} from "react"
import {createRoot} from "react-dom/client"
import "bootstrap/dist/css/bootstrap.min.css"
import "./station.css"
import {Link, type Message} from "./link"
import Directions from "./Directions"
import type {Invert,Sample,RecordingState} from "./types"
import Inspection, {CameraMap} from "./Inspection"
import {defaults, guidance, loadDirections, sameDirections, saveDirections} from "./guide"
import Sessions from "./Sessions"

const text = (reason:string) => reason.replaceAll("_"," ")
const ms = (value?:number|null) => value == null ? "—" : Math.round(value)+" ms"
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

function FrameDetails({sample:s}:{sample:Sample}){
  const {stats, timing, robot} = s
  return <details className="panel diagnostics">
    <summary>Frame timing and control</summary>
    <dl>
      <div><dt>Stream</dt><dd>{s.side} · {stats.input_size?.join("×")} · {s.source}</dd></div>
      <div><dt>Stream timestamp</dt><dd>{ms(stats.pts_ms)}</dd></div>
      <div><dt>Waiting for worker</dt><dd>{ms(timing.queue_ms)}</dd></div>
      <div><dt>Camera conversion + JPEG</dt><dd>{ms(timing.camera_ms)}</dd></div>
      <div><dt>Measured after decode</dt><dd>{ms(robot.measured_ms-s.decoded_ms)}</dd></div>
      <div><dt>Robot JPEG</dt><dd>{ms(timing.render_ms)}</dd></div>
      <div><dt>Robot response</dt><dd>{s.rejected||robot.reason||"Accepted"} · #{robot.applied_seq}</dd></div>
      <div><dt>Reach scale</dt><dd>{s.settings?.gain??1}× · depth estimate</dd></div>
      <div><dt>Inverted axes</dt><dd>{Object.entries(s.settings?.invert??defaults)
        .filter(([,value])=>value).map(([axis])=>axis.toUpperCase()).join(" · ")||"None"}</dd></div>
      <div><dt>Recorder skips</dt><dd>{s.recording.dropped}</dd></div>
    </dl>
  </details>
}

function App(){
  const [side,setSide]=useState("Right")
  const [source,setSource]=useState("webcam")
  const [gain,setGain]=useState("1")
  const [file,setFile]=useState<File>()
  const [manual,setManual]=useState(false)
  const [mirror,setMirror]=useState(true)
  const [invert,setInvert]=useState(loadDirections)
  const [changed,setChanged]=useState("")
  const [changing,setChanging]=useState(false)
  const [overlay,setOverlay]=useState(true)
  const [help,setHelp]=useState(false)
  const [paused,setPaused]=useState("")
  const [pending,setPending]=useState(false)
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
  const pendingSeq=useRef<number|undefined>(undefined)
  const directionRequest=useRef<{seq:number; expected:Invert; note:string; timer:number}|null>(null)
  const minimumSeq=useRef(0)
  const inspectId=useRef(0)
  const video=useRef<HTMLVideoElement>(null)
  const timeout=useRef<number>(0)
  const online=phase!=="Offline"
  const saved=archive || !!frozen
  const current=frozen ?? sample
  const locked=state==="STOPPED"
  const armed=state==="ARMED"
  const tracking=!!sample?.stable && sample.seq>=minimumSeq.current && !changing && !stale && phase==="Connected"
  const calibrated=!!sample?.neutral && !locked
  const recording=!!summary?.recording

  useEffect(()=>{
    fetch("/api/health/").catch(()=>setNotice("Station unavailable"))
    const pause=()=>{if(document.hidden)link.current?.command("hold")}
    const release=()=>disconnect()
    document.addEventListener("visibilitychange",pause)
    window.addEventListener("pagehide",release)
    return ()=>{
      release()
      document.removeEventListener("visibilitychange",pause)
      window.removeEventListener("pagehide",release)
    }
  },[])

  function disconnect(reason=""){
    link.current?.close()
    link.current=null
    clearTimeout(timeout.current)
    clearTimeout(directionRequest.current?.timer)
    directionRequest.current=null
    minimumSeq.current=0
    setChanging(false)
    setChanged("")
    setManual(false)
    setPaused("")
    inspectId.current++
    pendingSeq.current=undefined
    setPending(false)
    setState("HOLD")
    setPhase("Offline")
    setNotice(reason)
    setSummary(undefined)
    setSample(null)
    freeze(null)
    setStale(false)
    setRtt(undefined)
  }

  function applyDirections(next:Invert, note:string){
    const seq=link.current?.command("directions",next)
    const failure="Direction change unconfirmed. Reconnect before moving."
    if(seq===undefined) return disconnect(failure)
    setChanging(true)
    const timer=window.setTimeout(()=>disconnect(failure),2500)
    directionRequest.current={seq,expected:next,note,timer}
  }

  function changeDirection(axis:keyof Invert){
    const next={...invert,[axis]:!invert[axis]}
    if(online) {
      const note=axis.toUpperCase()+" direction "+(next[axis]?"inverted":"restored")
      applyDirections(next,note)
    } else {
      setInvert(next)
      saveDirections(next)
    }
  }

  function status(data:Message,ms?:number){
    if(data.type==="ready") {
      setPhase("Negotiating")
      if(!sameDirections(invert,defaults)) applyDirections(invert,"Saved directions applied")
    }
    if(data.state) setState(data.state)
    if(data.recording) setSummary(data.recording)
    if(ms!==undefined) setRtt(ms)
    if(data.type==="ack") {
      // Preview images arrive over a separate socket. An older frame must
      // never restore a previous Follow state or a stale hand reference.
      if(data.applied_seq!=null) minimumSeq.current=Math.max(minimumSeq.current,data.applied_seq)
      if(data.seq===pendingSeq.current) setPending(false)
      const request=directionRequest.current
      if(request && data.seq===request.seq) {
        if(!data.ok || data.action!=="directions" || data.state!=="HOLD" ||
            data.applied_seq==null || typeof data.resume_required!=="boolean" || !sameDirections(data.invert,request.expected)){
          return disconnect("Directions could not be verified. Reconnect before moving.")
        }
        clearTimeout(request.timer)
        directionRequest.current=null
        setChanging(false)
        setManual(false)
        setChanged(data.resume_required?request.note:"")
        setInvert(request.expected)
        saveDirections(request.expected)
      }
      if(data.ok && data.action==="neutral") setManual(true)
      if(data.ok && ["arm","follow","resume","reset","stop"].includes(data.action)){
        setManual(false)
        setPaused("")
        setChanged("")
      }
      if(data.ok && data.action==="hold")setPaused("operator")
      setNotice(data.ok?"":data.reason==="stable_tracking_required"?"Tracking changed. Keep your palm still and try again.":text(data.reason))
    }
    if(data.type==="state") setPaused(data.reason)
  }

  function frame(row:Sample){
    if(row.seq<minimumSeq.current) return
    setPhase("Connected")
    if(row.state==="HOLD" && row.neutral && row.robot.reason!=="ready" && row.robot.reason) {
      setPaused(previous=>previous==="tracking_lost"?previous:row.robot.reason)
    }
    if(row.stable) setNotice(last=>last.startsWith("Tracking changed")?"":last)
    if(row.state!=="HOLD")setManual(false)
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
    setHelp(false)
    window.scrollTo({top:0})
    setPhase("Starting")
    const connection = link.current = new Link(status,frame,disconnect)
    void connection.connect(side,source==="webcam"?"webcam":file!,video.current,gain)
  }

  function command(action:string){
    if(directionRequest.current && ["neutral","follow","resume","arm"].includes(action)) return
    pendingSeq.current=link.current?.command(action)
    setPending(pendingSeq.current!==undefined)
    inspectId.current++
    setNotice("")
    if(["follow","resume","arm","reset","stop"].includes(action))freeze(null)
  }

  async function inspect(){
    if(frozen) return freeze(null)
    if(!sample) return
    // Hold before inspecting. Copy the two local object URLs before they rotate.
    command("hold")
    const version=inspectId.current
    const asData = (url:string)=>new Promise<string>((resolve,reject)=>{
      const reader=new FileReader()
      reader.onload=()=>resolve(String(reader.result))
      reader.onerror=reject
      fetch(url).then(r=>r.blob()).then(blob=>reader.readAsDataURL(blob)).catch(reject)
    })
    try {
      const [camera,robotImage]=await Promise.all([asData(sample.camera),asData(sample.robotImage)])
      if(link.current && version===inspectId.current) freeze({...sample,camera,robotImage})
    } catch {setNotice("Frame expired. Try again.")}
  }

  const feedback = guidance({sample,side,phase,online,locked,armed,stale,tracking,calibrated,
                              frozen:!!frozen,notice,manual,paused,changing,changed})
  const primary = changing ? "Applying…" : armed ? "Hold" : changed ? "Resume here" : manual ? "Arm" : calibrated ? "Resume here" : "Start following"
  const unavailable = !tracking || !!frozen || pending
  const displayedState = archive ? current?.state : stale && armed ? "STALE" : state
  const operate = <section className={"panel commands "+(armed?"following":locked?"halted":"")}>
    <div className="guidance" role="status" aria-live="polite">
      <strong>{feedback.title}</strong>
      <span>{feedback.detail}</span>
    </div>
    <div className="buttons">
      {locked ? <button className="primary" onClick={()=>command("reset")}>Reset</button> :
        frozen ? <button className="primary" onClick={inspect}>Return to live</button> :
        <button className="primary" disabled={changing || (!armed && unavailable)}
            onClick={()=>command(armed?"hold":changed?"resume":manual?"arm":"follow")}>{primary}</button>}
      <button className="danger" onClick={()=>command("stop")} disabled={!online}>Stop</button>
      <button className="why" aria-expanded={help} aria-label="How to operate" onClick={()=>setHelp(!help)}>?</button>
    </div>
  </section>
  const reference = <div className="neutral">
    <button disabled={!tracking||locked||armed||!!frozen||pending||!!changed} onClick={()=>command("neutral")}>Set neutral</button>
    <span>{changed?"Resume here sets a fresh reference at the held pose.":manual?"Reference saved. Arm to follow from this hand position.":"Optional · pair your hand with the current tool pose while held."}</span>
  </div>

  return <div className={"station "+(!archive&&online?"operating":"")}>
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
      <video ref={video} muted playsInline className="source-element" aria-hidden="true"/>
      {archive && <Sessions onSample={setSample} onBack={()=>{setSample(null);setArchive(false)}}/>}
      {(!archive || sample) && <>
        <div className="heading">
          <h1>SO-101 <span>/</span> {archive?"Replay":"Operator console"}</h1>
          <div className="identity">{current && <span>Session {current.session.slice(0,8)} · Stream {current.stream.slice(0,6)}</span>}
            <span data-testid="frame">Frame {current?.frame??"—"}</span></div>
        </div>
        {!archive && <>
          {operate}
          {help && <section className="panel help-panel">
            <button className="minor" onClick={()=>setHelp(false)}>Close</button>
            <h2>How to move the arm</h2>
            <ol>
              <li>Choose your own left or right hand and click Connect. Mirror preview changes the camera display only. Keep the wrist and fingers of that hand visible. The elbow is optional.</li>
              <li>Open your hand in a comfortable position. Start following pairs it with the robot’s measured pose and arms motion. You can begin at any comfortable angle.</li>
              <li>Move laterally, lift or reach toward the lens. Rotate your wrist. Pinch thumb to index to close the gripper. Depth uses apparent palm size, so rotation affects it.</li>
              <li>Movement directions apply to both hands. By default, reaching toward your webcam moves the tool forward, away from the robot camera. Your right moves the robot right. Lifting your hand raises the tool.</li>
              <li>Invert reverses one movement axis and pauses following. Keep your hand still and click Resume here when ready. Wrist rotation and grip stay the same.</li>
              <li>Hold pauses the arm. After Hold or tracking loss, keep your hand still and press Resume here. This creates a new hand reference at the held pose.</li>
              <li>Set neutral lets you preview a reference while held. Arm starts from that saved reference. Stop latches. Reset unlocks the controls and clears calibration.</li>
              <li>Inspect frame holds the robot and freezes all panels. Return to live, then explicitly resume. Disconnect releases the camera and closes the session.</li>
            </ol>
          </section>}
        </>}
        <div className="workspace">
          <section className="panel simulation">
            <div className="cap"><h2>Robot view</h2><span>MuJoCo · CPU</span>
              <b data-testid="state" className={"flag "+displayedState}>{displayedState}</b>
            </div>
            <div className="stage">
              <img alt="SO-101 simulated tool and joints" src={current?.robotImage||"/api/home/"}/>
              <span className="stage-label">{archive?"REPLAY":frozen?"FROZEN":current?"SIMULATION":"HOME POSE"}</span>
              {current && <div className="grip">
                <span>Grip {Math.round((current.robot.joints_rad[5]??0)*180/Math.PI)}°</span>
                <meter min="0" max="1.45" value={current.robot.joints_rad[5]??0} aria-label="Gripper opening"/>
              </div>}
              <div className="axis"><span>+X forward</span><span>+Y ←</span><span>+Z ↑</span></div>
            </div>
            <div className="under">
              <span><i className="dot on"/>Measured</span><span><i className="dot amber"/>Requested</span>
              <b>{current?current.robot.position_error_mm.toFixed(1)+" mm error":"—"}</b>
              {!archive && <button className="minor" disabled={!sample||locked} onClick={inspect}>
                {frozen?"Exit inspection":"Inspect frame"}</button>}
            </div>
          </section>
          <div className="column">
            <section className="panel input">
              <div className="cap"><h2>Camera</h2>
                <span className="source-name">{(current?.source??source)==="webcam"?"Webcam":"Test · local clip"}</span>
                <label className="mirror-control">
                  <input type="checkbox" checked={mirror} onChange={()=>setMirror(!mirror)}/>
                  Mirror preview
                </label>
                <b className={"track "+(current?.observation.tracked?"ok":"")}>
                  {current?.observation.tracked?current.side+" tracked":current?"Searching":"Off"}
                </b>
              </div>
              <div className={mirror?"feed":"feed raw"}>{current?(overlay?<CameraMap sample={current} mirror={mirror}/>:<img alt={mirror?"Mirrored operator":"Operator"} src={current.camera}/>):
                <div className="standby"><svg width="38" height="38" viewBox="0 0 36 36" stroke="currentColor" fill="none" strokeWidth="1.7"><rect x="4" y="9" width="20" height="18" rx="4"/><path d="M24 15l8-4v14l-8-4"/></svg>
                  {online?phase==="Starting"?"Loading vision and robot…":"Waiting for video":"Camera off"}</div>}
                {current && <span className="stage-label">{mirror?"MIRRORED":"RAW"} · {current.observation.hands} HANDS</span>}
              </div>
              {!archive && <div className="settings">
                {!online && <>
                <div className="btn-group" aria-label="Operator hand">
                  {["Left","Right"].map(s=><button className={"btn "+(s===side?"chosen":"")} key={s}
                    disabled={online} aria-pressed={s===side} onClick={()=>setSide(s)}>{s}</button>)}
                </div>
                <select aria-label="Translation scale" title="Translation scale" disabled={online}
                    value={gain} onChange={e=>setGain(e.target.value)}>
                  <option value="1">1× reach</option><option value="0.75">0.75× reach</option>
                  <option value="0.5">0.5× reach</option>
                </select>
                <select aria-label="Source" disabled={online} value={source} onChange={e=>setSource(e.target.value)}>
                  <option value="webcam">Webcam</option><option value="clip">Local clip</option>
                </select>
                {source==="clip" && <input type="file" accept="video/*" aria-label="Clip" disabled={online}
                   onChange={e=>setFile(e.target.files?.[0])}/>}
                </>}
                {online && <span className="source-readout">{side} · {source==="clip"?"Test clip":"Webcam"} · {gain}× reach</span>}
                {online && <button onClick={()=>setOverlay(!overlay)} aria-pressed={overlay}>{overlay?"Hide landmarks":"Show landmarks"}</button>}
                <button className={online?"":"primary"} disabled={!online&&source==="clip"&&!file}
                  onClick={()=>online?disconnect():connect()}>{online?"Disconnect":"Connect"}</button>
              </div>}
            </section>
          </div>
        </div>
        {!archive && <Directions invert={invert} onChange={changeDirection}
          disabled={changing||pending||locked||!!frozen||(online&&phase!=="Connected")}/>}
        <section className="panel session-info">
          <div className="session-inner">
            <div className="roles">{["Operator","Camera","Vision","Simulator"].map((r,i)=>
              <span key={r}><i className={"dot "+(archive||(!stale&&(i===0?online:sample))?"on":"")}/>{r}</span>)}</div>
            {current && <div>{current.side} · Neutral {current.calibration||"—"} · Depth estimate</div>}
            {!archive && <div className="record-bar">
              {summary?.recording && <span className="rec">● REC</span>}
              <button onClick={()=>command(recording?"finish":"record")} disabled={!sample}>
                {recording?"Finish":"Record"}</button>
              <span>{summary?.reason?text(summary.reason):summary?.id?
                summary.state+" · "+summary.frames+" frames · "+size(summary.size_bytes)+" / "+size(summary.limit_bytes):
                "Record saves both views and data locally"}</span>
            </div>}
          </div>
          {!archive && reference}
        </section>
        <Metrics sample={current} ack={archive?undefined:rtt}/>
        <div className="heading"><h2>Frame inspection</h2><div className="identity">
          {current?"#"+current.frame+" · "+current.decoded_ms+" ms · command "+current.seq:"No samples"}</div></div>
        <Inspection sample={current} mirror={mirror}/>
        {current && <FrameDetails sample={current}/>}
      </>}
    </main>
  </div>
}

createRoot(document.getElementById("root")!).render(<App/>)
