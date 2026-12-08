"""Fit the same human to twelve Farm machines while preserving their geometry and motion."""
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
    "t3a": (("valve", (0, 0, .095)), ("valve", (0, 0, -.095))),
    "t3b": (("lever_knob_0", (0, 0, 0)), ("lever_knob_1", (0, 0, 0))),
    "t3c": (("wand", (0, 0, 0)), None),
    "t4a": (("valve", (0, 0, .085)), ("lever_grip", (0, 0, 0))),
    "t4b": (None, ("handle_knob", (0, 0, 0))),
    "t4c": (None, ("staff", (0, 0, 0))),
    "t5a": (("handwheel_ring", (.106, 0, 0)), ("handwheel_ring", (-.106, 0, 0))),
    "t5b": (("console_top", (.12, .015, -.10)), ("lever_knob", (0, 0, 0))),
    "t5c": (("rail_knob_1", (0, 0, 0)), ("staff_shaft", (0, -.22, 0))),
}
ACTION_CONTROLS = {"t4a": {"withdraw": (("valve_storage", (0, 0, .08)), ("lever_grip", (0, 0, 0)))}}
# Changes of stance are operator-side. All distances use the same metre scale.
STANCES = {
    "base": {"back": 0.512, "side": 0.02, "turn": -0.056, "lean": -0.024,
             "crouch": 0, "knees": 0.936, "elbowL": 0.398, "elbowR": -1.024, "offhand_reach": -.05},
    "t1": {"back": 0.388, "side": 0.031, "turn": 0.009, "lean": 0.008,
             "crouch": -0.105, "knees": 0.921, "elbowL": -0.515, "elbowR": -1.277},
    "t2": {"back": 0.463, "side": 0.027, "turn": 0.125, "lean": 0.065,
             "crouch": -0.031, "knees": 0.476, "elbowL": -1.227, "elbowR": -0.862},
    "t3a": {"back": 0.498, "side": 0.065, "turn": 0.011, "lean": -0.005,
             "crouch": -0.022, "knees": 2.587, "elbowL": -1.291, "elbowR": 0.7},
    "t3c": {"back": 0.588, "side": -0.247, "turn": 0.076, "lean": -0.022,
             "crouch": -0.007, "knees": 2.705, "elbowL": -0.067, "elbowR": -0.922, "offhand_reach": .10},
    "t4a": {"back": 0.416, "side": 0.02, "turn": 0.076, "lean": 0.002,
             "crouch": 0.019, "knees": 1.695, "elbowL": -0.427, "elbowR": 0.372},
    "t4b": {"back": 0.624, "side": -0.024, "turn": -0.016, "lean": 0.089,
             "crouch": -0.004, "knees": 1.068, "elbowL": -0.149, "elbowR": -0.388},
    "t5b": {"back": 0.575, "side": -0, "turn": -0.005, "lean": 0.18,
             "crouch": -0.161, "knees": 1.4, "elbowL": -0.213, "elbowR": 0.142},
    "t5c": {"back": 0.32, "side": -0.11, "turn": 0.108, "lean": -0.008,
             "crouch": -0.025, "knees": 1.696, "elbowL": -0.049, "elbowR": -0.262},
    "t4c": {"back": 0.42},
}
HANDLE_RADII = {
    "crank_grip": .026, "lever_grip": .036, "lever_knob": .020,
    "lever_knob_0": .025, "lever_knob_1": .025, "rail_knob_1": .026,
    "wand": .017, "staff": .021, "staff_shaft": .020, "handle_knob": .028,
    "valve": .017, "handwheel_ring": .014, "console_top": .001,
}
FACE_NORMALS = {"valve": (1, 1), "handwheel_ring": (2, -1), "console_top": (1, 1),
                "rail_knob_1": (1, 1)}
