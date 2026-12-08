"""Compile a single skinned boss GLB for the flat-shaded game renderer."""
import argparse
import io
import json
import math
from pathlib import Path

from PIL import Image

from glb_to_animated import Animation, chain_of, node_index_by_chain, world_at
from glb_to_model import Gltf, mat_apply, mat_multiply, mat_rotate, to_srgb, triangle_normal


def texture(gltf, info):
    if not info:
        return None
    image = gltf.json["images"][gltf.json["textures"][info["index"]]["source"]]
    view = gltf.json["bufferViews"][image["bufferView"]]
    start = view.get("byteOffset", 0)
    return Image.open(io.BytesIO(gltf.bin[start:start + view["byteLength"]])).convert("RGB")


def pixel(image, uv):
    if image is None:
        return (1, 1, 1)
    x = int((uv[0] % 1) * image.width)
    y = int((uv[1] % 1) * image.height)
    return tuple(value / 255 for value in image.getpixel((x, y)))


def skin_positions(vertices, joints, weights, matrices):
    posed = []
    for vertex, indices, values in zip(vertices, joints, weights):
        influences = [(weight, mat_apply(matrices[joint], vertex))
                      for joint, weight in zip(indices, values) if weight]
        posed.append(tuple(sum(weight * point[axis] for weight, point in influences)
                          for axis in range(3)))
    return posed


