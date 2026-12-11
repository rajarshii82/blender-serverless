"""Glass shatter: a steel ball punches through a window pane and the shards burst toward the camera.

Runs inside Blender. Pure-Python Voronoi fracture (radial cracks around the impact, no add-ons needed), Bullet
rigid bodies, a short force pulse at the impact, Cycles glass. Shards near the impact break free on impact; a ring
further out drops a moment later; the rest stay in the frame. Params (RENDER_PARAMS JSON, validated by handler.py):

  shards       target shard count (40-300, default 140)
  impact       [u, v] impact point on the pane, -1..1 from the centre (default [0.12, 0.1])
  impact_frame frame where the ball hits (default 12)
  slow_motion  physics time scale, 1 = real time, 0.25 = 4x slow motion (default 1)
  break_radius metres around the impact that shatter at once (default 0.32)
  force        burst strength (default 90)
  seed         random seed for the crack pattern (default 7)
  samples      Cycles samples (default 64)
  transparent  only glass and ball, on a transparent background, for compositing (default false)
"""
import math
import os
import random
import sys

import bpy
import bmesh
from mathutils import Vector

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common  # noqa: E402

P = common.params()
SHARDS = int(P.get("shards", 140))
IMPACT_UV = P.get("impact", [0.12, 0.1])
IMPACT_FRAME = int(P.get("impact_frame", 12))
TIME_SCALE = float(P.get("slow_motion", 1.0))
BREAK_RADIUS = float(P.get("break_radius", 0.32))
FORCE = float(P.get("force", 90))
SEED = int(P.get("seed", 7))
SAMPLES = int(P.get("samples", 64))
TRANSPARENT = bool(P.get("transparent", False))

PANE_W, PANE_H, PANE_T = 1.4, 1.0, 0.008
PANE_Z = 1.35  # pane centre height; the pane stands in the XZ plane at y = 0, the camera looks from -y
rng = random.Random(SEED)

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.context.preferences.edit.keyframe_new_interpolation_type = "LINEAR"
scene = bpy.context.scene
device = common.setup_device(scene)
common.setup_output(scene, TRANSPARENT)
fps = scene.render.fps
frames = scene.frame_end


# ---------- materials ----------
def principled(name, color, metallic=0.0, roughness=0.5, transmission=0.0, ior=1.45):
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    shader = material.node_tree.nodes["Principled BSDF"]
    shader.inputs["Base Color"].default_value = (*color, 1)
    shader.inputs["Metallic"].default_value = metallic
    shader.inputs["Roughness"].default_value = roughness
    shader.inputs["Transmission Weight"].default_value = transmission
    shader.inputs["IOR"].default_value = ior
    return material


GLASS = principled("Glass", (0.92, 0.97, 0.96), roughness=0.02, transmission=1.0, ior=1.52)
STEEL = principled("Steel", (0.55, 0.56, 0.58), metallic=1.0, roughness=0.28)
WOOD = principled("Paint", (0.82, 0.8, 0.74), roughness=0.55)
WALL = principled("Wall", (0.2, 0.19, 0.17), roughness=0.85)
FLOOR = principled("Floor", (0.16, 0.13, 0.11), roughness=0.45)


def box(name, size, location, material, rigid=None):
    bpy.ops.mesh.primitive_cube_add(size=1, location=location)
    obj = bpy.context.object
    obj.name = name
    obj.scale = size
    bpy.ops.object.transform_apply(scale=True)
    obj.data.materials.append(material)
    if rigid:
        add_rigid(obj, rigid, "BOX")
    return obj


def add_rigid(obj, kind, shape):
    with bpy.context.temp_override(object=obj, active_object=obj, selected_objects=[obj]):
        bpy.ops.rigidbody.object_add(type=kind)
    obj.rigid_body.collision_shape = shape
    obj.rigid_body.friction = 0.6
    obj.rigid_body.restitution = 0.15
    obj.rigid_body.collision_margin = 0.0005 if shape == "CONVEX_HULL" else 0.002


