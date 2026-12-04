import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from lepao import mumu
from lepao.geo import (
    bd09_to_wgs84, gcj02_to_wgs84, haversine, meters_per_degree,
    wgs84_to_bd09, wgs84_to_gcj02,
)


class MuMuTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        env = patch.dict(os.environ, {"MUMU_VM_INDEX": "0", "ADB_PATH": "", "MUMU_HOME": ""})
        env.start()
        self.addCleanup(env.stop)

    def touch(self, relative):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        return str(path)

    def test_discover_classic_shell_and_modern_nx_main(self):
        for folder in ("shell", "nx_main"):
            with self.subTest(folder=folder), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / folder).mkdir()
                manager = root / folder / "MuMuManager.exe"
                adb = root / folder / "adb.exe"
                manager.touch()
                adb.touch()
                cfg = root / "vms" / "MuMuPlayer-0" / "configs" / "vm_config.json"
                cfg.parent.mkdir(parents=True)
                cfg.write_text(json.dumps({"vm": {"nat": {"port_forward": {"gateway": {"host_port": 25400}}}}}), encoding="utf-8")
                with patch.object(mumu, "_candidate_roots", return_value=[str(root)]), \
                        patch.object(mumu.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, '[{"index":0}]', "")):
                    found = mumu.discover_mumu()
                self.assertEqual(found["root"], str(root))
                self.assertEqual(found["manager"], str(manager))
                self.assertEqual(found["adb"], str(adb))
                self.assertEqual(found["gateway_port"], 25400)
                self.assertEqual(mumu._mumu_root_from_path(str(manager)), str(root))

    def test_system_path_adb_fallback(self):
        with patch.object(mumu.shutil, "which", side_effect=lambda name: "system-adb" if name == "adb" else None):
            self.assertEqual(mumu.find_adb([str(self.root)]), "system-adb")

    def test_env_adb_has_priority_over_install(self):
        preferred = self.touch("external/adb.exe")
        self.touch("shell/adb.exe")
        with patch.dict(os.environ, {"ADB_PATH": preferred}):
            self.assertEqual(mumu.find_adb([str(self.root)]), preferred)

    def test_nested_nx_device_adb(self):
        adb = self.touch("nx_device/12.0/shell/adb.exe")
        self.assertEqual(mumu.find_adb([str(self.root)]), adb)

    def test_no_manager_selected_instance_default_adb_port(self):
        adb = self.touch("adb.exe")
        for index in (0, 1, 3):
            with self.subTest(index=index), patch.object(mumu, "discover_mumu", return_value={}):
                client = mumu.MuMuGateway(gateway_port=24576, adb_path=adb, vm_index=index)
                serial = "127.0.0.1:%d" % (16384 + index * 32)
                with patch.object(client, "_adb", side_effect=[
                        subprocess.CompletedProcess([], 0, "connected", ""),
                        subprocess.CompletedProcess([], 0, f"List of devices attached\n{serial}\tdevice\n", ""),
                ]) as adb_call:
                    client._resolve_adb_serial()
                self.assertEqual(client._adb_serial, serial)
                self.assertEqual(adb_call.call_args_list[0].args, ("connect", serial))

    def test_no_manager_never_selects_unrelated_device(self):
        adb = self.touch("adb.exe")
        with patch.object(mumu, "discover_mumu", return_value={}):
            client = mumu.MuMuGateway(adb_path=adb, vm_index=1)
        with patch.object(client, "_adb", return_value=subprocess.CompletedProcess(
                [], 0, "127.0.0.1:16384\tdevice\n127.0.0.1:16416\toffline", "")):
            with self.assertRaisesRegex(RuntimeError, "16416"):
                client._resolve_adb_serial()

    def test_gateway_default_port_without_manager(self):
        with patch.object(mumu, "_candidate_roots", return_value=[]), \
                patch.object(mumu.shutil, "which", return_value=None):
            found = mumu.discover_mumu()
        self.assertIsNone(found["manager"])
        self.assertEqual(found["gateway_port"], mumu.DEFAULT_GATEWAY_PORT)

    def test_offsets_are_applied_before_coord_conversion(self):
        lat, lon = 30.0, 110.0
        mlat, mlon = meters_per_degree(lat)
        adjusted = lat + 12.5 / mlat, lon - 8.0 / mlon
        for coord in ("bd09", "gcj02", "wgs84"):
            with self.subTest(coord=coord), patch.object(mumu, "discover_mumu", return_value={}):
                client = mumu.MuMuLocationClient(vm_index=0, mumu_coord=coord)
                client.set_offset_meters(12.5, -8.0, ref_lat=lat)
                with patch.object(client, "set_location_bd", return_value=True) as send:
                    client.set_wgs84(lat, lon)
                if coord == "bd09":
                    expected_lon, expected_lat = wgs84_to_bd09(adjusted[1], adjusted[0])
                elif coord == "gcj02":
                    expected_lon, expected_lat = wgs84_to_gcj02(adjusted[1], adjusted[0])
                else:
                    expected_lat, expected_lon = adjusted
                self.assertAlmostEqual(send.call_args.args[0], expected_lat, places=10)
                self.assertAlmostEqual(send.call_args.args[1], expected_lon, places=10)
                self.assertAlmostEqual(client.position_correction[0] * mlat, 12.5)
                self.assertAlmostEqual(client.position_correction[1] * mlon, -8.0)

    def test_coordinate_roundtrips_across_campuses(self):
        for lat, lon in ((30, 110), (40, 116), (23, 113), (45, 126)):
            for forward, inverse, tolerance in (
                    (wgs84_to_gcj02, gcj02_to_wgs84, 0.001),
                    (wgs84_to_bd09, bd09_to_wgs84, 0.2)):
                with self.subTest(lat=lat, forward=forward.__name__):
                    new_lon, new_lat = inverse(*forward(lon, lat))
                    self.assertLess(haversine(lat, lon, new_lat, new_lon), tolerance)

    def test_wgs84_outside_china_unchanged(self):
        self.assertEqual(wgs84_to_gcj02(-74.0, 40.7), (-74.0, 40.7))


if __name__ == "__main__":
    unittest.main()
