import type {Invert} from "./types"

// The signs describe the robot base. The webcam mirror only affects rendering.
const movement = [
  {axis:"x", pair:"Forward / back", hand:"Toward webcam", robot:["forward", "back"], positive:true},
  {axis:"y", pair:"Right / left", hand:"Hand right", robot:["right", "left"], positive:false},
  {axis:"z", pair:"Up / down", hand:"Hand up", robot:["up", "down"], positive:true},
] as const

type Props = {
  invert:Invert
  disabled:boolean
  onChange:(axis:keyof Invert)=>void
}

export default function Directions({invert, disabled, onChange}: Props) {
  return <section className="panel directions" aria-labelledby="directions-title">
    <div className="direction-intro">
      <h2 id="directions-title">Movement directions</h2>
      <span>Edits pause following until you resume.</span>
    </div>
    {movement.map(({axis, pair, hand, robot, positive})=>{
      const reversed = invert[axis]
      const sign = positive !== reversed ? "+" : "−"
      const name = axis.toUpperCase()
      return <label key={axis} className={"direction"+(reversed?" inverted":"")}>
        <span className="mapping">
          <b>{name} · {pair}</b>
          <span id={"sense-"+axis}>{hand} → {robot[reversed ? 1 : 0]} ({sign}{name})</span>
        </span>
        <span className="invert">
          <input type="checkbox" checked={reversed} disabled={disabled}
            aria-label={`Invert ${name} · ${pair}`} aria-describedby={"sense-"+axis}
            onChange={()=>onChange(axis)}/>
          Invert
        </span>
      </label>
    })}
  </section>
}
