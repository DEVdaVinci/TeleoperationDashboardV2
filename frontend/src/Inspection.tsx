import type { Point, Sample } from './types'
import './Inspection.css'

const fingers = [
  [0, 1, 2, 3, 4], [0, 5, 6, 7, 8], [5, 9, 10, 11, 12],
  [9, 13, 14, 15, 16], [13, 17, 18, 19, 20], [17, 0],
]
const mint = '#52e2bc'
const orange = '#ffac65'
const joints = ['Shoulder pan', 'Shoulder lift', 'Elbow', 'Wrist flex', 'Wrist roll', 'Gripper']
type XY = [number, number]

function trace(points: XY[], color: string, key: string | number) {
  return <polyline key={key} points={points.join(' ')} stroke={color}
    strokeWidth={2} strokeLinejoin="round" fill="none" />
}

function skeleton(points: XY[]) {
  if (points.length !== 21) return null
  return <>
    {fingers.map((chain, i) => trace(chain.map(j => points[j]), mint, i))}
    {points.map(([x, y], i) => <circle key={i} cx={x} cy={y} r={i % 4 ? 2.6 : 4}
      fill={i === 4 || i === 8 ? orange : '#cffbf0'} stroke="#131a23" strokeWidth={1} />)}
  </>
}

export function CameraMap({sample, mirror}: {sample: Sample; mirror: boolean}) {
  const {arm, uv, aspect} = sample.observation
  const height = 400 * aspect
  const pixel = ([x, y]: Point): XY => [400 * (mirror ? 1 - x : x), height * y]
  return <svg viewBox={`0 0 400 ${height}`} role="img" aria-label="Camera, arm and hand">
    {sample.camera && <image href={sample.camera} transform={mirror ? "translate(400 0) scale(-1 1)" : undefined}
      width={400} height={height} preserveAspectRatio="none" opacity={.77}/>}
    {arm.length > 0 && trace(arm.map(pixel), orange, 'arm')}
    {arm.map((point, i) => <circle key={i} cx={pixel(point)[0]} cy={pixel(point)[1]}
      r={4} fill={orange} stroke="#131a23"/>)}
    {skeleton(uv.map(pixel))}
  </svg>
}

function SpatialMap({points, camera}: {points: Point[], camera: boolean}) {
  const scale = camera ? 255 : 710
  const origin = camera ? [116, 80] : [200, 149]
  function project([x, y, z]: Point): XY {
    return [origin[0] + scale * (.86 * x + .5 * z), origin[1] + scale * (y - .2 * x + .34 * z)]
  }
  const axes = [[.3, 0, 0], [0, .3, 0], [0, 0, .3]]
  const wrist = points[0]
  return <svg viewBox="0 0 400 240" role="img"
    aria-label={camera ? 'Estimated hand position from camera' : 'Wrist-relative landmarks'}>
    <g className="inspect-grid">
      {Array.from({length: 11}, (_, i) => {
        const step = (i - 5) / 10
        return <g key={i}>
          <line x1={project([step, 0, -.5])[0]} y1={project([step, 0, -.5])[1]}
            x2={project([step, 0, 1])[0]} y2={project([step, 0, 1])[1]} />
          <line x1={project([-.5, 0, step])[0]} y1={project([-.5, 0, step])[1]}
            x2={project([.5, 0, step])[0]} y2={project([.5, 0, step])[1]} />
        </g>
      })}
    </g>
    {axes.map((vector, i) => {
      const end = project(vector.map(v => v * 154 / scale))
      return <g key={i}>
        {trace([project([0, 0, 0]), end], ['#ec8c7b', '#8db8ec', '#c1afee'][i], 'axis')}
        <text x={end[0]+4} y={end[1]+4}>{'XYZ'[i]}</text>
      </g>
    })}
    {camera && wrist && <polyline points={[project([0,0,0]),project(wrist)].join(' ')}
      fill="none" stroke={orange} strokeDasharray="4 4"/>}
    {skeleton(points.map(project))}
  </svg>
}

function JointReadout({sample}: {sample: Sample | null}) {
  const degrees = (angle: number) => (angle * 180 / Math.PI).toFixed(1) + '°'
  return <section>
    <h3>Joint feedback <span>SO-101</span></h3>
    <table>
      <thead><tr><th>Axis</th><th>Control</th><th>Measured</th></tr></thead>
      <tbody>{joints.map((name, i) => <tr key={name}>
        <th>{name}</th>
        <td>{sample ? degrees(sample.robot.controls_rad[i]) : '—'}</td>
        <td>{sample ? degrees(sample.robot.joints_rad[i]) : '—'}</td>
      </tr>)}</tbody>
    </table>
  </section>
}

function PoseReadout({sample}: {sample: Sample | null}) {
  const robot = sample?.robot, target = sample?.target
  const xyz = (point?: Point) => point?.map(n => (1000*n).toFixed(1)).join('  ') ?? '—'
  const quat = (point?: Point) => point?.map(n => n.toFixed(3)).join('  ') ?? '—'
  return <section>
    <h3>Tool pose <span className={robot?.limited ? 'inspect-limit' : ''}>
      {!robot ? 'Idle' : robot.limited ? 'IK limited' : target ? 'IK active' : 'No target'}
    </span></h3>
    <table>
      <thead><tr><th>Robot base</th><th>XYZ · mm</th><th>Quaternion · XYZW</th></tr></thead>
      <tbody>
        <tr><th>Requested</th><td>{xyz(target?.xyz_m)}</td><td>{quat(target?.quat_xyzw)}</td></tr>
        <tr><th>Measured</th><td>{xyz(robot?.xyz_m)}</td><td>{quat(robot?.quat_xyzw)}</td></tr>
      </tbody>
    </table>
    <div className="inspect-delta">
      <div>Position error<b>{robot ? robot.position_error_mm.toFixed(1) + ' mm' : '—'}</b></div>
      <div>Rotation error<b>{robot ? robot.rotation_error_deg.toFixed(1) + '°' : '—'}</b></div>
      <div>Gripper request<b>{target ? (target.gripper_rad*180/Math.PI).toFixed(1) + '°' : '—'}</b></div>
    </div>
  </section>
}

export default function Inspection({sample, mirror}: {sample: Sample | null; mirror: boolean}) {
  const obs = sample?.observation
  return <div className="inspect">
    <div className="inspect-views">
      <section>
        <h3>Landmarks <span>{sample ? 'Frame ' + sample.frame : '2D'}</span></h3>
        <div className="inspect-view">{sample && <CameraMap sample={sample} mirror={mirror}/>}</div>
        <p>{obs?.tracked ? sample?.side + ' hand' : 'Awaiting hand'} · {obs?.hands ?? 0} detected</p>
      </section>
      <section>
        <h3>Wrist coordinates <span>3D</span></h3>
        <div className="inspect-view"><SpatialMap points={obs?.local ?? []} camera={false}/></div>
        <p>Wrist origin · 100 mm grid</p>
      </section>
      <section>
        <h3>Camera coordinates <span>3D estimate</span></h3>
        <div className="inspect-view"><SpatialMap points={obs?.camera ?? []} camera/></div>
        <p>{obs?.camera[0] ? 'Wrist depth ≈ ' + Math.round(obs.camera[0][2] * 1000) + ' mm'
                            : 'Approximate depth'} · 100 mm grid</p>
      </section>
    </div>
    <div className="inspect-values">
      <PoseReadout sample={sample}/>
      <JointReadout sample={sample}/>
    </div>
  </div>
}