# ---------- Voronoi fracture (2D cells on the pane, extruded to the glass thickness) ----------
def clip(polygon, p, q):
    """Keep the part of a convex polygon closer to seed p than to seed q (Sutherland-Hodgman on the bisector)."""
    nx, ny = q[0] - p[0], q[1] - p[1]
    mx, my = (p[0] + q[0]) / 2, (p[1] + q[1]) / 2
    side = lambda v: (v[0] - mx) * nx + (v[1] - my) * ny
    out = []
    for i, a in enumerate(polygon):
        b = polygon[(i + 1) % len(polygon)]
        sa, sb = side(a), side(b)
        if sa <= 0:
            out.append(a)
        if (sa <= 0) != (sb <= 0):
            t = sa / (sa - sb)
            out.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))
    return out


hw, hh = PANE_W / 2, PANE_H / 2
impact = (max(-0.9, min(0.9, IMPACT_UV[0])) * hw, max(-0.9, min(0.9, IMPACT_UV[1])) * hh)
inside = lambda s: -hw < s[0] < hw and -hh < s[1] < hh

# Seeds on rings around the impact, sharing spoke angles so the cracks read as radial lines plus concentric rings,
# dense near the impact (small shards) and sparse at the edges (big shards).
far = max(math.dist(impact, (x, y)) for x in (-hw, hw) for y in (-hh, hh))
spokes = max(7, round(math.sqrt(SHARDS) * 1.25))
rings = max(3, math.ceil(SHARDS / spokes * 1.3))  # some ring seeds fall outside the pane
spoke_angles = [(j + rng.uniform(-0.3, 0.3)) / spokes * math.tau for j in range(spokes)]
seeds = [impact]
for i in range(rings):
    radius = 0.03 * (far / 0.03) ** ((i + 1) / rings)
    for angle in spoke_angles:
        a = angle + rng.uniform(-0.12, 0.12) + (0.5 / spokes * math.tau if i % 2 else 0)
        r = radius * rng.uniform(0.85, 1.12)
        seed = (impact[0] + r * math.cos(a), impact[1] + r * math.sin(a))
        if inside(seed):
            seeds.append(seed)

cells = []
rectangle = [(-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)]
for index, p in enumerate(seeds):
    polygon = rectangle
    for q in sorted((s for k, s in enumerate(seeds) if k != index), key=lambda s: math.dist(p, s)):
        reach = max(math.dist(p, v) for v in polygon)
        if math.dist(p, q) > 2 * reach:
            break  # no farther seed can cut this cell
        polygon = clip(polygon, p, q)
        if len(polygon) < 3:
            break
    if len(polygon) >= 3:
        cells.append(polygon)


def shard_object(name, polygon):
    cx = sum(v[0] for v in polygon) / len(polygon)
    cz = sum(v[1] for v in polygon) / len(polygon)
    n = len(polygon)
    verts = [(x - cx, -PANE_T / 2, z - cz) for x, z in polygon] + [(x - cx, PANE_T / 2, z - cz) for x, z in polygon]
    faces = [list(range(n))[::-1], list(range(n, 2 * n))] + [[i, (i + 1) % n, n + (i + 1) % n, n + i] for i in range(n)]
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(verts, [], faces)
    bm = bmesh.new()
    bm.from_mesh(mesh)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(mesh)
    bm.free()
    mesh.materials.append(GLASS)
    obj = bpy.data.objects.new(name, mesh)
    obj.location = (cx, 0, PANE_Z + cz)
    scene.collection.objects.link(obj)
    area = 0.5 * abs(sum(polygon[i][0] * polygon[(i + 1) % n][1] - polygon[(i + 1) % n][0] * polygon[i][1] for i in range(n)))
    return obj, area, math.dist(impact, (cx, cz))


# ---------- scene ----------
bpy.ops.rigidbody.world_add()
world_rb = scene.rigidbody_world
world_rb.substeps_per_frame = 30
world_rb.solver_iterations = 25
world_rb.time_scale = TIME_SCALE
world_rb.point_cache.frame_start = 1
world_rb.point_cache.frame_end = frames
frames_per_second_real = fps / TIME_SCALE  # frames that one second of simulated time spans

