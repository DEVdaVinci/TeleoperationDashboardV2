"""SO-101 position-priority IK and measured fixed-step feedback."""
import cv2
import mujoco as mj
import numpy as np

from contracts import Target, valid_target
from motion import MODEL_DIR, matrix_from_xyzw, quaternion, rotation_vector

HOME = np.array([0., -.9, 1.1, .25, 0., .6])


class Robot:
    def __init__(self):
        self.model = mj.MjModel.from_xml_path(str(MODEL_DIR / "so101.xml"))
        self.data = mj.MjData(self.model)
        self.ik = mj.MjData(self.model)
        self.site = self.model.site("gripperframe").id
        self.data.qpos[:] = self.data.ctrl[:] = HOME
        mj.mj_forward(self.model, self.data)
        self.remaining = 0.
        # Avoid offscreen multisampling and a separate shadow pass on llvmpipe.
        self.model.vis.quality.offsamples = 0
        self.model.vis.quality.shadowsize = 256
        self.model.vis.global_.offwidth = 448
        self.model.vis.global_.offheight = 288
        self.view = mj.MjData(self.model)
        self.renderer = None
        # Straight ahead is +X. The camera's image-right vector points along -Y.
        self.camera = mj.MjvCamera()
        self.camera.azimuth = 0
        self.camera.elevation = -35
        pitch = np.deg2rad(-self.camera.elevation)
        self.forward = np.array([np.cos(pitch), 0, -np.sin(pitch)])
        self.up = np.array([np.sin(pitch), 0, np.cos(pitch)])
        self.mesh = self.model.geom_dataid >= 0
        bounds = self.model.geom_aabb[self.mesh]
        corners = np.indices((2, 2, 2)).reshape(3, -1).T * 2 - 1
        self.corners = bounds[:, None, :3] + corners * bounds[:, None, 3:]
        self.model.vis.headlight.ambient[:] = [.34, .37, .41]
        self.model.vis.headlight.diffuse[:] = [.64, .64, .62]
        self.model.vis.headlight.specular[:] = .22
        self.model.vis.rgba.fog[:] = [.047, .075, .11, 1]
        self.model.vis.map.fogstart = .74 / self.model.stat.extent
        self.model.vis.map.fogend = 1.45 / self.model.stat.extent
        self.hold()

    def pose(self, data):
        return data.site_xpos[self.site].copy(), data.site_xmat[self.site].reshape(3, 3).copy()

    def hold(self):
        # Invalidate both the previous control ramp and the solver seed.
        self.goal = self.data.qpos.copy()
        self.data.ctrl[:] = self.goal
        self.request, self.orientation = self.pose(self.data)
        self.limited = False
        self.held = True

    def solve(self, seed, weight):
        jac = np.zeros((6, 6))
        prior = seed[:5]
        joints = seed.copy()
        low, high = self.model.jnt_range[:5].T
        low = np.maximum(low, [-1.9, -1.74, .05, -1.65, -2.7])
        for _ in range(14):
            self.ik.qpos[:] = joints
            mj.mj_forward(self.model, self.ik)
            pos, rot = self.pose(self.ik)
            mj.mj_jacSite(self.model, self.ik, jac[:3], jac[3:], self.site)
            # Five controlled arm axes for a six-axis pose. Keep the jaw independent.
            J = jac[:, :5].copy()
            J[3:] *= weight
            error = np.r_[self.request - pos, weight * rotation_vector(self.orientation @ rot.T)]
            regularizer = .0006 * (prior - joints[:5]) + .0011 * (HOME[:5] - joints[:5])
            step = np.linalg.solve(J.T @ J + .0017 * np.eye(5), J.T @ error + regularizer)
            joints[:5] = np.clip(joints[:5] + np.clip(step, -.14, .14), low, high)
        self.ik.qpos[:] = joints
        mj.mj_forward(self.model, self.ik)
        return joints, np.linalg.norm(self.pose(self.ik)[0] - self.request)

    def apply(self, target: Target):
        if not valid_target(target):
            self.hold()
            raise ValueError("invalid target")
        self.request = np.array(target["xyz_m"])
        self.orientation = matrix_from_xyzw(target["quat_xyzw"])
        if self.held:
            # Applying the measured pose during re-pairing must be an exact
            # no-op for the arm. The IK home prior can move even a perfect fit.
            position, rotation = self.pose(self.data)
            if (np.allclose(self.request, position, rtol=0., atol=1e-9)
                    and np.allclose(self.orientation, rotation, rtol=0., atol=1e-9)):
                self.goal = self.data.qpos.copy()
                self.goal[5] = target["gripper_rad"]
                self.held = False
                return
        trial, residual = self.solve(self.goal, .055)
        self.limited = bool(residual > .038)
        if self.limited:
            fallback, alt = self.solve(HOME, .016)
            if alt < residual:
                trial = fallback
        self.goal = trial
        self.goal[5] = target["gripper_rad"]
        self.held = False

    def step(self, seconds):
        self.remaining += seconds
        dt = self.model.opt.timestep
        while self.remaining + 1e-12 >= dt:
            if not self.held:
                self.data.ctrl[:] += np.clip(self.goal - self.data.ctrl, -.022, .022)
            mj.mj_step(self.model, self.data)
            self.remaining -= dt
        mj.mj_forward(self.model, self.data)

    def state(self):
        position, rotation = self.pose(self.data)
        angular = np.linalg.norm(rotation_vector(self.orientation @ rotation.T))
        return dict(xyz_m=position.tolist(), quat_xyzw=np.roll(quaternion(rotation), -1).tolist(),
                    joints_rad=self.data.qpos.tolist(), controls_rad=self.data.ctrl.tolist(),
                    position_error_mm=float(np.linalg.norm(position - self.request) * 1000),
                    rotation_error_deg=float(np.degrees(angular)), limited=self.limited)

    def frame_workspace(self, request):
        """Keep the home view fixed until the full arm or request needs more room."""
        center = np.array([.15, 0, .064])
        distance = .59
        # Transform mesh bounding boxes rather than reading all STL vertices.
        rotations = self.view.geom_xmat[self.mesh].reshape(-1, 3, 3)
        corners = self.corners @ rotations.transpose(0, 2, 1)
        corners += self.view.geom_xpos[self.mesh, None]
        points = np.vstack((corners.reshape(-1, 3), request)) - center
        depth = distance + points @ self.forward
        height = points @ self.up
        # Reserve a 7% inset along each edge. Expand only where needed.
        slope = .86 * np.tan(np.deg2rad(self.model.vis.global_.fovy / 2))
        top = max(0., np.max(height - slope * depth))
        bottom = max(0., np.max(-height - slope * depth))
        aspect = self.model.vis.global_.offwidth / self.model.vis.global_.offheight
        sideways = np.max(np.abs(points[:, 1]) / (slope * aspect) - depth)
        self.camera.lookat[:] = center + self.up * (top - bottom) / 2
        self.camera.distance = distance + max((top + bottom) / (2 * slope), sideways)

    @staticmethod
    def studio(scene):
        """Render-only floor and 100 mm guides. No physics geoms or contacts."""
        scene.flags[mj.mjtRndFlag.mjRND_FOG] = True

        def box(position, half_size, rgb):
            geom = scene.geoms[scene.ngeom]
            mj.mjv_initGeom(geom, mj.mjtGeom.mjGEOM_BOX, np.array(half_size, float),
                            np.array(position, float), np.eye(3).flatten(),
                            np.array([*rgb, 1], np.float32))
            geom.emission = .65
            scene.ngeom += 1

        box([.5, 0, -.007], [3, 3, .003], [.073, .102, .143])
        for i in range(-12, 18):
            rgb = [.105, .146, .192] if i else [.15, .202, .245]
            box([i * .1, 0, -.0034], [.00065, 2, .0004], rgb)
            box([.5, i * .1, -.0034], [2, .00065, .0004], rgb)

    @staticmethod
    def markers(image, scene, request, measured):
        # Draw at the actual perspective projection. A physical marker inside
        # the gripper would be invisible, especially when both poses coincide.
        left, right = scene.camera
        eye = .5 * (left.pos + right.pos)
        center = np.array(image.shape[1::-1]) / 2
        focal = center[1] * left.frustum_near / left.frustum_top

        def pixel(point):
            delta = point - eye
            offset = np.array([-delta[1], -delta @ left.up])
            return np.rint(center + focal * offset / (delta @ left.forward)).astype(int)

        goal, actual = pixel(request), pixel(measured)
        navy = (22, 19, 12)
        cv2.circle(image, goal, 7, navy, 4, cv2.LINE_AA)
        cv2.circle(image, goal, 7, (71, 158, 255), 2, cv2.LINE_AA)
        cv2.circle(image, actual, 5, navy, -1, cv2.LINE_AA)
        cv2.circle(image, actual, 3, (181, 235, 43), -1, cv2.LINE_AA)

    def render(self, snapshot=None, request=None):
        """Render from a detached joint sample on the GL context owner's thread."""
        if snapshot is None:
            snapshot, request = self.state(), self.request.copy()
        self.view.qpos[:] = snapshot["joints_rad"]
        mj.mj_forward(self.model, self.view)
        if self.renderer is None:
            self.renderer = mj.Renderer(self.model, 288, 448)
        self.frame_workspace(request)
        self.renderer.update_scene(self.view, camera=self.camera)
        scene = self.renderer.scene
        scene.flags[mj.mjtRndFlag.mjRND_SHADOW] = False
        self.studio(scene)
        image = cv2.cvtColor(self.renderer.render(), cv2.COLOR_RGB2BGR)
        self.markers(image, scene, request, self.pose(self.view)[0])
        ok, jpeg = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 82])
        if not ok:
            raise RuntimeError("JPEG encode failed")
        return jpeg.tobytes()

    def close(self):
        if self.renderer is not None:
            self.renderer.close()
            self.renderer = None