SHAFTS = set(HANDLE_RADII) - set(FACE_NORMALS)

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
        self.actions = ACTION_CONTROLS.get(tier, {})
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
        if name in self.actions:
            other = tuple(self.grip(control, clip, time) for control in self.actions[name])
            phase = time / clip.duration
            f = min(1., phase / .22, (1. - phase) / .22)
            blend = f * f * (3. - 2. * f)
            grips = tuple(a + blend * (b - a) for a, b in zip(grips, other))
        return grips[::-1] if self.swap else grips

    def contact_frames(self, name, time):
        clip = self.clips[name]
        axes, radii, normals = [], [], []
        for control in self.controls:
            key = control[0] if control is not None else None
            if key in SHAFTS:
                axes.append(unit(GAME_AXES @ self.transform(key, clip, time)[:3, 1]))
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
    """Animate only the human. Contacts come directly from the machine clip."""
    direction, across = facing[:, 0], facing[:, 1]
    working = np.mean([p for p in targets if p is not None], axis=0)
    height = min(p[2] for p in targets if p is not None)
    # Drop the hips for low handles and follow the operator's effort with the
    # shoulders. The feet stay planted under the same stance across clips.
    shoulder_height = (rest["UpperArm_L"][2] + rest["UpperArm_R"][2]) * .5
    crouch = float(np.clip(shoulder_height - height - .32 + settings.get("crouch", 0.), .045, .56))
    peak = float(np.clip(.23 + (.9 - height) * .37, .16, .56)) + settings.get("lean", 0.)
    waist = rest["Pelvis"]
    shift = float(np.clip(np.dot(working - reference, direction), -.10, .13))
    weight = float(np.clip(shift * .33, -.035, .045))
    pelvis = base + facing @ waist - UP * crouch + direction * weight
    trunk = facing @ lean(peak + .04 * np.sin(2 * np.pi * phase))
    shoulder_anchor = base + facing @ waist - UP * crouch
    pose = {"Pelvis": matrix(facing @ lean(peak * .22), waist, pelvis)}
    pose["Torso"] = matrix(trunk, waist, pelvis)
    neck = pelvis + trunk @ (rest["Head"] - waist)
    pose["Head"] = matrix(facing @ lean(peak * .48), rest["Head"], neck)
    errors, feet = [], []
    for side, target, shaft, handle_radius, normal, surface in zip(
            ("L", "R"), targets, shaft_axes, radii, normals, surfaces):
        upper, lower, hand = (f"{part}_{side}" for part in ("UpperArm", "Forearm", "Hand"))
        grip = rest[f"Grip_{side}"]
        shoulder = shoulder_anchor + trunk @ (rest[upper] - waist) + direction * weight
        first = norm(rest[lower] - rest[upper])
        second = norm(rest[hand] - rest[lower])
        sign = 1. if rest[upper][1] > waist[1] else -1.
        pole = across * sign * .85 + UP * settings.get("elbow" + side, -.8) - direction * .16
        if target is None:
            offhand = settings.get("offhand_reach", .26)
            target = shoulder + direction * (offhand + .045 * np.sin(2 * np.pi * phase))
            target += across * sign * .12 - UP * (.30 - .07 * np.sin(np.pi * phase))
            working_hand = False
        else:
            working_hand = True
        grip_vector = grip - rest[hand]
        grip_offset = facing @ grip_vector
        bound_target = target
        for _ in range(6 if handle_radius and gloves else 3):
            elbow, wrist = joint(shoulder, bound_target - grip_offset, first, second, pole)
            approach = target - elbow
            if shaft is not None:
                radial = approach - shaft * np.dot(approach, shaft)
                if norm(radial) > .035:
                    approach = radial
            if normal is not None:
                approach = -normal
            hand_rotation = swing(facing @ grip_vector, approach) @ facing
            if handle_radius and gloves and (shaft is not None or normal is not None):
                # Brace the shaped glove on the wide pump's handle surface.
                # The nearest glove point sits on the tangent plane, keeping
                # the handle outside the glove mesh as it turns.
                outward = normal
                if outward is None:
                    radial = approach - shaft * np.dot(approach, shaft)
                    outward = -unit(radial if norm(radial) > .001 else UP - shaft * np.dot(UP, shaft))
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
        pose[hand] = matrix(hand_rotation, rest[hand], wrist)
        if working_hand:
            errors.append(norm(wrist + grip_offset - bound_target))

        thigh, shin, foot = (f"{part}_{side}" for part in ("Thigh", "Shin", "Foot"))
        hip = pelvis + facing @ (rest[thigh] - waist)
        ankle = base + facing @ rest[foot] + across * sign * .04 - direction * sign * .055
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
    parts = collect(asset, [], require_flat_colour=True)
    by_name = {}
    for part in parts:
        name, separator, _ = part["name"].partition("__")
        if not separator:
            raise ValueError(f"{part['name']} has no keeper component prefix")
        by_name.setdefault(name, []).extend(part["triangles"])
    rest = {name: np.array([-y, x, z])
            for name, (x, y, z) in json.loads(rig_path.read_text()).items()}
    if set(by_name) != set(rest) - {"Grip_L", "Grip_R"}:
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


def put_keeper(model, character, machine):
    asset, pieces, rest = character
    assembled = keep_machine(model)
    assembled["palette"] = model["palette"][:]
    name_order = sorted(pieces)
    for name in name_order:
        start = len(assembled["colourIndex"]) * 3
        for face, material in pieces[name]:
            points = [tuple(GAME_AXES @ point) for point in face]
            color = list(material_entry(asset.json["materials"][material], {}, "emissive", .8))
            if color not in assembled["palette"]:
                assembled["palette"].append(color)
            assembled["colourIndex"].append(assembled["palette"].index(color))
            assembled["positions"].extend(round(v, 5) for point in points for v in point)
            assembled["normals"].extend(round(v, 5) for v in triangle_normal(points))
        assembled["groups"].append({"name": "keeper_" + name, "first": start,
                                    "count": len(assembled["colourIndex"]) * 3 - start})
    assembled["triangles"] = len(assembled["colourIndex"])
    idle = model["bandNames"][0]
    grip_rest = machine.grips(idle, 0.)
    target = np.mean([grip for grip in grip_rest if grip is not None], axis=0)
    settings = STANCES.get(machine.tier, {})
    gloves = {}
    for name in ("Hand_L", "Hand_R"):
        centre = rest["Grip_" + name[-1]]
        points = np.array([point for triangle, _ in pieces[name] for point in triangle])
        gloves[name] = points @ GAME_AXES.T - centre
    origin, facing = stance(machine, target, settings)
    errors, soles = [], []
    tools = tuple(tool_faces(model))
    for index, name in enumerate(model["bandNames"]):
        start, count = model["bands"][index]
        duration = machine.clips[name].duration
        for f in range(count):
            phase = f / (count if index == 0 else max(1, count - 1))
            time = duration * phase
            grips = machine.grips(name, time)
            axes, radii, normals = machine.contact_frames(name, time)
            surfaces = contact_surfaces(tools, model["frames"][start + f], grips)
            pose, reach, floor = fitted_pose(rest, origin, facing, grips, target, phase, settings,
                                            axes, gloves, surfaces, radii, normals)
            assembled["frames"][start + f].extend(pose[name] for name in name_order)
            errors.append(reach)
            soles.append(floor)
    return assembled, {"frames": len(errors), "max_hand_gap_m": round(max(errors), 4),
                       "max_foot_drift_m": round(max(soles), 4)}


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
