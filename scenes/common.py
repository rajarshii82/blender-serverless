"""Shared Blender setup for every scene script: render device, output settings and parameters.

Scene scripts run inside Blender (`blender --background --python <script>`); the handler passes settings through
environment variables: RENDER_DIR, RENDER_FRAMES, RENDER_FPS, RENDER_WIDTH, RENDER_HEIGHT, RENDER_PARAMS (JSON),
and optionally RENDER_DEVICE=CPU for local tests on machines without an NVIDIA GPU."""
import json
import os

import bpy


def params() -> dict:
    return json.loads(os.environ.get("RENDER_PARAMS") or "{}")


def setup_device(scene) -> str:
    """OptiX GPU on RunPod, CUDA as fallback; CPU only when RENDER_DEVICE=CPU asks for it (never silently on RunPod)."""
    scene.render.engine = "CYCLES"
    if os.environ.get("RENDER_DEVICE", "").upper() == "CPU":
        scene.cycles.device = "CPU"
        return "CPU"
    prefs = bpy.context.preferences.addons["cycles"].preferences
    for kind in ("OPTIX", "CUDA"):
        try:
            prefs.compute_device_type = kind
        except TypeError:
            continue
        prefs.get_devices()
        found = False
        for device in prefs.devices:
            device.use = device.type == kind
            if device.use:
                found = True
                print("GPU:", kind, device.name, flush=True)
        if found:
            scene.cycles.device = "GPU"
            return kind
    raise RuntimeError("No OptiX or CUDA GPU detected")


def setup_output(scene, transparent=False):
    scene.render.resolution_x = int(os.environ["RENDER_WIDTH"])
    scene.render.resolution_y = int(os.environ["RENDER_HEIGHT"])
    scene.render.resolution_percentage = 100
    scene.render.fps = int(os.environ["RENDER_FPS"])
    scene.frame_start = 1
    scene.frame_end = int(os.environ["RENDER_FRAMES"])
    scene.render.film_transparent = transparent
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA" if transparent else "RGB"
    scene.render.filepath = os.path.join(os.environ["RENDER_DIR"], "frame_")
