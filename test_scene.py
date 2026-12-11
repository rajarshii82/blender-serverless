
import bpy
import math
import os
from mathutils import Vector

bpy.ops.wm.read_factory_settings(use_empty=True)

scene = bpy.context.scene

# Enable GPU rendering
scene.render.engine = "CYCLES"

prefs = bpy.context.preferences.addons[
    "cycles"
].preferences

prefs.compute_device_type = "OPTIX"
prefs.get_devices()

gpu_found = False

for device in prefs.devices:
    device.use = device.type == "OPTIX"
    if device.use:
        gpu_found = True
        print("GPU:", device.name)

if not gpu_found:
    raise RuntimeError("No OptiX GPU detected")

scene.cycles.device = "GPU"
scene.cycles.samples = 32
scene.cycles.use_denoising = True

# Rendering configuration
scene.render.resolution_x = int(
    os.environ["RENDER_WIDTH"]
)
scene.render.resolution_y = int(
    os.environ["RENDER_HEIGHT"]
)
scene.render.resolution_percentage = 100

scene.render.fps = int(os.environ["RENDER_FPS"])
scene.frame_start = 1
scene.frame_end = int(os.environ["RENDER_FRAMES"])

# Create object
bpy.ops.mesh.primitive_cube_add(
    location=(0, 0, 1)
)

cube = bpy.context.object

material = bpy.data.materials.new("Metal")
material.diffuse_color = (0.1, 0.4, 0.8, 1)
material.use_nodes = True

shader = material.node_tree.nodes.get(
    "Principled BSDF"
)
shader.inputs["Base Color"].default_value = (
    0.1, 0.4, 0.8, 1
)
shader.inputs["Metallic"].default_value = 0.6
shader.inputs["Roughness"].default_value = 0.25

cube.data.materials.append(material)

# Animation
cube.rotation_euler = (0, 0, 0)
cube.keyframe_insert(
    data_path="rotation_euler", frame=1
)

cube.rotation_euler = (0, 0, math.pi * 2)
cube.keyframe_insert(
    data_path="rotation_euler",
    frame=scene.frame_end
)

# Ground
bpy.ops.mesh.primitive_plane_add(size=200)

# Camera
bpy.ops.object.camera_add(location=(6, -6, 4))
camera = bpy.context.object
camera.rotation_euler = (
    Vector((0, 0, 1)) - camera.location
).to_track_quat("-Z", "Y").to_euler()

scene.camera = camera

# Lighting
bpy.ops.object.light_add(
    type="AREA", location=(3, -4, 6)
)
light = bpy.context.object
light.data.energy = 2000
light.data.shape = "DISK"
light.data.size = 5

light.rotation_euler = (
    Vector((0, 0, 1)) - light.location
).to_track_quat("-Z", "Y").to_euler()

scene.world = bpy.data.worlds.new("World")
scene.world.use_nodes = True
scene.world.node_tree.nodes["Background"].inputs[
    1
].default_value = 0.3

# Render PNG frames
scene.render.image_settings.file_format = "PNG"
scene.render.filepath = os.path.join(
    os.environ["RENDER_DIR"], "frame_"
)

bpy.ops.render.render(animation=True)
