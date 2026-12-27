import {capture} from "./capture"
import type {Invert, Sample, RecordingState} from "./types"

export type Message = {type:string; state:string; reason:string; action:string; seq:number;
  invert?:Invert; resume_required?:boolean; applied_seq?:number;
  ok:boolean; recording:RecordingState; camera:string; preview:string; session:string}

function socket(path:string) {
  return new WebSocket("ws://" + location.host + "/ws/" + path)
}

export class Link {
  readonly life = new AbortController()
  private control?: WebSocket
  private preview?: WebSocket
  private seq = 0
  private pending = new Map<number,number>()
  private telemetry = new Map<number,Sample>()
  private images = new Map<number,Pick<Sample,"camera"|"robotImage">>()
  private latest = 0
  private pong = performance.now()
  private beat = 0
  private deadline = 0
  private waiting = 0

  constructor(private status:(m:Message,ms?:number)=>void, private show:(s:Sample)=>void,
              private failure:(error:string)=>void) {}

  async connect(side:string, source:"webcam"|File, video:HTMLVideoElement, gain:string) {
    this.deadline = window.setTimeout(()=>this.fail("Station startup timed out. Check Docker and model setup."),47000)
    try {
      const response = await fetch("/api/health/", {signal:this.life.signal})
      if (!response.ok) throw Error("Station unavailable")
      const channel = this.control = socket("control/?gain="+gain+"&side="+side+"&source="+(source==="webcam"?"webcam":"clip"))
      channel.onclose = () => this.fail("Station disconnected. Check that Docker is running, then connect again.")
      channel.onmessage = event => {
        if(this.life.signal.aborted) return
        const data = JSON.parse(event.data)
        if(data.type==="ready") {
          clearTimeout(this.deadline)
          this.pong = performance.now()
          this.beat = window.setInterval(()=>{
            if(performance.now()-this.pong>4500) return this.fail("Station heartbeat lost")
            if(channel.readyState===1) channel.send(JSON.stringify({type:"tick"}))
          },400)
          this.waiting=window.setTimeout(()=>this.fail("Camera permission or video timed out. Allow video and retry."),53000)
          const stream = this.preview = socket("preview/")
          stream.binaryType = "arraybuffer"
          stream.onopen = ()=>stream.send(JSON.stringify({token:data.preview}))
          stream.onmessage = event=>this.picture(event.data)
          stream.onclose = ()=>this.fail("Robot preview closed")
          capture(source,data.camera,video,this.life.signal,msg=>this.fail(msg))
            .catch(err=>this.fail(err.message))
        } else if(data.type==="pong") {
          this.pong = performance.now()
          return
        } else if(data.type==="frame") {
          this.telemetry.set(data.frame,data)
          this.join(data.frame)
          return
        } else if(data.type==="busy" || data.type==="error") {
          this.fail(data.reason || "Station unavailable")
          return
        } else if(data.type==="ack"){
          const start = this.pending.get(data.seq)
          this.pending.delete(data.seq)
          this.status(data,start==null?undefined:performance.now()-start)
          return
        }
        this.status(data)
      }
    } catch(err) {this.fail(String(err))}
  }

  private picture(buffer:ArrayBuffer) {
    if(this.life.signal.aborted) return
    const offset = new DataView(buffer).getUint32(0)+4
    const {frame,camera_bytes} = JSON.parse(new TextDecoder().decode(buffer.slice(4,offset)))
    function jpeg(start:number,end?:number) {
      return URL.createObjectURL(new Blob([buffer.slice(start,end)],{type:"image/jpeg"}))
    }
    this.images.set(frame,{camera:jpeg(offset,offset+camera_bytes),robotImage:jpeg(offset+camera_bytes)})
    this.join(frame)
  }

  private join(frame:number) {
    const row = this.telemetry.get(frame)
    const urls = this.images.get(frame)
    if(row && urls){
      clearTimeout(this.waiting)
      this.show({...row,...urls})
      this.latest = frame
      this.preview?.send(JSON.stringify({frame}))
    }
    for(const n of this.images.keys()) {
      if(n>this.latest && n<frame-12 && !this.telemetry.has(n)) {
        this.preview?.send(JSON.stringify({frame:n}))
        this.latest=n
      }
    }
    for(const n of this.telemetry.keys()) {
      if(n<=this.latest || this.telemetry.size>12) this.telemetry.delete(n)
    }
    for(const [n,pair] of this.images) {
      if(n < this.latest || this.images.size>2) {
        URL.revokeObjectURL(pair.camera)
        URL.revokeObjectURL(pair.robotImage)
        this.images.delete(n)
      }
    }
  }

  command(action:string, invert?:Invert) {
    if(this.control?.readyState!==WebSocket.OPEN) return
    this.pending.set(++this.seq,performance.now())
    this.control.send(JSON.stringify({action,seq:this.seq,invert}))
    return this.seq
  }

  private fail(text:string) {
    if(!this.life.signal.aborted) {
      this.close()
      this.failure(text)
    }
  }

  close() {
    if(this.life.signal.aborted)return
    clearTimeout(this.deadline)
    clearTimeout(this.waiting)
    clearInterval(this.beat)
    this.control?.close()
    this.life.abort()
    this.preview?.close()
    for(const pair of this.images.values()){
      URL.revokeObjectURL(pair.camera)
      URL.revokeObjectURL(pair.robotImage)
    }
    this.images.clear()
    this.telemetry.clear()
  }
}
