"""Offline OrienterNet backend; receives images/optics, never native Pan or ground truth."""

from contextlib import contextmanager
import importlib.metadata
import math
import os
from pathlib import Path
import random
import socket
import subprocess
import sys

from north_analysis import sha256_file

ROOT = Path(__file__).resolve().parent
ASSETS = ROOT / "vision-test"
EXPECTED_WEIGHTS = {
    "orienternet_mgl.ckpt": "47b65161e4ea0a6e4d8f1865dec677dd09756d51fde1435265346d0779d23d23",
    "paramnet_360cities_edina_rpf.pth": "58fe0285fe5d4592aec77e9ef57ac94273deb79bcb99f27d08bae68a2d1efc4a",
}


@contextmanager
def offline_network():
    originals = socket.socket.connect, socket.socket.connect_ex, socket.create_connection
    def blocked(*args, **kwargs):
        raise RuntimeError("Network access is disabled during inference; provision local assets first")
    socket.socket.connect = socket.socket.connect_ex = socket.create_connection = blocked
    try:
        yield
    finally:
        socket.socket.connect, socket.socket.connect_ex, socket.create_connection = originals


def source_provenance(directory):
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=directory,
                            capture_output=True, text=True, check=True).stdout.strip()
    dirty = subprocess.run(["git", "diff", "--quiet", "HEAD"], cwd=directory).returncode != 0
    return {"commit": commit, "tracked_sources_modified": dirty}