def compile_model(gltf, height, yaw, walk_stride=None, stance_fraction=.55, mouth_socket=None):
    nodes = gltf.json["nodes"]
    meshes = [node for node in nodes if "mesh" in node]
    if len(meshes) != 1 or "skin" not in meshes[0]:
        raise ValueError("Expected one skinned mesh")
    node = meshes[0]
    skin = gltf.json["skins"][node["skin"]]
    parents, _ = node_index_by_chain(gltf)
    chains = [chain_of(index, parents) for index in skin["joints"]]
    inverse_binds = [[[row[c * 4 + r] for c in range(4)] for r in range(4)]
                     for row in gltf.accessor(skin["inverseBindMatrices"])]
    vertices, joints, weights, indices, colour_index, palette = [], [], [], [], [], []
    colours = {}
    for primitive in gltf.json["meshes"][node["mesh"]]["primitives"]:
        if primitive.get("mode", 4) != 4:
            raise ValueError("Expected indexed triangles")
        attributes = primitive["attributes"]
        data = {name: gltf.accessor(index) for name, index in attributes.items()
                if name in ("POSITION", "JOINTS_0", "WEIGHTS_0", "TEXCOORD_0", "COLOR_0")}
        primitive_indices = [i for (i,) in gltf.accessor(primitive["indices"])]
        material = gltf.json["materials"][primitive["material"]]
        pbr = material.get("pbrMetallicRoughness", {})
        base = texture(gltf, pbr.get("baseColorTexture"))
        emissive = texture(gltf, material.get("emissiveTexture"))
        factor = pbr.get("baseColorFactor", [1, 1, 1])
        emit_factor = material.get("emissiveFactor", [0, 0, 0])
        indices.extend(len(vertices) + i for i in primitive_indices)
        vertices.extend(data["POSITION"])
        joints.extend(data["JOINTS_0"])
        weights.extend(tuple(v / sum(row) for v in row) for row in data["WEIGHTS_0"])
        for begin in range(0, len(primitive_indices), 3):
            corners = primitive_indices[begin:begin + 3]
            uv = (0, 0)
            if base or emissive:
                coords = data["TEXCOORD_0"]
                uv = tuple(sum(coords[i][axis] for i in corners) / 3 for axis in range(2))
            rgb = pixel(base, uv)
            paint = data.get("COLOR_0")
            if paint:
                tint = [sum(paint[i][axis] for i in corners) / 3 for axis in range(3)]
            else:
                tint = [1, 1, 1]
            linear = [value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
                      for value in rgb]
            emission = max(value * fac for value, fac in zip(pixel(emissive, uv), emit_factor))
            entry = tuple(round(to_srgb(value * fac * colour) * 63) / 63
                          for value, fac, colour in zip(linear, factor, tint)) + (round(emission, 2),)
            if entry not in colours:
                colours[entry] = len(palette)
                palette.append(entry)
            colour_index.append(colours[entry])

    animations = {clip.name: clip for clip in
                  (Animation(gltf, i) for i in range(len(gltf.json["animations"])))}
    idle = animations["Idle"]

    def pose(clip, time):
        return [mat_multiply(world_at(chain, clip, time, nodes), inverse)
                for chain, inverse in zip(chains, inverse_binds)]

    rest = skin_positions(vertices, joints, weights, pose(idle, 0))
    floor = min(point[1] for point in rest)
    scale = height / (max(point[1] for point in rest) - floor)
    # Same glTF to game axes as the rigid-clip importer.
    remap = [[0, 0, scale, 0], [scale, 0, 0, 0],
             [0, scale, 0, -scale * floor], [0, 0, 0, 1]]
    conversion = mat_multiply(mat_rotate("z", math.radians(yaw)), remap)
    rest = [mat_apply(conversion, point) for point in rest]
    positions, normals = [], []
    for begin in range(0, len(indices), 3):
        triangle = [rest[i] for i in indices[begin:begin + 3]]
        positions.extend(round(v, 5) for point in triangle for v in point)
        normals.extend(round(v, 5) for v in triangle_normal(triangle))

    band_names = ["Idle", "Walk", "Roar", "Bite", "Death"]
    if "Jump" in animations:
        band_names.append("Jump")
    walk_feet = []
    if walk_stride:
        joint_names = {nodes[node]["name"]: i for i, node in enumerate(skin["joints"])}
        walk = animations["Walk"]
        for side, phase in (("L", 0), ("R", .5)):
            foot = joint_names[f"Foot_{side}"]
            toe = joint_names[f"Toe_{side}"]
            shin = joint_names[f"LowerLeg_{side}"]
            def point(time):
                transform = world_at(chains[foot], walk, time, nodes)
                return [round(v, 6) for v in mat_apply(conversion, [row[3] for row in transform[:3]])]
            count = max(6, round(walk.duration * 24))
            touchdown = phase * walk.duration
            planted_pose = [mat_multiply(conversion, matrix) for matrix in pose(walk, touchdown)]
            part = [i for i, (indices, influences) in enumerate(zip(joints, weights))
                    if sum(weight for joint, weight in zip(indices, influences) if joint in (foot, toe)) > .9999]
            sole = min(point[2] for point in skin_positions(
                (vertices[i] for i in part), (joints[i] for i in part), (weights[i] for i in part), planted_pose))
            matrices = [planted_pose[index] for index in (foot, toe)]
            walk_feet.append(dict(phase=phase, fraction=stance_fraction, joints=[foot, toe], shin=shin,
                                  anchor=point(touchdown), soleHeight=round(sole, 6),
                                  matrices=[[round(value, 6) for row in matrix[:3] for value in row]
                                            for matrix in matrices],
                                  samples=[point(i * walk.duration / count) for i in range(count)]))
    frames, bands, seconds = [], [], []
    for name in band_names:
        clip = animations[name]
        loop = name in ("Idle", "Walk")
        # Keep the authored takeoff and touchdown at samples 40 and 83.
        count = 101 if name == "Jump" else max(6, round(clip.duration * 24))
        bands.append([len(frames), count])
        seconds.append(round(clip.duration, 4))
        for frame in range(count):
            time = clip.duration * frame / (count if loop else count - 1)
            matrices = [mat_multiply(conversion, matrix) for matrix in pose(clip, time)]
            frames.append([round(matrix[row][col], 6)
                           for matrix in matrices for row in range(3) for col in range(4)])
    model = dict(unitsToPx=31.8032, triangles=len(colour_index), palette=palette,
                 positions=positions, normals=normals, colourIndex=colour_index,
                 frames=frames, bands=bands, bandNames=band_names, bandSeconds=seconds,
                 skin=dict(vertices=[round(v, 6) for p in vertices for v in p], indices=indices,
                           joints=[v for row in joints for v in row],
                           weights=[round(v, 6) for row in weights for v in row]))
    if walk_stride:
        model.update(walkStride=walk_stride * scale, walkFeet=walk_feet)
    if mouth_socket:
        model["mouthSocket"] = [round(v, 6) for v in mat_apply(conversion, mouth_socket)]
    return model


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--height", type=float, default=1.05)
    parser.add_argument("--yaw", type=float, default=0)
    parser.add_argument("--walk-stride", type=float, help="forward distance per full walking cycle, in source metres")
    parser.add_argument("--stance-fraction", type=float, default=.55)
    parser.add_argument("--mouth-socket", nargs=3, type=float, metavar=("X", "Y", "Z"),
                        help="firing point at Roar peak in glTF coordinates")
    args = parser.parse_args()
    if args.walk_stride is not None and (not math.isfinite(args.walk_stride) or args.walk_stride <= 0):
        parser.error("--walk-stride must be positive and finite")
    if not .5 <= args.stance_fraction < 1:
        parser.error("--stance-fraction must be at least one-half and less than one")
    model = compile_model(Gltf(str(args.source)), args.height, args.yaw, args.walk_stride, args.stance_fraction, args.mouth_socket)
    with args.output.open("w") as out:
        out.write("// Generated by dev/tools/glb_to_skinned.py from Chimera Rex.\n")
        out.write('GLModels.register("enemy-dinomech", {\n')
        for key, value in model.items():
            out.write(f"  {key}: {json.dumps(value, separators=(',', ':'))},\n")
        out.write("});\n")


if __name__ == "__main__":
    main()
