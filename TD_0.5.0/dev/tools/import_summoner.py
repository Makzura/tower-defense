"""Compile the seven rebuilt Summoner bodies (rest + summoning gesture, crosspath marks as groups).

    python dev/tools/import_summoner.py <exports dir with base/ a3/ ... b5/> <output dir>

Each export folder holds <body>.glb and the stats.json written by the asset-forge rigid exporter. Writes
summoner-<body>.js and summoner-hands.json (both hands per frame, model units, for the review captures).
"""
import argparse
import json
from pathlib import Path
import re
from types import SimpleNamespace

import glb_to_animated as animated
from glb_to_model import Gltf

BODIES = ("base", "a3", "a4", "a5", "b3", "b4", "b5")
MARKS = {"base": {"mark_a1", "mark_a2", "mark_b1", "mark_b2"},
         "a3": {"mark_b1", "mark_b2"}, "a4": {"mark_b1", "mark_b2"}, "a5": {"mark_b1", "mark_b2"},
         "b3": set(), "b4": set(), "b5": set()}
TIER_BODY = {"base": "base", "a1": "base", "a2": "base", "b1": "base", "b2": "base",
             "a3": "a3", "a4": "a4", "a5": "a5", "b3": "b3", "b4": "b4", "b5": "b5"}
HUMAN_HEIGHT = 1.80
RIFLEMAN_MODEL_HEIGHT = 1.79928


def compile_body(source, body, output):
    model_name = f"summoner-{body}"
    stats = json.loads((source / "stats.json").read_text())
    measured = stats["rest_height"]
    if not measured or abs(measured["height_m"] - HUMAN_HEIGHT) > .06:
        raise ValueError(f"{body} has no plausible standing human measurement: {measured}")
    if stats["pedestals"] or stats["lowest_z"] < -.006 or not stats["within_budget"]:
        raise ValueError(f"{body} failed grounding, plinth or triangle budget")
    if set(stats["actions"]) != {"rest", "attack"}:
        raise ValueError(f"{body} must export exactly rest and attack")
    gltf = Gltf(source / f"{body}.glb")
    options = SimpleNamespace(name=model_name, size=None, yaw=180, idle_fps=1, action_fps=24,
                              min_frames=1, exclude=[], two_sided="", glow="emissive",
                              emit_cap=None, tint={}, require_flat_colour=True)
    model = animated.build(gltf, options)
    if model["bandNames"] != ["rest", "attack"] or model["bands"] != [[0, 1], [1, 24]]:
        raise ValueError(f"{body} animation must be one rest frame and 24 gesture frames: {model['bands']}")
    groups = {group["name"] for group in model["groups"] if group["count"]}
    marks = {name for name in groups if name.startswith("mark_")}
    if marks != MARKS[body]:
        raise ValueError(f"{body} mark groups {sorted(marks)} != {sorted(MARKS[body])}")
    if abs(measured["sole_z"] - model["sourceFloor"]) > .006:
        raise ValueError(f"{body} rests above or below its own lowest point")
    model["actorScale"] = RIFLEMAN_MODEL_HEIGHT / measured["height_m"]
    parent, names = animated.node_index_by_chain(gltf)
    nodes = gltf.json["nodes"]
    clips = [animated.Animation(gltf, i) for i in animated.clip_order(gltf)]

    def pos(chain, clip, seconds):
        x, y, z = [row[3] for row in animated.world_at(chain, clip, seconds, nodes)[:3]]
        # Blender -X (author front) becomes model +Y, the Summoner family facing.
        return [round(-z, 5), round(-x, 5), round(y - model["sourceFloor"], 5)]

    hands = {}
    for side in ("L", "R"):
        matches = [name for name in names if re.fullmatch(r"hand[. _-]?" + side, name, re.I)]
        if len(matches) != 1:
            raise ValueError(f"{body} needs exactly one Hand.{side} bone, found {matches}")
        hands[side] = animated.chain_of(names[matches[0]], parent)
    frames = []
    for index, (clip, (_, count)) in enumerate(zip(clips, model["bands"])):
        span = count if index == 0 else max(1, count - 1)
        for frame in range(count):
            seconds = clip.duration * frame / span
            frames.append({side: pos(chain, clip, seconds) for side, chain in hands.items()})
    animated.OUTPUT_DIR = str(output)
    animated.write_js(model, f"{model_name}.js", f"{body}.glb")
    return frames


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("exports", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    hands = {body: compile_body(args.exports / body, body, args.output) for body in BODIES}
    for body in BODIES:
        print(f"{body}: rest + 24 gesture frames", flush=True)
    (args.output / "summoner-hands.json").write_text(
        json.dumps({tier: hands[body] for tier, body in TIER_BODY.items()}))


if __name__ == "__main__":
    main()
