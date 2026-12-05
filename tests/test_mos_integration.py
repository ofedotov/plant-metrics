"""Hassfest schema, translation parity, and zero-site-leakage tests for plant_metrics."""

from __future__ import annotations

import json
import pathlib
import re
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
COMP_DIR = REPO_ROOT / "custom_components" / "plant_metrics"


def _nested_keys(obj: object, prefix: str = "") -> set[str]:
    keys: set[str] = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            full = f"{prefix}.{k}" if prefix else str(k)
            keys.add(full)
            keys.update(_nested_keys(v, full))
    return keys


class TestPlantMetricsMosAndHassfest(unittest.TestCase):
    def test_manifest_hassfest_key_order_and_fields(self) -> None:
        raw = (COMP_DIR / "manifest.json").read_text(encoding="utf-8")
        manifest = json.loads(raw)
        keys = list(manifest.keys())
        self.assertEqual(keys[:2], ["domain", "name"])
        self.assertEqual(keys[2:], sorted(keys[2:]), "Hassfest requires keys after domain & name to be sorted")
        self.assertEqual(manifest["domain"], "plant_metrics")
        self.assertEqual(manifest["version"], "1.3.1")

    def test_strings_and_translations_exact_parity(self) -> None:
        strings = json.loads((COMP_DIR / "strings.json").read_text(encoding="utf-8"))
        en = json.loads((COMP_DIR / "translations" / "en.json").read_text(encoding="utf-8"))
        ru = json.loads((COMP_DIR / "translations" / "ru.json").read_text(encoding="utf-8"))

        s_keys = _nested_keys(strings)
        self.assertEqual(s_keys, _nested_keys(en), "translations/en.json keys must match strings.json")
        self.assertEqual(s_keys, _nested_keys(ru), "translations/ru.json keys must match strings.json")

        self.assertIn("mos_server", strings["config"]["step"])
        self.assertEqual(len(strings["entity"]["weather"]), 2)
        self.assertEqual(len(strings["entity"]["sensor"]), 41)
        self.assertEqual(len(strings["entity"]["binary_sensor"]), 10)
        self.assertEqual(len(strings["entity"]["button"]), 2)

    def test_no_site_specific_details_in_public_files(self) -> None:
        forbidden = re.compile(
            r"(47\.356|31\.998|gw1100|gw1200|treefarm|tree_farm|mykolaiv|nova\s*odesa|voznesensk|10\.1\.0\.10)",
            re.IGNORECASE,
        )
        scan_paths = [
            *COMP_DIR.glob("*.py"),
            *COMP_DIR.glob("*.json"),
            *COMP_DIR.glob("*.yaml"),
            *(COMP_DIR / "translations").glob("*.json"),
            REPO_ROOT / "README.md",
            REPO_ROOT / "hacs.json",
            REPO_ROOT / "tests" / "test_calculations.py",
        ]
        for path in scan_paths:
            txt = path.read_text(encoding="utf-8")
            m = forbidden.search(txt)
            self.assertIsNone(
                m,
                f"Found site-specific string {m.group(0) if m else ''} in public file {path.relative_to(REPO_ROOT)}",
            )


if __name__ == "__main__":
    unittest.main()
