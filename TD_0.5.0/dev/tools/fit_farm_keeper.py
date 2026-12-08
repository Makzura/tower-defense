"""Fit goblin crews to the twelve Farm machines while preserving their geometry and motion."""
import argparse
import json
from pathlib import Path
import re

import numpy as np

import glb_to_animated as animated
from glb_to_model import Gltf, collect, material_entry, triangle_normal
from import_farms import MODELS, build, prepare


FARMS = {"base": ("mana_well_base_2", "well", ""), **MODELS}
# A grip consists of a machine node and a point in that node's own coordinates.
# The well and the scanner have one operating hand and one brace point.
CONTROLS = {
    "base": (("crank_grip", (0, 0, 0)), None),
    "t1": (("lever_grip", (0, .100, 0)), ("lever_grip", (0, -.100, 0))),
    "t2": (("lever_grip", (0, .100, 0)), ("lever_grip", (0, -.100, 0))),
    "t3a": (("valve", (0, 0, .082)), ("valve", (0, 0, -.082))),
    "t3b": (("lever_knob_0", (0, 0, 0)), ("lever_knob_1", (0, 0, 0))),
    "t3c": (("wand", (0, -.035, 0)), None),
    "t4a": (("valve", (0, 0, .068)), ("lever_grip", (0, 0, 0))),
    "t4b": (None, ("handle_knob", (0, 0, 0))),
    "t4c": (None, ("staff", (0, 0, 0))),
    "t5a": (("handwheel_ring", (.102, 0, 0)), ("handwheel_ring", (-.102, 0, 0))),
    "t5b": (("console_top", (.12, .015, -.10)), ("lever_knob", (0, 0, 0))),
    "t5c": (("rail_knob_1", (0, .019, 0)), ("staff_shaft", (0, -.22, 0))),
}
# Changes of stance are operator-side. All distances use the same metre scale.
HANDLE_RADII = {
    "crank_grip": .026, "lever_grip": .036, "lever_knob": .020,
    "lever_knob_0": .025, "lever_knob_1": .025, "rail_knob_1": .014,
    "wand": .017, "staff": .021, "staff_shaft": .020, "handle_knob": .028,
    "valve": .012, "handwheel_ring": .013, "console_top": .001,
}
FACE_NORMALS = {"console_top": (1, 1)}
SHAFT_AXES = {"valve": 0}

# glTF is Y-up, +Z forward. The game is Z-up, +X forward.
GAME_AXES = np.array([[0, 0, 1], [1, 0, 0], [0, 1, 0]])
UP = np.array([0., 0., 1.])


def norm(vector):
    return float(np.linalg.norm(vector))


def unit(vector):
    return vector / max(norm(vector), 1e-10)


def yaw(forward):
    return np.column_stack((forward, np.cross(UP, forward), UP))


def lean(angle):
    c, s = np.cos(angle), np.sin(angle)
    return np.array([[c, 0., s], [0., 1., 0.], [-s, 0., c]])


def swing(source, dest):
    """Shortest rotation between directions. Retain the joint's remaining twist."""
    source, dest = unit(source), unit(dest)
    cross = np.cross(source, dest)
    dot = float(np.clip(np.dot(source, dest), -1., 1.))
    if dot < -0.99999:
        spare = UP if abs(source[2]) < .8 else np.array([0., 1., 0.])
        axis = unit(np.cross(source, spare))
        return 2 * np.outer(axis, axis) - np.eye(3)
    x, y, z = cross
    skew = np.array([[0., -z, y], [z, 0., -x], [-y, x, 0.]])
    return np.eye(3) + skew + (skew @ skew) / (1. + dot)


def joint(start, target, first_length, second_length, pole):
    """Solve the elbow or knee from two fixed limb lengths."""
    delta = target - start
    axis = unit(delta)
    distance = float(np.clip(norm(delta), abs(first_length - second_length) + .002,
                             first_length + second_length - .002))
    along = (first_length ** 2 + distance ** 2 - second_length ** 2) / (2 * distance)
    perpendicular = unit(pole - axis * np.dot(pole, axis))
    bend = np.sqrt(max(0., first_length ** 2 - along ** 2))
    return start + axis * along + perpendicular * bend, start + axis * distance


def matrix(rotation, source, target):
    transform = np.eye(4)
    transform[:3, :3] = rotation
    transform[:3, 3] = target - rotation @ source
    return np.round(transform.T.ravel(), 5).tolist()


