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
        self.camera = mj.MjvCamera()
        self.camera.lookat[:] = [.16, 0, .16]
        self.camera.distance = .76
        self.camera.azimuth = 0
        self.camera.elevation = -19
        self.model.vis.headlight.ambient[:] = .52
        self.model.vis.headlight.diffuse[:] = .7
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

    def render(self, snapshot=None, request=None):
        """Render from a detached joint sample on the GL context owner's thread."""
        if snapshot is None:
            snapshot, request = self.state(), self.request.copy()
        self.view.qpos[:] = snapshot["joints_rad"]
        mj.mj_forward(self.model, self.view)
        if self.renderer is None:
            self.renderer = mj.Renderer(self.model, 288, 448)
        self.renderer.update_scene(self.view, camera=self.camera)
        scene = self.renderer.scene
        scene.flags[mj.mjtRndFlag.mjRND_SHADOW] = False
        for point, color, size in [(request, [1, .52, .08, .9], .012),
                                   (self.pose(self.view)[0], [0, 1, .85, 1], .009)]:
            geom = scene.geoms[scene.ngeom]
            mj.mjv_initGeom(geom, mj.mjtGeom.mjGEOM_SPHERE, np.full(3, size), point,
                            np.eye(3).flatten(), np.array(color, np.float32))
            scene.ngeom += 1
        image = cv2.cvtColor(self.renderer.render(), cv2.COLOR_RGB2BGR)
        ok, jpeg = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 82])
        if not ok:
            raise RuntimeError("JPEG encode failed")
        return jpeg.tobytes()

    def close(self):
        if self.renderer is not None:
            self.renderer.close()
            self.renderer = None
