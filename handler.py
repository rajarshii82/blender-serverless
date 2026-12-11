"""RunPod serverless worker: renders a Blender scene to video and uploads it to S3.

Input:
  {"action": "health"}                                   -> Blender version, GPU, S3 bucket configured; no render
  {"action": "url", "s3_key": "blender/..."}             -> a fresh download link for an earlier render; no render
  {"action": "render", "scene": "glass_shatter",         -> renders and returns a presigned video_url
   "frames": 72, "fps": 24, "width": 1280, "height": 720,
   "params": {...scene settings...}}
"action" defaults to "render" and "scene" to "cube" (the original test scene), so older requests still work.
Transparent renders come back as ProRes 4444 .mov (with alpha) for compositing; everything else as H.264 .mp4."""
import json
import os
import subprocess
import tempfile
import uuid

VERSION = "0.2.2"  # reported by the health action, to confirm which build a worker runs
HERE = os.path.dirname(os.path.abspath(__file__))
SCENES = {
    "cube": os.path.join(HERE, "test_scene.py"),
    "glass_shatter": os.path.join(HERE, "scenes", "glass_shatter.py"),
}


def number(params, key, low, high, kind=float):
    if key not in params:
        return
    value = params[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not (low <= value <= high):
        raise ValueError(f"params.{key} must be a number from {low} to {high}")
    params[key] = kind(value)


def scene_params(scene: str, raw, frames: int) -> dict:
    """Only known settings, each in a safe range; unknown keys are rejected so typos don't silently do nothing."""
    params = dict(raw or {})
    if not isinstance(raw or {}, dict):
        raise ValueError("params must be an object")
    if scene == "cube":
        if params:
            raise ValueError("the cube scene takes no params")
        return params
    allowed = {"shards", "impact", "impact_frame", "slow_motion", "break_radius", "force", "seed", "samples", "transparent"}
    unknown = sorted(set(params) - allowed)
    if unknown:
        raise ValueError(f"unknown glass_shatter params: {', '.join(unknown)}")
    number(params, "shards", 40, 300, int)
    number(params, "impact_frame", 2, max(2, frames - 1), int)
    number(params, "slow_motion", 0.05, 1.0)
    number(params, "break_radius", 0.1, 1.2)
    number(params, "force", 0, 400)
    number(params, "seed", 0, 2**31 - 1, int)
    number(params, "samples", 4, 512, int)
    if "impact" in params:
        impact = params["impact"]
        if not (isinstance(impact, list) and len(impact) == 2
                and all(isinstance(v, (int, float)) and not isinstance(v, bool) and -0.9 <= v <= 0.9 for v in impact)):
            raise ValueError("params.impact must be [u, v] with each value from -0.9 to 0.9")
    if "transparent" in params and not isinstance(params["transparent"], bool):
        raise ValueError("params.transparent must be true or false")
    return params


def settings(data: dict) -> dict:
    frames = int(data.get("frames", 48))
    fps = int(data.get("fps", 24))
    width = int(data.get("width", 1280))
    height = int(data.get("height", 720))
    if not (1 <= frames <= 720 and 1 <= fps <= 60 and 64 <= width <= 3840 and 64 <= height <= 2160
            and width % 2 == 0 and height % 2 == 0):
        raise ValueError("Invalid render settings")
    scene = data.get("scene", "cube")
    if scene not in SCENES:
        raise ValueError(f"unknown scene {scene!r}; choose one of {', '.join(SCENES)}")
    return {"frames": frames, "fps": fps, "width": width, "height": height, "scene": scene,
            "params": scene_params(scene, data.get("params"), frames)}


def encode_command(work: str, fps: int, transparent: bool) -> tuple[list, str, str]:
    frames = os.path.join(work, "frame_%04d.png")
    if transparent:
        output = os.path.join(work, "output.mov")
        codec = ["-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le", "-vendor", "apl0"]
        content_type = "video/quicktime"
    else:
        output = os.path.join(work, "output.mp4")
        codec = ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18", "-movflags", "+faststart"]
        content_type = "video/mp4"
    return ["ffmpeg", "-y", "-framerate", str(fps), "-start_number", "1", "-i", frames, *codec, output], output, content_type


def run(command, timeout, env=None):
    """Runs a step; on failure the error carries the end of its log (RunPod shows it in the job's error)."""
    result = subprocess.run(command, env=env, timeout=timeout, capture_output=True, text=True)
    print(result.stdout[-4000:], flush=True)
    if result.returncode != 0:
        log = (result.stdout + "\n" + result.stderr)[-2500:]
        raise RuntimeError(f"{os.path.basename(command[0])} failed (exit {result.returncode}):\n{log}")
    return result.stdout


def health() -> dict:
    def probe(command):
        try:
            return subprocess.run(command, capture_output=True, text=True, timeout=60).stdout.strip().splitlines()[0]
        except Exception as exc:  # noqa: BLE001 - health reports problems instead of failing
            return f"unavailable: {exc}"
    return {"status": "ok", "version": VERSION, "blender": probe(["blender", "--version"]),
            "gpu": probe(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"]),
            "s3_bucket_configured": bool(os.environ.get("S3_BUCKET")), "scenes": sorted(SCENES)}


def render(data: dict, upload) -> dict:
    job = settings(data)
    transparent = bool(job["params"].get("transparent"))
    with tempfile.TemporaryDirectory() as work:
        env = {**os.environ, "RENDER_DIR": work, "RENDER_FRAMES": str(job["frames"]), "RENDER_FPS": str(job["fps"]),
               "RENDER_WIDTH": str(job["width"]), "RENDER_HEIGHT": str(job["height"]),
               "RENDER_PARAMS": json.dumps(job["params"])}
        log = run(["blender", "--background", "--factory-startup", "--python-exit-code", "1",
                   "--python", SCENES[job["scene"]]], timeout=3000, env=env)
        command, output, content_type = encode_command(work, job["fps"], transparent)
        run(command, timeout=600)
        key = f"blender/{job['scene']}/{uuid.uuid4()}{os.path.splitext(output)[1]}"
        url = upload(output, key, content_type)
    notes = [line for line in log.splitlines() if line.startswith(("shards:", "device:", "GPU:"))]
    return {"status": "success", "video_url": url, "s3_key": key, "scene": job["scene"],
            "version": VERSION, "duration": job["frames"] / job["fps"], "transparent": transparent, "params": job["params"], "log": notes}


def bucket_client():
    """An S3 client in the bucket's own region. A link signed for any other region is refused by S3
    ("the region 'us-east-2' is wrong; expecting 'us-east-1'"), even though uploads still work."""
    import boto3
    from botocore.config import Config
    from botocore.exceptions import ClientError
    bucket = os.environ["S3_BUCKET"]
    region = os.environ.get("S3_BUCKET_REGION", "").strip()
    if not region:
        probe = boto3.client("s3", region_name=os.environ.get("AWS_REGION", "us-east-1"))
        try:
            headers = probe.head_bucket(Bucket=bucket)["ResponseMetadata"]["HTTPHeaders"]
        except ClientError as exc:  # S3 names the bucket's region even when it refuses the request
            headers = exc.response.get("ResponseMetadata", {}).get("HTTPHeaders", {})
        region = headers.get("x-amz-bucket-region") or os.environ.get("AWS_REGION", "us-east-1")
    config = Config(signature_version="s3v4", s3={"addressing_style": "virtual"})
    return boto3.client("s3", region_name=region, config=config), bucket


def presign(s3, bucket: str, key: str) -> str:
    return s3.generate_presigned_url("get_object", Params={"Bucket": bucket, "Key": key}, ExpiresIn=3600)


def s3_upload(path: str, key: str, content_type: str) -> str:
    s3, bucket = bucket_client()
    s3.upload_file(path, bucket, key, ExtraArgs={"ContentType": content_type})
    return presign(s3, bucket, key)


def signed_url(data: dict) -> dict:
    """A fresh download link for an earlier render (no rendering). Only keys this worker writes are allowed."""
    key = str(data.get("s3_key") or "")
    if not key.startswith("blender/") or ".." in key:
        raise ValueError("s3_key must be a key returned by a render (blender/...)")
    s3, bucket = bucket_client()
    s3.head_object(Bucket=bucket, Key=key)
    return {"status": "ok", "version": VERSION, "s3_key": key, "video_url": presign(s3, bucket, key)}


def handler(job):
    data = job.get("input") or {}
    action = data.get("action", "render")
    if action == "health":
        return health()
    if action == "url":
        return signed_url(data)
    if action != "render":
        raise ValueError(f"unknown action {action!r}; use 'health', 'url' or 'render'")
    return render(data, s3_upload)


if __name__ == "__main__":
    import runpod
    runpod.serverless.start({"handler": handler})