def fit_segment(rest, parent, child, a, b, attitude):
    rotation = swing(attitude @ (rest[child] - rest[parent]), b - a) @ attitude
    return matrix(rotation, rest[parent], a)


class Machine:
    def __init__(self, tier, path, floor):
        _, self.prefix, _ = FARMS[tier]
        self.asset = Gltf(path)
        prepare(tier, self.asset)
        self.tier = tier
        self.floor = np.array([0., 0., floor])
        self.nodes = self.asset.json["nodes"]
        self.parents, self.indices = animated.node_index_by_chain(self.asset)
        self.clips = {clip.name: clip for clip in
                      (animated.Animation(self.asset, i)
                       for i in range(len(self.asset.json["animations"])))}
        self.controls = CONTROLS[tier]
        # The existing placement marks the workstation. No former human mesh
        # or animation channels contribute to the new keeper.
        station = self.transform("novice", None, None)
        self.station = GAME_AXES @ station[:3, 3] - self.floor
        self.forward = unit((GAME_AXES @ station[:3, 2]) * [1, 1, 0])
        idle = next(iter(self.clips.values()))
        left, right = (self.grip(control, idle, 0.) for control in self.controls)
        self.swap = (left is not None and right is not None
                     and np.dot(left - right, np.cross(UP, self.forward)) < -.025)

    def transform(self, name, clip, time):
        index = self.indices[f"{self.prefix}_{name}"]
        chain = animated.chain_of(index, self.parents)
        return np.array(animated.world_at(chain, clip, time, self.nodes))

    def grip(self, control, clip, time):
        if control is None:
            return None
        name, local = control
        pose = self.transform(name, clip, time)
        return GAME_AXES @ (pose[:3, :3] @ local + pose[:3, 3]) - self.floor

    def grips(self, name, time):
        clip = self.clips[name]
        grips = tuple(self.grip(control, clip, time) for control in self.controls)
        return grips[::-1] if self.swap else grips

    def contact_frames(self, name, time):
        clip = self.clips[name]
        axes, radii, normals = [], [], []
        for control in self.controls:
            key = control[0] if control is not None else None
            if key in HANDLE_RADII and key not in FACE_NORMALS:
                axis = SHAFT_AXES.get(key, 1)
                axes.append(unit(GAME_AXES @ self.transform(key, clip, time)[:3, axis]))
            else:
                axes.append(None)
            radii.append(HANDLE_RADII.get(key))
            if key in FACE_NORMALS:
                axis, sign = FACE_NORMALS[key]
                normals.append(sign * unit(GAME_AXES @ self.transform(key, clip, time)[:3, axis]))
            else:
                normals.append(None)
        return (axes[::-1], radii[::-1], normals[::-1]) if self.swap else (axes, radii, normals)



def stance(machine, target, settings):
    angle = settings.get("turn", 0.)
    direction = np.cos(angle) * machine.forward + np.sin(angle) * np.cross(UP, machine.forward)
    facing = yaw(direction)
    origin = machine.station.copy()
    origin[2] = 0.
    forward, across = facing[:, 0], facing[:, 1]
    projected = float(np.dot(target - origin, forward))
    origin -= forward * (settings.get("back", .56) - projected)
    offset = float(np.dot(target - origin, across))
    origin += across * (np.clip(offset, -.22, .22) + settings.get("side", 0.))
    return origin, facing


