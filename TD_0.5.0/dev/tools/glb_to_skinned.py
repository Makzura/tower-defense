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


def compile_model(gltf, height, yaw):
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
    frames, bands, seconds = [], [], []
    for name in band_names:
        clip = animations[name]
        loop = name in ("Idle", "Walk")
        count = max(6, round(clip.duration * 24))
        bands.append([len(frames), count])
        seconds.append(round(clip.duration, 4))
        for frame in range(count):
            time = clip.duration * frame / (count if loop else count - 1)
            matrices = [mat_multiply(conversion, matrix) for matrix in pose(clip, time)]
            frames.append([round(matrix[row][col], 6)
                           for matrix in matrices for row in range(3) for col in range(4)])
    return dict(unitsToPx=31.8032, triangles=len(colour_index), palette=palette,
                positions=positions, normals=normals, colourIndex=colour_index,
                frames=frames, bands=bands, bandNames=band_names, bandSeconds=seconds,
                skin=dict(vertices=[round(v, 6) for p in vertices for v in p], indices=indices,
                          joints=[v for row in joints for v in row],
                          weights=[round(v, 6) for row in weights for v in row]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--height", type=float, default=1.05)
    parser.add_argument("--yaw", type=float, default=0)
    args = parser.parse_args()
    model = compile_model(Gltf(str(args.source)), args.height, args.yaw)
    with args.output.open("w") as out:
        out.write("// Generated by dev/tools/glb_to_skinned.py from Chimera Rex.\n")
        out.write('GLModels.register("enemy-dinomech", {\n')
        for key, value in model.items():
            out.write(f"  {key}: {json.dumps(value, separators=(',', ':'))},\n")
        out.write("});\n")


if __name__ == "__main__":
    main()
