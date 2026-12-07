import sys
import types
import unittest
from pathlib import Path
cfg = types.ModuleType("config_local")
cfg.MESHCORE_PORT = "mock"
cfg.MESHCORE_CLI = Path("mock")
cfg.CHANNEL = 1
cfg.CHANNEL_NAME = "ExampleChannel"
cfg.TIMEZONE = "UTC"
cfg.AREAS = {"CAZ001": "Example area"}
cfg.SAME_STATE_CODES = {"06": "CA"}
sys.modules["config_local"] = cfg
import meshcore_gateway_v2 as gateway

class Tests(unittest.TestCase):
    def test_packets(self):
        data = gateway.packets("🌧️" * 200)
        self.assertTrue(all(len(p.encode()) <= 140 for p in data))
    def test_area(self):
        self.assertEqual(gateway.local_areas({"geocode":{"UGC":["CAZ001","CAZ999"]}}), ["Example area"])

if __name__ == "__main__":
    unittest.main()