def fitted_pose(rest, base, facing, targets, reference, phase, settings, shaft_axes,
                gloves=None, surfaces=(None, None), radii=(None, None), normals=(None, None)):
    """Pose the operator from contact points evaluated directly on the machine clip."""
    direction, across = facing[:, 0], facing[:, 1]
    working = np.mean([p for p in targets if p is not None], axis=0)
    height = min(p[2] for p in targets if p is not None)
    # Drop the hips for low handles and follow the operator's effort with the
    # shoulders. The feet stay planted under the same stance across clips.
    shoulder_height = (rest["UpperArm_L"][2] + rest["UpperArm_R"][2]) * .5
    crouch = float(np.clip(shoulder_height - height - .32 + settings.get("crouch", 0.),
                          settings.get("min_crouch", .045), .56))
    peak = float(np.clip(.23 + (.9 - height) * .37, .16, .56)) + settings.get("lean", 0.)
    waist = rest["Pelvis"]
    shift = float(np.clip(np.dot(working - reference, direction), -.10, .13))
    weight = direction * float(np.clip(shift * .33, -.035, .045))
    if settings.get("follow_side"):
        lateral = float(np.clip(np.dot(working - reference, across) * .35, -.055, .055))
        weight += across * lateral
    pelvis = base + facing @ waist - UP * crouch + weight
    trunk = facing @ lean(peak + .04 * np.sin(2 * np.pi * phase))
    pose = {"Pelvis": matrix(facing @ lean(peak * .22), waist, pelvis)}
    pose["Torso"] = matrix(trunk, waist, pelvis)
    neck = pelvis + trunk @ (rest["Head"] - waist)
    pose["Head"] = matrix(facing @ lean(peak * .48), rest["Head"], neck)
    errors, feet = [], []
    for side, target, shaft, handle_radius, normal, surface in zip(
            ("L", "R"), targets, shaft_axes, radii, normals, surfaces):
        upper, lower, hand = (f"{part}_{side}" for part in ("UpperArm", "Forearm", "Hand"))
        grip = rest[f"Grip_{side}"]
        shoulder = pelvis + trunk @ (rest[upper] - waist)
        first = norm(rest[lower] - rest[upper])
        second = norm(rest[hand] - rest[lower])
        sign = 1. if rest[upper][1] > waist[1] else -1.
        pole = across * sign * .85 + UP * settings.get("elbow" + side, -.8) - direction * .16
        if target is None:
            # Keep the free forearm beside its own thigh, with enough length
            # extended downwards to avoid throwing the elbow out behind it.
            down = (first + second) * (.93 + .025 * np.sin(2 * np.pi * phase))
            target = shoulder + direction * .045 + across * sign * .095 - UP * down
            pole = -direction * .55 + across * sign * .35
            working_hand = False
        else:
            working_hand = True
        grip_vector = grip - rest[hand]
        grip_offset = facing @ grip_vector
        bound_target = target
        if shaft is not None:
            # The glove is sculpted around a cavity whose bind axis crosses
            # the palm. Align that axis to the handle and seat it inside.
            bind_axis = across * -sign
            shaft = shaft if np.dot(shaft, bind_axis) >= 0 else -shaft
            source_distal = unit(grip_vector)
            source_axis = np.array([0., -sign, 0.])
            source = np.column_stack((source_axis, source_distal, np.cross(source_axis, source_distal)))
            fit = float(np.clip(handle_radius / (.025 * settings.get("character_scale", 1.0)), .72, 1.50))
            grip_vector *= fit
        for _ in range(6 if handle_radius and gloves else 3):
            elbow, wrist = joint(shoulder, bound_target - grip_offset, first, second, pole)
            approach = target - elbow
            if shaft is not None:
                radial = approach - shaft * np.dot(approach, shaft)
                if norm(radial) > .035:
                    approach = radial
            if normal is not None:
                approach = -normal
            elif working_hand and settings.get("overhand") and shaft is not None:
                approach = .48 * unit(approach) - .52 * UP
            if shaft is None:
                hand_rotation = swing(facing @ grip_vector, approach) @ facing
            else:
                distal = unit(approach - shaft * np.dot(approach, shaft))
                if not norm(distal):
                    distal = unit(UP - shaft * shaft[2])
                if not norm(distal):
                    distal = facing[:, 0]
                hand_rotation = np.column_stack((shaft, distal, np.cross(shaft, distal))) @ source.T
            if handle_radius and gloves and shaft is None and normal is not None:
                # Brace the shaped glove on the wide pump's handle surface.
                # The nearest glove point sits on the tangent plane, keeping
                # the handle outside the glove mesh as it turns.
                outward = normal
                support = float(np.min(gloves[hand] @ (hand_rotation.T @ outward)))
                radius = handle_radius
                if surface is not None and len(surface):
                    radius = max(radius, min(.11, float(np.max((surface - target) @ outward))))
                bound_target = target + outward * (radius - support + .0005)
            grip_offset = hand_rotation @ grip_vector
        if handle_radius and gloves:
            elbow, wrist = joint(shoulder, bound_target - grip_offset, first, second, pole)
        pose[upper] = fit_segment(rest, upper, lower, shoulder, elbow, trunk)
        pose[lower] = fit_segment(rest, lower, hand, elbow, wrist, trunk)
        if shaft is not None:
            radial_fit = fit * np.eye(3) + (1 - fit) * np.outer(source_axis, source_axis)
            hand_rotation = hand_rotation @ radial_fit
        pose[hand] = matrix(hand_rotation, rest[hand], wrist)
        if working_hand:
            errors.append(norm(wrist + grip_offset - bound_target))

        thigh, shin, foot = (f"{part}_{side}" for part in ("Thigh", "Shin", "Foot"))
        hip = pelvis + facing @ (rest[thigh] - waist)
        ankle = base + facing @ rest[foot] + across * sign * .04 - direction * sign * .055
        ankle += settings.get("boot_clearance_" + side, 0.)
        first = norm(rest[shin] - rest[thigh])
        second = norm(rest[foot] - rest[shin])
        knee_pole = direction + across * sign * settings.get("knees", .2)
        knee, ankle_live = joint(hip, ankle, first, second, knee_pole)
        feet.append(norm(ankle_live - ankle))
        pose[thigh] = fit_segment(rest, thigh, shin, hip, knee, facing)
        pose[shin] = fit_segment(rest, shin, foot, knee, ankle_live, facing)
        pose[foot] = matrix(facing, rest[foot], ankle_live)
    return pose, max(errors, default=0.), max(feet)


