import glob
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(ROOT, "tests", "fixtures")
SCRIPT = os.path.join(ROOT, "xs_from_dxf.py")


def run(*args, cwd=None):
    return subprocess.run([sys.executable, *args], cwd=cwd, capture_output=True, text=True, check=True)


def load(path):
    z = zipfile.ZipFile(path)
    return {n: z.read(n) for n in z.namelist() if not n.endswith("/")}


class GeneratorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = os.path.join(self.tmp.name, "board.xs")

    def tearDown(self):
        self.tmp.cleanup()

    def generate(self, side="F", *extra):
        run(SCRIPT, os.path.join(FIX, f"schnupperblinki-{side}_Cu.dxf"), "-o", self.out,
            "--drill", os.path.join(FIX, "schnupperblinki-drill.drl"), "--preview", *extra)
        return load(self.out)

    def displays(self, files):
        proj = json.loads(files["project.json"])
        out = []
        for cid in reversed(proj["modules"]["canvases"]):
            out += json.loads(files[f"canvases/{cid}/displays-0.json"])["displays"]
        return out

    def test_three_objects_with_valid_vector(self):
        files = self.generate()
        d = self.displays(files)
        self.assertEqual([x["isFill"] for x in d], [True, False, False])
        h = d[0]["vectorRef"]["vectorHash"]
        data = json.loads(files["vectors/svg/data-0.json"])["entries"][h]
        self.assertEqual(hashlib.sha256(data.encode()).hexdigest(), h)

    def test_board_and_cut_size(self):
        d = self.displays(self.generate())
        self.assertAlmostEqual(d[0]["width"], 32.55, places=2)
        self.assertAlmostEqual(d[0]["height"], 57.55, places=2)
        self.assertAlmostEqual(d[1]["width"], 32.45, places=2)
        self.assertEqual(d[2]["dPath"].count("M"), 37)

    def test_bindings_reference_existing_displays(self):
        files = self.generate()
        ids = {x["id"] for x in self.displays(files)}
        dev = json.loads(files[next(n for n in files if n.startswith("devices/"))])
        bound = set()
        for proc in dev["processing"].values():
            for mode in proc["modes"].values():
                self.assertTrue(mode["data"]["isProcessByLayer"])
                for b in mode["bindings"]:
                    self.assertTrue(set(b["displayIds"]) <= ids)
                    bound |= set(b["displayIds"])
                    for p in b.get("patchIds", []):
                        self.assertIn(p, mode["patches"])
        self.assertEqual(bound, ids)

    def test_holes_on_first_canvas(self):
        files = self.generate()
        proj = json.loads(files["project.json"])
        first, main = proj["modules"]["canvases"]
        self.assertEqual(proj["activeCanvasId"], first)
        hd = json.loads(files[f"canvases/{first}/displays-0.json"])["displays"]
        md = json.loads(files[f"canvases/{main}/displays-0.json"])["displays"]
        self.assertEqual([x["isFill"] for x in hd], [False])
        self.assertEqual([x["isFill"] for x in md], [True, False])
        dev = json.loads(files[next(n for n in files if n.startswith("devices/"))])
        self.assertEqual(list(dev["processing"]), [first, main])
        for cid, proc in dev["processing"].items():
            for mode in proc["modes"].values():
                self.assertTrue(all(b["canvasId"] == cid for b in mode["bindings"]))

    def test_one_canvas_holes_layer_first(self):
        files = self.generate("F", "--eine-leinwand")
        self.assertEqual(len(json.loads(files["project.json"])["modules"]["canvases"]), 1)
        meta = json.loads(files[next(n for n in files if n.startswith("canvases/") and n.endswith(".json")
                                     and n.count("/") == 1)])
        first = min(meta["layerData"].items(), key=lambda kv: kv[1]["order"])[0]
        self.assertEqual(first, self.displays(files)[2]["layerTag"])

    def test_mirror_and_preview(self):
        self.generate("B", "--mirror")
        self.assertTrue(os.path.isfile(os.path.join(self.tmp.name, "board_vorschau.svg")))

    @unittest.skipIf(os.name == "nt", "Symlinks brauchen unter Windows Adminrechte")
    def test_template_found_via_symlink(self):
        link = os.path.join(self.tmp.name, "xtool-generator")
        os.symlink(SCRIPT, link)
        run(link, os.path.join(FIX, "schnupperblinki-F_Cu.dxf"), "-o", self.out)
        self.assertTrue(os.path.isfile(self.out))


if __name__ == "__main__":
    unittest.main()