# Room: floor, wall with the window opening, painted window frame.
box("Floor", (8, 8, 0.1), (0, -2, -0.05), FLOOR, "PASSIVE")
sill = PANE_Z - hh
frame_w = 0.06
box("WallBelow", (8, 0.2, sill - frame_w), (0, 0.05, (sill - frame_w) / 2), WALL, "PASSIVE")
top = PANE_Z + hh + frame_w
box("WallAbove", (8, 0.2, 3.2 - top + 0.002), (0, 0.05, top - 0.001 + (3.2 - top) / 2), WALL)
side_w = 4 - hw - frame_w
bottom = sill - frame_w
for name, x in (("WallLeft", -(hw + frame_w + side_w / 2)), ("WallRight", hw + frame_w + side_w / 2)):
    box(name, (side_w, 0.2, top - bottom + 0.002), (x, 0.05, (top + bottom) / 2), WALL)
for name, size, location in (
        ("FrameBottom", (PANE_W + 2 * frame_w, 0.09, frame_w), (0, 0, sill - frame_w / 2)),
        ("FrameTop", (PANE_W + 2 * frame_w, 0.09, frame_w), (0, 0, PANE_Z + hh + frame_w / 2)),
        ("FrameLeft", (frame_w, 0.09, PANE_H), (-(hw + frame_w / 2), 0, PANE_Z)),
        ("FrameRight", (frame_w, 0.09, PANE_H), (hw + frame_w / 2, 0, PANE_Z))):
    box(name, size, location, WOOD, "PASSIVE")
box("Sill", (PANE_W + 0.4, 0.28, 0.04), (0, -0.1, sill - frame_w - 0.02), WOOD, "PASSIVE")

# The intact pane shows until the impact; the shards replace it on the impact frame (no visible seams before).
pane = box("PaneIntact", (PANE_W, PANE_T, PANE_H), (0, 0, PANE_Z), GLASS)
pane.hide_render = False
pane.keyframe_insert("hide_render", frame=IMPACT_FRAME - 1)
pane.hide_render = True
pane.keyframe_insert("hide_render", frame=IMPACT_FRAME)

released = held = 0
for number, polygon in enumerate(cells):
    shard, area, distance = shard_object(f"Shard_{number:03d}", polygon)
    add_rigid(shard, "ACTIVE", "CONVEX_HULL")
    shard.rigid_body.mass = max(0.002, area * PANE_T * 2500)
    shard.rigid_body.friction = 0.4
    shard.rigid_body.restitution = 0.2
    shard.hide_render = True
    shard.keyframe_insert("hide_render", frame=IMPACT_FRAME - 1)
    shard.hide_render = False
    shard.keyframe_insert("hide_render", frame=IMPACT_FRAME)
    # Held in place (kinematic) until released; the crack front runs outward from the impact.
    if distance <= BREAK_RADIUS:
        release = IMPACT_FRAME + round(distance / 12 * frames_per_second_real)
    elif distance <= BREAK_RADIUS * 1.8 and rng.random() < 0.55:
        release = IMPACT_FRAME + round(rng.uniform(0.15, 1.4) * frames_per_second_real)
    else:
        release = None
    shard.rigid_body.kinematic = True
    shard.keyframe_insert("rigid_body.kinematic", frame=1)
    if release is not None and release <= frames:
        shard.keyframe_insert("rigid_body.kinematic", frame=release - 1)
        shard.rigid_body.kinematic = False
        shard.keyframe_insert("rigid_body.kinematic", frame=release)
        released += 1
    else:
        held += 1
print(f"shards: {len(cells)} ({released} break free, {held} stay in the frame)", flush=True)

# The ball: flies from outside (+y) through the impact point toward the room at ~22 m/s (real time).
bpy.ops.mesh.primitive_uv_sphere_add(radius=0.055, segments=48, ring_count=24, location=(0, 0, 0))
ball = bpy.context.object
ball.name = "Ball"
bpy.ops.object.shade_smooth()
ball.data.materials.append(STEEL)
add_rigid(ball, "PASSIVE", "SPHERE")
ball.rigid_body.kinematic = True
hit = Vector((impact[0], 0, PANE_Z + impact[1]))
travel = Vector((-0.15, -1.0, -0.12)).normalized()  # slightly toward camera-left and downward
speed_per_frame = 22 / frames_per_second_real
ball.location = hit - travel * speed_per_frame * (IMPACT_FRAME - 1)
ball.keyframe_insert("location", frame=1)
ball.location = hit + travel * speed_per_frame * (frames - IMPACT_FRAME)
ball.keyframe_insert("location", frame=frames)

