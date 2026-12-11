
import runpod
import subprocess
import tempfile
import os
import uuid
import boto3

s3 = boto3.client(
    "s3",
    region_name=os.environ.get(
        "AWS_REGION", "us-east-1"
    )
)


def handler(job):
    data = job["input"]

    frames = int(data.get("frames", 48))
    fps = int(data.get("fps", 24))
    width = int(data.get("width", 1280))
    height = int(data.get("height", 720))

    if not (
        1 <= frames <= 720
        and 1 <= fps <= 60
        and 64 <= width <= 3840
        and 64 <= height <= 2160
        and width % 2 == 0
        and height % 2 == 0
    ):
        raise ValueError("Invalid render settings")

    with tempfile.TemporaryDirectory() as work:

        script_path = "/app/test_scene.py"
        output_path = os.path.join(work, "output.mp4")

        env = os.environ.copy()
        env.update({
            "RENDER_DIR": work,
            "RENDER_FRAMES": str(frames),
            "RENDER_FPS": str(fps),
            "RENDER_WIDTH": str(width),
            "RENDER_HEIGHT": str(height)
        })

        subprocess.run([
            "blender",
            "--background",
            "--factory-startup",
            "--python-exit-code", "1",
            "--python", script_path
        ], env=env, check=True, timeout=1500)

        subprocess.run([
            "ffmpeg",
            "-y",
            "-framerate", str(fps),
            "-start_number", "1",
            "-i", os.path.join(work, "frame_%04d.png"),
            "-c:v", "libx264",
            "-pix_fmt", "yuv420p",
            "-crf", "18",
            "-movflags", "+faststart",
            output_path
        ], check=True, timeout=180)

        bucket = os.environ["S3_BUCKET"]
        key = f"blender/{uuid.uuid4()}.mp4"

        s3.upload_file(
            output_path,
            bucket,
            key,
            ExtraArgs={"ContentType": "video/mp4"}
        )

        url = s3.generate_presigned_url(
            "get_object",
            Params={"Bucket": bucket, "Key": key},
            ExpiresIn=3600
        )

        return {
            "status": "success",
            "video_url": url,
            "s3_key": key,
            "duration": frames / fps
        }


runpod.serverless.start({"handler": handler})