def read_keeper(parts_path, rig_path):
    asset = Gltf(parts_path)
    parts = collect(asset, require_flat_colour=True)
    # The animated companion carries the relaxed finger shape. The rigid
    # parts export supplies the rest geometry with the tighter closed grip.
    animated_path = parts_path.with_name(parts_path.name.replace("-parts.glb", ".glb"))
    relaxed = {}
    if animated_path != parts_path and animated_path.is_file():
        animated_asset = Gltf(animated_path)
        relaxed = {part["name"]: part["triangles"] for part in
                   collect(animated_asset, require_flat_colour=True, morph="Relaxed")
                   if "__CurledFingers" in part["name"]}
    by_name = {}
    for part in parts:
        name, separator, _ = part["name"].partition("__")
        if not separator:
            raise ValueError(f"{part['name']} has no keeper component prefix")
        triangles = part["triangles"]
        by_name.setdefault(name, []).extend(triangles)
        if name.startswith("Hand_"):
            relaxed_triangles = relaxed.get(part["name"])
            if relaxed_triangles is None:
                free = triangles
            else:
                free = []
                for face, material in relaxed_triangles:
                    color = animated_asset.json["materials"][material]
                    if color not in asset.json["materials"]:
                        asset.json["materials"].append(color)
                    free.append((face, asset.json["materials"].index(color)))
            by_name.setdefault("Free" + name, []).extend(free)
    rest = {name: np.array([-y, x, z])
            for name, (x, y, z) in json.loads(rig_path.read_text()).items()}
    if {name for name in by_name if not name.startswith("FreeHand_")} != set(rest) - {"Grip_L", "Grip_R"}:
        raise ValueError("The exported keeper pieces and rig markers disagree")
    return asset, by_name, rest


