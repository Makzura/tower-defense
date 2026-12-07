"""Regression coverage for painted skin and for unbaked game textures."""
import unittest

from glb_to_model import Gltf, collect, material_entry, to_srgb


class PaintedMesh(Gltf):
    def __init__(self):
        self.bin = bytes((128, 64, 32, 255, 128, 64, 32, 255, 128, 64, 32, 255))
        self.json = {
            "scenes": [{"nodes": [0]}],
            "nodes": [{"name": "Painted skin", "mesh": 0}],
            "meshes": [{"primitives": [{"attributes": {"POSITION": 0, "COLOR_0": 1}, "material": 0}]}],
            "materials": [{"pbrMetallicRoughness": {"baseColorFactor": [.8, 1, .5, 1]}}],
            "accessors": [None, {"componentType": 5121, "type": "VEC4", "count": 3,
                                 "bufferView": 0, "normalized": True}],
            "bufferViews": [{"byteLength": len(self.bin)}],
        }

    def accessor(self, index):
        if index == 0:
            return [(0, 0, 0), (1, 0, 0), (0, 1, 0)]
        return super().accessor(index)


class GameColourTest(unittest.TestCase):
    def test_vertex_paint_modulates_colour_in_linear_light(self):
        mesh = PaintedMesh()
        triangle = collect(mesh)[0]["triangles"][0]
        colour = material_entry(mesh.json["materials"][triangle[1]], {})
        want = [.8*128/255, 64/255, .5*32/255]
        for actual, expected in zip(colour[:3], want):
            self.assertAlmostEqual(actual, to_srgb(expected), places=3)

    def test_texture_without_bake_fails_the_flat_colour_import(self):
        mesh = PaintedMesh()
        mesh.json["materials"][0]["pbrMetallicRoughness"]["baseColorTexture"] = {"index": 0}
        with self.assertRaisesRegex(ValueError, "bake the base colour texture"):
            collect(mesh, require_flat_colour=True)


if __name__ == "__main__":
    unittest.main()
