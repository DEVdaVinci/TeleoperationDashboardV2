export type Invert = {x:boolean; y:boolean; z:boolean}
export type Point = number[]
export type Target = {xyz_m: Point; quat_xyzw: Point; gripper_rad: number}
export type RecordingState = {
  recording:boolean; state:string; frames:number; dropped:number; size_bytes:number
  limit_bytes:number; reason:string; id:string|null
}
export type Sample = {
  type:"frame"; session:string; stream:string; frame:number; side:"Left"|"Right"
  settings:{gain?:number; depth:string; invert?:Invert}; resume_required?:boolean; source:string; decoded_ms:number; seq:number; stable:boolean; calibration:number
  neutral:unknown; target:Target|null; state:string; rejected:string
  observation:{
    association?:"wrist"|"continuity"|"none"; tracking_reason?:string
    tracked:boolean; arm:Point[]; uv:Point[]; world:Point[]; hands:number; label:string|null
    local:Point[]; camera:Point[]; depth_mode:string; aspect:number
  }
  robot:{
    xyz_m:Point; quat_xyzw:Point; joints_rad:Point; controls_rad:Point
    position_error_mm:number; rotation_error_deg:number; limited:boolean
    state:string; reason:string; rejected:string; applied_seq:number; measured_ms:number
  }
  timing:{queue_ms:number; camera_ms:number; render_ms:number; pose_ms:number; sim_ms:number; age_ms:number; measured_ms:number}
  stats:{
    decoded_frames:number; dropped_waiting_frames:number; input_size:number[]
    last_frame_age_ms:number; decode_fps:number; pts_ms:number|null
  }
  recording:RecordingState; camera:string; robotImage:string
}
