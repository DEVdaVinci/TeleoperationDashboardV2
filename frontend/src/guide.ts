import type {Invert, Sample} from "./types"

export const defaults:Invert = {x:false, y:false, z:false}
const key = "relay.directions"

export function sameDirections(a:Invert | undefined, b:Invert) {
  return a?.x===b.x && a.y===b.y && a.z===b.z
}

export function loadDirections():Invert {
  try {
    const saved = JSON.parse(localStorage.getItem(key) || "null")
    if (saved && typeof saved.x==="boolean" && typeof saved.y==="boolean" && typeof saved.z==="boolean") {
      return {x:saved.x, y:saved.y, z:saved.z}
    }
  } catch { /* Private browsing can restrict storage. */ }
  return defaults
}

export function saveDirections(value:Invert) {
  try {localStorage.setItem(key,JSON.stringify(value))}
  catch { /* The selected settings still apply to this page. */ }
}

export type Guide = {
  sample:Sample|null; side:string; phase:string; online:boolean; locked:boolean
  armed:boolean; stale:boolean; tracking:boolean; calibrated:boolean
  frozen:boolean; notice:string; manual:boolean; paused:string
  changing?:boolean; changed?:string
}

function reason(key:string,side:string){
  switch(key){
    case "arm_hidden":
    case "body_missing": return "Show your "+side+" wrist and part of the forearm. Relax the shoulder."
    case "wrist_hidden": return "Turn your wrist toward the camera and uncover your fingers."
    case "hand_conflict": return "Show your "+side+" palm to the camera. Turn it slowly."
    case "ambiguous": return "Separate your hands so each wrist is visible."
    case "hand_outside": return "Move back inside the camera edges."
    case "wrist_far": return "Keep your "+side+" hand and forearm in the same view."
    case "low_confidence": return "Improve the lighting and show your palm."
    case "expired":
    case "camera_timeout": return "The camera feed fell behind. Wait for fresh frames."
    case "operator_timeout": return "The connection paused. Keep this tab in front."
    case "invalid_target": return "The pose could not be mapped. Relax your wrist and try again."
    case "operator": return "You pressed Hold."
    default: return "Bring your "+side+" hand into view, fingers and wrist visible."
  }
}

export function guidance(g:Guide) {
  const step = (title:string,detail:string)=>({title,detail})
  if (!g.online) return g.notice ? step("Connection ended",g.notice) :
      step("Connect a camera","Select your hand, then click Connect. The robot starts held.")
  if (g.locked) return step("Stopped · motion locked","Reset to unlock. You’ll need a new hand reference.")
  if (g.changing) return step("Updating movement directions","Waiting for the simulator to confirm Hold.")
  if (g.stale) return step("Video stalled · motion paused","Check the camera. Reconnect if the image stays frozen.")
  if (g.frozen) return step("Inspection paused motion","Return to live, then click Resume here to move.")
  if (g.phase==="Negotiating" && !g.sample) return step("Waiting for video","Allow the camera prompt. Close other apps using your webcam.")
  if (!g.sample) return step(g.phase==="Starting"?"Starting the simulator":"Connecting camera",
    "Keep this tab open. Allow camera access if your browser asks.")
  const obs=g.sample.observation
  if (g.changed) {
    const prompt = g.tracking ? "Resume here pairs this hand position with the held pose." :
      obs.tracked ? "Keep your hand steady, then click Resume here." : "Show your "+g.side+" hand, then click Resume here."
    return step("Hold · "+g.changed, prompt)
  }
  if (g.armed && g.sample.robot.limited) return step("Following · reach limited","Move closer to neutral. Use Hold to pick a new starting point.")
  if (g.armed) return obs.association==="continuity" ?
    step("Following · wrist partly hidden","Show the wrist again to maintain tracking.") :
    step("Following your "+g.side+" hand","Move slowly. Rotate your wrist or pinch to close the gripper.")
  if (!g.tracking) return step(obs.tracked?"Hold steady":g.calibrated?"Paused · tracking lost":"Looking for your "+g.side+" hand",
    obs.tracked?"Waiting for three steady frames.":reason(obs.tracking_reason||g.sample.robot.reason,g.side))
  if (g.notice) return step("Motion held",g.notice)
  if (g.manual) return step("Neutral saved · robot held","Arm uses your saved hand reference. Keep your palm at that point.")
  if (g.calibrated) {
    const why = g.paused==="operator"?"You paused":g.paused==="tracking_lost"?"Tracking was lost":
      g.paused==="expired"||g.paused==="camera_timeout"?"Video fell behind":"Motion paused"
    return step(why+" · ready to resume","Resume here pairs your current hand with the held tool pose.")
  }
  return step(g.side+" hand ready","Hold your hand comfortably. Start following sets this as neutral and enables motion.")
}
