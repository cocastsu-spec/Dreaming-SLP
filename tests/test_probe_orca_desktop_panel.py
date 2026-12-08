from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zlib

from scripts import probe_orca_desktop_panel as probe


def png(width,height):
    def chunk(kind,data):
        return struct.pack(">I",len(data))+kind+data+struct.pack(">I",zlib.crc32(kind+data))
    return (b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",struct.pack(">IIBBBBB",width,height,8,2,0,0,0))+
            chunk(b"IDAT",zlib.compress((b"\0"+b"\0"*width*3)*height))+chunk(b"IEND",b""))


def ok(result):
    return 0,{"ok":True,"result":result}


class OrcaLivePanelProbeTests(unittest.TestCase):
    def test_requires_exact_settled_non_replay_panel_and_png(self):
        with TemporaryDirectory() as folder:
            image=Path(folder)/"live.png"
            image.write_bytes(png(120,200))
            base={"path":str(image),"settled":True,"errors":[],"pendingRequests":0,"width":120,"height":200}
            self.assertTrue(probe._panel_result(ok(base),image))
            for change in ({"replay":True},{"scenario":"fixture"},{"errors":["panel error"]},{"pendingRequests":1},
                           {"width":121},{"settled":False},{"path":"foreign.png"}):
                self.assertFalse(probe._panel_result(ok({**base,**change}),image))
            image.write_bytes(b"not a PNG")
            self.assertFalse(probe._panel_result(ok(base),image))

    def test_live_probe_routes_only_registered_plugin_key_without_fixture_scenario(self):
        with TemporaryDirectory() as folder:
            temp=Path(folder)
            image=temp/"private-live-panel.png"
            image.write_bytes(png(120,200))
            proof={"path":str(image),"settled":True,"errors":[],"pendingRequests":0,"width":120,"height":200}
            with patch.object(probe,"inspect_worker",return_value="LOCAL_DEV_WORKER_OBSERVED"), \
                 patch.object(probe,"_rpc",side_effect=[ok({"id":"fixture"}),ok(proof)]) as call:
                self.assertEqual(probe.inspect_desktop_panel("pinned-cli",{},temp),"LINUX_DESKTOP_PANEL_OBSERVED")
            actual=call.call_args.args[2:]
            self.assertEqual(actual,("plugin","shot",probe.KEY,"--panel","slp-control","--out",str(image)))
