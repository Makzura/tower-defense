"""Rebuild the Mana Well upgrades from their original GLBs without staging decks."""
import argparse
from pathlib import Path
import re
from types import SimpleNamespace

import glb_to_animated as animated
from glb_to_model import Gltf

# Preserve the existing game material treatment for glass over the mana meshes.
MODELS = {
    "t1": ("hand_pump_t1_2", "pump1", "pump1_bottle_body pump1_bottle_neck pump1_bottle_shoulder"),
    "t2": ("reinforced_pump_t2_2", "pump2", "pump2_bottle_body pump2_bottle_neck pump2_bottle_shoulder"),
    "t3a": ("mana_refinery_t3a", "a3", "a3_bottle_body a3_bottle_neck a3_chamber_glass a3_jar_glass"),
    "t3b": ("arcane_scanner_t3b", "b3", "b3_vial_body b3_vial_shoulder"),
    "t3c": ("fate_shrine_t3c", "c3", ""),
    "t4a": ("mana_generator_t4a", "a4", "a4_bottle_body a4_bottle_neck a4_jar_glass a4_neck_glass a4_res_glass"),
    "t4b": ("zone_orrery_t4b", "b4", "b4_vial_body b4_vial_shoulder"),
    "t4c": ("fate_manipulator_t4c", "c4", ""),
    "t5a": ("a5-mana-vault-engine", "a5",
            "a5_res_glass a5_pump_glass_0 a5_pump_glass_1 a5_pump_glass_2 a5_pump_glass_3"),
    "t5b": ("b5-azure-panopticon", "b5", "b5_vial_glass"),
    "t5c": ("c5-house-always-wins", "c5", ""),
}
DECK_EXTRAS = {
    "c3": r"deck_.*|corner_plate_.*",
    "c4": r"deck_.*|corner_plate_.*",
    "b4": r"tier2|tier_brace_.*|brace_rivet_.*",
    "a5": r"corner_.*|rim_.*",
    "b5": r"deck(?:_.*)?",
    "c5": r"deck(?:_.*)?|rear_step|mage_plinth(?:_top)?",
}


def deck_nodes(asset, prefix):
    accents = DECK_EXTRAS.get(prefix)
    components = r"plank_\d+|strap_[\da-b]+|bolt_[01][ab]|bolt_\d+" if prefix.startswith("pump") else (
        r"plank_\d+|strap_\d+|bolt_[01][ab]"
    )
    if accents:
        components += "|" + accents
    return [node["name"] for node in asset.json["nodes"]
            if re.fullmatch(prefix + "_(?:" + components + ")", node.get("name", ""))]


def prepare(tier, asset):
    if tier == "base":
        return []
    _, prefix, glass = MODELS[tier]
    dropped = deck_nodes(asset, prefix)
    if not dropped:
        raise ValueError(f"{glb} has none of the expected deck meshes")
    # Formerly deck-mounted assemblies move together so the operator's hands
    # keep their original relationship to any controls. A wrapper outside the
    # animated nodes applies the offset to bind geometry and every clip.
    raised = {"c3": .08, "b4": .17, "c4": .08, "c5": .35}
    if prefix in raised:
        nodes = asset.json["nodes"]
        scene = asset.json["scenes"][asset.json.get("scene", 0)]
        root = nodes[scene["nodes"][0]]
        keep_at_tile = re.compile(r"b4_(?:emit_|range_ring|wave_spin|cap_orb_)")
        def move(index):
            name = nodes[index].get("name", "")
            if prefix == "c5":
                return name == "c5_novice"
            return prefix != "b4" or not keep_at_tile.match(name)
        move_indices = [i for i in root["children"] if move(i)]
        root["children"] = [i for i in root["children"] if i not in move_indices] + [len(nodes)]
        nodes.append({"name": "grounded assembly", "children": move_indices,
                      "translation": [0, -raised[prefix], 0]})
    return [*glass.split(), *dropped]


def build(tier, glb):
    asset = Gltf(glb)
    dropped = prepare(tier, asset)
    return animated.build(asset, SimpleNamespace(
        name="farm-" + tier, idle_fps=8.0, action_fps=24.0, min_frames=6,
        size=None, exclude=dropped, two_sided="", yaw=0.0,
        glow="emissive", emit_cap=.8, tint={},
    ))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    animated.OUTPUT_DIR = str(args.output)
    for tier, (stem, _, _) in MODELS.items():
        model = build(tier, args.sources / (stem + ".glb"))
        animated.write_js(model, model["name"] + ".js", stem + ".glb")
        print(model["name"], model["triangles"])


if __name__ == "__main__":
    main()