# A short burst pushes the freed shards into the room (the ball alone only clears a hole its own size).
bpy.ops.object.effector_add(type="FORCE", location=(impact[0], 0.25, PANE_Z + impact[1]))
burst = bpy.context.object
burst.field.use_max_distance = True
burst.field.distance_max = BREAK_RADIUS * 1.4
burst.field.falloff_type = "SPHERE"
burst.field.falloff_power = 1.5
pulse = max(1, round(0.06 * frames_per_second_real))
for frame, strength in ((IMPACT_FRAME - 1, 0), (IMPACT_FRAME, FORCE), (IMPACT_FRAME + pulse, FORCE), (IMPACT_FRAME + pulse + 1, 0)):
    burst.field.strength = strength
    burst.field.keyframe_insert("strength", frame=frame)

# ---------- camera and light ----------
bpy.ops.object.camera_add(location=(0.6, -1.9, 1.15))
camera = bpy.context.object
camera.data.lens = 28
camera.rotation_euler = (Vector((0.05, 0, 1.3)) - camera.location).to_track_quat("-Z", "Y").to_euler()
scene.camera = camera

world = bpy.data.worlds.new("World")
scene.world = world
world.use_nodes = True
nodes, links = world.node_tree.nodes, world.node_tree.links
environment = nodes.new("ShaderNodeTexEnvironment")
hdri = os.path.join(bpy.utils.system_resource("DATAFILES", path="studiolights/world"), "sunset.exr")
if os.path.isfile(hdri):
    environment.image = bpy.data.images.load(hdri)
    links.new(environment.outputs["Color"], nodes["Background"].inputs["Color"])
nodes["Background"].inputs["Strength"].default_value = 1.6

bpy.ops.object.light_add(type="SUN", location=(0, 5, 4))
sun = bpy.context.object
sun.data.energy = 4
sun.data.angle = math.radians(1.5)
sun.rotation_euler = (Vector((0, -1.5, 0.3)) - sun.location).to_track_quat("-Z", "Y").to_euler()
bpy.ops.object.light_add(type="AREA", location=(-2.2, -1.2, 2.4))  # off to the side: no big glare on the pane
key = bpy.context.object
key.data.energy = 90
key.data.size = 1.5
key.rotation_euler = (Vector((0, 0, 1.2)) - key.location).to_track_quat("-Z", "Y").to_euler()

if TRANSPARENT:
    # Keep only the glass and the ball in the picture; the room still blocks and reflects light.
    scene.render.film_transparent = True
    scene.cycles.film_transparent_glass = True
    for obj in scene.objects:
        if obj.type == "MESH" and obj.name not in ("Ball", "PaneIntact") and not obj.name.startswith("Shard_"):
            obj.visible_camera = False

# ---------- render settings ----------
scene.cycles.samples = SAMPLES
scene.cycles.use_denoising = True
scene.cycles.max_bounces = 12
scene.cycles.transmission_bounces = 12
scene.cycles.transparent_max_bounces = 16
scene.cycles.blur_glossy = 1.0
scene.cycles.caustics_reflective = False
scene.cycles.caustics_refractive = False
scene.render.use_motion_blur = True
scene.render.motion_blur_shutter = 0.5
try:
    scene.view_settings.view_transform = "AgX"
    scene.view_settings.look = "AgX - Medium High Contrast"
except TypeError:
    pass

# Simulate every frame in order first so the rigid-body cache is complete before rendering (and motion blur).
for frame in range(1, frames + 1):
    scene.frame_set(frame)
scene.frame_set(1)
print(f"device: {device}; simulated {frames} frames; rendering", flush=True)
bpy.ops.render.render(animation=True)
