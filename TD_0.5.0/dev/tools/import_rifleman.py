"""Compile the Asset Forge rigid exports into the Rifleman's nine game models."""

import argparse
import json
from pathlib import Path
from types import SimpleNamespace

import glb_to_animated as animated

TIERS = ("base", "t1", "t2", "a3", "a4", "a5", "b3", "b4", "b5")


def compile_tier(tier, output, brief):
    name = "Rifleman" + tier.capitalize()
    part = output / name
    glb = part / (name + "_runtime.glb")
    asset = animated.Gltf(str(glb))
    by_name = {clip["name"]: clip for clip in asset.json["animations"]}
    want = brief["clips"]
    if set(by_name) != set(want):
        raise ValueError(f"{tier} animation mismatch: {set(by_name) ^ set(want)}")
    asset.json["animations"] = [by_name[k] for k in want]
    options = SimpleNamespace(
        name="rifleman-" + tier, idle_fps=8.0, action_fps=24.0, min_frames=6,
        size=None, exclude=[], two_sided="", yaw=90.0, glow="emissive",
        emit_cap=None, tint={},
    )
    model = animated.build(asset, options)
    assert model["bandNames"] == list(want)
    for clip, actual in zip(want.values(), model["bandSeconds"]):
        if abs(actual - clip["seconds"]) > .01:
            raise ValueError(f"{tier} clip duration {actual} differs from {clip['seconds']}")
    socket_points = json.loads((part / "sockets.json").read_text())
    sockets = {}
    groups = {g["name"] for g in model["groups"]}
    for key, point in socket_points.items():
        bone = "Hand_L" if key == "flare_tip" else "Hand_R"
        if bone not in groups:
            raise ValueError(f"{tier} socket {key} has no {bone} group")
        x, y, z = point
        # Blender -Y becomes game +X, then the Rifleman family uses +Y front.
        sockets[key] = {"group": bone, "point": [-x, -y, z]}
    model["sockets"] = sockets
    return model, glb.name


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("finished", type=Path)
    parser.add_argument("briefs", type=Path)
    parser.add_argument("target", type=Path)
    parser.add_argument("tiers", nargs="*", choices=TIERS, metavar="TIER")
    args = parser.parse_args()
    briefs = json.loads(args.briefs.read_text())
    models = [compile_tier(tier, args.finished, briefs[tier]) for tier in args.tiers or TIERS]
    args.target.mkdir(parents=True, exist_ok=True)
    animated.OUTPUT_DIR = str(args.target)
    for model, glb in models:
        animated.write_js(model, model["name"] + ".js", glb)
        print(model["name"], model["triangles"], len(model["bands"]), flush=True)


if __name__ == "__main__":
    main()