class OrienterBackend:
    def __init__(self, config):
        self.config = config
        os.environ["CUBLAS_WORKSPACE_CONFIG"] = ":4096:8"
        os.environ["TORCH_HOME"] = str(ASSETS / "torch-cache")
        os.environ["MPLBACKEND"] = "Agg"
        for name, expected in EXPECTED_WEIGHTS.items():
            if sha256_file(ASSETS / "models" / name) != expected:
                raise ValueError("Model weights failed the published-experiment hash check")
        cache = ASSETS / "torch-cache/hub/checkpoints"
        cache.mkdir(parents=True, exist_ok=True)
        name = "paramnet_360cities_edina_rpf.pth"
        if not (cache / name).exists():
            os.link(ASSETS / "models" / name, cache / name)
        if sha256_file(cache / name) != EXPECTED_WEIGHTS[name]:
            raise ValueError("Cached calibration weights differ from the declared weights")
        sys.path[:0] = [str(ASSETS / "OrienterNet"), str(ASSETS / "PerspectiveFields")]
        import cv2
        import numpy as np
        import torch
        from maploc.demo import Demo
        from maploc.models.voting import argmax_xyr, fuse_gps
        from maploc.osm.tiling import TileManager
        from maploc.osm.viz import Colormap
        from maploc.utils.geo import BoundaryBox, Projection
        from maploc.utils.wrappers import Camera
        self.cv2, self.np, self.torch, self.Camera = cv2, np, torch, Camera
        self.argmax_xyr, self.fuse_gps = argmax_xyr, fuse_gps
        seed = config["seed"]
        random.seed(seed)
        np.random.seed(seed)
        torch.manual_seed(seed)
        torch.set_num_threads(4)
        torch.use_deterministic_algorithms(True)
        torch.backends.cudnn.benchmark = False
        torch.backends.cudnn.deterministic = True
        torch.backends.cudnn.allow_tf32 = False
        torch.backends.cuda.matmul.allow_tf32 = False
        self.device = config["device"]
        if self.device == "cuda" and not torch.cuda.is_available():
            raise ValueError("Configured CUDA device is unavailable; no silent CPU fallback")
        self.demo = Demo(str(ASSETS / "models/orienternet_mgl.ckpt"),
                         device=self.device, num_rotations=config["rotations"])
        projection = Projection(config["camera"]["latitude"], config["camera"]["longitude"])
        center = projection.project(np.array([config["camera"]["latitude"],
                                              config["camera"]["longitude"]]))
        bbox = BoundaryBox(center, center) + config["tile_radius_meters"]
        map_path = Path(config["map_file"])
        if not map_path.is_file():
            raise ValueError("OSM file is missing; inference never downloads replacement map data")
        tiles = TileManager.from_bbox(projection, bbox, self.demo.config.model.pixel_per_meter,
                                      path=map_path)
        self.canvas = tiles.query(bbox)
        self.uv_camera = torch.from_numpy(self.canvas.to_uv(center.copy())).to(self.device)
        self.map_rgb = Colormap.apply(self.canvas.raster)
        self.provenance = {
            "backend": "OrienterNet_MGL + PerspectiveFields",
            "weights_sha256": EXPECTED_WEIGHTS,
            "orienternet": source_provenance(ASSETS / "OrienterNet"),
            "perspectivefields": source_provenance(ASSETS / "PerspectiveFields"),
            "python": sys.version.split()[0], "device": self.device,
            "gpu": torch.cuda.get_device_name(0) if self.device == "cuda" else None,
            "cuda_runtime": torch.version.cuda,
            "packages": {name: importlib.metadata.version(name) for name in
                         ("torch", "torchvision", "numpy", "opencv-python-headless", "omegaconf")},
            "deterministic_algorithms": True, "tf32": False,
            "network_during_inference": "blocked", "seed": seed,
            "map_nonempty_pixels_per_layer": (self.canvas.raster > 0).sum((1, 2)).tolist(),
            "comparability": "Reproducibility is checked on the same software and hardware; not guaranteed across platforms.",
        }

    def load_image(self, path):
        image = self.cv2.imread(str(path))
        if image is None:
            raise ValueError("Unable to decode declared image")
        image = self.np.ascontiguousarray(image[..., ::-1])
        # EXIF pose, OSD text, native Pan, and independent reference headings are
        # never parsed into model priors. The networks still see the raw pixels.
        gravity, learned_camera = self.demo.calibrator.run(image, focal_length=None, exif=None)
        return image, gravity, learned_camera

    def predict(self, loaded_image, profile):
        image, gravity, camera = loaded_image
        height, width = image.shape[:2]
        if profile["kind"] == "fixed_vfov":
            focal = height / (2 * math.tan(math.radians(profile["vertical_fov_degrees"] / 2)))
            camera = self.Camera.from_dict({"model": "SIMPLE_PINHOLE", "width": width,
                                           "height": height,
                                           "params": [focal, width / 2 + 0.5, height / 2 + 0.5]})
        data = self.demo.prepare_data(image, camera, self.canvas, gravity=gravity)
        data_gpu = {key: value.to(self.device)[None] for key, value in data.items()}
        with self.torch.inference_mode():
            prediction = self.demo.model(data_gpu)
        log_probability = prediction["log_probs"].squeeze(0)
        estimates = []
        for sigma in self.config["gps_sigmas_meters"]:
            fused = self.fuse_gps(log_probability, self.uv_camera,
                                  self.demo.config.model.pixel_per_meter, sigma=sigma)
            probability = fused.exp().sum((0, 1)).cpu().numpy()
            probability = probability / probability.sum()
            if not self.np.all(self.np.isfinite(probability)):
                raise ValueError("Model produced a nonfinite heading posterior")
            angles = self.np.arange(len(probability)) * 360 / len(probability)
            index = int(probability.argmax())
            distances = self.np.abs((angles - angles[index] + 180) % 360 - 180)
            joint = self.argmax_xyr(fused).cpu().numpy()
            estimates.append({
                "gps_sigma_meters": sigma, "heading_degrees": float(angles[index]),
                "joint_heading_degrees": float(joint[2]),
                "mass_within_15_degrees": float(probability[distances <= 15].sum()),
                "normalized_entropy": float(-(probability * self.np.log(probability + 1e-30)).sum()
                                            / math.log(len(probability))),
                "heading_bins_degrees": angles.tolist(), "posterior_mass": probability.tolist(),
            })
        result = {"profile_id": profile["id"], "profile": profile,
                  "roll_pitch_degrees": list(gravity),
                  "vertical_fov_used_degrees": math.degrees(2 * math.atan(height / (2 * float(camera.f[0])))),
                  "intrinsics_physically_validated": False, "estimates": estimates}
        del prediction, data_gpu, log_probability
        if self.device == "cuda":
            self.torch.cuda.empty_cache()
        return result