def keep_machine(model):
    """Copy the exact non-human triangles and their original matrices."""
    old_operator = set()
    for part, begin, end in model["partSpans"]:
        if "_novice_" in part:
            old_operator.update(range(begin, end))
    if not old_operator:
        raise ValueError(f"{model['name']} has no operator meshes to remove")
    new = {**model, "positions": [], "normals": [], "colourIndex": [], "groups": [], "frames": []}
    kept_groups = []
    for group_index, group in enumerate(model["groups"]):
        start = len(new["colourIndex"]) * 3
        first = group["first"] // 3
        for i in range(first, first + group["count"] // 3):
            if i in old_operator:
                continue
            new["positions"].extend(model["positions"][i * 9:i * 9 + 9])
            new["normals"].extend(model["normals"][i * 3:i * 3 + 3])
            new["colourIndex"].append(model["colourIndex"][i])
        count = len(new["colourIndex"]) * 3 - start
        if count:
            new["groups"].append({**group, "first": start, "count": count})
            kept_groups.append(group_index)
    new["frames"] = [[frame[i] for i in kept_groups] for frame in model["frames"]]
    return new


# Transparent mana and decorative effects can pass through the keeper.
NON_SOLID = re.compile(r"spark|bubble|splash|glow|mana|mist|ripple|trail|beam|flash|pulse|aura|field|roll_ring|double_ring|range_ring|wave_arc|mote|light")


def tool_faces(model):
    points = np.array(model["positions"]).reshape(-1, 3, 3)
    groups = model["groups"]
    for name, begin, end in model["partSpans"]:
        if "_novice_" in name or NON_SOLID.search(name):
            continue
        owner = next(i for i, group in enumerate(groups)
                     if group["first"] <= begin * 3 < group["first"] + group["count"])
        yield owner, points[begin:end]


def contact_surfaces(parts, frame, targets):
    posed = []
    for group, faces in parts:
        if frame[group] is None:
            posed.append(faces)
        else:
            matrix = np.array(frame[group]).reshape(4, 4).T
            posed.append(faces @ matrix[:3, :3].T + matrix[:3, 3])
    machine = np.concatenate(posed)
    low, high = machine.min(axis=1), machine.max(axis=1)
    return tuple(machine[((low <= target + .125) & (high >= target - .125)).all(axis=1)].reshape(-1, 3)
                 if target is not None else None for target in targets)


def crew_size(tier):
    return 1 if tier in ("base", "t1") else 2 if tier == "t2" else 3


# Additional crew work at exposed parts of the existing machine.
BRACES = {
    "t3a": ("flywheel_hub", "rail"),
    "t3b": ("console_panel", "console_post"),
    "t3c": ("plinth_s2", "plinth_s2"),
    "t4a": ("valve_storage", "rail"),
    "t4b": ("bench_top", "emit_post_3"),
    "t4c": ("arch_main_3", "arch_frag_1"),
    "t5a": ("pump_glass_0", "handwheel_hub"),
    "t5b": ("pylon_2_mid", "console_leg"),
    "t5c": ("rail_knob_0", "rail_knob_1"),
}


def goblin_bind(bind, scale, reach):
    """Give the pump workers the longer reach of a goblin, keeping their feet and height."""
    rest = {name: p * scale for name, p in bind.items()}
    segments = {}
    for side in ("L", "R"):
        upper, lower, hand = (f"{part}_{side}" for part in ("UpperArm", "Forearm", "Hand"))
        for parent, child in ((upper, lower), (lower, hand)):
            direction = bind[child] - bind[parent]
            axis = unit(direction)
            segments[parent] = scale * (np.eye(3) + (reach - 1) * np.outer(axis, axis))
            rest[child] = rest[parent] + scale * reach * direction
        grip = f"Grip_{side}"
        rest[grip] = rest[hand] + scale * (bind[grip] - bind[hand])
    return rest, segments


def add_goblin(model, asset, pieces, index, scale, bind, rest, segments, grips):
    for name in sorted(set(pieces).intersection(bind)):
        faces = pieces[name]
        if name.startswith("Hand_") and grips[0 if name.endswith("_L") else 1] is None:
            faces = pieces.get("Free" + name, faces)
        start = len(model["colourIndex"]) * 3
        affine = segments.get(name, np.eye(3) * scale)
        for face, material in faces:
            points = [tuple(rest[name] + affine @ (GAME_AXES @ point - bind[name])) for point in face]
            color = list(material_entry(asset.json["materials"][material], {}, "emissive", .8))
            if color not in model["palette"]:
                model["palette"].append(color)
            model["colourIndex"].append(model["palette"].index(color))
            model["positions"].extend(round(v, 5) for point in points for v in point)
            model["normals"].extend(round(v, 5) for v in triangle_normal(points))
        model["groups"].append({"name": f"keeper_{index}_{name}", "first": start,
                                "count": len(model["colourIndex"]) * 3 - start})


def crew_contact(machine, index, clip, time):
    grips = machine.grips(clip, time)
    axes, radii, normals = machine.contact_frames(clip, time)
    split = crew_size(machine.tier) > 1 and all(point is not None for point in grips)
    if split and index < 2:
        if machine.tier == "t4a" and index == 1:
            # Work the accessible rim outside the neighboring flywheel.
            # Follow the valve motion along that arc while the rim turns.
            hub = machine.grip(("valve", (0, 0, 0)), machine.clips[clip], time)
            side = float(np.clip(grips[1][1] - hub[1], -.035, .035))
            outer = np.sqrt(.068 ** 2 - side ** 2)
            grips = (grips[0], hub + np.array([outer, side, 0.]))
            axes = (axes[0], unit(np.array([-side, outer, 0.])))
        return tuple(tuple(pair[j] if j == index else None for j in range(2))
                     for pair in (grips, axes, radii, normals))
    if index == 0:
        return grips, axes, radii, normals
    control = BRACES[machine.tier][0 if split else index - 1]
    point = machine.grip((control, (0, 0, 0)), machine.clips[clip], time)
    normal, axis, radius = UP, None, .012
    if machine.tier == "t3a":
        normal = np.array([-1., 0., 0.])
    elif machine.tier == "t3c":
        # Brace the two exposed faces of the plinth below the die's orbit.
        normal = np.array([1. if index == 1 else -1., 0., 0.])
        point += normal * .045
    elif machine.tier == "t4c":
        normal = unit(np.array([point[0], point[1] - .25, 0.]))
    elif machine.tier == "t4b":
        if index == 1:
            # Work the open edge of the bench away from the first station's knob.
            point += np.array([.09, .09, 0.])
        else:
            normal = unit(np.array([point[0], point[1], 0.]))
            point[2] -= .04
    elif machine.tier == "t5b":
        normal = unit(np.array([point[0], point[1], 0.]))
    elif machine.tier == "t5c":
        axis, normal, radius = UP, None, .014
        point[2] += .017
    if index == 1:
        return (point, None), (axis, None), (radius, None), (normal, None)
    return (None, point), (None, axis), (None, radius), (None, normal)


def goblin_station(machine, index, target, settings, grips, rest):
    if crew_size(machine.tier) == 1:
        return stance(machine, target, settings)
    direction = machine.forward
    angle = (-.89, .89, 2.45)[index]
    if index == 0 and machine.tier == "t3c":
        angle = 1.55
    elif index == 0 and machine.tier in ("t4b", "t4c"):
        angle = 0.
    angle += settings.get("turn", 0.)
    if index == 2 and machine.tier == "t3a":
        direction = np.array([1., 0., 0.])
        angle = settings.get("turn", 0.)
    elif index > 0 and machine.tier == "t3c":
        direction = np.array([-1. if index == 1 else 1., 0., 0.])
        angle = settings.get("turn", 0.)
    elif index > 0 and np.linalg.norm(target[:2]) > .63:
        # Keep a worker on the outside of an exposed post rather than
        # standing through the deck to reach its outer edge.
        direction = unit(np.array([-target[0], -target[1], 0.]))
        angle = settings.get("turn", 0.)
    facing = yaw(np.cos(angle) * direction + np.sin(angle) * np.cross(UP, direction))
    origin = target - facing[:, 0] * settings["back"] + facing[:, 1] * settings.get("side", 0.)
    if grips[0] is None or grips[1] is None:
        side = "R" if grips[0] is None else "L"
        origin -= facing[:, 1] * rest[f"UpperArm_{side}"][1]
    if machine.tier == "t5c" and index == 1:
        origin[1] -= .13
    elif machine.tier == "t5b" and index == 1:
        origin[:2] += (.085, .06)
    origin[2] = 0.
    return origin, facing



# Distances are in the same model metres as the original machine.
GOBLIN_STATIONS = {
    "base": (
        {"back": 0.404, "turn": 0.515, "lean": -0.01, "min_crouch": 0.005, "elbowL": -0.569, "elbowR": -0.349},
    ),
    "t1": (
        {"back": 0.409, "side": 0.067, "lean": -0.036, "min_crouch": 0.071, "elbowL": 0.479, "elbowR": -1.28},
    ),
    "t2": (
        {"back": 0.524, "turn": -0.062, "side": -0.009, "min_crouch": 0.009, "elbowL": 0.312, "elbowR": -0.914},
        {"back": 0.493, "turn": -0.022, "side": -0.016, "min_crouch": 0.005, "elbowL": -1.65, "elbowR": 0.5},
    ),
    "t3a": (
        {"back": 0.411, "turn": -0.122, "side": -0.111, "lean": -0.023, "min_crouch": 0.077, "elbowL": -0.514, "elbowR": -0.116},
        {"back": 0.28, "turn": 0.202, "side": -0.049, "min_crouch": 0.107, "elbowL": -1.65, "elbowR": 0.141},
        {"back": 0.262, "turn": 0.076, "side": -0.033, "min_crouch": 0.064, "elbowL": 0.091, "elbowR": 0.341},
    ),
    "t3b": (
        {"back": 0.382, "turn": -0.018, "side": 0.168, "lean": 0.016, "min_crouch": 0.027, "elbowL": -0.294, "elbowR": -0.089},
        {"back": 0.312, "turn": 0.023, "side": 0.242, "lean": 0.007, "elbowL": -0.31, "elbowR": 0.5},
        {"back": 0.23, "turn": -0.106, "side": 0.191, "lean": 0.061, "min_crouch": 0.057, "elbowL": 0.066, "elbowR": 0.249},
    ),
    "t3c": (
        {"back": 0.23, "turn": -2.0, "side": 0.26, "lean": 0.108, "min_crouch": 0.112, "elbowL": -0.295, "elbowR": -0.06},
        {"back": 0.584, "turn": -0.082, "side": -0.032, "lean": 0.009, "min_crouch": 0.018, "elbowL": -1.65, "elbowR": 0.5},
        {"back": 0.67, "turn": -0.135, "side": -0.1, "lean": 0.031, "min_crouch": 0.2, "elbowL": -1.42, "elbowR": 0.084},
    ),
    "t4a": (
        {},
        {"back": 0.271, "turn": 0.446, "side": 0.062, "lean": -0.141, "min_crouch": 0.139, "elbowL": -0.755, "elbowR": 0.5},
        {},
    ),
    "t4b": (
        {"back": 0.405, "turn": -0.285, "side": 0.209, "min_crouch": 0.077, "elbowL": -0.592, "elbowR": 0.266},
        {"back": 0.452, "side": -0.014, "lean": -0.006, "elbowL": -0.741, "elbowR": -0.175},
        {"back": 0.418, "turn": -0.021, "side": -0.013, "lean": 0.027, "min_crouch": 0.009, "elbowL": -0.915, "elbowR": -1.38},
    ),
    "t4c": (
        {},
        {"back": 0.519, "side": -0.02, "min_crouch": 0.152, "elbowL": -0.261, "elbowR": -1.65},
        {"back": 0.439, "turn": 1.342, "side": -0.034, "min_crouch": 0.038, "elbowL": -0.664, "elbowR": 0.5},
    ),
    "t5a": (
        {"back": 0.246, "turn": -0.879, "side": -0.222, "lean": 0.013, "min_crouch": 0.114, "elbowL": -1.65, "elbowR": -1.636},
        {},
        {"back": 0.321, "turn": -0.052, "side": 0.179, "lean": 0.021, "min_crouch": 0.073, "elbowL": -0.594, "elbowR": -0.145},
    ),
    "t5b": (
        {"back": 0.474, "turn": -0.435, "side": -0.016, "lean": -0.009, "min_crouch": 0.111, "elbowL": -0.001, "elbowR": -0.018},
        {"back": 0.354, "side": 0.008, "min_crouch": 0.031, "elbowL": -0.973, "elbowR": -0.543},
        {"back": 0.478, "turn": 0.033, "side": -0.012, "lean": 0.008, "min_crouch": 0.082, "elbowL": -0.221, "elbowR": -0.94},
    ),
    "t5c": (
        {"back": 0.425, "turn": -0.705, "side": -0.02, "lean": 0.05, "min_crouch": 0.008, "elbowL": -1.602, "elbowR": -1.131},
        {"back": 0.297, "turn": 0.469, "side": 0.184, "lean": -0.27, "elbowL": -1.092, "elbowR": 0.042},
        {"back": 0.338, "turn": -2.0, "side": 0.102, "lean": 0.031, "min_crouch": 0.161, "elbowL": -1.03, "elbowR": 0.206},
    ),
}


def goblin_proportions(tier, index):
    if tier in ("base", "t1", "t2"):
        return 1.23, 2.00 if tier == "t2" else 1.92 if tier == "t1" else 1.78
    reach = 1.18
    if tier == "t3c":
        reach = 1.91 if index == 0 else 1.56
    elif tier in ("t4b", "t4c", "t5b"):
        reach = 1.35 if index == 0 else 1.52
    elif tier in ("t3a", "t3b"):
        reach = 1.31
    elif tier == "t5c" and index == 1:
        reach = 1.56
    if tier == "t5b" and index == 1:
        reach = 1.63
    return 1.0 - .035 * index, reach


def goblin_settings(tier, index):
    early = tier in ("base", "t1", "t2")
    settings = {"back": .36 if index < 2 else .37,
                "knees": .65, "elbowL": -.42, "elbowR": -.42,
                "min_crouch": .015 if early else .045}
    overrides = GOBLIN_STATIONS.get(tier, ())
    if index < len(overrides):
        settings.update(overrides[index])
    if tier == "t3c" and index == 0:
        settings["follow_side"] = True
    elif tier == "t3a" and index == 2:
        settings["boot_clearance_R"] = np.array([-.012, -.048, 0.])
    if tier == "t4a" and index == 1:
        settings["overhand"] = True
    return settings


def put_keeper(model, character, machine):
    asset, pieces, bind = character
    assembled = keep_machine(model)
    assembled["palette"] = model["palette"][:]
    assembled["sockets"] = {}
    order = sorted(set(pieces).intersection(bind))
    idle = model["bandNames"][0]
    crew = []
    for index in range(crew_size(machine.tier)):
        # The tall early pump calls for the tallest member of the small crew.
        scale, reach = goblin_proportions(machine.tier, index)
        rest, segments = goblin_bind(bind, scale, reach)
        grips, _, _, _ = crew_contact(machine, index, idle, 0.)
        add_goblin(assembled, asset, pieces, index, scale, bind, rest, segments, grips)
        for side in ("L", "R"):
            assembled["sockets"][f"keeper_{index}_Grip_{side}"] = rest[f"Grip_{side}"].tolist()
        gloves = {}
        for name in ("Hand_L", "Hand_R"):
            centre = bind["Grip_" + name[-1]]
            points = np.array([point for triangle, _ in pieces[name] for point in triangle])
            gloves[name] = scale * (points @ GAME_AXES.T - centre)
        positions = np.array([point for name, clip in machine.clips.items()
                              for fraction in np.linspace(0, 1, 7)
                              for point in crew_contact(machine, index, name, fraction * clip.duration)[0]
                              if point is not None])
        target = (positions.min(axis=0) + positions.max(axis=0)) * .5
        settings = {**goblin_settings(machine.tier, index), "character_scale": scale}

        origin, facing = goblin_station(machine, index, target, settings, grips, rest)
        crew.append((rest, gloves, target, settings, origin, facing))
    assembled["triangles"] = len(assembled["colourIndex"])
    errors, soles = [], []
    tools = tuple(tool_faces(model))
    for band_index, name in enumerate(model["bandNames"]):
        start, count = model["bands"][band_index]
        duration = machine.clips[name].duration
        for f in range(count):
            phase = f / (count if band_index == 0 else max(1, count - 1))
            for index, (rest, gloves, target, settings, origin, facing) in enumerate(crew):
                grips, axes, radii, normals = crew_contact(machine, index, name, duration * phase)
                planes = tuple(point if normal is not None else None
                               for point, normal in zip(grips, normals))
                surfaces = contact_surfaces(tools, model["frames"][start + f], planes) if any(
                    point is not None for point in planes) else (None, None)
                effort = .075 * np.sin(np.pi * phase) if band_index else 0.
                live = {**settings, "lean": settings.get("lean", 0.) + effort, "crouch": effort * .20}
                pose, reach, floor = fitted_pose(rest, origin, facing, grips, target, phase, live,
                                                axes, gloves, surfaces, radii, normals)
                assembled["frames"][start + f].extend(pose[part] for part in order)
                errors.append(reach)
                soles.append(floor)
    return assembled, {"frames": len(model["frames"]), "crew": len(crew),
                       "max_hand_gap_m": round(max(errors), 4), "max_foot_drift_m": round(max(soles), 4)}


def verify_baseline(model, path):
    key_value = re.compile(r"  (\w+): (.+?),?$")
    actual = {match[1]: json.loads(match[2]) for line in path.read_text().splitlines()
              if (match := key_value.fullmatch(line))}
    keys = ("bands", "bandNames", "bandSeconds", "frames", "groups", "positions",
            "normals", "palette", "colourIndex")
    mismatch = [key for key in keys if model[key] != actual[key]]
    if mismatch:
        raise ValueError(f"{path.name} did not reproduce shipped data: {', '.join(mismatch)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", type=Path)
    parser.add_argument("parts", type=Path)
    parser.add_argument("rig", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--baseline", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    artist = read_keeper(args.parts, args.rig)
    animated.OUTPUT_DIR = str(args.output)
    metrics = {}
    for tier, (stem, _, _) in FARMS.items():
        source = args.sources / (stem + ".glb")
        model = build(tier, source)
        filename = model["name"] + ".js"
        verify_baseline(model, args.baseline / filename)
        machine = Machine(tier, source, model["sourceFloor"])
        fitted, metrics[tier] = put_keeper(model, artist, machine)
        animated.write_js(fitted, filename, f"{source.name} and {args.parts.name}")
    print(json.dumps(metrics, indent=2))


if __name__ == "__main__":
    main()
